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
#
# make deploy-centralhub's body (FLIP#2324); the target passes every value below as an environment variable.
#
# Immutable deploy (FLIP#751). The tag is resolved here (not by a Make-level
# shell function) so the git fetch only runs when this script does; `cut -c1-7` pins the
# abbreviation to exactly 7 chars to match CI's sha-tag truncation — `git rev-parse --short=7`
# can grow beyond 7 when abbreviations become ambiguous, and the GHCR guard below
# catches any residual mismatch loudly. Two phases: EVERY service's target image is
# resolved and its GHCR manifest verified before ANY service is mutated, so a missing
# tag (builds are path-filtered — a merge that didn't touch a service publishes no new
# tag for it) aborts with nothing deployed. Non-ghcr.io registries skip the manifest
# check (LZA ECR pull-through cache, FLIP#749). The app container is selected BY NAME —
# never by index — matching the describe-tasks convention in TROUBLESHOOTING.md §1.8
# and staying robust to sidecar/ordering changes; only its image tag is swapped before
# registering the new revision — plus, on Flower's fl-server-net-1, the fleet-proxy and
# runtime-proxy sidecars (FLIP#1517, #2162), whose allowlists must track the SuperLink's flwr:
# they move to the same TAG through the same base_ref and GHCR check. On Flower the ServerApp
# service (fl-serverapp-net-1, the SuperLink's image) moves, and rolls back, with them. Task-def tags are
# carried over only when non-empty
# (register-task-definition rejects an empty tags array). Pass TAG=sha-<short7> to
# deploy a hotfix / feature-branch image (build it first via workflow_dispatch — see
# AGENTS.md); revert with `make rollback-centralhub`.
# FL quiesce warning (FLIP#770): an ECS replacement kills any in-flight training run
# (fl-server run state is ephemeral) and strands its model/net BUSY. For now this is a
# printed reminder only, not an enforced gate — enable Deployment Mode first (it pauses
# FL job pickup) and wait for any running job to finish; GET /fl/quiesce reports both.
# On HUB=prod the reminder also asks for interactive confirmation; stag proceeds
# without prompting so scripted staging deploys stay non-interactive.
# A release apply pins `repo:v<X.Y.Z>@sha256:…` (FLIP#1283) — the release name is still
# there to swap TAG onto, so the digest is stripped and the deploy proceeds; only a
# digest-ONLY reference (no tag at all) has nothing to replace and is refused.

: "${ECS_CLUSTER:?ECS_CLUSTER is required (the make target passes it)}"
: "${CENTRALHUB_ECS_SERVICES:?CENTRALHUB_ECS_SERVICES is required (the make target passes it)}"
: "${DEPLOY_GIT_REF:?DEPLOY_GIT_REF is required (the make target passes it)}"
: "${FL_BACKEND:?FL_BACKEND is required (the make target passes it)}"
: "${HUB:?HUB is required (the make target passes it)}"
: "${AWS_PROFILE:?AWS_PROFILE is required (the make target passes it)}"
set -e
# Static keys in the caller's shell would override AWS_PROFILE.
unset AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY AWS_SESSION_TOKEN AWS_SECURITY_TOKEN
export AWS_PROFILE AWS_REGION
base_ref() {
  _img="$1"; _svc="$2"; _base="$_img"
  case "$_img" in
  *@*)
    _base="${_img%@*}"
    case "$_base" in
    *:*) ;;
    *) echo "❌ $_svc: digest-only image '$_img' — cannot swap a tag onto it" >&2; return 1;;
    esac;;
  esac
  printf '%s' "$_base"
}
verify_image() {
  _svc="$1"; _img="$2"; _arch="$3"
  case "$_img" in
  ghcr.io/*)
    repo=${_img#ghcr.io/}; repo=${repo%:*}
    token=$(curl -fsSL "https://ghcr.io/token?scope=repository:$repo:pull" | jq -r '.token // empty')
    [ -n "$token" ] || {
      echo "❌ GHCR token fetch failed (network/registry problem) — cannot verify $_img."
      echo "   This is NOT a missing build; retry once GHCR is reachable. Nothing has been deployed."
      exit 1; }
    accept='application/vnd.oci.image.index.v1+json, application/vnd.oci.image.manifest.v1+json'
    accept="$accept, application/vnd.docker.distribution.manifest.list.v2+json"
    accept="$accept, application/vnd.docker.distribution.manifest.v2+json"
    status=$(curl -sSI -o /dev/null -w '%{http_code}' -H "Authorization: Bearer $token" \
      -H "Accept: $accept" "https://ghcr.io/v2/$repo/manifests/$TAG") || status=000
    case "$status" in
    200)
      # A task definition registers whatever its image holds, and an ARM64 task then fails to
      # start an amd64-only image. Images built before FLIP#2199 are amd64 only.
      if [ "$_arch" = "ARM64" ]; then
        curl -fsSL -H "Authorization: Bearer $token" -H "Accept: $accept" \
          "https://ghcr.io/v2/$repo/manifests/$TAG" |
          jq -e '[.manifests[]?.platform.architecture] | index("arm64")' >/dev/null || {
          echo "❌ $_img has no arm64 build, and $_svc runs on ARM64 Fargate."
          echo "   Images built before FLIP#2199 are amd64 only. To return to what ran before this"
          echo "   deploy, use 'make rollback-centralhub'. Nothing has been deployed."
          exit 1; }
      fi
      echo "   ✓ $_svc: $_img verified in GHCR";;
    404)
      case "$_svc" in
        flip-api) wf=docker_build_flip_api.yml; is_fl=false;;
        *) wf=fl-docker-build-${FL_BACKEND}.yml; is_fl=true;;
      esac
      echo "❌ $_img not found in GHCR."
      echo "   Builds are path-filtered (a merge that didn't touch this service publishes no new"
      echo "   tag for it), and flip-api's is additionally test-gated so it may still be running:"
      echo "     gh run list --workflow=$wf"
      if [ "$is_fl" = true ]; then
        echo "   $wf builds every image of the backend together, so their sha-<short7>"
        echo "   tags publish as one set — a 404 here means that whole backend build did not run for"
        echo "   this commit, not that a single image within the multi-image build is missing."
      fi
      echo "   To build a missing / branch / hotfix image: gh workflow run $wf --ref <branch>"
      echo "   Nothing has been deployed."
      exit 1;;
    *)
      echo "❌ GHCR manifest check for $_img returned HTTP $status — a registry/auth/"
      echo "   network problem, not a missing build. Do not dispatch rebuilds; retry the deploy."
      echo "   Nothing has been deployed."
      exit 1;;
    esac;;
  *) echo "   ⚠️  $_img is not on ghcr.io — skipping the registry existence check (FLIP#749)";;
  esac
}
echo "⚠️  FL quiesce reminder (FLIP#770): replacing fl-server-net-1 kills any in-flight"
echo "   training run and strands its model at TRAINING_STARTED with its net stuck BUSY."
echo "   Before deploying: enable Deployment Mode (Admin → Deployments) — it pauses FL job"
echo "   pickup, so queued jobs hold — and wait for any running job to finish."
echo "   GET ${CENTRAL_HUB_API_URL}/fl/quiesce reports both (deployment_mode + fl_quiesced)."
if [ "${HUB}" = "prod" ]; then
  printf "   Are you sure you want to continue? [y/N] "
  read -r answer
  case "$answer" in
    [Yy]|[Yy][Ee][Ss]) ;;
    *) echo "❌ Aborted — nothing has been deployed."; exit 1;;
  esac
fi
TAG="${TAG:-}"
if [ -z "$TAG" ]; then
  echo "🔎 Resolving deploy tag from the tip of ${DEPLOY_GIT_REF}..."
  git fetch -q origin
  sha=$(git rev-parse ${DEPLOY_GIT_REF}) || { echo "❌ Cannot resolve ${DEPLOY_GIT_REF}"; exit 1; }
  TAG="sha-$(printf '%s' "$sha" | cut -c1-7)"
fi
printf '%s' "$TAG" | grep -Eq '^(sha-[0-9a-f]{7}|v[0-9]+\.[0-9]+\.[0-9]+)$' || {
  echo "❌ TAG '$TAG' is not an immutable tag: sha-<short7> (7 hex chars) or a release v<X.Y.Z>."
  echo "   deploy-centralhub only deploys CI-published immutable tags — a mutable tag here would"
  echo "   defeat the revision audit trail. Omit TAG= to deploy the tip of ${DEPLOY_GIT_REF}."
  exit 1; }
echo "🚀 Deploying Central Hub ECS services in ${ECS_CLUSTER} at $TAG..."
for service in ${CENTRALHUB_ECS_SERVICES}; do
  current_td=$(aws ecs describe-services --cluster ${ECS_CLUSTER} --services $service \
    --query 'services[0].taskDefinition' --output text)
  if [ -z "$current_td" ] || [ "$current_td" = "None" ]; then
    echo "❌ $service not found in cluster ${ECS_CLUSTER}"; exit 1
  fi
  td_json=$(aws ecs describe-task-definition --task-definition "$current_td")
  image=$(printf '%s' "$td_json" | jq -r --arg name "$service" \
    '.taskDefinition.containerDefinitions[] | select(.name == $name).image')
  [ -n "$image" ] || { echo "❌ $service: no container named '$service' in $current_td"; exit 1; }
  base_image=$(base_ref "$image" "$service") || exit 1
  new_image="${base_image%:*}:$TAG"
  arch=$(printf '%s' "$td_json" | jq -r '.taskDefinition.runtimePlatform.cpuArchitecture // "X86_64"')
  verify_image "$service" "$new_image" "$arch"
  for sidecar in fleet-proxy runtime-proxy; do
    proxy=$(printf '%s' "$td_json" | jq -r --arg name "$sidecar" \
      '.taskDefinition.containerDefinitions[] | select(.name == $name).image')
    if [ -n "$proxy" ]; then
      proxy_base=$(base_ref "$proxy" "$service $sidecar") || exit 1
      verify_image "$service" "${proxy_base%:*}:$TAG" "$arch"
    fi
  done
done
deployed=""; tmp_td=""
trap 'rm -f $tmp_td' EXIT
warn_mixed() {
  [ -n "$deployed" ] || return 0
  echo ""
  echo "   ============================== MIXED STATE =============================="
  echo "   ⚠️  PARTIAL DEPLOY — some services were already repointed this run before"
  echo "       this failure; the Central Hub now runs a mix of old and new revisions."
  echo "       Already repointed:$deployed"
  echo "       → Fix the error above and re-run 'make deploy-centralhub' to converge."
  echo "       → Do NOT 'make rollback-centralhub' blindly: it would also downgrade the"
  echo "         services that deployed cleanly this run."
  echo "   ========================================================================="
  echo ""
}
for service in ${CENTRALHUB_ECS_SERVICES}; do
  current_td=$(aws ecs describe-services --cluster ${ECS_CLUSTER} --services $service \
    --query 'services[0].taskDefinition' --output text)
  td_json=$(aws ecs describe-task-definition --task-definition "$current_td" --include TAGS)
  image=$(printf '%s' "$td_json" | jq -r --arg name "$service" \
    '.taskDefinition.containerDefinitions[] | select(.name == $name).image')
  [ -n "$image" ] || { echo "❌ $service: no container named '$service' in $current_td"; exit 1; }
  new_image=$(base_ref "$image" "$service") || { warn_mixed; exit 1; }
  new_image="${new_image%:*}:$TAG"
  new_fleet_proxy=""; new_runtime_proxy=""
  for sidecar in fleet-proxy runtime-proxy; do
    proxy=$(printf '%s' "$td_json" | jq -r --arg name "$sidecar" \
      '.taskDefinition.containerDefinitions[] | select(.name == $name).image')
    [ -n "$proxy" ] || continue
    new_proxy=$(base_ref "$proxy" "$service $sidecar") || { warn_mixed; exit 1; }
    case "$sidecar" in
    fleet-proxy) new_fleet_proxy="${new_proxy%:*}:$TAG";;
    runtime-proxy) new_runtime_proxy="${new_proxy%:*}:$TAG";;
    esac
  done
  jq_prog='.taskDefinition.containerDefinitions |= map(if .name == $name then .image = $image'
  jq_prog="$jq_prog elif .name == \"fleet-proxy\" then .image = \$fleet_proxy_image"
  jq_prog="$jq_prog elif .name == \"runtime-proxy\" then .image = \$runtime_proxy_image else . end)"
  jq_prog="$jq_prog | (.taskDefinition | del(.taskDefinitionArn, .revision, .status, .requiresAttributes,"
  jq_prog="$jq_prog .compatibilities, .registeredAt, .registeredBy, .deregisteredAt))"
  jq_prog="$jq_prog + (if ((.tags // []) | length) > 0 then {tags: .tags} else {} end)"
  tmp_td=$(mktemp)
  printf '%s' "$td_json" | jq --arg name "$service" --arg image "$new_image" \
    --arg fleet_proxy_image "$new_fleet_proxy" --arg runtime_proxy_image "$new_runtime_proxy" \
    "$jq_prog" > $tmp_td
  if ! new_td_arn=$(aws ecs register-task-definition --cli-input-json file://$tmp_td \
      --query 'taskDefinition.taskDefinitionArn' --output text); then
    echo "❌ $service: register-task-definition failed."
    warn_mixed
    exit 1
  fi
  rm -f $tmp_td; tmp_td=""
  echo "   ↻ $service: ${current_td##*/} → ${new_td_arn##*/} ($new_image)"
  if ! ( aws ecs update-service --cluster ${ECS_CLUSTER} --service $service \
      --task-definition "$new_td_arn" \
      --query 'service.serviceName' --output text >/dev/null ); then
    echo "❌ $service: update-service failed — deregistering the just-registered ${new_td_arn##*/}"
    echo "   so the latest-ACTIVE lookups in ecs_services.tf keep tracking the running revision."
    aws ecs deregister-task-definition --task-definition "$new_td_arn" >/dev/null \
      || echo "   ⚠️  deregister failed too — deregister ${new_td_arn##*/} manually, or the next" \
        "terraform apply will adopt it."
    warn_mixed
    exit 1
  fi
  deployed="$deployed $service"
done
