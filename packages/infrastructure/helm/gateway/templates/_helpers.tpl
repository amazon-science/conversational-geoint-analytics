{{/*
Expand the name of the chart.
*/}}
{{- define "gateway.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Create a default fully qualified app name.
*/}}
{{- define "gateway.fullname" -}}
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
Common labels
*/}}
{{- define "gateway.labels" -}}
helm.sh/chart: {{ include "gateway.name" . }}
app.kubernetes.io/name: {{ include "gateway.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end }}

{{/*
gateway.componentEnabled — single source of truth for MCP server enablement.
Mirrors fangorn.componentEnabled from the fangorn chart; both consume the same
.Values.components map (packages/infrastructure/config/components.yaml).

Args: dict { root: $, name: <server name string> }
Returns: "true" if enabled, empty string otherwise.

NOTE: Keep in sync with fangorn.componentEnabled — the fangorn chart
duplicates this body because Helm has no cross-chart library mechanism.
*/}}
{{- define "gateway.componentEnabled" -}}
{{- $root := .root -}}
{{- $name := .name -}}
{{- if not $name -}}
{{- fail "gateway.componentEnabled: .name is required (server missing `name:` field in roots.<type>.servers[])" -}}
{{- end -}}
{{- $components := $root.Values.components | default dict -}}
{{- if hasKey $components $name -}}
  {{- $entry := index $components $name | default dict -}}
  {{- $connectors := $root.Values.connectors | default dict -}}
  {{- $ext := $connectors.externalDataEnabled -}}
  {{- $isExternal := include "gateway.componentExternal" (dict "root" $root "name" $name) -}}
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
gateway.componentExternal — whether a component reaches a public host: its
.Values.components entry (config/components.yaml) has a truthy `external` tag.
Mirrors fangorn.componentExternal, which also decides whether
register-servers.sh fails or only warns on that server.

Args: dict { root: $, name: <component name string> }
Returns: "true" if tagged external, empty string otherwise.

NOTE: Keep in sync with fangorn.componentExternal — the fangorn chart
duplicates this body because Helm has no cross-chart library mechanism.
*/}}
{{- define "gateway.componentExternal" -}}
{{- $entry := index (.root.Values.components | default dict) .name | default dict -}}
{{- if $entry.external -}}true{{- end -}}
{{- end }}

{{/*
gateway.featureEnabled — deployment-profile gate for heavy subsystems.
Mirrors fangorn.featureEnabled; both read the same .Values.features map
(packages/infrastructure/config/components.yaml). Defaults ON so an env that
names no features is unchanged.

Args: dict { root: $, name: <feature name, e.g. "mlops"> }
Returns: "true" if on, empty string otherwise.

NOTE: Keep in sync with fangorn.featureEnabled.
*/}}
{{- define "gateway.featureEnabled" -}}
{{- $root := .root -}}
{{- $name := .name -}}
{{- if not $name -}}
{{- fail "gateway.featureEnabled: .name is required" -}}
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
gateway.mlopsEnabled — effective MLOps enablement: features.mlops (profile)
AND mlops.enabled (per-env). Returns "true" / "". Mirrors fangorn.mlopsEnabled.
*/}}
{{- define "gateway.mlopsEnabled" -}}
{{- if and (include "gateway.featureEnabled" (dict "root" . "name" "mlops")) .Values.mlops.enabled -}}true{{- end -}}
{{- end }}
