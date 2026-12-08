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
# make rollback-centralhub's body (FLIP#2324); the target passes every value below as an environment variable.
#
# Reverts the last deploy-centralhub in seconds — no rebuild, no env-file edit. Each
# service moves to the highest ACTIVE revision below its current one (CLI- and
# Terraform-registered revisions both count), then the rolled-away revision is
# DEREGISTERED so the latest-ACTIVE lookups in ecs_services.tf converge back to the
# running revision — without this, the next `terraform apply` would re-adopt the very
# revision just rolled back from (its max() tracks latest ACTIVE, not what runs).
# Deregistered revisions stay describable for forensics. If the rolled-away revision
# is Terraform's own (a rollback straight after an apply), the next apply re-registers
# the family — that is the documented bootstrap-tag path; re-run deploy-centralhub
# after it. The UI is NOT rolled back — re-run `make deploy-ui` from the matching
# commit if the UI must move too.
# On FLARE it first empties the fl-server's local/ on EFS and re-syncs the kit
# (scripts/reset-fl-server-local.sh, the efs-provision-certs task, a minute or two):
# since FLIP#1390 the fl-server writes local/flip__p_resources.json, and an older
# fl-server image cannot load it and fails to start. If that step fails nothing is
# rolled back. SKIP_FL_LOCAL_RESET=1 skips it, for when the file is already gone or
# the revision rolled back to is FLIP#1390 or later (it rewrites the file at start).

: "${ECS_CLUSTER:?ECS_CLUSTER is required (the make target passes it)}"
: "${CENTRALHUB_ECS_SERVICES:?CENTRALHUB_ECS_SERVICES is required (the make target passes it)}"
: "${FL_BACKEND:?FL_BACKEND is required (the make target passes it)}"
: "${AWS_PROFILE:?AWS_PROFILE is required (the make target passes it)}"
set -e
# Static keys in the caller's shell would override AWS_PROFILE.
unset AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY AWS_SESSION_TOKEN AWS_SECURITY_TOKEN
export AWS_PROFILE AWS_REGION
fl_server=""
for service in ${CENTRALHUB_ECS_SERVICES}; do
  case "$service" in fl-server-net-*) fl_server="$service"; break;; esac
done
if [ "${FL_BACKEND}" = "nvflare" ] && [ -n "$fl_server" ] && [ "${SKIP_FL_LOCAL_RESET}" != "1" ]; then
  "$(dirname "$0")/reset-fl-server-local.sh" ${ECS_CLUSTER} "$fl_server" || {
    echo "   Nothing has been rolled back. An fl-server image older than FLIP#1390 fails to start"
    echo "   while local/flip__p_resources.json is on EFS. Fix the step above and re-run, or remove"
    echo "   the file yourself (fl-services/nvflare/fl-server/README.md) and re-run with"
    echo "   SKIP_FL_LOCAL_RESET=1."
    exit 1; }
fi
echo "⏪ Rolling back Central Hub ECS services in ${ECS_CLUSTER}..."
for service in ${CENTRALHUB_ECS_SERVICES}; do
  current_td=$(aws ecs describe-services --cluster ${ECS_CLUSTER} --services $service \
    --query 'services[0].taskDefinition' --output text)
  if [ -z "$current_td" ] || [ "$current_td" = "None" ]; then
    echo "❌ $service not found in cluster ${ECS_CLUSTER}"; exit 1
  fi
  family=${current_td##*/}; family=${family%%:*}; rev=${current_td##*:}
  arns=$(aws ecs list-task-definitions --family-prefix $family --status ACTIVE --sort DESC \
    --query 'taskDefinitionArns' --output json)
  jq_prev='map(select(contains("/" + $family + ":")))'
  jq_prev="$jq_prev"' | map(select((split(":") | last | tonumber) < $rev)) | first // empty'
  previous=$(printf '%s' "$arns" | jq -r --arg family "$family" --argjson rev "$rev" "$jq_prev")
  if [ -z "$previous" ]; then
    echo "❌ $service: no ACTIVE revision below ${current_td##*/} to roll back to"; exit 1
  fi
  echo "   ⏪ $service: ${current_td##*/} → ${previous##*/}"
  aws ecs update-service --cluster ${ECS_CLUSTER} --service $service \
    --task-definition "$previous" \
    --query 'service.serviceName' --output text >/dev/null
  if ! ( aws ecs deregister-task-definition --task-definition "$current_td" \
      --query 'taskDefinition.status' --output text >/dev/null ); then
    echo "❌ $service rolled back to ${previous##*/}, but deregistering ${current_td##*/} failed —"
    echo "   it is still the latest ACTIVE revision, so the next terraform apply would re-adopt"
    echo "   it. Deregister manually:"
    echo "     aws ecs deregister-task-definition --task-definition $current_td"
    exit 1
  fi
  echo "   🗑  $service: deregistered ${current_td##*/} (stays describable, no longer ACTIVE)"
done
