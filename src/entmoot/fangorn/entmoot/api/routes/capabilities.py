"""Operator actions on a workspace's registered capabilities.

POST /capabilities/{name}/rollback — restore an earlier version, returns 202

A rollback runs on the worker as an execution: the response carries its id, and
GET /executions/{id}/status reports its progress and, once it ends, its result
(``output_summary``) or error.
"""

from fastapi import APIRouter, Depends, HTTPException, Path, Request, status

from fangorn.entmoot.api.dependencies import AppDependencies, get_dependencies
from fangorn.entmoot.application.capability_rollback import enqueue_rollback
from fangorn.entmoot.domain.models.capability_rollback import (
    CapabilityRollbackAccepted,
    CapabilityRollbackRequest,
)
from fangorn.heartwood import RequestContext
from fangorn.heartwood.logging import logger
from fangorn.heartwood.utils.constants import HEADER_WORKSPACE_ID
from fangorn.heartwood.utils.naming import MAX_CAPABILITY_NAME_LENGTH
from fangorn.warden.client import get_request_context
from fangorn.warden.client.fastapi import require_scope

router = APIRouter(tags=["capabilities"])


def require_direct_request(
    request: Request,
    context: RequestContext = Depends(get_request_context),
) -> RequestContext:
    """Admit only a request that names its workspace and acts directly.

    The request must name its workspace in ``X-Fangorn-Workspace``, so a
    rollback never lands in a workspace Warden picked by default, and Warden must
    have resolved that same workspace. A delegated execution, such as a
    scheduled script, is refused whatever its grantor's role. Ownership is
    Warden's ``manage`` scope, checked by ``require_scope`` on the route.

    Runs before the body is read, so a refused caller learns nothing about it.

    Raises:
        HTTPException: 403 when any of these does not hold.
    """
    named = request.headers.get(HEADER_WORKSPACE_ID)
    reason = None
    if not named or named != context.workspace_id:
        reason = (
            f"The request must name the workspace it acts in ({HEADER_WORKSPACE_ID})"
        )
    elif context.is_delegated:
        reason = "A delegated execution cannot roll a capability back"
    if reason is not None:
        logger.warning(
            f"Capability rollback refused: {reason}",
            principal_id=context.principal_id,
            workspace_id=context.workspace_id,
            path=request.url.path,
        )
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=reason)
    return context


@router.post(
    "/capabilities/{name}/rollback",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=CapabilityRollbackAccepted,
    dependencies=[Depends(require_scope("manage"))],
)
async def rollback_capability(
    body: CapabilityRollbackRequest,
    name: str = Path(
        pattern=r"^[A-Za-z0-9_-]+$", max_length=MAX_CAPABILITY_NAME_LENGTH
    ),
    context: RequestContext = Depends(require_direct_request),
    deps: AppDependencies = Depends(get_dependencies),
) -> CapabilityRollbackAccepted:
    """Queue a rollback of ``name`` to ``body.to_version``.

    Whether that version can be restored is decided by the job, which fails
    with the reason and leaves nothing deployed when it cannot.
    """
    if deps.valkey_client is None:
        raise HTTPException(status_code=503, detail="Service temporarily unavailable")
    execution_id = await enqueue_rollback(deps.valkey_client, context, name, body)
    return CapabilityRollbackAccepted(
        execution_id=execution_id,
        capability_name=name,
        to_version=body.to_version,
        status_url=f"/api/v1/executions/{execution_id}/status",
    )
