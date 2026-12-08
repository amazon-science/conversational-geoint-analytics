"""Configuration for the Roots MLOps MCP server."""

from pydantic import AliasChoices, Field
from pydantic_settings import SettingsConfigDict

from fangorn.heartwood.mcp import MCPServerSettings


class MLOpsConfig(MCPServerSettings):
    """MLOps server configuration.

    Environment Variables:
        ROOTS_MLOPS_HOST: Server host (default: 0.0.0.0)
        ROOTS_MLOPS_PORT: Server port (default: 8000)
        ROOTS_MLOPS_SERVER_NAME: MCP server name
        ROOTS_MLOPS_S3_BUCKET: S3 bucket for data/artifacts
        ROOTS_MLOPS_S3_PREFIX: S3 prefix for datasets (default: xylem)
        ROOTS_MLOPS_MLFLOW_TRACKING_URI: MLflow tracking server URI
        ROOTS_MLOPS_WARDEN_URL: Warden URL for auth
        ROOTS_MLOPS_TRAINING_IMAGE: Docker image for training jobs
        ROOTS_MLOPS_TRAINING_NAMESPACE: K8s namespace for training jobs
        ROOTS_MLOPS_TRAINING_SERVICE_ACCOUNT: K8s service account for jobs
        ROOTS_MLOPS_DUCKDB_*: DuckDB pool and S3 settings for ScoreDataset
        ROOTS_MLOPS_MODEL_CACHE_TTL_S / _MAX_ENTRIES: ScoreDataset's model cache
        FANGORN_RELEASE: The deployed commit, passed on to Jobs and predictors
    """

    model_config = SettingsConfigDict(
        env_prefix="ROOTS_MLOPS_",
        case_sensitive=False,
        extra="ignore",
        hide_input_in_errors=True,
    )

    server_name: str = Field(
        default="roots-mlops-training",
        description="MCP server name for registration",
    )

    s3_bucket: str = Field(description="S3 bucket for data and artifacts")
    s3_prefix: str = Field(default="xylem", description="S3 prefix for datasets")

    mlflow_tracking_uri: str = Field(
        default="http://fangorn-mlflow.fangorn-mlops.svc.cluster.local:5000",
        description="MLflow tracking server URI (FQDN for cross-namespace access)",
    )

    warden_url: str = Field(
        description="Warden service URL for platform authentication",
    )

    # ScoreDataset: scores a workspace dataset in process with DuckDB.
    duckdb_memory_limit_gb: int = Field(
        default=2,
        ge=1,
        description="DuckDB memory limit in GB",
    )
    duckdb_pool_size: int = Field(
        default=2,
        ge=1,
        description="DuckDB connection pool size",
    )
    duckdb_thread_limit: int = Field(
        default=4,
        ge=1,
        description="DuckDB threads per connection",
    )
    duckdb_s3_region: str | None = Field(
        default=None,
        description="S3 region for DuckDB parquet reads",
    )
    duckdb_s3_endpoint: str | None = Field(
        default=None,
        description="S3 endpoint for DuckDB (for MinIO)",
    )
    duckdb_s3_use_ssl: bool | None = Field(
        default=None,
        description="Use TLS for the custom S3 endpoint (inferred from URL if unset)",
    )

    model_cache_ttl_s: int = Field(
        default=600,
        ge=60,
        description="TTL for cached ML models in seconds",
    )
    model_cache_max_entries: int = Field(
        default=10,
        ge=1,
        description="Maximum number of models to cache in memory",
    )

    training_image: str = Field(
        default="fangorn-python:dev",
        description="Docker image for training pipeline steps",
    )
    training_namespace: str = Field(
        default="fangorn-mlops",
        description="Kubernetes namespace for training Jobs",
    )
    training_service_account: str = Field(
        default="",
        description="Service account for training Jobs (empty = default)",
    )
    training_timeout_seconds: int = Field(
        default=3600,
        ge=60,
        description="Maximum training job duration in seconds",
    )
    # Default training-Job resource request/limit (requests==limits for honest
    # scheduling). 4 CPU suits a real Karpenter-backed cluster, but on a small
    # single-node dev cluster it blocks parallel trainers (3 × 4 CPU can't
    training_default_cpu: str = Field(
        default="4",
        description="Default CPU request+limit for training Jobs.",
    )
    training_default_memory_gb: int = Field(
        default=4,
        ge=1,
        description="Default memory (GiB) request+limit for training Jobs.",
    )
    predictor_image: str = Field(
        default="fangorn-predictor:dev",
        description="Docker image for stateless predictor endpoints (ml.deploy)",
    )
    predictor_image_pull_policy: str = Field(
        default="IfNotPresent",
        description="imagePullPolicy for predictor pods (IfNotPresent for local, Always for CI)",
    )
    predictor_s3_prefix: str = Field(
        default="predictors",
        description="S3 prefix for predictor source code artifacts",
    )
    predictor_service_account: str = Field(
        default="fangorn-predictor",
        description="K8s service account for predictor pods (scoped Pod Identity role)",
    )
    predictor_min_replicas: int = Field(
        default=2,
        ge=1,
        description=(
            "Replicas per InferenceService; above 1, a PodDisruptionBudget lets "
            "voluntary node drains evict only one at a time."
        ),
    )
    dataset_manifest_s3_prefix: str = Field(
        default="mlops/manifests",
        description=(
            "S3 prefix, in s3_bucket, for the manifests of the objects each "
            "training Job reads. Outside predictors/, which predictor pods read."
        ),
    )
    kserve_namespace: str = Field(
        default="fangorn-mlops",
        description="Namespace for KServe InferenceServices",
    )
    kserve_default_runtime: str = Field(
        default="kserve-sklearnserver",
        description="Default KServe serving runtime",
    )
    # AWS credentials for training Jobs — empty means rely on Pod Identity via
    # the pod's service account (correct on EKS). Set to "aws-credentials"
    # only on local k3s where no Pod Identity Agent exists.
    training_aws_secret: str = Field(
        default="",
        description="K8s Secret with AWS credentials for training Job pods (empty = use Pod Identity)",
    )
    # Region for the training Job pod's boto3 clients. Read from the server's
    # ambient AWS env (not ROOTS_MLOPS_-prefixed) and propagated onto the Job —
    # without it boto3 builds an invalid "https://s3..amazonaws.com" endpoint
    # and every training Job dies before it can read its S3 input.
    aws_region: str = Field(
        min_length=1,
        validation_alias=AliasChoices(
            "ROOTS_MLOPS_AWS_REGION", "AWS_REGION", "AWS_DEFAULT_REGION"
        ),
        description=(
            "AWS region propagated to training Job pods — required; reads the "
            "ambient AWS region, overridable via ROOTS_MLOPS_AWS_REGION when the "
            "server must submit Jobs into a different region. No default, no None."
        ),
    )

    release: str = Field(
        default="",
        validation_alias="FANGORN_RELEASE",
        description=(
            "The commit the platform was deployed from, stamped on the training "
            "Jobs and InferenceServices this server creates. Empty stamps nothing."
        ),
    )
    k8s_sa_token_path: str = Field(
        default="/var/run/secrets/kubernetes.io/serviceaccount/token",
        description="Path to the service account token file",
    )
    k8s_ca_cert_path: str = Field(
        default="/var/run/secrets/kubernetes.io/serviceaccount/ca.crt",
        description="Path to the cluster CA certificate",
    )
    k8s_api_url: str = Field(
        default="https://kubernetes.default.svc",
        description="Kubernetes API server URL (in-cluster)",
    )
    k8s_local_proxy_url: str = Field(
        default="http://localhost:8001",
        description="Local kubectl proxy URL (dev fallback)",
    )
