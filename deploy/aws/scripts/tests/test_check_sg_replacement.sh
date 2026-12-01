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
#

# Black-box tests for scripts/check-sg-replacement.sh (FLIP#2093), driven against synthetic
# `terraform show -json` documents.
#
# Usage:
#     bash deploy/aws/scripts/tests/test_check_sg_replacement.sh

set -u

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCRIPT="$(cd "${HERE}/.." && pwd)/check-sg-replacement.sh"

unset GITHUB_ACTIONS GITHUB_STEP_SUMMARY

TEST_ROOT="$(mktemp -d)"
trap 'rm -rf "${TEST_ROOT}"' EXIT

PASS=0
FAIL=0

# A plan with one change: type, address, actions (comma-separated), and the planned
# name_prefix ("-" for none).
plan_with() {
    local out="${TEST_ROOT}/plan-${RANDOM}.json"
    jq -n --arg t "$1" --arg a "$2" --arg acts "$3" --arg p "$4" '{
        format_version: "1.2",
        resource_changes: [{
            type: $t, address: $a,
            change: {actions: ($acts | split(",")), after: (if $p == "-" then {name: "x"} else {name_prefix: $p} end)}
        }]
    }' >"${out}"
    echo "${out}"
}

expect() {
    local want="$1" label="$2" plan="$3"
    local got=0
    "${SCRIPT}" "${plan}" >"${TEST_ROOT}/out" 2>&1 || got=$?
    if [[ "${got}" == "${want}" ]]; then
        echo "   ✅ ${label}"
        PASS=$((PASS + 1))
    else
        echo "   ❌ ${label}: exit ${got}, want ${want}"
        sed 's/^/      /' "${TEST_ROOT}/out"
        FAIL=$((FAIL + 1))
    fi
}

echo "check-sg-replacement.sh"

expect 0 "no change at all" \
    "$(plan_with aws_security_group aws_security_group.ecs_fl_api no-op ecs-fl-api-)"
expect 0 "an in-place update (a tag)" \
    "$(plan_with aws_security_group aws_security_group.ecs_fl_api update ecs-fl-api-)"
expect 0 "a new group" \
    "$(plan_with aws_security_group aws_security_group.ecs_fl_api create ecs-fl-api-)"
expect 0 "create first under a name_prefix (ecs_sg.tf)" \
    "$(plan_with aws_security_group aws_security_group.ecs_fl_api create,delete ecs-fl-api-)"
expect 0 "a rule replaced delete first (not a group)" \
    "$(plan_with aws_security_group_rule aws_security_group_rule.x delete,create -)"
expect 1 "delete first (the v0.16.0 failure)" \
    "$(plan_with aws_security_group aws_security_group.ecs_fl_api delete,create -)"
expect 1 "delete first even under a name_prefix" \
    "$(plan_with aws_security_group aws_security_group.ecs_fl_api delete,create ecs-fl-api-)"
expect 1 "create first under a fixed name (a rule's create_before_destroy inherited)" \
    "$(plan_with aws_security_group module.alb_security_group.aws_security_group.security_group create,delete -)"

echo '{"format_version":"1.2"}' >"${TEST_ROOT}/not-a-plan.json"
expect 2 "a document without resource_changes" "${TEST_ROOT}/not-a-plan.json"
expect 2 "a missing file" "${TEST_ROOT}/absent.json"

out="$(GITHUB_ACTIONS=true GITHUB_STEP_SUMMARY="${TEST_ROOT}/summary" "${SCRIPT}" \
    "$(plan_with aws_security_group aws_security_group.ecs_fl_api delete,create -)" 2>&1)"
if grep -q '::error title=Security group replacement would fail' <<<"${out}" &&
    grep -q 'aws_security_group.ecs_fl_api' "${TEST_ROOT}/summary"; then
    echo "   ✅ a refusal is annotated and summarised in Actions"
    PASS=$((PASS + 1))
else
    echo "   ❌ a refusal is annotated and summarised in Actions"
    FAIL=$((FAIL + 1))
fi

echo
echo "${PASS} passed, ${FAIL} failed"
[[ "${FAIL}" -eq 0 ]]
