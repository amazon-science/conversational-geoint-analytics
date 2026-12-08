"""Agent definition CRUD endpoints.

Provides endpoints for managing agent definitions:
- POST /agents — Create a new agent
- GET /agents — List all agents
- GET /agents/{id} — Get agent by ID
- PUT /agents/{id} — Update agent
- DELETE /agents/{id} — Delete agent

All endpoints require Warden authentication via AuthMiddleware.
Agent definitions are workspace-scoped for multi-tenant isolation.
"""

import base64

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from fangorn.entmoot.api.dependencies import SystemPromptServiceDep
from fangorn.entmoot.application.builtin_agents import BUILTIN_AGENT_MODES
from fangorn.entmoot.domain.models.agent import (
    AgentCreateRequest,
    AgentDefinition,
    AgentUpdateRequest,
)
from fangorn.heartwood import RequestContext
from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import PaginatedResponse
from fangorn.warden.client import get_request_context
from fangorn.warden.client.fastapi import require_scope

router = APIRouter()


def _get_store(request: Request):
    """Get agent store from app state."""
    if not hasattr(request.app.state, "agent_store"):
        raise HTTPException(
            status_code=503,
            detail="Agent store not initialized",
        )
    return request.app.state.agent_store


def _encode_cursor(offset: int) -> str:
    """Encode an offset as a cursor string."""
    return base64.urlsafe_b64encode(str(offset).encode()).decode()


def _decode_cursor(cursor: str | None) -> int:
    """Decode a cursor string to an offset."""
    if cursor is None:
        return 0
    try:
        return int(base64.urlsafe_b64decode(cursor.encode()).decode())
    except (ValueError, UnicodeDecodeError):
        return 0


@router.post(
    "/agents",
    response_model=AgentDefinition,
    status_code=201,
    dependencies=[Depends(require_scope("write"))],
)
async def create_agent(
    request: Request,
    agent_request: AgentCreateRequest,
    context: RequestContext = Depends(get_request_context),
) -> AgentDefinition:
    """Create a new agent definition.

    Args:
        request: FastAPI request
        agent_request: Agent creation request
        context: Validated request context with workspace and principal

    Returns:
        Created agent definition
    """
    store = _get_store(request)
    workspace_id = context.workspace_id

    existing = await store.get(agent_request.id, workspace_id=workspace_id)
    if existing:
        raise HTTPException(
            status_code=409,
            detail=f"Agent '{agent_request.id}' already exists",
        )

    # An agent created without an explicit model carries no model and routes
    # through the platform LLM policy at execution time — there is no config
    # default to fall back to.
    model_id = agent_request.model_id or ""

    agent = AgentDefinition(
        id=agent_request.id,
        name=agent_request.name,
        description=agent_request.description,
        system_prompt=agent_request.system_prompt,
        tool_groups=agent_request.tool_groups,
        execution_mode=agent_request.execution_mode,
        model_id=model_id,
        max_iterations=agent_request.max_iterations,
        metadata=agent_request.metadata,
        workspace_id=workspace_id,
    )

    created = await store.save(agent)
    logger.info(
        f"Created agent: {created.id}",
        agent_id=created.id,
        workspace_id=workspace_id,
        principal_id=context.principal_id,
    )
    return created


@router.get("/agents")
async def list_agents(
    request: Request,
    system_prompt: SystemPromptServiceDep,
    context: RequestContext = Depends(get_request_context),
    include_system: bool = True,
    cursor: str | None = Query(
        default=None, description="Cursor for pagination (opaque string)"
    ),
    limit: int = Query(
        default=50, ge=1, le=100, description="Maximum items to return (1-100)"
    ),
) -> PaginatedResponse[AgentDefinition]:
    """List all agent definitions in the workspace with pagination.

    Args:
        request: FastAPI request
        context: Validated request context with workspace and principal
        include_system: Whether to include system templates (default: True)
        cursor: Opaque cursor for fetching the next page
        limit: Maximum number of items to return (1-100)

    Returns:
        Paginated list of agent definitions for the workspace. Builtin
        agents (e.g. "chat") are listed first — they require no setup and
        can be submitted to POST /executions as-is.
    """
    store = _get_store(request)
    stored = await store.list_agents(workspace_id=context.workspace_id)

    # Builtins are framework config, not stored data, so they never come back
    # from the store. List them up front so callers can discover "chat"
    # without reading the source or guessing the magic string.
    builtins = [
        await system_prompt.listed_builtin_agent(mode)
        for mode in sorted(BUILTIN_AGENT_MODES)
    ]
    agents = builtins + stored

    if not include_system:
        agents = [a for a in agents if not a.metadata.get("is_system_template")]

    offset = _decode_cursor(cursor)
    paginated = agents[offset : offset + limit]
    has_more = offset + limit < len(agents)
    next_cursor = _encode_cursor(offset + limit) if has_more else None

    return PaginatedResponse[AgentDefinition](
        items=paginated,
        next_cursor=next_cursor,
        has_more=has_more,
    )


@router.get("/agents/{agent_id}", response_model=AgentDefinition)
async def get_agent(
    request: Request,
    agent_id: str,
    system_prompt: SystemPromptServiceDep,
    context: RequestContext = Depends(get_request_context),
) -> AgentDefinition:
    """Get an agent definition by ID.

    Args:
        request: FastAPI request
        agent_id: Agent identifier
        context: Validated request context with workspace and principal

    Returns:
        Agent definition
    """
    if agent_id in BUILTIN_AGENT_MODES:
        return await system_prompt.listed_builtin_agent(agent_id)

    store = _get_store(request)
    agent = await store.get(agent_id, workspace_id=context.workspace_id)
    if not agent:
        raise HTTPException(
            status_code=404,
            detail=f"Agent '{agent_id}' not found",
        )
    return agent


@router.put(
    "/agents/{agent_id}",
    response_model=AgentDefinition,
    dependencies=[Depends(require_scope("write"))],
)
async def update_agent(
    request: Request,
    agent_id: str,
    update_request: AgentUpdateRequest,
    context: RequestContext = Depends(get_request_context),
) -> AgentDefinition:
    """Update an agent definition.

    Args:
        request: FastAPI request
        agent_id: Agent identifier
        update_request: Fields to update
        context: Validated request context with workspace and principal

    Returns:
        Updated agent definition
    """
    store = _get_store(request)
    workspace_id = context.workspace_id

    existing = await store.get(agent_id, workspace_id=workspace_id)
    if not existing:
        raise HTTPException(
            status_code=404,
            detail=f"Agent '{agent_id}' not found",
        )

    updates = update_request.model_dump(exclude_none=True)
    updated = await store.update(agent_id, updates, workspace_id=workspace_id)
    logger.info(
        f"Updated agent: {agent_id}",
        agent_id=agent_id,
        workspace_id=workspace_id,
        principal_id=context.principal_id,
    )
    return updated


@router.delete(
    "/agents/{agent_id}",
    status_code=204,
    dependencies=[Depends(require_scope("write"))],
)
async def delete_agent(
    request: Request,
    agent_id: str,
    context: RequestContext = Depends(get_request_context),
) -> None:
    """Delete an agent definition.

    Args:
        request: FastAPI request
        agent_id: Agent identifier
        context: Validated request context with workspace and principal
    """
    store = _get_store(request)
    workspace_id = context.workspace_id

    existing = await store.get(agent_id, workspace_id=workspace_id)
    if existing and existing.metadata.get("is_system_template"):
        raise HTTPException(
            status_code=403,
            detail=f"Agent '{agent_id}' is a system template and cannot be deleted",
        )

    deleted = await store.delete(agent_id, workspace_id=workspace_id)
    if not deleted:
        raise HTTPException(
            status_code=404,
            detail=f"Agent '{agent_id}' not found",
        )
    logger.info(
        f"Deleted agent: {agent_id}",
        agent_id=agent_id,
        workspace_id=workspace_id,
        principal_id=context.principal_id,
    )
