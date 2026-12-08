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
# Run one auto-upgrade tick now (FLIP#2173): a Job made from the trust's own upgrade-agent CronJob, so it
# has the agent's image, identity and arguments, then its log. With --dry-run the agent prints its
# decision and changes nothing. Exits with the Job's outcome.
#
#   upgrade-agent-tick.sh --namespace <ns> [--dry-run]       (KUBECTL may carry --context)

set -euo pipefail

KUBECTL=${KUBECTL:-kubectl}
namespace=""
dry_run=""
while [[ $# -gt 0 ]]; do
    case "$1" in
        --namespace) namespace=$2; shift 2 ;;
        --dry-run) dry_run=1; shift ;;
        *) echo "usage: $0 --namespace <ns> [--dry-run]" >&2; exit 2 ;;
    esac
done
[[ -n "$namespace" ]] || { echo "usage: $0 --namespace <ns> [--dry-run]" >&2; exit 2; }
kc() { $KUBECTL -n "$namespace" "$@"; }

cronjob=$(kc get cronjob -o name | grep -- '-upgrade-agent$' | head -n1 || true)
[[ -n "$cronjob" ]] || { echo "❌ no upgrade-agent CronJob in $namespace: is autoUpgrade.enabled on?" >&2; exit 1; }

job="upgrade-agent-manual-$(date +%s)"
kc create job "$job" --from="$cronjob" --dry-run=client -o json |
    python3 -c 'import json, sys
job = json.load(sys.stdin)
if sys.argv[1]:
    job["spec"]["template"]["spec"]["containers"][0]["args"].append("--dry-run")
json.dump(job, sys.stdout)' "$dry_run" |
    kc create -f - >/dev/null
echo "▶ $job${dry_run:+ (dry run)} from $cronjob"

# Follow the log once the pod has started; a pod that never leaves Pending is reported by the wait below.
for _ in $(seq 1 60); do
    phase=$(kc get pod -l job-name="$job" -o jsonpath='{.items[0].status.phase}' 2>/dev/null || true)
    [[ -n "$phase" && "$phase" != Pending ]] && break
    sleep 5
done
kc logs -f "job/$job" || true

for _ in $(seq 1 30); do
    if [[ "$(kc get job "$job" -o jsonpath='{.status.succeeded}')" == 1 ]]; then
        echo "✅ $job finished"
        exit 0
    fi
    if [[ -n "$(kc get job "$job" -o jsonpath='{.status.failed}')" ]]; then
        echo "❌ $job failed: kubectl -n $namespace describe job $job" >&2
        exit 1
    fi
    sleep 5
done
echo "❌ $job has not finished: kubectl -n $namespace get job $job" >&2
exit 1
