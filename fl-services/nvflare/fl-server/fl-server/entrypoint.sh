#!/bin/bash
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


# The FLARE workspace: the kit's start scripts take it to be the directory above startup/, and
# FLARE writes its pid files, logs and per-job run directories there. /app unless the kit is
# mounted elsewhere, as on ECS, where /app is on the read-only root filesystem (FLIP#1795).
WORKSPACE="${FL_WORKSPACE:-/app}"
if [ ! -f "$WORKSPACE/startup/start.sh" ] || [ ! -w "$WORKSPACE" ]; then
    echo "❌ no FLARE kit in $WORKSPACE (FL_WORKSPACE), or the directory is not writable"
    exit 1
fi

# Make scripts executable
chmod +x "$WORKSPACE/startup/start.sh"
chmod +x "$WORKSPACE/startup/sub_start.sh"
chmod +x "$WORKSPACE/startup/stop_fl.sh"

#################################################################
###### Log config ###############################################
#################################################################
# Define default log level if not set
export LOG_LEVEL=${LOG_LEVEL:-INFO}

LOG_TEMPLATE="$WORKSPACE/local/log_config.template.json"
LOG_CFG="$WORKSPACE/local/log_config.json"

# Use envsubst to replace environment variables in the template
echo "🔧 Generating log_config.json from template..."
envsubst < "$LOG_TEMPLATE" > "$LOG_CFG" || { echo "❌ cannot write ${LOG_CFG}"; exit 1; }
echo "✅ log_config.json written to ${LOG_CFG}"
#################################################################

# Optional: Activate virtual env if needed
source /opt/flip/.venv/bin/activate

# FLIP's server site components (FLIP#1390): FLARE loads local/*__p_resources.json into the
# server's parent process, where its job scheduler runs. Without it a job FLARE cannot schedule
# never reaches the hub, so refuse to start rather than run blind.
if ! python -m flip.nvflare.server_site_config "$WORKSPACE/local"; then
    echo "❌ cannot register FLIP's server components in $WORKSPACE/local"
    exit 1
fi

# Clean up stale daemon PID before starting
rm -f "$WORKSPACE/pid.fl" "$WORKSPACE/daemon_pid.fl"

# Start FL server
echo "[entrypoint] Starting FL server with:"
echo "  LOG_LEVEL=${LOG_LEVEL}"
cd "$WORKSPACE/startup"

# Call the startup script with the provided parameters
./start.sh

# Handle graceful shutdown
trap "echo '[entrypoint] Caught SIGTERM, stopping ...'; $WORKSPACE/startup/stop_fl.sh && rm -f $WORKSPACE/pid.fl $WORKSPACE/daemon_pid.fl" SIGTERM

# Wait for background processes
wait
