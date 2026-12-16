{{/*
Copyright (c) 2026 Guy's and St Thomas' NHS Foundation Trust & King's College London
Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at
    http://www.apache.org/licenses/LICENSE-2.0
Unless required by applicable law or agreed to in writing, software
distributed under the License is distributed on an "AS IS" BASIS,
WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
See the License for the specific language governing permissions and
limitations under the License.
*/}}

{{/*
The image tag a FLIP-built service runs (FLIP#1204): the image's `pin` when set, else the
site-wide release pin `global.image.tag`, else the service's own `image.tag`. Every FLIP
image line goes through this so `make upgrade-trust-k8s TAG=vX.Y.Z` moves the whole site at
once — a template reading `.Values.<svc>.image.tag` directly would keep that one service on
the old release with no error (tests/test_chart_template_invariants.py guards the calls,
tests/templates/test_helpers.py the rendered precedence).
The optional `pin` is the Kubernetes twin of the compose files' OMOP_DB_TAG / ORTHANC_TAG /
XNAT_TAG / FL_TAG opt-outs (`omopDb.image.pin`, `orthanc.image.pin`, `xnat.image.pin`,
`flClient.image.pin`): those images' CI builds are path-filtered, so a sha- tag of a commit
that never touched them has no such image, and the pin keeps that one image where it is
while the rest of the site moves. Release tags build every image, so a release upgrade
never needs one.
Usage: {{ include "flip-trust.imageTag" (dict "global" .Values.global.image.tag "own" .Values.trustApi.image.tag) }}
       {{ include "flip-trust.imageTag" (dict "pin" .Values.omopDb.image.pin "global" .Values.global.image.tag "own" .Values.omopDb.image.tag) }}
*/}}
{{- define "flip-trust.imageTag" -}}
{{- .pin | default .global | default .own }}
{{- end }}

{{/*
The sample-data partition the seed loads: trustData.seed.sourceTrust, else the FL slot (trustNumber)
wrapped round the dataset's partitions, so slots 1 and 2 keep partitions 1 and 2 and slot 3 gets 1
(FLIP#2234). The slot pool is larger than the dataset, and an unwrapped slot 3 failed the release.
*/}}
{{- define "flip-trust.seedSourceTrust" -}}
{{- $n := max 1 (int .Values.trustData.seed.numTrusts) -}}
{{- default (add1 (mod (sub (max 1 (int .Values.trustNumber)) 1) $n)) .Values.trustData.seed.sourceTrust -}}
{{- end -}}

{{/*
The FLIP git ref the trust-seed hook fetches its tools from (FLIP#2118): trustData.seed.sourceRef
when set, else the ref of the tag trust-api runs, so the tools are the ones that release shipped
with its hook image and schema. A release tag (the shape of site_upgrade.py's _RELEASE_TAG /
_SHA_TAG) names its own git tag, sha-<sha> its commit, and a branch-built tag its branch. Any other
tag, a local :dev build for one, is not mapped, so the render fails rather than guess.
*/}}
{{- define "flip-trust.seedSourceRef" -}}
{{- $tag := include "flip-trust.imageTag" (dict "global" .Values.global.image.tag "own" .Values.trustApi.image.tag) -}}
{{- $branch := dict "prod" "main" "main" "main" "stag" "develop" "develop" "develop" -}}
{{- if .Values.trustData.seed.sourceRef -}}{{ .Values.trustData.seed.sourceRef }}
{{- else if regexMatch "^v[0-9]+\\.[0-9]+\\.[0-9]+([-.][0-9A-Za-z.-]+)?$" $tag -}}{{ $tag }}
{{- else if regexMatch "^sha-[0-9a-f]{7}$" $tag -}}{{ trimPrefix "sha-" $tag }}
{{- else if hasKey $branch $tag -}}{{ get $branch $tag }}
{{- else -}}{{ fail (printf "trustData.seed.sourceRef is required: the image tag %q names no FLIP git ref to fetch the seed tools from" $tag) }}
{{- end -}}
{{- end }}

{{/*
Expand the name of the chart.
*/}}
{{- define "flip-trust.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Create a default fully qualified app name.
We truncate at 63 chars because some Kubernetes name fields are limited to this (by the DNS naming spec).
If release name contains chart name it will be used as a full name.
*/}}
{{- define "flip-trust.fullname" -}}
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
{{- define "flip-trust.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Labels for a StatefulSet's volumeClaimTemplates. Kubernetes never lets that field change, so they must not
carry the chart's version: they stay what every StatefulSet installed before the chart was versioned (FLIP#1752)
was created with, chart 0.1.0 and app 1.0, or every upgrade to a new release is refused.
*/}}
{{- define "flip-trust.claimTemplateLabels" -}}
helm.sh/chart: flip-trust-0.1.0
{{ include "flip-trust.selectorLabels" . }}
app.kubernetes.io/version: "1.0"
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end }}

{{/*
Labels for a Role or RoleBinding. No chart or app version: Kubernetes lets a Role be written only by someone
holding every rule in it (a RoleBinding, its Role's rules), so a version label would make every upgrade rewrite
them, and the upgrade agent, which holds few of those rules, could not upgrade at all (FLIP#2185).
*/}}
{{- define "flip-trust.rbacLabels" -}}
{{ include "flip-trust.selectorLabels" . }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end }}

{{/*
Common labels
*/}}
{{- define "flip-trust.labels" -}}
helm.sh/chart: {{ include "flip-trust.chart" . }}
{{ include "flip-trust.selectorLabels" . }}
{{- if .Chart.AppVersion }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
{{- end }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end }}

{{/*
Selector labels
*/}}
{{- define "flip-trust.selectorLabels" -}}
app.kubernetes.io/name: {{ include "flip-trust.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}

{{/*
Image pull secrets helper
*/}}
{{- define "flip-trust.imagePullSecrets" -}}
{{- range .Values.imagePullSecrets }}
- name: {{ .name }}
{{- end }}
{{- end }}

{{/*
Namespace name
*/}}
{{- define "flip-trust.namespace" -}}
{{- if .Values.namespace.name }}
{{- .Values.namespace.name }}
{{- else }}
{{- .Release.Namespace }}
{{- end }}
{{- end }}

{{/*
What seed_trust.sh reads besides its stores' addresses, shared by the trust-seed and omop-prepare Jobs.
*/}}
{{- define "flip-trust.seedDataEnv" -}}
- name: TRUST_DATA_VERSION
  value: {{ required "trustData.version is required — the trust-data tag every artefact is fetched at" .Values.trustData.version | quote }}
- name: HF_TRUST_DATA_REPO
  value: {{ .Values.trustData.hfRepo | quote }}
- name: FLIP_REF
  value: {{ include "flip-trust.seedSourceRef" . | quote }}
- name: PROJECTS
  value: {{ .Values.trustData.seed.projects | quote }}
- name: SOURCE_TRUST
  value: {{ include "flip-trust.seedSourceTrust" . | quote }}
{{- if not .Values.trustData.seed.sourceTrust }}
- name: FL_SLOT
  value: {{ .Values.trustNumber | quote }}
{{- end }}
- name: NUM_TRUSTS
  value: {{ .Values.trustData.seed.numTrusts | quote }}
- name: VOCAB_DICOM_BUNDLE
  value: {{ .Values.trustData.seed.dicomVocabBundle | quote }}
- name: FORCE_DICOM_VOCAB
  value: {{ ternary "1" "" .Values.trustData.seed.forceDicomVocab | quote }}
- name: RESEED
  value: {{ .Values.trustData.seed.reseed | quote }}
- name: WORK_DIR
  value: /work
{{- end }}

{{/*
The seed container's image, and its command: seed_trust.sh, fetched at the same ref as the loaders it runs.
*/}}
{{- define "flip-trust.seedImage" -}}
{{- with .Values.trustData.seed.image -}}
{{ .repository }}{{ if .digest }}@{{ .digest }}{{ else }}:{{ .tag }}{{ end }}
{{- end -}}
{{- end }}
{{- define "flip-trust.seedCommand" -}}
- /bin/bash
- -c
- |
  set -euo pipefail
  # One seeding procedure for every deployment shape — trust/seed_trust.sh in the
  # repository, fetched at the same ref the loaders come from. Everything it needs
  # is in the environment below.
  mkdir -p /work
  python3 -c 'import sys, urllib.request; urllib.request.urlretrieve(sys.argv[1], sys.argv[2])' \
    "https://raw.githubusercontent.com/londonaicentre/FLIP/${FLIP_REF}/trust/seed_trust.sh" /work/seed_trust.sh
  exec bash /work/seed_trust.sh
{{- end }}

{{/*
OMOP database connection environment, shared by the vocab-load and trust-seed Jobs. Both
talk to the same database with the same credentials — keeping one definition means a
rename here cannot leave one Job reading a different database than the other writes to.
*/}}
{{- define "flip-trust.omopVocabDbEnv" -}}
- name: OMOP_DB_HOST
  value: "omop-db"
- name: OMOP_DB_PORT
  value: "5432"
- name: OMOP_POSTGRES_USER
  value: {{ .Values.omopDb.credentials.user | quote }}
- name: OMOP_POSTGRES_DB
  value: {{ .Values.dataAccessApi.env.OMOP_POSTGRES_DB | quote }}
- name: OMOP_POSTGRES_PASSWORD
  valueFrom:
    secretKeyRef:
      name: {{ if .Values.secrets.create }}{{ include "flip-trust.fullname" . }}-secrets{{ else }}{{ .Values.secrets.existingName }}{{ end }}
      key: omop-postgres-password
{{- end }}

{{/*
FL client image name based on backend selection
*/}}
{{- define "flip-trust.flClientImage" -}}
{{- $registry := .Values.flClient.image.repository }}
{{- $tag := include "flip-trust.imageTag" (dict "pin" .Values.flClient.image.pin "global" .Values.global.image.tag "own" .Values.flClient.image.tag) }}
{{- if eq .Values.flBackend "nvflare" }}
{{- printf "%s/flare-fl-client:%s" $registry $tag }}
{{- else }}
{{- printf "%s/flower-supernode:%s" $registry $tag }}
{{- end }}
{{- end }}

{{/*
Refuse a real-PACS install whose DICOM receiver has no route from outside the cluster.

Retrieval is two connections in opposite directions: XNAT dials the PACS to C-FIND and C-MOVE, then
the PACS opens a *new* association back to XNAT to C-STORE the studies. templates/xnat-web.yaml
publishes the receiver beyond the cluster only when dicomService.type is NodePort AND dicomNodePort
is set — on ClusterIP both blocks silently no-op, so the render succeeds and produces the failure
this chart calls the hardest to diagnose: queries succeed, retrievals silently time out with nothing
logged on either side.

This lives here, and is included from xnat-web.yaml, rather than in network-policy.yaml where it
started: it is a statement about the Service's exposure, not about NetworkPolicy. Inside that file
it inherited `if .Values.networkPolicies.enabled`, so an install that turns policies off — supported,
and the right call on a CNI that does not enforce them — rendered cleanly on ClusterIP with no path
a PACS packet could take, which is precisely the case the guard exists to stop.

Refuses ClusterIP specifically rather than demanding NodePort, because a LoadBalancer service
(MetalLB and friends) is an equally valid way to make the receiver reachable and must not be
rejected.

Both halves of that conjunction are checked, not just the Service type. NodePort with
`dicomNodePort` left at its empty default renders clean while breaking the same leg twice over:
Kubernetes allocates a random NodePort, so the port the PACS was told to dial is not the one that
reaches the pod, and the `nodePort:` pin is gated on the same pair (the `dicomNodePort` + NodePort
conjunction in xnat-web.yaml's xnat-web-dicom Service), so the PACS is given a destination port
nothing is listening on. `externalTrafficPolicy: Local` does render — it is gated on the type alone
— but with a random node port no packet reaches it. That is the same queries-succeed /
retrievals-time-out failure, reached through the one combination the other refusals leave open.

The web console's own Service is held at ClusterIP by flip-trust.validateWebExposure, on every install:
browsers reach it through web-proxy (FLIP#2549).

The wide-open-CIDR check at the end of this partial is a tripwire, not a CIDR validator: Go
templates cannot evaluate a CIDR, so it compares each entry against the exact literal 0.0.0.0/0
(whitespace trimmed) and nothing else. 0.0.0.0/1, ::/0 and any other prefix that still reaches the
PACS pass it. It is here because the one live install this was found on used that literal, and
catching the honest form of the mistake is worth more than claiming a completeness it does not
have — the fail message says as much, so an operator reading it is not misled into thinking the
chart has validated their CIDR. The rule that forbids a wide scope is NETWORK-POLICY.md's, and it
binds whether or not this check can see it.
*/}}
{{- define "flip-trust.validatePacsReachable" -}}
{{- if and .Values.xnat.enabled .Values.xnat.web.enabled (ne .Values.pacs.host "orthanc") }}
{{- if eq .Values.xnat.web.dicomService.type "ClusterIP" }}
{{- fail (printf "pacs.host is %s but xnat.web.dicomService.type is ClusterIP, so the DICOM receiver is unreachable from outside the cluster and the C-STORE return leg the PACS opens after C-MOVE can never arrive. Set xnat.web.dicomService.type: NodePort plus xnat.web.dicomNodePort (equal to xnat.web.dicomPort), or set it to LoadBalancer." .Values.pacs.host) }}
{{- end }}
{{- if and (eq .Values.xnat.web.dicomService.type "NodePort") (not .Values.xnat.web.dicomNodePort) }}
{{- fail (printf "pacs.host is %s and xnat.web.dicomService.type is NodePort, but xnat.web.dicomNodePort is unset, so the receiver's node port is allocated at random. The PACS cannot be given a stable destination port — it is told to dial xnat.web.dicomPort while the node answers on whatever Kubernetes picked, so queries succeed and retrievals silently time out. Set xnat.web.dicomNodePort (equal to xnat.web.dicomPort, %v), widening the API server's --service-node-port-range if needed." .Values.pacs.host (.Values.xnat.web.dicomPort | default 8104)) }}
{{- end }}
{{- if and (ne .Values.xnat.web.dicomService.type "ClusterIP") .Values.networkPolicies.enabled }}
{{- $wideOpen := false }}
{{- range .Values.networkPolicies.allowedIngressCIDRsWithPorts }}
{{- range .cidrs | default list }}
{{- if eq (trim .) "0.0.0.0/0" }}
{{- $wideOpen = true }}
{{- end }}
{{- end }}
{{- end }}
{{- if $wideOpen }}
{{- fail (printf "pacs.host is %s and networkPolicies.allowedIngressCIDRsWithPorts contains 0.0.0.0/0 for the DICOM port — that opens it to the entire internet rather than the PACS itself, which NETWORK-POLICY.md explicitly says never to do. Scope the CIDR to the PACS's actual source address. (This check matches the literal 0.0.0.0/0 only, whitespace aside: Helm cannot evaluate a CIDR, so 0.0.0.0/1, ::/0 and any other prefix that still reaches the PACS are not caught here — the rule against a wide scope is what forbids them, not this check.)" .Values.pacs.host) }}
{{- end }}
{{- end }}
{{- end }}
{{- end }}

{{/*
"true" while imaging-api and fl-client share a ReadWriteOnce sharedImagesPvc, which binds it to one
node: the two pods must then land together (flip-trust.sharedImagesAffinity) and restart Recreate.
Empty when the volume is off or RWX, where nothing ties them to one node.
*/}}
{{- define "flip-trust.sharedImagesOneNode" -}}
{{- if and .Values.sharedImagesPvc.enabled (eq .Values.sharedImagesPvc.accessMode "ReadWriteOnce") }}true{{ end }}
{{- end }}

{{/*
A pod's affinity: the operator's own (dict "affinity" <.Values.x.affinity> "root" $), plus, under
flip-trust.sharedImagesOneNode, a required podAffinity to the flip/shared-images label. Both pods
carry it, so whichever restarts follows the one still running; at install the first matches itself.
*/}}
{{- define "flip-trust.sharedImagesAffinity" -}}
{{- $affinity := deepCopy (.affinity | default dict) }}
{{- if include "flip-trust.sharedImagesOneNode" .root }}
{{- $podAffinity := get $affinity "podAffinity" | default dict }}
{{- $required := get $podAffinity "requiredDuringSchedulingIgnoredDuringExecution" | default list }}
{{- $term := dict "labelSelector" (dict "matchLabels" (dict "flip/shared-images" "true")) "topologyKey" "kubernetes.io/hostname" }}
{{- $_ := set $podAffinity "requiredDuringSchedulingIgnoredDuringExecution" (append $required $term) }}
{{- $_ := set $affinity "podAffinity" $podAffinity }}
{{- end }}
{{- with $affinity }}{{ toYaml . }}{{ end }}
{{- end }}

{{/*
How the trust runs an FL job, reported by trust-api in its heartbeat (FLIP#1739):
"pods" when NVFLARE starts each job in its own pod, "process" otherwise.
*/}}
{{- define "flip-trust.flClientJobMode" -}}
{{- if and (eq .Values.flBackend "nvflare") .Values.flClient.nvflare.jobPods.enabled }}pods{{ else }}process{{ end }}
{{- end }}

{{/*
Where the trust's OMOP lives: "postgres" or "snowflake" (dataAccessApi.omop.backend).
*/}}
{{- define "flip-trust.omopBackend" -}}
{{- .Values.dataAccessApi.omop.backend | default "postgres" -}}
{{- end }}

{{/*
The Secret holding the Snowflake service user's private key: the one `make snowflake-key-secret` writes,
unless the site names its own.
*/}}
{{- define "flip-trust.snowflakeKeySecret" -}}
{{- .Values.dataAccessApi.omop.snowflake.keySecretName | default (printf "%s-snowflake-key" (include "flip-trust.fullname" .)) -}}
{{- end }}

{{/*
The same for its programmatic access token: the one `make snowflake-pat-secret` writes, unless the site names its own.
*/}}
{{- define "flip-trust.snowflakePatSecret" -}}
{{- .Values.dataAccessApi.omop.snowflake.patSecretName | default (printf "%s-snowflake-pat" (include "flip-trust.fullname" .)) -}}
{{- end }}

{{/*
"true" when OMOP is a PostgreSQL database outside the release (omopDb.external). Empty otherwise.
*/}}
{{- define "flip-trust.omopExternal" -}}
{{- if and (not .Values.omopDb.enabled) (ne (include "flip-trust.omopBackend" .) "snowflake") -}}true{{- end -}}
{{- end }}

{{/*
"true" when the release runs its own omop-db: omopDb.enabled, and OMOP is not in Snowflake. Empty
otherwise, so it reads as a condition.
*/}}
{{- define "flip-trust.omopDbPod" -}}
{{- if and .Values.omopDb.enabled (ne (include "flip-trust.omopBackend" .) "snowflake") -}}true{{- end -}}
{{- end }}

{{/*
The NVFLARE site privacy policy (FLIP#851): fl-client-init renders it and the fl-client checks that render
at start (FLIP#1570). In the pod template rather than only the ConfigMap, so a Helm value change rolls the
Deployment.
*/}}
{{- define "flip-trust.flSitePrivacyEnv" -}}
- name: FL_SITE_PRIVACY_POLICY
  value: {{ .Values.flClient.nvflare.sitePrivacy.policy | quote }}
- name: FL_SITE_PRIVACY_PERCENTILE
  value: {{ .Values.flClient.nvflare.sitePrivacy.percentile | quote }}
- name: FL_SITE_PRIVACY_GAMMA
  value: {{ .Values.flClient.nvflare.sitePrivacy.gamma | quote }}
{{- end }}

{{/*
The Flower fl-client's liveness and readiness command (#2162): succeeds while supernode-loop.sh has touched
flClient.flower.heartbeatFile within flClient.flower.heartbeatMaxAgeSeconds; a missing file fails it.
*/}}
{{- define "flip-trust.flowerHeartbeatProbe" -}}
- python
- -I
- -S
- -c
- "import os, sys, time; sys.exit(time.time() - os.stat(sys.argv[1]).st_mtime > float(sys.argv[2]))"
- {{ .Values.flClient.flower.heartbeatFile | quote }}
- {{ .Values.flClient.flower.heartbeatMaxAgeSeconds | quote }}
{{- end }}

{{/*
A hash of the XNAT credentials in the trust Secret, on the pods that read them once, at start, so that
they restart when one changes: xnat-init sets the service password from the Secret on every deploy
(FLIP#1569), and imaging-api, MONAI Label and xnat-web (whose copy the status and self-test probes and a
hand-run of configure-xnat.sh sign in with) must then hold the new one. A Secret applied outside the
release (AUTO_UPGRADE) is not in the chart's values and the upgrade agent may not read it, so the
deploy passes its hash as secrets.xnatCredentialsChecksum.
*/}}
{{- define "flip-trust.xnatCredentialsChecksum" -}}
{{- if .Values.secrets.create -}}
{{- $d := .Values.secrets.data -}}
{{- list (index $d "xnat-admin-password") (index $d "xnat-service-user") (index $d "xnat-service-password") | toJson | sha256sum -}}
{{- else -}}
{{- .Values.secrets.xnatCredentialsChecksum -}}
{{- end -}}
{{- end }}

{{/*
web-proxy's listeners, one per trust web UI that this install runs (FLIP#2549), as a JSON list of
{name, port, upstream}. The port is the listener's own in the image (trust/xnat/nginx/40-web-proxy-listeners.sh).
Orthanc's only when the chart runs it: an external PACS's UI is the site's.
*/}}
{{- define "flip-trust.webProxyListeners" -}}
{{- $listeners := list }}
{{- if and .Values.xnat.enabled .Values.xnat.web.enabled }}
{{- $listeners = append $listeners (dict "name" "xnat" "port" 8443 "upstream" (printf "xnat-web:%v" .Values.xnat.web.service.port)) }}
{{- end }}
{{- if .Values.orthanc.enabled }}
{{- $listeners = append $listeners (dict "name" "orthanc" "port" 8444 "upstream" (printf "orthanc:%v" .Values.orthanc.service.port)) }}
{{- end }}
{{- if .Values.monailabel.enabled }}
{{- $listeners = append $listeners (dict "name" "monailabel" "port" 8445 "upstream" (printf "monailabel:%v" .Values.monailabel.port)) }}
{{- end }}
{{- toJson $listeners }}
{{- end }}

{{/*
A browser reaches the trust web UIs only through web-proxy, and only from the ranges the site lists
(FLIP#2549). Included from web-proxy.yaml, so it fires whether or not the proxy renders.
*/}}
{{- define "flip-trust.validateWebExposure" -}}
{{- if hasKey .Values.xnat "nginx" }}
{{- fail "xnat.nginx is now webProxy (FLIP#2549): the proxy serves XNAT, Orthanc's UI and MONAI Label over HTTPS, a Service per UI. Move xnat.nginx.image to webProxy.image, and expose XNAT with webProxy.listeners.xnat.service and its allowedCIDRs." }}
{{- end }}
{{- range $key := list "allowedIngressCIDRs" }}
{{- if hasKey $.Values.monailabel $key }}
{{- fail (printf "monailabel.%s is now webProxy.listeners.monailabel.allowedCIDRs (FLIP#2549): browsers reach MONAI Label only through web-proxy, over HTTPS." $key) }}
{{- end }}
{{- end }}
{{- range $key := list "nodePort" "allowExternalIngress" }}
{{- if hasKey $.Values.monailabel.service $key }}
{{- fail (printf "monailabel.service.%s is gone (FLIP#2549): browsers reach MONAI Label only through web-proxy, over HTTPS. Expose it with webProxy.listeners.monailabel.service (type, nodePort) and its allowedCIDRs." $key) }}
{{- end }}
{{- end }}
{{- range $value, $listener := dict "xnat.web.service.type" (list .Values.xnat.web.service.type "xnat") "orthanc.service.type" (list .Values.orthanc.service.type "orthanc") "monailabel.service.type" (list .Values.monailabel.service.type "monailabel") }}
{{- if ne (index $listener 0) "ClusterIP" }}
{{- fail (printf "%s is %s, but it must stay ClusterIP: that port is the app's plain HTTP (MONAI Label's is also unauthenticated), so exposing it bypasses TLS and the site's allowed ranges. Browsers reach it through web-proxy (FLIP#2549): set webProxy.listeners.%s.service (type, nodePort) and webProxy.listeners.%s.allowedCIDRs instead. Operators can still use `kubectl port-forward`." $value (index $listener 0) (index $listener 1) (index $listener 1)) }}
{{- end }}
{{- end }}
{{- range include "flip-trust.webProxyListeners" . | fromJsonArray }}
{{- $name := .name }}
{{- $listener := index $.Values.webProxy.listeners $name }}
{{- if ne $listener.service.type "ClusterIP" }}
{{- if not $listener.allowedCIDRs }}
{{- fail (printf "webProxy.listeners.%s.service.type is %s but webProxy.listeners.%s.allowedCIDRs is empty: list the ranges clinicians browse from. The listener's NetworkPolicy admits only those." .name $listener.service.type .name) }}
{{- end }}
{{- if not $.Values.networkPolicies.enabled }}
{{- fail (printf "webProxy.listeners.%s.service.type is %s but networkPolicies.enabled is false: the listener's allowedCIDRs are enforced only by its NetworkPolicy, so it would be open to every source. Keep network policies on, or set the listener back to ClusterIP while they are off." .name $listener.service.type) }}
{{- end }}
{{- range $listener.allowedCIDRs }}
{{- if eq (trim .) "0.0.0.0/0" }}
{{- fail (printf "webProxy.listeners.%s.allowedCIDRs contains 0.0.0.0/0, which opens the UI to every source rather than the site's clinicians. Scope it to their ranges. (This matches the literal 0.0.0.0/0 only: Helm cannot evaluate a CIDR, so 0.0.0.0/1 and ::/0 pass this check and are forbidden by the same rule.)" $name) }}
{{- end }}
{{- end }}
{{- if and (eq $listener.service.type "NodePort") (not $listener.service.nodePort) }}
{{- fail (printf "webProxy.listeners.%s.service.type is NodePort but webProxy.listeners.%s.service.nodePort is unset, so Kubernetes would pick a port at random: the address clinicians bookmark, the firewall rule and MONAI Label's publicUrl all need a fixed one." .name .name) }}
{{- end }}
{{- end }}
{{- end }}
{{- /* Orthanc answers C-FIND and C-MOVE to XNAT's AE title from any caller, so its DICOM port opens
only to the senders' addresses listed for 4242. */}}
{{- if and .Values.orthanc.enabled (ne .Values.orthanc.dicomService.type "ClusterIP") }}
{{- if not .Values.networkPolicies.enabled }}
{{- fail (printf "orthanc.dicomService.type is %s but networkPolicies.enabled is false: the ranges on port 4242 are enforced only by NetworkPolicy, so Orthanc's DICOM port would be open to every source. Keep network policies on, or set orthanc.dicomService.type back to ClusterIP while they are off." .Values.orthanc.dicomService.type) }}
{{- end }}
{{- $ranges := list }}
{{- range .Values.networkPolicies.allowedIngressCIDRsWithPorts }}
{{- if eq (int .port) 4242 }}
{{- $ranges = concat $ranges (.cidrs | default list) }}
{{- end }}
{{- end }}
{{- if not $ranges }}
{{- fail (printf "orthanc.dicomService.type is %s but networkPolicies.allowedIngressCIDRsWithPorts has no entry on port 4242: list the addresses of the systems that send it studies there. Orthanc answers queries for XNAT's AE title from any caller." .Values.orthanc.dicomService.type) }}
{{- end }}
{{- range $ranges }}
{{- if eq (trim .) "0.0.0.0/0" }}
{{- fail "networkPolicies.allowedIngressCIDRsWithPorts contains 0.0.0.0/0 on port 4242, which opens Orthanc's DICOM port to every source. Scope it to the senders' addresses. (This matches the literal 0.0.0.0/0 only.)" }}
{{- end }}
{{- end }}
{{- if and (eq .Values.orthanc.dicomService.type "NodePort") (not .Values.orthanc.dicomService.nodePort) }}
{{- fail "orthanc.dicomService.type is NodePort but orthanc.dicomService.nodePort is unset, so Kubernetes would pick a port at random, and the senders need a fixed one to dial." }}
{{- end }}
{{- end }}
{{- if and .Values.monailabel.enabled .Values.monailabel.publicUrl (not (hasPrefix "https://" .Values.monailabel.publicUrl)) }}
{{- fail (printf "monailabel.publicUrl is %s, but it must be web-proxy's https address (https://<node>:<webProxy.listeners.monailabel.service.nodePort>): the viewer is served over https and blocks an http MONAI Label as mixed content (FLIP#2549)." .Values.monailabel.publicUrl) }}
{{- end }}
{{- end }}
