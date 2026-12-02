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

# Called under the staging mutation lock, immediately before an automatic stop.
# Any API or parse error fails closed, leaving the estate running.
set -euo pipefail
: "${GITHUB_REPOSITORY:?GITHUB_REPOSITORY is required}"
: "${GITHUB_OUTPUT:?GITHUB_OUTPUT is required}"

for status in in_progress queued waiting pending requested; do
    count="$(gh api "repos/${GITHUB_REPOSITORY}/actions/workflows/terraform_apply.yml/runs?branch=develop&status=${status}&per_page=1" --jq .total_count)"
    [[ "$count" =~ ^[0-9]+$ ]] || { echo "Invalid deployment count for ${status}: ${count}" >&2; exit 1; }
    if [[ "$count" -gt 0 ]]; then
        echo 'proceed=false' >> "$GITHUB_OUTPUT"
        if [[ "$status" == waiting ]]; then
            # Its apply needs the estate up, but nobody may be coming to approve it.
            echo '::warning title=Staging left running::A staging deployment is waiting for FL quiescence approval. Staging stays up until it is approved, rejected or cancelled.'
        else
            echo 'A staging deployment is active; leaving staging running.'
        fi
        exit 0
    fi
done
echo 'proceed=true' >> "$GITHUB_OUTPUT"
