{{- define "router.models" -}}
{{- $m := dict -}}
{{- range $id, $release := .Values.models -}}
{{- $_ := set $m $id (printf "%s-pods.%s.svc.cluster.local:8000" $release $.Release.Namespace) -}}
{{- end -}}
{{- $m | toJson -}}
{{- end }}
