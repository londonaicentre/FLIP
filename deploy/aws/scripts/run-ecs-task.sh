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

# Run a one-shot Fargate task to the end and exit with its container's exit code.
# Called from Terraform (db_app_role.tf).
#
# Usage: run-ecs-task.sh <cluster> <task-definition> <container> <subnets,comma-separated> <security-group> <region>

set -euo pipefail

[ $# -eq 6 ] || { sed -n 's/^# Usage: /Usage: /p' "$0" >&2; exit 2; }
CLUSTER=$1 TASK_DEFINITION=$2 CONTAINER=$3 SUBNETS=$4 SECURITY_GROUP=$5 REGION=$6

# A role created in the same apply is not usable everywhere at once (FLIP#1878), and
# shows in two ways, each retried for up to a minute and nothing else: run-task refuses
# to assume it, or the task starts and ECS is denied the image or a secret with it.
RUN_TASK_ERR=$(mktemp)
trap 'rm -f "$RUN_TASK_ERR"' EXIT

for ATTEMPT in 1 2 3 4 5 6; do
  TASK_ARN=""
  for _ in 1 2 3 4 5 6; do
    TASK_ARN=$(aws ecs run-task \
      --cluster "$CLUSTER" \
      --task-definition "$TASK_DEFINITION" \
      --launch-type FARGATE \
      --network-configuration "awsvpcConfiguration={subnets=[$SUBNETS],securityGroups=[$SECURITY_GROUP],assignPublicIp=DISABLED}" \
      --count 1 \
      --region "$REGION" \
      --no-cli-pager \
      --query 'tasks[0].taskArn' \
      --output text 2>"$RUN_TASK_ERR") && break
    cat "$RUN_TASK_ERR" >&2
    grep -q "unable to assume the role" "$RUN_TASK_ERR" || exit 1
    TASK_ARN=""
    sleep 10
  done
  # "None": run-task succeeded but started nothing (its `failures` list says why).
  if [ -z "$TASK_ARN" ] || [ "$TASK_ARN" = "None" ]; then
    echo "ECS started no $CONTAINER task from $TASK_DEFINITION." >&2
    exit 1
  fi

  echo "$CONTAINER task: $TASK_ARN"

  aws ecs wait tasks-stopped --cluster "$CLUSTER" --tasks "$TASK_ARN" --region "$REGION"

  # The task's own container, by name: describe-tasks also lists the GuardDuty Runtime
  # Monitoring sidecar, often first (FLIP#1447).
  EXIT_CODE=$(aws ecs describe-tasks \
    --cluster "$CLUSTER" \
    --tasks "$TASK_ARN" \
    --region "$REGION" \
    --query "tasks[0].containers[?name=='$CONTAINER'].exitCode | [0]" \
    --output text)
  if [ -n "$EXIT_CODE" ] && [ "$EXIT_CODE" != "None" ]; then
    break
  fi

  REASON=$(aws ecs describe-tasks --cluster "$CLUSTER" --tasks "$TASK_ARN" --region "$REGION" \
    --query 'tasks[0].stoppedReason' --output text)
  echo "The $CONTAINER task never ran: $REASON" >&2
  if [ "$ATTEMPT" = 6 ] || ! grep -qiE "AccessDenied|not authorized to perform" <<<"$REASON"; then
    exit 1
  fi
  sleep 10
done

if [ "$EXIT_CODE" != "0" ]; then
  echo "The $CONTAINER task failed with exit code $EXIT_CODE; its output is in the task's CloudWatch log stream." >&2
  exit 1
fi

echo "The $CONTAINER task completed."
