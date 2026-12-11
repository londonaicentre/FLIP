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

# `make xnat-check-ports`: refuse XNAT ports that cannot both be published (the Makefile comment above the
# target says why). Exits non-zero, having changed nothing, on a refusal.
#
# Environment (all set by the target):
#   KIT, KIT_FILE    the trust and its kit file, for the messages (the ports come from the kit)
#   XNAT_PORT        the DICOM receiver's port (the kit's, else 8104)
#   XNAT_WEB_PORT    the web UI's port (the kit's, else XNAT_PORT)
#   XNAT_LOOPBACK_PORT xnat-web's plain-HTTP port on the host's loopback (the kit's, else XNAT_WEB_PORT + 10000)
#   XNAT_STACK       this trust's XNAT Compose project (the name its swarm stack had before FLIP#2356)
#   REAL_PACS        non-empty when the kit names a real PACS: its receiver is then published on the host
#                    and the port must be free on the node

if [ ! -f "$KIT_FILE" ]; then
	echo "ERROR: kit file $KIT_FILE not found from $(pwd): XNAT_PORT and XNAT_WEB_PORT are read from it."
	exit 1
fi
if ! echo "$XNAT_PORT" | grep -qE '^[0-9]+$'; then
	echo "ERROR: XNAT_PORT must be numeric for KIT=$KIT, got '$XNAT_PORT'"
	exit 1
fi
if ! echo "$XNAT_WEB_PORT" | grep -qE '^[0-9]+$'; then
	echo "ERROR: XNAT_WEB_PORT must be numeric for KIT=$KIT, got '$XNAT_WEB_PORT'"
	exit 1
fi
# xnat-web's plain-HTTP port on the host's loopback, for the Container Service's jobs (FLIP#2524).
if ! echo "$XNAT_LOOPBACK_PORT" | grep -qE '^[0-9]+$' || [ "$XNAT_LOOPBACK_PORT" -gt 65535 ]; then
	echo "ERROR: xnat-web's loopback port for KIT=$KIT is '$XNAT_LOOPBACK_PORT': XNAT_WEB_PORT + 10000 unless the kit"
	echo "       ($KIT_FILE) sets XNAT_LOOPBACK_PORT. Set XNAT_LOOPBACK_PORT to a free port up to 65535."
	exit 1
fi
if [ "$XNAT_LOOPBACK_PORT" = "$XNAT_PORT" ] || [ "$XNAT_LOOPBACK_PORT" = "$XNAT_WEB_PORT" ]; then
	echo "ERROR: XNAT_LOOPBACK_PORT ($XNAT_LOOPBACK_PORT) must differ from XNAT_PORT and XNAT_WEB_PORT in $KIT_FILE."
	exit 1
fi
if [ "$XNAT_PORT" = "$XNAT_WEB_PORT" ]; then
	echo "ERROR: the web UI and, for a real PACS, the DICOM receiver are published on the host, so"
	echo "       XNAT_WEB_PORT ($XNAT_WEB_PORT) and XNAT_PORT ($XNAT_PORT) must differ."
	echo "       They were one variable until FLIP#993, when XNAT_PORT was the web UI's port: set both in"
	echo "       the kit file ($KIT_FILE), e.g. XNAT_PORT=8104 (DICOM) and XNAT_WEB_PORT=8105 (web UI)."
	echo "       Nothing was changed."
	exit 1
fi
[ -n "$REAL_PACS" ] || exit 0

# A real PACS's receiver is published on the host (FLIP#1143), so a port another process holds fails
# xnat-web to start. This XNAT's own publication is not a conflict: the update stops it first. Before
# FLIP#2356 it was a swarm service's, which an upgrade replaces in the same way.
ours=" $(docker ps --filter "label=com.docker.compose.project=${XNAT_STACK}" \
	--filter label=com.docker.compose.service=xnat-web --format '{{.Ports}}' 2>/dev/null \
	| grep -oE ':[0-9]+->' | tr -d ':->' | tr '\n' ' ') $(docker service inspect "${XNAT_STACK}_xnat-web" \
	--format '{{range .Endpoint.Ports}} {{.PublishedPort}}{{end}}' 2>/dev/null)"
case "$ours " in *" $XNAT_PORT "*) exit 0;; esac
probe='command -v ss >/dev/null || { echo NO_SS; exit 0; }; ss -ltnH "sport = :'"$XNAT_PORT"'" && echo PROBED'
ctx="$(docker context show 2>/dev/null)"
case "$(docker context inspect "$ctx" --format '{{.Endpoints.docker.Host}}' 2>/dev/null)" in
	ssh://*) held="$(ssh -o BatchMode=yes "$ctx" "$probe" 2>/dev/null)";;
	*) held="$(sh -c "$probe" 2>/dev/null)";;
esac
case "$held" in
	NO_SS) why="ss is not installed on the node";; *PROBED) why="";; *) why="the probe did not run on the node";;
esac
held="$(printf '%s\n' "$held" | grep -v '^PROBED$')"
if [ -n "$why" ]; then
	echo "⚠️  $why: not checking that XNAT_PORT $XNAT_PORT is free. If something holds it, xnat-web cannot bind it."
elif [ -n "$held" ]; then
	echo "ERROR: XNAT_PORT $XNAT_PORT is already in use on the node:"
	printf '%s\n' "$held" | sed 's/^/       /'
	echo "       A real PACS's DICOM receiver is published on the host and needs the port to itself."
	echo "       Free it, or give the kit ($KIT_FILE) another XNAT_PORT and tell the PACS team. Nothing was changed."
	exit 1
fi
