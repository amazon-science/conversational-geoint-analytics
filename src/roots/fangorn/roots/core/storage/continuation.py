"""What a dataset holds before a continuation appends to it."""

from pydantic import BaseModel, Field

from fangorn.heartwood.models.dimensions import SpatialInfo


class ContinuationState(BaseModel):
    """An existing dataset's size and shape, read from storage.

    A continuation trusts nothing in its cursor, so the rows and bytes a
    dataset holds — what its hard limits are measured against — come from
    here. The snapshot id lets a failed continuation undo its own appends
    without touching the rows earlier calls wrote.
    """

    rows: int = Field(ge=0, description="Rows the dataset holds")
    bytes: int = Field(ge=0, description="Bytes the dataset's data files occupy")
    snapshot_id: int | None = Field(
        default=None, description="Current snapshot, to roll back to on failure"
    )
    spatial: SpatialInfo | None = Field(
        default=None,
        description=(
            "The dataset's stored spatial dimension: its CRS is kept and its "
            "extent merged with the new pages'. None for a non-spatial dataset."
        ),
    )
    columns: list[dict[str, str]] | None = None
    geometry_column: str | None = None
