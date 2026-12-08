/**
 * Constants and naming conventions for Fangorn AWS infrastructure.
 */

export const PROJECT_PREFIX = "fangorn";

export function getStandardTags(environment: string): Record<string, string> {
  return {
    Project: PROJECT_PREFIX,
    Environment: environment,
    ManagedBy: "cdk",
  };
}

export function resourceName(
  environment: string,
  component: string,
  suffix?: string
): string {
  const parts = [PROJECT_PREFIX, environment, component];
  if (suffix) {
    parts.push(suffix);
  }
  return parts.join("-");
}

export const DATABASE_CONFIG = {
  port: 5432,
  databaseName: "fangorn",
  username: "fangorn_admin",
  parameterGroupFamily: "aurora-postgresql17",
  engineVersion: "17.7",
} as const;

/** S3 bucket names (will be prefixed with account ID for uniqueness) */
export const S3_BUCKETS = {
  data: "data",
  artifacts: "artifacts",
  evalHistory: "eval-history",
} as const;

export const EKS_CONFIG = {
  version: "1.36",
} as const;

/** Service account names for Pod Identity */
export const SERVICE_ACCOUNTS = {
  // Consolidated platform role for all services
  platform: "fangorn-platform",
  // Workloads that need a DEDICATED service account rather than the shared one,
  // because they present a projected token to Warden and are authorized by SA
  // name (worker:execute vs scheduler:read). They still use the consolidated
  // platform role, but a Pod Identity association is per (namespace, service
  // account), so each needs its own or its pods get no credentials at all.
  entmootWorker: "fangorn-entmoot-worker",
  scriptScheduler: "fangorn-script-scheduler",
  // db-init Helm hook Job. Under IAM database auth it logs in to Aurora as the
  // master user with an IAM token, so it needs credentials of its own — and a
  // role of its own, not the shared platform one, because it is the only
  // workload allowed to connect as the master user.
  dbInit: "fangorn-db-init",
  // Scoped predictor role — S3 read on predictor artifacts only
  predictor: "fangorn-predictor",
  // Infrastructure roles
  externalSecrets: "external-secrets-sa",
  externalDns: "external-dns",
  observability: "fangorn-observability",
  // Fluent Bit's DaemonSet. The Fluent Operator runs it under a service account
  // named after its FluentBit CR and owns that account (deleting the CR deletes
  // it), so it cannot share `observability`: same role, its own association.
  fluentBit: "fangorn-fluent-bit",
} as const;

export const K8S_NAMESPACE = "fangorn-platform";

export const K8S_INFRA_NAMESPACE = "fangorn-infrastructure";

export const K8S_OBSERVABILITY_NAMESPACE = "fangorn-observability";

/** Kubernetes namespace for MLOps (MLflow, KServe, training Jobs) */
export const K8S_MLOPS_NAMESPACE = "fangorn-mlops";

/**
 * Database users the RDS Proxy authenticates under PASSWORD auth — one Secrets
 * Manager secret each, which is the only reason this list is shorter than
 * `DB_PROXY_SERVICE_USERS`: `mlflow_user` reaches Aurora directly there (its
 * DSN comes from a db-init-generated k8s Secret pointing at the cluster
 * endpoint), so the proxy never authenticates it.
 */
export const DB_PASSWORD_AUTH_PROXY_USERS = [
  "warden_user",
  "xylem_user",
  "entmoot_user",
  "capabilities_user",
] as const;

/**
 * Database users that go through the RDS Proxy under IAM database auth, and the
 * users granted `rds-db:connect` on it. Under IAM auth MLflow connects through
 * the proxy too (a SQLAlchemy plugin mints its tokens), so the set is the
 * password-auth list plus `mlflow_user`. This is the exact set of login roles
 * the db-init bootstrap SQL creates (`helm/fangorn/sql/init/00-bootstrap.sql`
 * plus `sql/mlflow/bootstrap.sql`) — keep the three in sync.
 */
export const DB_PROXY_SERVICE_USERS = [
  ...DB_PASSWORD_AUTH_PROXY_USERS,
  "mlflow_user",
] as const;

/**
 * Key prefixes of the per-workspace data layouts in the data bucket, which the
 * workspace reader role's S3 grant is scoped to (eks-stack.ts). These MUST match
 * where heartwood writes: the `s3_prefix` default in `heartwood/models/xylem.py`
 * (overridable with XYLEM_S3_PREFIX) and `_WAREHOUSE_PREFIX` in
 * `heartwood/iceberg/catalog.py`; packages/tests/architecture/
 * test_workspace_layout_prefixes.py checks both. If they drift, the scoped
 * reader is denied its own workspace's data. The third layout, `<workspace_id>/`
 * at the bucket root, has no prefix.
 */
export const WORKSPACE_LAYOUT_PREFIXES = {
  data: "xylem",
  iceberg: "xylem/iceberg",
} as const;

/**
 * Session tags the platform role must set when it assumes the workspace reader
 * role. The reader's S3 grant substitutes them into its resource ARNs, so they
 * name the one workspace the session may read: the workspace id (`ws-…`) and
 * its Iceberg namespace (the id with `-` → `_`).
 */
export const WORKSPACE_READER_SESSION_TAGS = {
  workspaceId: "workspace_id",
  workspaceNamespace: "workspace_ns",
} as const;

/**
 * Prefix every value of the matching session tag must start with, enforced by
 * the reader trust. Ids are `ws-` + `[a-zA-Z0-9-]+` (heartwood
 * `WORKSPACE_ID_PATTERN`): Warden generates `ws-<12 hex>`, but seeded and
 * test workspaces such as `ws-test-1` don't, so IAM pins only the prefix. The
 * namespace is the id with `-` → `_`.
 */
export const WORKSPACE_READER_TAG_VALUE_PREFIXES = {
  workspaceId: "ws-",
  workspaceNamespace: "ws_",
} as const;

/**
 * Session tags EKS Pod Identity puts on the platform role's session. They are
 * transitive, so they ride along into the chained AssumeRole of the reader
 * role, and the reader's trust must tolerate them in `aws:TagKeys`. The
 * reader's grant never reads them, so allowing them widens nothing.
 */
export const EKS_POD_IDENTITY_SESSION_TAGS = [
  "eks-cluster-arn",
  "eks-cluster-name",
  "kubernetes-namespace",
  "kubernetes-service-account",
  "kubernetes-pod-name",
  "kubernetes-pod-uid",
] as const;

/** SSM Parameter Store paths for environment config */
export const SSM_PATHS = {
  base: (env: string) => `/fangorn/${env}`,

  cognitoUserPoolId: (env: string) => `/fangorn/${env}/cognito/user-pool-id`,
  cognitoClientId: (env: string) => `/fangorn/${env}/cognito/client-id`,
  cognitoMachineClientId: (env: string) => `/fangorn/${env}/cognito/machine-client-id`,
  cognitoDomain: (env: string) => `/fangorn/${env}/cognito/domain`,
  cognitoIssuerUrl: (env: string) => `/fangorn/${env}/cognito/issuer-url`,
  cognitoRegion: (env: string) => `/fangorn/${env}/cognito/region`,

  databaseEndpoint: (env: string) => `/fangorn/${env}/database/endpoint`,
  databaseReaderEndpoint: (env: string) =>
    `/fangorn/${env}/database/reader-endpoint`,
  databasePort: (env: string) => `/fangorn/${env}/database/port`,
  databaseName: (env: string) => `/fangorn/${env}/database/name`,
  databaseSecretArn: (env: string) => `/fangorn/${env}/database/secret-arn`,
  databaseProxyEndpoint: (env: string) => `/fangorn/${env}/database/proxy-endpoint`,
  databaseIamAuth: (env: string) => `/fangorn/${env}/database/iam-auth`,

  cacheEndpoint: (env: string) => `/fangorn/${env}/cache/endpoint`,
  cachePort: (env: string) => `/fangorn/${env}/cache/port`,

  s3DataBucket: (env: string) => `/fangorn/${env}/s3/data-bucket`,
  s3ArtifactsBucket: (env: string) => `/fangorn/${env}/s3/artifacts-bucket`,
  s3EvalHistoryBucket: (env: string) => `/fangorn/${env}/s3/eval-history-bucket`,
  s3Region: (env: string) => `/fangorn/${env}/s3/region`,

  tokenEncryptionKeyArn: (env: string) =>
    `/fangorn/${env}/kms/token-encryption-key-arn`,

  eksClusterName: (env: string) => `/fangorn/${env}/eks/cluster-name`,


  ecrPythonRepo: (env: string) => `/fangorn/${env}/ecr/python-repo`,
  ecrUiRepo: (env: string) => `/fangorn/${env}/ecr/ui-repo`,
  ecrHelmRepo: (env: string) => `/fangorn/${env}/ecr/helm-repo`,

  /**
   * The whole edge shape as one JSON document (see `edge.ts`). Replaced five
   * scalar parameters — domain, hosted-zone-id, tls-policy, tls-termination,
   * tls-secret-name — three of which had to encode "unset" as the literal string
   * "none" because SSM PutParameter rejects an empty string. Every consumer then
   * had to remember to decode that, and a missed decode put the word "none" into
   * a rendered manifest. JSON carries empty strings, so there is no sentinel.
   */
  gatewayEdge: (env: string) => `/fangorn/${env}/gateway/edge`,
  /**
   * Values CloudFormation produces, so they cannot live in the edge document
   * above (which is resolved config). Both are published only when they exist —
   * absent means unset, the same rule the edge document follows for its fields.
   */
  gatewayEipAllocations: (env: string) => `/fangorn/${env}/gateway/eip-allocations`,
  gatewayAcmCertificateArn: (env: string) =>
    `/fangorn/${env}/gateway/acm-certificate-arn`,

  // Pod Identity Roles (SSM paths kept as /irsa/ for backward compatibility)
  irsaExternalSecretsRoleArn: (env: string) =>
    `/fangorn/${env}/irsa/external-secrets-role-arn`,
  irsaExternalDnsRoleArn: (env: string) =>
    `/fangorn/${env}/irsa/external-dns-role-arn`,
  irsaPlatformRoleArn: (env: string) => `/fangorn/${env}/irsa/platform-role-arn`,
  irsaObservabilityRoleArn: (env: string) =>
    `/fangorn/${env}/irsa/observability-role-arn`,
  // Not a Pod Identity role (nothing is associated with it; the platform role
  // assumes it), so it does not take the legacy /irsa/ segment.
  workspaceReaderRoleArn: (env: string) => `/fangorn/${env}/iam/workspace-reader-role-arn`,

  observabilitySnsTopicArn: (env: string) =>
    `/fangorn/${env}/observability/sns-topic-arn`,
  observabilityLogGroupName: (env: string) =>
    `/fangorn/${env}/observability/log-group-name`,
} as const;
