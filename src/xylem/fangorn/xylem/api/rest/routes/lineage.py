"""Dataset lineage graph endpoint."""

from __future__ import annotations

import asyncpg
from fastapi import APIRouter, Depends, HTTPException, Path, Query, status
from pydantic import BaseModel, Field

from fangorn.heartwood.logging import logger
from fangorn.warden.client.fastapi import require_scope
from fangorn.xylem.domain.exceptions import LineageBusyError
from fangorn.xylem.domain.services.lineage import LineageGraphResponse

from ..dependencies import LineageServiceDep, MetadataStoreDep, RequestContextDep

router = APIRouter()

# The server that persists authored documents.
ARTIFACT_SERVER_ID = "roots-platform-artifacts"


class RecordArtifactLineageRequest(BaseModel):
    """Body for recording an artifact's dataset lineage.

    Carries the artifact id and the execution ids of the authoring chat SESSION.
    Parents are computed server-side from the datasets those executions actually
    read (recorded when each call handed the data back) — never a caller- or
    LLM-supplied dataset list, so provenance is a query over recorded fact the
    model can't name, forge, or influence.

    ``execution_ids`` scopes the lookup to the whole conversation, not just the
    turn the artifact was saved in — so a report authored in turn 3 still
    credits datasets fetched in turn 1. The orchestrator (which alone knows the
    session→executions mapping) supplies them; empty/omitted falls back to the
    request's own execution id (single-turn, back-compatible).
    """

    artifact_id: str = Field(description="The saved artifact's id (output node).")
    execution_ids: list[str] = Field(
        default_factory=list,
        description=(
            "Execution ids of the authoring session, for session-scoped "
            "source-dataset lookup. Empty → just this request's execution."
        ),
    )


@router.post(
    "/lineage/artifact",
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_scope("execute"))],
)
async def record_artifact_lineage(
    request: RecordArtifactLineageRequest,
    context: RequestContextDep,
    metadata_store: MetadataStoreDep,
    lineage_service: LineageServiceDep = None,
) -> dict[str, str]:
    """Record lineage edges for an authored artifact.

    Adds the datasets the authoring session DREW FROM as input edges of the tool
    call that saved the artifact. The parents are the objects whose data the
    session actually READ (``read_dataset_ids``), recorded when each call handed
    that data back — a stored fact, not every workspace dataset, not a shape
    inferred from the dataflow, and not a model-supplied list. Best-effort: a
    failure here must never fail the caller's save, so it is logged and swallowed
    (the artifact is already persisted).

    The artifact has to exist in the workspace first. Provenance for an object
    that was never created is meaningless, and recording it anyway would leave
    edges hanging off nothing — so an unknown id is rejected rather than written.

    Provenance is what running code produced, so it needs ``execute``.
    """
    workspace_ids = [context.workspace_id]

    artifact = await metadata_store.get_dataset(
        context.workspace_id, request.artifact_id
    )
    if artifact is None:
        # Log before raising: the caller swallows this 404 (best-effort), so
        # without a line here the report ships with empty provenance and the
        # only trace is a 404 in the access log with no artifact or workspace
        # attached. This fires when the save landed under a different workspace,
        # the metadata isn't visible to the reader yet, or datastore_ref doesn't
        # match the catalogue id.
        logger.warning(
            f"Artifact lineage rejected: no object {request.artifact_id!r} in "
            f"ws={context.workspace_id}",
            artifact_id=request.artifact_id,
            workspace_id=context.workspace_id,
            execution_id=context.execution_id,
        )
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=(
                f"No object {request.artifact_id!r} in this workspace — "
                "lineage is recorded for a saved artifact, not a claimed one."
            ),
        )
    # Dedupe the session's execution ids (from the orchestrator) with this
    # request's own, so lineage spans the whole conversation and stays correct
    # even if the caller omits its own id.
    execution_ids = list(dict.fromkeys([*request.execution_ids, context.execution_id]))
    execution_ids = [e for e in execution_ids if e]
    try:
        # Deterministic parents: the objects whose data this session actually
        # read, recorded when it was handed back. Empty when the session read
        # nothing (a document authored from prose alone) — a truthful [].
        parent_ids = await lineage_service.read_dataset_ids(
            workspace_ids,
            execution_ids,
            exclude=request.artifact_id,
        )
        # Hang the parents off the save's OWN invocation. The gateway already
        # recorded that call when it registered the artifact, so minting a second
        # invocation keyed by the artifact id drew the save twice in the graph —
        # once with these parents, once as a childless duplicate. Falls back to
        # the artifact id when no producer was recorded.
        invocation_id = (
            await lineage_service.producing_invocation_id(
                workspace_ids, request.artifact_id
            )
            or request.artifact_id
        )
        await lineage_service.record(
            workspace_id=context.workspace_id,
            invocation_id=invocation_id,
            execution_id=context.execution_id,
            server_id=ARTIFACT_SERVER_ID,
            tool_name="SaveArtifact",
            input_dataset_ids=parent_ids,
            output_dataset_ids=[request.artifact_id],
        )
    except Exception:
        logger.opt(exception=True).warning(
            f"Failed to record artifact lineage for {request.artifact_id}"
        )
        return {"status": "error", "artifact_id": request.artifact_id}
    return {"status": "recorded", "artifact_id": request.artifact_id}


@router.get("/lineage/{dataset_id}")
async def get_dataset_lineage(
    context: RequestContextDep,
    dataset_id: str = Path(..., description="Dataset to get lineage for"),
    direction: str = Query(
        default="both",
        pattern="^(ancestors|descendants|both)$",
        description="Traversal direction",
    ),
    depth: int = Query(default=10, ge=1, le=50, description="Maximum traversal depth"),
    lineage_service: LineageServiceDep = None,
) -> LineageGraphResponse:
    """Get the lineage graph for a dataset.

    Returns a bipartite DAG of dataset nodes and operation nodes showing
    how data flows through transformations. Traverses across execution
    boundaries within the caller's workspace; datasets outside it are elided.
    """
    workspace_ids = [context.workspace_id]

    try:
        graph = await lineage_service.get_lineage_graph(
            workspace_ids=workspace_ids,
            dataset_id=dataset_id,
            direction=direction,
            depth=depth,
        )
        return graph
    except LineageBusyError:
        # Traversals are capped per process so they cannot take every
        # connection of the pool the gateway shares (PostgresLineageStore).
        logger.warning(
            f"Lineage graph for dataset {dataset_id} refused: every traversal "
            "slot is taken"
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Too many lineage graphs are being built. Retry shortly.",
            headers={"Retry-After": "2"},
        )
    except (TimeoutError, asyncpg.exceptions.QueryCanceledError):
        # The xylem pool's command timeout cut the traversal short; a deep
        # `both` walk over a busy graph can exceed it (see
        # docs/investigations/db-command-timeout-audit.md).
        logger.opt(exception=True).warning(
            f"Lineage graph for dataset {dataset_id} timed out "
            f"(direction={direction}, depth={depth})"
        )
        raise HTTPException(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            detail=(
                "Building the lineage graph timed out. Retry with a smaller "
                "depth or a single direction (ancestors or descendants)."
            ),
        )
    except Exception:
        logger.opt(exception=True).error(
            f"Error building lineage graph for dataset {dataset_id}"
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to build lineage graph",
        )
