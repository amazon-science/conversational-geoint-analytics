"""RegisterCapability with ``candidate=true``.

A candidate is smoke-tested and recorded while the active version keeps
serving: no tool is installed, published or torn down.
"""

import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from mcp.shared.exceptions import McpError

from fangorn.heartwood.enums import CapabilityKind
from fangorn.heartwood.mcp import WorkerContext

WS = "ws-A"
INPUT = {
    "type": "object",
    "properties": {"temperature": {"type": "number"}},
    "required": ["temperature"],
}
SERVING_IMAGES = [
    {"container": "kserve-container", "image": "sklearn:1", "image_id": "sha256:s"}
]
MODEL_URI = "models:/ws-A__weather/2"
MODEL_BACKED = {
    "artifacts": {"model": {"uri": "s3://b/models/m/", "model_uri": MODEL_URI}},
    "training": {
        "run_id": "run-2",
        "model_uri": MODEL_URI,
        "training_image": {"image": "train:1", "image_id": "sha256:t"},
        "environment": {
            "release": "abc123",
            "python_version": "3.13.18",
            "packages_sha256": "f" * 64,
        },
        "dataset": {"manifest_sha256": "d" * 64},
    },
}
CODE_ONLY = {"artifacts": {"code": {"uri": "s3://b/predictors/p/", "sha256": "c" * 64}}}
DATASET_INPUT = {
    "type": "object",
    "properties": {"dataset": {"type": "object"}},
    "required": ["dataset"],
}


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ROOTS_CAPABILITIES_POSTGRES_DSN", "postgresql://u@h/db")
    monkeypatch.setenv("ROOTS_CAPABILITIES_WARDEN_URL", "http://warden:8010")


def _row(active_version_id: str | None = "v-1", input_schema: dict[str, Any] = INPUT):
    from fangorn.roots.mlops.capabilities.store import Capability

    return Capability(
        id="cap-1",
        workspace_id=WS,
        name="weather",
        endpoint_name="ep-active",
        model_name="m",
        description="d",
        instructions="i",
        input_schema={**input_schema, "x-fangorn-feature-order": ["temperature"]},
        active_version_id=active_version_id,
    )


def _wire(existing=None, predict: Any = None) -> SimpleNamespace:
    """Point the app at mocks; ``existing`` is what ``store.get`` returns."""
    from fangorn.roots.mlops.capabilities.app import app
    from fangorn.roots.mlops.capabilities.store import CapabilityVersion, VersionState

    def add_candidate(
        ws, info, smoke_test, provenance=None, rolled_back_from=None, **rollback
    ):
        return CapabilityVersion(
            id="v-2",
            capability_id="cap-1",
            version=2,
            state=VersionState.CANDIDATE,
            info=info,
            smoke_test=smoke_test,
            provenance=provenance,
            rolled_back_from_version=rolled_back_from,
            **rollback,
        )

    request = httpx.Request("GET", "http://k8s")
    mocks = SimpleNamespace(
        store=MagicMock(
            get=AsyncMock(return_value=existing),
            name_taken_elsewhere=AsyncMock(return_value=False),
            add_candidate=AsyncMock(side_effect=add_candidate),
            upsert=AsyncMock(),
        ),
        predict=MagicMock(
            predict=AsyncMock(
                side_effect=predict if isinstance(predict, Exception) else None,
                return_value=predict or {"predictions": [1.0]},
            )
        ),
        verifier=MagicMock(
            # No InferenceService, so an unreachable endpoint is not waited for.
            get_workspace_id=AsyncMock(
                side_effect=httpx.HTTPStatusError(
                    "404", request=request, response=httpx.Response(404)
                )
            ),
            isvc_exists=AsyncMock(return_value=False),
            serving_images=AsyncMock(return_value=SERVING_IMAGES),
            served_model_uri=AsyncMock(return_value=None),
            delete_inference_service=AsyncMock(),
        ),
        xylem=MagicMock(refresh_self=AsyncMock(return_value=True)),
    )
    app.state.store = mocks.store
    app.state.predict = mocks.predict
    app.state.verifier = mocks.verifier
    app.state.xylem_refresh = mocks.xylem
    return mocks


async def _register(**overrides: Any) -> tuple[dict[str, Any], MagicMock]:
    """Register a weather candidate; returns the response and the install mock."""
    from fangorn.roots.mlops.capabilities.tools.register_capability import (
        register_capability,
    )

    rc = MagicMock(workspace_id=WS)
    rc.to_headers.return_value = {}
    worker = WorkerContext(workspace_id=WS, tool_call_id="tc", request_context=rc)
    arguments: dict[str, Any] = {
        "name": "weather",
        "endpoint_name": "ep-new",
        "model_name": "m",
        "description": "d",
        "instructions": "i",
        "input_schema": INPUT,
        "output_schema": {},
        "kind": CapabilityKind.TABULAR,
        "sample_input": None,
        "model_ref": None,
        "dataset_ids": [],
        "eval_metrics": None,
        "candidate": True,
        "provenance": None,
        "rolled_back_from": None,
        "rollback_reason": None,
        **overrides,
    }
    with (
        patch("fangorn.heartwood.mcp.tool.get_worker_context", return_value=worker),
        patch(
            "fangorn.roots.mlops.capabilities.tools.register_capability.register_capability_tool"
        ) as install,
    ):
        result = await register_capability(ctx=MagicMock(), **arguments)
    return json.loads(result[0].text), install


async def _refused(**overrides: Any) -> dict[str, Any]:
    with pytest.raises(McpError) as raised:
        await _register(**overrides)
    return json.loads(raised.value.error.message)


class TestCandidateRegistration:
    @pytest.mark.asyncio
    async def test_a_passing_candidate_is_recorded_and_nothing_serving_changes(
        self,
    ):
        mocks = _wire(_row())

        body, install = await _register()

        assert (body["status"], body["version_id"], body["version"]) == (
            "candidate",
            "v-2",
            2,
        )
        assert (body["schema"]["change"], body["smoke_test"]["ok"]) == ("none", True)
        assert mocks.store.add_candidate.await_args.args[1].endpoint_name == "ep-new"
        mocks.predict.predict.assert_awaited_once()
        install.assert_not_called()
        mocks.store.upsert.assert_not_awaited()
        mocks.xylem.refresh_self.assert_not_awaited()
        mocks.verifier.delete_inference_service.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "predict, overrides, code",
        [
            (
                httpx.HTTPStatusError(
                    "500",
                    request=httpx.Request("POST", "http://x"),
                    response=httpx.Response(500),
                ),
                {},
                "INVOCATION_ERROR",
            ),
            (
                httpx.ConnectError("no", request=httpx.Request("POST", "http://x")),
                {},
                "CAPABILITY_NOT_READY",
            ),
        ],
        ids=["failed", "unreachable"],
    )
    async def test_a_candidate_that_does_not_pass_records_nothing(
        self, predict, overrides, code
    ):
        mocks = _wire(_row(), predict)

        error = await _refused(**overrides)

        assert error["error_code"] == code
        mocks.store.add_candidate.assert_not_awaited()
        mocks.store.upsert.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "overrides",
        [
            {"input_schema": DATASET_INPUT},
            {"input_schema": DATASET_INPUT, "sample_input": {"dataset": {}}},
            {"kind": CapabilityKind.TENSOR},
        ],
        ids=["handle", "handle-with-sample", "tensor"],
    )
    async def test_a_candidate_that_could_never_be_evaluated_is_refused_untested(
        self, overrides
    ):
        mocks = _wire(_row())

        error = await _refused(**overrides)

        assert error["error_code"] == "CAPABILITY_NOT_EVALUABLE"
        assert "without candidate=true" in error["message"]
        mocks.predict.predict.assert_not_awaited()
        mocks.store.add_candidate.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_candidate_on_the_active_endpoint_is_refused(self):
        mocks = _wire(_row())

        error = await _refused(endpoint_name="ep-active")

        assert error["error_code"] == "VALIDATION_ERROR"
        mocks.predict.predict.assert_not_awaited()
        mocks.store.add_candidate.assert_not_awaited()


# The active version's schema has a key an agent-written retrain often omits.
STRICT_INPUT = {**INPUT, "additionalProperties": False}
# A retrain's schema as an agent writes it afresh: properties, no envelope.
REWRITTEN_INPUT = {
    "properties": {"temperature": {"type": "number"}},
    "required": ["temperature"],
}


class TestInheritedInputKeys:
    @pytest.mark.asyncio
    async def test_a_candidate_inherits_the_keys_it_omits_from_the_active_version(
        self,
    ):
        mocks = _wire(_row(input_schema=STRICT_INPUT))

        body, _ = await _register(input_schema=REWRITTEN_INPUT)

        recorded = mocks.store.add_candidate.await_args.args[1].input_schema
        assert (recorded["type"], recorded["additionalProperties"]) == (
            "object",
            False,
        )
        assert body["schema"]["change"] == "none"

    @pytest.mark.asyncio
    async def test_a_key_the_candidate_sets_is_still_judged(self):
        _wire(_row(input_schema=STRICT_INPUT))

        body, _ = await _register(
            input_schema={**REWRITTEN_INPUT, "additionalProperties": True}
        )

        assert body["schema"]["change"] == "breaking"
        assert body["schema"]["reasons"] == [
            "input_schema changed outside its properties: 'additionalProperties' "
            "was false, now true"
        ]

    @pytest.mark.asyncio
    async def test_a_rollback_restores_its_schema_without_inheriting(self):
        mocks = _wire(_row(input_schema=STRICT_INPUT))

        await _register(rolled_back_from=1, rollback_reason="restore")

        recorded = mocks.store.add_candidate.await_args.args[1].input_schema
        assert "additionalProperties" not in recorded


class TestCandidateOnlyName:
    @pytest.mark.asyncio
    async def test_another_candidate_is_new(self):
        _wire(_row(active_version_id=None))

        body, _ = await _register(endpoint_name="ep-active")

        assert body["schema"]["change"] == "new"

    @pytest.mark.asyncio
    async def test_a_direct_registration_is_refused(self):
        mocks = _wire(_row(active_version_id=None))

        error = await _refused(candidate=False)

        assert error["error_code"] == "VALIDATION_ERROR"
        assert "holds only candidate versions" in error["message"]
        mocks.store.upsert.assert_not_awaited()


class TestNameTakenElsewhere:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("candidate", [True, False], ids=["candidate", "direct"])
    async def test_a_name_another_workspace_owns_is_refused(self, candidate):
        from fangorn.roots.mlops.capabilities.exceptions import CapabilityNameTakenError

        mocks = _wire()
        taken = CapabilityNameTakenError("Capability name 'weather' is taken.")
        mocks.store.add_candidate.side_effect = taken
        mocks.store.upsert.side_effect = taken

        error = await _refused(candidate=candidate)

        assert error["error_code"] == "VALIDATION_ERROR"
        assert "taken" in error["message"]
        mocks.xylem.refresh_self.assert_not_awaited()


class TestNameOwnedByAnotherWorkspace:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("candidate", [True, False], ids=["candidate", "direct"])
    async def test_it_is_refused_before_the_endpoint_is_smoke_tested(self, candidate):
        mocks = _wire(None)
        mocks.store.name_taken_elsewhere.return_value = True

        error = await _refused(candidate=candidate)

        assert error["error_code"] == "VALIDATION_ERROR"
        assert "already used by another workspace" in error["message"]
        mocks.store.name_taken_elsewhere.assert_awaited_once_with(WS, "weather")
        mocks.predict.predict.assert_not_awaited()
        mocks.store.add_candidate.assert_not_awaited()
        mocks.store.upsert.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_workspace_that_holds_the_name_is_not_asked(self):
        mocks = _wire(_row())

        await _register()

        mocks.store.name_taken_elsewhere.assert_not_awaited()


class TestCandidateProvenance:
    @pytest.mark.asyncio
    async def test_records_the_callers_part_and_reads_the_rest_itself(
        self, monkeypatch
    ):
        from fangorn.roots.mlops.capabilities.app import config

        monkeypatch.setattr(config, "release", "abc123")
        mocks = _wire(_row())
        forged = {
            **CODE_ONLY,
            "serving_images": [{"container": "x", "image_id": "sha256:forged"}],
            "served_model_uri": "models:/forged/1",
            "release": "forged",
        }

        body, _ = await _register(provenance=forged)

        recorded = mocks.store.add_candidate.await_args.kwargs["provenance"]
        assert recorded.artifacts.code.sha256 == "c" * 64
        assert [i.image_id for i in recorded.serving_images] == ["sha256:s"]
        assert recorded.release == "abc123"
        assert recorded.served_model_uri is None
        mocks.verifier.serving_images.assert_awaited_once_with("ep-new")
        assert body["provenance_missing"] == []

    @pytest.mark.asyncio
    async def test_the_response_lists_what_publishing_will_need(self, monkeypatch):
        from fangorn.roots.mlops.capabilities.app import config

        monkeypatch.setattr(config, "release", "")
        mocks = _wire(_row())
        mocks.verifier.serving_images.side_effect = httpx.ConnectError("no k8s")

        body, _ = await _register()

        assert body["provenance_missing"] == ["release", "serving_images", "artifacts"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "served, missing",
        [
            (MODEL_URI, []),
            (
                "models:/ws-A__weather/1",
                [
                    "artifacts.model.model_uri (not the model the endpoint serves)",
                    "training.model_uri (not the model the endpoint serves)",
                ],
            ),
            (None, ["served_model_uri"]),
        ],
        ids=["the-served-model", "another-model", "unstamped-endpoint"],
    )
    async def test_the_training_run_is_checked_against_what_the_endpoint_serves(
        self, monkeypatch, served, missing
    ):
        from fangorn.roots.mlops.capabilities.app import config

        monkeypatch.setattr(config, "release", "abc123")
        mocks = _wire(_row())
        mocks.verifier.served_model_uri.return_value = served

        body, _ = await _register(provenance=MODEL_BACKED)

        mocks.verifier.served_model_uri.assert_awaited_once_with("ep-new")
        assert body["provenance_missing"] == missing

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "overrides, says",
        [
            ({"candidate": False, "provenance": CODE_ONLY}, "candidate versions only"),
            ({"provenance": {"artifacts": "s3://not-an-object"}}, "shape"),
        ],
        ids=["direct", "malformed"],
    )
    async def test_unusable_provenance_is_refused_before_the_smoke_test(
        self, overrides, says
    ):
        mocks = _wire(_row())

        error = await _refused(**overrides)

        assert error["error_code"] == "VALIDATION_ERROR"
        assert says in error["message"]
        mocks.predict.predict.assert_not_awaited()
        mocks.store.add_candidate.assert_not_awaited()


class TestRollbackCandidates:
    @pytest.mark.asyncio
    async def test_a_rollback_is_recorded_with_the_candidate(self):
        mocks = _wire(_row())

        body, _ = await _register(
            rolled_back_from=1, rollback_reason="  v2 misclassifies storms  "
        )

        kwargs = mocks.store.add_candidate.await_args.kwargs
        assert (kwargs["rolled_back_from"], kwargs["rollback_reason"]) == (
            1,
            "v2 misclassifies storms",
        )
        assert (body["rolled_back_from"], body["rollback_reason"]) == (
            1,
            "v2 misclassifies storms",
        )

    @pytest.mark.asyncio
    async def test_a_candidate_that_is_no_rollback_records_none(self):
        mocks = _wire(_row())

        body, _ = await _register()

        kwargs = mocks.store.add_candidate.await_args.kwargs
        assert (kwargs["rolled_back_from"], kwargs["rollback_reason"]) == (None, None)
        assert (body["rolled_back_from"], body["rollback_reason"]) == (None, None)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("overrides", "message"),
        [
            (
                {"candidate": False, "rolled_back_from": 1, "rollback_reason": "r"},
                "candidate version only",
            ),
            ({"rolled_back_from": 1}, "passed together"),
            ({"rolled_back_from": 1, "rollback_reason": "   "}, "passed together"),
            ({"rollback_reason": "restore"}, "passed together"),
            (
                {"rolled_back_from": 1, "rollback_reason": "x" * 1001},
                "at most 1000",
            ),
        ],
        ids=["direct", "no-reason", "blank-reason", "no-version", "long-reason"],
    )
    async def test_an_incomplete_rollback_is_refused_before_the_smoke_test(
        self, overrides, message
    ):
        mocks = _wire(_row())

        error = await _refused(**overrides)

        assert error["error_code"] == "VALIDATION_ERROR"
        assert message in error["message"]
        mocks.predict.predict.assert_not_awaited()
        mocks.store.add_candidate.assert_not_awaited()
        mocks.store.upsert.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_an_unknown_version_is_not_found(self):
        from fangorn.roots.mlops.capabilities.exceptions import (
            CapabilityVersionNotFoundError,
        )

        mocks = _wire(_row())
        mocks.store.add_candidate.side_effect = CapabilityVersionNotFoundError(
            "Capability 'weather' has no version 9 to roll back to."
        )

        error = await _refused(rolled_back_from=9, rollback_reason="restore")

        assert error["error_code"] == "TOOL_NOT_FOUND"
        assert "no version 9" in error["message"]
