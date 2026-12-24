{{/*
Admission Controller name
*/}}
{{- define "komodorAgent.admissionController.name" -}}
{{- printf "%s-admission-controller" (include "komodorAgent.name" .) | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Admission Controller fullname
*/}}
{{- define "komodorAgent.admissionController.fullname" -}}
{{- printf "%s-admission-controller" (include "komodorAgent.fullname" .) | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Admission Controller container name
*/}}
{{- define "komodorAgent.admissionController.containername" -}}
{{- print "admission-controller" }}
{{- end }}

{{/*
Admission Controller common labels
*/}}
{{- define "komodorAgent.admissionController.labels" -}}
{{ include "komodorAgent.admissionController.selectorLabels" . }}
helm.sh/chart: {{ include "komodorAgent.chart" . }}
{{- if .Chart.AppVersion }}
app.kubernetes.io/version: {{ .Values.components.admissionController.image.tag }}
{{- end }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- with .Values.components.admissionController.labels }}
{{ toYaml . }}
{{- end }}
{{- end }}
{{/*
Admission Controller selector labels
*/}}
{{- define "komodorAgent.admissionController.selectorLabels" -}}
app.kubernetes.io/name: {{ include "komodorAgent.name" . }}
app.kubernetes.io/instance: {{ include "komodor.truncatedReleaseName" . }}
app.kubernetes.io/component: admission-controller
{{- with .Values.components.admissionController.labels }}
{{ toYaml . }}
{{- end }}
{{- end }}
{{/*
Admission Controller service name
*/}}
{{- define "komodorAgent.admissionController.serviceName" -}}
{{- if .Values.capabilities.admissionController.webhookServer.serviceName }}
{{- .Values.capabilities.admissionController.webhookServer.serviceName }}
{{- else }}
{{- include "komodorAgent.admissionController.fullname" . }}
{{- end }}
{{- end }}

{{/*
Admission Controller service port
*/}}
{{- define "komodorAgent.admissionController.servicePort" -}}
{{- .Values.capabilities.admissionController.webhookServer.port | default 8443 }}
{{- end }}

{{- define "komodorAgent.admissionController.healthEndpoint" -}}
{{- printf "https://%s.%s.svc.cluster.local:%v/healthz" (include "komodorAgent.admissionController.serviceName" .) .Release.Namespace (include "komodorAgent.admissionController.servicePort" .) -}}
{{- end }}

{{/*
Admission Controller webhook configuration name
*/}}
{{- define "komodorAgent.admissionController.webhookName" -}}
{{- printf "%s-admission" (include "komodorAgent.fullname" .) }}
{{- end }}

{{/*
Admission Controller PriorityClass Name
*/}}
{{- define "komodorAgent.admissionController.priorityClassName" -}}
{{- printf "%s-%s" (include "komodor.truncatedReleaseName" .) "admission-high-priority" -}}
{{- end }}


{{/*
Certificates for the admission webhook server.

Returns base64 TLS.CRT, TLS.KEY and CA.CRT, in that order, joined with `$` (a template can only return a string).

Source, first match wins:
  1. staticTlsCertData, when all three fields are set.
  2. The existing <serviceName>-tls Secret, when reuseGeneratedTlsSecret is true. `lookup` needs a cluster, so this
     never matches under `helm template` (which is how Argo CD renders the chart).
  3. A newly generated CA and certificate.

The result is kept on the root context, so every include in one render gets the same certificate. Without that, the
Deployment's checksum/certs-webhook annotation hashes a different generated certificate than the one in the Secret.
Do not keep it under .Values: templates/configmap.yaml writes all of .Values to a ConfigMap.
*/}}

{{- define "komodorAgent.admissionController.generatedSelfSignedCerts" -}}
    {{- if not (hasKey . "admissionControllerCerts") -}}
        {{- $webhookServer := .Values.capabilities.admissionController.webhookServer -}}
        {{- $serviceName := include "komodorAgent.admissionController.serviceName" . -}}

        {{- $static := default dict $webhookServer.staticTlsCertData -}}
        {{- $existing := dict -}}
        {{- if $webhookServer.reuseGeneratedTlsSecret -}}
            {{- $existing = default dict (lookup "v1" "Secret" .Release.Namespace (printf "%s-tls" $serviceName)).data -}}
        {{- end -}}

        {{- $certs := "" -}}
        {{- if and $static.tlsCert $static.tlsKey $static.caCert -}}
            {{- $certs = printf "%s$%s$%s" $static.tlsCert $static.tlsKey $static.caCert -}}
        {{- else if and (get $existing "tls.crt") (get $existing "tls.key") (get $existing "ca.crt") -}}
            {{- $certs = printf "%s$%s$%s" (get $existing "tls.crt") (get $existing "tls.key") (get $existing "ca.crt") -}}
        {{- else -}}
            {{- $ca := genCA (print "*." .Release.Namespace ".svc") 3650 -}}
            {{- $cn := print $serviceName "." .Release.Namespace ".svc" -}}
            {{- $san := list $cn (print $cn ".cluster.local") -}}
            {{- $cert := genSignedCert $cn nil $san 3650 $ca -}}
            {{- $certs = printf "%s$%s$%s" ($cert.Cert | b64enc) ($cert.Key | b64enc) ($ca.Cert | b64enc) -}}
        {{- end -}}
        {{- $_ := set . "admissionControllerCerts" $certs -}}
    {{- end -}}
    {{- .admissionControllerCerts -}}
{{- end -}}
