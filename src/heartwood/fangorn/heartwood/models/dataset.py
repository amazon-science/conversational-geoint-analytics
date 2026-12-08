"""Dataset domain models.

Core dataset metadata models used across Fangorn packages.
"""

from datetime import datetime, timezone

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    computed_field,
    field_validator,
    model_validator,
)

from fangorn.heartwood.enums import (
    DatasetStatus,
    DataStructure,
    FillPattern,
    TableFormat,
)

from .annotation import Annotation
from .dimensions import Dimensions

# Max serialized-parquet size for the workspace.save DataFrame-persist path.
# Shared so the entmoot SDK-side pre-check (fail fast in the notebook before
# base64+transport) and the roots server-side backstop (for non-SDK callers)
# gate on ONE value and can't drift. workspace.save is for notebook-scale
# tables; bulk data belongs in a source fetch or a server-side materialization.
MAX_SAVE_PARQUET_BYTES = 64 * 1024 * 1024  # 64 MiB


class DatasetLocation(BaseModel):
    """Location information for a dataset.

    A value object representing where a dataset is stored.
    """

    model_config = ConfigDict(frozen=True)

    uri: str = Field(
        description="Full URI to the dataset (e.g., s3://bucket/key, file:///path)"
    )
    backend: str = Field(description="Storage backend (s3, filesystem, memory)")
    key: str | None = Field(
        default=None, description="Storage key/path within the backend"
    )


class DatasetStatusUpdate(BaseModel):
    """Status update from a worker.

    Used by workers to report progress and completion status to Xylem.
    """

    status: DatasetStatus = Field(description="Current status of the dataset")
    progress: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description="Progress as a fraction (0.0 to 1.0)",
    )
    progress_message: str | None = Field(
        default=None,
        description="Human-readable progress message",
    )
    current_count: int | None = Field(
        default=None,
        description="Current number of records processed",
    )
    expected_count: int | None = Field(
        default=None,
        description="Expected total number of records",
    )
    error_message: str | None = Field(
        default=None,
        description="Error message if status is FAILED",
    )
    location: str | None = Field(
        default=None,
        description="Storage location URI (required for COMPLETE status)",
    )
    size: int | None = Field(
        default=None,
        description="Final record count (for COMPLETE status)",
    )
    extent: list[float] | None = Field(
        default=None,
        description="Bounding box [minx, miny, maxx, maxy] (for spatial datasets)",
    )


class DatasetMetadata(BaseModel):
    """Core dataset metadata.

    Base model for dataset identity and descriptors. Extendable for other
    metadata concerns in other systems — by subclassing with declared fields.

    This is the document persisted whole as ``xylem.dataset_metadata.metadata``,
    so its schema is closed: unknown keys are ignored on load (a legacy row
    carrying a stray key still reads) and never written back. Free-form,
    producer-specific data belongs in ``metadata``; object-level facets in
    ``annotations``. ``schema_version`` names the document's shape so a later
    change to it can be migrated rather than guessed at.

    Closing the schema was audited (Fangorn #13): every constructor of this
    model and of xylem's ``WorkspaceObjectMeta`` passes declared fields only —
    the ``**kwargs`` pass-throughs (``WorkspaceCatalogue.put``,
    ``DatastoreClient.upload``) are called with ``dimensions`` and no other
    extra; nothing reads ``model_extra`` or ``getattr``s an undeclared key off
    a dataset; and Roots connectors build ``WorkspaceObject`` (heartwood
    ``workspace``), not this model. The sandbox ``WorkspaceObject`` handle that
    keeps ``extra="allow"`` is a separate projection model.
    """

    model_config = ConfigDict(populate_by_name=True)

    schema_version: int = Field(
        default=1,
        description="Version of this persisted document's shape",
    )
    id: str = Field(description="Unique dataset identifier")
    workspace_id: str = Field(description="The workspace this dataset belongs to")
    location: str | None = Field(
        default=None, description="Storage location URI for the dataset"
    )
    table_format: TableFormat | None = Field(
        default=TableFormat.ICEBERG,
        description="Table format (parquet or iceberg) for structured data",
    )
    source: str | None = Field(default=None, description="Origin/source of the dataset")
    title: str | None = Field(default=None, description="Human-readable title")
    description: str | None = Field(default=None, description="Dataset description")
    size: int | None = Field(default=None, description="Number of records")
    metadata: dict = Field(default_factory=dict, description="Additional metadata")
    created_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        ),
        description="Creation timestamp",
    )
    data_expired: bool = Field(default=False, description="Whether the data is expired")

    fill_pattern: FillPattern = Field(
        default=FillPattern.SNAPSHOT,
        description="How data arrives: snapshot (one-time), streaming (continuous), or static (immutable)",
    )

    status: DatasetStatus = Field(
        default=DatasetStatus.PENDING,
        description="Current lifecycle status",
    )
    progress: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description="Progress as a fraction (0.0 to 1.0)",
    )
    progress_message: str | None = Field(
        default=None,
        description="Human-readable progress message",
    )
    expected_count: int | None = Field(
        default=None,
        description="Expected total number of records",
    )
    current_count: int = Field(
        default=0,
        description="Current number of records processed",
    )
    error_message: str | None = Field(
        default=None,
        description="Error message if status is FAILED",
    )

    # Provenance: audit anchor only — never store principal_id
    execution_id: str | None = Field(
        default=None,
        description="Warden execution ID for audit trail (opaque, no PII)",
    )
    agent_id: str | None = Field(
        default=None,
        description="Entmoot agent ID that created this dataset (None for user uploads)",
    )

    parent_dataset_ids: list[str] = Field(
        default_factory=list,
        description="IDs of parent datasets this was derived from",
    )

    structure: DataStructure = Field(
        default=DataStructure.STRUCTURED,
        description="Primary structural type: STRUCTURED, UNSTRUCTURED, BLOB",
    )

    @field_validator("structure", "fill_pattern", "table_format", mode="before")
    @classmethod
    def _normalize_enum_case(cls, v: object) -> object:
        """Accept case-insensitive enum values from legacy/external data."""
        if isinstance(v, str):
            return v.lower()
        return v

    mime_type: str | None = Field(
        default=None,
        description="Content MIME type",
    )
    language: str | None = Field(
        default=None,
        description="Programming language (python, sql, etc.) for UNSTRUCTURED objects",
    )
    dimensions: Dimensions | None = Field(
        default=None,
        description=(
            "Dimensional capabilities: tabular, spatial, temporal, "
            "imagery, model, capability (closed set)"
        ),
    )
    annotations: list[Annotation] | None = Field(
        default=None,
        description="Object-level metadata for filtering/faceting",
    )
    transformation: str | None = Field(
        default=None,
        description="What operation produced this from parents (e.g. spatial_join, buffer_500m)",
    )
    query_timestamp: str | None = Field(
        default=None,
        description="ISO 8601 UTC query execution time",
    )

    @model_validator(mode="after")
    def fill_defaults(self) -> "DatasetMetadata":
        if self.title is None:
            self.title = self.id
        if self.query_timestamp and self.created_at:
            self.created_at = self.query_timestamp
        return self

    @property
    def is_tabular(self) -> bool:
        """Has tabular dimensional capability (declared schema and identity)."""
        return self.dimensions is not None and self.dimensions.tabular is not None

    @property
    def is_spatial(self) -> bool:
        """Has spatial dimensional capability."""
        return self.dimensions is not None and self.dimensions.spatial is not None

    @property
    def is_temporal(self) -> bool:
        """Has temporal dimensional capability."""
        return self.dimensions is not None and self.dimensions.temporal is not None

    @property
    def is_model(self) -> bool:
        """Has model dimensional capability (is a trained ML artifact)."""
        return self.dimensions is not None and self.dimensions.model is not None

    @property
    def is_capability(self) -> bool:
        """Has capability dimensional capability (is a registered MCP tool)."""
        return self.dimensions is not None and self.dimensions.capability is not None

    @property
    def is_queryable(self) -> bool:
        """Can be queried via DuckDB SQL."""
        return self.structure == DataStructure.STRUCTURED

    @property
    def geometry_column(self) -> str | None:
        """Name of the geometry column, from the spatial dimension.

        Surfaced at the top level so the DuckDB query engine can normalize
        the column to a native ``GEOMETRY`` type when building CTEs (see
        ``fangorn.heartwood.duckdb.queries.build_cte_body_expr``). Returns None for
        non-spatial datasets or when no geometry column is bound.
        """
        if self.dimensions is None or self.dimensions.spatial is None:
            return None
        return self.dimensions.spatial.geometry_column

    @computed_field
    @property
    def table_name(self) -> str:
        """SQL-safe table name in PascalCase, derived from title or id."""
        name = self.title or self.id
        name = "".join(c if c.isalnum() or c in " _-" else "" for c in name)
        name = name.replace(" ", "_").replace("-", "_")
        parts = [p for p in name.split("_") if p]
        if not parts:
            return "Dataset"
        pascal = "".join([part[0].upper() + part[1:] for part in parts])
        # An unquoted SQL identifier cannot start with a digit ("01 Parcels"
        # -> "01Parcels" breaks the CTE). Mirrors _title_to_table_name's t_.
        return f"T{pascal}" if pascal[0].isdigit() else pascal

    def apply_status_update(self, update: DatasetStatusUpdate) -> "DatasetMetadata":
        """Apply a status update to this metadata.

        Args:
            update: The status update to apply

        Returns:
            Self with updated fields
        """
        self.status = update.status
        self.progress = update.progress

        if update.progress_message is not None:
            self.progress_message = update.progress_message
        if update.current_count is not None:
            self.current_count = update.current_count
        if update.expected_count is not None:
            self.expected_count = update.expected_count
        if update.error_message is not None:
            self.error_message = update.error_message
        if update.location is not None:
            self.location = update.location
        if update.size is not None:
            self.size = update.size

        return self

    def __repr__(self) -> str:
        return f"{self.workspace_id}/{self.source}/{self.id}"

    def __str__(self) -> str:
        return self.__repr__()
