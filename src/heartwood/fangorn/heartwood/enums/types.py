"""Core enumeration types for Fangorn."""

from enum import Enum


class MessageRole(str, Enum):
    """Message role types."""

    USER = "user"
    ASSISTANT = "assistant"
    SYSTEM = "system"
    TOOL = "tool"


class DatasetStatus(str, Enum):
    """Lifecycle status of a dataset.

    Tracks the current state of a dataset through its lifecycle:
    - PENDING: Created, no data yet (worker starting)
    - COLLECTING: Fetching from external source (paginating through API)
    - PROCESSING: Computing/transforming data
    - COMPLETE: Ready for queries
    - EMPTY: Query returned no results (valid completion, no data to retrieve)
    - FAILED: Operation failed
    - EXPIRED: TTL exceeded, data may be deleted
    """

    PENDING = "pending"
    COLLECTING = "collecting"
    PROCESSING = "processing"
    COMPLETE = "complete"
    EMPTY = "empty"
    FAILED = "failed"
    EXPIRED = "expired"

    @property
    def is_terminal(self) -> bool:
        """Check if this is a terminal status (no more updates expected)."""
        return self in (
            DatasetStatus.COMPLETE,
            DatasetStatus.EMPTY,
            DatasetStatus.FAILED,
            DatasetStatus.EXPIRED,
        )

    @property
    def is_active(self) -> bool:
        """Check if this status indicates active processing."""
        return self in (
            DatasetStatus.PENDING,
            DatasetStatus.COLLECTING,
            DatasetStatus.PROCESSING,
        )

    @property
    def is_success(self) -> bool:
        """Check if this status indicates successful completion."""
        return self in (DatasetStatus.COMPLETE, DatasetStatus.EMPTY)


class FillPattern(str, Enum):
    """How a dataset receives data.

    SNAPSHOT: Point-in-time query result (Roots operators). Status follows
        normal lifecycle (PENDING → COLLECTING → COMPLETE).
    STREAMING: Continuously updated (e.g., Kafka sink). Status stays
        COLLECTING permanently — data is always arriving.
    STATIC: Reference data that doesn't change (e.g., coastlines, boundaries).
        Status is COMPLETE permanently.
    """

    SNAPSHOT = "snapshot"
    STREAMING = "streaming"
    STATIC = "static"


class DataStructure(str, Enum):
    """Primary structural type of a workspace object.

    Determines how the system accesses the data — not what domain it
    represents.  Domain characteristics (spatial, temporal) are computed
    from flat metadata fields on the object itself.

    Members:
        STRUCTURED: Fixed schema, columnar, SQL-queryable via DuckDB.
        UNSTRUCTURED: Free text, agent-readable via S3 GET.
        BLOB: Binary/opaque, needs a processor agent to extract information.
    """

    STRUCTURED = "structured"
    UNSTRUCTURED = "unstructured"
    BLOB = "blob"

    @property
    def is_queryable(self) -> bool:
        """Whether DuckDB can query this structure."""
        return self == DataStructure.STRUCTURED

    @property
    def is_processable(self) -> bool:
        """Whether a processor agent is needed to extract content."""
        return self == DataStructure.BLOB


class TableFormat(str, Enum):
    """How structured data is managed.  Only applies to STRUCTURED objects.

    Members:
        PARQUET: Bare parquet file(s) — read via ``read_parquet()``.
        ICEBERG: Catalog-managed table — read via ``iceberg_scan()``.
    """

    PARQUET = "parquet"
    ICEBERG = "iceberg"


class SessionStatus(str, Enum):
    """Session status types."""

    ACTIVE = "active"
    COMPLETED = "completed"
    FAILED = "failed"
    ARCHIVED = "archived"


class CapabilityKind(str, Enum):
    """Transport kind for a registered ML capability.

    Selects the wire adapter that bridges an MCP tool invocation and
    the underlying KServe predictor. The enum lives in heartwood
    because ``CapabilityInfo`` (the dimension) needs to type-annotate
    it, and heartwood is the only package both writers
    (``roots-mlops-training``, the sandbox SDK) and readers (``roots-mlops-capabilities``)
    can import without creating a layering violation. The adapter
    implementations live in :mod:`fangorn.roots.mlops.common.capability_transport`.

    Members correspond to the runtime families we cover today:

    * ``TABULAR`` — feature-flat dict in, ``{instances: [{col: [v], ...}]}``
      out. sklearn, xgboost, anything exposing an MLflow ``ColSpec``
      signature.
    * ``TENSOR`` — ``{input: [[...]]}`` in, ``{instances: [tensor]}``
      out. PyTorch, TensorFlow, CV, FFT, embeddings.
    * ``TEXT`` — ``{input: "..."}`` in, ``{instances: ["..."]}`` out.
      NLP classifiers, fine-tuned LLMs, text embedders.
    * ``BYTES`` — ``{input: "<base64>"}`` in, raw POST body out with
      ``Content-Type: application/octet-stream``. Image/audio/PDF
      preprocessors; SageMaker-style binary endpoints.

    * ``COMPUTE`` — JSON passthrough. The agent's payload is forwarded
      to the predictor unchanged (wrapped in ``{instances: [payload]}``
      for KServe v1 protocol, but no per-field transformation). Use for
      ``ml.deploy()`` stateless compute functions (FFT, KDE, scoring)
      where the predictor expects raw dicts, not sklearn column format.
    """

    TABULAR = "tabular"
    TENSOR = "tensor"
    TEXT = "text"
    BYTES = "bytes"
    COMPUTE = "compute"
