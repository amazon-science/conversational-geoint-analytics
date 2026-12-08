"""Tool search endpoints."""

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field

from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import (
    HealthStatus,
    PaginatedResponse,
    ServerRegistration,
    ServerToolGroup,
    ToolDefinition,
    TransportType,
)
from fangorn.warden.client.fastapi import require_platform_admin, require_scope
from fangorn.xylem.api.rest.dependencies import GatewayServiceDep, RequestContextDep
from fangorn.xylem.utils.pagination import decode_cursor, encode_cursor

router = APIRouter()


class ToolResponse(BaseModel):
    """Response model for tool definition."""

    model_config = {"from_attributes": True}

    name: str
    server_id: str
    title: str | None = None
    description: str = ""
    input_schema: dict = Field(default_factory=dict)
    output_schema: dict | None = None
    capabilities: list[str] = Field(default_factory=list)
    qualified_name: str


class DiscoveryServerResponse(BaseModel):
    """Slim server projection for the tool-discovery endpoints.

    Discovery answers "what tool, on which server, of what group?" — so it ships
    only the fields a discovery client reads: identity/addressing plus the
    structural ``tool_group`` and coarse ``health_status``. It deliberately
    OMITS the server's operational bookkeeping — ``auth_config`` (never a
    discovery concern and sensitive), heartbeat cadence, failure counters, and
    registration timestamps — which the full ``ServerResponse`` on the
    ``/servers`` admin endpoints still carries. Trimming here keeps the
    per-session enumeration payload lean at scale (~1k connectors) and stops a
    dead-server's config leaking onto a path that only needs to route a call.
    """

    id: str
    name: str
    endpoint: str
    transport: TransportType
    tool_group: ServerToolGroup | None = None
    health_status: HealthStatus = HealthStatus.UNKNOWN


def _server_to_discovery_response(
    server: ServerRegistration,
) -> DiscoveryServerResponse:
    """Project a ServerRegistration onto the slim discovery shape."""
    return DiscoveryServerResponse(
        id=server.id,
        name=server.name,
        endpoint=server.endpoint,
        transport=server.transport,
        tool_group=server.tool_group,
        health_status=server.health_status,
    )


class ToolSearchResultResponse(BaseModel):
    """Response model for tool search results."""

    tool: ToolResponse
    server: DiscoveryServerResponse
    relevance_score: float = 1.0


class ToolSearchResponse(BaseModel):
    """Response model for tool search."""

    results: list[ToolSearchResultResponse]
    count: int
    query: str | None = None


class UnscopedToolsAuditResponse(BaseModel):
    """Response model for the unscoped-tools audit.

    Attributes:
        total_tools: Every tool the audit scanned, including hidden ones.
        unscoped_count: How many of those carry no workspace scope.
        by_server: Server id mapped to the unscoped tool names on that server.
    """

    total_tools: int
    unscoped_count: int
    by_server: dict[str, list[str]] = Field(default_factory=dict)


def _tool_to_response(tool: ToolDefinition) -> ToolResponse:
    """Convert ToolDefinition to ToolResponse."""
    return ToolResponse(
        name=tool.name,
        server_id=tool.server_id,
        title=tool.title,
        description=tool.description,
        input_schema=tool.input_schema,
        output_schema=tool.output_schema,
        capabilities=tool.capabilities,
        qualified_name=tool.qualified_name,
    )


@router.get("/tools/search", dependencies=[Depends(require_scope("read"))])
async def search_tools(
    context: RequestContextDep,
    gateway: GatewayServiceDep,
    query: str | None = Query(default=None, description="Search keywords"),
    server_id: str | None = Query(
        default=None, description="Filter to a specific server"
    ),
    tool_group: str | None = Query(default=None, description="Tool group filter"),
    tool_names: str | None = Query(
        default=None, description="Comma-separated list of specific tool names"
    ),
    capabilities: list[str] | None = Query(
        default=None, description="Capability filters"
    ),
    read_only: bool | None = Query(
        default=None,
        description="Filter by read-only hint. True=safe retrieval tools only.",
    ),
    cursor: str | None = Query(
        default=None, description="Cursor for pagination (opaque string)"
    ),
    limit: int = Query(
        default=50, ge=1, le=100, description="Maximum items to return (1-100)"
    ),
) -> PaginatedResponse[ToolSearchResultResponse]:
    """Search for tools using full-text search with pagination."""
    try:
        offset = decode_cursor(cursor)

        tool_names_list = (
            [n.strip() for n in tool_names.split(",") if n.strip()]
            if tool_names
            else None
        )

        results = await gateway.search_tools(
            query=query,
            server_id=server_id,
            tool_group=tool_group,
            tool_names=tool_names_list,
            capabilities=capabilities,
            read_only=read_only,
            workspace_id=context.workspace_id,
            limit=limit + 1,
            offset=offset,
        )

        has_more = len(results) > limit
        paginated = results[:limit]
        next_cursor = encode_cursor(offset + limit) if has_more else None

        return PaginatedResponse[ToolSearchResultResponse](
            items=[
                ToolSearchResultResponse(
                    tool=_tool_to_response(r.tool),
                    server=_server_to_discovery_response(r.server),
                    relevance_score=r.relevance_score,
                )
                for r in paginated
            ],
            next_cursor=next_cursor,
            has_more=has_more,
        )
    except Exception as e:
        logger.exception("Error searching tools")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to search tools: {str(e)}",
        )


@router.get("/tools", dependencies=[Depends(require_scope("read"))])
async def enumerate_tools(
    context: RequestContextDep,
    gateway: GatewayServiceDep,
    tool_group: str | None = Query(
        default=None, description="Restrict to a server tool-group (e.g. data-layers)"
    ),
    server_id: str | None = Query(
        default=None, description="Filter to a specific server"
    ),
) -> ToolSearchResponse:
    """Enumerate the full authorized tool set — no query, no ranking, no paging.

    The discovery-path counterpart to ``/tools/search``: it returns every tool
    matching the structural filters in one shot (behind ``data.sources``). No
    LIMIT/cursor, so it can't silently truncate the caller's catalogue. Search
    and embeddings live only on ``/tools/search``.
    """
    try:
        results = await gateway.enumerate_tools(
            tool_group=tool_group,
            server_id=server_id,
            workspace_id=context.workspace_id,
        )
        return ToolSearchResponse(
            results=[
                ToolSearchResultResponse(
                    tool=_tool_to_response(r.tool),
                    server=_server_to_discovery_response(r.server),
                    relevance_score=r.relevance_score,
                )
                for r in results
            ],
            count=len(results),
            query=None,
        )
    except Exception as e:
        logger.exception("Error enumerating tools")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to enumerate tools: {str(e)}",
        )


class UnavailableServerResponse(BaseModel):
    """A registered server that is not answering: what it is, why, since when.

    Carries ``last_seen`` and ``last_error``, which the per-tool
    ``DiscoveryServerResponse`` leaves out to keep enumeration lean. Like it,
    no ``auth_config``; unlike it, no endpoint either.
    """

    id: str
    name: str
    tool_group: ServerToolGroup | None = None
    health_status: HealthStatus
    last_seen: datetime | None = None
    last_error: str | None = None


class UnavailableServersResponse(BaseModel):
    """Registered servers that are not answering right now."""

    servers: list[UnavailableServerResponse]


@router.get("/tools/unavailable-servers", dependencies=[Depends(require_scope("read"))])
async def list_unavailable_servers(
    context: RequestContextDep,
    gateway: GatewayServiceDep,
    tool_group: str | None = Query(default=None, description="Tool group filter"),
    server_id: str | None = Query(
        default=None, description="Filter to a specific server"
    ),
) -> UnavailableServersResponse:
    """Name the registered servers that are currently unreachable.

    A server that failed introspection has no tools, so ``/tools`` and
    ``/tools/search`` omit it and a caller reads the silence as "no such
    source". This is the companion listing: registered, not answering, with the
    last error and when the server was last seen healthy where recorded.
    """
    try:
        servers = await gateway.list_unavailable_servers(
            tool_group=tool_group,
            server_id=server_id,
            workspace_id=context.workspace_id,
        )
        return UnavailableServersResponse(
            servers=[
                UnavailableServerResponse(
                    id=s.id,
                    name=s.name,
                    tool_group=s.tool_group,
                    health_status=s.health_status,
                    last_seen=s.last_seen,
                    last_error=s.last_error,
                )
                for s in servers
            ]
        )
    except Exception as e:
        logger.exception("Error listing unavailable servers")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to list unavailable servers: {str(e)}",
        )


@router.get("/tools/audit/unscoped", dependencies=[Depends(require_platform_admin())])
async def list_unscoped_tools(
    gateway: GatewayServiceDep,
) -> UnscopedToolsAuditResponse:
    """List tools with no workspace scope (globally visible).

    Admin endpoint for identifying tools that may need explicit workspace scoping.
    Gated on the platform role, not a workspace scope: the report spans every
    workspace, and it is read from the /admin pane, where the session carries no
    workspace scope at all — a workspace ``manage`` gate both over-grants (any
    owner sees a cross-tenant report) and under-serves (the operator it exists
    for is denied).

    Passes ``include_hidden=True`` because this is an audit, not a discovery
    path. ``search_tools`` otherwise excludes tools an operator has withheld
    (PDR-002), and a withheld tool is still unscoped and still a scoping
    concern — omitting it would make the audit under-report exactly the rows
    someone is auditing for.
    """
    all_tools = await gateway.search_tools(limit=500, include_hidden=True)
    unscoped = [r for r in all_tools if r.tool.workspace_id is None]
    by_server: dict[str, list[str]] = {}
    for r in unscoped:
        by_server.setdefault(r.tool.server_id, []).append(r.tool.name)
    return UnscopedToolsAuditResponse(
        total_tools=len(all_tools),
        unscoped_count=len(unscoped),
        by_server=by_server,
    )
