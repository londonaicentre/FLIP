#!/bin/bash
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
# Hard-delete a trust on the hub via a one-off ECS Fargate task. Mirrors
# register-trusts.sh's pattern: discover the running flip-api service's
# network config, run an ad-hoc task with command overrides invoking
# `flip_api.scripts.delete_trust --name <NAME>`, wait for stop, pull the
# JSON status from CloudWatch.
#
# Required env: NAME (the trust slot to delete; must match trust.name
# exactly). The Python script removes the trust row entirely and cascades
# through the nine tables holding trust.id FKs (unassigning and retiring
# its fl_kit_slot, deleting dependent rows from the other eight) —
# see flip_api/scripts/delete_trust.py for the full contract.

set -eo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck disable=SC1091
source "$SCRIPT_DIR/utils.sh"

check_aws_profile

: "${ECS_CLUSTER:=flip-cluster}"
ECS_SERVICE="${ECS_SERVICE:-flip-api}"
TASK_FAMILY="${TASK_FAMILY:-flip-api}"
LOG_GROUP="${LOG_GROUP:-/ecs/flip-api}"

if [ -z "${NAME:-}" ]; then
    log_error "NAME=<trust-name> is required."
    exit 1
fi

log_info "Discovering live $ECS_SERVICE service network config..."
SVC_JSON="$(aws_cmd ecs describe-services --cluster "$ECS_CLUSTER" --services "$ECS_SERVICE" --query 'services[0]')"
SUBNETS="$(echo "$SVC_JSON" | jq -r '.networkConfiguration.awsvpcConfiguration.subnets | join(",")')"
SGS="$(echo "$SVC_JSON" | jq -r '.networkConfiguration.awsvpcConfiguration.securityGroups | join(",")')"
ASSIGN_PUB="$(echo "$SVC_JSON" | jq -r '.networkConfiguration.awsvpcConfiguration.assignPublicIp')"
if [ -z "$SUBNETS" ] || [ -z "$SGS" ]; then
    log_error "Could not read network config from $ECS_SERVICE service. Is it deployed?"
    exit 1
fi

# Best-effort wait for the service to be stable so we know the freshest task
# image (the one carrying delete_trust.py) is what our one-off task will run.
# Advisory, NOT a hard gate: services-stable is a 10-minute waiter that fails
# spuriously when the service is functionally healthy but mid-rollout (e.g.
# right after a force-redeploy, or during RDS-secret-rotation flap). A running
# task already implies the task-def is live, so on a timeout we warn + proceed
# rather than abort the delete.
log_info "Waiting for the $ECS_SERVICE service to reach a stable state..."
if aws_cmd ecs wait services-stable --cluster "$ECS_CLUSTER" --services "$ECS_SERVICE"; then
    log_success "$ECS_SERVICE service is stable."
else
    log_warn "services-stable did not complete in time — service may be mid-rollout. Proceeding anyway."
fi

log_info "Hard-deleting trust '$NAME' via a one-off ECS task..."
cmd_args=(uv run python -m flip_api.scripts.delete_trust --name "$NAME")
# `--args -- ` is required: cmd_args contains dash-prefixed values (-m, --name)
# and jq scans the whole argv for options regardless of `--args`. The `--`
# end-of-options marker is what makes jq treat the rest as positional. Same
# trick register-trusts.sh uses.
overrides="$(jq -n '{containerOverrides:[{name:"flip-api",command:$ARGS.positional}]}' --args -- "${cmd_args[@]}")"

net_cfg="awsvpcConfiguration={subnets=[${SUBNETS}],securityGroups=[${SGS}],assignPublicIp=${ASSIGN_PUB}}"

task_arn="$(aws_cmd ecs run-task \
    --cluster "$ECS_CLUSTER" --task-definition "$TASK_FAMILY" --launch-type FARGATE \
    --started-by "delete-trust" \
    --network-configuration "$net_cfg" \
    --overrides "$overrides" --query 'tasks[0].taskArn' --output text)"
task_id="${task_arn##*/}"
log_info "Task $task_id launched — waiting for stop..."
aws_cmd ecs wait tasks-stopped --cluster "$ECS_CLUSTER" --tasks "$task_id"

log_info "Reading task logs..."
log_events="$(aws_cmd logs get-log-events --log-group-name "$LOG_GROUP" \
    --log-stream-name "flip-api/flip-api/$task_id" --start-from-head \
    --query 'events[].message' --output text)"
# delete_trust prints one JSON object on stdout. `aws … --output text` joins
# events[] with TABs, so split on TAB and trim before matching the leading '{'.
result_json="$(echo "$log_events" | tr '\t' '\n' | sed 's/^[[:space:]]*//' | awk 'NF' | grep -E '^\{' | tail -n 1 || true)"
if [ -z "$result_json" ]; then
    log_error "No JSON object found in task logs for $task_id — script may have crashed before printing."
    echo "$log_events"
    exit 1
fi

status="$(echo "$result_json" | jq -r '.status')"
case "$status" in
    deleted)
        retired_slot="$(echo "$result_json" | jq -r '.retired_fl_kit_slot')"
        # Compact one-line summary of which dependent tables got cleaned and how many rows.
        cascade="$(echo "$result_json" | jq -r '.dependent_rows_deleted | to_entries | map("\(.key)=\(.value)") | join(", ")')"
        not_updated="$(echo "$result_json" | jq -r '(.fl_servers_not_updated // []) | join(", ")')"
        if [ -n "$not_updated" ]; then
            log_warn "The FL server was not told to refuse '$retired_slot' ($not_updated). The hub tries again before each job on that net; until then the slot's old kit can still connect."
            log_warn "If the FL server's kit policy does not grant disable_client yet, it refuses this every time: update it as fl-services/nvflare/README.md, \"Site authorization policy\", says."
        fi
        log_success "Deleted trust '$NAME' → retired FL kit slot '$retired_slot' (never handed out again; add-fl-kits makes a new one) + cascaded ($cascade)."
        ;;
    not_found)
        log_warn "Trust '$NAME' not found on the hub — nothing to delete."
        ;;
    in_active_job)
        models="$(echo "$result_json" | jq -r '.model_ids | join(", ")')"
        log_error "Trust '$NAME' is in a queued or running FL job, so nothing was deleted. Stop the training of these models, or let it finish, then run delete-trust again: $models"
        exit 1
        ;;
    *)
        log_error "Unexpected status '$status' from delete_trust: $result_json"
        exit 1
        ;;
esac

echo "$result_json"
