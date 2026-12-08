"""Dataset models for the Analytics worker."""

from pydantic import BaseModel, Field

from fangorn.heartwood.enums import TableFormat


class DatasetInfo(BaseModel):
    """Dataset information for query operations.

    This is a lightweight model containing only the fields needed
    for SQL query execution.
    """

    id: str = Field(description="Dataset identifier")
    table_name: str = Field(description="SQL table name for queries")
    location: str = Field(description="S3 URI of the parquet file")
    table_format: TableFormat | None = Field(
        default=None,
        description="Table format (parquet or iceberg). None lets build_read_expr() auto-detect from location.",
    )
    geometry_column: str | None = Field(
        default=None,
        description=(
            "Name of the geometry column, if the dataset is spatial. When set, "
            "the query engine casts it to a native DuckDB GEOMETRY so spatial "
            "functions work without manual ST_GeomFromText wrapping."
        ),
    )
    title: str | None = Field(default=None, description="Human-readable title")
    description: str | None = Field(default=None, description="Dataset description")
    is_tabular: bool = Field(default=True, description="Whether dataset is tabular")
    is_expired: bool = Field(default=False, description="Whether data has expired")
