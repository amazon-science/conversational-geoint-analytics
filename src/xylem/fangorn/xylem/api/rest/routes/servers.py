"""Server registration, refresh, unregister, and health endpoints."""

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Path, Query, status
from pydantic import BaseModel, Field

from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import (
    AuthStrategy,
    HealthStatus,
    PaginatedResponse,
    ServerRegistration,
    ServerToolGroup,
    ToolDefinition,
    ToolOverride,
    TransportType,
)
from fangorn.warden.client.fastapi import require_platform_admin, require_scope
from fangorn.xylem.api.rest.dependencies import GatewayServiceDep, RequestContextDep
from fangorn.xylem.domain.exceptions import ServerNotFoundError, ServerUnreachableError
from fangorn.xylem.utils.pagination import decode_cursor, encode_cursor

router = APIRouter()


class ServerRegistrationRequest(BaseModel):
    """An MCP server a platform admin registers by its address.

    A registered server's tools are only ever what its endpoint answers, read
    at registration or by a later refresh, because every tool description
    enters every agent's prompt. A request therefore carries no tool
    definitions, and ``extra="forbid"`` makes one that does (``tools``
    included) a 422 instead of a row silently registered without them.
    """

    model_config = {"extra": "forbid"}

    id: str = Field(..., description="Unique identifier for the server")
    name: str = Field(..., description="Human-readable server name")
    endpoint: str = Field(..., description="Server endpoint URL or command")
    transport: TransportType = Field(..., description="Transport protocol")
    tool_group: ServerToolGroup | None = Field(
        default=None,
        description="Structural tool group (see ServerToolGroup). None means "
        "globally accessible.",
    )
    heartbeat_enabled: bool = Field(
        default=True, description="Enable periodic health/refresh"
    )
    heartbeat_interval_seconds: int = Field(
        default=60, description="Heartbeat interval"
    )
    auth_strategy: AuthStrategy = Field(
        default=AuthStrategy.SERVICE,
        description="Authentication strategy for outbound requests",
    )
    auth_config: dict | None = Field(
        default=None, description="Authentication configuration"
    )
    user_identity_header: str = Field(
        default="X-Fangorn-User-Identity",
        description="Header name for user identity assertion (mTLS passthrough)",
    )
    metadata: dict = Field(
        default_factory=dict, description="Additional server metadata"
    )
    introspect: bool = Field(
        default=True,
        description=(
            "Read the server's tools now; when false the row has none until "
            "a refresh reads them"
        ),
    )


class ServerUpdateRequest(BaseModel):
    """Request model for a partial update to a registered server.

    Every field is optional and ``None`` means "leave unchanged" — a caller who
    does not mention a field is not asserting anything about it. This is
    deliberately not ``ServerRegistrationRequest``, whose required fields would
    make every edit a full replacement: an operator changing a heartbeat
    interval would have to restate the endpoint and transport, and any field
    they got wrong from a stale read would be written back.

    ``id`` is absent, and ``extra="forbid"`` makes an attempt to change it a 422
    rather than a silently ignored key. It is the identity the registry routes
    invocations by and the key tool rows reference, so "renaming" it would
    orphan the server's tools. Rename via ``name``; re-key by registering anew.

    The observed-state fields are absent for a different reason:
    ``health_status``, ``last_seen``, ``consecutive_failures`` and
    ``registered_at`` are what the heartbeat found, not what an operator wants,
    and are not an operator's to assert.

    One consequence of ``None``-means-unchanged: ``tool_group`` and
    ``auth_config`` cannot be *cleared* here, since a null is indistinguishable
    from an omission. Making a grouped server global is still a re-POST. The
    alternative — treating an explicitly-null field as a clear — would also
    admit ``{"name": null}``, which no column will accept.
    """

    model_config = {"extra": "forbid"}

    name: str | None = Field(default=None, description="Human-readable server name")
    endpoint: str | None = Field(default=None, description="Server endpoint URL")
    transport: TransportType | None = Field(
        default=None, description="Transport protocol"
    )
    tool_group: ServerToolGroup | None = Field(
        default=None, description="Structural tool group (see ServerToolGroup)"
    )
    heartbeat_enabled: bool | None = Field(
        default=None, description="Enable periodic health/refresh"
    )
    heartbeat_interval_seconds: int | None = Field(
        default=None, ge=1, description="Heartbeat interval"
    )
    auth_strategy: AuthStrategy | None = Field(
        default=None, description="Authentication strategy for outbound requests"
    )
    auth_config: dict | None = Field(
        default=None, description="Authentication configuration"
    )
    user_identity_header: str | None = Field(
        default=None,
        description="Header name for user identity assertion (mTLS passthrough)",
    )
    metadata: dict | None = Field(
        default=None, description="Additional server metadata (replaced wholesale)"
    )


class ServerResponse(BaseModel):
    """Response model for server registration."""

    model_config = {"from_attributes": True}

    id: str
    name: str
    endpoint: str
    transport: TransportType
    tool_group: ServerToolGroup | None = None
    heartbeat_enabled: bool = True
    heartbeat_interval_seconds: int = 60
    health_status: HealthStatus = HealthStatus.UNKNOWN
    consecutive_failures: int = 0
    registered_at: str | None = None
    last_seen: str | None = None
    metadata: dict = Field(default_factory=dict)


class ServerContractResponse(BaseModel):
    """A server as anyone with ``read`` may see it — what it offers.

    The projection rule (PDR-002): a user needs to know what a server can do,
    not where it lives or how it authenticates. So ``endpoint``, ``metadata``,
    heartbeat configuration and auth strategy are absent here and live on the
    operations facet.

    They are absent rather than null. Nulling them would need either a Pydantic
    subclass, whose extra fields ``response_model`` silently strips, or
    ``exclude_none``, which would also drop legitimately-null fields like
    ``last_seen``.
    """

    id: str
    name: str
    transport: TransportType
    tool_group: ServerToolGroup | None = None
    health_status: HealthStatus = HealthStatus.UNKNOWN
    last_seen: str | None = None
    tool_count: int = Field(
        default=0,
        description=(
            "Tools the caller can reach: workspace-scoped for a member, every "
            "scope for a platform admin, and withheld tools excluded for "
            "either. Two callers legitimately see different numbers for the "
            "same server, so this is not a fixture."
        ),
    )


class ServerOperationsResponse(BaseModel):
    """The operations facet — platform-admin only.

    Where a server lives, how it authenticates, and how it is polled. Operating
    the platform needs this; using it does not.

    ``auth_config`` is writable but never returned: it holds bearer tokens and
    client-certificate paths, and a facet that echoed them back would turn every
    admin read into a credential disclosure. An operator can replace it; nobody
    reads it back out.
    """

    id: str
    endpoint: str
    transport: TransportType
    heartbeat_enabled: bool = True
    heartbeat_interval_seconds: int = 60
    auth_strategy: AuthStrategy = Field(
        default=AuthStrategy.SERVICE,
        description=(
            "How Xylem authenticates outbound to this server. On this facet "
            "because it is 'how it authenticates' — the half of the projection "
            "rule that a user does not need and an operator cannot work without."
        ),
    )
    user_identity_header: str = Field(
        default="X-Fangorn-User-Identity",
        description="Header carrying the end user's identity to this server",
    )
    consecutive_failures: int = 0
    registered_at: str | None = None
    metadata: dict = Field(default_factory=dict)
    declaratively_managed: bool = Field(
        default=False,
        description=(
            "This registration is owned by the Helm chart, not by the API. "
            "register-servers.sh upserts every declared server on each deploy "
            "and prunes rows it does not declare, so unregistering one here is "
            "undone by the next deploy — and re-registering one it does not "
            "declare is pruned. Surfaced as a first-class field so a client can "
            "disable the affordance rather than parsing metadata for provenance."
        ),
    )
    total_tool_count: int = Field(
        default=0,
        description=(
            "Every tool on this server including withheld ones and those "
            "scoped to workspaces the operator is not in — the true total, as "
            "distinct from the reachable count on the contract facet."
        ),
    )


class ServerListResponse(BaseModel):
    """Response model for listing servers."""

    servers: list[ServerResponse]
    count: int


class HealthCheckResponse(BaseModel):
    """Response model for health check."""

    server_id: str
    status: HealthStatus
    last_seen: str | None = None
    consecutive_failures: int = 0


class AllHealthResponse(BaseModel):
    """Response model for all servers health check."""

    servers: dict[str, HealthStatus]
    healthy_count: int
    total_count: int


class RefreshResponse(BaseModel):
    """Response model for server refresh."""

    server_id: str
    tools: list["ToolResponse"]
    tool_count: int


class ToolResponse(BaseModel):
    """Response model for tool definition (used in RefreshResponse)."""

    model_config = {"from_attributes": True}

    name: str
    server_id: str
    title: str | None = None
    description: str = ""
    input_schema: dict = Field(default_factory=dict)
    output_schema: dict | None = None
    capabilities: list[str] = Field(default_factory=list)
    qualified_name: str


def _is_declaratively_managed(server: ServerRegistration) -> bool:
    """Whether the Helm chart owns this registration rather than the API.

    ``register-servers.sh`` upserts every server the chart declares on each
    deploy and prunes rows it does not, so an API-side unregister of a declared
    server is undone by the next deploy and an API-side registration of an
    undeclared one is pruned. Without provenance on the row an operator cannot
    tell which of those they are about to do.
    """
    return bool(server.metadata.get("managed_by"))


def _is_self_publishing(server: ServerRegistration) -> bool:
    """Whether this server builds its tool set at runtime and publishes changes.

    ``roots-mlops-capabilities`` is the case: ``RegisterCapability`` mutates its live
    tool list, so Xylem's projection is stale until it re-introspects. Such a
    server needs a refresh path reachable without platform admin, because the
    analyst registering a capability is not an administrator.

    Declared in the registry rather than hardcoded, so the set of servers that
    may be refreshed by a non-admin is configuration an operator can see.
    """
    return bool(server.metadata.get("self_publishing"))


def _workspace_visible(
    tools: list[ToolDefinition], context: RequestContextDep
) -> list[ToolDefinition]:
    """Narrow a tool list to what this caller is entitled to see.

    A platform admin sees everything. Everyone else sees globally-unscoped tools
    plus their own workspace's. Refresh used to return whatever the target server
    answered, unfiltered — and ``roots-mlops-capabilities``' ``list_tools`` enumerates
    the entire dynamic registry, so the response handed one tenant every other
    tenant's capability definitions.
    """
    if context.is_platform_admin:
        return tools
    return [
        t
        for t in tools
        if t.workspace_id is None or t.workspace_id == context.workspace_id
    ]


def server_to_contract(
    server: ServerRegistration, tool_count: int = 0
) -> ServerContractResponse:
    """Project a server for anyone with ``read``."""
    return ServerContractResponse(
        id=server.id,
        name=server.name,
        transport=server.transport,
        tool_group=server.tool_group,
        health_status=server.health_status,
        last_seen=server.last_seen.isoformat() if server.last_seen else None,
        tool_count=tool_count,
    )


def server_to_operations(
    server: ServerRegistration, total_tool_count: int = 0
) -> ServerOperationsResponse:
    """Project a server's operational detail for a platform admin."""
    return ServerOperationsResponse(
        id=server.id,
        endpoint=server.endpoint,
        transport=server.transport,
        heartbeat_enabled=server.heartbeat_enabled,
        heartbeat_interval_seconds=server.heartbeat_interval_seconds,
        auth_strategy=server.auth_strategy,
        user_identity_header=server.user_identity_header,
        consecutive_failures=server.consecutive_failures,
        registered_at=server.registered_at.isoformat()
        if server.registered_at
        else None,
        metadata=server.metadata,
        declaratively_managed=_is_declaratively_managed(server),
        total_tool_count=total_tool_count,
    )


def server_to_response(server: ServerRegistration) -> ServerResponse:
    """Convert ServerRegistration to ServerResponse."""
    return ServerResponse(
        id=server.id,
        name=server.name,
        endpoint=server.endpoint,
        transport=server.transport,
        tool_group=server.tool_group,
        heartbeat_enabled=server.heartbeat_enabled,
        heartbeat_interval_seconds=server.heartbeat_interval_seconds,
        health_status=server.health_status,
        consecutive_failures=server.consecutive_failures,
        registered_at=server.registered_at.isoformat()
        if server.registered_at
        else None,
        last_seen=server.last_seen.isoformat() if server.last_seen else None,
        metadata=server.metadata,
    )


class ToolOverrideRequest(BaseModel):
    """Request model for curating one tool.

    ``None`` means "not overridden" and is distinct from a value that is empty:
    ``description=None`` keeps what the server advertises, ``description=""``
    blanks it deliberately, so an operator can strip a misleading description
    without inventing replacement prose.

    A request that sets nothing reverts the tool — the same outcome as DELETE,
    since an override that changes nothing is stored as NULL.
    """

    hidden: bool = Field(
        default=False,
        description=(
            "Withhold this tool from every agent that could otherwise reach it. "
            "Not per-principal authorization — that belongs to Warden."
        ),
    )
    title: str | None = None
    description: str | None = Field(
        default=None,
        description=(
            "Replacement description. The field most worth curating: it is what "
            "an LLM reads to decide whether to call the tool."
        ),
    )
    input_schema: dict | None = Field(
        default=None,
        description=(
            "Replacement JSON Schema. Replaces wholesale rather than merging — "
            "a half-merged schema is not reliably a valid one."
        ),
    )
    capabilities: list[str] | None = None


class ToolOverrideResponse(BaseModel):
    """A curated override as returned to an operator."""

    hidden: bool = False
    title: str | None = None
    description: str | None = None
    input_schema: dict | None = None
    capabilities: list[str] | None = None
    updated_by: str | None = None
    updated_at: str | None = None


class ServerToolResponse(BaseModel):
    """One tool on the tool facet.

    ``definition`` is always the *effective* tool — what an agent would be
    shown. ``override`` and ``introspected`` are populated only for a platform
    admin, who needs to see what changed in order to change it back; for
    everyone else the curation is invisible, which is rather the point of it.
    """

    definition: ToolResponse
    override: ToolOverrideResponse | None = None
    introspected: ToolResponse | None = None
    curatable_by_me: bool = Field(
        default=False,
        description=(
            "Whether *this* caller may curate *this* tool. Curation is "
            "platform-admin only, whatever the tool's workspace stamp, so this "
            "reports the same predicate the write routes are gated on. Reported "
            "per tool rather than left to the client to infer: a client that "
            "recomputed the rule would eventually either hide an action the "
            "caller may take or advertise one that 403s."
        ),
    )


class ServerToolsResponse(BaseModel):
    """The tool facet for one server."""

    server_id: str
    tools: list[ServerToolResponse]
    tool_count: int = Field(
        description="Tools visible to the caller, excluding any withheld"
    )
    hidden_count: int = Field(
        description=(
            "Tools withheld by an operator. Reported rather than silently "
            "omitted: a shorter list with no explanation makes an agent's "
            "refusal to use a tool impossible to diagnose."
        )
    )


def tool_to_response(tool: ToolDefinition) -> ToolResponse:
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


def _validate_auth_pairing(
    auth_strategy: AuthStrategy, auth_config: dict | None
) -> None:
    """Reject an auth strategy its configuration cannot satisfy.

    Shared by registration and update so a PATCH cannot arrive at a combination
    a POST would have refused. A partial update must check the *effective* pair
    — the strategy it is setting against the config already stored, or vice
    versa — since either half can arrive without the other.

    Raises:
        HTTPException: 422 when the strategy and configuration disagree.
    """
    if auth_strategy == AuthStrategy.ON_BEHALF_OF_FORWARDED:
        if auth_config and "bearer_token" in auth_config:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="auth_strategy=on_behalf_of is incompatible with bearer_token in auth_config",
            )
    if auth_strategy in (
        AuthStrategy.MTLS_ON_BEHALF_OF_FORWARDED,
        AuthStrategy.MTLS_SERVICE,
    ):
        if not auth_config or "client_cert" not in auth_config:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"auth_strategy={auth_strategy.value} requires client_cert in auth_config",
            )


@router.post(
    "/servers",
    response_model=ServerResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_platform_admin())],
)
async def register_server(
    request: ServerRegistrationRequest,
    context: RequestContextDep,
    gateway: GatewayServiceDep,
) -> ServerResponse:
    """Register a new MCP server.

    If a server with the same ID already exists, it will be updated.
    """
    _validate_auth_pairing(request.auth_strategy, request.auth_config)

    try:
        registration = ServerRegistration(
            id=request.id,
            name=request.name,
            endpoint=request.endpoint,
            transport=request.transport,
            tool_group=request.tool_group,
            heartbeat_enabled=request.heartbeat_enabled,
            heartbeat_interval_seconds=request.heartbeat_interval_seconds,
            auth_strategy=request.auth_strategy,
            auth_config=request.auth_config,
            user_identity_header=request.user_identity_header,
            metadata=request.metadata,
        )

        result = await gateway.register_server(
            registration=registration,
            context=context,
            introspect=request.introspect,
        )

        logger.info(
            f"Registered server {result.id}",
            server_id=result.id,
            workspace_id=context.workspace_id,
            principal_id=context.principal_id,
        )
        return server_to_response(result)

    except ServerUnreachableError as e:
        logger.error(f"Server unreachable during registration: {e}")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Server unreachable: {str(e)}",
        )
    except Exception as e:
        logger.exception(f"Error registering server {request.id}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to register server: {str(e)}",
        )


@router.get("/servers", dependencies=[Depends(require_scope("read"))])
async def list_servers(
    context: RequestContextDep,
    gateway: GatewayServiceDep,
    tool_group: str | None = Query(default=None, description="Filter by tool group"),
    cursor: str | None = Query(
        default=None, description="Cursor for pagination (opaque string)"
    ),
    limit: int = Query(
        default=50, ge=1, le=100, description="Maximum items to return (1-100)"
    ),
) -> PaginatedResponse[ServerContractResponse]:
    """List registered MCP servers — the inventory facet.

    Returns what each server *offers*, not where it lives. ``endpoint``,
    ``metadata``, heartbeat configuration and auth strategy are on
    ``GET /servers/{id}/operations``, behind platform admin: operating the
    platform needs them, using it does not.

    ``tool_count`` is what the caller can reach, so it differs legitimately
    between an analyst and an operator on the same server.
    """
    try:
        all_servers = await gateway.list_servers(tool_group=tool_group)

        offset = decode_cursor(cursor)
        paginated = all_servers[offset : offset + limit]
        has_more = offset + limit < len(all_servers)
        next_cursor = encode_cursor(offset + limit) if has_more else None

        # One grouped query for the page rather than a count per server, so the
        # cheapest facet does not become the most expensive.
        counts = await gateway.count_tools_by_server(
            workspace_id=None if context.is_platform_admin else context.workspace_id,
        )

        return PaginatedResponse[ServerContractResponse](
            items=[
                server_to_contract(s, tool_count=counts.get(s.id, 0)) for s in paginated
            ],
            next_cursor=next_cursor,
            has_more=has_more,
        )
    except Exception as e:
        logger.exception("Error listing servers")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to list servers: {str(e)}",
        )


@router.get(
    "/servers/{server_id}",
    response_model=ServerContractResponse,
    dependencies=[Depends(require_scope("read"))],
)
async def get_server(
    context: RequestContextDep,
    gateway: GatewayServiceDep,
    server_id: str = Path(..., description="Server identifier"),
) -> ServerContractResponse:
    """Get one server's contract — what it offers.

    Operational detail is on ``GET /servers/{id}/operations``. This route also
    gained an explicit ``read`` dependency; it previously relied on
    AuthMiddleware alone, which authenticates but asserts nothing about scope,
    so a principal with no read scope could still read the registry.
    """
    try:
        server = await gateway.get_server(server_id)
        if not server:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Server {server_id} not found",
            )
        counts = await gateway.count_tools_by_server(
            workspace_id=None if context.is_platform_admin else context.workspace_id,
        )
        return server_to_contract(server, tool_count=counts.get(server_id, 0))
    except HTTPException:
        raise
    except Exception as e:
        logger.exception(f"Error getting server {server_id}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to get server: {str(e)}",
        )


@router.get(
    "/servers/{server_id}/operations",
    response_model=ServerOperationsResponse,
    dependencies=[Depends(require_platform_admin())],
)
async def get_server_operations(
    context: RequestContextDep,
    gateway: GatewayServiceDep,
    server_id: str = Path(..., description="Server identifier"),
) -> ServerOperationsResponse:
    """Get a server's operational detail — platform admin only.

    Where it lives, how it authenticates, how it is polled, and its true tool
    total including withheld tools and tools scoped to workspaces the operator
    is not a member of.

    Gated on platform admin rather than a scope because the blast radius is the
    platform: ``endpoint`` and ``metadata`` describe how Xylem reaches a server
    every tenant shares.
    """
    server = await gateway.get_server(server_id)
    if not server:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Server {server_id} not found",
        )
    try:
        totals = await gateway.count_tools_by_server(
            workspace_id=None, include_hidden=True
        )
    except Exception as e:
        logger.exception(f"Error counting tools for server {server_id}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to read server operations: {str(e)}",
        )
    return server_to_operations(server, total_tool_count=totals.get(server_id, 0))


@router.patch(
    "/servers/{server_id}",
    response_model=ServerOperationsResponse,
    dependencies=[Depends(require_platform_admin())],
)
async def update_server(
    request: ServerUpdateRequest,
    context: RequestContextDep,
    gateway: GatewayServiceDep,
    server_id: str = Path(..., description="Server identifier"),
) -> ServerOperationsResponse:
    """Update part of a server's registration — platform admin only.

    Closes the gap that made this surface not-quite-CRUD: until now the only way
    to change a registered server was to re-POST its whole registration through
    the upsert, so editing one field meant restating every other one.

    Gated on platform admin rather than a scope, matching register and
    unregister: changing where a server lives or how it authenticates
    reconfigures a server every tenant shares, and no workspace role can speak
    for that blast radius.

    Only the fields present in the body are written. Anything omitted is left
    alone — including the observed-state fields the heartbeat owns, which a
    read-modify-write of the whole row would have quietly reverted.

    Returns the operations projection rather than the contract: the caller just
    changed operational fields, and answering with the contract-only view would
    hide the very thing they changed.
    """
    updates = request.model_dump(exclude_none=True)

    server = await gateway.get_server(server_id)
    if not server:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Server {server_id} not found",
        )

    # Check the effective pair, not just what this request carries: setting
    # mtls_service alone must still be refused when no client_cert is stored,
    # and dropping the client_cert out of auth_config must be refused while an
    # mTLS strategy is in force.
    _validate_auth_pairing(
        updates.get("auth_strategy", server.auth_strategy),
        updates.get("auth_config", server.auth_config),
    )

    try:
        updated = await gateway.update_server(server_id, updates)
    except ValueError as e:
        # The store's own allowlist, which the request model already enforces —
        # kept as a 422 rather than a 500 so the two never disagree silently.
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(e),
        )
    except Exception as e:
        logger.exception(f"Error updating server {server_id}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to update server: {str(e)}",
        )

    if not updated:
        # Deleted between the read and the write.
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Server {server_id} not found",
        )

    logger.info(
        f"Updated server {server_id}",
        server_id=server_id,
        fields=sorted(updates),
        principal_id=context.principal_id,
        workspace_id=context.workspace_id,
    )

    totals = await gateway.count_tools_by_server(workspace_id=None, include_hidden=True)
    return server_to_operations(updated, total_tool_count=totals.get(server_id, 0))


@router.delete(
    "/servers/{server_id}",
    dependencies=[Depends(require_platform_admin())],
)
async def unregister_server(
    context: RequestContextDep,
    gateway: GatewayServiceDep,
    server_id: str = Path(..., description="Server identifier"),
) -> dict[str, str]:
    """Unregister an MCP server."""
    try:
        deleted = await gateway.unregister_server(server_id)
        if not deleted:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Server {server_id} not found",
            )

        logger.info(
            f"Unregistered server {server_id}",
            server_id=server_id,
            workspace_id=context.workspace_id,
            principal_id=context.principal_id,
        )
        return {"status": "deleted", "server_id": server_id}

    except HTTPException:
        raise
    except Exception as e:
        logger.exception(f"Error unregistering server {server_id}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to unregister server: {str(e)}",
        )


def _override_to_response(override: ToolOverride) -> ToolOverrideResponse:
    """Project a stored override for an operator."""
    return ToolOverrideResponse(
        hidden=override.hidden,
        title=override.title,
        description=override.description,
        input_schema=override.input_schema,
        capabilities=override.capabilities,
        updated_by=override.updated_by,
        updated_at=override.updated_at.isoformat() if override.updated_at else None,
    )


def _tool_facet_entry(
    introspected: ToolDefinition,
    override: ToolOverride | None,
    *,
    for_admin: bool,
    context: RequestContextDep | None = None,
) -> ServerToolResponse:
    """Build one tool-facet entry, disclosing curation only to an operator."""
    effective = introspected.with_override(override)
    # Curation is platform-admin only, on one axis, so what the UI offers is the
    # same predicate the write routes are gated on. Derived from the context
    # rather than restated as a rule: restating it is how a client ends up hiding
    # an action the caller may take, or advertising one that 403s.
    curatable = bool(context is not None and context.is_platform_admin)
    if not for_admin:
        return ServerToolResponse(
            definition=tool_to_response(effective),
            curatable_by_me=curatable,
        )
    return ServerToolResponse(
        definition=tool_to_response(effective),
        override=_override_to_response(override) if override else None,
        introspected=tool_to_response(introspected),
        curatable_by_me=curatable,
    )


@router.get(
    "/servers/{server_id}/tools",
    response_model=ServerToolsResponse,
    dependencies=[Depends(require_scope("read"))],
)
async def list_server_tools(
    context: RequestContextDep,
    gateway: GatewayServiceDep,
    server_id: str = Path(..., description="Server identifier"),
) -> ServerToolsResponse:
    """List the tools one server exposes — the contract facet.

    Gated on ``read``, not platform admin: understanding what an agent can do is
    ordinary analyst work, and the tools a server exposes are the most useful
    thing to know about it. An operator additionally sees each tool's curation.

    Scope differs by caller by design. A non-admin sees globally visible tools
    plus their own workspace's; an admin gets the administrative view across
    every workspace, because a tool scoped to a workspace they are not in is
    still theirs to operate. So two callers legitimately see different counts for
    the same server.

    Withheld tools are counted rather than silently dropped: a shorter list with
    no explanation makes an agent's refusal to use a tool impossible to
    diagnose.
    """
    server = await gateway.get_server(server_id)
    if not server:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Server {server_id} not found",
        )

    try:
        pairs = await gateway.list_curated_tools(
            server_id,
            workspace_id=None if context.is_platform_admin else context.workspace_id,
        )
    except Exception as e:
        logger.exception(f"Error listing tools for server {server_id}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to list tools: {str(e)}",
        )

    # An admin keeps hidden tools in the list — they cannot un-hide what they
    # cannot see. Everyone else gets them withheld but counted.
    visible: list[ServerToolResponse] = []
    hidden_count = 0
    for introspected, override in pairs:
        if override and override.hidden and not context.is_platform_admin:
            hidden_count += 1
            continue
        visible.append(
            _tool_facet_entry(
                introspected,
                override,
                for_admin=context.is_platform_admin,
                context=context,
            )
        )

    return ServerToolsResponse(
        server_id=server_id,
        tools=visible,
        tool_count=len(visible),
        hidden_count=hidden_count,
    )


@router.get(
    "/servers/{server_id}/tools/{tool_name}",
    response_model=ServerToolResponse,
    dependencies=[Depends(require_scope("read"))],
)
async def get_server_tool(
    context: RequestContextDep,
    gateway: GatewayServiceDep,
    server_id: str = Path(..., description="Server identifier"),
    tool_name: str = Path(..., description="Tool name"),
) -> ServerToolResponse:
    """Get one tool's effective definition, with its schemas.

    A withheld tool answers 404 for a non-admin rather than 403. A 403 would
    confirm the tool exists and is merely being kept from them, which leaks the
    curation this is meant to apply; 404 matches what the list facet showed them.
    """
    curation = await gateway.get_tool_curation(server_id, tool_name)
    if curation is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Tool {tool_name} not found on server {server_id}",
        )

    introspected, override = curation

    # Workspace-scoped tools belong to their workspace; an admin sees all.
    if not context.is_platform_admin:
        if (
            introspected.workspace_id is not None
            and introspected.workspace_id != context.workspace_id
        ):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Tool {tool_name} not found on server {server_id}",
            )
        if override and override.hidden:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Tool {tool_name} not found on server {server_id}",
            )

    return _tool_facet_entry(
        introspected,
        override,
        for_admin=context.is_platform_admin,
        context=context,
    )


async def _load_tool_for_curation(
    gateway: GatewayServiceDep,
    server_id: str,
    tool_name: str,
) -> tuple[ToolDefinition, ToolOverride | None]:
    """Load a tool for a curation write, or 404/409."""
    server = await gateway.get_server(server_id)
    if not server:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Server {server_id} not found",
        )
    curation = await gateway.get_tool_curation(server_id, tool_name)
    if curation is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Tool {tool_name} not found on server {server_id}",
        )
    return curation


@router.put(
    "/servers/{server_id}/tools/{tool_name}/override",
    response_model=ServerToolResponse,
    dependencies=[Depends(require_platform_admin())],
)
async def put_tool_override(
    request: ToolOverrideRequest,
    context: RequestContextDep,
    gateway: GatewayServiceDep,
    server_id: str = Path(..., description="Server identifier"),
    tool_name: str = Path(..., description="Tool name"),
) -> ServerToolResponse:
    """Curate one tool — reword it, narrow its schema, or withhold it.

    The override is desired state, held apart from the introspected columns, so
    it survives the next refresh instead of being erased by it. Upstream stays
    the source of truth for which tools exist; the platform owns what is
    exposed.

    Platform-admin only, whatever the tool's workspace stamp. A tool's
    definition is what every agent that can reach it is told the tool does, so
    changing one is a platform act — a workspace owner holds ``manage`` inside
    its own workspace and that is not the same authority. Gated at the route, so
    a non-admin is refused before any lookup confirms the tool exists.

    Curation is not authorization. ``hidden`` withholds a tool from every agent
    that could otherwise reach it and cannot express "hidden from this
    principal"; per-principal tool grants belong to Warden.
    """
    await _load_tool_for_curation(gateway, server_id, tool_name)

    override = ToolOverride(
        hidden=request.hidden,
        title=request.title,
        description=request.description,
        input_schema=request.input_schema,
        capabilities=request.capabilities,
        updated_by=context.principal_id,
        updated_at=datetime.now(UTC),
    )

    if not await gateway.put_tool_override(server_id, tool_name, override):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Tool {tool_name} not found on server {server_id}",
        )

    logger.info(
        f"Curated tool {tool_name} on {server_id}",
        server_id=server_id,
        tool_name=tool_name,
        hidden=override.hidden,
        principal_id=context.principal_id,
        workspace_id=context.workspace_id,
    )

    curation = await gateway.get_tool_curation(server_id, tool_name)
    return _tool_facet_entry(curation[0], curation[1], for_admin=True, context=context)


@router.delete(
    "/servers/{server_id}/tools/{tool_name}/override",
    response_model=ServerToolResponse,
    dependencies=[Depends(require_platform_admin())],
)
async def delete_tool_override(
    context: RequestContextDep,
    gateway: GatewayServiceDep,
    server_id: str = Path(..., description="Server identifier"),
    tool_name: str = Path(..., description="Tool name"),
) -> ServerToolResponse:
    """Revert one tool to exactly what its server advertises.

    Idempotent: reverting an uncurated tool succeeds and changes nothing, since
    the caller's intent — "this tool should be as upstream describes it" — is
    already satisfied.
    """
    await _load_tool_for_curation(gateway, server_id, tool_name)

    if not await gateway.delete_tool_override(server_id, tool_name):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Tool {tool_name} not found on server {server_id}",
        )

    logger.info(
        f"Reverted tool {tool_name} on {server_id} to its introspected definition",
        server_id=server_id,
        tool_name=tool_name,
        principal_id=context.principal_id,
    )

    curation = await gateway.get_tool_curation(server_id, tool_name)
    return _tool_facet_entry(curation[0], curation[1], for_admin=True, context=context)


@router.post(
    "/servers/{server_id}/refresh",
    response_model=RefreshResponse,
    dependencies=[Depends(require_platform_admin())],
)
async def refresh_server(
    context: RequestContextDep,
    gateway: GatewayServiceDep,
    server_id: str = Path(..., description="Server identifier"),
) -> RefreshResponse:
    """Refresh tool definitions for a server.

    Platform-admin only. Refresh reads as non-destructive but is not: it wipes
    the server's whole tool projection (``DELETE FROM mcp_tools WHERE
    server_id = $1``) and rebuilds it from whatever the target server answers to
    *this* caller. Under a ``write`` gate any workspace member could therefore
    replace a platform-global projection, and the response returned the
    re-introspected tool set unfiltered — for ``roots-mlops-capabilities``, whose
    ``list_tools`` enumerates the entire dynamic registry, that meant reading
    other workspaces' tool definitions.

    A server that builds its tool set at runtime publishes changes through
    ``POST /servers/{server_id}/refresh/self`` instead, which only accepts a
    server the registry marks ``self_publishing``.
    """
    return await _do_refresh(context, gateway, server_id)


async def _do_refresh(
    context: RequestContextDep,
    gateway: GatewayServiceDep,
    server_id: str,
) -> RefreshResponse:
    """Re-introspect one server and report the tools this caller may see."""
    try:
        tools = await gateway.refresh_server(server_id, context)
        visible = _workspace_visible(tools, context)
        return RefreshResponse(
            server_id=server_id,
            tools=[tool_to_response(t) for t in visible],
            tool_count=len(visible),
        )
    except ServerNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Server {server_id} not found",
        )
    except Exception as e:
        logger.exception(f"Error refreshing server {server_id}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to refresh server: {str(e)}",
        )


@router.post(
    "/servers/{server_id}/refresh/self",
    response_model=RefreshResponse,
    dependencies=[Depends(require_scope("write"))],
)
async def refresh_self_publishing_server(
    context: RequestContextDep,
    gateway: GatewayServiceDep,
    server_id: str = Path(..., description="Server identifier"),
) -> RefreshResponse:
    """Republish the tool set of a server that builds it at runtime.

    The one refresh path a non-admin may take, and only for a server the registry
    marks ``self_publishing`` — ``roots-mlops-capabilities``, whose
    ``RegisterCapability`` mutates its live tool list on an analyst's behalf. A
    platform-admin gate here would leave every non-admin's new capability
    missing from the agent's tool menu until the next periodic refresh, which is
    the behaviour this route exists to preserve.

    It is not the generic refresh with a softer gate. Any other server is a 404,
    so ``write`` cannot be turned into "wipe and rebuild an arbitrary server's
    projection", and the response is narrowed to the caller's own workspace, so
    it cannot be turned into a read of another tenant's capabilities either.
    """
    server = await gateway.get_server(server_id)
    if not server or not _is_self_publishing(server):
        # Deliberately 404 rather than 403: whether a server exists but is not
        # self-publishing is not something a non-admin needs to learn here, and
        # the generic admin-gated route is the only way to refresh one.
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Server {server_id} not found",
        )
    return await _do_refresh(context, gateway, server_id)


@router.get(
    "/servers/{server_id}/health",
    response_model=HealthCheckResponse,
    dependencies=[Depends(require_scope("read"))],
)
async def get_server_health(
    context: RequestContextDep,
    gateway: GatewayServiceDep,
    server_id: str = Path(..., description="Server identifier"),
) -> HealthCheckResponse:
    """Get health status for a server."""
    try:
        status_result = await gateway.get_server_health(server_id, context)
        server = await gateway.get_server(server_id)

        return HealthCheckResponse(
            server_id=server_id,
            status=status_result,
            last_seen=server.last_seen.isoformat()
            if server and server.last_seen
            else None,
            consecutive_failures=server.consecutive_failures if server else 0,
        )
    except ServerNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Server {server_id} not found",
        )
    except Exception as e:
        logger.exception(f"Error checking health for server {server_id}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to check server health: {str(e)}",
        )


@router.get(
    "/health",
    response_model=AllHealthResponse,
    dependencies=[Depends(require_scope("read"))],
)
async def get_all_health(
    context: RequestContextDep,
    gateway: GatewayServiceDep,
) -> AllHealthResponse:
    """Get health status for all registered servers."""
    try:
        results = await gateway.check_all_health(context)
        healthy_count = sum(1 for s in results.values() if s == HealthStatus.HEALTHY)

        return AllHealthResponse(
            servers=results,
            healthy_count=healthy_count,
            total_count=len(results),
        )
    except Exception as e:
        logger.exception("Error checking health for all servers")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to check servers health: {str(e)}",
        )
