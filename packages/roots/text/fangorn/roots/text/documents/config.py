"""Configuration for the Roots Text Analysis worker."""

from pydantic import AliasChoices, Field
from pydantic_settings import SettingsConfigDict

from fangorn.heartwood.mcp import MCPServerSettings


class TextAnalysisWorkerConfig(MCPServerSettings):
    """Text Analysis worker configuration.

    Inherits from MCPServerSettings for base MCP server configuration.

    Environment Variables:
        ROOTS_TEXT_ANALYSIS_HOST: Server host (default: 0.0.0.0)
        ROOTS_TEXT_ANALYSIS_PORT: Server port (default: 8000)
        ROOTS_TEXT_ANALYSIS_SERVER_NAME: MCP server name
        ROOTS_TEXT_ANALYSIS_S3_BUCKET: S3 bucket for data storage (required)
        ROOTS_TEXT_ANALYSIS_S3_PREFIX: S3 prefix for output (default: xylem)
        ROOTS_TEXT_ANALYSIS_WARDEN_URL: Warden URL for auth (required)
        ROOTS_TEXT_ANALYSIS_MAX_RESULT_PAGES: Result-page drain ceiling
        ROOTS_TEXT_ANALYSIS_MAX_RESULT_BLOCKS: Block accumulation ceiling
        ROOTS_TEXT_ANALYSIS_MAX_SOURCE_DOCUMENT_BYTES: Source document byte cap
        ROOTS_TEXT_ANALYSIS_MAX_SYNC_REQUEST_BYTES: Per-page request byte cap
        ROOTS_TEXT_ANALYSIS_ANALYZE_CONCURRENCY: Concurrent AnalyzeDocument calls (pod-wide)
        ROOTS_TEXT_ANALYSIS_AWS_MAX_RETRIES: Retries per Textract call
        ROOTS_TEXT_ANALYSIS_READ_CHUNK_BYTES: S3 streaming chunk size
        ROOTS_TEXT_ANALYSIS_AWS_REGION: AWS region for Textract
    """

    model_config = SettingsConfigDict(
        env_prefix="ROOTS_TEXT_ANALYSIS_",
        case_sensitive=False,
        extra="ignore",
        hide_input_in_errors=True,
    )

    # Server settings
    server_name: str = Field(
        default="roots-text-documents",
        description="MCP server name for registration",
    )

    # Storage settings
    s3_bucket: str = Field(description="S3 bucket for reading/writing datasets")
    s3_prefix: str = Field(
        default="xylem",
        description="S3 prefix for output datasets",
    )

    # Platform integration
    warden_url: str = Field(
        description="Warden service URL for platform authentication (required)",
    )

    # Result ceilings for GetDocumentAnalysis (drain) and AnalyzeDocument
    # (blocks accumulated across pages).
    #
    # Neither number is imposed by Textract — both are sized against this
    # pod's memory limit (512Mi, see helm/fangorn/values.yaml), because the
    # drained blocks are materialized three times over: the raw dicts, the
    # flattened records, then a 15-column pandas frame. They are settings
    # rather than module constants so an operator who raises the pod's memory
    # can raise the ceilings with it, without a code change and an image
    # rebuild.
    max_result_pages: int = Field(
        default=200,
        ge=1,
        description=(
            "Maximum Textract result pages to drain for one job. Textract "
            "pages at <=1000 blocks, so 200 bounds a job at ~200k blocks."
        ),
    )
    max_result_blocks: int = Field(
        default=200_000,
        ge=1,
        description=(
            "Maximum blocks to accumulate for one job, or for one "
            "AnalyzeDocument call across all its pages. Bounds memory even if "
            "Textract returns denser pages than the page ceiling assumes."
        ),
    )

    # Synchronous AnalyzeDocument limits.
    #
    # Two byte caps, because two different things are bounded. The source
    # document is read whole so it can be split into pages, and pypdf holds
    # the parsed file plus every page copy, so its cap is sized against this
    # pod's memory limit, not Textract. Each page is then sent as its own
    # request, and Textract caps *that* at 10 MiB. Raising the request cap
    # above 10 MiB will not work: Textract rejects it server-side regardless.
    max_source_document_bytes: int = Field(
        default=25 * 1024 * 1024,
        ge=1,
        description=(
            "Byte ceiling on the source document read for synchronous "
            "AnalyzeDocument, before it is split into pages. Bounds pod "
            "memory; independent of the per-request cap."
        ),
    )
    max_sync_request_bytes: int = Field(
        default=10 * 1024 * 1024,
        ge=1,
        description=(
            "Byte ceiling on one AnalyzeDocument request, i.e. one page after "
            "splitting. Textract caps a synchronous request at 10 MiB."
        ),
    )
    analyze_concurrency: int = Field(
        default=4,
        ge=1,
        description=(
            "Maximum AnalyzeDocument calls in flight, both within one "
            "extraction and across all extractions on this pod (they share "
            "one Textract client). Size it under the account's AnalyzeDocument "
            "TPS quota."
        ),
    )
    read_chunk_bytes: int = Field(
        default=1024 * 1024,
        ge=1,
        description=(
            "Chunk size for streaming a document out of S3. Trades syscalls "
            "against peak memory above the accumulated document itself."
        ),
    )

    # AWS Textract settings
    aws_region: str = Field(
        min_length=1,
        validation_alias=AliasChoices(
            "ROOTS_TEXT_ANALYSIS_AWS_REGION", "AWS_REGION", "AWS_DEFAULT_REGION"
        ),
        description=(
            "AWS region for Textract — required; reads the ambient AWS region, "
            "overridable via ROOTS_TEXT_ANALYSIS_AWS_REGION. No default and "
            "no None."
        ),
    )
    aws_max_retries: int = Field(
        default=4,
        ge=0,
        description=(
            "Retries per Textract call, after the first attempt, for every "
            "operation. Applied once, as botocore's adaptive retry mode: "
            "exponential backoff with jitter on throttling and server errors, "
            "plus client-side rate limiting. Bounds the time a throttled page "
            "can take against the tool-call timeout."
        ),
    )
