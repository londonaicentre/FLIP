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

# The NVFLARE fl-client's start-up when its credential comes from enrolment (FL_ENROLMENT=true, FLIP#1851).
# The kit then carries no private key: trust-api makes it on the trust and keeps it, with the certificate
# the hub issues, in the store at FL_ENROLMENT_DIR. Called by entrypoint.sh before it starts the client:
#
#   1. waits until the store holds client.key and this net's client.crt and rootCA.pem;
#   2. builds /app/startup, a scratch volume, from the kit's startup/ (read-only at KIT_STARTUP) and those three;
#   3. leaves a watcher behind that ends the client when the store's certificate changes, so the
#      container's restart policy starts it again on the new one. trust-api swaps a renewal in only
#      while no job runs.
#
# Reads FL_NET (net-1), FL_ENROLMENT_DIR (/fl-enrolment), KIT_STARTUP (/app/kit-startup),
# FL_STARTUP_DIR (/app/startup) and FL_ENROLMENT_WATCH_SECONDS (30).
set -euo pipefail

store="${FL_ENROLMENT_DIR:-/fl-enrolment}"
net="${FL_NET:?FL_NET must name the net of this client, e.g. net-1}"
kit="${KIT_STARTUP:-/app/kit-startup}"
startup="${FL_STARTUP_DIR:-/app/startup}"

# A per-net file: nested in a directory store, flat (net-1__client.crt) where a Kubernetes Secret is mounted.
net_file() {
    if [ -e "$store/$net/$1" ]; then echo "$store/$net/$1"; else echo "$store/${net}__$1"; fi
}

# Whether the store holds a whole credential. trust-api writes the certificate last, so a key that is
# not the certificate's pair is a renewal half-written: wait for the rest.
credential_ready() {
    local crt
    crt="$(net_file client.crt)"
    if [ ! -s "$store/client.key" ] || [ ! -s "$crt" ] || [ ! -s "$(net_file rootCA.pem)" ]; then
        return 1
    fi
    command -v openssl >/dev/null 2>&1 || return 0
    [ "$(openssl x509 -in "$crt" -noout -pubkey 2>/dev/null)" = "$(openssl pkey -in "$store/client.key" -pubout 2>/dev/null)" ]
}

waited=0
until credential_ready; do
    if [ $((waited % 60)) -eq 0 ]; then
        echo "[fl-enrolment] waiting for this trust's FL credential in $store (issued once a hub admin approves the enrolment)"
    fi
    sleep 5
    waited=$((waited + 5))
done

cp -Lf "$kit"/* "$startup"/
install -m 0600 "$store/client.key" "$startup/client.key"
cp -Lf "$(net_file client.crt)" "$startup/client.crt"
cp -Lf "$(net_file rootCA.pem)" "$startup/rootCA.pem"
echo "[fl-enrolment] $startup built from $kit and the credential in $store"

# Polled, never inotify: a Snowflake stage volume has none. A missing, empty or half-written
# certificate is waited out, and a new one must be seen at two polls running before it counts.
(
    seen=""
    while sleep "${FL_ENROLMENT_WATCH_SECONDS:-30}"; do
        crt="$(net_file client.crt)"
        sum="$([ -s "$crt" ] && cksum <"$crt" 2>/dev/null)" || { seen=""; continue; }
        if [ "$sum" = "$(cksum <"$startup/client.crt")" ] || ! credential_ready; then
            seen=""
        elif [ "$sum" != "$seen" ]; then
            seen="$sum"
        else
            echo "[fl-enrolment] the certificate in $store changed: stopping the fl-client so it restarts on the new one"
            # Every process of the container shares the entrypoint's group; entrypoint.sh exits non-zero on it.
            kill -TERM 0
        fi
    done
) &
