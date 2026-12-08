"""PublishCapabilityVersion: an evaluated candidate becomes the version that serves.

Publishing is refused, with nothing changed, unless the candidate passed its
smoke test, was evaluated on its own endpoint, still replaces the version it was
compared with, keeps the interface callers use, and its endpoint is ready.
"""

import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from mcp.shared.exceptions import McpError

from fangorn.heartwood.mcp import WorkerContext
from fangorn.heartwood.models import CapabilityInfo

WS = "ws-A"
INPUT = {
    "type": "object",
    "properties": {"temperature": {"type": "number"}},
    "required": ["temperature"],
    "x-fangorn-feature-order": ["temperature"],
}


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ROOTS_CAPABILITIES_POSTGRES_DSN", "postgresql://u@h/db")
    monkeypatch.setenv("ROOTS_CAPABILITIES_WARDEN_URL", "http://warden:8010")


def _info(endpoint_name: str, input_schema: dict[str, Any] = INPUT) -> CapabilityInfo:
    return CapabilityInfo(
        name="weather",
        endpoint_name=endpoint_name,
        model_name="m",
        description="d",
        instructions="i",
        input_schema=input_schema,
    )


def _evaluation(endpoint_name: str):
    from fangorn.roots.mlops.capabilities.store import CapabilityEvaluation

    return CapabilityEvaluation(
        endpoint_name=endpoint_name,
        holdout_location="s3://bucket/xylem/ws-A/roots-mlops-training/holdouts/job.parquet",
        target="label",
        primary_metric="accuracy",
        metric_value=0.9,
        baseline_value=0.5,
        rows=10,
    )


def _provenance(endpoint_name: str, **training: Any):
    """Everything publishing needs for a model-backed version on ``endpoint_name``."""
    from fangorn.roots.mlops.capabilities.provenance import CapabilityProvenance

    model_uri = "models:/ws-A__weather/2"
    return CapabilityProvenance.model_validate({
        "artifacts": {
            "model": {"uri": f"s3://b/models/{endpoint_name}/", "model_uri": model_uri}
        },
        "training": {
            "run_id": "run-2",
            "model_uri": model_uri,
            "training_image": {"image": "train:1", "image_id": "sha256:t"},
            "environment": {
                "release": "abc123",
                "python_version": "3.13.18",
                "sklearn_version": "1.6.1",
                "packages_sha256": "f" * 64,
            },
            "dataset": {"manifest_sha256": "d" * 64},
            **training,
        },
        "serving_images": [
            {"container": "kserve-container", "image": "s:1", "image_id": "sha256:s"}
        ],
        "served_model_uri": model_uri,
        "release": "abc123",
    })


def _version(number: int, state: str, endpoint_name: str, **fields: Any):
    from fangorn.roots.mlops.capabilities.store import CapabilityVersion, VersionState

    return CapabilityVersion(
        id=f"v-{number}",
        capability_id="cap-1",
        version=number,
        state=VersionState(state),
        info=fields.pop("info", None) or _info(endpoint_name),
        **fields,
    )


def _active():
    return _version(1, "active", "ep-old", evaluation=_evaluation("ep-old"))


def _candidate(**fields: Any):
    defaults: dict[str, Any] = {
        "smoke_test": {"ok": True},
        "evaluation": _evaluation("ep-new"),
        "base_active_version_id": "v-1",
        "provenance": _provenance("ep-new"),
    }
    return _version(2, "candidate", "ep-new", **{**defaults, **fields})


def _row(version):
    from fangorn.roots.mlops.capabilities.store import Capability

    return Capability(
        id="cap-1",
        workspace_id=WS,
        name="weather",
        **version.info.model_dump(exclude={"name"}),
        active_version_id=version.id,
        version=version.version,
    )


def _wire(versions: list, *, ready: bool = True, listed: bool = True):
    """Point the app at mocks; ``versions`` is what the store lists, newest first."""
    from fangorn.roots.mlops.capabilities.app import app
    from fangorn.roots.mlops.capabilities.store import PublishedVersion, VersionState

    active = next((v for v in versions if v.state is VersionState.ACTIVE), None)

    def publish(ws, name, number, *, published_by=None):
        candidate = next(v for v in versions if v.version == number)
        published = candidate.model_copy(
            update={"state": VersionState.ACTIVE, "published_by": published_by}
        )
        return PublishedVersion(
            capability=_row(published), version=published, replaced=active
        )

    mocks = SimpleNamespace(
        store=MagicMock(
            list_versions=AsyncMock(return_value=versions),
            get=AsyncMock(return_value=_row(active) if active else None),
            publish_candidate=AsyncMock(side_effect=publish),
        ),
        verifier=MagicMock(
            is_ready=AsyncMock(return_value=ready),
            verify_belongs_to=AsyncMock(),
        ),
        xylem=MagicMock(refresh_self=AsyncMock(return_value=listed)),
    )
    app.state.store = mocks.store
    app.state.predict = MagicMock()
    app.state.verifier = mocks.verifier
    app.state.xylem_refresh = mocks.xylem
    return mocks


async def _publish(version: int = 2) -> tuple[dict[str, Any], MagicMock]:
    """Publish a weather version; returns the response and the install mock."""
    from fangorn.roots.mlops.capabilities.tools.publish_capability_version import (
        publish_capability_version,
    )

    rc = MagicMock(workspace_id=WS, principal_id="user-1")
    rc.to_headers.return_value = {}
    worker = WorkerContext(workspace_id=WS, tool_call_id="tc", request_context=rc)
    with (
        patch("fangorn.heartwood.mcp.tool.get_worker_context", return_value=worker),
        patch(
            "fangorn.roots.mlops.capabilities.tools.publish_capability_version"
            ".register_capability_tool"
        ) as install,
    ):
        result = await publish_capability_version(
            ctx=MagicMock(), name="weather", version=version
        )
    return json.loads(result[0].text), install


async def _refused(version: int = 2) -> tuple[dict[str, Any], MagicMock]:
    from fangorn.roots.mlops.capabilities.tools.publish_capability_version import (
        publish_capability_version,
    )

    rc = MagicMock(workspace_id=WS)
    worker = WorkerContext(workspace_id=WS, tool_call_id="tc", request_context=rc)
    with (
        patch("fangorn.heartwood.mcp.tool.get_worker_context", return_value=worker),
        patch(
            "fangorn.roots.mlops.capabilities.tools.publish_capability_version"
            ".register_capability_tool"
        ) as install,
        pytest.raises(McpError) as raised,
    ):
        await publish_capability_version(
            ctx=MagicMock(), name="weather", version=version
        )
    return json.loads(raised.value.error.message), install


class TestPublish:
    @pytest.mark.asyncio
    async def test_an_evaluated_candidate_replaces_the_version_it_was_compared_with(
        self,
    ):
        mocks = _wire([_candidate(), _active()])

        body, install = await _publish()

        mocks.store.publish_candidate.assert_awaited_once_with(
            WS, "weather", 2, published_by="user-1"
        )
        _, row, *_ = install.call_args.args
        assert (row.endpoint_name, row.active_version_id) == ("ep-new", "v-2")
        refresh = mocks.xylem.refresh_self.await_args.kwargs
        assert (refresh["capability"], refresh["listed"]) == ("weather", True)
        assert (body["status"], body["version"], body["endpoint_name"]) == (
            "published",
            2,
            "ep-new",
        )
        assert (body["discoverable"], body["schema"]["change"]) == (True, "none")
        assert body["evaluation"]["metric_value"] == 0.9
        assert body["replaced"]["endpoint_name"] == "ep-old"
        assert body["replaced_endpoint_drain_seconds"] == 900.0
        assert body["published_by"] == "user-1"
        assert body["regression"] == {
            "metric": "accuracy",
            "previous": 0.9,
            "current": 0.9,
            "worse": False,
        }

    @pytest.mark.asyncio
    async def test_a_lower_accuracy_than_the_replaced_version_is_reported_worse(
        self,
    ):
        worse = _evaluation("ep-new").model_copy(update={"metric_value": 0.8})
        _wire([_candidate(evaluation=worse), _active()])

        body, _ = await _publish()

        assert body["status"] == "published"
        assert body["regression"]["worse"] is True

    @pytest.mark.asyncio
    async def test_a_new_names_first_candidate_is_published_as_new(self):
        mocks = _wire([_candidate(base_active_version_id=None)])

        body, install = await _publish()

        install.assert_called_once()
        mocks.store.publish_candidate.assert_awaited_once()
        assert body["schema"]["change"] == "new"
        assert "replaced" not in body

    @pytest.mark.asyncio
    async def test_publishing_the_active_version_again_republishes_its_tool(self):
        active = _active()
        mocks = _wire([active])

        body, install = await _publish(version=1)

        mocks.store.publish_candidate.assert_not_awaited()
        install.assert_called_once()
        mocks.xylem.refresh_self.assert_awaited_once()
        assert (body["status"], body["already_published"]) == ("published", True)

    @pytest.mark.asyncio
    async def test_an_unlisted_publish_says_agents_cannot_find_it_yet(self):
        _wire([_candidate(), _active()], listed=False)

        body, _ = await _publish()

        assert body["discoverable"] is False
        assert "Publishing it again" in body["discoverability_warning"]


class TestRefusals:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("versions", "version", "code", "says"),
        [
            ([_active()], 2, "TOOL_NOT_FOUND", "not found"),
            (
                [_version(2, "failed", "ep-new", smoke_test={"ok": True}), _active()],
                2,
                "VALIDATION_ERROR",
                "failed",
            ),
            (
                [_candidate(smoke_test={"ok": True, "skipped": True}), _active()],
                2,
                "VALIDATION_ERROR",
                "smoke test",
            ),
            (
                [_candidate(evaluation=None), _active()],
                2,
                "VALIDATION_ERROR",
                "Evaluate",
            ),
            (
                [_candidate(evaluation=_evaluation("ep-other")), _active()],
                2,
                "VALIDATION_ERROR",
                "ep-other",
            ),
            (
                [_candidate(provenance=None), _active()],
                2,
                "VALIDATION_ERROR",
                "lacks the provenance publishing needs: provenance",
            ),
            (
                [_candidate(provenance=_provenance("ep-new", run_id=None)), _active()],
                2,
                "VALIDATION_ERROR",
                "training.run_id",
            ),
            (
                [_candidate(base_active_version_id=None), _active()],
                2,
                "VALIDATION_ERROR",
                "new candidate",
            ),
            (
                [
                    _candidate(
                        info=_info(
                            "ep-new",
                            {
                                "type": "object",
                                "properties": {"wind": {"type": "number"}},
                                "required": ["wind"],
                            },
                        )
                    ),
                    _active(),
                ],
                2,
                "VALIDATION_ERROR",
                "breaking",
            ),
        ],
        ids=[
            "unknown",
            "not-a-candidate",
            "no-passing-smoke-test",
            "unevaluated",
            "evaluated-elsewhere",
            "no-provenance",
            "incomplete-provenance",
            "compared-with-another-version",
            "breaking-interface",
        ],
    )
    async def test_nothing_is_published(self, versions, version, code, says):
        mocks = _wire(versions)

        error, install = await _refused(version)

        assert error["error_code"] == code
        assert says in error["message"]
        mocks.store.publish_candidate.assert_not_awaited()
        install.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_candidate_whose_endpoint_is_not_ready_is_not_published(self):
        mocks = _wire([_candidate(), _active()], ready=False)

        error, install = await _refused()

        assert error["error_code"] == "CAPABILITY_NOT_READY"
        mocks.store.publish_candidate.assert_not_awaited()
        install.assert_not_called()

    @pytest.mark.asyncio
    async def test_an_endpoint_another_workspace_owns_is_not_published(self):
        from fangorn.roots.mlops.capabilities.clients import EndpointVerificationError

        mocks = _wire([_candidate(), _active()])
        mocks.verifier.verify_belongs_to.side_effect = EndpointVerificationError("no")

        error, install = await _refused()

        assert error["error_code"] == "WORKSPACE_ACCESS_DENIED"
        mocks.store.publish_candidate.assert_not_awaited()
        install.assert_not_called()

    @pytest.mark.asyncio
    async def test_an_unreadable_endpoint_is_not_published(self):
        mocks = _wire([_candidate(), _active()])
        mocks.verifier.is_ready.side_effect = httpx.ConnectError("no API server")

        error, install = await _refused()

        assert error["error_code"] == "INVOCATION_ERROR"
        mocks.store.publish_candidate.assert_not_awaited()
        install.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_publish_lost_to_a_concurrent_change_installs_nothing(self):
        mocks = _wire([_candidate(), _active()])
        mocks.store.publish_candidate.side_effect = None
        mocks.store.publish_candidate.return_value = None

        error, install = await _refused()

        assert error["error_code"] == "INVOCATION_ERROR"
        install.assert_not_called()
        mocks.xylem.refresh_self.assert_not_awaited()
