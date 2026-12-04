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
# `make -C trust reload-governance` (FLIP#1259): recreate the services that read the governance document,
# then check that data-access-api enforces the document that was validated. The target has already
# validated it, refused a remote daemon and resolved the services; why it is not up-trust or
# restart-trust is in the comment above the target.
#
# Environment, set by the target. The trust's compose variables (TRUST_VARS) are in it too, for compose.
# DOCKER_TAG, DOCKER_FL_TAG and DEBUG are whatever make exports (in development, the two tags), as they
# were for the recipe; the target hands them over again under the names below, so that DEBUG reaches the
# recreate alone and the messages name the tags.
#   SERVICES              the services to recreate: data-access-api, plus on FLARE the governance and client
#                         inits and the fl-clients
#   COMPOSE               the trust's compose command, with -p <project>
#   COMPOSE_UP            the same with the GPU and slot overrides, for the recreate
#   UP_DEBUG              DEBUG for the recreated services
#   TRUST_PROJECT         the compose project, for the messages
#   POLICY_DOC            the governance document's absolute path; empty when ACCESS_POLICY_FILE is unset
#   GOVERNANCE_INIT       fl-governance-init on FLARE, empty on Flower
#   FL_CLIENT_INIT        fl-client-init on FLARE, empty on Flower
#   FL_CLIENT_INIT_PROBE  the shell command that succeeds in an fl-client image with the read-only client kit
#   API_IMAGE_TAG, FL_IMAGE_TAG   DOCKER_TAG and DOCKER_FL_TAG, for the messages

read -ra dc <<<"${COMPOSE:?}"
read -ra dc_up <<<"${COMPOSE_UP:?}"

# Images that predate what this checkout's compose files and document need are refused before anything
# is recreated: their clients would not start.
if [ -n "$GOVERNANCE_INIT" ] && [ -n "$POLICY_DOC" ] \
	&& grep -q fl_privacy "$POLICY_DOC" \
	&& ! "${dc[@]}" run --rm --no-deps -T --entrypoint python \
		"$GOVERNANCE_INIT" -m flip.nvflare.site_policy --help 2>/dev/null | grep -q -- --extract; then
	echo "❌ The document carries an [fl_privacy] section, but the fl-client image (DOCKER_FL_TAG=$FL_IMAGE_TAG)"
	echo "   predates governance support and cannot extract it — the clients would not start. Nothing was"
	echo "   recreated. Move the FL client to a release that has it, or state the filter in FL_SITE_PRIVACY_*."
	exit 1
fi
if [ -n "$FL_CLIENT_INIT" ] \
	&& ! "${dc[@]}" run --rm --no-deps -T --entrypoint /bin/sh \
		"$FL_CLIENT_INIT" -c "$FL_CLIENT_INIT_PROBE" 2>/dev/null | grep -q -- --assert-rendered; then
	echo "❌ The fl-client image (DOCKER_FL_TAG=$FL_IMAGE_TAG) predates the read-only client kit (FLIP#1570)"
	echo "   and these compose files: the clients would not start. Nothing was recreated. Move the FL client"
	echo "   to an image from the same release as this checkout."
	exit 1
fi
echo "   recreating: $SERVICES"
# shellcheck disable=SC2086  # one argument per service
DEBUG="$UP_DEBUG" "${dc_up[@]}" up -d --no-deps --force-recreate --pull never $SERVICES || exit

echo "⏳ Waiting for data-access-api to report the policy it loaded..."
want=""
if [ -n "$POLICY_DOC" ]; then
	want=$( (sha256sum "$POLICY_DOC" 2>/dev/null || shasum -a 256 "$POLICY_DOC") | cut -c1-12)
fi
line=""
for _ in $(seq 1 30); do
	line=$("${dc[@]}" logs --no-log-prefix data-access-api 2>/dev/null \
		| grep -o '\[governance\][^"]*' | tail -1)
	[ -n "$line" ] && break
	sleep 2
done
if [ -z "$line" ]; then
	echo "❌ data-access-api logged no [governance] line within 60 s. Either it failed to start, or its image"
	echo "   (DOCKER_TAG=$API_IMAGE_TAG) predates governance support and is ignoring the document. Look at:"
	echo "     docker compose -p $TRUST_PROJECT logs data-access-api"
	exit 1
fi
echo "   $line"
if [ -z "$want" ]; then
	case "$line" in
		*"no policy configured"*) echo "✅ No governance document: data-access-api runs on the platform defaults.";;
		*) echo "❌ ACCESS_POLICY_FILE is unset, but data-access-api still reports a policy."; exit 1;;
	esac
else
	clients=""
	if [ -n "$GOVERNANCE_INIT" ]; then
		clients="; the fl-clients re-read its [fl_privacy.nvflare] section (their logs name it as '[site-privacy] …')."
	fi
	case "$line" in
		*"sha256=$want"*) echo "✅ data-access-api enforces the document you validated (sha256 ${want}…)$clients";;
		*) echo "❌ data-access-api reports a different document than $POLICY_DOC (sha256 ${want}…)."; exit 1;;
	esac
fi
