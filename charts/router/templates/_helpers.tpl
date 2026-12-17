{{- define "router.models" -}}
{{- $m := dict -}}
{{- range $id, $release := .Values.models -}}
{{- $_ := set $m $id (printf "%s-pods.%s.svc.cluster.local:8000" $release $.Release.Namespace) -}}
{{- end -}}
{{- $m | toJson -}}
{{- end }}

{{- define "router.canaries" -}}
{{- $m := dict -}}
{{- range $id, $c := .Values.canaries -}}
{{- if not (hasKey $.Values.models $id) }}{{ fail (printf "canaries의 %s가 models에 없음" $id) }}{{ end -}}
{{- $_ := set $m $id (dict "addr" (printf "%s-pods.%s.svc.cluster.local:8000" $c.release $.Release.Namespace) "weight" $c.weight) -}}
{{- end -}}
{{- $m | toJson -}}
{{- end }}
