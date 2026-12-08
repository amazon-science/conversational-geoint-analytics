"""Tests for the roots-mlops-capabilities server handlers.

Exercises the dynamic tool construction, the registration handler's
ordering contract (persist → register → refresh), and the delete
handler's cascade.
"""

import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from fangorn.heartwood.enums import CapabilityKind
from fangorn.heartwood.mcp import WorkerContext
from fangorn.heartwood.models import CapabilityInfo
from fangorn.heartwood.utils.naming import MAX_CAPABILITY_NAME_LENGTH


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ROOTS_CAPABILITIES_POSTGRES_DSN", "postgresql://u@h/db")
    monkeypatch.setenv("ROOTS_CAPABILITIES_WARDEN_URL", "http://warden:8010")


@pytest.fixture
def sample_capability():
    from fangorn.roots.mlops.capabilities.store import Capability

    return Capability(
        id="cap-1",
        workspace_id="ws-A",
        name="predict_trajectory",
        endpoint_name="mlops-serve-predict-trajectory",
        model_name="predict_trajectory",
        model_ref=None,
        description="Predicts next 60 minutes of vessel positions.",
        instructions="Use ais_positions_hourly; StandardScaler on numeric feats.",
        input_schema={
            "type": "object",
            "properties": {
                "mmsi": {"type": "string", "description": "MMSI."},
                "lon": {"type": "number"},
                "lat": {"type": "number"},
            },
            "required": ["mmsi"],
        },
        output_schema={
            "type": "object",
            "properties": {"predicted_lat": {"type": "number"}},
        },
        dataset_ids=["ds-ais"],
        active_version_id="v-1",
    )


class TestJsonschemaToPydanticFields:
    def test_required_and_optional_split(self):
        from fangorn.roots.core.schema_fields import (
            jsonschema_to_pydantic_fields as _jsonschema_to_pydantic_fields,
        )

        schema = {
            "type": "object",
            "properties": {
                "a": {"type": "integer"},
                "b": {"type": "string"},
            },
            "required": ["a"],
        }
        fields = _jsonschema_to_pydantic_fields(schema)
        assert "a" in fields
        assert "b" in fields
        # Required has base type; optional has Union-with-None
        assert fields["a"][0] is int
        # b should be str | None
        assert type(None) in getattr(fields["b"][0], "__args__", ())

    def test_empty_schema(self):
        from fangorn.roots.core.schema_fields import (
            jsonschema_to_pydantic_fields as _jsonschema_to_pydantic_fields,
        )

        assert _jsonschema_to_pydantic_fields({}) == {}
        assert _jsonschema_to_pydantic_fields({"properties": {}}) == {}

    def test_unknown_type_falls_back_to_string(self):
        from fangorn.roots.core.schema_fields import (
            jsonschema_to_pydantic_fields as _jsonschema_to_pydantic_fields,
        )

        schema = {
            "type": "object",
            "properties": {"weird": {"type": "xyz"}},
        }
        fields = _jsonschema_to_pydantic_fields(schema)
        # 'weird' is optional (not in required) → Union with None
        # Underlying type should be str
        first_arg = getattr(fields["weird"][0], "__args__", (str,))[0]
        assert first_arg is str

    @pytest.mark.parametrize(
        ("prop", "expected"),
        [
            ({"anyOf": [{"type": "integer"}, {"type": "null"}]}, int),
            ({"anyOf": [{"type": "number"}, {"type": "null"}]}, float),
            ({"anyOf": [{"type": "boolean"}, {"type": "null"}]}, bool),
            ({"type": ["integer", "null"]}, int),
            ({"type": ["null", "number"]}, float),
        ],
    )
    def test_optional_shapes_keep_their_type(self, prop: dict, expected: type) -> None:
        """Pydantic's ``anyOf [X, null]`` optional and a list-valued ``type``
        resolve to X, not ``str``."""
        from fangorn.roots.core.schema_fields import jsonschema_to_pydantic_fields

        fields = jsonschema_to_pydantic_fields({
            "type": "object",
            "properties": {"k": prop},
            "required": ["k"],
        })
        assert fields["k"][0] is expected

    def test_feature_order_extension_drives_field_order(self):
        """Pydantic iterates fields in declaration order; JSONB-normalised
        schemas have alphabetical properties but the extension array
        preserves training order. The fields dict must follow the
        extension, not the alphabetised properties."""
        from fangorn.roots.core.schema_fields import (
            jsonschema_to_pydantic_fields as _jsonschema_to_pydantic_fields,
        )

        schema = {
            "type": "object",
            "properties": {
                "humidity": {"type": "integer"},
                "pressure": {"type": "integer"},
                "temperature": {"type": "number"},
                "wind_speed": {"type": "number"},
            },
            "x-fangorn-feature-order": [
                "temperature",
                "humidity",
                "wind_speed",
                "pressure",
            ],
        }
        fields = _jsonschema_to_pydantic_fields(schema)
        assert list(fields.keys()) == [
            "temperature",
            "humidity",
            "wind_speed",
            "pressure",
        ]


class TestEnsureFeatureOrder:
    """``_ensure_feature_order`` pins the training-time column order into
    a JSONB-safe array extension before the schema reaches storage.
    PostgreSQL JSONB sorts object keys alphabetically, so without this
    the order is lost on the first persist.
    """

    def test_injects_order_from_properties_keys(self):
        from fangorn.roots.mlops.capabilities._dynamic import (
            ensure_feature_order as _ensure_feature_order,
        )

        schema = {
            "type": "object",
            "properties": {
                "temperature": {"type": "number"},
                "humidity": {"type": "integer"},
                "wind_speed": {"type": "number"},
                "pressure": {"type": "integer"},
            },
        }
        out = _ensure_feature_order(schema)
        assert out["x-fangorn-feature-order"] == [
            "temperature",
            "humidity",
            "wind_speed",
            "pressure",
        ]
        # Original schema is not mutated.
        assert "x-fangorn-feature-order" not in schema

    def test_preserves_existing_extension(self):
        """Caller-supplied order wins — re-registrations must keep the
        authoritative order the first registration pinned."""
        from fangorn.roots.mlops.capabilities._dynamic import (
            ensure_feature_order as _ensure_feature_order,
        )

        schema = {
            "type": "object",
            "properties": {
                "a": {"type": "number"},
                "b": {"type": "number"},
            },
            "x-fangorn-feature-order": ["b", "a"],
        }
        out = _ensure_feature_order(schema)
        assert out["x-fangorn-feature-order"] == ["b", "a"]

    def test_empty_schema_is_passthrough(self):
        from fangorn.roots.mlops.capabilities._dynamic import (
            ensure_feature_order as _ensure_feature_order,
        )

        assert _ensure_feature_order({}) == {}
        assert _ensure_feature_order({"type": "object"}) == {"type": "object"}


class TestNormalizeInputSchema:
    """An agent often hand-builds input_schema as BARE PROPERTIES (no object
    wrapper); normalize_input_schema wraps it so downstream consumers that read
    schema["properties"] don't silently get nothing (the cause of the
    "at least one array or dtype is required" 500 on invocation).
    """

    def test_wraps_bare_properties(self):
        from fangorn.roots.mlops.capabilities._dynamic import normalize_input_schema

        bare = {
            "humidity": {"type": "number"},
            "temperature": {"type": "number"},
        }
        out = normalize_input_schema(bare)
        assert out["type"] == "object"
        assert out["properties"] == bare

    def test_proper_object_schema_unchanged(self):
        from fangorn.roots.mlops.capabilities._dynamic import normalize_input_schema

        schema = {"type": "object", "properties": {"x": {"type": "number"}}}
        assert normalize_input_schema(schema) == schema

    def test_properties_only_schema_unchanged(self):
        """A schema with a properties key (but no type) is already structured."""
        from fangorn.roots.mlops.capabilities._dynamic import normalize_input_schema

        schema = {"properties": {"x": {"type": "number"}}}
        assert normalize_input_schema(schema) == schema

    def test_empty_and_non_dict_passthrough(self):
        from fangorn.roots.mlops.capabilities._dynamic import normalize_input_schema

        assert normalize_input_schema({}) == {}
        # Ambiguous (a value is not a dict) → leave untouched rather than guess.
        weird = {"x": "not-a-spec"}
        assert normalize_input_schema(weird) == weird


class TestBuildCapabilityTool:
    def test_tool_name_matches_capability_name(self, sample_capability):
        from fangorn.roots.mlops.capabilities._dynamic import (
            build_capability_tool as _build_capability_tool,
        )

        predict = MagicMock()
        tool = _build_capability_tool(sample_capability, predict, MagicMock())
        assert tool.name == "predict_trajectory"

    def test_description_concatenates_instructions(self, sample_capability):
        from fangorn.roots.mlops.capabilities._dynamic import (
            build_capability_tool as _build_capability_tool,
        )

        predict = MagicMock()
        tool = _build_capability_tool(sample_capability, predict, MagicMock())
        assert "Predicts next 60 minutes" in tool.description
        assert "How to use" in tool.description
        assert "ais_positions_hourly" in tool.description

    def test_parameters_are_the_capabilitys_input_schema(self, sample_capability):
        from fangorn.roots.mlops.capabilities._dynamic import (
            build_capability_tool as _build_capability_tool,
        )

        predict = MagicMock()
        tool = _build_capability_tool(sample_capability, predict, MagicMock())
        assert tool.parameters == sample_capability.input_schema

    def test_workspace_id_travels_in_meta(self, sample_capability):
        """Xylem's introspection reads ``meta.fangorn.workspace_id`` and
        stamps it onto the tool registry row."""
        from fangorn.roots.mlops.capabilities._dynamic import (
            build_capability_tool as _build_capability_tool,
        )

        predict = MagicMock()
        tool = _build_capability_tool(sample_capability, predict, MagicMock())
        assert tool.meta == {"fangorn": {"workspace_id": "ws-A"}}


class TestHandlerReordersKwargsToSchema:
    """The capability handler dispatches through the transport registry.
    For ``kind=tabular`` the transport reorders kwargs against
    ``input_schema["properties"]`` before wrapping as KServe v1
    ``instances`` — sklearn rejects predictions whose feature order
    differs from training-time. These tests assert against the wire
    body the client receives (``body=`` kwarg), which is what the
    transport produced.
    """

    @pytest.mark.asyncio
    async def test_kwargs_arrive_reordered_against_schema(self):
        from fangorn.roots.mlops.capabilities._dynamic import (
            build_capability_tool as _build_capability_tool,
        )
        from fangorn.roots.mlops.capabilities.store import Capability

        cap = Capability(
            id="cap-reorder",
            workspace_id="ws-A",
            name="classify_weather",
            endpoint_name="mlops-serve-classify-weather",
            model_name="ws_A__classify_weather",
            model_ref=None,
            description="d",
            instructions="i",
            # MLflow signature order. Anything outside this order is drift.
            input_schema={
                "type": "object",
                "properties": {
                    "temperature": {"type": "number"},
                    "humidity": {"type": "integer"},
                    "wind_speed": {"type": "number"},
                    "pressure": {"type": "integer"},
                },
                "required": [
                    "temperature",
                    "humidity",
                    "wind_speed",
                    "pressure",
                ],
            },
            output_schema={},
            dataset_ids=[],
        )

        predict = MagicMock()
        predict.predict = AsyncMock(return_value={"predictions": ["clear"]})

        verifier = MagicMock()
        verifier.verify_belongs_to = AsyncMock()

        tool = _build_capability_tool(cap, predict, verifier)

        # Caller sends the four features in a deliberately-wrong order
        # (alphabetical), matching what we observed on the wire when
        # tests hit the gateway.
        with patch(
            "fangorn.roots.mlops.capabilities._dynamic.require_request_context",
            return_value=MagicMock(),
        ):
            await tool.fn(
                MagicMock(),
                humidity=45,
                pressure=1013,
                wind_speed=12.5,
                temperature=22.1,
            )

        predict.predict.assert_awaited_once()
        # The wire body is ``{"instances": [{col: [val], ...}]}``;
        # the inner dict keys should be ordered per schema.
        body = predict.predict.await_args.kwargs["body"]
        row = body["instances"][0]
        assert list(row.keys()) == [
            "temperature",
            "humidity",
            "wind_speed",
            "pressure",
        ], (
            f"Transport did not reorder to schema order. "
            f"Got: {list(row.keys())}. Expected: temperature, humidity, "
            "wind_speed, pressure."
        )

    @pytest.mark.asyncio
    async def test_extra_kwargs_outside_schema_preserved_but_at_end(self):
        """If a caller sends a field the schema doesn't know about,
        we don't drop it — KServe becomes the authoritative validator.
        But extras land after the schema's ordered columns so sklearn
        still sees the ordered prefix first."""
        from fangorn.roots.mlops.capabilities._dynamic import (
            build_capability_tool as _build_capability_tool,
        )
        from fangorn.roots.mlops.capabilities.store import Capability

        cap = Capability(
            id="cap-extra",
            workspace_id="ws-A",
            name="classify_weather",
            endpoint_name="mlops-serve-classify-weather",
            model_name="m",
            model_ref=None,
            description="d",
            instructions="i",
            input_schema={
                "type": "object",
                "properties": {
                    "temperature": {"type": "number"},
                    "humidity": {"type": "integer"},
                },
            },
            output_schema={},
            dataset_ids=[],
        )

        predict = MagicMock()
        predict.predict = AsyncMock(return_value={"predictions": ["x"]})
        verifier = MagicMock()
        verifier.verify_belongs_to = AsyncMock()

        tool = _build_capability_tool(cap, predict, verifier)

        with patch(
            "fangorn.roots.mlops.capabilities._dynamic.require_request_context",
            return_value=MagicMock(),
        ):
            await tool.fn(
                MagicMock(),
                mystery_field=99,
                humidity=45,
                temperature=22.1,
            )

        body = predict.predict.await_args.kwargs["body"]
        row = body["instances"][0]
        assert list(row.keys()) == ["temperature", "humidity", "mystery_field"]

    @pytest.mark.asyncio
    async def test_empty_schema_falls_back_to_caller_order(self):
        """Capabilities registered without a schema (empty properties)
        have nothing to anchor against — pass through caller order."""
        from fangorn.roots.mlops.capabilities._dynamic import (
            build_capability_tool as _build_capability_tool,
        )
        from fangorn.roots.mlops.capabilities.store import Capability

        cap = Capability(
            id="cap-noschema",
            workspace_id="ws-A",
            name="classify_weather",
            endpoint_name="mlops-serve-classify-weather",
            model_name="m",
            model_ref=None,
            description="d",
            instructions="i",
            input_schema={"type": "object", "properties": {}},
            output_schema={},
            dataset_ids=[],
        )

        predict = MagicMock()
        predict.predict = AsyncMock(return_value={"predictions": ["x"]})
        verifier = MagicMock()
        verifier.verify_belongs_to = AsyncMock()

        tool = _build_capability_tool(cap, predict, verifier)

        with patch(
            "fangorn.roots.mlops.capabilities._dynamic.require_request_context",
            return_value=MagicMock(),
        ):
            await tool.fn(MagicMock(), b=2, a=1)

        body = predict.predict.await_args.kwargs["body"]
        row = body["instances"][0]
        assert list(row.keys()) == ["b", "a"]


class TestRegisterUnregister:
    def test_register_installs_into_tool_manager(self, sample_capability):
        from fangorn.roots.mlops.capabilities._dynamic import (
            register_capability_tool as _register_capability_tool,
        )
        from fangorn.roots.mlops.capabilities._dynamic import (
            unregister_capability_tool as _unregister_capability_tool,
        )
        from fangorn.roots.mlops.capabilities.app import app

        predict = MagicMock()
        # Clean slate for this test
        app._tool_manager._tools.pop(sample_capability.name, None)

        _register_capability_tool(app, sample_capability, predict, MagicMock())
        assert sample_capability.name in app._tool_manager._tools
        assert (
            app._tool_manager._tools[sample_capability.name].name
            == sample_capability.name
        )

        _unregister_capability_tool(app, sample_capability.name)
        assert sample_capability.name not in app._tool_manager._tools


class TestRebuildFromStore:
    @pytest.mark.asyncio
    async def test_rebuild_registers_every_row(self, sample_capability):
        from fangorn.roots.mlops.capabilities._dynamic import (
            rebuild_tools_from_store as _rebuild_tools_from_store,
        )
        from fangorn.roots.mlops.capabilities.app import app

        other = sample_capability.model_copy(
            update={"name": "classify_ship", "id": "cap-2"}
        )

        store = MagicMock()
        store.list_all = AsyncMock(return_value=[sample_capability, other])

        # Verifier says every ISVC still belongs to its claimed workspace.
        verifier = MagicMock()
        verifier.verify_belongs_to = AsyncMock()

        # Clean slate
        app._tool_manager._tools.pop(sample_capability.name, None)
        app._tool_manager._tools.pop(other.name, None)

        count = await _rebuild_tools_from_store(app, store, MagicMock(), verifier)
        assert count == 2
        assert sample_capability.name in app._tool_manager._tools
        assert other.name in app._tool_manager._tools

    @pytest.mark.asyncio
    async def test_rebuild_skips_capability_whose_isvc_was_deleted(
        self, sample_capability
    ):
        """If the ISVC was deleted while the pod was down, the row
        rehydrates but we refuse to expose a tool pointing at an
        endpoint that no longer belongs to the claimed workspace.
        This is the startup equivalent of the register-time smoke
        test — don't ship broken tools."""
        from fangorn.roots.mlops.capabilities._dynamic import (
            rebuild_tools_from_store as _rebuild_tools_from_store,
        )
        from fangorn.roots.mlops.capabilities.app import app
        from fangorn.roots.mlops.capabilities.clients.verifier import (
            EndpointVerificationError,
        )

        alive = sample_capability
        dead = sample_capability.model_copy(
            update={
                "name": "dead_capability",
                "id": "cap-dead",
                "endpoint_name": "mlops-serve-dead",
            }
        )

        store = MagicMock()
        store.list_all = AsyncMock(return_value=[alive, dead])

        async def _verify(endpoint: str, _ws: str):
            if endpoint == dead.endpoint_name:
                raise EndpointVerificationError("ISVC not found")

        verifier = MagicMock()
        verifier.verify_belongs_to = AsyncMock(side_effect=_verify)

        app._tool_manager._tools.pop(alive.name, None)
        app._tool_manager._tools.pop(dead.name, None)

        count = await _rebuild_tools_from_store(app, store, MagicMock(), verifier)
        assert count == 1
        assert alive.name in app._tool_manager._tools
        assert dead.name not in app._tool_manager._tools


class TestListCapabilitiesHandler:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("is_ready", "healthy"),
        [
            (AsyncMock(return_value=True), True),
            (AsyncMock(return_value=False), False),
            (AsyncMock(side_effect=RuntimeError("k8s down")), None),
        ],
        ids=["ready", "not-ready", "unknown"],
    )
    async def test_healthy_is_whether_the_endpoint_is_ready(
        self, sample_capability, is_ready, healthy
    ):
        import json as _json

        from fangorn.roots.mlops.capabilities.app import app as _app
        from fangorn.roots.mlops.capabilities.tools.list_capabilities import (
            list_capabilities,
        )

        store = MagicMock()
        store.list_for_workspace = AsyncMock(return_value=[sample_capability])
        _app.state.store = store
        _app.state.predict = MagicMock()
        _app.state.verifier = MagicMock(is_ready=is_ready)
        _app.state.xylem_refresh = MagicMock()

        with patch(
            "fangorn.heartwood.mcp.tool.get_worker_context",
            return_value=WorkerContext(
                workspace_id="ws-A", tool_call_id="tc", request_context=MagicMock()
            ),
        ):
            result = await list_capabilities(ctx=MagicMock())

        (item,) = _json.loads(result[0].text)
        assert item["healthy"] is healthy
        is_ready.assert_awaited_once_with(sample_capability.endpoint_name)


class TestListCapabilityVersionsHandler:
    @staticmethod
    async def _list(store, name):
        from fangorn.roots.mlops.capabilities.app import app as _app
        from fangorn.roots.mlops.capabilities.tools.list_capability_versions import (
            list_capability_versions,
        )

        _app.state.store = store
        _app.state.predict = MagicMock()
        _app.state.verifier = MagicMock()
        _app.state.xylem_refresh = MagicMock()
        with patch(
            "fangorn.heartwood.mcp.tool.get_worker_context",
            return_value=WorkerContext(
                workspace_id="ws-A", tool_call_id="tc", request_context=MagicMock()
            ),
        ):
            return await list_capability_versions(ctx=MagicMock(), name=name)

    @pytest.mark.asyncio
    async def test_lists_the_versions_as_the_store_orders_them(self, sample_capability):
        import json as _json

        from fangorn.roots.mlops.capabilities.store import (
            CapabilityVersion,
            VersionState,
        )

        versions = [
            CapabilityVersion(
                id=f"v-{n}",
                capability_id=sample_capability.id,
                version=n,
                state=state,
                info=sample_capability.to_info().model_copy(
                    update={"endpoint_name": f"ep-{n}"}
                ),
            )
            for n, state in ((2, VersionState.ACTIVE), (1, VersionState.RETIRED))
        ]
        store = MagicMock(
            get=AsyncMock(return_value=sample_capability),
            list_versions=AsyncMock(return_value=versions),
        )

        result = await self._list(store, "predict-trajectory")

        items = _json.loads(result[0].text)
        assert [
            (i["version"], i["state"], i["info"]["endpoint_name"]) for i in items
        ] == [
            (2, "active", "ep-2"),
            (1, "retired", "ep-1"),
        ]
        store.list_versions.assert_awaited_once_with("ws-A", "predict_trajectory")

    @pytest.mark.asyncio
    async def test_a_rollback_lists_the_version_it_restored_and_why(
        self, sample_capability
    ):
        import json as _json

        from fangorn.roots.mlops.capabilities.store import (
            CapabilityVersion,
            VersionState,
        )

        rollback = CapabilityVersion(
            id="v-3",
            capability_id=sample_capability.id,
            version=3,
            state=VersionState.ACTIVE,
            info=sample_capability.to_info(),
            rolled_back_from="v-1",
            rolled_back_from_version=1,
            rollback_reason="v2 misclassifies storms",
        )
        store = MagicMock(
            get=AsyncMock(return_value=sample_capability),
            list_versions=AsyncMock(return_value=[rollback]),
        )

        result = await self._list(store, "predict-trajectory")

        [item] = _json.loads(result[0].text)
        assert (
            item["rolled_back_from"],
            item["rolled_back_from_version"],
            item["rollback_reason"],
        ) == ("v-1", 1, "v2 misclassifies storms")

    @pytest.mark.asyncio
    async def test_an_unknown_capability_is_not_found(self):
        from mcp.shared.exceptions import McpError

        store = MagicMock(get=AsyncMock(return_value=None), list_versions=AsyncMock())

        with pytest.raises(McpError) as raised:
            await self._list(store, "nope")

        assert raised.value.error.data["error_code"] == "TOOL_NOT_FOUND"
        store.list_versions.assert_not_awaited()


class TestRegisterCapabilityHandler:
    @pytest.mark.asyncio
    async def test_orders_persist_register_refresh(self, sample_capability):
        """The three steps must run in order: upsert → local register → refresh.

        Ordering is load-bearing: if refresh ran before local register,
        Xylem's re-introspection would see a stale tool list.
        """
        from fangorn.roots.mlops.capabilities._dynamic import register_capability_tool
        from fangorn.roots.mlops.capabilities.app import app as _app
        from fangorn.roots.mlops.capabilities.tools.register_capability import (
            register_capability,
        )

        # Shared call log to assert ordering
        call_log: list[str] = []

        store = MagicMock()

        async def _upsert(ws, info, *, expected, smoke_test):
            call_log.append("upsert")
            return sample_capability.model_copy(update={"version": 1})

        store.upsert = AsyncMock(side_effect=_upsert)
        store.get = AsyncMock(return_value=None)
        store.name_taken_elsewhere = AsyncMock(return_value=False)

        xylem = MagicMock()

        async def _refresh(
            server_id,
            auth_headers,
            *,
            operation="publish",
            capability=None,
            listed=None,
        ):
            call_log.append("refresh")
            return True

        xylem.refresh_self = AsyncMock(side_effect=_refresh)

        _app.state.store = store
        _app.state.predict = MagicMock(
            predict=AsyncMock(return_value={"predictions": [1.0]})
        )
        _app.state.verifier = MagicMock()
        _app.state.xylem_refresh = xylem

        # Patch _register_capability_tool to log its order
        real_register = register_capability_tool  # re-exported for test compatibility

        def _tracked_register(app, cap, predict, verifier):
            call_log.append("local_register")
            real_register(app, cap, predict, verifier)

        ctx = MagicMock()
        ctx.request_id = "rq-1"

        rc = MagicMock()
        rc.workspace_id = "ws-A"
        rc.to_headers.return_value = {"Authorization": "Bearer t"}

        with (
            patch(
                "fangorn.heartwood.mcp.tool.get_worker_context",
                return_value=WorkerContext(
                    workspace_id=rc.workspace_id,
                    tool_call_id="tc-test",
                    request_context=rc,
                ),
            ),
            patch(
                "fangorn.roots.mlops.capabilities.tools.register_capability.register_capability_tool",
                _tracked_register,
            ),
        ):
            result = await register_capability(
                ctx=ctx,
                name="predict_trajectory",
                endpoint_name="mlops-serve-predict-trajectory",
                model_name="predict_trajectory",
                description="Predicts trajectory.",
                instructions="Use ais_positions.",
                input_schema={
                    "type": "object",
                    "properties": {"speed": {"type": "number"}},
                },
                output_schema={"type": "object", "properties": {}},
                dataset_ids=["ds-ais"],
                kind=CapabilityKind.TABULAR,
                sample_input=None,
                model_ref=None,
                eval_metrics=None,
                candidate=False,
                provenance=None,
                rolled_back_from=None,
                rollback_reason=None,
            )

        assert call_log == ["upsert", "local_register", "refresh"]
        assert xylem.refresh_self.await_args.kwargs["listed"] is True

        import json as _json

        payload = _json.loads(result[0].text)
        assert payload["status"] == "registered"
        assert payload["version"] == 1
        assert payload["discoverable"] is True
        assert "discoverability_warning" not in payload

    @pytest.mark.asyncio
    async def test_hyphenated_name_canonicalized_to_underscores(
        self, sample_capability
    ):
        """A hyphenated name is folded to underscores so it can't collide with
        an underscore twin under Strands' '-'/'_' tool-name equivalence (the
        bug that crashed the chat agent loading both 'weather-classifier' and
        'weather_classifier')."""
        from fangorn.roots.mlops.capabilities.app import app as _app
        from fangorn.roots.mlops.capabilities.tools.register_capability import (
            register_capability,
        )

        store = MagicMock()
        store.get = AsyncMock(return_value=None)
        store.name_taken_elsewhere = AsyncMock(return_value=False)
        store.upsert = AsyncMock(return_value=sample_capability)
        _app.state.store = store
        predict = MagicMock()
        predict.predict = AsyncMock(return_value={"prediction": "ok"})
        _app.state.predict = predict
        _app.state.verifier = MagicMock()
        _app.state.verifier.verify_belongs_to = AsyncMock()
        _app.state.xylem_refresh = MagicMock()
        _app.state.xylem_refresh.refresh_self = AsyncMock(return_value=True)

        ctx = MagicMock()
        rc = MagicMock()
        rc.workspace_id = "ws-A"
        rc.to_headers.return_value = {}

        with (
            patch(
                "fangorn.heartwood.mcp.tool.get_worker_context",
                return_value=WorkerContext(
                    workspace_id="ws-A", tool_call_id="tc", request_context=rc
                ),
            ),
            patch(
                "fangorn.roots.mlops.capabilities.tools.register_capability.register_capability_tool"
            ),
        ):
            await register_capability(
                ctx=ctx,
                name="weather-classifier",  # hyphen
                endpoint_name="mlops-serve-weather",
                model_name="weather_classifier",
                description="Classifies weather.",
                instructions="Use it.",
                input_schema={
                    "type": "object",
                    "properties": {"x": {"type": "number"}},
                },
                output_schema={"type": "object", "properties": {}},
                dataset_ids=["ds-w"],
                kind=CapabilityKind.TABULAR,
                sample_input=None,
                model_ref=None,
                eval_metrics=None,
                candidate=False,
                provenance=None,
                rolled_back_from=None,
                rollback_reason=None,
            )

        # Both the existing-row lookup and the persisted CapabilityInfo use the
        # canonical underscore form — so a later 'weather_classifier' register
        # updates this row in place instead of creating a colliding tool.
        assert store.get.await_args[0][1] == "weather_classifier"
        persisted = store.upsert.await_args[0][1]
        assert persisted.name == "weather_classifier"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("length", "refused"),
        [(MAX_CAPABILITY_NAME_LENGTH, False), (MAX_CAPABILITY_NAME_LENGTH + 1, True)],
    )
    async def test_a_name_the_gateway_cannot_list_is_refused(
        self, sample_capability, length, refused
    ):
        """'roots-mlops-capabilities_<name>' must fit the gateway's 64-character
        tool-name limit, which it enforces by dropping the tool silently."""
        from contextlib import nullcontext

        from mcp.shared.exceptions import McpError

        from fangorn.roots.mlops.capabilities.app import app as _app
        from fangorn.roots.mlops.capabilities.tools.register_capability import (
            register_capability,
        )

        store = MagicMock()
        store.get = AsyncMock(return_value=None)
        store.name_taken_elsewhere = AsyncMock(return_value=False)
        store.upsert = AsyncMock(return_value=sample_capability)
        _app.state.store = store
        _app.state.predict = MagicMock(
            predict=AsyncMock(return_value={"predictions": [1.0]})
        )
        _app.state.verifier = MagicMock()
        _app.state.xylem_refresh = MagicMock(refresh_self=AsyncMock(return_value=True))

        rc = MagicMock()
        rc.workspace_id = "ws-A"
        rc.to_headers.return_value = {}

        with (
            patch(
                "fangorn.heartwood.mcp.tool.get_worker_context",
                return_value=WorkerContext(
                    workspace_id="ws-A", tool_call_id="tc", request_context=rc
                ),
            ),
            patch(
                "fangorn.roots.mlops.capabilities.tools.register_capability.register_capability_tool"
            ),
            (
                pytest.raises(McpError, match=f"at most {MAX_CAPABILITY_NAME_LENGTH}")
                if refused
                else nullcontext()
            ),
        ):
            await register_capability(
                ctx=MagicMock(),
                name="c" * length,
                endpoint_name="mlops-serve-c",
                model_name="m",
                description="d",
                instructions="i",
                input_schema={
                    "type": "object",
                    "properties": {"speed": {"type": "number"}},
                },
                output_schema={"type": "object", "properties": {}},
                dataset_ids=[],
                kind=CapabilityKind.TABULAR,
                sample_input=None,
                model_ref=None,
                eval_metrics=None,
                candidate=False,
                provenance=None,
                rolled_back_from=None,
                rollback_reason=None,
            )

        assert store.upsert.called is not refused

    @pytest.mark.asyncio
    async def test_refresh_failure_does_not_break_registration(self, sample_capability):
        """If the Xylem publish raises, the capability is still registered but
        reported as not discoverable. Nothing re-introspects a self-publishing
        server on a timer, so the failure is surfaced rather than swallowed as
        a silent success."""
        from fangorn.roots.mlops.capabilities.app import app as _app
        from fangorn.roots.mlops.capabilities.tools.register_capability import (
            register_capability,
        )

        store = MagicMock()
        store.upsert = AsyncMock(return_value=sample_capability)
        store.get = AsyncMock(return_value=None)
        store.name_taken_elsewhere = AsyncMock(return_value=False)

        xylem = MagicMock()
        xylem.refresh_self = AsyncMock(side_effect=RuntimeError("xylem down"))

        _app.state.store = store
        _app.state.predict = MagicMock(
            predict=AsyncMock(return_value={"predictions": [1.0]})
        )
        _app.state.verifier = MagicMock()
        _app.state.xylem_refresh = xylem

        ctx = MagicMock()
        rc = MagicMock()
        rc.workspace_id = "ws-A"
        rc.to_headers.return_value = {}

        with (
            patch(
                "fangorn.heartwood.mcp.tool.get_worker_context",
                return_value=WorkerContext(
                    workspace_id=rc.workspace_id,
                    tool_call_id="tc-test",
                    request_context=rc,
                ),
            ),
        ):
            result = await register_capability(
                ctx=ctx,
                name="predict_trajectory",
                endpoint_name="ep",
                model_name="m",
                description="d",
                instructions="i",
                input_schema={
                    "type": "object",
                    "properties": {"speed": {"type": "number"}},
                },
                output_schema={"type": "object", "properties": {}},
                dataset_ids=[],
                kind=CapabilityKind.TABULAR,
                sample_input=None,
                model_ref=None,
                eval_metrics=None,
                candidate=False,
                provenance=None,
                rolled_back_from=None,
                rollback_reason=None,
            )

        import json as _json

        payload = _json.loads(result[0].text)
        assert payload["status"] == "registered"
        assert payload["discoverable"] is False
        assert "discoverability_warning" in payload

    @pytest.mark.asyncio
    async def test_stamps_registered_label_on_the_isvc(self, sample_capability):
        """The handler stamps the reaper-exemption label, keyed on the
        persisted row's endpoint_name — that's what keeps a live capability's
        healthy, old ISVC from being reaped as an orphan."""
        from fangorn.roots.mlops.capabilities.app import app as _app
        from fangorn.roots.mlops.capabilities.tools.register_capability import (
            register_capability,
        )

        store = MagicMock()
        store.upsert = AsyncMock(return_value=sample_capability)
        store.get = AsyncMock(return_value=None)
        store.name_taken_elsewhere = AsyncMock(return_value=False)

        _app.state.store = store
        _app.state.predict = MagicMock(
            predict=AsyncMock(return_value={"predictions": [1.0]})
        )
        _app.state.verifier = MagicMock()
        _app.state.xylem_refresh = MagicMock(refresh_self=AsyncMock(return_value=True))

        ctx = MagicMock()
        rc = MagicMock()
        rc.workspace_id = "ws-A"
        rc.to_headers.return_value = {}

        with patch(
            "fangorn.heartwood.mcp.tool.get_worker_context",
            return_value=WorkerContext(
                workspace_id=rc.workspace_id,
                tool_call_id="tc-test",
                request_context=rc,
            ),
        ):
            await register_capability(
                ctx=ctx,
                name="predict_trajectory",
                endpoint_name="ep",
                model_name="m",
                description="d",
                instructions="i",
                input_schema={
                    "type": "object",
                    "properties": {"speed": {"type": "number"}},
                },
                output_schema={"type": "object", "properties": {}},
                dataset_ids=[],
                kind=CapabilityKind.TABULAR,
                sample_input=None,
                model_ref=None,
                eval_metrics=None,
                candidate=False,
                provenance=None,
                rolled_back_from=None,
                rollback_reason=None,
            )

    @pytest.mark.asyncio
    async def test_eval_metrics_round_trip_to_response(self, sample_capability):
        """The agent calls RegisterCapability twice — once to publish, once
        again with ``eval_metrics=`` to attach holdout scores. The
        second call's response carries the persisted metrics so the
        caller can confirm the shape that landed."""
        import json

        from fangorn.roots.mlops.capabilities.app import app as _app
        from fangorn.roots.mlops.capabilities.tools.register_capability import (
            register_capability,
        )

        cap_with_metrics = sample_capability.model_copy(
            update={"eval_metrics": {"accuracy": 0.91, "f1": 0.88}}
        )

        store = MagicMock()
        store.upsert = AsyncMock(return_value=cap_with_metrics)
        store.get = AsyncMock(return_value=sample_capability)  # re-registration

        _app.state.store = store
        _app.state.predict = MagicMock()
        _app.state.verifier = MagicMock()
        _app.state.xylem_refresh = MagicMock()
        _app.state.xylem_refresh.refresh_self = AsyncMock(return_value=True)

        ctx = MagicMock()
        rc = MagicMock()
        rc.workspace_id = "ws-A"
        rc.to_headers.return_value = {}

        with (
            patch(
                "fangorn.heartwood.mcp.tool.get_worker_context",
                return_value=WorkerContext(
                    workspace_id=rc.workspace_id,
                    tool_call_id="tc-test",
                    request_context=rc,
                ),
            ),
        ):
            result = await register_capability(
                ctx=ctx,
                name="predict_trajectory",
                endpoint_name="mlops-serve-predict-trajectory",
                model_name="predict_trajectory",
                description="Predicts trajectory.",
                instructions="Use ais_positions.",
                input_schema={"type": "object", "properties": {}},
                output_schema={"type": "object", "properties": {}},
                dataset_ids=["ds-ais"],
                kind=CapabilityKind.TABULAR,
                sample_input=None,
                model_ref=None,
                eval_metrics={"accuracy": 0.91, "f1": 0.88},
                candidate=False,
                provenance=None,
                rolled_back_from=None,
                rollback_reason=None,
            )

        payload = json.loads(result[0].text)
        assert payload["eval_metrics"] == {"accuracy": 0.91, "f1": 0.88}
        persisted = store.upsert.await_args.args[1]
        assert persisted.eval_metrics == {"accuracy": 0.91, "f1": 0.88}

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("model_ref", "kept"),
        [("runs:/r1/model", {"accuracy": 0.88}), ("runs:/r2/model", None)],
        ids=["same-model", "other-model"],
    )
    async def test_omitted_eval_metrics_carry_forward_only_for_the_same_model(
        self, sample_capability, model_ref, kept
    ):
        """On the same endpoint, re-registering without ``eval_metrics`` keeps
        them while ``model_ref`` is unchanged, since they still describe the
        model serving; another model has none."""
        from fangorn.roots.mlops.capabilities.app import app as _app
        from fangorn.roots.mlops.capabilities.tools.register_capability import (
            register_capability,
        )

        existing_with_metrics = sample_capability.model_copy(
            update={"eval_metrics": {"accuracy": 0.88}, "model_ref": "runs:/r1/model"}
        )

        store = MagicMock()
        store.upsert = AsyncMock(return_value=existing_with_metrics)
        store.get = AsyncMock(return_value=existing_with_metrics)

        _app.state.store = store
        _app.state.predict = MagicMock()
        _app.state.verifier = MagicMock()
        _app.state.xylem_refresh = MagicMock()
        _app.state.xylem_refresh.refresh_self = AsyncMock(return_value=True)

        ctx = MagicMock()
        rc = MagicMock()
        rc.workspace_id = "ws-A"
        rc.to_headers.return_value = {}

        with (
            patch(
                "fangorn.heartwood.mcp.tool.get_worker_context",
                return_value=WorkerContext(
                    workspace_id=rc.workspace_id,
                    tool_call_id="tc-test",
                    request_context=rc,
                ),
            ),
        ):
            await register_capability(
                ctx=ctx,
                name="predict_trajectory",
                endpoint_name="mlops-serve-predict-trajectory",
                model_name="predict_trajectory",
                description="Updated description.",
                instructions="Updated instructions.",
                input_schema={"type": "object", "properties": {}},
                output_schema={"type": "object", "properties": {}},
                dataset_ids=["ds-ais"],
                kind=CapabilityKind.TABULAR,
                sample_input=None,
                model_ref=model_ref,
                eval_metrics=None,
                candidate=False,
                provenance=None,
                rolled_back_from=None,
                rollback_reason=None,
            )

        persisted = store.upsert.await_args.args[1]
        assert persisted.eval_metrics == kept


class TestRegisterTimeSmokeTest:
    """The register handler fires a predict call with a schema-derived
    sample before persisting. If KServe rejects the sample, the whole
    registration fails — we refuse to ship a capability that can't
    serve its own schema."""

    @pytest.mark.asyncio
    async def test_smoke_failure_blocks_persistence(self, sample_capability):
        from fangorn.roots.mlops.capabilities.app import app as _app
        from fangorn.roots.mlops.capabilities.tools.register_capability import (
            register_capability,
        )

        store = MagicMock()
        store.upsert = AsyncMock(return_value=sample_capability)
        store.get = AsyncMock(return_value=None)
        store.name_taken_elsewhere = AsyncMock(return_value=False)
        xylem = MagicMock()
        xylem.refresh_self = AsyncMock(return_value=True)

        # Predict returns a non-2xx — real drift (the endpoint is
        # reachable but rejects the schema-derived sample). Unreachable
        # endpoints (DNS, connect refused) take a different path; see
        # ``test_unreachable_endpoint_skips_smoke_but_registers``.
        import httpx as _httpx

        predict = MagicMock()
        req = _httpx.Request("POST", "http://x")
        resp = _httpx.Response(500, text='{"error": "boom"}', request=req)
        predict.predict = AsyncMock(
            side_effect=_httpx.HTTPStatusError("boom", request=req, response=resp)
        )

        _app.state.store = store
        _app.state.predict = predict
        _app.state.verifier = MagicMock()
        _app.state.xylem_refresh = xylem

        ctx = MagicMock()
        rc = MagicMock()
        rc.workspace_id = "ws-A"
        rc.to_headers.return_value = {}

        with (
            patch(
                "fangorn.heartwood.mcp.tool.get_worker_context",
                return_value=WorkerContext(
                    workspace_id=rc.workspace_id,
                    tool_call_id="tc-test",
                    request_context=rc,
                ),
            ),
            pytest.raises(Exception),  # McpError from _raise_tool_error
        ):
            await register_capability(
                ctx=ctx,
                name="predict_trajectory",
                endpoint_name="mlops-serve-predict-trajectory",
                model_name="m",
                description="d",
                instructions="i",
                input_schema={
                    "type": "object",
                    "properties": {"speed": {"type": "number"}},
                    "required": ["speed"],
                },
                output_schema={},
                dataset_ids=[],
                kind=CapabilityKind.TABULAR,
                sample_input=None,
                model_ref=None,
                eval_metrics=None,
                candidate=False,
                provenance=None,
                rolled_back_from=None,
                rollback_reason=None,
            )

        # Persist never ran.
        store.upsert.assert_not_called()
        # Xylem refresh never ran either.
        xylem.refresh_self.assert_not_called()

    @pytest.mark.asyncio
    async def test_output_contract_violation_blocks_persistence(
        self, sample_capability
    ):
        """A reachable endpoint answering with something other than its
        declared output_schema (score vectors for a label classifier) is
        refused, and the error names the mismatch for the building agent."""
        from mcp.shared.exceptions import McpError

        from fangorn.roots.mlops.capabilities.app import app as _app
        from fangorn.roots.mlops.capabilities.tools.register_capability import (
            register_capability,
        )

        store = MagicMock()
        store.upsert = AsyncMock(return_value=sample_capability)
        store.get = AsyncMock(return_value=None)
        store.name_taken_elsewhere = AsyncMock(return_value=False)
        xylem = MagicMock()
        xylem.refresh_self = AsyncMock(return_value=True)
        predict = MagicMock()
        predict.predict = AsyncMock(
            return_value={"predictions": [[0.9997, 0.0002, 0.0001]]}
        )

        _app.state.store = store
        _app.state.predict = predict
        _app.state.verifier = MagicMock()
        _app.state.xylem_refresh = xylem

        rc = MagicMock()
        rc.workspace_id = "ws-A"
        rc.to_headers.return_value = {}

        with (
            patch(
                "fangorn.heartwood.mcp.tool.get_worker_context",
                return_value=WorkerContext(
                    workspace_id=rc.workspace_id,
                    tool_call_id="tc-test",
                    request_context=rc,
                ),
            ),
            pytest.raises(McpError) as exc_info,
        ):
            await register_capability(
                ctx=MagicMock(),
                name="weather_classifier",
                endpoint_name="mlops-serve-weather-classifier",
                model_name="m",
                description="d",
                instructions="i",
                input_schema={
                    "type": "object",
                    "properties": {"temperature": {"type": "number"}},
                },
                output_schema={
                    "type": "object",
                    "properties": {
                        "predictions": {
                            "type": "array",
                            "items": {"enum": ["clear", "rain", "storm"]},
                        }
                    },
                },
                dataset_ids=[],
                kind=CapabilityKind.TABULAR,
                sample_input=None,
                model_ref=None,
                eval_metrics=None,
                candidate=False,
                provenance=None,
                rolled_back_from=None,
                rollback_reason=None,
            )

        assert "output_schema" in str(exc_info.value)
        store.upsert.assert_not_called()
        xylem.refresh_self.assert_not_called()

    @pytest.mark.asyncio
    async def test_tabular_schema_without_properties_is_refused(
        self, sample_capability
    ):
        from mcp.shared.exceptions import McpError

        from fangorn.roots.mlops.capabilities.app import app as _app
        from fangorn.roots.mlops.capabilities.tools.register_capability import (
            register_capability,
        )

        store = MagicMock()
        store.upsert = AsyncMock(return_value=sample_capability)
        store.get = AsyncMock(return_value=None)
        store.name_taken_elsewhere = AsyncMock(return_value=False)
        xylem = MagicMock()
        xylem.refresh_self = AsyncMock(return_value=True)
        predict = MagicMock()
        predict.predict = AsyncMock()

        _app.state.store = store
        _app.state.predict = predict
        _app.state.verifier = MagicMock()
        _app.state.xylem_refresh = xylem

        ctx = MagicMock()
        rc = MagicMock()
        rc.workspace_id = "ws-A"
        rc.to_headers.return_value = {}

        with (
            patch(
                "fangorn.heartwood.mcp.tool.get_worker_context",
                return_value=WorkerContext(
                    workspace_id=rc.workspace_id,
                    tool_call_id="tc-test",
                    request_context=rc,
                ),
            ),
            pytest.raises(McpError, match="no properties"),
        ):
            await register_capability(
                ctx=ctx,
                name="predict_trajectory",
                endpoint_name="mlops-serve-predict-trajectory",
                model_name="m",
                description="d",
                instructions="i",
                input_schema={"type": "object", "properties": {}},
                output_schema={},
                dataset_ids=[],
                kind=CapabilityKind.TABULAR,
                sample_input=None,
                model_ref=None,
                eval_metrics=None,
                candidate=False,
                provenance=None,
                rolled_back_from=None,
                rollback_reason=None,
            )

        predict.predict.assert_not_called()
        store.upsert.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_text_capability_without_properties_is_smoke_tested(
        self, sample_capability
    ):
        from fangorn.roots.mlops.capabilities.app import app as _app
        from fangorn.roots.mlops.capabilities.tools.register_capability import (
            register_capability,
        )

        store = MagicMock()
        store.upsert = AsyncMock(return_value=sample_capability)
        store.get = AsyncMock(return_value=None)
        store.name_taken_elsewhere = AsyncMock(return_value=False)
        predict = MagicMock()
        predict.predict = AsyncMock(return_value={"predictions": ["positive"]})

        _app.state.store = store
        _app.state.predict = predict
        _app.state.verifier = MagicMock()
        _app.state.xylem_refresh = MagicMock(refresh_self=AsyncMock(return_value=True))

        rc = MagicMock()
        rc.workspace_id = "ws-A"
        rc.to_headers.return_value = {}

        with (
            patch(
                "fangorn.heartwood.mcp.tool.get_worker_context",
                return_value=WorkerContext(
                    workspace_id="ws-A", tool_call_id="tc", request_context=rc
                ),
            ),
            patch(
                "fangorn.roots.mlops.capabilities.tools.register_capability.register_capability_tool"
            ),
        ):
            await register_capability(
                ctx=MagicMock(),
                name="classify_sentiment",
                endpoint_name="mlops-serve-sentiment",
                model_name="m",
                description="d",
                instructions="i",
                input_schema={"type": "object", "properties": {}},
                output_schema={},
                dataset_ids=[],
                kind=CapabilityKind.TEXT,
                sample_input=None,
                model_ref=None,
                eval_metrics=None,
                candidate=False,
                provenance=None,
                rolled_back_from=None,
                rollback_reason=None,
            )

        predict.predict.assert_awaited_once()
        store.upsert.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_smoke_success_attaches_report_to_response(self, sample_capability):
        """On success, the response includes the smoke report so the
        building agent sees confirmation the endpoint actually scored."""
        from fangorn.roots.mlops.capabilities.app import app as _app
        from fangorn.roots.mlops.capabilities.tools.register_capability import (
            register_capability,
        )

        store = MagicMock()
        store.upsert = AsyncMock(return_value=sample_capability)
        store.get = AsyncMock(return_value=None)
        store.name_taken_elsewhere = AsyncMock(return_value=False)
        xylem = MagicMock()
        xylem.refresh_self = AsyncMock(return_value=True)
        predict = MagicMock()
        predict.predict = AsyncMock(return_value={"predictions": ["clear"]})

        _app.state.store = store
        _app.state.predict = predict
        _app.state.verifier = MagicMock()
        _app.state.xylem_refresh = xylem

        ctx = MagicMock()
        rc = MagicMock()
        rc.workspace_id = "ws-A"
        rc.to_headers.return_value = {}

        with (
            patch(
                "fangorn.heartwood.mcp.tool.get_worker_context",
                return_value=WorkerContext(
                    workspace_id=rc.workspace_id,
                    tool_call_id="tc-test",
                    request_context=rc,
                ),
            ),
        ):
            result = await register_capability(
                ctx=ctx,
                name="predict_trajectory",
                endpoint_name="mlops-serve-predict-trajectory",
                model_name="m",
                description="d",
                instructions="i",
                input_schema={
                    "type": "object",
                    "properties": {"speed": {"type": "number"}},
                    "required": ["speed"],
                },
                output_schema={},
                dataset_ids=[],
                kind=CapabilityKind.TABULAR,
                sample_input=None,
                model_ref=None,
                eval_metrics=None,
                candidate=False,
                provenance=None,
                rolled_back_from=None,
                rollback_reason=None,
            )

        import json as _json

        body = _json.loads(result[0].text)
        assert body["status"] == "registered"
        assert body["created"] is True
        assert store.upsert.await_args.kwargs["expected"] is None
        assert body["smoke_test"]["ok"] is True
        assert body["smoke_test"]["sample_sent"] == {"speed": 0.0}
        # The new version records the report it was registered with.
        assert store.upsert.await_args.kwargs["smoke_test"] == body["smoke_test"]

    @pytest.mark.asyncio
    async def test_unreachable_endpoint_with_absent_isvc_is_refused(
        self, sample_capability, monkeypatch
    ):
        monkeypatch.setattr(
            "fangorn.roots.mlops.capabilities._dynamic.asyncio.sleep",
            AsyncMock(),
        )
        from mcp.shared.exceptions import McpError

        from fangorn.roots.mlops.capabilities.app import app as _app
        from fangorn.roots.mlops.capabilities.tools.register_capability import (
            register_capability,
        )

        store = MagicMock()
        store.upsert = AsyncMock(return_value=sample_capability)
        store.get = AsyncMock(return_value=None)
        store.name_taken_elsewhere = AsyncMock(return_value=False)
        xylem = MagicMock()
        xylem.refresh_self = AsyncMock(return_value=True)

        import httpx as _httpx

        predict = MagicMock()
        req = _httpx.Request("POST", "http://x")
        predict.predict = AsyncMock(
            side_effect=_httpx.ConnectError(
                "[Errno -2] Name or service not known", request=req
            )
        )

        _app.state.store = store
        _app.state.predict = predict
        _app.state.verifier = MagicMock()
        # ISVC genuinely absent (stub name).
        _app.state.verifier.isvc_exists = AsyncMock(return_value=False)
        _app.state.xylem_refresh = xylem

        ctx = MagicMock()
        rc = MagicMock()
        rc.workspace_id = "ws-A"
        rc.to_headers.return_value = {}

        with (
            patch(
                "fangorn.heartwood.mcp.tool.get_worker_context",
                return_value=WorkerContext(
                    workspace_id=rc.workspace_id,
                    tool_call_id="tc-test",
                    request_context=rc,
                ),
            ),
            pytest.raises(McpError) as raised,
        ):
            await register_capability(
                ctx=ctx,
                name="predict_trajectory",
                endpoint_name="mlops-serve-absent",
                model_name="m",
                description="d",
                instructions="i",
                input_schema={
                    "type": "object",
                    "properties": {"speed": {"type": "number"}},
                    "required": ["speed"],
                },
                output_schema={},
                dataset_ids=[],
                kind=CapabilityKind.TABULAR,
                sample_input=None,
                model_ref=None,
                eval_metrics=None,
                candidate=False,
                provenance=None,
                rolled_back_from=None,
                rollback_reason=None,
            )

        import json as _json

        error = _json.loads(raised.value.error.message)
        assert error["error_code"] == "CAPABILITY_NOT_READY"
        assert "was not registered" in error["message"]
        store.upsert.assert_not_awaited()
        xylem.refresh_self.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_unreachable_but_isvc_present_fails_registration(
        self, sample_capability
    ):
        """An unreachable endpoint whose ISVC EXISTS is a deployed-but-not-
        serving predictor (CrashLoopBackOff) — registering it would yield a
        capability that looks healthy but fails every invocation. Refuse."""
        from mcp.shared.exceptions import McpError

        from fangorn.roots.mlops.capabilities.app import app as _app
        from fangorn.roots.mlops.capabilities.tools.register_capability import (
            register_capability,
        )

        store = MagicMock()
        store.upsert = AsyncMock(return_value=sample_capability)
        store.get = AsyncMock(return_value=None)
        store.name_taken_elsewhere = AsyncMock(return_value=False)

        import httpx as _httpx

        predict = MagicMock()
        req = _httpx.Request("POST", "http://x")
        predict.predict = AsyncMock(
            side_effect=_httpx.ConnectError("connection refused", request=req)
        )

        _app.state.store = store
        _app.state.predict = predict
        _app.state.verifier = MagicMock()
        # ISVC is present but the predictor isn't serving → CrashLoop.
        _app.state.verifier.isvc_exists = AsyncMock(return_value=True)
        _app.state.xylem_refresh = MagicMock(refresh_self=AsyncMock(return_value=True))

        ctx = MagicMock()
        rc = MagicMock()
        rc.workspace_id = "ws-A"
        rc.to_headers.return_value = {}

        with (
            patch(
                "fangorn.heartwood.mcp.tool.get_worker_context",
                return_value=WorkerContext(
                    workspace_id="ws-A", tool_call_id="tc", request_context=rc
                ),
            ),
            pytest.raises(McpError, match="CrashLoop|not serving|EXISTS") as raised,
        ):
            await register_capability(
                ctx=ctx,
                name="predict_trajectory",
                endpoint_name="mlops-serve-crashlooping",
                model_name="m",
                description="d",
                instructions="i",
                input_schema={
                    "type": "object",
                    "properties": {"speed": {"type": "number"}},
                    "required": ["speed"],
                },
                output_schema={},
                dataset_ids=[],
                kind=CapabilityKind.TABULAR,
                sample_input=None,
                model_ref=None,
                eval_metrics=None,
                candidate=False,
                provenance=None,
                rolled_back_from=None,
                rollback_reason=None,
            )

        # A broken endpoint must NOT be persisted.
        store.upsert.assert_not_awaited()
        # A predictor that crash-loops is the deployed code's failure.
        assert raised.value.error.data["error_code"] == "INVOCATION_ERROR"

    @pytest.mark.asyncio
    async def test_reregister_skips_smoke_and_succeeds_even_if_unreachable(
        self, sample_capability
    ):
        """A re-registration (existing row) must NOT re-run the smoke test. The
        capability was validated on first register; re-blocking it when the
        endpoint is momentarily unreachable (or the agent already deleted it)
        turned an idempotent re-register into an error the agent retried in a
        loop until the build timed out. Re-register is idempotent success."""
        import json as _json

        from fangorn.roots.mlops.capabilities.app import app as _app
        from fangorn.roots.mlops.capabilities.tools.register_capability import (
            register_capability,
        )

        store = MagicMock()
        store.upsert = AsyncMock(return_value=sample_capability)
        store.get = AsyncMock(return_value=sample_capability)  # existing row

        import httpx as _httpx

        # Predict would fail (endpoint gone) — but smoke must be skipped entirely.
        predict = MagicMock()
        predict.predict = AsyncMock(
            side_effect=_httpx.ConnectError(
                "refused", request=_httpx.Request("POST", "http://x")
            )
        )
        verifier = MagicMock()
        verifier.invalidate = MagicMock()
        # If smoke ran, it would consult isvc_exists; assert it never does.
        verifier.isvc_exists = AsyncMock(return_value=True)

        _app.state.store = store
        _app.state.predict = predict
        _app.state.verifier = verifier
        _app.state.xylem_refresh = MagicMock(refresh_self=AsyncMock(return_value=True))

        ctx = MagicMock()
        rc = MagicMock()
        rc.workspace_id = "ws-A"
        rc.to_headers.return_value = {}

        with (
            patch(
                "fangorn.heartwood.mcp.tool.get_worker_context",
                return_value=WorkerContext(
                    workspace_id="ws-A", tool_call_id="tc", request_context=rc
                ),
            ),
            patch(
                "fangorn.roots.mlops.capabilities.tools.register_capability.register_capability_tool"
            ),
        ):
            result = await register_capability(
                ctx=ctx,
                name="predict_trajectory",
                endpoint_name="mlops-serve-predict-trajectory",
                model_name="m",
                description="d",
                instructions="i",
                input_schema={
                    "type": "object",
                    "properties": {"speed": {"type": "number"}},
                    "required": ["speed"],
                },
                output_schema={},
                dataset_ids=[],
                kind=CapabilityKind.TABULAR,
                sample_input=None,
                model_ref=None,
                eval_metrics=None,
                candidate=False,
                provenance=None,
                rolled_back_from=None,
                rollback_reason=None,
            )

        body = _json.loads(result[0].text)
        assert body["status"] == "registered"
        # Smoke skipped on re-register → no smoke_test report, no isvc probe.
        assert "smoke_test" not in body
        verifier.isvc_exists.assert_not_awaited()
        predict.predict.assert_not_awaited()
        store.upsert.assert_awaited_once()
        assert store.upsert.await_args.kwargs["smoke_test"] is None

    @staticmethod
    def _wire_app(predict):
        """Point the app at mocks and return (store, xylem)."""
        from fangorn.roots.mlops.capabilities.app import app as _app

        store = MagicMock()
        store.get = AsyncMock(return_value=None)
        store.name_taken_elsewhere = AsyncMock(return_value=False)
        xylem = MagicMock()
        xylem.refresh_self = AsyncMock(return_value=True)

        _app.state.store = store
        _app.state.predict = predict
        _app.state.verifier = MagicMock()
        _app.state.verifier.isvc_exists = AsyncMock(return_value=True)
        _app.state.xylem_refresh = xylem
        return store, xylem

    DATASET_REF_SCHEMA = {
        "type": "object",
        "properties": {"dataset": {"type": "object"}},
        "required": ["dataset"],
    }

    @pytest.mark.asyncio
    async def test_dataset_ref_capability_without_a_sample_is_refused(
        self, sample_capability
    ):
        import json

        from mcp.shared.exceptions import McpError

        from fangorn.roots.mlops.capabilities.tools.register_capability import (
            register_capability,
        )

        predict = MagicMock()
        predict.predict = AsyncMock()
        store, _ = self._wire_app(predict)
        store.upsert = AsyncMock(return_value=sample_capability)

        ctx = MagicMock()
        rc = MagicMock()
        rc.workspace_id = "ws-A"
        rc.to_headers.return_value = {}

        with (
            patch(
                "fangorn.heartwood.mcp.tool.get_worker_context",
                return_value=WorkerContext(
                    workspace_id=rc.workspace_id,
                    tool_call_id="tc-test",
                    request_context=rc,
                ),
            ),
            pytest.raises(McpError) as raised,
        ):
            await register_capability(
                ctx=ctx,
                name="classify_vessel_behavior",
                endpoint_name="mlops-serve-classify-vessel-behavior",
                model_name="m",
                description="d",
                instructions="i",
                input_schema=self.DATASET_REF_SCHEMA,
                output_schema={},
                dataset_ids=[],
                kind=CapabilityKind.COMPUTE,
                sample_input=None,
                model_ref=None,
                eval_metrics=None,
                candidate=False,
                provenance=None,
                rolled_back_from=None,
                rollback_reason=None,
            )

        error = json.loads(raised.value.error.message)
        assert error["error_code"] == "VALIDATION_ERROR"
        assert 'sample_input={"dataset": <dataset handle>}' in error["message"]
        predict.predict.assert_not_awaited()
        store.upsert.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_dataset_ref_reregister_on_same_endpoint_needs_no_sample(
        self, sample_capability
    ):
        from fangorn.roots.mlops.capabilities.tools.register_capability import (
            register_capability,
        )

        existing = sample_capability.model_copy(
            update={"input_schema": self.DATASET_REF_SCHEMA}
        )
        predict = MagicMock()
        predict.predict = AsyncMock()
        store, _ = self._wire_app(predict)
        store.get = AsyncMock(return_value=existing)
        store.upsert = AsyncMock(return_value=existing)

        ctx = MagicMock()
        rc = MagicMock()
        rc.workspace_id = "ws-A"
        rc.to_headers.return_value = {}

        with (
            patch(
                "fangorn.heartwood.mcp.tool.get_worker_context",
                return_value=WorkerContext(
                    workspace_id=rc.workspace_id,
                    tool_call_id="tc-test",
                    request_context=rc,
                ),
            ),
            patch(
                "fangorn.roots.mlops.capabilities.tools.register_capability.register_capability_tool"
            ),
        ):
            await register_capability(
                ctx=ctx,
                name=existing.name,
                endpoint_name=existing.endpoint_name,
                model_name="m",
                description="d",
                instructions="i",
                input_schema=None,
                output_schema=None,
                dataset_ids=[],
                kind=None,
                sample_input=None,
                model_ref=None,
                eval_metrics=None,
                candidate=False,
                provenance=None,
                rolled_back_from=None,
                rollback_reason=None,
            )

        predict.predict.assert_not_awaited()
        store.upsert.assert_awaited_once()

    # The bucket/prefix the sample_input handle must sit under. Registration now
    # workspace-checks sample_input, so a test handle needs a configured
    # boundary to be inside of.
    DATA_BUCKET = "fangorn-test"
    DATA_PREFIX = "xylem"

    @staticmethod
    def _in_workspace(workspace_id: str = "ws-A") -> str:
        cls = TestRegisterTimeSmokeTest
        return f"s3://{cls.DATA_BUCKET}/{cls.DATA_PREFIX}/{workspace_id}/tracks.parquet"

    @staticmethod
    def _data_config():
        """Patch the app config so the workspace data boundary resolves."""
        return patch(
            "fangorn.roots.mlops.capabilities.app.config",
            MagicMock(
                s3_bucket=TestRegisterTimeSmokeTest.DATA_BUCKET,
                data_prefix=TestRegisterTimeSmokeTest.DATA_PREFIX,
                s3_prefix="roots-mlops-capabilities",
                smoke_ready_timeout=1,
                smoke_poll_interval=0.01,
            ),
        )

    @pytest.mark.asyncio
    async def test_a_supplied_sample_restores_the_smoke_test(self, sample_capability):
        """With a real handle there IS something to send, so verify again.

        The handle reaches the endpoint carrying a presigned URL: the predictor
        role holds no read on the data prefix, so the smoke test has to grant
        the read it is asking the endpoint to perform.
        """
        import json as _json

        from fangorn.roots.mlops.capabilities.tools.register_capability import (
            register_capability,
        )

        predict = MagicMock()
        predict.predict = AsyncMock(
            return_value={"predictions": [{"behavior": "fish"}]}
        )
        store, _ = self._wire_app(predict)
        store.upsert = AsyncMock(return_value=sample_capability)

        sample = {"dataset": {"location": self._in_workspace()}}

        async def fake_presign(payload, *, allowed_prefix, **kwargs):
            return {
                key: (
                    {**value, "url": "https://signed"} if "location" in value else value
                )
                for key, value in payload.items()
            }

        ctx = MagicMock()
        rc = MagicMock()
        rc.workspace_id = "ws-A"
        rc.to_headers.return_value = {}

        with (
            self._data_config(),
            patch(
                "fangorn.roots.mlops.capabilities.tools.register_capability.presign_dataset_refs",
                side_effect=fake_presign,
            ),
            patch(
                "fangorn.heartwood.mcp.tool.get_worker_context",
                return_value=WorkerContext(
                    workspace_id=rc.workspace_id,
                    tool_call_id="tc-test",
                    request_context=rc,
                ),
            ),
        ):
            result = await register_capability(
                ctx=ctx,
                name="classify_vessel_behavior",
                endpoint_name="mlops-serve-classify-vessel-behavior",
                model_name="m",
                description="d",
                instructions="i",
                input_schema=self.DATASET_REF_SCHEMA,
                output_schema={},
                dataset_ids=[],
                kind=CapabilityKind.COMPUTE,
                sample_input=sample,
                model_ref=None,
                eval_metrics=None,
                candidate=False,
                provenance=None,
                rolled_back_from=None,
                rollback_reason=None,
            )

        predict.predict.assert_awaited_once()
        # The handle reaches the endpoint verbatim — compute is a passthrough —
        # plus the grant it needs to read the location.
        sent = predict.predict.await_args.kwargs["body"]["instances"][0]
        assert sent["dataset"]["location"] == self._in_workspace()
        assert sent["dataset"]["url"] == "https://signed"
        assert _json.loads(result[0].text)["smoke_test"]["ok"] is True

    @pytest.mark.asyncio
    async def test_the_persisted_sample_keeps_no_presigned_url(self, sample_capability):
        """The row stores the unsigned handle.

        A stored URL would expire long before the next re-register read it back,
        and would outlive the workspace check that authorised it — so the signed
        copy exists only for the duration of the smoke call.
        """
        from fangorn.roots.mlops.capabilities.tools.register_capability import (
            register_capability,
        )

        predict = MagicMock()
        predict.predict = AsyncMock(return_value={"predictions": [{"b": "fish"}]})
        store, _ = self._wire_app(predict)
        store.upsert = AsyncMock(return_value=sample_capability)

        sample = {"dataset": {"location": self._in_workspace()}}

        async def fake_presign(payload, *, allowed_prefix, **kwargs):
            return {
                key: {**value, "url": "https://signed"}
                for key, value in payload.items()
            }

        ctx = MagicMock()
        rc = MagicMock()
        rc.workspace_id = "ws-A"
        rc.to_headers.return_value = {}

        with (
            self._data_config(),
            patch(
                "fangorn.roots.mlops.capabilities.tools.register_capability.presign_dataset_refs",
                side_effect=fake_presign,
            ),
            patch(
                "fangorn.heartwood.mcp.tool.get_worker_context",
                return_value=WorkerContext(
                    workspace_id=rc.workspace_id,
                    tool_call_id="tc-test",
                    request_context=rc,
                ),
            ),
        ):
            await register_capability(
                ctx=ctx,
                name="classify_vessel_behavior",
                endpoint_name="mlops-serve-classify-vessel-behavior",
                model_name="m",
                description="d",
                instructions="i",
                input_schema=self.DATASET_REF_SCHEMA,
                output_schema={},
                dataset_ids=[],
                kind=CapabilityKind.COMPUTE,
                sample_input=sample,
                model_ref=None,
                eval_metrics=None,
                candidate=False,
                provenance=None,
                rolled_back_from=None,
                rollback_reason=None,
            )

        persisted = store.upsert.await_args.args[1]
        assert persisted.sample_input == {"dataset": {"location": self._in_workspace()}}
        assert "url" not in persisted.sample_input["dataset"]

    @pytest.mark.asyncio
    async def test_refuses_a_sample_input_from_another_workspace(
        self, sample_capability
    ):
        """sample_input is agent-supplied and gets presigned for the smoke test.

        Unchecked, it would be a read primitive for anything in the bucket: the
        agent names a location, registration signs it, and the endpoint fetches
        it. So it takes the same workspace check an invocation takes — before
        anything is signed or sent.
        """
        from fangorn.roots.mlops.capabilities.tools.register_capability import (
            register_capability,
        )

        predict = MagicMock()
        predict.predict = AsyncMock()  # must never be reached
        store, _ = self._wire_app(predict)
        store.upsert = AsyncMock(return_value=sample_capability)

        ctx = MagicMock()
        rc = MagicMock()
        rc.workspace_id = "ws-A"
        rc.to_headers.return_value = {}

        with (
            self._data_config(),
            patch(
                "fangorn.roots.mlops.capabilities.tools.register_capability.presign_dataset_refs"
            ) as presign,
            patch(
                "fangorn.heartwood.mcp.tool.get_worker_context",
                return_value=WorkerContext(
                    workspace_id=rc.workspace_id,
                    tool_call_id="tc-test",
                    request_context=rc,
                ),
            ),
            pytest.raises(Exception, match="outside"),
        ):
            await register_capability(
                ctx=ctx,
                name="classify_vessel_behavior",
                endpoint_name="mlops-serve-classify-vessel-behavior",
                model_name="m",
                description="d",
                instructions="i",
                input_schema=self.DATASET_REF_SCHEMA,
                output_schema={},
                dataset_ids=[],
                kind=CapabilityKind.COMPUTE,
                sample_input={"dataset": {"location": self._in_workspace("ws-B")}},
                model_ref=None,
                eval_metrics=None,
                candidate=False,
                provenance=None,
                rolled_back_from=None,
                rollback_reason=None,
            )

        presign.assert_not_called()
        predict.predict.assert_not_awaited()
        store.upsert.assert_not_awaited()


class TestRetrainInPlace:
    """A re-registration that moves to a new endpoint is checked before the row
    changes, so a broken retrain leaves the working capability in place, and a
    good one retires the endpoint it moved off."""

    RETRAINED = "mlops-serve-predict-trajectory-v2"

    @classmethod
    def _install(cls, sample_capability, predict, *, others=()):
        import httpx as _httpx

        from fangorn.roots.mlops.capabilities.app import app as _app

        retrained = sample_capability.model_copy(
            update={"endpoint_name": cls.RETRAINED}
        )
        store = MagicMock()
        store.get = AsyncMock(return_value=sample_capability)
        store.upsert = AsyncMock(return_value=retrained)
        store.endpoint_users = AsyncMock(return_value=[o.name for o in others])
        _app.state.store = store
        _app.state.predict = predict
        _app.state.verifier = MagicMock()
        # The retrained endpoint has no InferenceService, as the K8s API reports.
        req = _httpx.Request("GET", "http://k8s")
        _app.state.verifier.get_workspace_id = AsyncMock(
            side_effect=_httpx.HTTPStatusError(
                "404", request=req, response=_httpx.Response(404, request=req)
            )
        )
        _app.state.verifier.isvc_exists = AsyncMock(return_value=False)
        _app.state.verifier.delete_inference_service = AsyncMock(return_value=True)
        _app.state.xylem_refresh = MagicMock(refresh_self=AsyncMock(return_value=True))
        return store, _app.state.verifier

    async def _retrain(self):
        from fangorn.roots.mlops.capabilities.tools.register_capability import (
            register_capability,
        )

        rc = MagicMock(workspace_id="ws-A")
        rc.to_headers.return_value = {}
        with (
            patch(
                "fangorn.heartwood.mcp.tool.get_worker_context",
                return_value=WorkerContext(
                    workspace_id="ws-A", tool_call_id="tc", request_context=rc
                ),
            ),
            patch(
                "fangorn.roots.mlops.capabilities.tools.register_capability.register_capability_tool"
            ),
        ):
            return await register_capability(
                ctx=MagicMock(),
                name="predict_trajectory",
                endpoint_name=self.RETRAINED,
                model_name="m",
                description="d",
                instructions="i",
                input_schema={
                    "type": "object",
                    "properties": {"speed": {"type": "number"}},
                    "required": ["speed"],
                },
                output_schema={},
                dataset_ids=[],
                kind=CapabilityKind.TABULAR,
                sample_input=None,
                model_ref=None,
                eval_metrics=None,
                candidate=False,
                provenance=None,
                rolled_back_from=None,
                rollback_reason=None,
            )

    @pytest.mark.asyncio
    async def test_a_retrained_endpoint_that_scores_replaces_the_old_one(
        self, sample_capability
    ):
        import json as _json

        predict = MagicMock(predict=AsyncMock(return_value={"predictions": [1.0]}))
        store, verifier = self._install(sample_capability, predict)

        body = _json.loads((await self._retrain())[0].text)

        assert body["smoke_test"]["ok"] is True
        assert body["created"] is False
        assert body["replaced_endpoint"] == sample_capability.endpoint_name
        assert body["replaced_endpoint_drain_seconds"] == 900.0
        assert "replaced_endpoint_warning" not in body
        store.upsert.assert_awaited_once()
        assert store.upsert.await_args.kwargs["expected"] == sample_capability
        # It drains like a published version's; the reaper deletes it later.
        verifier.delete_inference_service.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_retrain_does_not_inherit_the_old_models_metrics(
        self, sample_capability
    ):
        predict = MagicMock(predict=AsyncMock(return_value={"predictions": [1.0]}))
        store, _ = self._install(
            sample_capability.model_copy(update={"eval_metrics": {"accuracy": 0.9}}),
            predict,
        )

        await self._retrain()

        assert store.upsert.await_args.args[1].eval_metrics is None

    @pytest.mark.asyncio
    async def test_a_retrain_that_loses_a_race_changes_nothing(self, sample_capability):
        from mcp.shared.exceptions import McpError

        predict = MagicMock(predict=AsyncMock(return_value={"predictions": [1.0]}))
        store, verifier = self._install(sample_capability, predict)
        store.upsert.return_value = None

        with pytest.raises(McpError, match="another request"):
            await self._retrain()

        verifier.delete_inference_service.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_with_the_reaper_off_the_old_endpoint_is_left_to_the_caller(
        self, sample_capability, monkeypatch
    ):
        import json as _json

        from fangorn.roots.mlops.capabilities.app import config

        monkeypatch.setattr(config, "reaper_enabled", False)
        predict = MagicMock(predict=AsyncMock(return_value={"predictions": [1.0]}))
        _, verifier = self._install(sample_capability, predict)

        body = _json.loads((await self._retrain())[0].text)

        assert "DeleteEndpoint" in body["replaced_endpoint_warning"]
        verifier.delete_inference_service.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("failure", ["rejects-the-sample", "absent"])
    async def test_a_retrained_endpoint_that_fails_leaves_the_row_alone(
        self, sample_capability, failure
    ):
        import httpx as _httpx
        from mcp.shared.exceptions import McpError

        req = _httpx.Request("POST", "http://x")
        error = (
            _httpx.HTTPStatusError(
                "boom", request=req, response=_httpx.Response(500, request=req)
            )
            if failure == "rejects-the-sample"
            else _httpx.ConnectError("Name or service not known", request=req)
        )
        store, verifier = self._install(
            sample_capability, MagicMock(predict=AsyncMock(side_effect=error))
        )

        with pytest.raises(McpError) as raised:
            await self._retrain()

        store.upsert.assert_not_awaited()
        verifier.delete_inference_service.assert_not_awaited()
        # A missing endpoint ran no predictor code, so it is not an invocation
        # error the way a rejected sample is.
        assert raised.value.error.data["error_code"] == (
            "INVOCATION_ERROR"
            if failure == "rejects-the-sample"
            else "CAPABILITY_NOT_READY"
        )


class TestInstructionWarnings:
    """The server nudges agents toward structured instructions without
    blocking registration when they skip it."""

    @pytest.mark.asyncio
    async def test_unstructured_instructions_emit_warning(self, sample_capability):
        from fangorn.roots.mlops.capabilities.app import app as _app
        from fangorn.roots.mlops.capabilities.tools.register_capability import (
            register_capability,
        )

        store = MagicMock()
        store.upsert = AsyncMock(return_value=sample_capability)
        store.get = AsyncMock(return_value=None)
        store.name_taken_elsewhere = AsyncMock(return_value=False)
        xylem = MagicMock()
        xylem.refresh_self = AsyncMock(return_value=True)

        _app.state.store = store
        _app.state.predict = MagicMock(
            predict=AsyncMock(return_value={"predictions": [1.0]})
        )
        _app.state.verifier = MagicMock()
        _app.state.xylem_refresh = xylem

        ctx = MagicMock()
        rc = MagicMock()
        rc.workspace_id = "ws-A"
        rc.to_headers.return_value = {}

        with (
            patch(
                "fangorn.heartwood.mcp.tool.get_worker_context",
                return_value=WorkerContext(
                    workspace_id=rc.workspace_id,
                    tool_call_id="tc-test",
                    request_context=rc,
                ),
            ),
        ):
            result = await register_capability(
                ctx=ctx,
                name="predict_trajectory",
                endpoint_name="mlops-serve-predict-trajectory",
                model_name="predict_trajectory",
                description="predict things",
                # Unstructured — no canonical sections.
                instructions="Just use the dataset. Good luck.",
                input_schema={
                    "type": "object",
                    "properties": {"speed": {"type": "number"}},
                },
                output_schema={"type": "object", "properties": {}},
                dataset_ids=[],
                kind=CapabilityKind.TABULAR,
                sample_input=None,
                model_ref=None,
                eval_metrics=None,
                candidate=False,
                provenance=None,
                rolled_back_from=None,
                rollback_reason=None,
            )

        import json as _json

        payload = _json.loads(result[0].text)
        assert payload["status"] == "registered"
        warnings = payload.get("instruction_warnings")
        assert warnings is not None, (
            "Server must surface a missing-sections advisory when the "
            "agent sends unstructured instructions"
        )
        assert set(warnings["missing_sections"]) == {
            "Data sources",
            "Preprocessing",
            "Invocation",
            "Caveats",
        }

    @pytest.mark.asyncio
    async def test_structured_instructions_emit_no_warning(self, sample_capability):
        from fangorn.roots.mlops.capabilities.app import app as _app
        from fangorn.roots.mlops.capabilities.tools.register_capability import (
            register_capability,
        )

        store = MagicMock()
        store.upsert = AsyncMock(return_value=sample_capability)
        store.get = AsyncMock(return_value=None)
        store.name_taken_elsewhere = AsyncMock(return_value=False)
        xylem = MagicMock()
        xylem.refresh_self = AsyncMock(return_value=True)

        _app.state.store = store
        _app.state.predict = MagicMock(
            predict=AsyncMock(return_value={"predictions": [1.0]})
        )
        _app.state.verifier = MagicMock()
        _app.state.xylem_refresh = xylem

        ctx = MagicMock()
        rc = MagicMock()
        rc.workspace_id = "ws-A"
        rc.to_headers.return_value = {}

        structured = (
            "## Data sources\nais_positions_hourly supplies speed/course.\n"
            "## Preprocessing\nfillna(0); no scaling.\n"
            "## Invocation\nRealtime-first; Spark UDF for batch.\n"
            "## Caveats\nTrained 2024H2."
        )

        with (
            patch(
                "fangorn.heartwood.mcp.tool.get_worker_context",
                return_value=WorkerContext(
                    workspace_id=rc.workspace_id,
                    tool_call_id="tc-test",
                    request_context=rc,
                ),
            ),
        ):
            result = await register_capability(
                ctx=ctx,
                name="predict_trajectory",
                endpoint_name="mlops-serve-predict-trajectory",
                model_name="predict_trajectory",
                description="predict things",
                instructions=structured,
                input_schema={
                    "type": "object",
                    "properties": {"speed": {"type": "number"}},
                },
                output_schema={"type": "object", "properties": {}},
                dataset_ids=[],
                kind=CapabilityKind.TABULAR,
                sample_input=None,
                model_ref=None,
                eval_metrics=None,
                candidate=False,
                provenance=None,
                rolled_back_from=None,
                rollback_reason=None,
            )

        import json as _json

        payload = _json.loads(result[0].text)
        assert payload["status"] == "registered"
        assert "instruction_warnings" not in payload

    @pytest.mark.asyncio
    async def test_failed_publish_marks_capability_not_discoverable(
        self, sample_capability
    ):
        """A publish that never lands is surfaced, not reported as plain success.

        ``refresh_self`` returns False after its retries, so the capability is
        registered but not yet discoverable — the response must say so rather
        than claim success for an invisible tool.
        """
        from fangorn.roots.mlops.capabilities.app import app as _app
        from fangorn.roots.mlops.capabilities.tools.register_capability import (
            register_capability,
        )

        store = MagicMock()
        store.upsert = AsyncMock(return_value=sample_capability)
        store.get = AsyncMock(return_value=None)
        store.name_taken_elsewhere = AsyncMock(return_value=False)
        xylem = MagicMock()
        xylem.refresh_self = AsyncMock(return_value=False)

        _app.state.store = store
        _app.state.predict = MagicMock(
            predict=AsyncMock(return_value={"predictions": [1.0]})
        )
        _app.state.verifier = MagicMock()
        _app.state.xylem_refresh = xylem

        ctx = MagicMock()
        rc = MagicMock()
        rc.workspace_id = "ws-A"
        rc.to_headers.return_value = {}

        with (
            patch(
                "fangorn.heartwood.mcp.tool.get_worker_context",
                return_value=WorkerContext(
                    workspace_id=rc.workspace_id,
                    tool_call_id="tc-test",
                    request_context=rc,
                ),
            ),
        ):
            result = await register_capability(
                ctx=ctx,
                name="predict_trajectory",
                endpoint_name="mlops-serve-predict-trajectory",
                model_name="predict_trajectory",
                description="predict things",
                instructions=(
                    "## Data sources\nx\n## Preprocessing\ny\n"
                    "## Invocation\nz\n## Caveats\nw"
                ),
                input_schema={
                    "type": "object",
                    "properties": {"speed": {"type": "number"}},
                },
                output_schema={"type": "object", "properties": {}},
                dataset_ids=[],
                kind=CapabilityKind.TABULAR,
                sample_input=None,
                model_ref=None,
                eval_metrics=None,
                candidate=False,
                provenance=None,
                rolled_back_from=None,
                rollback_reason=None,
            )

        import json as _json

        payload = _json.loads(result[0].text)
        assert payload["status"] == "registered"
        assert payload["discoverable"] is False
        assert "discoverability_warning" in payload


class TestDeleteCapabilityHandler:
    @pytest.mark.asyncio
    async def test_deletes_row_and_tool(self, sample_capability):
        from fangorn.roots.mlops.capabilities import server as srv
        from fangorn.roots.mlops.capabilities._dynamic import register_capability_tool
        from fangorn.roots.mlops.capabilities.app import app as _app
        from fangorn.roots.mlops.capabilities.tools.delete_capability import (
            delete_capability,
        )

        store = MagicMock()
        store.get = AsyncMock(return_value=sample_capability)
        store.delete = AsyncMock(return_value=True)
        store.endpoint_users = AsyncMock(return_value=[])
        xylem = MagicMock()
        xylem.refresh_self = AsyncMock(return_value=True)

        verifier = MagicMock()
        verifier.invalidate = MagicMock()
        verifier.delete_inference_service = AsyncMock(return_value=True)

        _app.state.store = store
        _app.state.predict = MagicMock()
        _app.state.verifier = verifier
        _app.state.xylem_refresh = xylem

        # Pre-seed the MCP tool so we can confirm it's removed.
        register_capability_tool(srv.app, sample_capability, MagicMock(), MagicMock())
        assert sample_capability.name in _app._tool_manager._tools

        ctx = MagicMock()
        rc = MagicMock()
        rc.workspace_id = "ws-A"
        rc.to_headers.return_value = {}

        with (
            patch(
                "fangorn.heartwood.mcp.tool.get_worker_context",
                return_value=WorkerContext(
                    workspace_id=rc.workspace_id,
                    tool_call_id="tc-test",
                    request_context=rc,
                ),
            ),
        ):
            result = await delete_capability(
                ctx=ctx,
                name=sample_capability.name,
            )

        import json as _json

        payload = _json.loads(result[0].text)
        assert payload["status"] == "deleted"
        assert payload["dropped_from_gateway"] is True
        assert "dropped_from_gateway_warning" not in payload
        assert "endpoint_warning" not in payload
        assert xylem.refresh_self.await_args.kwargs["listed"] is False
        assert sample_capability.name not in _app._tool_manager._tools
        store.delete.assert_awaited_once_with("ws-A", sample_capability.name)
        # The backing endpoint is torn down (workspace-guarded) so it doesn't
        # leak a Running predictor pod.
        verifier.delete_inference_service.assert_awaited_once_with(
            sample_capability.endpoint_name, "ws-A"
        )

    @pytest.mark.asyncio
    async def test_endpoint_teardown_failure_is_not_fatal(self, sample_capability):
        """The capability row is already gone; a KServe error (or workspace
        mismatch) tearing down the endpoint must NOT fail the delete. The
        response says the endpoint is still running, since nothing else will
        remove a registered one."""
        from fangorn.roots.mlops.capabilities import server as srv
        from fangorn.roots.mlops.capabilities._dynamic import register_capability_tool
        from fangorn.roots.mlops.capabilities.app import app as _app
        from fangorn.roots.mlops.capabilities.tools.delete_capability import (
            delete_capability,
        )

        store = MagicMock()
        store.get = AsyncMock(return_value=sample_capability)
        store.delete = AsyncMock(return_value=True)
        store.endpoint_users = AsyncMock(return_value=[])

        verifier = MagicMock()
        verifier.invalidate = MagicMock()
        verifier.delete_inference_service = AsyncMock(
            side_effect=RuntimeError("k8s API down")
        )

        _app.state.store = store
        _app.state.predict = MagicMock()
        _app.state.verifier = verifier
        _app.state.xylem_refresh = MagicMock(refresh_self=AsyncMock(return_value=True))

        register_capability_tool(srv.app, sample_capability, MagicMock(), MagicMock())

        ctx = MagicMock()
        rc = MagicMock()
        rc.workspace_id = "ws-A"
        rc.to_headers.return_value = {}

        with patch(
            "fangorn.heartwood.mcp.tool.get_worker_context",
            return_value=WorkerContext(
                workspace_id="ws-A", tool_call_id="tc", request_context=rc
            ),
        ):
            result = await delete_capability(ctx=ctx, name=sample_capability.name)

        import json as _json

        payload = _json.loads(result[0].text)
        assert payload["status"] == "deleted"
        assert "must be deleted" in payload["endpoint_warning"]
        verifier.delete_inference_service.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_an_endpoint_another_capability_uses_is_kept(self, sample_capability):
        from fangorn.roots.mlops.capabilities.app import app as _app
        from fangorn.roots.mlops.capabilities.tools.delete_capability import (
            delete_capability,
        )

        sharer = sample_capability.model_copy(update={"name": "eta_estimate"})
        store = MagicMock()
        store.get = AsyncMock(return_value=sample_capability)
        store.delete = AsyncMock(return_value=True)
        store.endpoint_users = AsyncMock(return_value=[sharer.name])
        verifier = MagicMock(delete_inference_service=AsyncMock(return_value=True))
        _app.state.store = store
        _app.state.predict = MagicMock()
        _app.state.verifier = verifier
        _app.state.xylem_refresh = MagicMock(refresh_self=AsyncMock(return_value=True))
        rc = MagicMock(workspace_id="ws-A")
        rc.to_headers.return_value = {}

        with patch(
            "fangorn.heartwood.mcp.tool.get_worker_context",
            return_value=WorkerContext(
                workspace_id="ws-A", tool_call_id="tc", request_context=rc
            ),
        ):
            result = await delete_capability(
                ctx=MagicMock(), name=sample_capability.name
            )

        import json as _json

        payload = _json.loads(result[0].text)
        assert payload["status"] == "deleted"
        assert "eta_estimate" in payload["endpoint_warning"]
        verifier.delete_inference_service.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_failed_gateway_drop_is_surfaced(self, sample_capability):
        """A drop that never publishes is reported, not swallowed. If the row
        is gone but the gateway still lists the tool, an agent can invoke a
        capability whose backing is deleted — so the response must say the drop
        did not land rather than claim a clean delete."""
        from fangorn.roots.mlops.capabilities import server as srv
        from fangorn.roots.mlops.capabilities._dynamic import register_capability_tool
        from fangorn.roots.mlops.capabilities.app import app as _app
        from fangorn.roots.mlops.capabilities.tools.delete_capability import (
            delete_capability,
        )

        store = MagicMock()
        store.get = AsyncMock(return_value=sample_capability)
        store.delete = AsyncMock(return_value=True)
        store.endpoint_users = AsyncMock(return_value=[])

        verifier = MagicMock()
        verifier.invalidate = MagicMock()
        verifier.delete_inference_service = AsyncMock(return_value=True)

        _app.state.store = store
        _app.state.predict = MagicMock()
        _app.state.verifier = verifier
        _app.state.xylem_refresh = MagicMock(refresh_self=AsyncMock(return_value=False))

        register_capability_tool(srv.app, sample_capability, MagicMock(), MagicMock())

        ctx = MagicMock()
        rc = MagicMock()
        rc.workspace_id = "ws-A"
        rc.to_headers.return_value = {}

        with patch(
            "fangorn.heartwood.mcp.tool.get_worker_context",
            return_value=WorkerContext(
                workspace_id="ws-A", tool_call_id="tc", request_context=rc
            ),
        ):
            result = await delete_capability(ctx=ctx, name=sample_capability.name)

        import json as _json

        payload = _json.loads(result[0].text)
        assert payload["status"] == "deleted"
        assert payload["dropped_from_gateway"] is False
        assert "dropped_from_gateway_warning" in payload

    @pytest.mark.asyncio
    async def test_delete_surfaces_drop_when_refresh_raises(self, sample_capability):
        """If the gateway drop raises, delete still succeeds but reports the drop
        did not land — the except branch must not swallow it into a clean
        delete (mirror of the register raise case)."""
        from fangorn.roots.mlops.capabilities import server as srv
        from fangorn.roots.mlops.capabilities._dynamic import register_capability_tool
        from fangorn.roots.mlops.capabilities.app import app as _app
        from fangorn.roots.mlops.capabilities.tools.delete_capability import (
            delete_capability,
        )

        store = MagicMock()
        store.get = AsyncMock(return_value=sample_capability)
        store.delete = AsyncMock(return_value=True)
        store.endpoint_users = AsyncMock(return_value=[])

        verifier = MagicMock()
        verifier.invalidate = MagicMock()
        verifier.delete_inference_service = AsyncMock(return_value=True)

        _app.state.store = store
        _app.state.predict = MagicMock()
        _app.state.verifier = verifier
        _app.state.xylem_refresh = MagicMock(
            refresh_self=AsyncMock(side_effect=RuntimeError("xylem down"))
        )

        register_capability_tool(srv.app, sample_capability, MagicMock(), MagicMock())

        ctx = MagicMock()
        rc = MagicMock()
        rc.workspace_id = "ws-A"
        rc.to_headers.return_value = {}

        with patch(
            "fangorn.heartwood.mcp.tool.get_worker_context",
            return_value=WorkerContext(
                workspace_id="ws-A", tool_call_id="tc", request_context=rc
            ),
        ):
            result = await delete_capability(ctx=ctx, name=sample_capability.name)

        import json as _json

        payload = _json.loads(result[0].text)
        assert payload["status"] == "deleted"
        assert payload["dropped_from_gateway"] is False
        assert "dropped_from_gateway_warning" in payload

    @pytest.mark.asyncio
    async def test_delete_by_hyphen_finds_canonical_row(self):
        """RegisterCapability folds '-' to '_', so delete must canonicalize the
        same way — otherwise a capability registered as 'weather-classifier'
        (stored 'weather_classifier') could never be deleted by the name the
        caller used, leaking the row + colliding tool."""
        from fangorn.roots.mlops.capabilities.app import app as _app
        from fangorn.roots.mlops.capabilities.tools.delete_capability import (
            delete_capability,
        )

        store = MagicMock()
        store.get = AsyncMock(return_value=None)
        store.name_taken_elsewhere = AsyncMock(return_value=False)
        store.delete = AsyncMock(return_value=True)
        _app.state.store = store
        _app.state.predict = MagicMock()
        _app.state.verifier = MagicMock(invalidate=MagicMock())
        _app.state.xylem_refresh = MagicMock(refresh_self=AsyncMock(return_value=True))

        ctx = MagicMock()
        rc = MagicMock()
        rc.workspace_id = "ws-A"
        rc.to_headers.return_value = {}

        with patch(
            "fangorn.heartwood.mcp.tool.get_worker_context",
            return_value=WorkerContext(
                workspace_id="ws-A", tool_call_id="tc", request_context=rc
            ),
        ):
            await delete_capability(ctx=ctx, name="weather-classifier")  # hyphen

        # Both the lookup and the delete hit the canonical underscore key.
        assert store.get.await_args[0][1] == "weather_classifier"
        store.delete.assert_awaited_once_with("ws-A", "weather_classifier")

    @pytest.mark.asyncio
    async def test_missing_row_raises_tool_not_found(self):
        from mcp.shared.exceptions import McpError

        from fangorn.roots.mlops.capabilities.app import app as _app
        from fangorn.roots.mlops.capabilities.tools.delete_capability import (
            delete_capability,
        )

        store = MagicMock()
        store.get = AsyncMock(return_value=None)
        store.name_taken_elsewhere = AsyncMock(return_value=False)
        store.delete = AsyncMock(return_value=False)

        _app.state.store = store
        _app.state.predict = MagicMock()
        _app.state.verifier = MagicMock()
        _app.state.xylem_refresh = MagicMock(refresh_self=AsyncMock(return_value=True))

        ctx = MagicMock()
        rc = MagicMock()
        rc.workspace_id = "ws-A"
        rc.to_headers.return_value = {}

        with (
            patch(
                "fangorn.heartwood.mcp.tool.get_worker_context",
                return_value=WorkerContext(
                    workspace_id=rc.workspace_id,
                    tool_call_id="tc-test",
                    request_context=rc,
                ),
            ),
            pytest.raises(McpError),
        ):
            await delete_capability(ctx=ctx, name="nope")


class TestInvokeGrantsTheDatasetRead:
    """Invoking a dataset-backed capability mints the read it needs.

    The predictor's role grants no access to the workspace data prefix, so a
    validated location travels with a presigned GET for exactly that object.
    Without it the endpoint refuses its own input — the failure these tests
    guard against is a silent one, since a compute predictor answers 500 rather
    than reporting a permission problem.
    """

    BUCKET = "fangorn-test"
    DATA_PREFIX = "xylem"

    @staticmethod
    def _dataset_capability():
        from fangorn.roots.mlops.capabilities.store import Capability

        return Capability(
            id="cap-dataset",
            workspace_id="ws-A",
            name="classify_vessel_behavior",
            endpoint_name="mlops-serve-classify-vessel-behavior",
            model_name="m",
            model_ref=None,
            description="d",
            instructions="i",
            input_schema={
                "type": "object",
                "properties": {"dataset": {"type": "object"}},
                "required": ["dataset"],
            },
            output_schema={},
            dataset_ids=[],
            kind=CapabilityKind.COMPUTE,
        )

    @classmethod
    def _location(cls, workspace_id: str = "ws-A") -> str:
        return f"s3://{cls.BUCKET}/{cls.DATA_PREFIX}/{workspace_id}/tracks.parquet"

    @classmethod
    def _data_config(cls):
        return patch(
            "fangorn.roots.mlops.capabilities.app.config",
            MagicMock(
                s3_bucket=cls.BUCKET,
                data_prefix=cls.DATA_PREFIX,
                s3_prefix="roots-mlops-capabilities",
            ),
        )

    @pytest.mark.asyncio
    async def test_the_handle_reaches_the_endpoint_with_a_presigned_url(self):
        from fangorn.roots.mlops.capabilities._dynamic import (
            build_capability_tool as _build_capability_tool,
        )

        predict = MagicMock()
        predict.predict = AsyncMock(return_value={"predictions": ["fish"]})
        verifier = MagicMock()
        verifier.verify_belongs_to = AsyncMock()

        seen: dict = {}

        async def fake_presign(payload, *, allowed_prefix, **kwargs):
            seen["allowed_prefix"] = allowed_prefix
            return {
                key: {**value, "url": "https://signed"}
                for key, value in payload.items()
            }

        tool = _build_capability_tool(self._dataset_capability(), predict, verifier)

        with (
            self._data_config(),
            patch(
                "fangorn.roots.mlops.capabilities._dynamic.presign_dataset_refs",
                side_effect=fake_presign,
            ),
            patch(
                "fangorn.roots.mlops.capabilities._dynamic.require_request_context",
                return_value=MagicMock(),
            ),
        ):
            await tool.fn(MagicMock(), dataset={"location": self._location()})

        sent = predict.predict.await_args.kwargs["body"]["instances"][0]
        assert sent["dataset"]["url"] == "https://signed"
        # Signed against the workspace boundary, not the whole bucket.
        assert seen["allowed_prefix"] == f"s3://{self.BUCKET}/{self.DATA_PREFIX}/ws-A"

    @pytest.mark.asyncio
    async def test_a_refused_signature_fails_the_invoke_before_the_endpoint(self):
        """A presign refusal is an access decision, so it must not be swallowed
        into an opaque endpoint 500."""
        from fangorn.roots.mlops.capabilities._dynamic import (
            build_capability_tool as _build_capability_tool,
        )

        predict = MagicMock()
        predict.predict = AsyncMock()  # must never be reached
        verifier = MagicMock()
        verifier.verify_belongs_to = AsyncMock()

        async def refuse(payload, *, allowed_prefix, **kwargs):
            raise ValueError("outside the workspace boundary")

        tool = _build_capability_tool(self._dataset_capability(), predict, verifier)

        with (
            self._data_config(),
            patch(
                "fangorn.roots.mlops.capabilities._dynamic.presign_dataset_refs",
                side_effect=refuse,
            ),
            patch(
                "fangorn.roots.mlops.capabilities._dynamic.require_request_context",
                return_value=MagicMock(),
            ),
            pytest.raises(Exception, match="outside the workspace boundary"),
        ):
            await tool.fn(MagicMock(), dataset={"location": self._location()})

        predict.predict.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_an_out_of_workspace_handle_is_never_signed(self):
        """The validation gate runs first, so a foreign location does not even
        reach the step that would mint a credential for it."""
        from fangorn.roots.mlops.capabilities._dynamic import (
            build_capability_tool as _build_capability_tool,
        )

        predict = MagicMock()
        predict.predict = AsyncMock()
        verifier = MagicMock()
        verifier.verify_belongs_to = AsyncMock()

        tool = _build_capability_tool(self._dataset_capability(), predict, verifier)

        with (
            self._data_config(),
            patch(
                "fangorn.roots.mlops.capabilities._dynamic.presign_dataset_refs"
            ) as presign,
            patch(
                "fangorn.roots.mlops.capabilities._dynamic.require_request_context",
                return_value=MagicMock(),
            ),
            pytest.raises(Exception, match="outside"),
        ):
            await tool.fn(MagicMock(), dataset={"location": self._location("ws-B")})

        presign.assert_not_called()
        predict.predict.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_capability_with_no_dataset_argument_signs_nothing(self):
        """A plain tabular invoke must not acquire an S3 round trip."""
        from fangorn.roots.mlops.capabilities._dynamic import (
            build_capability_tool as _build_capability_tool,
        )
        from fangorn.roots.mlops.capabilities.store import Capability

        cap = Capability(
            id="cap-tabular",
            workspace_id="ws-A",
            name="classify_weather",
            endpoint_name="mlops-serve-classify-weather",
            model_name="m",
            model_ref=None,
            description="d",
            instructions="i",
            input_schema={
                "type": "object",
                "properties": {"temperature": {"type": "number"}},
            },
            output_schema={},
            dataset_ids=[],
        )

        predict = MagicMock()
        predict.predict = AsyncMock(return_value={"predictions": ["clear"]})
        verifier = MagicMock()
        verifier.verify_belongs_to = AsyncMock()

        tool = _build_capability_tool(cap, predict, verifier)

        calls: list = []

        async def record(payload, *, allowed_prefix, **kwargs):
            calls.append(payload)
            return payload

        with (
            patch(
                "fangorn.roots.mlops.capabilities._dynamic.presign_dataset_refs",
                side_effect=record,
            ),
            patch(
                "fangorn.roots.mlops.capabilities._dynamic.require_request_context",
                return_value=MagicMock(),
            ),
        ):
            await tool.fn(MagicMock(), temperature=22.1)

        # Called (it is unconditional) but with nothing to sign, and it builds
        # no client in that case — see test_dataset_access.
        assert calls == [{"temperature": 22.1}]
        predict.predict.assert_awaited_once()


class TestCapabilityProjectionToInfo:
    def test_to_info_round_trips(self, sample_capability):
        info = sample_capability.to_info()
        assert isinstance(info, CapabilityInfo)
        assert info.name == sample_capability.name
        assert info.endpoint_name == sample_capability.endpoint_name
        assert info.dataset_ids == sample_capability.dataset_ids


# Make the unused os import explicit.
_ = os
