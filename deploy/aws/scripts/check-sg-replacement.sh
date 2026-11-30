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

# Refuse a Terraform plan that replaces a security group in a way that cannot work (FLIP#2093).
#
# A group with a network interface in it (an ECS task, an EFS mount target, the RDS Proxy, a
# load balancer) cannot be deleted. Terraform replaces a group in one of two orders:
#
#   delete first   the old group's rules go, then its delete fails with DependencyViolation
#                  after 15 minutes. Whatever the group admitted is cut off until someone
#                  frees the interface by hand. This is how v0.16.0's production apply failed.
#   create first   works only under a `name_prefix`: a fixed `name` is still held by the old
#                  group, so the create fails (harmlessly, before anything is removed).
#
# So a replacement passes only when it creates first under a name_prefix, which is what
# ecs_sg.tf's groups do. This is not an FL question, so unlike check-fl-plan-impact.sh no
# fl_quiesced dispatch or stopped estate releases it.
#
# Usage:
#     terraform show -json plan.tfplan > plan.json
#     scripts/check-sg-replacement.sh plan.json
#
# Exit codes:
#     0  no security group is replaced, or every replacement creates first under a name_prefix
#     1  a replacement would fail: fix the group before applying
#     2  usage or parse error (never treated as "safe")

set -euo pipefail

die() {
    echo "❌ $*" >&2
    exit 2
}

PLAN_JSON="${1:-}"
[[ -n "${PLAN_JSON}" ]] || die "usage: $0 <plan.json>   (from: terraform show -json plan.tfplan)"
[[ -f "${PLAN_JSON}" ]] || die "no such file: ${PLAN_JSON}"
command -v jq >/dev/null 2>&1 || die "jq is required"

jq -e 'has("resource_changes")' "${PLAN_JSON}" >/dev/null 2>&1 ||
    die "${PLAN_JSON} has no 'resource_changes' key — not a 'terraform show -json' plan document"

# One line per refused replacement: "<order>\t<address>".
hits="$(jq -r '
    .resource_changes[]
    | select(.type == "aws_security_group")
    | select(.change.actions == ["delete", "create"]
        or (.change.actions == ["create", "delete"] and ((.change.after.name_prefix // "") == "")))
    | "\(if .change.actions[0] == "delete" then "delete first" else "fixed name" end)\t\(.address)"
' "${PLAN_JSON}")" || die "${PLAN_JSON} could not be read as a plan document"

if [[ -z "${hits}" ]]; then
    echo "✅ No security group replacement in ${PLAN_JSON} that would fail."
    exit 0
fi

echo "🛑 This plan replaces security groups in a way that fails while anything is attached to them:" >&2
while IFS=$'\t' read -r order address; do
    printf '     %-14s %s\n' "${order}" "${address}" >&2
done <<<"${hits}"
cat >&2 <<'EOF'

   delete first: the old group's rules are removed, then its delete fails with
                 DependencyViolation, and whatever it admitted is cut off.
   fixed name:   the replacement cannot take the name the old group still holds.

   Fix the group in this change: give it `name_prefix` instead of `name` and
   `lifecycle { create_before_destroy = true }`, and give the same lifecycle to every
   aws_security_group_rule that names it (see deploy/aws/ecs_sg.tf). Or undo the edit
   that forces the replacement (a description, name or VPC change).

   Runbook: deploy/aws/README.md, "Replacing a security group".
EOF

if [[ -n "${GITHUB_STEP_SUMMARY:-}" ]]; then
    {
        echo "### 🛑 Security group replacement would fail"
        echo
        echo "| Order | Resource |"
        echo "| --- | --- |"
        while IFS=$'\t' read -r order address; do
            echo "| ${order} | \`${address}\` |"
        done <<<"${hits}"
        echo
        echo "Give the group \`name_prefix\` and \`create_before_destroy\` (its rules too), or undo"
        echo "the edit that forces the replacement. See deploy/aws/README.md, \"Replacing a security group\"."
    } >>"${GITHUB_STEP_SUMMARY}"
fi

if [[ -n "${GITHUB_ACTIONS:-}" ]]; then
    echo "::error title=Security group replacement would fail::This plan replaces a security group delete-first or under a fixed name, which fails while a task, mount target, proxy or load balancer is attached (FLIP#2093). See the job summary."
fi

exit 1
