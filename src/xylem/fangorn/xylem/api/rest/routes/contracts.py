"""Wire-contract endpoint — OpenAPI anchors for shared domain projections.

Exposes heartwood's ``WorkspaceRef`` (the consumer projection every tool
return and gateway artifact carries) through the OpenAPI spec so client
codegen (`make codegen-types`) emits it as a generated type. The
`openapi-codegen-check` pre-commit hook then enforces heartwood ↔ UI
consistency: any change to the heartwood model that isn't reflected in the
regenerated TypeScript fails the commit.
"""

from fastapi import APIRouter
from pydantic import BaseModel, Field

from fangorn.heartwood.models import WorkspaceRef

router = APIRouter(tags=["contracts"])


class WorkspaceRefContract(BaseModel):
    """OpenAPI anchor for the WorkspaceRef consumer projection."""

    ref: WorkspaceRef = Field(
        description=(
            "The consumer projection of a workspace object: identity, "
            "structure, format, schema, dimensions, annotations, size, and "
            "parent lineage — no S3 location. Capabilities are DERIVED from "
            "these source fields (dimensions → spatial/temporal/plan, "
            "structure → queryable/processable, table_format → managed), "
            "never shipped as denormalized booleans."
        )
    )


@router.get(
    "/contracts/workspace-ref",
    response_model=WorkspaceRefContract,
    include_in_schema=True,
)
async def get_workspace_ref_contract() -> WorkspaceRefContract:
    """Return a canonical example of the WorkspaceRef projection.

    Exists primarily as the OpenAPI anchor for codegen; the payload is a
    minimal valid example, useful as a live shape reference.
    """
    return WorkspaceRefContract(
        ref=WorkspaceRef(
            id="example",
            structure="structured",
            mime_type="application/vnd.apache.parquet",
            table_name="example",
        )
    )
