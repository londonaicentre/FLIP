#!/bin/sh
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

# Serves a renewed certificate without a restart (FLIP#2613), run by the nginx image's entrypoint after
# 30-web-tls.sh. nginx reads tls.crt and tls.key only when it starts or reloads, so a loop left running
# beside it checks the two files every minute and reloads nginx when they change.
#
# `nginx -s reload` loads the new pair itself before it signals the running nginx. A pair it refuses (half
# copied, or a key that does not match) leaves the old certificate served; it is logged once and tried again
# every minute.
set -eu

dir=/etc/nginx/tls
log() { echo "50-web-tls-reload.sh: $*"; }
checksum() { cat "$dir/tls.crt" "$dir/tls.key" 2>/dev/null | sha256sum; }

served="$(checksum)"
refused=
while sleep "${WEB_TLS_RELOAD_SECONDS:-60}"; do
	now="$(checksum)"
	[ "$now" != "$served" ] || continue
	if error="$(nginx -s reload 2>&1)"; then
		served="$now"
		log "the certificate changed: nginx reloaded."
	elif [ "$now" != "$refused" ]; then
		refused="$now"
		log "ERROR: the certificate changed but nginx refused it, so the old one is still served. Trying again"
		log "       every minute. nginx said: $error"
	fi
done </dev/null &
