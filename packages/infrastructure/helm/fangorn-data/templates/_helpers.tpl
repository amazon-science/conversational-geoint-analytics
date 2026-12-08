{{/*
Expand the name of the chart.
*/}}
{{- define "fangorn-data.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Create a default fully qualified app name.
*/}}
{{- define "fangorn-data.fullname" -}}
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
{{- define "fangorn-data.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Common labels
*/}}
{{- define "fangorn-data.labels" -}}
helm.sh/chart: {{ include "fangorn-data.chart" . }}
{{ include "fangorn-data.selectorLabels" . }}
{{- if .Chart.AppVersion }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
{{- end }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end }}

{{/*
A third-party image: <global.imageRegistry>/<image>:<tag> when the registry
prefix is set, else <registry>/<image>:<tag>.
Usage: {{ include "fangorn-data.thirdPartyImage" (dict "root" . "registry" "docker.io" "image" "valkey/valkey" "tag" "9") }}
*/}}
{{- define "fangorn-data.thirdPartyImage" -}}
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
Selector labels
*/}}
{{- define "fangorn-data.selectorLabels" -}}
app.kubernetes.io/name: {{ include "fangorn-data.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}
