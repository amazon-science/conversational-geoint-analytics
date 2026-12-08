"""Tests for BuildService and the build records it shares with the worker."""

import asyncio
import json
from typing import Any

import pytest

from fangorn.entmoot.application.builds import (
    RESULT_FIELD,
    BuildRequestError,
    BuildService,
    BuildSessionLock,
    record_result,
)
from fangorn.entmoot.application.builds import service as service_module
from fangorn.entmoot.application.lifecycle import ExecutionLifecycle
from fangorn.entmoot.domain.models.build import (
    BuildCompleted,
    BuildFailed,
    BuildSpec,
    BuildStage,
)
from fangorn.heartwood import RequestContext
from fangorn.heartwood.models import ToolContent, ToolContentType, ToolInvocationResult
from fangorn.heartwood.utils.naming import MAX_CAPABILITY_NAME_LENGTH

TOKEN = "live-bearer-token"
CONTEXT = RequestContext(principal_id="u-1", workspace_id="ws-1", auth_token=TOKEN)
TURN = "turn-1"


class _KV:
    """The slice of Valkey the service and the lifecycle use."""

    def __init__(self) -> None:
        self.strings: dict[str, str] = {}
        self.hashes: dict[str, dict[str, str]] = {}
        self.stream: list[dict[str, str]] = []

    async def put(self, key: str, value: str, ttl: int | None = None) -> None:
        self.strings[key] = value

    async def set_if_absent(self, key: str, value: str, ttl: int | None = None) -> bool:
        return self.strings.setdefault(key, value) == value

    async def get(self, key: str) -> str | None:
        return self.strings.get(key)

    async def delete(self, key: str) -> None:
        self.strings.pop(key, None)

    async def exists(self, key: str, prefixed: bool = True) -> int:
        return int(key in self.strings)

    async def expire(self, key: str, seconds: int, prefixed: bool = True) -> None:
        return None

    async def hset(self, key: str, mapping: dict[str, str]) -> None:
        self.hashes.setdefault(key, {}).update(mapping)

    async def hgetall(self, key: str) -> dict[str, str]:
        return dict(self.hashes.get(key, {}))

    async def xadd(self, stream: str, fields: dict[str, str]) -> str:
        self.stream.append(fields)
        return str(len(self.stream))


class _Gateway:
    """A catalogue holding one dataset with ``columns``, or none at all, and the
    workspace's registered ``capabilities`` as ListCapabilities reports them."""

    def __init__(
        self,
        columns: list[str] | None,
        capabilities: list[dict[str, Any]] | None = None,
        *,
        capabilities_error: str | None = None,
    ) -> None:
        self._columns = columns
        self._capabilities = capabilities or []
        self._capabilities_error = capabilities_error
        self.invoked: list[str] = []

    async def get_dataset_columns(self, dataset_id: str) -> list[str] | None:
        return self._columns

    async def invoke_tool(
        self,
        qualified_name: str,
        arguments: dict[str, Any],
        tool_call_id: str | None = None,
    ) -> ToolInvocationResult:
        self.invoked.append(qualified_name)
        if self._capabilities_error is not None:
            return ToolInvocationResult(
                is_error=True, error_message=self._capabilities_error
            )
        text = json.dumps(self._capabilities)
        return ToolInvocationResult(
            content=[ToolContent(type=ToolContentType.TEXT, text=text)]
        )


ACTIVE_INPUT: dict[str, Any] = {
    "type": "object",
    "properties": {"temperature": {"type": "number"}, "humidity": {"type": "integer"}},
    "required": ["temperature", "humidity"],
    "x-fangorn-feature-order": ["temperature", "humidity"],
}
ACTIVE_OUTPUT: dict[str, Any] = {
    "type": "object",
    "properties": {"predictions": {"type": "array", "items": {"enum": ["rain"]}}},
}
WEATHER = {
    "name": "weather",
    "input_schema": ACTIVE_INPUT,
    "output_schema": ACTIVE_OUTPUT,
}


def _without_interface(spec: BuildSpec) -> BuildSpec:
    recipe = spec.recipe.model_dump(exclude={"input_schema", "output_schema"})
    return _spec(recipe=recipe)


def _spec(**overrides: Any) -> BuildSpec:
    fields: dict[str, Any] = {
        "objective": "Predict the weather.",
        "capability_name": "weather",
        "task_type": "classification",
        "dataset_id": "ds-1",
        "target": "weather",
        "primary_metric": "accuracy",
        "recipe": {
            "training_code": "train()",
            "input_schema": {"type": "object"},
            "output_schema": {"type": "object"},
            "sample_input": {"temperature": 21.0},
            "description": "Predicts the weather.",
            "instructions": "Pass temperature.",
        },
    }
    return BuildSpec.model_validate({**fields, **overrides})


@pytest.fixture
def kv() -> _KV:
    store = _KV()
    store.hashes[f"exec:{TURN}"] = {"workspace_id": "ws-1", "session_id": "s-1"}
    return store


def _service(kv: _KV, gateway: _Gateway | None = None) -> BuildService:
    return BuildService(
        kv,
        gateway or _Gateway(["temperature", "weather"]),
        train_timeout_s=60,
        deploy_timeout_s=60,
        poll_interval_s=0,
    )


async def _set_status(kv: _KV, build_id: str, status: str) -> None:
    kv.hashes[f"exec:{build_id}"]["status"] = status


class TestSubmit:
    async def test_queues_the_build_for_the_calling_session(self, kv: _KV) -> None:
        service = _service(kv)

        submitted = await service.submit(_spec(), CONTEXT, execution_id=TURN)

        build_id = submitted.build_id
        state = kv.hashes[f"exec:{build_id}"]
        assert state["status"] == "queued"
        assert state["session_id"] == "s-1"
        (job,) = kv.stream
        assert job["job_type"] == "model_build"
        assert kv.strings[job["auth_token_ref"]] == TOKEN
        assert TOKEN not in job["payload"]
        assert json.loads(job["payload"])["session_id"] == "s-1"
        status = await service.status(CONTEXT, execution_id=TURN)
        assert status.build_id == build_id
        assert status.spec == _spec()

    async def test_refuses_a_call_from_outside_a_chat_session(self, kv: _KV) -> None:
        kv.hashes[f"exec:{TURN}"].pop("session_id")

        with pytest.raises(BuildRequestError, match="chat conversation"):
            await _service(kv).submit(_spec(), CONTEXT, execution_id=TURN)
        assert not kv.stream

    async def test_refuses_a_second_build_in_the_same_session(self, kv: _KV) -> None:
        service = _service(kv)
        first = await service.submit(_spec(), CONTEXT, execution_id=TURN)

        with pytest.raises(BuildRequestError, match=first.build_id):
            await service.submit(_spec(), CONTEXT, execution_id=TURN)
        assert len(kv.stream) == 1

    @pytest.mark.parametrize(
        ("columns", "message"),
        [(None, "does not exist"), (["temperature"], "no column 'weather'")],
        ids=["no-dataset", "no-target-column"],
    )
    async def test_refuses_a_dataset_or_target_that_does_not_exist(
        self, kv: _KV, columns: list[str] | None, message: str
    ) -> None:
        service = _service(kv, _Gateway(columns))

        with pytest.raises(BuildRequestError, match=message):
            await service.submit(_spec(), CONTEXT, execution_id=TURN)
        assert not kv.stream

    @pytest.mark.parametrize(
        ("length", "refused"),
        [(MAX_CAPABILITY_NAME_LENGTH, False), (MAX_CAPABILITY_NAME_LENGTH + 1, True)],
    )
    async def test_refuses_a_capability_name_longer_than_the_limit(
        self, kv: _KV, length: int, refused: bool
    ) -> None:
        spec = _spec(capability_name="c" * length)

        if refused:
            with pytest.raises(
                BuildRequestError, match=f"at most {MAX_CAPABILITY_NAME_LENGTH}"
            ):
                await _service(kv).submit(spec, CONTEXT, execution_id=TURN)
        else:
            await _service(kv).submit(spec, CONTEXT, execution_id=TURN)
        assert len(kv.stream) == (0 if refused else 1)


class TestSubmitCarriesTheInterfaceForward:
    """A retrain keeps the interface callers use, so a spec that leaves it out
    takes the capability's stored one rather than one re-written by hand."""

    async def test_a_retrain_without_schemas_takes_the_active_ones(
        self, kv: _KV
    ) -> None:
        gateway = _Gateway(["temperature", "weather"], [WEATHER])

        submitted = await _service(kv, gateway).submit(
            _without_interface(_spec()), CONTEXT, execution_id=TURN
        )

        assert submitted.spec.recipe.input_schema == ACTIVE_INPUT
        assert submitted.spec.recipe.output_schema == ACTIVE_OUTPUT
        (job,) = kv.stream
        queued = json.loads(job["payload"])["spec"]["recipe"]
        assert (queued["input_schema"], queued["output_schema"]) == (
            ACTIVE_INPUT,
            ACTIVE_OUTPUT,
        )
        assert gateway.invoked == ["roots-mlops-capabilities_ListCapabilities"]

    async def test_a_spec_that_states_its_schemas_is_queued_as_given(
        self, kv: _KV
    ) -> None:
        gateway = _Gateway(["temperature", "weather"], [WEATHER])

        submitted = await _service(kv, gateway).submit(
            _spec(), CONTEXT, execution_id=TURN
        )

        assert submitted.spec == _spec()
        assert gateway.invoked == []

    async def test_a_new_capability_without_schemas_is_refused(self, kv: _KV) -> None:
        other = {**WEATHER, "name": "flood"}
        service = _service(kv, _Gateway(["temperature", "weather"], [other]))

        with pytest.raises(BuildRequestError, match="no capability named 'weather'"):
            await service.submit(
                _without_interface(_spec()), CONTEXT, execution_id=TURN
            )
        assert not kv.stream

    async def test_a_lookup_that_fails_refuses_the_build(self, kv: _KV) -> None:
        gateway = _Gateway(["temperature", "weather"], capabilities_error="down")

        with pytest.raises(BuildRequestError, match="down"):
            await _service(kv, gateway).submit(
                _without_interface(_spec()), CONTEXT, execution_id=TURN
            )
        assert not kv.stream


class TestStatus:
    @pytest.mark.parametrize(
        ("leased", "status"),
        [(True, "running"), (False, "failed")],
        ids=["worker-alive", "worker-gone"],
    )
    async def test_a_running_build_without_a_worker_is_reported_lost(
        self, kv: _KV, leased: bool, status: str
    ) -> None:
        service = _service(kv)
        build_id = (await service.submit(_spec(), CONTEXT, execution_id=TURN)).build_id
        await _set_status(kv, build_id, "running")
        if leased:
            kv.strings[f"exec:lease:{build_id}"] = "worker-a"

        reported = await service.status(CONTEXT, execution_id=TURN)

        assert reported.status == status
        holder = await BuildSessionLock(kv, "ws-1", "s-1").holder()
        assert (holder == build_id) is leased
        if not leased:
            assert reported.result is not None
            assert reported.result.stage == "worker_lost"
            assert reported.result.cluster is True

    async def test_a_long_wait_returns_at_the_cap(
        self, kv: _KV, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(service_module, "BUILD_STATUS_MAX_WAIT_S", 0.01)
        service = _service(kv)
        build_id = (await service.submit(_spec(), CONTEXT, execution_id=TURN)).build_id
        await _set_status(kv, build_id, "running")
        kv.strings[f"exec:lease:{build_id}"] = "worker-a"

        reported = await service.status(CONTEXT, execution_id=TURN, wait_s=3600)

        assert reported.status == "running"

    async def test_another_workspace_cannot_see_the_build(self, kv: _KV) -> None:
        service = _service(kv)
        build_id = (await service.submit(_spec(), CONTEXT, execution_id=TURN)).build_id
        outsider = CONTEXT.model_copy(update={"workspace_id": "ws-2"})

        with pytest.raises(BuildRequestError, match="No build"):
            await service.status(outsider, execution_id=None, build_id=build_id)


class TestCancel:
    @pytest.mark.parametrize(
        ("before", "after", "keeps_lock"),
        [("queued", "cancelled", False), ("running", "cancelling", True)],
    )
    async def test_cancel_ends_a_queued_build_and_signals_a_running_one(
        self, kv: _KV, before: str, after: str, keeps_lock: bool
    ) -> None:
        service = _service(kv)
        build_id = (await service.submit(_spec(), CONTEXT, execution_id=TURN)).build_id
        await _set_status(kv, build_id, before)
        kv.strings[f"exec:lease:{build_id}"] = "worker-a"

        cancelled = await service.cancel(CONTEXT, execution_id=TURN)

        assert cancelled.status == after
        lifecycle = await ExecutionLifecycle.from_hash(kv, build_id)
        assert await lifecycle.is_cancelled()
        holder = await BuildSessionLock(kv, "ws-1", "s-1").holder()
        assert (holder == build_id) is keeps_lock
        assert RESULT_FIELD not in kv.hashes[f"exec:{build_id}"]


class _InterleavingKV(_KV):
    """Suspends after every hash read, so concurrent writers act on stale reads."""

    async def hgetall(self, key: str) -> dict[str, str]:
        state = await super().hgetall(key)
        await asyncio.sleep(0)
        return state


class TestRecordResult:
    async def test_only_one_of_two_concurrent_writers_records_the_end(
        self,
    ) -> None:
        kv = _InterleavingKV()
        kv.hashes[f"exec:{TURN}"] = {"workspace_id": "ws-1", "session_id": "s-1"}
        build_id = (
            await _service(kv).submit(_spec(), CONTEXT, execution_id=TURN)
        ).build_id
        await _set_status(kv, build_id, "running")
        completed = BuildCompleted(
            build_id=build_id,
            capability_name="weather",
            capability_id="cap-1",
            endpoint_name="mlops-serve-weather-abc123",
        )
        lost = BuildFailed(build_id=build_id, stage=BuildStage.WORKER_LOST, error="")

        recorded = await asyncio.gather(
            record_result(
                kv,
                await ExecutionLifecycle.from_hash(kv, build_id),
                completed,
                duration_ms=0,
            ),
            record_result(
                kv,
                await ExecutionLifecycle.from_hash(kv, build_id),
                lost,
                duration_ms=0,
            ),
        )

        assert sorted(recorded) == [False, True]
        state = kv.hashes[f"exec:{build_id}"]
        winner = completed if recorded[0] else lost
        assert json.loads(state[RESULT_FIELD])["outcome"] == winner.outcome
        assert state["status"] == ("completed" if recorded[0] else "failed")
