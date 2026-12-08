"""Models for geospatial operation inputs and outputs."""

from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from fangorn.heartwood.models import WorkspaceObject


class DatasetInput(BaseModel):
    """Input dataset reference for geospatial operations.

    This model represents a dataset that already exists in S3,
    passed to the worker for processing.
    """

    location: str = Field(description="S3 URI of the dataset (parquet)")
    crs: str = Field(default="EPSG:4326", description="Coordinate reference system")
    table_name: str = Field(description="Table name for SQL queries")


class OperationResult(BaseModel):
    """Result of a geospatial operation."""

    success: bool = Field(description="Whether the operation succeeded")
    feature_count: int = Field(default=0, description="Number of output features")
    message: str = Field(description="Summary message for the agent")
    output: "WorkspaceObject | None" = Field(
        default=None,
        description="Output dataset metadata (if successful)",
    )
    error: str | None = Field(default=None, description="Error message (if failed)")
