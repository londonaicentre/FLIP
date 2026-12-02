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

# Compare the newly planned FL changes with the changes presented for approval.
# An absent or malformed classification must never be interpreted as a safe plan.
# With approval_required=false (staging under the deploy's own quiesce, FLIP#2209)
# only the classification is checked: no person approved, the quiesce gates instead.
set -euo pipefail

impact="${1:-}"
fingerprint="${2:-}"
approved_impact="${3:-}"
approved_fingerprint="${4:-}"
approval_result="${5:-}"
approval_attempt="${6:-}"
run_attempt="${7:-}"
approval_required="${8:-true}"

valid_classification() {
    [[ "$1" == false && "$2" == none ]] ||
        [[ "$1" == true && "$2" =~ ^[0-9a-f]{64}$ ]]
}

if ! valid_classification "$impact" "$fingerprint" ||
    ! valid_classification "$approved_impact" "$approved_fingerprint"; then
    echo '::error::Missing or invalid FL-impact classification; refusing to apply.' >&2
    exit 1
fi

if [[ "$approval_required" == false ]]; then
    echo 'FL impact classified; no approval is required for this estate.'
    exit 0
fi

if [[ "$impact" == true ]] && {
    [[ "$approval_result" != success ]] || [[ "$approved_impact" != true ]] ||
        [[ "$fingerprint" != "$approved_fingerprint" ]]
}; then
    echo '::error::FL impact changed since planning or was not approved. No apply occurred; dispatch a new run for a fresh approval.' >&2
    exit 1
fi

# A re-run of failed jobs reuses the earlier attempt's approval, given for a
# quiescence that may have ended since.
if [[ "$impact" == true ]] && [[ ! "$run_attempt" =~ ^[1-9][0-9]*$ || "$approval_attempt" != "$run_attempt" ]]; then
    echo "::error::The FL approval was given in attempt ${approval_attempt:-unknown}, not this attempt (${run_attempt:-unknown}). No apply occurred; re-run all jobs for a fresh approval." >&2
    exit 1
fi

echo 'FL impact has been checked against the approved plan.'
