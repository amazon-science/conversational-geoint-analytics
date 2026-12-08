"""Passthrough tool manager for MCP-native gateway.

This module provides the PassthroughToolManager class that dynamically registers
tools from external MCP servers as native MCP tools on Xylem's MCP server.

Passthrough tools are callable directly by their MCP tool name using the
MCP-compliant qualified name format (e.g., roots-esri.QueryFeatureService).
"""

import asyncio
import json as _json
import uuid
from typing import TYPE_CHECKING, Any

from mcp import types
from mcp.server.fastmcp import Context
from mcp.server.fastmcp.tools import Tool
from mcp.server.fastmcp.utilities.func_metadata import (
    ArgModelBase,
    FuncMetadata,
)
from pydantic import create_model

from fangorn.heartwood.exceptions import (
    AuthenticationRequiredError,
    ErrorCode,
    WardenThrottledError,
    WardenUnavailableError,
)
from fangorn.heartwood.logging import logger
from fangorn.heartwood.mcp import FangornMCP
from fangorn.heartwood.mcp.http_auth_middleware import (
    get_request_context as get_http_request_context,
)
from fangorn.heartwood.mcp.warden_middleware import require_request_context
from fangorn.heartwood.models import ToolCallMeta, ToolDefinition
from fangorn.heartwood.utils.naming import MAX_TOOL_NAME_LENGTH

if TYPE_CHECKING:
    from fangorn.warden.client import WardenClient
    from fangorn.xylem.domain.services.gateway import GatewayService


def extract_json_type(prop_schema: dict) -> str:
    """Extract the JSON type from a property schema, handling composition patterns.

    Handles anyOf, allOf, oneOf patterns and returns the most specific type.
    Falls back to 'string' for unknown patterns.

    Args:
        prop_schema: JSON schema for a property

    Returns:
        The extracted JSON type as a string
    """
    if "type" in prop_schema:
        return prop_schema["type"]

    if "anyOf" in prop_schema:
        for variant in prop_schema["anyOf"]:
            if variant.get("type") != "null":
                return variant.get("type", "string")

    if "allOf" in prop_schema:
        for variant in prop_schema["allOf"]:
            if "type" in variant:
                return variant["type"]

    if "oneOf" in prop_schema:
        for variant in prop_schema["oneOf"]:
            variant_type = variant.get("type")
            if variant_type and variant_type != "null":
                return variant_type

    return "string"


def _definition_changed(existing: ToolDefinition, incoming: ToolDefinition) -> bool:
    """Whether an already-registered tool's agent-visible definition has changed.

    Compares every field the agent is shown. ``indexed_at`` is deliberately
    excluded — it moves on every re-introspection, so including it would
    re-register the whole tool set on each heartbeat.
    """
    return (
        existing.description != incoming.description
        or existing.title != incoming.title
        or existing.input_schema != incoming.input_schema
        or existing.output_schema != incoming.output_schema
        or existing.capabilities != incoming.capabilities
        or existing.annotations != incoming.annotations
    )


class PassthroughToolManager:
    """Manages dynamic passthrough tool registration.

    Responsible for:
    - Creating MCP tool handlers for discovered external tools
    - Updating tool registrations when servers change
    - Forwarding tool calls to originating servers via GatewayService

    Tool Naming Convention:
        Passthrough tools use qualified names with underscore (`_`)
        separator in the format `server-id_ToolName`.

        Examples:
        - `roots-geospatial-esri_QueryFeatureService`
        - `my-server_ToolName`

        Server IDs cannot contain underscores (only alphanumeric and hyphens),
        so splitting on the first underscore reliably extracts server_id and tool_name.
        This format is directly compatible with LLM tool naming constraints.
    """

    REFRESH_INTERVAL_S = 10

    def __init__(
        self,
        mcp_app: FangornMCP,
        gateway_service: "GatewayService",
        warden_client: "WardenClient",
    ):
        """Initialize the PassthroughToolManager.

        Args:
            mcp_app: The FangornMCP app instance to register tools on
            gateway_service: GatewayService for tool discovery and invocation
            warden_client: WardenClient for resource permission checks (required)
        """
        self._mcp_app = mcp_app
        self._gateway_service = gateway_service
        self._warden_client = warden_client
        self._registered_tools: dict[str, ToolDefinition] = {}
        self._refresh_task: asyncio.Task | None = None
        # Serializes read+apply in refresh_tools. Ordering, not atomicity:
        # without it two concurrent reconciles can read snapshots at t1 < t2
        # but apply in reverse, an older complete snapshot clobbering a newer
        # one — reverting a just-withheld or just-registered tool.
        self._reconcile_lock = asyncio.Lock()

        logger.debug("PassthroughToolManager initialized")

    def start_periodic_refresh(self) -> None:
        """Start a background task that refreshes tools every REFRESH_INTERVAL_S.

        A warmer, not the consistency mechanism: every ``ListToolsRequest``
        reconciles against the registry before answering (read-repair, see
        ``build_list_tools_filter``), so correctness never waits on this timer.
        It keeps replicas that receive no list traffic roughly current, which
        bounds how much work the first request after a quiet period repairs.
        """
        if self._refresh_task is not None:
            return
        self._refresh_task = asyncio.create_task(self._periodic_refresh_loop())

    async def stop_periodic_refresh(self) -> None:
        """Cancel the background refresh task."""
        if self._refresh_task is not None:
            self._refresh_task.cancel()
            try:
                await self._refresh_task
            except asyncio.CancelledError:
                pass
            self._refresh_task = None

    async def _periodic_refresh_loop(self) -> None:
        while True:
            await asyncio.sleep(self.REFRESH_INTERVAL_S)
            try:
                await self.refresh_tools()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.warning(f"Periodic tool refresh failed: {e}")

    async def refresh_tools(self) -> None:
        """Reconcile this replica's tool menu against the gateway registry.

        Queries GatewayService for all registered tools and applies the
        snapshot: creates/updates passthrough handlers for each tool, removes
        handlers for tools no longer registered (or withheld — the registry
        read excludes hidden tools).

        This method is called:
        - On startup to register initial tools
        - When servers register/unregister on THIS replica
        - On every ``ListToolsRequest`` (read-repair — see
          ``build_list_tools_filter``) and on a ``CallToolRequest`` for a
          locally unknown tool (see ``build_call_tool_repair``)
        - On a background timer, as a warmer for replicas receiving no traffic

        The lock is held across the read AND the apply so snapshots apply in
        the order they were read: every read starts after the previous apply,
        so the menu's recency is monotonic. A reconcile racing a request's
        response can therefore only make that response *newer* than the
        request's own repair, never older — which keeps the single-read
        guarantee: a list reflects all registry writes committed before it
        arrived. (Deliberately a lock, not single-flight: a request joining an
        in-flight read whose query was issued before that request's write
        committed would miss the write — the race again, in a narrower window.)
        """
        async with self._reconcile_lock:
            all_tools = await self._gateway_service.list_tools()
            self._apply_tool_snapshot(all_tools)

    def _apply_tool_snapshot(self, all_tools: list[ToolDefinition]) -> None:
        """Reconcile local registrations against a registry snapshot.

        Deliberately synchronous — no awaits between the first mutation and the
        last — so a concurrent ``list_tools`` can never observe a half-applied
        menu. Do not add an await inside this method. Atomicity is all this
        buys: it does NOT order concurrent reconciles (an older snapshot could
        still apply after a newer one) — ``refresh_tools`` holds
        ``_reconcile_lock`` across read+apply for that.
        """
        # Filter out tools with qualified names exceeding the provider limit.
        # These are passthrough tools from upstream servers with long names that
        # would crash any LLM provider's tool API.
        dropped = [t for t in all_tools if len(t.qualified_name) > MAX_TOOL_NAME_LENGTH]
        if dropped:
            logger.info(
                f"Filtered {len(dropped)} tools exceeding "
                f"{MAX_TOOL_NAME_LENGTH}-char limit",
                dropped_names=[t.qualified_name for t in dropped],
            )
        all_tools = [
            t for t in all_tools if len(t.qualified_name) <= MAX_TOOL_NAME_LENGTH
        ]

        current_tool_names = {tool.qualified_name for tool in all_tools}
        registered_tool_names = set(self._registered_tools.keys())

        tools_to_add = current_tool_names - registered_tool_names
        tools_to_remove = registered_tool_names - current_tool_names

        for qualified_name in tools_to_remove:
            self._unregister_tool(qualified_name)

        tools_by_name = {tool.qualified_name: tool for tool in all_tools}
        for qualified_name in tools_to_add:
            tool = tools_by_name[qualified_name]
            self._register_tool(tool)

        # Re-register a tool whose *definition* changed, not only its schema.
        #
        # Description was the omission that mattered: it is what an LLM reads to
        # decide whether to call a tool, so a curated description that never
        # re-registered left every agent reading the wording an operator had
        # replaced. The diff above only catches names appearing and disappearing,
        # and curation changes neither.
        updated = 0
        for qualified_name in current_tool_names & registered_tool_names:
            new_tool = tools_by_name[qualified_name]
            existing_tool = self._registered_tools[qualified_name]
            if _definition_changed(existing_tool, new_tool):
                logger.debug(
                    f"Updating passthrough tool {qualified_name} — definition changed"
                )
                self._unregister_tool(qualified_name)
                self._register_tool(new_tool)
                updated += 1

        # Reconcile now runs per list request, so an unchanged pass logs at
        # DEBUG — INFO here would print on every tool menu read.
        log = (
            logger.info
            if (tools_to_add or tools_to_remove or updated)
            else logger.debug
        )
        log(
            f"Passthrough tools reconciled: "
            f"{len(self._registered_tools)} tools registered",
            added=len(tools_to_add),
            removed=len(tools_to_remove),
            updated=updated,
        )

    def _create_tool_handler(self, tool: ToolDefinition):
        """Create an MCP tool handler for a passthrough tool.

        Creates a handler function that:
        - Gets authenticated RequestContext (fails if not authenticated)
        - Refuses a token without the ``execute`` scope: a passthrough call is
          running code, as ``POST /gateway/tools/{server}/{tool}/invoke`` is
        - Forwards calls to GatewayService.invoke_tool()

        The handler accepts arguments as a dict and forwards them to the
        GatewayService. The MCP framework will validate arguments against
        the tool's input_schema before calling the handler.

        Args:
            tool: The ToolDefinition to create a handler for

        Returns:
            An async handler function for the MCP tool
        """
        qualified_name = tool.qualified_name
        # Capture references for use in handler closure
        gateway_service = self._gateway_service
        warden_client = self._warden_client

        async def handler(ctx: Context, **kwargs: Any):
            """Passthrough tool handler that forwards to GatewayService."""

            # Never synthesize a context with placeholder values — fail instead.
            try:
                request_context = require_request_context()
            except AuthenticationRequiredError:
                logger.error(
                    f"Passthrough tool {qualified_name} invoked without authentication"
                )
                return types.CallToolResult(
                    content=[
                        types.TextContent(
                            type="text",
                            text=f"Error: Authentication required to invoke {qualified_name}",
                        )
                    ],
                    isError=True,
                )

            if not request_context.has_scope("execute"):
                logger.warning(
                    f"Passthrough tool {qualified_name}: "
                    f"execute scope missing for {request_context.principal_id}",
                    qualified_name=qualified_name,
                    principal_id=request_context.principal_id,
                    workspace_id=request_context.workspace_id,
                    execution_id=request_context.execution_id,
                )
                refusal = {
                    "error_code": ErrorCode.SCOPE_NOT_GRANTED,
                    "message": f"Missing required scope: execute for {qualified_name}",
                }
                return types.CallToolResult(
                    content=[types.TextContent(type="text", text=_json.dumps(refusal))],
                    isError=True,
                )

            # Resource grant check (fail-closed, retries on transient Warden errors)
            max_grant_attempts = 3
            last_transient_error: (
                WardenUnavailableError | WardenThrottledError | None
            ) = None
            grant_result = None

            for attempt in range(max_grant_attempts):
                try:
                    grant_result = await warden_client.check_resource_permission(
                        token=request_context.auth_token,
                        action="execute",
                        resource_type="tool",
                        resource_id=qualified_name,
                        workspace_id=request_context.workspace_id,
                    )
                    last_transient_error = None
                    break
                except WardenThrottledError as e:
                    last_transient_error = e
                    delay = e.retry_after if e.retry_after else 1.0 * (attempt + 1)
                    logger.warning(
                        f"Passthrough tool {qualified_name}: "
                        f"Warden rate limited (attempt {attempt + 1}/{max_grant_attempts}), "
                        f"retrying in {delay:.1f}s"
                    )
                    await asyncio.sleep(delay)
                except WardenUnavailableError as e:
                    last_transient_error = e
                    delay = 1.0 * (attempt + 1)
                    logger.warning(
                        f"Passthrough tool {qualified_name}: "
                        f"Warden unavailable (attempt {attempt + 1}/{max_grant_attempts}), "
                        f"retrying in {delay:.1f}s"
                    )
                    await asyncio.sleep(delay)
                except Exception as e:
                    logger.error(
                        f"Passthrough tool {qualified_name}: grant check failed: {e}"
                    )
                    return types.CallToolResult(
                        content=[
                            types.TextContent(
                                type="text",
                                text=f"Error: Authorization check failed for {qualified_name}",
                            )
                        ],
                        isError=True,
                    )

            if last_transient_error is not None:
                error_code = (
                    "RATE_LIMITED"
                    if isinstance(last_transient_error, WardenThrottledError)
                    else "SERVICE_UNAVAILABLE"
                )
                payload: dict = {
                    "error_code": error_code,
                    "message": f"Authorization service unavailable for {qualified_name} "
                    f"after {max_grant_attempts} attempts",
                }
                if isinstance(last_transient_error, WardenThrottledError):
                    payload["retry_after"] = last_transient_error.retry_after
                return types.CallToolResult(
                    content=[
                        types.TextContent(
                            type="text",
                            text=_json.dumps(payload),
                        )
                    ],
                    isError=True,
                )

            if grant_result is not None and not grant_result.authorized:
                logger.warning(
                    f"Passthrough tool {qualified_name}: "
                    f"execute grant denied for {request_context.principal_id}"
                )
                return types.CallToolResult(
                    content=[
                        types.TextContent(
                            type="text",
                            text=f"Error: Access denied for tool {qualified_name}",
                        )
                    ],
                    isError=True,
                )

            # Passthrough calls don't come from Entmoot's LLM, so there is no
            # upstream tool_call_id to reuse for lineage — mint one.
            tool_call_meta = ToolCallMeta(
                execution_id=request_context.execution_id or "unknown",
                workspace_id=request_context.workspace_id or "unknown",
                tool_call_id=str(uuid.uuid4()),
                tool_name=qualified_name,
            )

            logger.debug(
                f"Passthrough tool invoked: {qualified_name}",
                qualified_name=qualified_name,
                workspace_id=request_context.workspace_id,
                principal_id=request_context.principal_id,
                tool_call_id=tool_call_meta.tool_call_id,
                args=list(kwargs.keys()),
            )

            try:
                result = await gateway_service.invoke_tool(
                    qualified_name=qualified_name,
                    arguments=kwargs,
                    context=request_context,
                    tool_call_meta=tool_call_meta,
                )

                content = []
                for item in result.content:
                    text = item.get_text()
                    if text:
                        content.append(types.TextContent(type="text", text=text))

                if not result.is_error and result.persisted and result.datastore_ref:
                    content.append(
                        types.TextContent(
                            type="text",
                            text=f"Result persisted to datastore: {result.datastore_ref}",
                            annotations=types.Annotations(audience=["assistant"]),
                        )
                    )

                if not content:
                    content.append(
                        types.TextContent(
                            type="text",
                            text="Tool executed successfully with no output."
                            if not result.is_error
                            else "Tool invocation failed with no error details.",
                        )
                    )

                return types.CallToolResult(content=content, isError=result.is_error)

            except Exception as e:
                logger.error(
                    f"Passthrough tool error: {qualified_name}: {e}",
                    qualified_name=qualified_name,
                    error=str(e),
                )
                return types.CallToolResult(
                    content=[
                        types.TextContent(
                            type="text",
                            text=f"Error invoking tool {qualified_name}: {str(e)}",
                        )
                    ],
                    isError=True,
                )

        return handler

    def _register_tool(self, tool: ToolDefinition) -> None:
        """Register a passthrough tool with the MCP app.

        Creates an MCP tool handler and registers it with the app's tool manager.
        Uses the tool's input_schema directly instead of inferring from function
        signature, allowing passthrough of arbitrary tool schemas.

        Args:
            tool: The ToolDefinition to register
        """
        mcp_name = tool.qualified_name
        handler = self._create_tool_handler(tool)

        description = tool.description or f"Tool from {tool.server_id}"
        description = f"[Passthrough: {tool.server_id}] {description}"

        model_fields: dict[str, Any] = {}
        input_schema = tool.input_schema or {}
        properties = input_schema.get("properties", {})
        required = set(input_schema.get("required", []))

        for prop_name, prop_schema in properties.items():
            json_type = extract_json_type(prop_schema)
            format_hint = prop_schema.get("format")

            if json_type == "integer":
                py_type = int
            elif json_type == "number":
                py_type = float
            elif json_type == "boolean":
                py_type = bool
            elif json_type == "array":
                items_schema = prop_schema.get("items", {})
                if items_schema:
                    logger.debug(
                        f"Array of {items_schema.get('type', 'unknown')} for {prop_name}"
                    )
                py_type = list
            elif json_type == "object":
                # ``additionalProperties`` in JSON Schema can be a bool (true/false)
                # or a nested schema dict. Pydantic serializes ``dict[str, Any]``
                # as ``additionalProperties: true``, so tolerate both shapes.
                additional_props = prop_schema.get("additionalProperties")
                if isinstance(additional_props, dict) and additional_props:
                    logger.debug(
                        f"Object with {additional_props.get('type', 'unknown')} values for {prop_name}"
                    )
                py_type = dict
            elif json_type == "string":
                if format_hint:
                    logger.debug(f"String with format '{format_hint}' for {prop_name}")
                py_type = str
            else:
                logger.warning(
                    f"Unknown JSON type '{json_type}' for {prop_name}, defaulting to string"
                )
                py_type = str

            if prop_name not in required:
                py_type = py_type | None
                model_fields[prop_name] = (py_type, prop_schema.get("default", None))
            else:
                model_fields[prop_name] = (py_type, ...)

        arg_model = create_model(
            f"{mcp_name}Arguments",
            __base__=ArgModelBase,
            **model_fields,
        )
        fn_metadata = FuncMetadata(arg_model=arg_model)

        try:
            # MCP wants camelCase annotation keys, hence by_alias.
            mcp_annotations = (
                tool.annotations.model_dump(by_alias=True) if tool.annotations else None
            )

            mcp_tool = Tool(
                fn=handler,
                name=mcp_name,
                title=tool.title,
                description=description,
                parameters=tool.input_schema or {"type": "object", "properties": {}},
                annotations=mcp_annotations,
                fn_metadata=fn_metadata,
                is_async=True,
                context_kwarg="ctx",
            )

            self._mcp_app._tool_manager._tools[mcp_name] = mcp_tool
            self._registered_tools[tool.qualified_name] = tool

            logger.debug(
                f"Registered passthrough tool: {mcp_name}",
                qualified_name=tool.qualified_name,
                mcp_name=mcp_name,
                server_id=tool.server_id,
            )

        except Exception as e:
            logger.error(
                f"Failed to register passthrough tool {mcp_name}: {e}",
                qualified_name=tool.qualified_name,
                error=str(e),
                schema=tool.input_schema,
            )
            # Don't re-raise - allow other tools to register

    def _unregister_tool(self, qualified_name: str) -> None:
        """Unregister a passthrough tool from the MCP app.

        Removes the tool from the app's tool manager and tracking dict.

        Args:
            qualified_name: The qualified name of the tool to unregister
        """
        mcp_name = qualified_name

        try:
            self._mcp_app._tool_manager.remove_tool(mcp_name)

            if qualified_name in self._registered_tools:
                del self._registered_tools[qualified_name]

            logger.debug(
                f"Unregistered passthrough tool: {mcp_name}",
                qualified_name=qualified_name,
                mcp_name=mcp_name,
            )

        except Exception as e:
            logger.warning(
                f"Failed to unregister passthrough tool {mcp_name}: {e}",
                qualified_name=qualified_name,
                error=str(e),
            )
            # Still remove from tracking even if MCP removal failed
            if qualified_name in self._registered_tools:
                del self._registered_tools[qualified_name]

    def build_list_tools_filter(self):
        """Return an MCP middleware that makes ``ListToolsRequest`` responses
        authoritative and trims them to the caller's workspace.

        **Read-repair first.** The tool menu lives in per-replica memory
        (``_tool_manager``) because that is where the MCP framework dispatches
        calls from — but per-replica state converged by a timer means a menu
        read can serve a registration the registry no longer has, or miss one
        it does. So before the framework builds the list, this middleware
        reconciles the replica against a fresh registry snapshot
        (``refresh_tools``). Both directions become single-read correct on
        every replica: a just-withheld or just-unregistered tool is gone from
        the very next list (the registry read excludes hidden), and a
        just-registered tool is present — and, because reconciliation also
        registers its handler, callable. The apply step is await-free, so no
        concurrent request can observe a half-applied menu.

        **Then the workspace trim.** All passthrough tools are registered in
        the MCP app's ``_tool_manager`` globally; for workspace-scoped tools
        (``ToolDefinition.workspace_id is not None``) that would leak
        cross-workspace visibility, so a scoped tool is only included when the
        caller's workspace matches. Tools not tracked by the passthrough
        manager (built-in Xylem tools) are untouched — they are static and
        globally visible.

        If the registry read fails, the filter degrades to the replica's cached
        menu rather than break listing: Xylem cannot serve without its
        database, so the blip is transient, and the background timer still
        converges the cache. Availability over strictness — deliberately, and
        only for the failure case.

        The cost of authority is one registry read per list request. The table
        is small and the query indexed; if list traffic ever makes this hurt,
        resist re-introducing a TTL here — that is the staleness window this
        exists to remove.

        Returns:
            An async middleware callable suitable for
            ``FangornMCPServer.add_middleware(..., types.ListToolsRequest)``.
        """

        async def filter_list_tools(request, call_next):
            # Read-repair: reconcile this replica from the registry BEFORE the
            # framework builds the list, so the response below is current no
            # matter which replica the round-robin picked.
            try:
                await self.refresh_tools()
            except Exception as e:
                logger.warning(
                    f"list_tools read-repair failed; serving cached menu: {e}"
                )

            result = await call_next(request)

            # We only trim ListToolsResult payloads. Anything else passes through.
            tools = getattr(getattr(result, "root", None), "tools", None)
            if tools is None:
                return result

            # Resolve caller workspace from the HTTP auth context directly.
            # Reading via ``require_request_context()`` would pull from the
            # MCP-layer context var, which is only populated by
            # ``warden_middleware`` on ``CallToolRequest``. ``ListToolsRequest``
            # runs before that middleware fires, so the MCP context var is
            # always None here — we have to read the HTTP-layer context
            # (populated by ``MCPHttpAuthMiddleware`` on every HTTP request).
            # Unauthenticated callers see only globally visible tools.
            caller_ws: str | None = None
            http_ctx = get_http_request_context()
            if http_ctx is not None:
                caller_ws = http_ctx.workspace_id

            def visible(name: str) -> bool:
                td = self._registered_tools.get(name)
                if td is None or td.workspace_id is None:
                    return True  # global tool
                return td.workspace_id == caller_ws

            result.root.tools = [t for t in tools if visible(t.name)]
            return result

        return filter_list_tools

    def build_call_tool_repair(self):
        """Return an MCP middleware that repairs a stale replica on a call miss.

        The read-repair in ``build_list_tools_filter`` makes the replica that
        served a list current — but behind a round-robin Service the subsequent
        ``CallToolRequest`` can land on a different replica that has not seen
        the tool yet, and the framework would answer "unknown tool" for a tool
        the caller was just shown. When the requested name is not locally
        registered, reconcile once from the registry, then proceed: a genuinely
        registered tool is now dispatchable (with the framework's argument
        validation intact); a genuinely unknown name still fails exactly as
        before, after one cheap indexed read.

        Zero cost on the hot path — a locally known name never touches the
        registry here.

        Returns:
            An async middleware callable suitable for
            ``FangornMCPServer.add_middleware(..., types.CallToolRequest)``.
        """

        async def repair_call_tool(request, call_next):
            name = getattr(getattr(request, "params", None), "name", None)
            if name is not None and name not in self._mcp_app._tool_manager._tools:
                try:
                    await self.refresh_tools()
                except Exception as e:
                    # Proceed: the call fails with the framework's normal
                    # unknown-tool error rather than a repair error.
                    logger.warning(f"call_tool read-repair failed for {name}: {e}")
            return await call_next(request)

        return repair_call_tool
