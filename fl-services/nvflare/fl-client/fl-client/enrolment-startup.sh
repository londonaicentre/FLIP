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
#   2. refuses a root certificate that is not the one the kit pins (startup/rootCA.pem), or a client
#      certificate that does not chain to it;
#   3. builds /app/startup, a scratch volume, from the kit's startup/ (read-only at KIT_STARTUP) and those three;
#   4. leaves a watcher behind that ends the client when the store's certificate changes, so the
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

# One certificate's identity: its fingerprint, or without openssl its text less any carriage returns.
cert_id() {
    if command -v openssl >/dev/null 2>&1; then
        openssl x509 -in "$1" -noout -fingerprint -sha256 2>/dev/null
    else
        tr -d '\r' <"$1" | cksum
    fi
}

# Whether the store's credential is one this kit trusts. The root the hub hands trust-api is only
# trusted when it is the certificate the kit carries; a store that starts empty (a Kubernetes Secret)
# pins nothing itself.
credential_trusted() {
    local root crt pinned
    root="$(net_file rootCA.pem)"
    crt="$(net_file client.crt)"
    if [ -e "$kit/rootCA.pem" ]; then
        pinned="$(cert_id "$kit/rootCA.pem")"
        if [ -z "$pinned" ] || [ "$pinned" != "$(cert_id "$root")" ]; then
            echo "❌ [fl-enrolment] the hub's FL root certificate is not the one this kit pins ($kit/rootCA.pem)" >&2
            return 1
        fi
        # The kit's file is the trust anchor from here on: the store's may hold more than it shows.
        root="$kit/rootCA.pem"
    elif [ "$(grep -c -e '-----BEGIN CERTIFICATE-----' "$root")" != 1 ]; then
        echo "❌ [fl-enrolment] $root must hold exactly one certificate" >&2
        return 1
    fi
    if command -v openssl >/dev/null 2>&1 && ! openssl verify -CAfile "$root" "$crt" >/dev/null 2>&1; then
        echo "❌ [fl-enrolment] the client certificate in $store does not chain to this net's root certificate" >&2
        return 1
    fi
}

if [ ! -e "$kit/rootCA.pem" ]; then
    echo "[fl-enrolment] WARNING: the kit in $kit carries no rootCA.pem, so no root certificate is pinned"
fi

waited=0
until credential_ready; do
    if [ $((waited % 60)) -eq 0 ]; then
        echo "[fl-enrolment] waiting for this trust's FL credential in $store (issued once a hub admin approves the enrolment)"
    fi
    sleep 5
    waited=$((waited + 5))
done

credential_trusted
cp -Lf "$kit"/* "$startup"/
install -m 0600 "$store/client.key" "$startup/client.key"
# A kit that pins a root has already supplied it; only an unpinned kit takes the store's.
[ -e "$kit/rootCA.pem" ] || cp -Lf "$(net_file rootCA.pem)" "$startup/rootCA.pem"
cp -Lf "$(net_file client.crt)" "$startup/client.crt"
echo "[fl-enrolment] $startup built from $kit and the credential in $store"

# Polled, never inotify: a Snowflake stage volume has none. A missing, empty or half-written
# certificate is waited out, one this kit does not trust is never acted on, and a new one must be
# seen at two polls running before it counts.
(
    seen=""
    while sleep "${FL_ENROLMENT_WATCH_SECONDS:-30}"; do
        crt="$(net_file client.crt)"
        sum="$([ -s "$crt" ] && cksum <"$crt" 2>/dev/null)" || { seen=""; continue; }
        if [ "$sum" = "$(cksum <"$startup/client.crt")" ] || ! credential_ready || ! credential_trusted; then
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
