{{/*
A number as the program reading it expects one. Helm reads a values file's numbers as floats, and a
float of a million or more prints as 1e+06, which no int() takes; whole ones print as integers.
*/}}
{{- define "inference.number" -}}
{{- if and (kindIs "float64" .) (eq . (float64 (int64 .))) -}}
{{- int64 . -}}
{{- else -}}
{{- . -}}
{{- end -}}
{{- end -}}
