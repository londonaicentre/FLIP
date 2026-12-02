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

# Every write the NVFLARE fl-client needs in its kit, done once before the client starts (FLIP#1570), so
# the client mounts the kit's local/ and startup/ read-only: the kit and the rendered site config are
# read-only to the running client. Run as the client's user by the fl-client-init Compose service and
# the chart's fl-client-init init container:
#
#   /opt/flip/fl-client-init.sh <kit dir>     # the dir holding the kit's local/ and startup/
#
# Reads NUM_AVAILABLE_GPUS, MEMORY_PER_GPU_IN_GIB, LOG_LEVEL, FL_SITE_PRIVACY_*, ACCESS_POLICY_FILE and
# FL_EDGE_PORT, as the client would. Any failure, an invalid site privacy configuration included, fails the step, and the
# client, which waits for it, does not start (fail closed).
set -euo pipefail

kit="${1:?usage: fl-client-init.sh <kit dir holding local/ and startup/>}"
kit="${kit%/}"

# Under a kit's FLIP_UID (FLIP#1731) this uid has no passwd entry, as in the client's entrypoint.sh.
if ! id -un >/dev/null 2>&1 || [ ! -w "${HOME:-/}" ]; then
    export HOME=/tmp USER=flip LOGNAME=flip
fi

if [ ! -w "$kit/local" ]; then
    echo "[fl-client-init] cannot write $kit/local: it must be owned by uid $(id -u), the client's user" >&2
    exit 1
fi
# Provisioning ships these executable; set the bit for a kit copied without it.
chmod u+x "$kit/startup/start.sh" "$kit/startup/sub_start.sh" "$kit/startup/stop_fl.sh" 2>/dev/null || true

# The kit's per-deployment files, from the kit's own defaults: local/resources.json (the GPUs NVFLARE's
# scheduler is told this client has, FLIP#1509), local/log_config.json and the FL server port in
# startup/fed_client.json (FLIP#2051). It drops the previous render first, so a failure leaves this kit
# without one and its client refuses to start.
python -m flip.nvflare.site_config "$kit"

# Site privacy policy (FLIP#851, FLIP#1259): render local/privacy.json from FL_SITE_PRIVACY_* or the
# governance document's [fl_privacy.nvflare] section, or remove a stale render when neither is set.
python -m flip.nvflare.site_policy "$kit/local/privacy.json"
