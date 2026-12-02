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
#   fl-quiesce.sh leave   once every service is stable, deployment mode off if a deploy turned it on
#
# Each runs `flip_api.scripts.fl_quiesce` as a one-off task on the deployed flip-api task definition
# and reads its FLIP_QUIESCE_RESULT line from the task's log. Never the task's exit code: Fargate
# misreports one-off tasks' exit codes, and GuardDuty's sidecar can be listed first.
#
# The apply role's session lasts an hour (max_session_duration), and the workflow assumes it afresh
# before each command, so the wait plus Fargate start-up must fit in that hour.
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
wait_seconds="${FL_QUIESCE_WAIT_SECONDS:-2400}"
startup_seconds="${FL_QUIESCE_STARTUP_SECONDS:-900}"
[[ "$wait_seconds" =~ ^[0-9]+$ && "$startup_seconds" =~ ^[0-9]+$ ]] ||
    die "FL_QUIESCE_WAIT_SECONDS and FL_QUIESCE_STARTUP_SECONDS must be whole numbers of seconds"
((wait_seconds + startup_seconds <= 3300)) ||
    die "FL_QUIESCE_WAIT_SECONDS + FL_QUIESCE_STARTUP_SECONDS must be at most 3300, to fit the apply role's one-hour session"
: "${GITHUB_OUTPUT:?GITHUB_OUTPUT is required}"

if [[ "$command" == leave ]]; then
    # Released only once the new FL services serve, or a held job would start against a half-replaced net.
    arns="$(aws ecs list-services --cluster "$cluster" --query 'serviceArns[]' --output text)" ||
        die "cannot list the cluster's services; deployment mode stays on. Turn it off from the admin page once they are stable."
    read -r -a services <<<"$arns"
    ((${#services[@]})) || die "the cluster lists no services; deployment mode stays on"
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

# A cancelled run stops its task, so an `enter` that has not yet turned deployment mode on never
# does: the Release FL step that follows would already have found nothing to release.
trap 'aws ecs stop-task --cluster "$cluster" --task "$task_id" --reason "fl-quiesce cancelled" >/dev/null; exit 1' INT TERM

# Allow the wait itself plus Fargate start-up and image pull.
deadline=$((SECONDS + wait_seconds + startup_seconds))
while :; do
    status="$(aws ecs describe-tasks --cluster "$cluster" --tasks "$task_id" --query 'tasks[0].lastStatus' --output text)" ||
        die "cannot read task $task_id's status; deployment mode may be on"
    [[ "$status" == STOPPED ]] && break
    if ((SECONDS > deadline)); then
        aws ecs stop-task --cluster "$cluster" --task "$task_id" --reason "fl-quiesce deadline" >/dev/null ||
            die "task $task_id did not finish in time and could not be stopped; deployment mode may be on"
        die "task $task_id did not finish in time and was stopped; deployment mode may be on"
    fi
    sleep 15
done
trap - INT TERM

# CloudWatch can lag the task's stop by a few seconds, and the stream may not exist yet.
stream="$service/$service/$task_id"
result=""
for _ in 1 2 3 4 5 6; do
    result="$(aws logs get-log-events --log-group-name "$log_group" --log-stream-name "$stream" --start-from-head \
        --query 'events[].message' --output text | tr '\t' '\n' | sed -n 's/^FLIP_QUIESCE_RESULT //p' | tail -n 1)" ||
        result=""
    [[ -n "$result" ]] && break
    sleep 5
done
if [[ -z "$result" ]] || ! jq -e 'type == "object"' >/dev/null 2>&1 <<<"$result"; then
    die "task $task_id reported no result; see $log_group/$stream"
fi
echo "result=$result" >>"$GITHUB_OUTPUT"

if [[ "$command" == leave ]]; then
    echo "Deployment mode released: $(jq -r .released <<<"$result")."
elif [[ "$(jq -r .quiesced <<<"$result")" != true ]]; then
    if [[ "$(jq -r .deployment_mode <<<"$result")" == false ]]; then
        die "deployment mode was turned off during the wait, so FL jobs were not held. No apply occurred."
    fi
    die "FL did not quiesce within ${wait_seconds}s (busy: $(jq -r '.busy // [] | join(", ")' <<<"$result")). No apply occurred. Release FL turns deployment mode off if a deploy turned it on; dispatch again later (with release_tag for a release apply)."
else
    echo 'Deployment mode is on and no FL net is BUSY.'
fi
