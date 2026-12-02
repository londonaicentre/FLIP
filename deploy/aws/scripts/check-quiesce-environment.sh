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

# GitHub creates a missing environment without protection. Check before the
# approval job is scheduled so a typo or missing configuration cannot let it run.
set -euo pipefail
: "${GITHUB_REPOSITORY:?GITHUB_REPOSITORY is required}"
: "${APPROVAL_ENV:?APPROVAL_ENV is required}"

if ! gh api "repos/${GITHUB_REPOSITORY}/environments/${APPROVAL_ENV}" |
    jq -e 'any(.protection_rules[]?; .type == "required_reviewers" and (.reviewers | length > 0))' >/dev/null; then
    echo "::error::${APPROVAL_ENV} must exist with required reviewers before this deployment can wait safely." >&2
    exit 1
fi
