{{- define "gpu-platform.labels" -}}
app.kubernetes.io/name: gpu-platform
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
{{- end -}}
{{- define "gpu-platform.selector" -}}
app.kubernetes.io/name: gpu-platform
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}
