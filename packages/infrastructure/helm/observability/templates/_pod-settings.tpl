{{/*
The operator's pod settings for every pod this chart renders, read from
global.imagePullSecrets / extraVolumes / extraEnv / extraVolumeMounts and passed
through verbatim, the same four keys and rules as the fangorn chart's
_pod-settings.tpl. Empty adds nothing. Scope and exceptions:
docs/deployment/configuration-reference.md, Pod settings for every workload.
*/}}
{{- define "observability.imagePullSecrets" -}}
{{- with .Values.global.imagePullSecrets -}}
imagePullSecrets:
{{ toYaml . }}
{{- end -}}
{{- end }}

{{- define "observability.extraVolumes" -}}
{{- with .Values.global.extraVolumes -}}
{{ toYaml . }}
{{- end -}}
{{- end }}

{{- define "observability.extraEnv" -}}
{{- with .Values.global.extraEnv -}}
{{ toYaml . }}
{{- end -}}
{{- end }}

{{- define "observability.extraVolumeMounts" -}}
{{- with .Values.global.extraVolumeMounts -}}
{{ toYaml . }}
{{- end -}}
{{- end }}
