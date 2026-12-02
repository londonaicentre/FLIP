#!/usr/bin/env bash
#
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

# Quiesce FL for this deploy (FLIP#2209), with the deploy's own AWS role rather than a hub login.
#
#   fl-quiesce.sh enter   deployment mode on, then wait up to FL_QUIESCE_WAIT_SECONDS for no BUSY net
#   fl-quiesce.sh leave   once every service is stable, deployment mode off if `enter` turned it on
#
# Each runs `flip_api.scripts.fl_quiesce` as a one-off task on the deployed flip-api task definition
# and reads its FLIP_QUIESCE_RESULT line from the task's log. Never the task's exit code: Fargate
# misreports one-off tasks' exit codes, and GuardDuty's sidecar can be listed first.
set -euo pipefail

die() {
    echo "::error title=FL quiesce::$*" >&2
    exit 1
}

command="${1:-}"
[[ "$command" == enter || "$command" == leave ]] || die "usage: fl-quiesce.sh enter|leave"
cluster="${ECS_CLUSTER:-flip-cluster}"
service="${ECS_SERVICE:-flip-api}"
log_group="${LOG_GROUP:-/ecs/flip-api}"
wait_seconds="${FL_QUIESCE_WAIT_SECONDS:-3600}"
[[ "$wait_seconds" =~ ^[0-9]+$ ]] || die "FL_QUIESCE_WAIT_SECONDS must be a whole number of seconds"
: "${GITHUB_OUTPUT:?GITHUB_OUTPUT is required}"

if [[ "$command" == leave ]]; then
    # Released only once the new FL services serve, or a held job would start against a half-replaced net.
    read -r -a services <<<"$(aws ecs list-services --cluster "$cluster" --query 'serviceArns[]' --output text)"
    for ((i = 0; i < ${#services[@]}; i += 10)); do
        aws ecs wait services-stable --cluster "$cluster" --services "${services[@]:i:10}" ||
            die "ECS services are not stable; deployment mode stays on. Turn it off from the admin page once they are."
    done
fi

service_json="$(aws ecs describe-services --cluster "$cluster" --services "$service" --query 'services[0]' --output json)"
task_definition="$(jq -r '.taskDefinition // empty' <<<"$service_json")"
network="$(jq -c '.networkConfiguration // empty' <<<"$service_json")"
[[ -n "$task_definition" && -n "$network" ]] || die "cannot read the $service service's task definition and network"

args=(uv run python -m flip_api.scripts.fl_quiesce "$command")
[[ "$command" == enter ]] && args+=(--wait-seconds "$wait_seconds")
overrides="$(jq -cn --arg name "$service" '{containerOverrides: [{name: $name, command: $ARGS.positional}]}' --args -- "${args[@]}")"

task_arn="$(aws ecs run-task --cluster "$cluster" --task-definition "$task_definition" --launch-type FARGATE \
    --started-by fl-quiesce --network-configuration "$network" --overrides "$overrides" \
    --query 'tasks[0].taskArn' --output text)"
[[ "$task_arn" == arn:* ]] || die "the $command task did not start"
task_id="${task_arn##*/}"
echo "Started task $task_id ($command)."

# Allow the wait itself plus Fargate start-up and image pull.
deadline=$((SECONDS + wait_seconds + 900))
until [[ "$(aws ecs describe-tasks --cluster "$cluster" --tasks "$task_id" --query 'tasks[0].lastStatus' --output text)" == STOPPED ]]; do
    if ((SECONDS > deadline)); then
        aws ecs stop-task --cluster "$cluster" --task "$task_id" --reason "fl-quiesce deadline" >/dev/null || true
        die "task $task_id did not finish in time and was stopped; deployment mode may be on"
    fi
    sleep 15
done

# CloudWatch can lag the task's stop by a few seconds.
stream="$service/$service/$task_id"
result=""
for _ in 1 2 3 4 5 6; do
    result="$(aws logs get-log-events --log-group-name "$log_group" --log-stream-name "$stream" --start-from-head \
        --query 'events[].message' --output text | tr '\t' '\n' | sed -n 's/^FLIP_QUIESCE_RESULT //p' | tail -n 1)"
    [[ -n "$result" ]] && break
    sleep 5
done
if [[ -z "$result" ]] || ! jq -e . >/dev/null <<<"$result"; then
    die "task $task_id reported no result; see $log_group/$stream"
fi
echo "result=$result" >>"$GITHUB_OUTPUT"

if [[ "$command" == enter ]]; then
    [[ "$(jq -r .quiesced <<<"$result")" == true ]] ||
        die "FL did not quiesce within ${wait_seconds}s (busy: $(jq -r '.busy | join(", ")' <<<"$result")). No apply occurred; deployment mode is released by this run, dispatch again later."
    echo 'Deployment mode is on and no FL net is BUSY.'
else
    echo "Deployment mode released: $(jq -r .released <<<"$result")."
fi
