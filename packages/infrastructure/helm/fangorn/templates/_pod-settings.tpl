{{/*
The operator's pod settings, read from global.imagePullSecrets / extraVolumes /
extraEnv / extraVolumeMounts and passed through verbatim.

  fangorn.imagePullSecrets   the pod-level `imagePullSecrets:` key, or nothing
  fangorn.extraVolumes       items for the pod's `volumes:` list
  fangorn.extraEnv           items for a container's `env:` list, after the
                             chart's own variables
  fangorn.extraVolumeMounts  items for a container's `volumeMounts:` list

A pod or container with no list of its own opens the key only when the global is
non-empty, so the defaults add nothing to any pod.

Scope and exceptions: docs/deployment/configuration-reference.md, Pod settings
for every workload.

Usage: {{- with include "fangorn.extraEnv" . }}{{ . | nindent 12 }}{{- end }}
*/}}
{{- define "fangorn.imagePullSecrets" -}}
{{- with .Values.global.imagePullSecrets -}}
imagePullSecrets:
{{ toYaml . }}
{{- end -}}
{{- end }}

{{- define "fangorn.extraVolumes" -}}
{{- with .Values.global.extraVolumes -}}
{{ toYaml . }}
{{- end -}}
{{- end }}

{{/*
fangorn.chartEnv — the env names the chart's shared helpers render, each with
the chart value that sets it. global.extraEnv may not name one: the container
would list it twice, and the next helm upgrade would delete it.
*/}}
{{- define "fangorn.chartEnv" -}}
AWS_DEFAULT_REGION: objectStorage.region
AWS_REGION: objectStorage.region
AWS_ENDPOINT_URL_S3: objectStorage.endpoint
AWS_ACCESS_KEY_ID: objectStorage.useAwsCredentialsSecret or a service's awsCredentials
AWS_SECRET_ACCESS_KEY: objectStorage.useAwsCredentialsSecret or a service's awsCredentials
AWS_SESSION_TOKEN: objectStorage.useAwsCredentialsSecret or a service's awsCredentials
SSL_CERT_FILE: global.caBundle
REQUESTS_CA_BUNDLE: global.caBundle
AWS_CA_BUNDLE: global.caBundle
NODE_EXTRA_CA_CERTS: global.caBundle
FANGORN_STORAGE_READER_ROLE_ARN: objectStorage.readerRoleArn
FANGORN_STORAGE_SCOPED_CREDENTIALS: objectStorage.scopedCredentials
FANGORN_CORS_ORIGINS: cors
FANGORN_CORS_ALLOW_ALL: cors.allowAll
FANGORN_RELEASE: global.release
{{- end }}

{{/*
fangorn.releaseEnv — FANGORN_RELEASE, the commit the platform was deployed
from, for the containers that run Fangorn's own images. Renders nothing when
global.release is unset.
*/}}
{{- define "fangorn.releaseEnv" -}}
{{- with .Values.global.release -}}
- name: FANGORN_RELEASE
  value: {{ . | quote }}
{{- end -}}
{{- end }}

{{- define "fangorn.extraEnv" -}}
{{- $chartEnv := include "fangorn.chartEnv" . | fromYaml -}}
{{- range $entry := .Values.global.extraEnv -}}
{{- if hasKey $chartEnv $entry.name -}}
{{- fail (printf "global.extraEnv must not set %s: the chart renders it. Set %s instead." $entry.name (get $chartEnv $entry.name)) -}}
{{- end -}}
{{- end -}}
{{- with .Values.global.extraEnv -}}
{{ toYaml . }}
{{- end -}}
{{- end }}

{{- define "fangorn.extraVolumeMounts" -}}
{{- with .Values.global.extraVolumeMounts -}}
{{ toYaml . }}
{{- end -}}
{{- end }}

{{/*
fangorn.sparkPodTemplate — the global pod settings as a Spark pod template for
one driver or executor. The Spark operator runs with its webhook off, so the
CRD's own env and volume fields would be ignored; Spark applies a pod template
itself. Renders the whole `template:` key, or nothing when no setting is made.
Args: dict { root: $, container: <spark-kubernetes-driver|spark-kubernetes-executor> }
*/}}
{{- define "fangorn.sparkPodTemplate" -}}
{{- $g := .root.Values.global -}}
{{- if or $g.imagePullSecrets $g.extraEnv $g.extraVolumes $g.extraVolumeMounts -}}
template:
  spec:
    {{- with $g.imagePullSecrets }}
    imagePullSecrets:
      {{- toYaml . | nindent 6 }}
    {{- end }}
    {{- with $g.extraVolumes }}
    volumes:
      {{- toYaml . | nindent 6 }}
    {{- end }}
    containers:
      - name: {{ .container }}
        {{- with $g.extraEnv }}
        env:
          {{- toYaml . | nindent 10 }}
        {{- end }}
        {{- with $g.extraVolumeMounts }}
        volumeMounts:
          {{- toYaml . | nindent 10 }}
        {{- end }}
{{- end -}}
{{- end }}
