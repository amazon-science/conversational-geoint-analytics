"""Tests for the passthrough MCP middlewares: authoritative list + call repair.

``build_list_tools_filter`` read-repairs the replica from a registry snapshot
before the framework builds the ``ListToolsRequest`` response, then trims the
response to the caller's workspace. Both directions of menu consistency are
request-time: a withheld/unregistered tool is gone on the very next list even
if this replica's cache still holds it, and a newly registered tool is present
even if the cache has never seen it. ``build_call_tool_repair`` closes the
cross-replica callability gap: a ``CallToolRequest`` for a locally unknown
tool reconciles once before dispatch.

The fake ``call_next`` here deliberately builds its tool list from the live
``ToolManager`` state *at call time*, mimicking how FastMCP couples the list
response to its dispatch table. A canned response would hide exactly the
behaviour under test — whether the reconcile changed what the framework lists.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import mcp.types as types
import pytest
from mcp.server.fastmcp.tools import ToolManager

from fangorn.heartwood.mcp.http_auth_middleware import set_request_context
from fangorn.heartwood.mcp.warden_middleware import set_mcp_request_context
from fangorn.heartwood.models import ToolDefinition
from fangorn.heartwood.utils.context import RequestContext
from fangorn.xylem.infrastructure.mcp.passthrough import PassthroughToolManager


def _ptm(
    cached: list[ToolDefinition],
    registry: list[ToolDefinition] | None = None,
) -> PassthroughToolManager:
    """Build a PassthroughToolManager over a real ToolManager.

    ``cached`` seeds this replica's in-memory menu through the real
    registration path (``_apply_tool_snapshot``), standing in for whatever the
    background refresh last applied. ``registry`` is what the gateway registry
    returns NOW — the authoritative state a reconcile converges to. Passing
    ``None`` makes the registry agree with the cache (reconcile is a no-op).
    """
    ptm = PassthroughToolManager.__new__(PassthroughToolManager)
    ptm._reconcile_lock = asyncio.Lock()
    ptm._mcp_app = MagicMock()
    ptm._mcp_app._tool_manager = ToolManager()
    ptm._gateway_service = MagicMock()
    ptm._warden_client = MagicMock()
    ptm._registered_tools = {}
    ptm._apply_tool_snapshot(cached)
    assert set(ptm._registered_tools) == {t.qualified_name for t in cached}, (
        "test seeding failed — the cache does not hold the seeded tools"
    )
    ptm._gateway_service.list_tools = AsyncMock(
        return_value=list(registry if registry is not None else cached)
    )
    return ptm


def _framework_call_next(ptm: PassthroughToolManager):
    """A call_next that lists from the live ToolManager, as FastMCP does."""

    async def call_next(request):
        tools = [
            types.Tool(
                name=name,
                description=tool.description or "",
                inputSchema=tool.parameters or {"type": "object"},
            )
            for name, tool in ptm._mcp_app._tool_manager._tools.items()
        ]
        return SimpleNamespace(root=SimpleNamespace(tools=tools))

    return call_next


def _http_context(workspace_id: str | None) -> None:
    """Set the HTTP auth context the way MCPHttpAuthMiddleware does.

    The list filter must read the HTTP-layer context var, NOT the MCP-layer
    one — ``warden_middleware`` populates the latter only on CallToolRequest,
    which runs after ListToolsRequest. An earlier version of these tests set
    the MCP context instead, a false positive that masked a production bug.
    """
    set_mcp_request_context(None)
    if workspace_id is None:
        set_request_context(None)
    else:
        set_request_context(
            RequestContext(
                principal_id="tester",
                principal_type="user",
                workspace_id=workspace_id,
                auth_token="t",
            )
        )


@pytest.fixture(autouse=True)
def _clean_context():
    yield
    set_request_context(None)
    set_mcp_request_context(None)


def _tool(
    name: str,
    server: str = "roots-geospatial-geoprocessing",
    workspace_id: str | None = None,
    description: str = "",
) -> ToolDefinition:
    return ToolDefinition(
        name=name,
        server_id=server,
        description=description,
        workspace_id=workspace_id,
    )


class TestListIsAuthoritative:
    """The read-repair: a single list reflects the registry, both directions."""

    async def test_withheld_tool_still_cached_is_gone_from_a_single_list(self):
        """The stale-replica hide window. The tool is in THIS replica's cache
        (the raw framework list would include it), but the registry no longer
        returns it — an operator withheld it, and the registry read excludes
        hidden. One list request must both drop it from the response and
        unregister it locally, without waiting for any timer."""
        ptm = _ptm(cached=[_tool("Buffer")], registry=[])
        middleware = ptm.build_list_tools_filter()

        _http_context("ws-A")
        result = await middleware(MagicMock(), _framework_call_next(ptm))

        assert result.root.tools == []
        assert (
            "roots-geospatial-geoprocessing_Buffer"
            not in ptm._mcp_app._tool_manager._tools
        )

    async def test_new_tool_not_yet_cached_appears_in_a_single_list(self):
        """The stale-replica appearance window — the direction the merge-train
        failure proved. The registry has a just-registered tool this replica
        has never seen. One list must include it AND leave it dispatchable
        (registered in the tool manager), so a follow-up call on this replica
        cannot get 'unknown tool' for a tool it was just shown."""
        ptm = _ptm(cached=[], registry=[_tool("Buffer")])
        middleware = ptm.build_list_tools_filter()

        _http_context("ws-A")
        result = await middleware(MagicMock(), _framework_call_next(ptm))

        assert [t.name for t in result.root.tools] == [
            "roots-geospatial-geoprocessing_Buffer"
        ]
        assert (
            "roots-geospatial-geoprocessing_Buffer" in ptm._mcp_app._tool_manager._tools
        )

    async def test_curated_description_reaches_a_single_list(self):
        """Rewording is what an LLM actually reads. A curated description must
        show on the next list even though the tool's NAME never changed — the
        definition-changed branch of the reconcile, at request time."""
        ptm = _ptm(
            cached=[_tool("Buffer", description="raw wording")],
            registry=[_tool("Buffer", description="curated wording")],
        )
        middleware = ptm.build_list_tools_filter()

        _http_context("ws-A")
        result = await middleware(MagicMock(), _framework_call_next(ptm))

        # Containment, not equality: registration prefixes every description
        # with its passthrough provenance ("[Passthrough: <server>] ...").
        described = [t.description for t in result.root.tools]
        assert len(described) == 1
        assert "curated wording" in described[0]
        assert "raw wording" not in described[0]

    async def test_registry_failure_degrades_to_the_cached_menu(self):
        """A registry blip must not break listing: serve the replica's cached
        menu (the prior timer-converged behaviour) rather than error."""
        ptm = _ptm(cached=[_tool("Buffer")])
        ptm._gateway_service.list_tools = AsyncMock(
            side_effect=RuntimeError("registry unreachable")
        )
        middleware = ptm.build_list_tools_filter()

        _http_context("ws-A")
        result = await middleware(MagicMock(), _framework_call_next(ptm))

        assert [t.name for t in result.root.tools] == [
            "roots-geospatial-geoprocessing_Buffer"
        ]

    async def test_non_list_tools_response_passes_through(self):
        """The middleware must not alter unrelated response shapes."""
        ptm = _ptm(cached=[])
        middleware = ptm.build_list_tools_filter()
        sentinel = SimpleNamespace(root=SimpleNamespace())  # no `tools` attr

        _http_context("ws-A")
        result = await middleware(MagicMock(), AsyncMock(return_value=sentinel))

        assert result is sentinel


class TestWorkspaceTrim:
    """The per-caller visibility trim, applied AFTER the reconcile."""

    async def test_workspace_scoped_tool_hidden_from_other_workspace(self):
        ptm = _ptm(
            cached=[
                _tool(
                    "predict_trajectory",
                    server="roots-mlops-capabilities",
                    workspace_id="ws-A",
                )
            ]
        )
        middleware = ptm.build_list_tools_filter()

        _http_context("ws-B")
        result = await middleware(MagicMock(), _framework_call_next(ptm))

        assert result.root.tools == []

    async def test_workspace_scoped_tool_visible_to_owning_workspace(self):
        ptm = _ptm(
            cached=[
                _tool(
                    "predict_trajectory",
                    server="roots-mlops-capabilities",
                    workspace_id="ws-A",
                )
            ]
        )
        middleware = ptm.build_list_tools_filter()

        _http_context("ws-A")
        result = await middleware(MagicMock(), _framework_call_next(ptm))

        assert [t.name for t in result.root.tools] == [
            "roots-mlops-capabilities_predict_trajectory"
        ]

    async def test_trim_applies_to_a_tool_the_reconcile_just_added(self):
        """Order matters: a scoped tool arriving via read-repair must still be
        trimmed for a non-owning caller. Repair must not widen visibility."""
        ptm = _ptm(
            cached=[],
            registry=[
                _tool("Buffer"),
                _tool(
                    "predict_trajectory",
                    server="roots-mlops-capabilities",
                    workspace_id="ws-A",
                ),
            ],
        )
        middleware = ptm.build_list_tools_filter()

        _http_context("ws-B")
        result = await middleware(MagicMock(), _framework_call_next(ptm))

        assert [t.name for t in result.root.tools] == [
            "roots-geospatial-geoprocessing_Buffer"
        ]

    async def test_unauthenticated_caller_sees_only_global_tools(self):
        ptm = _ptm(
            cached=[
                _tool("Buffer"),
                _tool(
                    "predict_trajectory",
                    server="roots-mlops-capabilities",
                    workspace_id="ws-A",
                ),
            ]
        )
        middleware = ptm.build_list_tools_filter()

        _http_context(None)
        result = await middleware(MagicMock(), _framework_call_next(ptm))

        assert [t.name for t in result.root.tools] == [
            "roots-geospatial-geoprocessing_Buffer"
        ]

    async def test_untracked_tool_passes_through_as_global(self):
        """Built-in Xylem tools (not passthrough-tracked) have no registry row
        and default to globally visible — this matches their behaviour today.
        The reconcile must not evict them either: they live in the tool manager
        but not in ``_registered_tools``, so the snapshot diff never sees them."""
        ptm = _ptm(cached=[], registry=[])
        # A built-in registered outside the passthrough path.
        ptm._mcp_app._tool_manager._tools["GetDatasetSchema"] = SimpleNamespace(
            description="built-in", parameters={"type": "object"}
        )
        middleware = ptm.build_list_tools_filter()

        _http_context("ws-A")
        result = await middleware(MagicMock(), _framework_call_next(ptm))

        assert [t.name for t in result.root.tools] == ["GetDatasetSchema"]

    async def test_filter_reads_the_http_layer_context(self):
        """Regression: the filter must read the HTTP-layer request context.

        Earlier the filter read the MCP-layer context, populated by
        ``warden_middleware`` only on ``CallToolRequest``. The filter runs on
        ``ListToolsRequest`` — a different MCP request type — so the MCP
        context was always empty, ``caller_ws`` was always None, and every
        workspace-scoped tool was dropped. Integration tests caught it as
        'classify_weather missing from list_tools'; the original unit tests
        did not, because they primed the MCP context directly."""
        ptm = _ptm(
            cached=[
                _tool(
                    "classify_weather",
                    server="roots-mlops-capabilities",
                    workspace_id="ws-A",
                )
            ]
        )
        middleware = ptm.build_list_tools_filter()

        # Only the HTTP context is set — matches production flow.
        _http_context("ws-A")
        result = await middleware(MagicMock(), _framework_call_next(ptm))

        assert [t.name for t in result.root.tools] == [
            "roots-mlops-capabilities_classify_weather"
        ], (
            "Filter must read caller workspace from the HTTP-layer context. "
            "If this fails, the filter has drifted back to reading the MCP "
            "context, which is empty on ListToolsRequest."
        )


class TestReconcileOrdering:
    """Concurrent reconciles must apply in read order — newest snapshot wins.

    ``_apply_tool_snapshot`` being await-free only guarantees atomicity (no
    half-applied menu). Ordering comes from ``refresh_tools`` holding
    ``_reconcile_lock`` across read AND apply: every read starts after the
    previous apply, so an older complete snapshot can never land after — and
    revert — a newer one.
    """

    async def test_a_stale_snapshot_cannot_clobber_a_newer_one(self):
        """Two reconciles race: the FIRST one's registry read is slow and
        carries the older state (tool still visible); the second's read is
        fast and carries the newer state (tool withheld). Without the lock
        the slow older read resolves last and re-registers the withheld
        tool — the exact revert this guard exists to prevent."""
        stale = [_tool("Buffer"), _tool("Withheld")]
        fresh = [_tool("Buffer")]  # Withheld was hidden between the two reads
        ptm = _ptm(cached=[], registry=[])

        release_stale_read = asyncio.Event()
        reads = 0

        async def list_tools():
            nonlocal reads
            reads += 1
            if reads == 1:
                await release_stale_read.wait()
                return list(stale)
            return list(fresh)

        ptm._gateway_service.list_tools = list_tools

        first = asyncio.create_task(ptm.refresh_tools())
        await asyncio.sleep(0)  # first acquires the lock, blocks in its read
        second = asyncio.create_task(ptm.refresh_tools())
        await asyncio.sleep(0)  # second must park on the lock, not read ahead
        release_stale_read.set()
        await asyncio.gather(first, second)

        assert "roots-geospatial-geoprocessing_Withheld" not in ptm._registered_tools, (
            "an older snapshot applied after a newer one and re-registered a "
            "withheld tool — reconciles are not ordered (is the lock held "
            "across BOTH the registry read and the apply?)"
        )
        assert "roots-geospatial-geoprocessing_Buffer" in ptm._registered_tools


def _call_request(name: str) -> types.CallToolRequest:
    return types.CallToolRequest(
        method="tools/call",
        params=types.CallToolRequestParams(name=name, arguments={}),
    )


class TestCallToolRepair:
    """A call for a locally unknown tool repairs the replica before dispatch."""

    async def test_unknown_tool_is_repaired_then_dispatched(self):
        """The cross-replica gap: a client lists on replica A, calls on stale
        replica B. B must reconcile and dispatch rather than answer 'unknown
        tool' for a tool the caller was just shown."""
        ptm = _ptm(cached=[], registry=[_tool("Buffer")])
        middleware = ptm.build_call_tool_repair()
        seen = {}

        async def call_next(request):
            # Record what the framework's dispatch table holds at dispatch time.
            seen["registered"] = (
                request.params.name in ptm._mcp_app._tool_manager._tools
            )
            return SimpleNamespace(root=SimpleNamespace())

        await middleware(
            _call_request("roots-geospatial-geoprocessing_Buffer"), call_next
        )

        assert seen["registered"] is True, (
            "the repair did not register the tool before dispatch — the "
            "framework would have answered 'unknown tool'"
        )

    async def test_known_tool_never_touches_the_registry(self):
        """Zero cost on the hot path: a locally known name must not trigger a
        registry read."""
        ptm = _ptm(cached=[_tool("Buffer")])
        middleware = ptm.build_call_tool_repair()

        await middleware(
            _call_request("roots-geospatial-geoprocessing_Buffer"),
            AsyncMock(return_value=SimpleNamespace(root=SimpleNamespace())),
        )

        ptm._gateway_service.list_tools.assert_not_awaited()

    async def test_genuinely_unknown_tool_still_reaches_the_framework(self):
        """After one repair attempt, an unknown name proceeds to call_next so
        the framework returns its normal unknown-tool error — the repair must
        not swallow or replace that failure."""
        ptm = _ptm(cached=[], registry=[])
        middleware = ptm.build_call_tool_repair()
        sentinel = SimpleNamespace(root=SimpleNamespace())
        call_next = AsyncMock(return_value=sentinel)

        result = await middleware(_call_request("no-such_Tool"), call_next)

        assert result is sentinel
        call_next.assert_awaited_once()

    async def test_repair_failure_still_dispatches(self):
        """A registry blip during repair must not fail the call itself: proceed
        and let the framework produce its normal error (or success, if the
        tool was cached after all)."""
        ptm = _ptm(cached=[], registry=[])
        ptm._gateway_service.list_tools = AsyncMock(
            side_effect=RuntimeError("registry unreachable")
        )
        middleware = ptm.build_call_tool_repair()
        sentinel = SimpleNamespace(root=SimpleNamespace())
        call_next = AsyncMock(return_value=sentinel)

        result = await middleware(
            _call_request("roots-geospatial-geoprocessing_Buffer"), call_next
        )

        assert result is sentinel
        call_next.assert_awaited_once()
