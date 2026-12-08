{{/*
Expand the name of the chart.
*/}}
{{- define "fangorn.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Create a default fully qualified app name.
*/}}
{{- define "fangorn.fullname" -}}
{{- if .Values.fullnameOverride }}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- $name := default .Chart.Name .Values.nameOverride }}
{{- if contains $name .Release.Name }}
{{- .Release.Name | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- printf "%s-%s" .Release.Name $name | trunc 63 | trimSuffix "-" }}
{{- end }}
{{- end }}
{{- end }}

{{/*
Create chart name and version as used by the chart label.
*/}}
{{- define "fangorn.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Common labels
*/}}
{{- define "fangorn.labels" -}}
helm.sh/chart: {{ include "fangorn.chart" . }}
{{ include "fangorn.selectorLabels" . }}
{{- if .Chart.AppVersion }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
{{- end }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end }}

{{/*
Selector labels
*/}}
{{- define "fangorn.selectorLabels" -}}
app.kubernetes.io/name: {{ include "fangorn.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}

{{/*
Component labels
*/}}
{{- define "fangorn.componentLabels" -}}
{{ include "fangorn.labels" . }}
app.kubernetes.io/component: {{ .component }}
{{- end }}

{{/*
Component selector labels
*/}}
{{- define "fangorn.componentSelectorLabels" -}}
{{ include "fangorn.selectorLabels" . }}
app.kubernetes.io/component: {{ .component }}
{{- end }}

{{/*
fangorn.topologySpread — emit topologySpreadConstraints when replicas > 1.
Args: dict { root: $, component: <string>, replicas: <int> }
Prevents multi-replica workloads from stacking on a single node.
*/}}
{{- define "fangorn.topologySpread" -}}
{{- if gt (int .replicas) 1 }}
topologySpreadConstraints:
  - maxSkew: 1
    topologyKey: kubernetes.io/hostname
    whenUnsatisfiable: DoNotSchedule
    labelSelector:
      matchLabels:
        {{- include "fangorn.selectorLabels" .root | nindent 8 }}
        app.kubernetes.io/component: {{ .component }}
{{- end }}
{{- end }}

{{/*
fangorn.componentEnabled — single source of truth for MCP server enablement.
Args: dict { root: $, name: <server name string> }
Returns: "true" if enabled, empty string otherwise.

Rules:
  - Key absent from .Values.components → disabled.
  - Key present with no enabled field → enabled.
  - Key present with enabled: false → disabled.
  - Key present with enabled: true → enabled.
  - Key present with external: true, AND connectors.externalDataEnabled is
    false → disabled (no-egress mode). External connectors reach public
    internet hosts; this is the single switch that turns them all off.

Consumed by templates/mcp-servers.yaml, templates/configmaps.yaml
(fangorn.serverRegistryServers), and the gateway chart's httproutes.yaml.
Authoritative source lives at packages/infrastructure/config/components.yaml.

NOTE: Keep in sync with gateway.componentEnabled — the gateway chart
duplicates this body because Helm has no cross-chart library mechanism.
*/}}
{{- define "fangorn.componentEnabled" -}}
{{- $root := .root -}}
{{- $name := .name -}}
{{- if not $name -}}
{{- fail "fangorn.componentEnabled: .name is required (server missing `name:` field in roots.<type>.servers[])" -}}
{{- end -}}
{{- $components := $root.Values.components | default dict -}}
{{- if hasKey $components $name -}}
  {{- $entry := index $components $name | default dict -}}
  {{- $connectors := $root.Values.connectors | default dict -}}
  {{- $ext := $connectors.externalDataEnabled -}}
  {{- $isExternal := include "fangorn.componentExternal" (dict "root" $root "name" $name) -}}
  {{- $externalOff := and $isExternal (kindIs "bool" $ext) (eq $ext false) -}}
  {{- if $externalOff -}}
    {{/* disabled — external connector in no-egress mode */}}
  {{- else if hasKey $entry "enabled" -}}
    {{- if $entry.enabled -}}true{{- end -}}
  {{- else -}}
    true
  {{- end -}}
{{- end -}}
{{- end }}

{{/*
fangorn.componentExternal — single source of truth for whether a component
reaches a public host: its .Values.components entry (config/components.yaml)
has a truthy `external` tag.
Args: dict { root: $, name: <component name string> }
Returns: "true" if tagged external, empty string otherwise.

Consumed by fangorn.componentEnabled (no-egress mode turns these off) and
fangorn.serverRegistryServers (register-servers.sh warns, rather than fails,
when it cannot register one), so the two cannot disagree.

NOTE: Keep in sync with gateway.componentExternal — the gateway chart
duplicates this body because Helm has no cross-chart library mechanism.
*/}}
{{- define "fangorn.componentExternal" -}}
{{- $entry := index (.root.Values.components | default dict) .name | default dict -}}
{{- if $entry.external -}}true{{- end -}}
{{- end }}

{{/*
fangorn.featureEnabled — single source of truth for heavy-subsystem enablement
(the deployment profile). Reads the top-level `features` map that lives in
packages/infrastructure/config/components.yaml.

Args: dict { root: $, name: <feature name string, e.g. "mlops"> }
Returns: "true" if the feature is on, empty string otherwise.

Rules (identical shape to componentEnabled). An ABSENT key defaults ON so a
values file that names no features renders everything; note this is separate from
the committed components.yaml, which sets the heavy subsystems to false — an
environment opts back in via a `features` block in its own overlay, applied after
components.yaml:
  - Key absent from .Values.features → ON (default).
  - Key present with no `enabled` field → ON.
  - Key present with `enabled: false` → OFF.
  - Key present with `enabled: true` → ON.

Used to AND-gate a subsystem's per-value switch: e.g. mlflow renders only when
BOTH features.mlops is on AND mlops.enabled is true. This lets one file
(components.yaml) flip a whole subsystem off without editing every overlay.

NOTE: Keep in sync with gateway.featureEnabled — the gateway chart duplicates
this body because Helm has no cross-chart library mechanism.
*/}}
{{- define "fangorn.featureEnabled" -}}
{{- $root := .root -}}
{{- $name := .name -}}
{{- if not $name -}}
{{- fail "fangorn.featureEnabled: .name is required" -}}
{{- end -}}
{{- $features := $root.Values.features | default dict -}}
{{- if hasKey $features $name -}}
  {{- $entry := index $features $name | default dict -}}
  {{- if hasKey $entry "enabled" -}}
    {{- if $entry.enabled -}}true{{- end -}}
  {{- else -}}
    true
  {{- end -}}
{{- else -}}
  true
{{- end -}}
{{- end }}

{{/*
fangorn.mlopsEnabled — effective MLOps enablement: features.mlops (profile)
AND mlops.enabled (per-env switch). Returns "true" / "". Every MLOps guard
uses this so the components.yaml profile can turn the whole subsystem off
without editing overlays.
*/}}
{{- define "fangorn.mlopsEnabled" -}}
{{- if and (include "fangorn.featureEnabled" (dict "root" . "name" "mlops")) .Values.mlops.enabled -}}true{{- end -}}
{{- end }}

{{/*
fangorn.sparkEnabled / fangorn.flinkEnabled — effective streaming enablement:
features.streaming (profile) AND the per-subsystem switch. Returns "true" / "".
*/}}
{{- define "fangorn.sparkEnabled" -}}
{{- if and (include "fangorn.featureEnabled" (dict "root" . "name" "streaming")) .Values.sparkCompaction.enabled -}}true{{- end -}}
{{- end }}
{{- define "fangorn.flinkEnabled" -}}
{{- if and (include "fangorn.featureEnabled" (dict "root" . "name" "streaming")) .Values.flinkStreaming.enabled -}}true{{- end -}}
{{- end }}

{{/*
fangorn.cognitoIssuer — the expected Cognito JWT issuer URL.

Prefers externalAuth.cognito.issuer (set from SSM, partition-correct) and falls
back to deriving it from region + userPoolId. The derived form hardcodes the
`amazonaws.com` suffix, which is wrong in the aws-cn / aws-us-gov partitions —
so a partition-portable deploy MUST set the explicit value. Both the UI and
warden read the issuer through this helper so they never disagree.
*/}}
{{- define "fangorn.cognitoIssuer" -}}
{{- $c := .Values.externalAuth.cognito -}}
{{- if $c.issuer -}}
{{- $c.issuer -}}
{{- else -}}
{{- printf "https://cognito-idp.%s.amazonaws.com/%s" $c.region $c.userPoolId -}}
{{- end -}}
{{- end }}

{{/*
AWS/S3 environment variables for object storage
Uses AWS_ENDPOINT_URL_S3 for S3-specific endpoint (boto3 standard)
In production with Pod Identity, endpoint is empty and the IAM role provides credentials
In local dev, endpoint is also empty (real S3) and credentials come from the
aws-credentials secret
skipRegion when the caller emits its own AWS_DEFAULT_REGION (e.g. from the
awsCredentials secret) — a duplicate entry resolves by last-one-wins and can
mis-sign Bedrock calls.
An unset objectStorage.region renders no AWS_DEFAULT_REGION: an empty one would
beat the region in the pod's AWS profile.
Args: dict { root: $, skipRegion: <bool, optional> }
*/}}
{{- define "fangorn.awsEnv" -}}
{{- $root := .root -}}
{{- if $root.Values.objectStorage.endpoint }}
- name: AWS_ENDPOINT_URL_S3
  value: {{ $root.Values.objectStorage.endpoint | quote }}
{{- end }}
{{- if and (not .skipRegion) $root.Values.objectStorage.region }}
- name: AWS_DEFAULT_REGION
  value: {{ $root.Values.objectStorage.region | quote }}
{{- end }}
{{- end }}

{{/*
The static AWS keys from a credentials Secret (local k3s, where no Pod Identity
agent runs). Every reference is optional: the Secret holds a static source's
keys, or for the EC2 instance role only the region, and a pod with no keys
falls through its SDK's default chain to IMDS. Renders nothing unless enabled.
Args: a service's awsCredentials: dict { enabled: <bool>, secretName: <string> }
*/}}
{{- define "fangorn.awsCredentialsEnv" -}}
{{- if .enabled }}
{{- $secretName := .secretName }}
{{- range $key := list "AWS_ACCESS_KEY_ID" "AWS_SECRET_ACCESS_KEY" "AWS_SESSION_TOKEN" }}
- name: {{ $key }}
  valueFrom:
    secretKeyRef:
      name: {{ $secretName }}
      key: {{ $key }}
      optional: true
{{- end }}
{{- end }}
{{- end }}

{{/*
NetworkPolicy egress rule for the node-local AWS credential endpoints.

Any pod that signs an AWS call — S3 artifacts, Bedrock, or an RDS IAM auth token
minted per connection — first fetches credentials over plain HTTP from a
link-local address: 169.254.170.23 under EKS Pod Identity (the address in
AWS_CONTAINER_CREDENTIALS_FULL_URI, see fangorn.awsEnv) or 169.254.169.254 under
instance-role/IRSA. An egress policy that allows only 443 silently blackholes
that fetch, and the SDK surfaces it as a connect timeout rather than a denial,
so include this in EVERY NetworkPolicy whose pods authenticate to AWS.

Scoping the rule adds no privilege: both addresses serve only the calling pod's
own identity, which the ServiceAccount already determines.

Args: dict { }  — takes no arguments; call as `include "fangorn.awsCredentialEgress" .`
*/}}
{{- define "fangorn.awsCredentialEgress" -}}
- to:
    - ipBlock:
        cidr: 169.254.170.23/32
    - ipBlock:
        cidr: 169.254.169.254/32
  ports:
    - protocol: TCP
      port: 80
{{- end }}

{{/*
Egress to the OTEL collector, for a NetworkPolicy whose pods export traces.

A pod that sets OTEL_EXPORTER_OTLP_ENDPOINT sends its spans to the collector in
observabilityNamespace, on the endpoint's port. A policy that leaves this out
drops every span the pod exports. Renders nothing when observability is off.

Args: dict { }  — call as `include "fangorn.otelEgress" .`
*/}}
{{- define "fangorn.otelEgress" -}}
{{- if .Values.observability.enabled -}}
{{- $endpoint := required "observability.otelEndpoint is required when observability.enabled" .Values.observability.otelEndpoint -}}
{{- $host := (urlParse $endpoint).host -}}
{{- if not (contains ":" $host) -}}
{{- fail (printf "observability.otelEndpoint %s names no port; its NetworkPolicy egress needs one" $endpoint) -}}
{{- end -}}
{{- $port := last (splitList ":" $host) -}}
- to:
    - namespaceSelector:
        matchLabels:
          kubernetes.io/metadata.name: {{ .Values.observabilityNamespace }}
  ports:
    - protocol: TCP
      port: {{ $port }}
{{- end -}}
{{- end }}

{{/*
DuckDB S3 environment variables for services that read object storage directly.
Args: dict { root: $, prefix: <environment variable prefix> }
*/}}
{{- define "fangorn.duckdbS3Env" -}}
{{- $root := .root -}}
{{- $prefix := .prefix -}}
- name: {{ $prefix }}S3_REGION
  value: {{ $root.Values.objectStorage.region | quote }}
{{- if $root.Values.objectStorage.endpoint }}
- name: {{ $prefix }}S3_ENDPOINT
  value: {{ $root.Values.objectStorage.endpoint | quote }}
- name: {{ $prefix }}S3_USE_SSL
  value: {{ hasPrefix "https://" (lower $root.Values.objectStorage.endpoint) | quote }}
{{- end }}
{{- end }}

{{/*
Workspace-scoped read credentials, for every service that reads workspace data
(xylem and the roots servers). The reader role ARN renders only when set — local
k3s has no role, so it renders nothing there. The flag always renders, "false"
unless objectStorage.scopedCredentials is true. allowLocalCredentials marks the
local k3s deployment (only clusters/local sets it): the one place the flag may
be on without a role, reading with the pod's own credentials.
Args: dict { root: $ }
*/}}
{{- define "fangorn.scopedReadEnv" -}}
{{- $storage := .root.Values.objectStorage -}}
{{- with $storage.readerRoleArn }}
- name: FANGORN_STORAGE_READER_ROLE_ARN
  value: {{ . | quote }}
{{- end }}
- name: FANGORN_STORAGE_SCOPED_CREDENTIALS
  value: {{ $storage.scopedCredentials | default false | toString | quote }}
{{- if $storage.allowLocalCredentials }}
- name: FANGORN_STORAGE_ALLOW_LOCAL_CREDENTIALS
  value: "true"
{{- end }}
{{- end }}

{{/*
fangorn.dbIamAuthEnv — emit IAM database-auth env vars for a service.
No-op unless database.iamAuth is true (review/integ), so the OFF path is
byte-for-byte identical to before. Sets the service's IAM-auth flag env var
to "true" so it mints per-connection IAM tokens, plus AWS_DEFAULT_REGION
(boto3 signs the token with it) unless the service already sets a region via
awsEnv (skipRegion).
Args: dict { root: $, var: <full env var name>, skipRegion: <bool, optional> }
*/}}
{{- define "fangorn.dbIamAuthEnv" -}}
{{- $root := .root -}}
{{- if $root.Values.database.iamAuth }}
- name: {{ .var }}
  value: "true"
{{- $region := $root.Values.database.region | default $root.Values.objectStorage.region }}
{{- if and (not .skipRegion) $region }}
- name: AWS_DEFAULT_REGION
  value: {{ $region | quote }}
{{- end }}
{{- end }}
{{- end }}

{{/*
fangorn.postgresDsnEnv — emit a service's PostgreSQL DSN env var.
With database.iamAuth on, the DSN is passwordless plain config (user + proxy
host from values): the pod authenticates with per-connection IAM tokens, so no
credential secret exists in the cluster at all. Otherwise the DSN comes from
the service's credential secret, byte-for-byte as before.
Optional IAM-mode extra: `plugin` appends a SQLAlchemy create-engine plugin
(MLflow's token minting rides on `rds_iam`). There is no schema option: RDS
Proxy refuses the libpq `options` startup parameter, so each IAM user's schema
comes from its role default search_path (db-init bootstrap SQL).
Args: dict { root: $, var: <env var name>, user: <db user>, secretName: <k8s secret>,
             plugin: <sqlalchemy plugin, optional> }
*/}}
{{- define "fangorn.postgresDsnEnv" -}}
{{- $root := .root -}}
{{- $db := $root.Values.database -}}
{{- if $db.iamAuth }}
{{- $dsn := printf "postgresql://%s@%s:%v/%s?sslmode=%s" .user $db.host ($db.port | default 5432) $db.name ($db.sslMode | default "require") -}}
{{- if .plugin }}
{{- $dsn = printf "%s&plugin=%s" $dsn .plugin -}}
{{- end }}
- name: {{ .var }}
  value: {{ $dsn | quote }}
{{- else }}
- name: {{ .var }}
  valueFrom:
    secretKeyRef:
      name: {{ .secretName }}
      key: POSTGRES_DSN
{{- end }}
{{- end }}

{{/*
fangorn.icebergCatalogEnv — emit a service's Iceberg catalog env vars.
No-op unless icebergStorage.enabled. Emits <prefix>ICEBERG_CATALOG_URI,
<prefix>ICEBERG_WAREHOUSE and, under database.iamAuth, <prefix>ICEBERG_IAM_AUTH.
The catalog lives in the platform PostgreSQL (schema `xylem`), so its DSN
follows the same rule as every service DSN (fangorn.postgresDsnEnv): a
passwordless xylem_user DSN under IAM auth — the pod mints per-connection
tokens, and rds-db:connect for xylem_user is granted to the platform role that
xylem, every Roots server and the Spark jobs run as — or icebergStorage.secretName
otherwise. `required` guards the secret name only on the path that reads it.
Args: dict { root: $, prefix: <env var prefix, e.g. "XYLEM_" or "ROOTS_OGC_"> }
*/}}
{{- define "fangorn.icebergCatalogEnv" -}}
{{- $root := .root -}}
{{- $iceberg := $root.Values.icebergStorage | default dict -}}
{{- if ($iceberg.enabled | default false) }}
{{- if $root.Values.database.iamAuth }}
{{- include "fangorn.postgresDsnEnv" (dict "root" $root "var" (printf "%sICEBERG_CATALOG_URI" .prefix) "user" "xylem_user") }}
- name: {{ .prefix }}ICEBERG_IAM_AUTH
  value: "true"
{{- else }}
- name: {{ .prefix }}ICEBERG_CATALOG_URI
  valueFrom:
    secretKeyRef:
      name: {{ required "icebergStorage.enabled is true but icebergStorage.secretName is empty; set icebergStorage.secretName to the Secret holding the Iceberg catalog DSN" $iceberg.secretName }}
      key: {{ $iceberg.secretKey | default "POSTGRES_DSN" }}
{{- end }}
- name: {{ .prefix }}ICEBERG_WAREHOUSE
  value: "s3://{{ $root.Values.objectStorage.bucket }}/xylem/iceberg"
{{- end }}
{{- end }}

{{/*
Resolve image tag for a service
Priority: service-specific tag > global.imageTag > Chart.AppVersion > "latest"
Chart.AppVersion is set by `helm package --app-version`, so a deploy of a new
chart version resolves the correct image tag.
Usage: {{ include "fangorn.imageTag" (dict "root" . "config" $config) }}
*/}}
{{- define "fangorn.imageTag" -}}
{{- $config := .config -}}
{{- $root := .root -}}
{{- if $config.image.tag }}
{{- $config.image.tag }}
{{- else if and $root.Values.global.imageTag (ne $root.Values.global.imageTag "latest") }}
{{- $root.Values.global.imageTag }}
{{- else if $root.Chart.AppVersion }}
{{- $root.Chart.AppVersion }}
{{- else }}
{{- "latest" }}
{{- end }}
{{- end }}

{{/*
Resolve a third-party image with optional registry override.
When global.imageRegistry is set (air-gapped/ECR), it replaces the source registry.
When empty, the source registry is used (or omitted for Docker Hub images).
Usage: {{ include "fangorn.thirdPartyImage" (dict "root" . "image" "alpine/kubectl" "tag" "1.37.2") }}
*/}}
{{- define "fangorn.thirdPartyImage" -}}
{{- $globalRegistry := .root.Values.global.imageRegistry -}}
{{- if and $globalRegistry (ne $globalRegistry "") -}}
{{- printf "%s/%s:%s" $globalRegistry .image .tag -}}
{{- else if and .registry (ne .registry "") -}}
{{- printf "%s/%s:%s" .registry .image .tag -}}
{{- else -}}
{{- printf "%s:%s" .image .tag -}}
{{- end -}}
{{- end }}

{{/*
Resolve a first-party image's repository: `repository` when set, else
<global.imageRegistry>-<name> when the registry is set (the name install.sh
pushes the image to), else `fallback`.
Args: dict { root: $, name: <python|ui|predictor|spark>, repository, fallback }
*/}}
{{- define "fangorn.firstPartyRepository" -}}
{{- $registry := .root.Values.global.imageRegistry -}}
{{- if .repository -}}
{{- .repository -}}
{{- else if $registry -}}
{{- printf "%s-%s" $registry .name -}}
{{- else -}}
{{- .fallback -}}
{{- end -}}
{{- end }}

{{/*
Resolve Python image: repo:tag
Repository priority: global.pythonRepository > <global.imageRegistry>-python >
the service's image.repository
Tag priority: global.pythonImageTag > global.imageTag > Chart.AppVersion > "latest"
*/}}
{{- define "fangorn.pythonImage" -}}
{{- $config := .config -}}
{{- $root := .root -}}
{{- $repo := include "fangorn.firstPartyRepository" (dict "root" $root "name" "python" "repository" $root.Values.global.pythonRepository "fallback" $config.image.repository) -}}
{{- $tag := "" }}
{{- if and $root.Values.global.pythonImageTag (ne $root.Values.global.pythonImageTag "") }}
{{- $tag = $root.Values.global.pythonImageTag }}
{{- else }}
{{- $tag = include "fangorn.imageTag" (dict "root" $root "config" $config) }}
{{- end }}
{{- printf "%s:%s" $repo $tag }}
{{- end }}

{{/*
Resolve predictor image for ml.deploy() endpoints.
Repository: global.predictorRepository, else <global.imageRegistry>-predictor.
No further fallback: fails loudly if neither is set, so misconfiguration is
immediately visible.
Tag priority: global.predictorImageTag > global.imageTag > Chart.AppVersion
*/}}
{{- define "fangorn.predictorImage" -}}
{{- $root := .root -}}
{{- $repo := include "fangorn.firstPartyRepository" (dict "root" $root "name" "predictor" "repository" $root.Values.global.predictorRepository "fallback" "") -}}
{{- if not $repo }}
{{- fail "global.predictorRepository or global.imageRegistry must be set (the registry the predictor image is in)" }}
{{- end }}
{{- $tag := include "fangorn.imageTag" (dict "root" $root "config" (dict "image" dict)) -}}
{{- if and $root.Values.global.predictorImageTag (ne $root.Values.global.predictorImageTag "") }}
{{- $tag = $root.Values.global.predictorImageTag }}
{{- end }}
{{- printf "%s:%s" $repo $tag }}
{{- end }}

{{/*
Resolve UI image: repo:tag
Repository priority: global.uiRepository > <global.imageRegistry>-ui >
ui.image.repository
Tag priority: global.uiImageTag > global.imageTag > Chart.AppVersion > "latest"
*/}}
{{- define "fangorn.uiImage" -}}
{{- $config := .config -}}
{{- $root := .root -}}
{{- $repo := include "fangorn.firstPartyRepository" (dict "root" $root "name" "ui" "repository" $root.Values.global.uiRepository "fallback" $config.image.repository) -}}
{{- $tag := "" }}
{{- if and $root.Values.global.uiImageTag (ne $root.Values.global.uiImageTag "") }}
{{- $tag = $root.Values.global.uiImageTag }}
{{- else }}
{{- $tag = include "fangorn.imageTag" (dict "root" $root "config" $config) }}
{{- end }}
{{- printf "%s:%s" $repo $tag }}
{{- end }}

{{/*
CORS environment variables - builds FANGORN_CORS_ORIGINS from cors config
*/}}
{{- define "fangorn.corsEnv" -}}
{{- if .Values.cors.allowAll }}
- name: FANGORN_CORS_ALLOW_ALL
  value: "true"
{{- else }}
{{- $origins := list .Values.cors.externalOrigin }}
{{- if .Values.cors.additionalOrigins }}
{{- $origins = concat $origins (splitList "," .Values.cors.additionalOrigins) }}
{{- end }}
- name: FANGORN_CORS_ORIGINS
  value: {{ join "," $origins | quote }}
{{- end }}
{{- end }}

{{/*
Basemap CSP origin — derives BASEMAP_TILE_ORIGIN from the tile base URL so the
two never disagree. The UI's Content-Security-Policy must allowlist whichever
host serves tiles, sprites and glyphs, or the browser blocks every tile while
the deploy looks healthy. Emit scheme+host only (a CSP source with a path
rejects everything beneath it); a relative tile base is covered by 'self', and
an explicit ui.env.BASEMAP_TILE_ORIGIN always wins.
*/}}
{{- define "fangorn.basemapCspEnv" -}}
{{- $env := .env | default dict -}}
{{- $tileBase := $env.NEXT_PUBLIC_TILE_BASE_URL | default "" -}}
{{- if and $tileBase (not (hasPrefix "/" $tileBase)) -}}
{{- $url := urlParse $tileBase -}}
{{- if not (and $url.scheme $url.host) -}}
{{- fail (printf "ui.env.NEXT_PUBLIC_TILE_BASE_URL must be a relative path or an absolute URL with scheme and host; got %q" $tileBase) -}}
{{- end -}}
{{- if not (hasKey $env "BASEMAP_TILE_ORIGIN") -}}
- name: BASEMAP_TILE_ORIGIN
  value: {{ printf "%s://%s" $url.scheme $url.host | quote }}
{{- end -}}
{{- end -}}
{{- end }}

{{/*
ServiceAccount name helper: the account the platform pods run as.
*/}}
{{- define "fangorn.serviceAccountName" -}}
{{- .Values.serviceAccount.name }}
{{- end }}

{{/*
fangorn.deployStrategy — emit deployment strategy.
On resource-constrained clusters (local k3s), use Recreate so old pods
terminate before new ones attempt to schedule. Defaults to RollingUpdate.
*/}}
{{- define "fangorn.deployStrategy" -}}
{{- if eq ((.Values.global).deployStrategy | default "RollingUpdate") "Recreate" }}
strategy:
  type: Recreate
{{- end }}
{{- end }}

{{/*
MCP Server template - creates deployment and service for MCP servers
Parameters:
  - root: Root Helm context (for global values, helpers)
  - type: Server type (esri, ogc, geospatial, analytics)
  - server: Server instance configuration
  - defaults: Type-level defaults (optional)

Type-specific configuration:
  - esri: command=roots-geospatial-esri, s3EnvVar=ROOTS_ESRI_S3_BUCKET
  - ogc: command=roots-geospatial-ogc, s3EnvVar=ROOTS_OGC_S3_BUCKET
  - geospatial: command=roots-geospatial-geoprocessing, s3EnvVar=ROOTS_GEOSPATIAL_S3_BUCKET
  - analytics: command=roots-platform-analytics, s3EnvVar=ROOTS_ANALYTICS_S3_BUCKET
  - location: command=roots-geospatial-location, s3EnvVar=ROOTS_LOCATION_S3_BUCKET
  - text-analysis: command=roots-text-documents, s3EnvVar=ROOTS_TEXT_ANALYSIS_S3_BUCKET
*/}}
{{- define "fangorn.mcpServer" -}}
{{- $root := .root -}}
{{- $type := .type -}}
{{- $server := .server -}}
{{- $defaults := .defaults | default dict -}}

{{/* Validate required fields */}}
{{- $name := required "server.name is required" $server.name -}}

{{/* Type-specific hardcoded defaults */}}
{{- $typeDefaults := dict -}}
{{- if eq $type "esri" -}}
  {{- $typeDefaults = dict
    "command" (list "roots-geospatial-esri")
    "args" (list)
    "port" 8000
    "s3EnvVar" "ROOTS_ESRI_S3_BUCKET"
  -}}
{{- else if eq $type "ogc" -}}
  {{- $typeDefaults = dict
    "command" (list "roots-geospatial-ogc")
    "args" (list)
    "port" 8000
    "s3EnvVar" "ROOTS_OGC_S3_BUCKET"
  -}}
{{- else if eq $type "geospatial" -}}
  {{- $typeDefaults = dict
    "command" (list "roots-geospatial-geoprocessing")
    "args" (list)
    "port" 8000
    "s3EnvVar" "ROOTS_GEOSPATIAL_S3_BUCKET"
  -}}
{{- else if eq $type "analytics" -}}
  {{- $typeDefaults = dict
    "command" (list "roots-platform-analytics")
    "args" (list)
    "port" 8000
    "s3EnvVar" "ROOTS_ANALYTICS_S3_BUCKET"
  -}}
{{- else if eq $type "location" -}}
  {{- $typeDefaults = dict
    "command" (list "roots-geospatial-location")
    "args" (list)
    "port" 8000
    "s3EnvVar" "ROOTS_LOCATION_S3_BUCKET"
  -}}
{{- else if eq $type "text-analysis" -}}
  {{- $typeDefaults = dict
    "command" (list "roots-text-documents")
    "args" (list)
    "port" 8000
    "s3EnvVar" "ROOTS_TEXT_ANALYSIS_S3_BUCKET"
  -}}
{{- else if eq $type "mlops" -}}
  {{- $typeDefaults = dict
    "command" (list "roots-mlops-training")
    "args" (list)
    "port" 8000
    "s3EnvVar" "ROOTS_MLOPS_S3_BUCKET"
  -}}
{{- else if eq $type "kserve" -}}
  {{- $typeDefaults = dict
    "command" (list "roots-mlops-kserve")
    "args" (list)
    "port" 8000
    "s3EnvVar" "ROOTS_KSERVE_S3_BUCKET"
  -}}
{{- else if eq $type "artifacts" -}}
  {{- $typeDefaults = dict
    "command" (list "roots-platform-artifacts")
    "args" (list)
    "port" 8000
    "s3EnvVar" "ROOTS_ARTIFACTS_S3_BUCKET"
  -}}
{{- else if eq $type "spatial-analytics" -}}
  {{- $typeDefaults = dict
    "command" (list "roots-geospatial-spatial-analytics")
    "args" (list)
    "port" 8000
    "s3EnvVar" "ROOTS_SPATIAL_ANALYTICS_S3_BUCKET"
  -}}
{{- else if eq $type "capabilities" -}}
  {{- $typeDefaults = dict
    "command" (list "roots-mlops-capabilities")
    "args" (list)
    "port" 8000
    "s3EnvVar" "ROOTS_CAPABILITIES_S3_BUCKET"
  -}}
{{- else if eq $type "opensearch" -}}
  {{- $typeDefaults = dict
    "command" (list "roots-connectors-opensearch")
    "args" (list)
    "port" 8000
    "s3EnvVar" "ROOTS_OPENSEARCH_S3_BUCKET"
  -}}
{{- else if eq $type "stac" -}}
  {{- $typeDefaults = dict
    "command" (list "roots-geospatial-stac")
    "args" (list)
    "port" 8000
    "s3EnvVar" "ROOTS_STAC_S3_BUCKET"
  -}}
{{- else if eq $type "openapi" -}}
  {{- $typeDefaults = dict
    "command" (list "roots-connectors-openapi")
    "args" (list)
    "port" 8000
    "s3EnvVar" "ROOTS_OPENAPI_S3_BUCKET"
  -}}
{{- end -}}

{{/* Merge configuration: server > defaults > typeDefaults */}}
{{- $replicaCount := $server.replicaCount | default ($defaults.replicaCount | default ($root.Values.global.replicaCount | default 1)) -}}
{{- $port := $server.port | default ($defaults.port | default (index $typeDefaults "port")) -}}
{{- $command := $server.command | default ($defaults.command | default (index $typeDefaults "command")) -}}
{{- $args := $server.args | default ($defaults.args | default (index $typeDefaults "args")) -}}
{{- $s3EnvVar := index $typeDefaults "s3EnvVar" -}}

{{/* Optional per-server mTLS client cert (e.g. an NPE cert the upstream API
     requires). When set, the named secret's cert+key are mounted and the
     connector's ROOTS_<TYPE>_CLIENT_CERT_PATH / _CLIENT_KEY_PATH env vars are
     set to the mounted paths — the convention every connector's config reads
     (client_cert_path / client_key_path). Server-cert trust is separate: the
     global CA bundle covers it. Defaults match a kubernetes.io/tls secret. */}}
{{- $clientCert := $server.clientCert | default dict -}}
{{- $clientCertSecret := $clientCert.secretName | default "" -}}
{{- $clientCertMount := $clientCert.mountPath | default "/etc/fangorn/client-cert" -}}
{{- $clientCertCertKey := $clientCert.certKey | default "tls.crt" -}}
{{- $clientCertKeyKey := $clientCert.keyKey | default "tls.key" -}}
{{/* The connector's env-var prefix ("ROOTS_<TYPE>_"), derived once and used for
     every ROOTS_<TYPE>_* var below (Warden URL, Iceberg, client cert) so they
     cannot drift from each other or from the connector's Python env_prefix.
     Precedence: explicit `envPrefix` on the server entry > the authoritative
     typeDefaults s3EnvVar ("ROOTS_<TYPE>_S3_BUCKET" → "ROOTS_<TYPE>_", which is
     the only form that gets multi-word prefixes like ROOTS_SPATIAL_ANALYTICS_
     right) > a "ROOTS_<TYPE>_" fallback for a custom type with neither. Never
     empty, so no cert-prefix guard is needed. */}}
{{- $typeEnvPrefix := $server.envPrefix | default (trimSuffix "S3_BUCKET" $s3EnvVar) | default (printf "ROOTS_%s_" (upper $type | replace "-" "_")) -}}
{{- range $owned := list (printf "%sWARDEN_URL" $typeEnvPrefix) $s3EnvVar "ROOTS_DATA_PREFIX" "ROOTS_CAPABILITIES_DATA_PREFIX" "ROOTS_CAPABILITIES_REAPER_ENABLED" "ROOTS_CAPABILITIES_REAPER_UNHEALTHY_AFTER_MINUTES" "ROOTS_CAPABILITIES_REAPER_UNUSED_AFTER_HOURS" -}}
{{- if hasKey ($server.env | default dict) $owned -}}
{{- fail (printf "roots server %s: env must not set %s, the chart renders it" $name $owned) -}}
{{- end -}}
{{- end -}}

{{/* Merge resources: server > defaults. There is no "empty" fallback by design.
     A resource-less MCP container is BestEffort QoS — Karpenter packs it onto
     whatever node has free capacity (no provision signal), and a single hot pod
     can saturate the node it lands on (review2 cascade, 2026-06-11; see #437).
     Render-time fail forces every server to declare resources at one of:
     server.resources, roots.<type>.defaults.resources, or chart base values.

     Note: chart enforces presence (cpu+memory in both requests and limits).
     The stricter requests==limits invariant is AWS-env policy and lives in
     packages/infrastructure/helm/tests/test_network_policy_and_resources.py
     so local k3s can keep its intentionally-overcommitted single-host packing. */}}
{{- $resources := $server.resources | default ($defaults.resources | default dict) -}}
{{- $req := $resources.requests | default dict -}}
{{- $lim := $resources.limits | default dict -}}
{{- if or (not $req.cpu) (not $req.memory) (not $lim.cpu) (not $lim.memory) -}}
  {{- fail (printf "fangorn.mcpServer: server %q (type=%s) is missing resources.requests.{cpu,memory} and/or resources.limits.{cpu,memory}. Set roots.%s.defaults.resources or per-server resources. Resource-less pods become BestEffort and break Karpenter scheduling. See #437." $name $type $type) -}}
{{- end -}}

{{/* Merge nodeSelector: server > defaults > empty */}}
{{- $nodeSelector := $server.nodeSelector | default ($defaults.nodeSelector | default dict) -}}

{{/* terminationGracePeriodSeconds: server > defaults > 90s. MCP servers make
     long external calls (e.g. OGC WFS paginated GetFeature, up to the 90s
     external-operation budget). The k8s default (30s) + a 5s preStop is too
     short: when Karpenter consolidation drains the node, the pod is SIGKILLed
     mid-request and the in-flight paginated fetch dies → client TimeoutError
     (observed on review2 after #572 made these pods evictable). 90s lets an
     in-flight request finish before the pod exits, so consolidation stays
     enabled without breaking long ops. Mirrors entmoot-worker's 180s pattern. */}}
{{- $terminationGrace := $server.terminationGracePeriodSeconds | default ($defaults.terminationGracePeriodSeconds | default 90) -}}

{{/* Merge podAnnotations: server > defaults > roots.podAnnotationsByType[type] > empty.
     The byType layer lives at chart level so it survives when clusters replace
     `roots.<type>.servers` wholesale (Helm replaces lists, not merges them). */}}
{{- $byTypeAnnotations := dict -}}
{{- with $root.Values.roots.podAnnotationsByType -}}
  {{- $byTypeAnnotations = index . $type | default dict -}}
{{- end -}}
{{- $podAnnotations := $server.podAnnotations | default ($defaults.podAnnotations | default $byTypeAnnotations) -}}

{{/* Hot reload: server > defaults */}}
{{- $hotReload := $server.hotReload | default ($defaults.hotReload | default dict) -}}
{{- $hotReloadEnabled := and $hotReload ($hotReload.enabled | default false) $root.Values.global.hostSourcePath -}}

{{/* Probes: server > defaults > empty. MCP servers expose an unauthenticated
     /health readiness route (heartwood create_platform_app) that returns 503
     until the session manager is running. Without a readiness probe the kubelet
     marks the pod Ready on process-start — before the transport can serve — so
     `helm --wait` returns and traffic routes to a not-yet-warm pod (the CI
     deploy-gate race, review4 2026-07-27). A generous startupProbe budget
     (60 x 5s = 5m) covers slow Python/OTEL/DuckDB starts without a livenessProbe
     (out of scope; readiness is the gap and liveness risks restart loops). */}}
{{- $probes := $server.probes | default ($defaults.probes | default dict) -}}
{{- $startup := $probes.startup | default dict -}}
{{- $readiness := $probes.readiness | default dict -}}

{{/* AWS credentials: server > defaults */}}
{{- $awsCredentials := $server.awsCredentials | default ($defaults.awsCredentials | default dict) -}}

{{/* OpenAPI credentials: server > defaults */}}
{{- $openapiCredentials := $server.openapiCredentials | default ($defaults.openapiCredentials | default dict) -}}

{{/* Build image config for pythonImage helper */}}
{{- $imageConfig := dict "image" (dict "repository" "fangorn-python" "tag" "") -}}
{{- if $server.image -}}
  {{- $imageConfig = dict "image" $server.image -}}
{{- else if $defaults.image -}}
  {{- $imageConfig = dict "image" $defaults.image -}}
{{- end -}}

---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: {{ include "fangorn.fullname" $root }}-{{ $name }}
  labels:
    {{- include "fangorn.labels" $root | nindent 4 }}
    app.kubernetes.io/component: {{ $name }}
spec:
  replicas: {{ $replicaCount }}
  {{- include "fangorn.deployStrategy" $root | nindent 2 }}
  {{- include "fangorn.minReadySeconds" $root | nindent 2 }}
  selector:
    matchLabels:
      {{- include "fangorn.selectorLabels" $root | nindent 6 }}
      app.kubernetes.io/component: {{ $name }}
  template:
    metadata:
      labels:
        {{- include "fangorn.selectorLabels" $root | nindent 8 }}
        app.kubernetes.io/component: {{ $name }}
      {{- with $podAnnotations }}
      annotations:
        {{- toYaml . | nindent 8 }}
      {{- end }}
    spec:
      {{- with include "fangorn.imagePullSecrets" $root }}{{ . | nindent 6 }}{{- end }}
      terminationGracePeriodSeconds: {{ $terminationGrace }}
      {{- if $root.Values.serviceAccount.name }}
      serviceAccountName: {{ $root.Values.serviceAccount.name }}
      {{- end }}
      {{- with $nodeSelector }}
      nodeSelector:
        {{- toYaml . | nindent 8 }}
      {{- end }}
      {{- if gt (int $replicaCount) 1 }}
      topologySpreadConstraints:
        - maxSkew: 1
          topologyKey: kubernetes.io/hostname
          whenUnsatisfiable: DoNotSchedule
          labelSelector:
            matchLabels:
              {{- include "fangorn.selectorLabels" $root | nindent 14 }}
              app.kubernetes.io/component: {{ $name }}
      {{- end }}
      containers:
        - name: {{ $name }}
          image: {{ include "fangorn.pythonImage" (dict "root" $root "config" $imageConfig) }}
          imagePullPolicy: {{ $root.Values.global.imagePullPolicy }}
          command: {{ toYaml $command | nindent 12 }}
          {{- $containerArgs := include "fangorn.containerArgs" (dict "root" $root "name" $name "command" $command "args" $args) }}
          {{- if ne $containerArgs "[]" }}
          args: {{ $containerArgs | nindent 12 }}
          {{- end }}
          ports:
            - name: http
              containerPort: {{ $port }}
              protocol: TCP
          env:
            {{- /* Server-specific environment variables */}}
            {{- range $key, $value := $server.env }}
            - name: {{ $key }}
              value: {{ $value | quote }}
            {{- end }}
            {{- /* OTEL configuration - only if observability is enabled */}}
            {{- if $root.Values.observability.enabled }}
            - name: OTEL_EXPORTER_OTLP_ENDPOINT
              value: {{ $root.Values.observability.otelEndpoint | quote }}
            {{- end }}
            {{- /* Type-specific S3 bucket env var */}}
            - name: {{ $s3EnvVar }}
              value: {{ $root.Values.objectStorage.bucket | quote }}
            {{- /* Where workspace datasets live — one platform-wide value, from
                 components.yaml storage.prefix (passed via -f), the value
                 Xylem writes under (XYLEM_S3_PREFIX). Distinct from
                 each server's own output *_S3_PREFIX. Unset renders nothing,
                 so the code default (heartwood DEFAULT_DATA_PREFIX) applies. */}}
            {{- with ($root.Values.storage | default dict).prefix }}
            - name: ROOTS_DATA_PREFIX
              value: {{ . | quote }}
            {{- end }}
            {{- /* Warden URL — one source for every server (fangorn.wardenUrl) */}}
            - name: {{ $typeEnvPrefix }}WARDEN_URL
              value: {{ include "fangorn.wardenUrl" $root | quote }}
            {{- /* Analytics-specific DuckDB S3 configuration */}}
            {{- if eq $type "analytics" }}
            {{- include "fangorn.duckdbS3Env" (dict "root" $root "prefix" "ROOTS_ANALYTICS_DUCKDB_") | nindent 12 }}
            {{- end }}
            {{- /* ScoreDataset's DuckDB S3 configuration (roots-mlops-training) */}}
            {{- if eq $type "mlops" }}
            {{- include "fangorn.duckdbS3Env" (dict "root" $root "prefix" "ROOTS_MLOPS_DUCKDB_") | nindent 12 }}
            {{- end }}
            {{- /* KServe-specific DuckDB S3 configuration */}}
            {{- if eq $type "kserve" }}
            {{- include "fangorn.duckdbS3Env" (dict "root" $root "prefix" "ROOTS_KSERVE_DUCKDB_") | nindent 12 }}
            {{- end }}
            {{- /* Capabilities-specific database DSN — passwordless plain
                   config under IAM auth, from the credential secret otherwise */}}
            {{- if eq $type "capabilities" }}
            {{- /* The capabilities read boundary — the same storage.prefix as
                 ROOTS_DATA_PREFIX and XYLEM_S3_PREFIX. */}}
            {{- with ($root.Values.storage | default dict).prefix }}
            - name: ROOTS_CAPABILITIES_DATA_PREFIX
              value: {{ . | quote }}
            {{- end }}
            {{- /* The endpoint reaper takes mlops.reaper, as the CronJob does.
                   Only an explicit `enabled: false` turns it off. */}}
            {{- $reaper := (($root.Values.mlops | default dict).reaper | default dict) }}
            - name: ROOTS_CAPABILITIES_REAPER_ENABLED
              value: {{ ne (toString $reaper.enabled) "false" | quote }}
            - name: ROOTS_CAPABILITIES_REAPER_UNHEALTHY_AFTER_MINUTES
              value: {{ $reaper.pendingThresholdMinutes | default 30 | quote }}
            - name: ROOTS_CAPABILITIES_REAPER_UNUSED_AFTER_HOURS
              value: {{ $reaper.healthyTtlHours | default 24 | quote }}
            {{- include "fangorn.postgresDsnEnv" (dict "root" $root "var" "ROOTS_CAPABILITIES_POSTGRES_DSN" "user" "capabilities_user" "secretName" ($root.Values.capabilitiesWorker.database.secretName | default "capabilities-db-credentials")) | nindent 12 }}
            {{- /* IAM database auth (review/integ) — no-op when disabled.
                   skipRegion: awsEnv (below) already sets AWS_DEFAULT_REGION. */}}
            {{- include "fangorn.dbIamAuthEnv" (dict "root" $root "var" "ROOTS_CAPABILITIES_DB_IAM_AUTH" "skipRegion" true) | nindent 12 }}
            {{- end }}
            {{- /* Iceberg storage — global toggle for all Roots MCP servers;
                   passwordless xylem_user DSN + IAM flag under database.iamAuth */}}
            {{- include "fangorn.icebergCatalogEnv" (dict "root" $root "prefix" $typeEnvPrefix) | nindent 12 }}
            {{- /* MLOps-specific images — training uses the full python image,
                 predictor uses the slim GPU-capable predictor image */}}
            {{- if eq $type "mlops" }}
            - name: ROOTS_MLOPS_TRAINING_IMAGE
              value: {{ include "fangorn.pythonImage" (dict "root" $root "config" $imageConfig) | quote }}
            - name: ROOTS_MLOPS_PREDICTOR_IMAGE
              value: {{ include "fangorn.predictorImage" (dict "root" $root "config" $imageConfig) | quote }}
            - name: ROOTS_MLOPS_MLFLOW_TRACKING_URI
              value: {{ include "fangorn.mlflowTrackingUri" $root | quote }}
            {{- end }}
            {{- /* OpenAPI upstream-API credentials (auth_type-dependent) */}}
            {{- if eq $type "openapi" }}
            {{- if and $openapiCredentials ($openapiCredentials.enabled | default false) }}
            - name: ROOTS_OPENAPI_API_KEY
              valueFrom:
                secretKeyRef:
                  name: {{ $openapiCredentials.secretName }}
                  key: OPENAPI_API_KEY
                  optional: true
            - name: ROOTS_OPENAPI_BEARER_TOKEN
              valueFrom:
                secretKeyRef:
                  name: {{ $openapiCredentials.secretName }}
                  key: OPENAPI_BEARER_TOKEN
                  optional: true
            - name: ROOTS_OPENAPI_AUTH_USERNAME
              valueFrom:
                secretKeyRef:
                  name: {{ $openapiCredentials.secretName }}
                  key: OPENAPI_AUTH_USERNAME
                  optional: true
            - name: ROOTS_OPENAPI_AUTH_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: {{ $openapiCredentials.secretName }}
                  key: OPENAPI_AUTH_PASSWORD
                  optional: true
            {{- end }}
            {{- end }}
            {{- /* AWS environment variables */}}
            {{- include "fangorn.awsEnv" (dict "root" $root) | nindent 12 }}
            {{- include "fangorn.scopedReadEnv" (dict "root" $root) | nindent 12 }}
            {{- include "fangorn.awsCredentialsEnv" $awsCredentials | nindent 12 }}
            {{- /* mTLS client cert (NPE) — point the connector at the mounted
                   cert+key. The env-var name follows the connector's own prefix,
                   so any connector whose config declares client_cert_path /
                   client_key_path picks these up with no per-type wiring. */}}
            {{- if $clientCertSecret }}
            - name: {{ $typeEnvPrefix }}CLIENT_CERT_PATH
              value: {{ printf "%s/%s" $clientCertMount $clientCertCertKey | quote }}
            - name: {{ $typeEnvPrefix }}CLIENT_KEY_PATH
              value: {{ printf "%s/%s" $clientCertMount $clientCertKeyKey | quote }}
            {{- end }}
            {{- /* CA bundle for NPE/custom TLS */}}
            {{- include "fangorn.caBundleEnv" $root | nindent 12 }}
            {{- with include "fangorn.releaseEnv" $root }}{{ . | nindent 12 }}{{- end }}
            {{- with include "fangorn.extraEnv" $root }}{{ . | nindent 12 }}{{- end }}
          {{- $hasMounts := or $hotReloadEnabled ($root.Values.global.caBundle).secretName $clientCertSecret $root.Values.global.extraVolumeMounts }}
          {{- if $hasMounts }}
          volumeMounts:
            {{- if $hotReloadEnabled }}
            - name: source-code
              mountPath: /app/src
              subPath: src
              readOnly: true
            - name: source-code
              mountPath: /app/packages
              subPath: packages
              readOnly: true
            {{- end }}
            {{- include "fangorn.caBundleVolumeMount" $root | nindent 12 }}
            {{- if $clientCertSecret }}
            - name: client-cert
              mountPath: {{ $clientCertMount }}
              readOnly: true
            {{- end }}
            {{- with include "fangorn.extraVolumeMounts" $root }}{{ . | nindent 12 }}{{- end }}
          {{- end }}
          startupProbe:
            httpGet:
              path: /health
              port: http
            initialDelaySeconds: {{ $startup.initialDelaySeconds | default 5 }}
            periodSeconds: {{ $startup.periodSeconds | default 5 }}
            timeoutSeconds: {{ $startup.timeoutSeconds | default 5 }}
            failureThreshold: {{ $startup.failureThreshold | default 60 }}
          readinessProbe:
            httpGet:
              path: /health
              port: http
            initialDelaySeconds: {{ $readiness.initialDelaySeconds | default 5 }}
            periodSeconds: {{ $readiness.periodSeconds | default 10 }}
            timeoutSeconds: {{ $readiness.timeoutSeconds | default 5 }}
            failureThreshold: {{ $readiness.failureThreshold | default 3 }}
          {{- include "fangorn.preStopHook" $root | nindent 10 }}
          resources:
            {{- toYaml $resources | nindent 12 }}
      {{- $hasVolumes := or $hotReloadEnabled ($root.Values.global.caBundle).secretName $clientCertSecret $root.Values.global.extraVolumes }}
      {{- if $hasVolumes }}
      volumes:
        {{- if $hotReloadEnabled }}
        - name: source-code
          hostPath:
            path: {{ $root.Values.global.hostSourcePath }}
            type: Directory
        {{- end }}
        {{- include "fangorn.caBundleVolume" $root | nindent 8 }}
        {{- if $clientCertSecret }}
        - name: client-cert
          secret:
            secretName: {{ $clientCertSecret }}
        {{- end }}
        {{- with include "fangorn.extraVolumes" $root }}{{ . | nindent 8 }}{{- end }}
      {{- end }}
---
apiVersion: v1
kind: Service
metadata:
  name: {{ include "fangorn.fullname" $root }}-{{ $name }}
  labels:
    {{- include "fangorn.labels" $root | nindent 4 }}
    app.kubernetes.io/component: {{ $name }}
spec:
  type: ClusterIP
  ports:
    - port: {{ $port }}
      targetPort: http
      protocol: TCP
      name: http
  selector:
    {{- include "fangorn.selectorLabels" $root | nindent 4 }}
    app.kubernetes.io/component: {{ $name }}
{{- end }}

{{/*
CA bundle volume — renders a secret volume when global.caBundle.secretName is set.
Usage: {{ include "fangorn.caBundleVolume" . }}
*/}}
{{- define "fangorn.caBundleVolume" -}}
{{- $ca := .Values.global.caBundle | default dict -}}
{{- if $ca.secretName -}}
- name: ca-bundle
  secret:
    secretName: {{ $ca.secretName }}
    items:
      - key: {{ $ca.key | default "ca.pem" }}
        path: ca.pem
{{- end -}}
{{- end }}

{{/*
CA bundle volumeMount — mounts the CA PEM at global.caBundle.mountPath.
Usage: {{ include "fangorn.caBundleVolumeMount" . }}
*/}}
{{- define "fangorn.caBundleVolumeMount" -}}
{{- $ca := .Values.global.caBundle | default dict -}}
{{- if $ca.secretName -}}
- name: ca-bundle
  mountPath: {{ $ca.mountPath | default "/etc/ssl/certs/npe-ca.pem" }}
  subPath: ca.pem
  readOnly: true
{{- end -}}
{{- end }}

{{/*
CA bundle environment variables — sets SSL_CERT_FILE, REQUESTS_CA_BUNDLE,
AWS_CA_BUNDLE, and NODE_EXTRA_CA_CERTS to the mount path.
Usage: {{ include "fangorn.caBundleEnv" . }}
*/}}
{{- define "fangorn.caBundleEnv" -}}
{{- $ca := .Values.global.caBundle | default dict -}}
{{- if $ca.secretName -}}
- name: SSL_CERT_FILE
  value: {{ $ca.mountPath | default "/etc/ssl/certs/npe-ca.pem" | quote }}
- name: REQUESTS_CA_BUNDLE
  value: {{ $ca.mountPath | default "/etc/ssl/certs/npe-ca.pem" | quote }}
- name: AWS_CA_BUNDLE
  value: {{ $ca.mountPath | default "/etc/ssl/certs/npe-ca.pem" | quote }}
- name: NODE_EXTRA_CA_CERTS
  value: {{ $ca.mountPath | default "/etc/ssl/certs/npe-ca.pem" | quote }}
{{- end -}}
{{- end }}

{{/*
Valkey mode — the validated valkey.mode, the one place every consumer reads it.
  off: Valkey runs outside this chart; consumers use valkey.url (locally the
       fangorn-data chart's ValkeyCluster)
  aws: ElastiCache Serverless at valkey.aws.endpoint
The chart runs no Valkey of its own: `local` (an in-chart StatefulSet) is gone,
and a render that still asks for it fails rather than silently getting none.
*/}}
{{- define "fangorn.valkeyMode" -}}
{{- $mode := .Values.valkey.mode | default "off" -}}
{{- if eq $mode "local" -}}
{{- fail "valkey.mode=local is no longer supported: the fangorn chart runs no Valkey. Locally use valkey.mode=off with valkey.url pointing at the fangorn-data chart's ValkeyCluster (clusters/local/values.yaml); on AWS use valkey.mode=aws." -}}
{{- else if not (has $mode (list "off" "aws")) -}}
{{- fail (printf "valkey.mode must be off or aws; got %q" $mode) -}}
{{- end -}}
{{- $mode -}}
{{- end }}

{{/*
Valkey URL — resolves based on valkey.mode
  off:     uses valkey.url (must be set externally, e.g. the fangorn-data chart)
  aws:     rediss://<elasticache endpoint>:<port>

If valkey.url is set, it always takes precedence regardless of mode.
*/}}
{{- define "fangorn.valkeyUrl" -}}
{{- $mode := include "fangorn.valkeyMode" . -}}
{{- if .Values.valkey.url -}}
{{ .Values.valkey.url }}
{{- else if eq $mode "aws" -}}
rediss://{{ .Values.valkey.aws.endpoint }}:{{ .Values.valkey.aws.port | default 6379 }}
{{- else -}}
redis://{{ include "fangorn.fullname" . }}-valkey:6379
{{- end -}}
{{- end }}

{{/*
In-cluster Warden base URL — the single source for every service's
warden_url. All backends resolve to the same in-cluster Warden Service, so
this is computed from the release fullname + warden.port rather than repeated
per service in values.yaml.
*/}}
{{- define "fangorn.wardenUrl" -}}
http://{{ include "fangorn.fullname" . }}-warden:{{ .Values.warden.port | default 8010 }}
{{- end }}

{{/*
In-cluster MLflow tracking URI — the single source for every MLflow caller
(roots-mlops-training, roots-platform-analytics). MLflow runs in mlops.namespace, so this is the
FQDN of the Service mlflow.yaml renders. For the "fangorn" release it equals
roots-mlops-training' Python default (roots/mlops/config.py).
*/}}
{{- define "fangorn.mlflowTrackingUri" -}}
{{- printf "http://%s-mlflow.%s.svc.cluster.local:%d" (include "fangorn.fullname" .) .Values.mlops.namespace (int .Values.mlops.mlflow.port) -}}
{{- end }}

{{/*
fangorn.uiProviderEnvSource — what ui.yaml's cognito/keycloak block (standalone
server, no envFromSecrets) gives the UI env var "name", as uiEnvSource JSON.
Args: dict { root: $, name: <UI env var> }
*/}}
{{- define "fangorn.uiProviderEnvSource" -}}
{{- $auth := .root.Values.externalAuth -}}
{{- $src := dict -}}
{{- if has $auth.provider (list "cognito" "keycloak") -}}
{{- if eq .name "JWT_SECRET" -}}
{{- $src = dict "secretKeyRef" (dict "name" "fangorn-auth-secrets" "key" "JWT_SECRET") -}}
{{- else if and (eq .name "WARDEN_SERVICE_CLIENT_ID") (eq $auth.provider "cognito") -}}
{{- $src = dict "value" ($auth.cognito.machineClientId | default "" | toString) -}}
{{- else if eq .name "WARDEN_SERVICE_CLIENT_ID" -}}
{{- $src = dict "value" ($auth.keycloak.machineClientId | default "fangorn-api" | toString) -}}
{{- end -}}
{{- end -}}
{{- toJson $src -}}
{{- end -}}

{{/*
fangorn.uiEnvSource — where the UI pod's env var "name" gets its value, as JSON
{"value": ...}, {"secretKeyRef": {"name", "key"}}, or {} (unset): ui.env, then
the provider block, then an envFromSecrets entry (a pod's last duplicate wins);
the hot-reload server reads ui.env only. ui.yaml renders the provider block from
this, and Warden reads the UI's secret, client and test-seed flag through it.
Args: dict { root: $, name: <UI env var> }
*/}}
{{- define "fangorn.uiEnvSource" -}}
{{- $ui := .root.Values.ui -}}
{{- $src := dict -}}
{{- if $ui.enabled -}}
{{- $env := $ui.env | default dict -}}
{{- if hasKey $env .name -}}
{{- $src = dict "value" (index $env .name | default "" | toString) -}}
{{- end -}}
{{- if not (and $ui.hotReload $ui.hotReload.enabled .root.Values.global.hostSourcePath) -}}
{{- if not $ui.envFromSecrets -}}
{{- $provider := include "fangorn.uiProviderEnvSource" . | fromJson -}}
{{- if $provider -}}
{{- $src = $provider -}}
{{- end -}}
{{- end -}}
{{- range $secret := $ui.envFromSecrets -}}
{{- if eq $secret.name $.name -}}
{{- $src = dict "secretKeyRef" (dict "name" $secret.secretName "key" $secret.key) -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- toJson $src -}}
{{- end -}}

{{/*
fangorn.uiEnvEntry — the UI env var "name"'s source (fangorn.uiEnvSource) as an
env entry named "var"; nothing when unset, and an empty value only if
"allowEmpty". Args: dict { root: $, name: <UI env var>, var: <env var>,
allowEmpty: bool }
*/}}
{{- define "fangorn.uiEnvEntry" -}}
{{- $src := include "fangorn.uiEnvSource" . | fromJson -}}
{{- if $src.secretKeyRef }}
- name: {{ .var }}
  valueFrom:
    secretKeyRef:
      name: {{ $src.secretKeyRef.name }}
      key: {{ $src.secretKeyRef.key }}
{{- else if and (hasKey $src "value") (or $src.value .allowEmpty) }}
- name: {{ .var }}
  value: {{ $src.value | quote }}
{{- end }}
{{- end -}}

{{/*
fangorn.uiAuthEnv — the production UI's identity-provider env, from
externalAuth (or ui.envFromSecrets). ui.yaml renders a ui.env entry only for a
name this leaves out, so each name is set once and the chart's value is the one
the container gets.
*/}}
{{- define "fangorn.uiAuthEnv" -}}
{{- if and (eq .Values.externalAuth.provider "cognito") (not .Values.ui.envFromSecrets) }}
{{- $cognito := .Values.externalAuth.cognito }}
- name: NEXT_PUBLIC_COGNITO_CLIENT_ID
  value: {{ $cognito.clientId | quote }}
- name: NEXT_PUBLIC_COGNITO_DOMAIN
  value: {{ $cognito.domain | quote }}
- name: COGNITO_USER_POOL_ID
  value: {{ $cognito.userPoolId | quote }}
- name: COGNITO_REGION
  value: {{ $cognito.region | quote }}
- name: COGNITO_ISSUER
  value: {{ include "fangorn.cognitoIssuer" . | quote }}
{{- /* Shared with Warden through fangorn.uiEnvSource */}}
{{- include "fangorn.uiEnvEntry" (dict "root" . "name" "WARDEN_SERVICE_CLIENT_ID" "var" "WARDEN_SERVICE_CLIENT_ID" "allowEmpty" true) | nindent 0 }}
{{- include "fangorn.uiEnvEntry" (dict "root" . "name" "JWT_SECRET" "var" "JWT_SECRET") | nindent 0 }}
- name: COGNITO_CLIENT_SECRET
  valueFrom:
    secretKeyRef:
      name: fangorn-auth-secrets
      key: COGNITO_CLIENT_SECRET
- name: WARDEN_SERVICE_CLIENT_SECRET
  valueFrom:
    secretKeyRef:
      name: fangorn-auth-secrets
      key: COGNITO_MACHINE_CLIENT_SECRET
{{- end }}
{{- if and (eq .Values.externalAuth.provider "keycloak") (not .Values.ui.envFromSecrets) }}
{{- $keycloak := .Values.externalAuth.keycloak }}
{{- $browserUrl := $keycloak.issuerUrl | default $keycloak.url }}
{{- $serverUrl := $keycloak.internalUrl | default $keycloak.url }}
- name: NEXT_PUBLIC_KEYCLOAK_URL
  value: {{ $browserUrl | quote }}
- name: NEXT_PUBLIC_KEYCLOAK_REALM
  value: {{ $keycloak.realm | quote }}
- name: NEXT_PUBLIC_KEYCLOAK_CLIENT_ID
  value: {{ $keycloak.clientId | quote }}
{{- if or $keycloak.internalUrl (ne $serverUrl $browserUrl) }}
- name: KEYCLOAK_INTERNAL_URL
  value: {{ $serverUrl | quote }}
{{- end }}
{{- /* Shared with Warden through fangorn.uiEnvSource */}}
{{- include "fangorn.uiEnvEntry" (dict "root" . "name" "WARDEN_SERVICE_CLIENT_ID" "var" "WARDEN_SERVICE_CLIENT_ID" "allowEmpty" true) | nindent 0 }}
{{- include "fangorn.uiEnvEntry" (dict "root" . "name" "JWT_SECRET" "var" "JWT_SECRET") | nindent 0 }}
- name: KEYCLOAK_CLIENT_SECRET
  valueFrom:
    secretKeyRef:
      name: fangorn-auth-secrets
      key: KEYCLOAK_CLIENT_SECRET
- name: WARDEN_SERVICE_CLIENT_SECRET
  valueFrom:
    secretKeyRef:
      name: fangorn-auth-secrets
      key: WARDEN_SERVICE_CLIENT_SECRET
{{- end }}
{{- range $secret := .Values.ui.envFromSecrets }}
- name: {{ $secret.name }}
  valueFrom:
    secretKeyRef:
      name: {{ $secret.secretName }}
      key: {{ $secret.key }}
{{- end }}
{{- end -}}

{{/*
fangorn.wardenUiEnv — what Warden takes from the UI, each from the UI's own
source: the better-auth secret that signs session cookies
(WARDEN_SESSION_COOKIE_SECRET), the UI's IdP client as the one identity-store
principal (WARDEN_IDENTITY_STORE_PRINCIPALS: Keycloak names it
service-account-<client>, Cognito by client id; an explicit warden.env value
wins), and whether the UI's E2E test seed is on (WARDEN_TEST_SEED_ENABLED, as
lib/env.ts reads it: ENABLE_TEST_SEED or FANGORN_LOCAL_DEV is "true").
Nothing renders without the UI, so Warden refuses every cookie and caller.
*/}}
{{- define "fangorn.wardenUiEnv" -}}
{{- $root := . -}}
{{- include "fangorn.uiEnvEntry" (dict "root" $root "name" "JWT_SECRET" "var" "WARDEN_SESSION_COOKIE_SECRET") }}
{{- if not (hasKey ($root.Values.warden.env | default dict) "WARDEN_IDENTITY_STORE_PRINCIPALS") }}
{{- $client := include "fangorn.uiEnvSource" (dict "root" $root "name" "WARDEN_SERVICE_CLIENT_ID") | fromJson -}}
{{- $prefix := ternary "service-account-" "" (eq $root.Values.externalAuth.provider "keycloak") -}}
{{- if $client.secretKeyRef }}
- name: FANGORN_UI_SERVICE_CLIENT_ID
  valueFrom:
    secretKeyRef:
      name: {{ $client.secretKeyRef.name }}
      key: {{ $client.secretKeyRef.key }}
- name: WARDEN_IDENTITY_STORE_PRINCIPALS
  value: {{ list (printf "%s$(FANGORN_UI_SERVICE_CLIENT_ID)" $prefix) | toJson | quote }}
{{- else if $client.value }}
- name: WARDEN_IDENTITY_STORE_PRINCIPALS
  value: {{ list (printf "%s%s" $prefix $client.value) | toJson | quote }}
{{- end }}
{{- end }}
{{- $seed := include "fangorn.uiEnvSource" (dict "root" $root "name" "ENABLE_TEST_SEED") | fromJson -}}
{{- $localDev := include "fangorn.uiEnvSource" (dict "root" $root "name" "FANGORN_LOCAL_DEV") | fromJson -}}
{{- if or (eq ($seed.value | default "") "true") (eq ($localDev.value | default "") "true") }}
- name: WARDEN_TEST_SEED_ENABLED
  value: "true"
{{- end }}
{{- end -}}

{{/*
Arguments for a container, with the chart's uvicorn keep-alive appended when the
command runs uvicorn: `uvicorn`, a path to it, or `python -m uvicorn` (see
global.serverKeepAliveSeconds). An args list that sets
--timeout-keep-alive itself is refused, so the value has one source.
Usage: {{ include "fangorn.containerArgs" (dict "root" $ "name" "xylem" "command" $command "args" $args) }}
*/}}
{{- define "fangorn.containerArgs" -}}
{{- $args := .args | default list -}}
{{- $isUvicorn := false -}}
{{- range (.command | default list) -}}
{{- if eq (base (toString .)) "uvicorn" -}}{{- $isUvicorn = true -}}{{- end -}}
{{- end -}}
{{- if $isUvicorn -}}
{{- range $args -}}
{{- if or (eq (toString .) "--timeout-keep-alive") (hasPrefix "--timeout-keep-alive=" (toString .)) -}}
{{- fail (printf "%s: args must not set --timeout-keep-alive; the chart sets it from global.serverKeepAliveSeconds" $.name) -}}
{{- end -}}
{{- end -}}
{{- $keepAlive := required "global.serverKeepAliveSeconds is required" .root.Values.global.serverKeepAliveSeconds -}}
{{- $args = concat $args (list "--timeout-keep-alive" (toString $keepAlive)) -}}
{{- end -}}
{{- toYaml $args -}}
{{- end -}}

{{/*
In-cluster LiteLLM base URL — the OpenAI v1 root of the in-chart LiteLLM proxy.
Single source (release fullname + litellm.port) so entmoot's default base URL
and the proxy's own Service never drift. Emits the OpenAI v1 root; the OpenAI
SDK appends /chat/completions etc.
*/}}
{{- define "fangorn.litellmUrl" -}}
http://{{ include "fangorn.fullname" . }}-litellm:{{ .Values.litellm.port | default 4000 }}/v1
{{- end }}

{{/*
OpenAI-compatible gateway env for entmoot + entmoot-worker.

Emits the ENTMOOT_OPENAI_* env that activates the openai_compatible provider
adapter (see src/entmoot/fangorn/entmoot/infrastructure/llm/openai_compatible.py). The
adapter is inert unless ENTMOOT_OPENAI_BASE_URL is set, so this block emits
nothing at all when neither the in-cluster LiteLLM proxy is enabled nor an
external gateway base URL is configured — a Bedrock-only deploy is unchanged.

Base URL precedence: an explicit entmoot.openaiCompatible.baseUrl (an external
gateway) wins; otherwise, when litellm.enabled, the in-cluster proxy URL is
used. The API key is sourced from a secret (never inlined). Client-cert paths
are emitted only when a cert secret is mounted (see fangorn.openaiCertVolume);
they point at the mount path, matching the volumeMount below.

Usage: {{ include "fangorn.openaiCompatibleEnv" . }}
*/}}
{{- define "fangorn.openaiCompatibleEnv" -}}
{{- $oc := (.Values.entmoot).openaiCompatible | default dict -}}
{{- $litellmOn := (.Values.litellm).enabled -}}
{{- $baseUrl := "" -}}
{{- if $oc.baseUrl -}}
{{- $baseUrl = $oc.baseUrl -}}
{{- else if $litellmOn -}}
{{- $baseUrl = include "fangorn.litellmUrl" . -}}
{{- end -}}
{{- if $baseUrl -}}
- name: ENTMOOT_OPENAI_BASE_URL
  value: {{ $baseUrl | quote }}
{{- if $oc.modelIds }}
- name: ENTMOOT_OPENAI_MODEL_IDS
  value: {{ (join "," $oc.modelIds) | quote }}
{{- end }}
{{- if $oc.maxTokens }}
- name: ENTMOOT_OPENAI_MAX_TOKENS
  value: {{ $oc.maxTokens | quote }}
{{- end }}
{{- if $oc.probeReadTimeout }}
- name: ENTMOOT_OPENAI_PROBE_READ_TIMEOUT
  value: {{ $oc.probeReadTimeout | quote }}
{{- end }}
{{- /* API key from a secret — the adapter holds it as SecretStr and never logs
     it. optional so a purely mTLS/PKI gateway (no bearer key) still renders. */}}
{{- if ($oc.apiKeySecret).name }}
- name: ENTMOOT_OPENAI_API_KEY
  valueFrom:
    secretKeyRef:
      name: {{ $oc.apiKeySecret.name }}
      key: {{ $oc.apiKeySecret.key | default "api-key" }}
      optional: true
{{- end }}
{{- /* PKI client-cert paths — emitted only when a cert secret is mounted. The
     paths are the mount path from fangorn.openaiCertVolumeMount. Only
     cert/key (mTLS identity), no CA path: trusting a private-PKI gateway
     server certificate goes through global.caBundle (see values.yaml), not a
     per-connector CA key — materialize-certs.sh's clientCerts[] manifest
     entry has no CA field to populate one from. */}}
{{- if ($oc.clientCertSecret).name }}
{{- $dir := $oc.clientCertSecret.mountPath | default "/etc/entmoot/openai-certs" }}
- name: ENTMOOT_OPENAI_CLIENT_CERT
  value: {{ printf "%s/%s" $dir ($oc.clientCertSecret.certKey | default "tls.crt") | quote }}
- name: ENTMOOT_OPENAI_CLIENT_KEY
  value: {{ printf "%s/%s" $dir ($oc.clientCertSecret.keyKey | default "tls.key") | quote }}
{{- end }}
{{- end -}}
{{- end }}

{{/*
Whether the OpenAI-compatible PKI client-cert secret is mounted. True only when
entmoot.openaiCompatible.clientCertSecret.name is set. Used to gate the volume /
volumeMount so a gateway with no mTLS (bearer key only) mounts nothing.
Usage: {{ if (include "fangorn.openaiCertEnabled" . | trim) }}
*/}}
{{- define "fangorn.openaiCertEnabled" -}}
{{- $oc := (.Values.entmoot).openaiCompatible | default dict -}}
{{- if ($oc.clientCertSecret).name -}}true{{- end -}}
{{- end }}

{{/*
OpenAI-compatible PKI client-cert volume — the NPE identity the application
presents to the gateway for mutual-TLS. Renders a secret volume only when
entmoot.openaiCompatible.clientCertSecret.name is set.
Usage: {{ include "fangorn.openaiCertVolume" . }}
*/}}
{{- define "fangorn.openaiCertVolume" -}}
{{- $oc := (.Values.entmoot).openaiCompatible | default dict -}}
{{- if ($oc.clientCertSecret).name -}}
- name: openai-client-cert
  secret:
    secretName: {{ $oc.clientCertSecret.name }}
    defaultMode: 0400
{{- end -}}
{{- end }}

{{/*
OpenAI-compatible PKI client-cert volumeMount — mounts the cert secret
read-only at the configured directory (default /etc/entmoot/openai-certs),
matching the ENTMOOT_OPENAI_CLIENT_CERT/KEY paths in
fangorn.openaiCompatibleEnv.
Usage: {{ include "fangorn.openaiCertVolumeMount" . }}
*/}}
{{- define "fangorn.openaiCertVolumeMount" -}}
{{- $oc := (.Values.entmoot).openaiCompatible | default dict -}}
{{- if ($oc.clientCertSecret).name -}}
- name: openai-client-cert
  mountPath: {{ $oc.clientCertSecret.mountPath | default "/etc/entmoot/openai-certs" }}
  readOnly: true
{{- end -}}
{{- end }}
