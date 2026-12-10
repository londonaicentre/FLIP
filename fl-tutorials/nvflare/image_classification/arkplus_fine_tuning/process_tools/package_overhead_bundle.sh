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
#
# `make package-overhead-bundle`: extract metrics from the last simulator run (`make round-metrics`) and
# bundle them with the workspace logs (model files excluded), config.json, .env.app, and host info (GPU,
# OS, git commit) into arkplus_sim_experiment_<host>_<stamp>.zip (.tar.gz when zip is not installed),
# in the tutorial directory. Split out from `reproduce-overhead` so a finished run can be re-packaged
# without re-simulating. Runs from the tutorial directory, as make does: round-metrics is its target.
#
# Environment, from the tutorial's Makefile: MAKE, APP_DIR, REPO_ROOT, WORKSPACE, METRICS_OUT and
# OVERHEAD_ROUNDS.

set -e

: "${MAKE:?}" "${APP_DIR:?}" "${REPO_ROOT:?}" "${WORKSPACE:?}" "${METRICS_OUT:?}"

stamp="$(date +%Y%m%dT%H%M%S)"; host="$(hostname -s)"
run_name="simulator-arkplus-${host}-${stamp}"
# MAKE is a command line, split into words as make expanded it.
# shellcheck disable=SC2086
$MAKE --no-print-directory round-metrics RUN_NAME="$run_name"
out="$METRICS_OUT/$run_name"
observed_rounds="$(tail -n +2 "$out/rounds.tsv" 2>/dev/null | wc -l | tr -d ' ')"
mkdir -p "$out/logs" "$out/provenance"
( cd "$WORKSPACE" && find . -type f \
	\( -name 'log*.txt' -o -name '*.log' -o -name 'log.json' -o -name 'error_log.txt' \) \
	-print0 | while IFS= read -r -d '' f; do
		sz=$(stat -c%s "$f" 2>/dev/null || stat -f%z "$f" 2>/dev/null || echo 0)
		if [ "$sz" -ge 67108864 ]; then
			echo "⚠️  Excluding $f from bundle logs/ (size ${sz} bytes, >= 64 MiB cap)" \
				"— the fl-server log is the most important file here, so check this isn't it"
		else
			{ mkdir -p "$out/logs/$(dirname "$f")" && cp "$f" "$out/logs/$f"; } \
				|| { echo "❌ Failed to copy $f into bundle logs/" >&2; exit 1; }
		fi
	done )
cp "$APP_DIR/app_files/config.json" "$out/provenance/config.json"
cp "$APP_DIR/.env.app" "$out/provenance/env.app.txt" 2>/dev/null || true
{ echo "generated: $(date +%Y-%m-%dT%H:%M:%S%z)"
  echo "host: $(hostname)"
  echo "git_commit: $(git -C "$REPO_ROOT" rev-parse HEAD 2>/dev/null || echo unknown)"
  echo "git_branch: $(git -C "$REPO_ROOT" rev-parse --abbrev-ref HEAD 2>/dev/null || echo unknown)"
  echo "overhead_rounds: ${observed_rounds:-$OVERHEAD_ROUNDS}" \
    "(observed in rounds.tsv; requested OVERHEAD_ROUNDS=$OVERHEAD_ROUNDS)"
  echo "workspace: $WORKSPACE"
  echo; uname -a
  echo; nvidia-smi 2>/dev/null || echo "nvidia-smi unavailable"
} > "$out/provenance/host_info.txt"
if command -v zip >/dev/null 2>&1; then
	archive="$APP_DIR/arkplus_sim_experiment_${host}_${stamp}.zip"
	( cd "$METRICS_OUT" && zip -qr "$archive" "$run_name" )
else
	archive="$APP_DIR/arkplus_sim_experiment_${host}_${stamp}.tar.gz"
	tar -czf "$archive" -C "$METRICS_OUT" "$run_name"
fi
echo ""; echo "📦 Experiment bundle ready to send back: $archive"
