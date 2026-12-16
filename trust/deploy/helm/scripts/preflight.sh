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

# Preflight checks for 'make -C trust/deploy/helm up'.
# Called automatically by the 'deploy' / 'up' Makefile targets.
# All parameters are injected as environment variables by the Makefile.
#
# Exit codes:
#   0  — all required checks passed (warnings may be present)
#   1  — one or more required checks failed

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CHART_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
REPO_ROOT="$(git -C "$CHART_DIR" rev-parse --show-toplevel)"

# ── Parameters (injected by Makefile) ────────────────────────────────────────
HELM_BIN="${HELM:-helm}"
# The cluster to check. Empty = kubectl's current context, as before; set, every cluster
# probe below names it, so the checks describe the cluster the deploy will act on.
KUBE_CONTEXT="${KUBE_CONTEXT:-}"
kctl() { kubectl ${KUBE_CONTEXT:+--context "$KUBE_CONTEXT"} "$@"; }
NAMESPACE="${NAMESPACE:-flip-trust}"
RELEASE_NAME="${RELEASE_NAME:-trust-release}"
HUB="${HUB:-}"
KIT="${KIT:-}"
OVERRIDES_FILE="${OVERRIDES_FILE:-}"

# The kit-file env token is HUB itself (deploy/env_mode.mk), development when unset. The
# Makefile also hands in the kit it resolved (KIT_FILE), which may carry an old name.
# Run directly, nothing else has checked the selector, so refuse what env_mode.mk refuses.
if [ -n "${PROD:-}" ]; then
    printf "  ✖  PROD is replaced by HUB (FLIP#1479): unset PROD and pass HUB=prod or HUB=stag.\n" >&2
    exit 1
fi
case "$HUB" in
    "" | stag | prod) ;;
    *) printf "  ✖  HUB must be unset, stag or prod — got '%s'.\n" "$HUB" >&2; exit 1 ;;
esac
ENV_SUFFIX="${HUB:-development}"

# ── Colour support ─────────────────────────────────────────────────────────────
if [ -t 1 ]; then
    RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'
    BLUE='\033[0;34m'; BOLD='\033[1m'; NC='\033[0m'
else
    RED=''; GREEN=''; YELLOW=''; BLUE=''; BOLD=''; NC=''
fi

FAILURES=0
WARNINGS=0

pass()    { printf "  ${GREEN}✔${NC}  %s\n"        "$*"; }
fail()    { printf "  ${RED}✖${NC}  %s\n"          "$*"; FAILURES=$((FAILURES + 1)); }
warn()    { printf "  ${YELLOW}⚠${NC}  %s\n"        "$*"; WARNINGS=$((WARNINGS + 1)); }
hint()    { printf "      ${BLUE}→${NC}  %s\n"     "$*"; }
section() { printf "\n${BOLD}%s${NC}\n" "$*"; }

# True if version string $1 (X.Y[.Z], optional leading 'v') >= $2 (same format)
version_ge() {
    local a="${1#v}" b="${2#v}"
    local a1 a2 b1 b2
    IFS='.' read -r a1 a2 _ <<< "$a"
    IFS='.' read -r b1 b2 _ <<< "$b"
    a1="${a1:-0}"; a2="${a2:-0}"; b1="${b1:-0}"; b2="${b2:-0}"
    (( a1 > b1 )) || { (( a1 == b1 )) && (( a2 >= b2 )); }
}

# Extract the first X.Y.Z version token from stdin
extract_semver() { grep -oE '[0-9]+\.[0-9]+(\.[0-9]+)?' | head -1; }

# ── Header ─────────────────────────────────────────────────────────────────────
printf "\n${BOLD}╔══════════════════════════════════════════════════════════════╗${NC}\n"
printf "${BOLD}║  FLIP Kubernetes Deployment — Preflight Checks               ║${NC}\n"
printf "${BOLD}╚══════════════════════════════════════════════════════════════╝${NC}\n"
printf "  HUB=%s  NAMESPACE=%s  RELEASE=%s\n" \
    "${HUB:-(unset → development)}" "$NAMESPACE" "$RELEASE_NAME"
[ -n "$KIT"            ] && printf "  KIT=%s  (env: %s)\n" "$KIT" "$ENV_SUFFIX"
[ -n "$OVERRIDES_FILE" ] && printf "  OVERRIDES_FILE=%s\n" "$OVERRIDES_FILE"

# ════════════════════════════════════════════════════════════════════════════════
section "1. Required tools"
# ════════════════════════════════════════════════════════════════════════════════

HELM_OK=false
if ! command -v "$HELM_BIN" >/dev/null 2>&1; then
    fail "helm not found in PATH"
    hint "macOS:  brew install helm"
    hint "Linux:  curl https://raw.githubusercontent.com/helm/helm/main/scripts/get-helm-4 | bash"
    hint "Docs:   https://helm.sh/docs/intro/install/"
else
    HELM_VER="$("$HELM_BIN" version 2>/dev/null | extract_semver)"
    if [ -z "$HELM_VER" ]; then
        warn "helm found but version could not be parsed"
        HELM_OK=true
    elif version_ge "$HELM_VER" "3.16"; then
        pass "helm ${HELM_VER}  (>= 3.16 required)"
        HELM_OK=true
    else
        fail "helm ${HELM_VER} is too old — 3.16+ required"
        hint "Upgrade: https://helm.sh/docs/intro/install/"
    fi
fi

KUBECTL_OK=false
if ! command -v kubectl >/dev/null 2>&1; then
    fail "kubectl not found in PATH"
    hint "macOS:  brew install kubectl"
    hint "Linux:  https://kubernetes.io/docs/tasks/tools/install-kubectl-linux/"
else
    KUBECTL_VER="$(kubectl version --client 2>/dev/null | extract_semver)"
    if [ -z "$KUBECTL_VER" ]; then
        warn "kubectl found but client version could not be parsed"
        KUBECTL_OK=true
    elif version_ge "$KUBECTL_VER" "1.28"; then
        pass "kubectl ${KUBECTL_VER}  (>= 1.28 required)"
        KUBECTL_OK=true
    else
        fail "kubectl ${KUBECTL_VER} is too old — 1.28+ required"
        hint "Upgrade: https://kubernetes.io/docs/tasks/tools/"
    fi
fi

if ! command -v uv >/dev/null 2>&1; then
    fail "uv not found — required by sync_k8s_kit.py (sync-kit, deploy-trust-k8s) and upgrade-trust-k8s"
    hint "Install: https://docs.astral.sh/uv/getting-started/installation/"
else
    pass "uv $(uv --version 2>&1 | extract_semver)"
fi

if ! command -v python3 >/dev/null 2>&1; then
    fail "python3 not found — required by check_status.py"
    hint "macOS:  brew install python3"
    hint "Linux:  sudo apt-get install python3"
else
    PYTHON_VER="$(python3 --version 2>&1 | extract_semver)"
    if version_ge "${PYTHON_VER:-0.0}" "3.7"; then
        pass "python3 ${PYTHON_VER}"
    else
        fail "python3 ${PYTHON_VER} is too old — 3.7+ required"
        hint "Install a newer version: https://www.python.org/downloads/"
    fi
fi

# ════════════════════════════════════════════════════════════════════════════════
section "2. Kubernetes cluster"
# ════════════════════════════════════════════════════════════════════════════════

CLUSTER_OK=false
if [ "$KUBECTL_OK" = "false" ]; then
    warn "Skipping cluster checks — kubectl is not available"
else
    CTX="${KUBE_CONTEXT:-$(kubectl config current-context 2>/dev/null || true)}"
    if [ -z "$CTX" ]; then
        fail "No active kubectl context"
        hint "List contexts:  kubectl config get-contexts"
        hint "Set context:    kubectl config use-context <name>  (or pass KUBE_CONTEXT=<name>)"
    else
        pass "Active context: ${CTX}"

        # `kubectl version` asks the API server for /version, which every account may read.
        # `cluster-info` lists Services in kube-system, so an account limited to the trust's
        # namespace was told a healthy cluster is unreachable (FLIP#1986).
        if ! kctl version >/dev/null 2>&1; then
            fail "Cluster unreachable — check your kubeconfig, VPN/network access, or cloud credentials"
            hint "Diagnose with: kubectl version"
        else
            # Detect server version (output format changed in kubectl 1.26)
            SRV_VER="$(kctl version 2>/dev/null | grep -i 'server' | extract_semver || true)"
            if [ -z "$SRV_VER" ]; then
                SRV_VER="$(kctl version -o json 2>/dev/null \
                    | python3 -c \
                        'import sys,json; print(json.load(sys.stdin).get("serverVersion",{}).get("gitVersion",""))' \
                        2>/dev/null \
                    | extract_semver || true)"
            fi
            if [ -n "$SRV_VER" ] && version_ge "$SRV_VER" "1.28"; then
                pass "Server ${SRV_VER}  (>= 1.28 required)"
            elif [ -n "$SRV_VER" ]; then
                fail "Server ${SRV_VER} is too old — 1.28+ required"
                hint "Upgrade your cluster to Kubernetes 1.28+"
            else
                warn "Server version could not be verified — ensure the cluster is 1.28+"
            fi
            CLUSTER_OK=true
        fi
    fi
fi

if [ "$CLUSTER_OK" = "true" ]; then
    # The namespace: this account creates it, or a cluster administrator already has.
    if kctl get namespace "$NAMESPACE" >/dev/null 2>&1; then
        pass "Namespace '${NAMESPACE}' exists"
    elif kctl auth can-i create namespaces >/dev/null 2>&1; then
        pass "RBAC: can create namespace '${NAMESPACE}'"
    else
        fail "Namespace '${NAMESPACE}' does not exist and this account cannot create it"
        hint "Have a cluster administrator run: kubectl create namespace ${NAMESPACE}"
    fi

    # Every kind the chart renders for this deploy (CHART_KINDS, from the Makefile's own render),
    # plus the Secret Helm keeps the release in. Helm applies a release kind by kind, so a missing
    # right stops the deploy part-way: the built-in `admin` role cannot write ResourceQuotas, and
    # the chart creates one for XNAT's conversion jobs (FLIP#1986).
    MISSING_KINDS=""
    for kind in $(printf '%s\n' Secret ${CHART_KINDS:-} | sort -u); do
        resource="$(printf '%s' "$kind" | tr '[:upper:]' '[:lower:]')"
        case "$resource" in
            *y) resource="${resource%y}ies" ;;
            *s) resource="${resource}es" ;;
            *)  resource="${resource}s" ;;
        esac
        kctl auth can-i create "$resource" --namespace "$NAMESPACE" >/dev/null 2>&1 \
            || MISSING_KINDS="${MISSING_KINDS:+$MISSING_KINDS, }${kind}"
    done
    if [ -z "${CHART_KINDS:-}" ]; then
        fail "The chart does not render with these values"
        # CHART_RENDER_ERROR is helm's stderr from the Makefile's render: the error, never the rendered manifests.
        [ -z "${CHART_RENDER_ERROR:-}" ] || printf '%s\n' "$CHART_RENDER_ERROR" | sed '/^$/d; s/^/      /'
        # A deploy that names a kit renders with its override file, which a plain `make template` leaves out.
        hint "Render it again: make -C trust/deploy/helm template${KIT:+ KIT=$KIT}${HUB:+ HUB=$HUB}${OVERRIDES_FILE:+ OVERRIDES_FILE=$OVERRIDES_FILE}"
        hint "(with any VALUES_FILE, PLATFORM_VALUES or TAG this run was given)"
    elif [ -z "$MISSING_KINDS" ]; then
        pass "RBAC: can create every kind the chart renders in '${NAMESPACE}'"
    else
        fail "RBAC: cannot create ${MISSING_KINDS} in '${NAMESPACE}' — the deploy would stop part-way"
        hint "Ask your cluster administrator for these rights in namespace '${NAMESPACE}'."
        hint "The built-in 'admin' role lacks ResourceQuota: see 'Deploying with an account limited to"
        hint "one namespace' in docs/source/troubleshooting/trust-node-kubernetes.rst"
    fi

    # Default StorageClass — PVCs for XNAT, OMOP, Orthanc need one
    # StorageClasses are cluster-wide, so an account limited to the namespace cannot list them. Under
    # `set -o pipefail` the refused `get` ended this script here, with no summary (FLIP#1986).
    DEFAULT_SC="$( (kctl get storageclass 2>/dev/null || true) | awk '/\(default\)/{print $1}' | head -1)"
    if [ -n "$DEFAULT_SC" ]; then
        pass "Default StorageClass: ${DEFAULT_SC}"
    elif ! kctl auth can-i list storageclasses >/dev/null 2>&1; then
        warn "This account cannot list StorageClasses — not checked; the chart's PVCs need a default one"
    else
        warn "No default StorageClass found — chart PVCs will remain Pending without one"
        hint "List available classes: kubectl get storageclass"
        hint "Mark one as default:"
        hint "  kubectl patch storageclass <name> \\"
        hint "    -p '{\"metadata\":{\"annotations\":{\"storageclass.kubernetes.io/is-default-class\":\"true\"}}}'"
    fi
fi

# ════════════════════════════════════════════════════════════════════════════════
section "3. Chart files"
# ════════════════════════════════════════════════════════════════════════════════

if [ -f "${CHART_DIR}/values.yaml" ]; then
    pass "values.yaml"
else
    fail "values.yaml missing — expected at ${CHART_DIR}/values.yaml"
    hint "This file is bundled with the chart and must not be deleted"
fi

# Without the file the chart creates no Secret and its pods read one named by secrets.existingName:
# on a cluster that holds none, every pod waits in CreateContainerConfigError for the whole
# HELM_TIMEOUT and the release is left pending-install (FLIP#2254). A cluster that cannot be asked
# keeps the warning. TRUST_SECRET_REF is the Secret this deploy's pods read and CHART_OWN_SECRET the
# one the chart names when it creates its own, both from the Makefile's render of these values.
SECRETS_HINT=(
    "Generate it before deploying (never hand-write it — it is gitignored):"
    "  python3 ${CHART_DIR}/scripts/generate_values.py \\"
    "    --env-file ${KIT_FILE:-${REPO_ROOT}/trust/.env.<KIT>.${ENV_SUFFIX}} \\"
    "    --output-dir ${REPO_ROOT}/build --secrets-file ${CHART_DIR}/values-secrets.yaml"
    "Then hand-fill any slot it reports unfilled"
)
if [ -f "${CHART_DIR}/values-secrets.yaml" ]; then
    pass "values-secrets.yaml  (will be merged into deploy)"
elif [ "$CLUSTER_OK" != "true" ]; then
    warn "values-secrets.yaml not found — the release needs it unless the cluster already holds the trust Secret"
    for line in "${SECRETS_HINT[@]}"; do hint "$line"; done
elif [ -z "${TRUST_SECRET_REF:-}" ]; then
    warn "values-secrets.yaml not found — could not tell from the render which Secret the pods read"
    for line in "${SECRETS_HINT[@]}"; do hint "$line"; done
elif [ "$TRUST_SECRET_REF" = "${CHART_OWN_SECRET:-}" ]; then
    pass "values-secrets.yaml not found — the chart creates the trust Secret from your other values"
elif [ "$(kctl get secret "${CHART_OWN_SECRET:-none}" --namespace "$NAMESPACE" \
        -o jsonpath='{.metadata.annotations.meta\.helm\.sh/release-name}' 2>/dev/null)" = "$RELEASE_NAME" ]; then
    # Installed with the file: the release owns its Secret, and an upgrade that no longer renders it deletes it.
    fail "values-secrets.yaml not found, but this release created '${CHART_OWN_SECRET}' from it — deploying without it deletes that Secret"
    for line in "${SECRETS_HINT[@]}"; do hint "$line"; done
elif secret_err="$(kctl get secret "$TRUST_SECRET_REF" --namespace "$NAMESPACE" -o name 2>&1 >/dev/null)"; then
    pass "values-secrets.yaml not found — the pods read Secret '${TRUST_SECRET_REF}', already in '${NAMESPACE}'"
elif printf '%s' "$secret_err" | grep -qi forbidden; then
    warn "values-secrets.yaml not found, and this account cannot read Secrets in '${NAMESPACE}' to check for '${TRUST_SECRET_REF}'"
    for line in "${SECRETS_HINT[@]}"; do hint "$line"; done
else
    fail "values-secrets.yaml not found, and '${NAMESPACE}' holds no Secret '${TRUST_SECRET_REF}' — every pod would wait on it"
    for line in "${SECRETS_HINT[@]}"; do hint "$line"; done
fi

if [ -n "$OVERRIDES_FILE" ]; then
    if [ -f "$OVERRIDES_FILE" ]; then
        pass "OVERRIDES_FILE: ${OVERRIDES_FILE}"
    else
        fail "OVERRIDES_FILE not found: ${OVERRIDES_FILE}"
        hint "Generate with: make -C trust/deploy/helm sync-kit KIT=<KIT> HUB=${HUB:-(env)}"
    fi
fi

# ════════════════════════════════════════════════════════════════════════════════
# 4. Trust kit — only checked when KIT is provided
# ════════════════════════════════════════════════════════════════════════════════
if [ -n "$KIT" ]; then
    section "4. Trust kit  (KIT=${KIT}, env=${ENV_SUFFIX})"

    KIT_FILE="${KIT_FILE:-${REPO_ROOT}/trust/.env.${KIT}.${ENV_SUFFIX}}"
    K8S_OVERRIDE="${CHART_DIR}/k8s-trust-${KIT}.yaml"

    if [ ! -f "$KIT_FILE" ]; then
        fail "Kit file not found: ${KIT_FILE}"
        hint "Register the trust first (run from the repo root):"
        hint "  make new-trust TRUST_CODE=${KIT} TRUST_NAME=\"<Display Name>\""
        hint "  make -C deploy/aws register-trusts KIT=${KIT} HUB=${HUB:-(env)}"
        hint "  make sync-trust-kit KIT=${KIT} HUB=${HUB:-(env)}"
    else
        pass "Kit file: ${KIT_FILE#"${REPO_ROOT}"/}"

        # Required keys must not be empty or still a scaffolding placeholder (<...>)
        REQUIRED_KEYS=("TRUST_API_KEY" "AES_KEY_BASE64" "CENTRAL_HUB_API_URL")
        ALL_FILLED=true
        for key in "${REQUIRED_KEYS[@]}"; do
            val="$(grep -E "^${key}=" "$KIT_FILE" 2>/dev/null | head -1 \
                    | sed 's/^[^=]*=//' | tr -d '"'"'" || true)"
            if [ -z "$val" ] || [[ "$val" == "<"*">" ]]; then
                fail "Kit key ${key} is empty or still a placeholder in ${KIT_FILE##*/}"
                hint "Fill in real values by running the registration flow:"
                hint "  make -C deploy/aws register-trusts KIT=${KIT} HUB=${HUB:-(env)}"
                hint "  make sync-trust-kit KIT=${KIT} HUB=${HUB:-(env)}"
                ALL_FILLED=false
            fi
        done
        [ "$ALL_FILLED" = "true" ] \
            && pass "Kit keys: TRUST_API_KEY, AES_KEY_BASE64, CENTRAL_HUB_API_URL — all set"
    fi

    if [ ! -f "$K8S_OVERRIDE" ]; then
        warn "Per-trust override not yet generated: k8s-trust-${KIT}.yaml"
        hint "Generate it (and patch cluster secrets) with:"
        hint "  make -C trust/deploy/helm sync-kit KIT=${KIT} HUB=${HUB:-(env)}"
        hint "Then deploy with: make -C trust/deploy/helm deploy-trust-k8s KIT=${KIT} HUB=${HUB:-(env)}"
    else
        pass "Per-trust override: k8s-trust-${KIT}.yaml"
    fi
fi

# ════════════════════════════════════════════════════════════════════════════════
section "5. Helm chart lint"
# ════════════════════════════════════════════════════════════════════════════════

if [ "$HELM_OK" = "true" ]; then
    if "$HELM_BIN" lint "$CHART_DIR" >/dev/null 2>&1; then
        pass "helm lint"
    else
        fail "helm lint failed — fix template errors before deploying"
        "$HELM_BIN" lint "$CHART_DIR" 2>&1 | sed 's/^/      /'
    fi
else
    warn "Skipping helm lint — helm is not available"
fi

# ════════════════════════════════════════════════════════════════════════════════
# Summary
# ════════════════════════════════════════════════════════════════════════════════
printf "\n${BOLD}────────────────────────────────────────────────────────────────${NC}\n"
if [ "$FAILURES" -gt 0 ]; then
    printf "${RED}${BOLD}  ✖  %d check(s) FAILED — resolve the issues above before deploying${NC}\n" "$FAILURES"
    [ "$WARNINGS" -gt 0 ] && \
        printf "${YELLOW}  ⚠  %d warning(s) — also review these before deploying${NC}\n" "$WARNINGS"
    printf "${BOLD}────────────────────────────────────────────────────────────────${NC}\n\n"
    exit 1
elif [ "$WARNINGS" -gt 0 ]; then
    printf "${YELLOW}${BOLD}  ⚠  %d warning(s) — deployment may succeed; review items above${NC}\n" "$WARNINGS"
    printf "${BOLD}────────────────────────────────────────────────────────────────${NC}\n\n"
    exit 0
else
    printf "${GREEN}${BOLD}  ✔  All checks passed — ready to deploy${NC}\n"
    printf "${BOLD}────────────────────────────────────────────────────────────────${NC}\n\n"
    exit 0
fi
