{{/*
Graceful shutdown and pod template helpers.

These helpers coordinate pod lifecycle with Envoy Gateway EDS propagation
to ensure zero-downtime rollouts. They are used by individual service
templates (warden.yaml, xylem.yaml, etc.) and the unified podTemplate.
*/}}

{{/*
fangorn.minReadySeconds — emit minReadySeconds when graceful shutdown is enabled.
Usage: {{ include "fangorn.minReadySeconds" . }}  (. = root context)
*/}}
{{- define "fangorn.minReadySeconds" -}}
{{- $gs := .Values.global.gracefulShutdown | default dict -}}
{{- if ($gs.enabled | default false) }}
minReadySeconds: {{ $gs.minReadySeconds | default 10 }}
{{- end }}
{{- end }}

{{/*
fangorn.preStopHook — emit lifecycle.preStop sleep for graceful deregistration.
Usage: {{ include "fangorn.preStopHook" . | nindent N }}  (. = root context)
*/}}
{{- define "fangorn.preStopHook" -}}
{{- $gs := .Values.global.gracefulShutdown | default dict -}}
{{- if ($gs.enabled | default false) }}
lifecycle:
  preStop:
    exec:
      command: ["sleep", {{ printf "%d" (int ($gs.preStopSleepSeconds | default 5)) | quote }}]
{{- end }}
{{- end }}

{{/*
fangorn.podTemplate — unified pod template for platform services behind Envoy Gateway.

Composes all cross-cutting concerns into a single reusable template:
- Deployment spec: replicas, minReadySeconds, selector, topology spread
- Pod spec: serviceAccount, nodeSelector
- Container: image, ports, probes, lifecycle (preStop), hot reload, CA bundle, OTEL, AWS creds
- Volumes: hot reload source mount, CA bundle
- Service: ClusterIP with http port

Usage:
  {{ include "fangorn.podTemplate" (dict
    "root" .
    "name" "my-service"
    "component" "my-service"
    "config" $config
  ) }}

Required .config fields:
  - image.repository: container image repository
  - port: container port number
  - resources: resource requests/limits

Optional .config fields:
  - replicaCount: override replica count (default: global.replicaCount or 1)
  - command: container command (list)
  - args: container args (list)
  - env: map of extra env vars (key: value)
  - podAnnotations: extra pod annotations
  - nodeSelector: node scheduling constraints
  - hotReload: { enabled: bool }
  - awsCredentials: { enabled: bool, secretName: str }
  - probes.liveness: { path, initialDelaySeconds, periodSeconds, timeoutSeconds, failureThreshold }
  - probes.readiness: { path, initialDelaySeconds, periodSeconds, timeoutSeconds, failureThreshold }
  - probes.startup: { path, initialDelaySeconds, periodSeconds, timeoutSeconds, failureThreshold }
*/}}
{{- define "fangorn.podTemplate" -}}
{{- $root := .root -}}
{{- $name := .name -}}
{{- $component := .component | default .name -}}
{{- $config := .config -}}
{{- $replicaCount := $config.replicaCount | default ($root.Values.global.replicaCount | default 1) -}}

{{/* Probe defaults */}}
{{- $probes := $config.probes | default dict -}}
{{- $livenessPath := ($probes.liveness).path | default "/health" -}}
{{- $readinessPath := ($probes.readiness).path | default "/health" -}}
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: {{ include "fangorn.fullname" $root }}-{{ $name }}
  labels:
    {{- include "fangorn.labels" $root | nindent 4 }}
    app.kubernetes.io/component: {{ $component }}
spec:
  {{- /* When an HPA manages this service (config.autoscaling.enabled), OMIT the
     static replicas field so the two controllers don't fight and thrash the
     count. Otherwise pin it from config as before. */}}
  {{- if not ($config.autoscaling).enabled }}
  replicas: {{ $replicaCount }}
  {{- end }}
  {{- include "fangorn.minReadySeconds" $root | nindent 2 }}
  selector:
    matchLabels:
      {{- include "fangorn.selectorLabels" $root | nindent 6 }}
      app.kubernetes.io/component: {{ $component }}
  template:
    metadata:
      labels:
        {{- include "fangorn.selectorLabels" $root | nindent 8 }}
        app.kubernetes.io/component: {{ $component }}
      {{- with $config.podAnnotations }}
      annotations:
        {{- toYaml . | nindent 8 }}
      {{- end }}
    spec:
      {{- with (include "fangorn.serviceAccountName" $root) }}
      serviceAccountName: {{ . }}
      {{- end }}
      {{- with $config.nodeSelector }}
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
              app.kubernetes.io/component: {{ $component }}
      {{- end }}
      containers:
        - name: {{ $name }}
          image: {{ include "fangorn.pythonImage" (dict "root" $root "config" $config) }}
          imagePullPolicy: {{ $root.Values.global.imagePullPolicy }}
          {{- if $config.command }}
          command: {{ toYaml $config.command | nindent 12 }}
          {{- end }}
          {{- if or $config.args $config.command }}
          args: {{ include "fangorn.containerArgs" (dict "root" $root "name" $name "command" $config.command "args" $config.args) | nindent 12 }}
          {{- end }}
          ports:
            - name: http
              containerPort: {{ $config.port }}
              protocol: TCP
          env:
            - name: LOG_LEVEL
              value: {{ $root.Values.global.logLevel | quote }}
            {{- /* OTEL configuration */}}
            {{- if $root.Values.observability.enabled }}
            - name: OTEL_EXPORTER_OTLP_ENDPOINT
              value: {{ $root.Values.observability.otelEndpoint | quote }}
            {{- end }}
            {{- /* Service-specific env vars */}}
            {{- range $key, $value := $config.env }}
            - name: {{ $key }}
              value: {{ $value | quote }}
            {{- end }}
            {{- include "fangorn.awsCredentialsEnv" $config.awsCredentials | nindent 12 }}
            {{- /* AWS S3 env */}}
            {{- include "fangorn.awsEnv" (dict "root" $root) | nindent 12 }}
            {{- /* CA bundle env */}}
            {{- include "fangorn.caBundleEnv" $root | nindent 12 }}
          {{- $hotReloadEnabled := and $config.hotReload ($config.hotReload.enabled | default false) $root.Values.global.hostSourcePath }}
          {{- $hasMounts := or $hotReloadEnabled ($root.Values.global.caBundle).secretName }}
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
            - name: source-code
              mountPath: /app/pyproject.toml
              subPath: pyproject.toml
              readOnly: true
            {{- end }}
            {{- include "fangorn.caBundleVolumeMount" $root | nindent 12 }}
          {{- end }}
          {{- /* Startup probe (optional) */}}
          {{- if $probes.startup }}
          startupProbe:
            httpGet:
              path: {{ $probes.startup.path | default "/health" }}
              port: http
            initialDelaySeconds: {{ $probes.startup.initialDelaySeconds | default 5 }}
            periodSeconds: {{ $probes.startup.periodSeconds | default 5 }}
            timeoutSeconds: {{ $probes.startup.timeoutSeconds | default 5 }}
            failureThreshold: {{ $probes.startup.failureThreshold | default 60 }}
          {{- end }}
          livenessProbe:
            httpGet:
              path: {{ $livenessPath }}
              port: http
            initialDelaySeconds: {{ ($probes.liveness).initialDelaySeconds | default 30 }}
            periodSeconds: {{ ($probes.liveness).periodSeconds | default 30 }}
            timeoutSeconds: {{ ($probes.liveness).timeoutSeconds | default 5 }}
            failureThreshold: {{ ($probes.liveness).failureThreshold | default 3 }}
          readinessProbe:
            httpGet:
              path: {{ $readinessPath }}
              port: http
            initialDelaySeconds: {{ ($probes.readiness).initialDelaySeconds | default 10 }}
            periodSeconds: {{ ($probes.readiness).periodSeconds | default 10 }}
            timeoutSeconds: {{ ($probes.readiness).timeoutSeconds | default 5 }}
            failureThreshold: {{ ($probes.readiness).failureThreshold | default 3 }}
          {{- include "fangorn.preStopHook" $root | nindent 10 }}
          resources:
            {{- toYaml $config.resources | nindent 12 }}
      {{- $hasVolumes := or $hotReloadEnabled ($root.Values.global.caBundle).secretName }}
      {{- if $hasVolumes }}
      volumes:
        {{- if $hotReloadEnabled }}
        - name: source-code
          hostPath:
            path: {{ $root.Values.global.hostSourcePath }}
            type: Directory
        {{- end }}
        {{- include "fangorn.caBundleVolume" $root | nindent 8 }}
      {{- end }}
---
apiVersion: v1
kind: Service
metadata:
  name: {{ include "fangorn.fullname" $root }}-{{ $name }}
  labels:
    {{- include "fangorn.labels" $root | nindent 4 }}
    app.kubernetes.io/component: {{ $component }}
spec:
  type: ClusterIP
  ports:
    - port: {{ $config.port }}
      targetPort: http
      protocol: TCP
      name: http
  selector:
    {{- include "fangorn.selectorLabels" $root | nindent 4 }}
    app.kubernetes.io/component: {{ $component }}
{{- end }}

{{/*
fangorn.hpa — reusable HorizontalPodAutoscaler for a service.

Renders an HPA only when config.autoscaling.enabled is true. That key is absent
from base values, so this emits nothing by default (local k3s stays fixed-
replica). AWS-env overlays opt services in. When active, the service's
Deployment omits its static replicas field (see fangorn.podTemplate) so the HPA
owns the count without thrash.

Requires a working metrics API (metrics-server, #569) — a CPU-target HPA reads
cpu:<unknown> and never scales without it.

Usage:
  {{ include "fangorn.hpa" (dict "root" . "name" "warden" "component" "warden" "config" .Values.warden) }}

config.autoscaling fields:
  enabled, minReplicas (default 2), maxReplicas (default 6),
  targetCPUUtilizationPercentage (default 70)
*/}}
{{- define "fangorn.hpa" -}}
{{- $root := .root -}}
{{- $name := .name -}}
{{- $component := .component | default .name -}}
{{- $hpa := (.config).autoscaling -}}
{{- if $hpa.enabled }}
---
apiVersion: autoscaling/v2
kind: HorizontalPodAutoscaler
metadata:
  name: {{ include "fangorn.fullname" $root }}-{{ $name }}
  labels:
    {{- include "fangorn.labels" $root | nindent 4 }}
    app.kubernetes.io/component: {{ $component }}
spec:
  scaleTargetRef:
    apiVersion: apps/v1
    kind: Deployment
    name: {{ include "fangorn.fullname" $root }}-{{ $name }}
  minReplicas: {{ $hpa.minReplicas | default 2 }}
  maxReplicas: {{ $hpa.maxReplicas | default 6 }}
  metrics:
    - type: Resource
      resource:
        name: cpu
        target:
          type: Utilization
          averageUtilization: {{ $hpa.targetCPUUtilizationPercentage | default 70 }}
  behavior:
    scaleUp:
      # React fast to a load spike — slow scale-up lets pods throttle/flap
      # before help arrives.
      stabilizationWindowSeconds: 30
      policies:
        - type: Pods
          value: 2
          periodSeconds: 30
    scaleDown:
      # Conservative scale-down so brief lulls don't thrash replicas.
      stabilizationWindowSeconds: 300
      policies:
        - type: Pods
          value: 1
          periodSeconds: 60
{{- end }}
{{- end }}
