#!/usr/bin/env bash
# Copyright (c) 2026 Guy's and St Thomas' NHS Foundation Trust & King's College London
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#     http://www.apache.org/licenses/LICENSE-2.0
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

# `make patch-kit-secrets`: run the Secret patch given as arguments (sync_k8s_kit.py --no-write-override),
# then restart what reads the trust's keys from that Secret.
#
# Usage: KUBECTL=<kubectl command> NAMESPACE=<ns> RELEASE_NAME=<release> patch-kit-secrets.sh <patch command...>
#
# The three APIs restart on every run. The FL clients read the key derived from the trust-internal
# service key, and its header name, from the same Secret, but a restart ends an in-flight FL job and this target runs
# on every deploy-trust-k8s, so a client restarts only when the Secret no longer holds what it
# was last restarted with (FLIP#2047). That is a sha256 of the two entries, kept as an annotation
# on the client's Deployment (its own metadata: on the pod template it would roll the pods, and
# Helm does not template it, so an upgrade leaves it). It holds whichever verb patched the
# Secret: sync-kit patches it and restarts nothing. A client with nothing recorded yet restarts
# only if this run changed the Secret. "pending" is written before a restart, so a run that
# failed there is repaired by the next. A Secret that cannot be read stops the target; only
# NotFound, before the patch, is "no Secret yet". The entries are only ever piped into the hash.
# Deployments are listed as <component>=<name>=<ready replicas>=<recorded>; one the release does
# not render is not restarted, and a client that was not ready is not waited on: awaiting its
# kit or a free GPU it stays Pending, and the wait could only time out (scripts/rollout_wait.py).
# No trust API at all means the wrong release or namespace, whose Secret the patch just created.

# KUBECTL is a command with its arguments (kubectl --context <ctx>), split on whitespace.
KUBECTL=${KUBECTL:-kubectl}
read -ra kube <<<"$KUBECTL"
secret=$RELEASE_NAME-flip-trust-secrets
mark=flip/internal-service-key-sha256
fingerprint() {
	v=$("${kube[@]}" get secret "$secret" -n "$NAMESPACE" --ignore-not-found \
		-o jsonpath='{.data.trust-internal-service-key}:{.data.trust-internal-service-key-header}') || return 1
	[ -n "$v" ] || return 0
	printf '%s' "$v" | python3 -c 'import hashlib, sys; print(hashlib.sha256(sys.stdin.buffer.read()).hexdigest())'
}
before=$(fingerprint) || { echo "❌  could not read $secret — nothing patched or restarted."; exit 1; }
"$@" || exit 1
now=$(fingerprint) && [ -n "$now" ] || {
	echo "❌  could not read $secret after the patch — nothing restarted."
	exit 1
}
rows='{range .items[*]}{.metadata.labels.app\.kubernetes\.io/component}={.metadata.name}'
rows="$rows"'={.status.readyReplicas}={.metadata.annotations.flip/internal-service-key-sha256}{" "}{end}'
deployments=$("${kube[@]}" get deployment -n "$NAMESPACE" -l app.kubernetes.io/instance="$RELEASE_NAME" \
	-o jsonpath="$rows") || exit 1
apis=; clients=; record=; wait=
for d in $deployments; do
	component=${d%%=*}; d=${d#*=}; name=${d%%=*}; d=${d#*=}; ready=${d%%=*}; recorded=${d#*=}
	case "$component" in
	trust-api|data-access-api|imaging-api) apis="$apis $name"; wait="$wait $name" ;;
	fl-client)
		if [ "$recorded" = "$now" ] || { [ -z "$recorded" ] && [ "$before" = "$now" ]; }; then
			echo "ⓘ  $name: internal service key unchanged: FL client left running"
			[ -n "$recorded" ] || record="$record $name"
		else
			echo "🔄 $name: internal service key changed: restarting the FL client"
			clients="$clients $name"
			case "$ready" in ""|0) ;; *) wait="$wait $name" ;; esac
		fi ;;
	esac
done
[ -n "$apis" ] || {
	echo "❌  no trust API Deployment for release $RELEASE_NAME in $NAMESPACE — pass RELEASE_NAME/NAMESPACE."
	exit 1
}
for name in $apis; do
	"${kube[@]}" rollout restart "deployment/$name" -n "$NAMESPACE" || exit 1
done
for name in $clients; do
	"${kube[@]}" annotate "deployment/$name" -n "$NAMESPACE" --overwrite "$mark=pending" > /dev/null \
	&& "${kube[@]}" rollout restart "deployment/$name" -n "$NAMESPACE" || exit 1
done
for name in $clients $record; do
	"${kube[@]}" annotate "deployment/$name" -n "$NAMESPACE" --overwrite "$mark=$now" > /dev/null || exit 1
done
for name in $wait; do
	"${kube[@]}" rollout status "deployment/$name" -n "$NAMESPACE" --timeout=120s || exit 1
done
