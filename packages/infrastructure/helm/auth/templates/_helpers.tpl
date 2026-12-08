{{/*
Expand the name of the chart.
*/}}
{{- define "auth.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Create a default fully qualified app name.
*/}}
{{- define "auth.fullname" -}}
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
{{- define "auth.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Common labels
*/}}
{{- define "auth.labels" -}}
helm.sh/chart: {{ include "auth.chart" . }}
{{ include "auth.selectorLabels" . }}
{{- if .Chart.AppVersion }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
{{- end }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end }}

{{/*
Selector labels
*/}}
{{- define "auth.selectorLabels" -}}
app.kubernetes.io/name: {{ include "auth.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}

{{/*
Resolve a third-party image with optional registry override.
When global.imageRegistry is set (air-gapped/ECR), it replaces the source registry.
When empty, the source registry is used (or omitted for Docker Hub images).
Usage: {{ include "auth.thirdPartyImage" (dict "root" . "registry" "quay.io" "image" "keycloak/keycloak" "tag" "26.0") }}
*/}}
{{- define "auth.thirdPartyImage" -}}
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
The Keycloak CR's name. The operator labels its pods
app.kubernetes.io/instance=<this>, which the alias Service selects on, and the
KeycloakRealmImport names it in keycloakCRName.
*/}}
{{- define "auth.keycloakName" -}}
{{- printf "%s-keycloak" (include "auth.fullname" .) | trunc 63 | trimSuffix "-" }}
{{- end }}
