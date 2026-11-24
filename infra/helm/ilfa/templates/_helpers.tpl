{{- define "ilfa.appEnv" -}}
env:
  - {name: REDIS_URL, value: "redis://redis:6379/0"}
  - {name: ILFA_S3_ENDPOINT_URL, value: "http://s3:8333"}
  - {name: ILFA_IMPORT_BUCKET, value: ilfa-imports}
  - {name: AWS_DEFAULT_REGION, value: us-east-1}
{{- range .keys }}
  - name: {{ . }}
    valueFrom:
      secretKeyRef:
        name: {{ $.root.Values.existingSecret }}
        key: {{ . }}
{{- end }}
{{- end }}
{{- define "ilfa.probes" -}}
livenessProbe:
  httpGet: {path: /health/live, port: {{ . }}}
  timeoutSeconds: 5
readinessProbe:
  httpGet: {path: /health/ready, port: {{ . }}}
  timeoutSeconds: 5
  periodSeconds: 5
{{- end }}
{{- define "ilfa.pod" -}}
automountServiceAccountToken: false
{{- with .Values.imagePullSecrets }}
imagePullSecrets: {{ toJson . }}
{{- end }}
{{- end }}
