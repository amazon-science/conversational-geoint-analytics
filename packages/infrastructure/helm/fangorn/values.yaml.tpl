# AWS environment Helm values template
#
# Template with ${VAR} placeholders -- substituted from SSM at deploy time
# via `envsubst`. Static values (no placeholders) are at the top; dynamic
# SSM-sourced values below.
#
# Named MCP servers (ESRI, OGC instances) are NOT included here -- they are
# external integrations that belong in per-environment overrides
# (clusters/{env}/platform.yaml or --set flags).  The base values.yaml
# defaults to empty server lists for these types.
#
# Usage in CI:
#   envsubst < values.yaml.tpl > /tmp/values.yaml
#   helm upgrade --install fangorn ./helm/fangorn \
#     -f /tmp/values.yaml \
#     --set global.pythonImageTag=... \
#     --set global.uiImageTag=...

# =============================================================================
# Global
# =============================================================================
global:
  # Image repositories, as the plain per-env names (the ${TARGET}
  # interpolation). The deploy script re-sets them registry-qualified via
  # --set global.*Repository and global.imageRegistry.
  pythonRepository: fangorn-${TARGET}-python
  predictorRepository: fangorn-${TARGET}-predictor
  uiRepository: fangorn-${TARGET}-ui
  # Region CA bundle (from the deployment config trust.caBundleSecretName). Bare ${VAR}
  # — empty renders "" (chart default: no CA injected); a name mounts the CA
  # into every pod. GNU envsubst has no default-value form, so keep it bare.
  caBundle:
    secretName: ${FANGORN_CA_BUNDLE_SECRET}

# The per-env Flink and Spark repositories. The deploy re-sets Spark's repository
# registry-qualified (--set sparkCompaction.image.repository), as it does the global
# ones, and Spark pulls :latest unless the deploy pins a content hash
# (sparkCompaction.image.tag).
flinkStreaming:
  enabled: true
  image:
    repository: fangorn-${TARGET}-flink

sparkCompaction:
  enabled: true
  image:
    repository: fangorn-${TARGET}-spark
    tag: latest

# =============================================================================
# Auth -- Cognito
# =============================================================================
externalAuth:
  provider: ${AUTH_PROVIDER}
  cognito:
    region: ${COGNITO_REGION}
    userPoolId: ${COGNITO_USER_POOL_ID}
    clientId: ${COGNITO_CLIENT_ID}
    machineClientId: ${COGNITO_MACHINE_CLIENT_ID}
    domain: ${COGNITO_DOMAIN}
    # From SSM (auth stack) so the DNS suffix is partition-correct rather than a
    # hardcoded amazonaws.com. Consumed by both warden and the UI via the
    # fangorn.cognitoIssuer helper. Empty on keycloak deploys.
    issuer: ${COGNITO_ISSUER}
  keycloak:
    url: ${KEYCLOAK_URL}
    issuerUrl: ${KEYCLOAK_ISSUER_URL}
    realm: ${KEYCLOAK_REALM}
    clientId: ${KEYCLOAK_CLIENT_ID}

# =============================================================================
# Database — use RDS Proxy endpoint when available, else direct Aurora endpoint
# =============================================================================
dbInit:
  enabled: true
database:
  # From the deployment config's database.proxyEnabled via the env contract.
  proxyEnabled: ${FANGORN_DB_PROXY_ENABLED}
  superuserSecretName: fangorn-db-credentials
  host: ${DB_PROXY_ENDPOINT}
  directHost: ${DB_HOST}
  port: 5432
  name: ${DB_NAME}
  sslMode: ${DB_SSL_MODE}
  # IAM database auth (review/integ). When true, every component — pods,
  # db-init, MLflow — authenticates with a per-connection IAM token and no
  # database password exists in the cluster or in any DSN.
  iamAuth: ${DB_IAM_AUTH}
  # AWS region for minting IAM auth tokens (only used when iamAuth is true).
  region: ${AWS_DEFAULT_REGION}

# =============================================================================
# Iceberg Storage — shared by xylem, roots, flink, and spark
# =============================================================================
icebergStorage:
  enabled: true
  secretName: fangorn-db-credentials
  secretKey: POSTGRES_DSN

# =============================================================================
# Object Storage
# =============================================================================
objectStorage:
  bucket: ${S3_DATA_BUCKET}
  region: ${AWS_DEFAULT_REGION}
  # workspace reader role, from SSM (eks stack). Empty when the stack predates it.
  readerRoleArn: ${STORAGE_READER_ROLE_ARN}
  # From the deployment config's storage.scopedCredentials via the env
  # contract. Bare ${VAR}: unset renders YAML null, which the chart reads as off.
  scopedCredentials: ${FANGORN_STORAGE_SCOPED_CREDENTIALS}

# =============================================================================
# Valkey — ElastiCache Serverless (every AWS environment; the chart runs no
# in-cluster Valkey). The endpoint comes from SSM.
# =============================================================================
valkey:
  mode: aws
  aws:
    endpoint: ${CACHE_ENDPOINT}
    port: ${CACHE_PORT}

# =============================================================================
# Entmoot
#
# No agent model is set here or anywhere. An agent or template without an
# explicit model routes through the platform LLM policy at execution time
# (governance is the single authority); there is no default model to inject.
# =============================================================================
entmoot:
  env: {}

# =============================================================================
# Warden
#
# OAuth token encryption at rest. The KMS key, its SSM parameter, and the pod's
# encrypt/decrypt IAM grant are all provisioned by CDK, so on any real deploy
# ${TOKEN_KEY_ARN} resolves to a non-empty ARN. We also set
# WARDEN_REQUIRE_TOKEN_ENCRYPTION=true so warden FAILS CLOSED at startup if the
# key is ever missing — a missing key must abort the deploy, never silently fall
# back to writing access/refresh/id tokens to Postgres in plaintext. Local k3s
# (MODE=local) does not template this file, so it keeps the base chart's empty
# ARN / no-require defaults and runs plaintext, which is fine for dev tokens.
# =============================================================================
warden:
  env:
    WARDEN_TOKEN_ENCRYPTION_KEY_ARN: ${TOKEN_KEY_ARN}
    WARDEN_REQUIRE_TOKEN_ENCRYPTION: "true"

# =============================================================================
# UI
# =============================================================================
ui:
  port: 3000
  env:
    TOKEN_ENCRYPTION_KEY_ARN: ${TOKEN_KEY_ARN}
    AWS_REGION: ${AWS_DEFAULT_REGION}
    BETTER_AUTH_URL: ${GATEWAY_URL}
    NEXT_PUBLIC_APP_URL: ${GATEWAY_URL}
    NEXT_PUBLIC_SHOW_LANDING_PAGE: "false"
    WARDEN_SERVICE_CLIENT_ID: ${COGNITO_MACHINE_CLIENT_ID}
    # Cognito (empty on keycloak deploys)
    COGNITO_USER_POOL_ID: ${COGNITO_USER_POOL_ID}
    COGNITO_REGION: ${COGNITO_REGION}
    NEXT_PUBLIC_COGNITO_CLIENT_ID: ${COGNITO_CLIENT_ID}
    NEXT_PUBLIC_COGNITO_DOMAIN: ${COGNITO_DOMAIN}
    # From SSM (auth stack), so the DNS suffix is partition-correct rather than a
    # hardcoded amazonaws.com. Covers the envFromSecrets deploy path (review/prod),
    # where the plaintext cognito env block in ui.yaml is skipped; on the
    # non-secret path ui.yaml emits the same value via fangorn.cognitoIssuer.
    COGNITO_ISSUER: ${COGNITO_ISSUER}
    # Keycloak (empty on cognito deploys)
    NEXT_PUBLIC_KEYCLOAK_URL: ${KEYCLOAK_URL}
    NEXT_PUBLIC_KEYCLOAK_REALM: ${KEYCLOAK_REALM}
    NEXT_PUBLIC_KEYCLOAK_CLIENT_ID: ${KEYCLOAK_CLIENT_ID}
    KEYCLOAK_INTERNAL_URL: ${KEYCLOAK_INTERNAL_URL}
    # Basemap override surface. Empty means the style bundled in the UI image,
    # whose tiles load from a public CDN — a no-egress deploy must set a source
    # or the map draws nothing. Set NEXT_PUBLIC_TILE_BASE_URL to a self-hosted
    # tile mirror (the chart derives the CSP allowlist BASEMAP_TILE_ORIGIN from
    # it), or NEXT_PUBLIC_BASEMAP_STYLE (+ _DARK) to replace the style JSON.
    NEXT_PUBLIC_TILE_BASE_URL: ""
    NEXT_PUBLIC_BASEMAP_STYLE: ""
    NEXT_PUBLIC_BASEMAP_STYLE_DARK: ""
  envFromSecrets:
    - name: JWT_SECRET
      secretName: fangorn-auth-secrets
      key: JWT_SECRET
    - name: COGNITO_CLIENT_SECRET
      secretName: fangorn-auth-secrets
      key: COGNITO_CLIENT_SECRET
    - name: KEYCLOAK_CLIENT_SECRET
      secretName: fangorn-auth-secrets
      key: COGNITO_CLIENT_SECRET
    - name: WARDEN_SERVICE_CLIENT_SECRET
      secretName: fangorn-auth-secrets
      key: COGNITO_MACHINE_CLIENT_SECRET

# =============================================================================
# Connectors — no-egress switch.
#
# When the deployment config sets connectors.externalDataEnabled=false, every
# component tagged `external: true` in config/components.yaml is disabled, so
# the platform reaches no public-internet host. Sourced from the same
# the deployment config the rest of this file is generated from.
# =============================================================================
connectors:
  # Bare ${VAR} — NOT ${VAR:-true}. GNU envsubst does not honour the shell
  # `:-default` form: it leaves the whole token literal, so `:-true` would emit
  # the string "${FANGORN_CONNECTORS_EXTERNAL:-true}" even when the var is set to
  # false, and no-egress mode would silently keep every external connector on.
  # The bare form renders `false`/`true` when set, and YAML null when unset
  # (environments without a deployment config, i.e. integ/review today). The chart
  # helper (fangorn.componentEnabled / gateway.componentEnabled) disables an
  # external connector ONLY on an explicit boolean false, so null/unset leaves
  # everything on — existing environments are unchanged.
  externalDataEnabled: ${FANGORN_CONNECTORS_EXTERNAL}

# =============================================================================
# CORS
#
# Derived from GATEWAY_URL — the same value the UI's auth URLs above use — so a
# new environment needs no hardcoded origin. Overlays may still override: review
# envs set `allowAll` because they have no stable hostname.
# =============================================================================
cors:
  externalOrigin: ${GATEWAY_URL}

# =============================================================================
# MLOps
# =============================================================================
mlops:
  enabled: false
  mlflow:
    args: ["--host", "0.0.0.0", "--port", "5000", "--allowed-hosts", "*", "--workers", "1"]
    database:
      secretName: mlflow-db-credentials
    env:
      MLFLOW_S3_ARTIFACT_ROOT: s3://${S3_DATA_BUCKET}/mlflow
    resources:
      requests:
        memory: 512Mi
        cpu: 200m
      limits:
        memory: 2Gi
        cpu: "1000m"
