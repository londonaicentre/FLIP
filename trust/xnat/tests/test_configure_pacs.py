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
"""Execution tests for the PACS/DQR configuration in configure-xnat.sh (FLIP#993).

The script is run for real against a stub ``curl`` that records every payload it is asked to POST or
PUT, so these assert what XNAT would actually receive rather than matching strings in the source.
"""

import json
import os
import re
import subprocess
from pathlib import Path

import pytest

from plugin_fixtures import declared_ids, plugins_listing, xnat_home

CONFIG_DIR = Path(__file__).resolve().parents[1] / "xnat" / "config"
SCRIPT = CONFIG_DIR / "configure-xnat.sh"

# A miniature XNAT: it keeps the /xapi/pacs and /xapi/dicomscp collections in files and mutates them
# on POST/PUT/DELETE, so a GET reflects what the script actually did rather than what the test said.
# The earlier stub echoed the *configured* AE title back, which made "the configured title reached
# XNAT" assertions circular — they held even when the script sent something else.
STUB_CURL = r"""#!/bin/bash
url=""; data=""; method="GET"; status_only=0; outfile=""; creds=""
prev=""
for a in "$@"; do
  case "$prev" in -d) data="$a";; -X) method="$a";; -o|--output) outfile="$a";; -u) creds="$a";; esac
  case "$a" in http*) url="$a";; '%{http_code}') status_only=1;; esac
  prev="$a"
done

# Every request, not only those carrying a body: a PUT whose whole meaning is its URL
# (/xapi/users/guest/enabled/false) is otherwise invisible to the tests.
printf '%s\n' "=== $method $url" >> "$PAYLOADS"
[ -n "$data" ] && printf '%s\n' "$data" >> "$PAYLOADS"
[ -n "$CREDS_LOG" ] && printf '%s %s %s\n' "$method" "$url" "$creds" >> "$CREDS_LOG"

# /xapi/dicomscp as XNAT 1.10.0 behaves, read from xnat-web's DicomSCPApi and DicomSCPManager:
#   - ids come from a sequence and are never reused, so a re-created receiver never gets its old id;
#   - a POST is validated: a known identifier, XNAT's AE-title pattern, and no receiver already at the
#     same AE title *and* port (a second title on a port is accepted: they share one listener). A
#     failure is a 400. Fields the body leaves out take XNAT's defaults;
#   - a PUT merges the body into the stored receiver (an id in the body included), runs none of the
#     POST's checks, and restarts the port's listener even when nothing differs;
#   - a PUT or DELETE of an unknown id is a 404.
# Every listener restart is appended to $SCP_STATE.restarts, which is how a test tells an untouched
# receiver from one rewritten with identical values. The item arm below answers with the collection,
# as it always has: the script discards write replies and never GETs a single receiver.
# Knobs, for the script's read-back: SWALLOW_SCP_WRITES answers a POST or PUT with 200 and stores
# nothing; once anything has been written, FAIL_SCP_READBACK fails the listing, and
# SCP_LISTING_AFTER_WRITE replaces it (an XNAT that ignored a DELETE, or re-created on a PUT; EMPTY
# for a 200 with no body).
scp_seed_ids() {
  [ -f "$SCP_STATE.seq" ] || jq '(map(.id | numbers) | max // 0) + 1' "$SCP_STATE" > "$SCP_STATE.seq"
}
scp_collection() {
  scp_seed_ids
  if [ "$method" = "POST" ]; then
    touch "$SCP_STATE.written"
    [ -n "${SWALLOW_SCP_WRITES:-}" ] && { body='{}'; return; }
    local e problem new_id
    e=$(jq -c 'del(.id)' <<< "$data")
    problem=$(jq -r --argjson e "$e" '
      if (["dqrObjectIdentifier", "dicomObjectIdentifier"] | index($e.identifier)) == null
        then "DicomScpUnknownDOIException: \($e.identifier)"
      elif ($e.aeTitle | test("^(?=[^\\\\]*[^\\s\\\\]+$)(?=[^\\s\\\\]+[^\\\\]*)[ -~]{1,16}$") | not)
        then "Invalid AE-title: \($e.aeTitle)"
      elif any(.[]; .aeTitle == $e.aeTitle and .port == $e.port)
        then "DICOMReceiverWithDuplicateTitleAndPortException: \($e.aeTitle):\($e.port)"
      else empty end' "$SCP_STATE")
    if [ -n "$problem" ]; then status=400; body="$problem"; return; fi
    new_id=$(cat "$SCP_STATE.seq"); echo $((new_id + 1)) > "$SCP_STATE.seq"
    edit "$SCP_STATE" --argjson e "$e" --argjson id "$new_id" '. + [{
      enabled: true, customProcessing: false, directArchive: false, anonymizationEnabled: true,
      whitelistEnabled: false, whitelist: [], routingExpressionsEnabled: false,
      projectRoutingExpression: null, subjectRoutingExpression: null, sessionRoutingExpression: null,
      directArchiveOverwrite: false} + $e + {id: $id}]'
    jq -e '.enabled' <<< "$e" >/dev/null && echo "POST $new_id" >> "$SCP_STATE.restarts"
    body=$(jq -c --argjson id "$new_id" 'map(select(.id == $id)) | .[0]' "$SCP_STATE")
  elif [ -n "${FAIL_SCP_READBACK:-}" ] && [ -f "$SCP_STATE.written" ]; then
    status=500; body='{"error":"stub read-back failure"}'
  elif [ -n "${SCP_LISTING_AFTER_WRITE:-}" ] && [ -f "$SCP_STATE.written" ]; then
    body="${SCP_LISTING_AFTER_WRITE#EMPTY}"
  else
    body=$(cat "$SCP_STATE")
  fi
}
scp_item() {  # PUT, and the checks before a DELETE; the arm below performs the DELETE and replies
  scp_seed_ids
  if ! jq -e --argjson id "$id" 'any(.[]; .id == $id)' "$SCP_STATE" >/dev/null; then
    status=404; return
  fi
  case "$method" in
    PUT)
      touch "$SCP_STATE.written"
      echo "PUT $id" >> "$SCP_STATE.restarts"
      [ -n "${SWALLOW_SCP_WRITES:-}" ] && return
      edit "$SCP_STATE" --argjson id "$id" --argjson e "$data" 'map(if .id == $id then . + $e else . end)'
      ;;
    DELETE)
      touch "$SCP_STATE.written"
      echo "DELETE $id" >> "$SCP_STATE.restarts"
      ;;
  esac
}

edit() {  # edit <state-file> <jq-filter> [args...]
  local f="$1"; shift
  jq "$@" "$f" > "$f.tmp" && mv "$f.tmp" "$f"
}

# DQR 3.1.0's availability API over $AVAIL_STATE (one JSON array of intervals): times stored as DQR
# stores them (24:00 as 00:00, H:MM zero-padded), overlap judged per day, a create refused with 400
# on overlap, and a PUT that copies the day, times, threads, utilisation and pacsId from the body and
# answers 304 when none of them differ.
AVAIL_DEFS='
def dqr_time: if . == "24:00" then "00:00" elif test("^[0-9]:") then "0" + . else . end;
def stored: (.availabilityStart |= dqr_time) | (.availabilityEnd |= dqr_time);
def mins: split(":") | (.[0] | tonumber) * 60 + (.[1] | tonumber);
def span: (.availabilityStart | mins) as $s | (.availabilityEnd | mins) as $e
  | [$s, (if $e <= $s then $e + 1440 else $e end)];
def overlaps($o): .dayOfWeek == $o.dayOfWeek and (span as $a | ($o | span) as $b | $a[0] < $b[1] and $b[0] < $a[1]);
def copied: stored | {dayOfWeek, availabilityStart, availabilityEnd, threads, utilizationPercent,
  pacsId: (.pacsId // 0)};
'
pacs_of_url() { local p="${url#*/xapi/pacs/}"; printf '%s' "${p%%/*}"; }

# DQR 3.1.0's save of a PACS registration (HibernatePacsService.create and update): a label is at
# most 100 characters (Pacs.label is @Size(max = 100)), and the table holds one PACS per label and
# one per AE title, host and port (unique constraints), so a save that breaks either is rolled back,
# storing nothing, and answers 500; and a PACS saved as a default takes that flag from every other
# one (clearDefaultPacsFlagsOnOtherEntitiesIfThisEntityIsTheNewDefault).
pacs_save() {  # pacs_save <id>
  local problem
  problem=$(jq -r --argjson id "$1" --argjson e "$data" '
    def identity: [.aeTitle, .host, .queryRetrievePort];
    if ($e.label | length) > 100 then "label: size must be between 0 and 100"
    else first(.[] | select(.id != $id)
      | if .label == $e.label then "duplicate key value violates unique constraint (label)"
        elif identity == ($e | identity) then "duplicate key value violates unique constraint (aeTitle, host, port)"
        else empty end)
    end' "$PACS_STATE")
  if [ -n "$problem" ]; then
    status=500; body="{\"error\":\"$problem\"}"; return
  fi
  edit "$PACS_STATE" --argjson id "$1" --argjson e "$data" '
    reduce ("defaultQueryRetrievePacs", "defaultStoragePacs") as $flag (.;
      if $e[$flag] == true then map(if .id != $id and .[$flag] == true then .[$flag] = false else . end) else . end)
    | if any(.[]; .id == $id) then map(if .id == $id then $e + {id: $id} else . end) else . + [$e + {id: $id}] end'
}

reply() {
  # Lets a test make one specific call fail, to exercise the error paths. The call still does what it
  # would have, when it got that far: XNAT can store a change and answer an error (FLIP#1954).
  case "${FAIL_ON_URL:-__none__}" in
    __none__) ;;
    *) case "$url" in *"$FAIL_ON_URL"*) status="${FAIL_STATUS:-500}"; body='{"error":"stub failure"}' ;; esac ;;
  esac
  [ -n "$outfile" ] && [ "$outfile" != "/dev/null" ] && printf '%s' "$body" > "$outfile"
  if [ "$status_only" = "1" ]; then printf '%s' "$status"; else printf '%s\n%s' "$body" "$status"; fi
  exit 0
}

# XNAT's accounts, kept in $USERS_STATE as {username: {password, enabled, roles}}. A login is refused
# (401, before the request does anything) unless the account exists, is enabled and the password
# matches; each refusal is logged to $USERS_STATE.refused. EXPIRED_USERS (comma-separated) are
# redirected instead, as XNAT treats an expired password. The account writes need the Administrator
# role, as UsersApi's AccessLevel.Admin does (403).
login="${creds%%:*}"
if [ -n "$creds" ]; then
  case ",${EXPIRED_USERS:-}," in
    *",$login,"*) status=302; body=""; reply ;;
  esac
  # A first boot still initialising its database: the first N logins fail whoever makes them.
  if [ -n "${UNREADY_LOGINS:-}" ]; then
    seen=$(( $(cat "$UNREADY_COUNT" 2>/dev/null || echo 0) + 1 ))
    echo "$seen" > "$UNREADY_COUNT"
    [ "$seen" -le "$UNREADY_LOGINS" ] && { status=401; body='{"error":"unauthorized"}'; reply; }
  fi
  if ! jq -e --arg u "$login" --arg p "${creds#*:}" '.[$u] | . != null and .enabled and .password == $p' \
      "$USERS_STATE" >/dev/null; then
    echo "$creds" >> "$USERS_STATE.refused"
    status=401; body='{"error":"unauthorized"}'; reply
  fi
fi
site_admin() { jq -e --arg u "$login" '.[$u].roles | index("Administrator")' "$USERS_STATE" >/dev/null; }
user_of_url() { local p="${url#*/xapi/users/}"; printf '%s' "${p%%/*}"; }
user_exists() { jq -e --arg u "$1" 'has($u)' "$USERS_STATE" >/dev/null; }

status=200
body='{}'
case "$url" in
  *"/xapi/siteConfig/initialized")
    body="${INITIALIZED_BODY:-true}"
    ;;
  *"/xapi/siteConfig/uiAllowNonAdminProjectCreation"|*"/xapi/siteConfig/securityAllowNonPrivateProjects")
    body="${PROJECT_SETTING_BODY:-false}"
    ;;
  *"/xapi/siteConfig/securityNewUserRegistrationDisabled")
    body="${REGISTRATION_DISABLED_BODY:-true}"
    ;;
  *"/xapi/siteConfig/restrictUserListAccessToAdmins")
    body="${USER_LIST_RESTRICTED_BODY:-true}"
    ;;
  *"/data/projects?format=json")
    body='{"ResultSet":{"Result":[]}}'
    [ -n "${PROJECTS_BODY:-}" ] && body="$PROJECTS_BODY"
    ;;
  *"/data/projects/"*"/accessibility")
    case "$url" in *"/PRIVATE1/"*) body=private ;; *) body=protected ;; esac
    ;;
  *"/xapi/pacs/"*"/availability/"*)
    pid=$(pacs_of_url)
    id="${url##*/}"
    existing=$(jq -c --argjson id "$id" --argjson pid "$pid" \
      'map(select(.id == $id and .pacsId == $pid)) | .[0] // empty' "$AVAIL_STATE")
    if [ -z "$existing" ]; then
      status=404; body="No PACS availability entry with ID $id exists for PACS $pid"
    elif [ "$method" = "DELETE" ]; then
      edit "$AVAIL_STATE" --argjson id "$id" 'map(select(.id != $id))'
      body=true
    elif [ "$method" = "PUT" ]; then
      if ! jq -e '.dayOfWeek != null' <<< "$data" >/dev/null; then
        status=500; body='java.lang.NullPointerException'  # updatePacsAvailabilityInterval reads the body's day
      else
        fields=$(jq -c "$AVAIL_DEFS"' copied' <<< "$data")
        # A concurrent run got there first: the change is already stored when this PUT arrives.
        if [ -n "${AVAIL_PUT_ALREADY_APPLIED:-}" ]; then
          edit "$AVAIL_STATE" --argjson id "$id" --argjson n "$fields" 'map(if .id == $id then . + $n else . end)'
          existing=$(jq -c --argjson id "$id" 'map(select(.id == $id)) | .[0]' "$AVAIL_STATE")
        fi
        dirty=$(jq -n --argjson old "$existing" --argjson new "$fields" 'any($new | keys[]; $old[.] != $new[.])')
        if [ -n "${SWALLOW_AVAIL_PUT:-}" ]; then
          body="$existing"  # 200, nothing stored
        elif [ "$dirty" = "false" ]; then
          status=304; body=""
        else
          edit "$AVAIL_STATE" --argjson id "$id" --argjson n "$fields" 'map(if .id == $id then . + $n else . end)'
          body=$(jq -c --argjson id "$id" 'map(select(.id == $id)) | .[0]' "$AVAIL_STATE")
        fi
      fi
    else
      body="$existing"
    fi
    ;;
  *"/xapi/pacs/"*"/availability")
    pid=$(pacs_of_url)
    if [ "$method" = "POST" ] && [ -n "${AVAIL_STATUS:-}" ]; then
      status="$AVAIL_STATUS"
      body="${AVAIL_BODY:-{\}}"
    elif [ "$method" = "POST" ]; then
      # createPacsAvailabilityInterval: the PACS comes from the URL, and an overlap is a 400.
      n=$(jq -c --argjson pid "$pid" "$AVAIL_DEFS"' copied | .pacsId = $pid' <<< "$data")
      clash=$(jq --argjson n "$n" "$AVAIL_DEFS"'[.[] | select(.pacsId == $n.pacsId and overlaps($n))] | length' \
        "$AVAIL_STATE")
      if [ "$clash" != "0" ]; then
        status=400
        body="User admin tried to create an availability interval for PACS $pid but the interval was invalid"
        body+=" (probable overlap with existing interval)."
      else
        edit "$AVAIL_STATE" --argjson n "$n" '. + [$n + {id: ((map(.id) | max // 39) + 1), enabled: true}]'
        body=$(jq -c 'last' "$AVAIL_STATE")
      fi
    else
      # findAllByPacsIdGroupedByDayOfWeek: every day is a key, empty or not.
      body=$(jq -c --argjson pid "$pid" 'map(select(.pacsId == $pid)) as $mine
        | reduce ("MONDAY","TUESDAY","WEDNESDAY","THURSDAY","FRIDAY","SATURDAY","SUNDAY") as $d
            ({}; .[$d] = [$mine[] | select(.dayOfWeek == $d)])' "$AVAIL_STATE")
    fi
    ;;
  *"/xapi/pacs")
    if [ "$method" = "POST" ] && [ -n "${FAIL_PACS_POST:-}" ]; then
      status=500; body='{"error":"stub failure"}'  # a creation that DQR rolled back: nothing is stored
    elif [ "$method" = "POST" ] && [ -z "$SWALLOW_PACS_POST" ]; then
      # XNAT assigns the id, above every one it holds. Ours start at 7 so nothing can pass by assuming 1.
      pacs_save "$(jq '[.[].id, 6] | max + 1' "$PACS_STATE")"
    fi
    [ "$status" = 200 ] && body=$(cat "$PACS_STATE")
    ;;
  *"/xapi/pacs/"*)
    id="${url##*/}"
    case "$method" in
      PUT) if jq -e --argjson id "$id" 'any(.[]; .id == $id)' "$PACS_STATE" >/dev/null; then pacs_save "$id"
           else status=404; body="No PACS with ID $id"; fi ;;
      DELETE) edit "$PACS_STATE" --argjson id "$id" 'map(select(.id != $id))' ;;
    esac
    [ "$status" = 200 ] && body=$(cat "$PACS_STATE")
    ;;
  *"/xapi/dicomscp")
    scp_collection
    ;;
  *"/xapi/dicomscp/"*)
    id="${url##*/}"
    scp_item
    [ "$method" = "DELETE" ] && edit "$SCP_STATE" --argjson id "$id" 'map(select(.id != $id))'
    body=$(cat "$SCP_STATE")
    ;;
  *"/xapi/plugins")
    # The plugin-readiness wait's first probe: every plugin the fixture jars in XNAT_HOME declare.
    body="$PLUGINS_JSON"
    ;;
  *"/xapi/users")
    u=$(jq -r '.username' <<< "$data")
    if ! site_admin; then status=403
    elif user_exists "$u"; then status=409; body="user $u already exists"
    else
      edit "$USERS_STATE" --arg u "$u" --argjson d "$data" \
        '.[$u] = {password: $d.password, email: $d.email, roles: [],
                 enabled: (if $d.enabled == null then true else $d.enabled end)}'
      status=201
    fi
    ;;
  *"/xapi/users/"*)
    u=$(user_of_url)
    rest="${url#*/xapi/users/$u}"
    if ! user_exists "$u"; then status=404; body="user $u not found"
    elif [ "$method" = "GET" ]; then
      case "$rest" in
        /roles) body=$(jq -c --arg u "$u" '.[$u].roles' "$USERS_STATE") ;;
        "") body=$(jq -c --arg u "$u" '{username: $u, enabled: .[$u].enabled, email: .[$u].email}' "$USERS_STATE") ;;
      esac
    elif ! site_admin; then status=403
    else
      case "$rest" in
        /roles) edit "$USERS_STATE" --arg u "$u" --argjson r "$data" '.[$u].roles |= (. + $r | unique)' ;;
        /roles/*) [ -n "${ROLE_GRANT_LOST:-}" ] \
          || edit "$USERS_STATE" --arg u "$u" --arg r "${rest#/roles/}" '.[$u].roles |= (. + [$r] | unique)' ;;
        /enabled/*) edit "$USERS_STATE" --arg u "$u" --argjson f "${rest#/enabled/}" '.[$u].enabled = $f' ;;
        "") edit "$USERS_STATE" --arg u "$u" --argjson d "$data" '.[$u].password = $d.password' ;;
      esac
    fi
    ;;
esac


reply
"""

BASE_ENV = {
    "XNAT_ADMIN_USER": "flipAdmin",
    "XNAT_ADMIN_PASSWORD": "kitadmin",  # pragma: allowlist secret
    "XNAT_SERVICE_USER": "flipServiceAccount",
    "XNAT_SERVICE_PASSWORD": "svc-secret",  # pragma: allowlist secret
    "XNAT_PORT": "8104",
    # The plugin-readiness wait polls until XNAT lists every plugin and a DQR route answers, bounded
    # only by wall clock. With sleep stubbed out, a test that makes either fail would spin at full
    # speed for the default 900s budget rather than failing; cap it so the harness can never hang.
    "XNAT_PLUGIN_READINESS_TIMEOUT_SECONDS": "5",
    "XNAT_PLUGIN_READINESS_POLL_SECONDS": "0",
}

# What the stub reports as already registered when a test does not say otherwise. Carries every
# kit-managed field the drift check compares (a live XNAT GET /xapi/pacs returns them all), with
# values matching the script's defaults so the entry reads as in-sync unless a test drifts one. The
# two DQR flags are compared as well: imaging-api's queries rely on the default flag (FLIP#1456 E1).
MOCK_PACS_REGISTRATION = (
    '[{"id":7,"aeTitle":"ORTHANC","host":"orthanc","queryRetrievePort":4242,'
    '"label":"Test PACS instance","supportsExtendedNegotiations":true,'
    '"defaultQueryRetrievePacs":true,"queryable":true}]'
)

# The SCP receivers a test can seed XNAT with, one JSON object each — reclamation is scoped by what
# created a receiver, so which of these survives is the whole point of those tests.
#
# FLIP-owned: created by an earlier run of this script, identified by the identifier it stamps on,
# whatever AE title and port it happens to carry. `GET /xapi/dicomscp` does return `identifier` per
# receiver (verified against a live XNAT), which is what makes ownership readable at all.
FLIP_OWNED_RECEIVER = '{"id":3,"aeTitle":"FLIPXNAT","port":8104,"identifier":"dqrObjectIdentifier"}'
# XNAT's own, created by the webapp on first boot: always titled "XNAT", never carrying FLIP's
# identifier.
STOCK_RECEIVER = '{"id":1,"aeTitle":"XNAT","port":8104,"identifier":"dicomObjectIdentifier"}'
# FLIP's receiver exactly as XNAT 1.10.0 returned it on dev trust 1 (GET /xapi/dicomscp, 14 Oct 2026),
# after an earlier run of this script under the default kit: every field the script sets, plus the
# ones XNAT adds, with the AE title since moved to today's default. A test drifts a copy of it field
# by field.
LIVE_RECEIVER = {
    "label": "FLIP_XNAT:8104",
    "port": 8104,
    "identifier": "dqrObjectIdentifier",
    "aeTitle": "FLIP_XNAT",
    "whitelist": [],
    "routingExpressionsEnabled": False,
    "subjectRoutingExpression": "",
    "sessionRoutingExpression": "",
    "projectRoutingExpression": "",
    "customProcessing": True,
    "directArchive": True,
    "anonymizationEnabled": True,
    "whitelistEnabled": False,
    "enabled": True,
    "id": 2,
    "timestamp": 1791374307821,
    "created": 1791374307821,
    "disabled": 0,
    "directArchiveOverwrite": False,
}
# An operator's, registered by hand for some other local DICOM source: neither marker, so nothing
# here owns it.
OPERATOR_RECEIVER = '{"id":9,"aeTitle":"WARDCT","port":11113,"identifier":"dicomObjectIdentifier"}'
# The same unowned receiver, but squatting the port this deployment is about to bind. XNAT 1.10.0 would
# accept FLIP's receiver alongside it (a second AE title on a port shares its listener); the script
# refuses to share the port with a receiver it does not own.
SQUATTING_RECEIVER = '{"id":9,"aeTitle":"WARDCT","port":8104,"identifier":"dicomObjectIdentifier"}'


def new_database(admin_password: str = BASE_ENV["XNAT_ADMIN_PASSWORD"]) -> dict:
    """XNAT's accounts on a new database: the built-in admin, seeded with the kit's password, and guest."""
    return {
        "admin": {"password": admin_password, "enabled": True, "roles": ["Administrator"]},
        "guest": {"password": "", "enabled": True, "roles": []},
    }


# FLIP's administrator as a run that stopped before enabling it leaves it.
LEFT_PART_WAY = {
    "email": "xnat@example.com",
    "enabled": False,
    "roles": [],
    "password": "half",  # pragma: allowlist secret
}


def configured_site(admin_password: str = BASE_ENV["XNAT_ADMIN_PASSWORD"]) -> dict:
    """XNAT's accounts after a run of this script: FLIP's administrator, the built-in one disabled."""
    users = new_database(admin_password)
    users["admin"]["enabled"] = False
    users["guest"]["enabled"] = False
    users["flipAdmin"] = {
        "password": admin_password,
        "enabled": True,
        "roles": ["Administrator", "ContainerManager", "non_expiring"],
    }
    users["flipServiceAccount"] = {"password": BASE_ENV["XNAT_SERVICE_PASSWORD"], "enabled": True, "roles": []}
    return users


def run_configure(tmp_path, env_overrides=None, pacs_state=None, scp_state=None, avail_state=None, users=None):
    """Runs configure-xnat.sh against the stub and returns (exit code, payloads, combined output).

    Args:
        tmp_path: pytest tmp_path for the stub PATH and state files.
        env_overrides (dict | None): Environment for the run, layered over BASE_ENV.
        users (dict | None): XNAT's accounts (see ``new_database``, the default). Read them back with
            ``users_after``.
        pacs_state (str | None): JSON array the stub starts with as XNAT's PACS registrations.
        scp_state (str | None): JSON array the stub starts with as XNAT's SCP receivers.
        avail_state (list | None): The availability intervals DQR starts with (see ``interval``).
            Read the schedule the run left behind with ``schedule_after``.
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(parents=True)  # parents: tests that run twice pass a nested tmp_path
    stub = bin_dir / "curl"
    stub.write_text(STUB_CURL)
    stub.chmod(0o755)
    # The script's fixed "wait for XNAT to settle" sleep is 10s of dead time per run, and the
    # readiness loops it guards are already satisfied instantly by the stub. Stubbing sleep keeps
    # the suite at seconds rather than minutes; nothing here is testing the waits.
    no_sleep = bin_dir / "sleep"
    no_sleep.write_text("#!/bin/sh\nexit 0\n")
    no_sleep.chmod(0o755)

    payloads = tmp_path / "payloads.txt"
    pacs_file = tmp_path / "pacs.json"
    pacs_file.write_text(pacs_state if pacs_state is not None else "[]")
    scp_file = tmp_path / "scp.json"
    # Default: XNAT's stock receiver, as the webapp creates it on first boot — title "XNAT" and the
    # plain DICOM identifier, not FLIP's.
    scp_file.write_text(scp_state if scp_state is not None else f"[{STOCK_RECEIVER}]")
    avail_file = tmp_path / "availability.json"
    avail_file.write_text(json.dumps(avail_state if avail_state is not None else []))
    users_file = tmp_path / "users.json"
    users_file.write_text(json.dumps(users if users is not None else new_database()))

    env = {
        **os.environ,
        **BASE_ENV,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "PAYLOADS": str(payloads),
        "PACS_STATE": str(pacs_file),
        "SCP_STATE": str(scp_file),
        "AVAIL_STATE": str(avail_file),
        "USERS_STATE": str(users_file),
        "CREDS_LOG": str(tmp_path / "creds.txt"),
        "UNREADY_COUNT": str(tmp_path / "unready-count.txt"),
        # As the Compose xnat-configure recipe runs it: the plugin-readiness wait reads which plugins
        # to expect from the jars in XNAT_HOME, and the stub's GET /xapi/plugins lists all of them.
        "XNAT_PLUGIN_READINESS_ROSTER": "1",
        "XNAT_HOME": str(xnat_home(tmp_path)),
        "PLUGINS_JSON": plugins_listing(declared_ids()),
        **(env_overrides or {}),
    }

    result = subprocess.run(["bash", str(SCRIPT)], cwd=CONFIG_DIR, env=env, capture_output=True, text=True, timeout=120)
    body = payloads.read_text() if payloads.exists() else ""
    return result.returncode, body, result.stdout + result.stderr


def users_after(tmp_path) -> dict:
    """XNAT's accounts as the run left them."""
    return json.loads((tmp_path / "users.json").read_text())


def refused_logins(tmp_path) -> list[str]:
    """Every ``user:password`` XNAT refused, in order."""
    refused = tmp_path / "users.json.refused"
    return refused.read_text().splitlines() if refused.exists() else []


def requests_made(payloads: str) -> list[tuple[str, str]]:
    """Every (method, url) the script issued, in order."""
    made = []
    for block in payloads.split("=== "):
        header = block.partition("\n")[0].split()
        if len(header) == 2:
            made.append((header[0], header[1]))
    return made


def body_for(payloads: str, endpoint: str) -> str:
    """The last raw request body sent to ``endpoint`` — for the payloads that are not objects."""
    found = None
    for block in payloads.split("=== "):
        header, _, rest = block.partition("\n")
        parts = header.split()
        if len(parts) == 2 and parts[1].endswith(endpoint) and rest.strip():
            found = rest.strip()
    assert found is not None, f"no body sent to {endpoint}"
    return found


def payload_for(payloads: str, endpoint: str) -> dict:
    """Returns the last JSON payload sent to ``endpoint``.

    Matched on the URL's path suffix rather than a substring: ``/xapi/pacs`` would otherwise also
    match ``/xapi/pacs/7/availability`` and return the wrong payload.
    """
    found = None
    for block in payloads.split("=== "):
        header, _, rest = block.partition("\n")
        parts = header.split()
        url = parts[1] if len(parts) == 2 else ""
        matches = url.endswith(endpoint) or (
            endpoint == "/xapi/pacs" and re.search(r"/xapi/pacs/\d+$", url) is not None
        )
        if matches and rest.strip().startswith("{"):
            found = json.loads(rest.strip())
    assert found is not None, f"no payload sent to {endpoint}"
    return found


def site_config_payloads(payloads: str) -> list[dict]:
    """Every JSON object sent to ``/xapi/siteConfig``, in order: the script sets the site in several calls."""
    found = []
    for block in payloads.split("=== "):
        header, _, rest = block.partition("\n")
        parts = header.split()
        if len(parts) == 2 and parts[1].endswith("/xapi/siteConfig") and rest.strip().startswith("{"):
            found.append(json.loads(rest.strip()))
    return found


WEEK = ["MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY"]


def interval(id_, day, start="00:00", end="00:00", threads=1, util=100, pacs=7):
    """One DQR availability interval as GET {pacsId}/availability returns it.

    Times are in DQR's stored form, so the end of the day is ``00:00``, not the ``24:00`` a kit writes.
    """
    return {
        "id": id_,
        "pacsId": pacs,
        "dayOfWeek": day,
        "availabilityStart": start,
        "availabilityEnd": end,
        "threads": threads,
        "utilizationPercent": util,
        "enabled": True,
    }


# What a run with the shipped defaults leaves behind: all week, all day, one thread, 100%. The ids
# start at 40 so nothing passes by confusing an interval id with the PACS id (7).
DEFAULT_SCHEDULE = [interval(40 + i, day) for i, day in enumerate(WEEK)]


def availability_writes(payloads: str, method: str | None = None) -> list[tuple[str, str]]:
    """The writes the script made to DQR's schedule, in order: POST (create), PUT, DELETE."""
    return [
        (m, u)
        for m, u in requests_made(payloads)
        if "/availability" in u and m in ("POST", "PUT", "DELETE") and (method is None or m == method)
    ]


def availability_bodies(payloads: str, method: str) -> list[tuple[str, dict]]:
    """(url, JSON body) for every ``method`` request to the availability API, in order."""
    found = []
    for block in payloads.split("=== "):
        header, _, rest = block.partition("\n")
        parts = header.split()
        if len(parts) == 2 and parts[0] == method and "/availability" in parts[1] and rest.strip().startswith("{"):
            found.append((parts[1], json.loads(rest.strip())))
    return found


def schedule_after(tmp_path) -> dict[str, list[dict]]:
    """DQR's schedule once the run has finished, by day, each day's intervals ordered by id."""
    intervals = json.loads((tmp_path / "availability.json").read_text())
    return {day: sorted((i for i in intervals if i["dayOfWeek"] == day), key=lambda i: i["id"]) for day in WEEK}


def window(item: dict) -> tuple:
    """The four fields the converge manages, for comparing intervals."""
    return (item["availabilityStart"], item["availabilityEnd"], item["threads"], item["utilizationPercent"])


def test_defaults_configure_the_mocked_orthanc(tmp_path):
    """An unconfigured deployment must still describe the mock exactly as before."""
    code, payloads, output = run_configure(tmp_path)
    assert code == 0, output

    pacs = payload_for(payloads, "/xapi/pacs")
    assert pacs["aeTitle"] == "ORTHANC"
    assert pacs["host"] == "orthanc"
    assert pacs["queryRetrievePort"] == 4242

    receiver = payload_for(payloads, "/xapi/dicomscp")
    assert receiver["aeTitle"] == "FLIP_XNAT"
    assert receiver["port"] == 8104

    assert payload_for(payloads, "/xapi/dqr/settings")["dqrCallingAe"] == "FLIP_XNAT"


def test_configured_pacs_and_ae_title_reach_xnat(tmp_path):
    """Every configured value must appear in what XNAT is actually sent."""
    code, payloads, output = run_configure(
        tmp_path,
        {
            "XNAT_AETITLE": "FLIPXNAT",
            "PACS_HOST": "10.0.0.10",
            "PACS_AETITLE": "SECTRA_QR",
            "PACS_QR_PORT": "8059",
            "PACS_LABEL": "GSTT Sectra PACS",
        },
    )
    assert code == 0, output

    pacs = payload_for(payloads, "/xapi/pacs")
    assert (pacs["aeTitle"], pacs["host"], pacs["queryRetrievePort"]) == ("SECTRA_QR", "10.0.0.10", 8059)
    assert pacs["label"] == "GSTT Sectra PACS"

    # The AE title has to reach all three places that must agree, or the C-STORE association the
    # PACS opens is addressed to a receiver that does not exist.
    assert payload_for(payloads, "/xapi/dicomscp")["aeTitle"] == "FLIPXNAT"
    assert payload_for(payloads, "/xapi/dqr/settings")["dqrCallingAe"] == "FLIPXNAT"


def test_throttle_settings_are_configurable(tmp_path):
    """The availability window and retry behaviour are the throttle for a production PACS."""
    code, payloads, output = run_configure(
        tmp_path,
        {
            "PACS_AVAILABILITY_DAYS": "SATURDAY,SUNDAY",
            "PACS_AVAILABILITY_START": "19:00",
            "PACS_AVAILABILITY_END": "23:30",
            "PACS_THREADS": "2",
            "PACS_UTILIZATION_PERCENT": "40",
            "DQR_MAX_PACS_REQUEST_ATTEMPTS": "25",
            "DQR_RETRY_WAIT_SECONDS": "120",
        },
    )
    assert code == 0, output

    dqr = payload_for(payloads, "/xapi/dqr/settings")
    assert dqr["dqrMaxPacsRequestAttempts"] == "25"
    assert dqr["dqrWaitToRetryRequestInSeconds"] == "120"

    availability = payload_for(payloads, "/availability")
    assert availability["availabilityStart"] == "19:00"
    assert availability["availabilityEnd"] == "23:30"
    assert availability["threads"] == 2
    assert availability["utilizationPercent"] == 40

    assert len(availability_writes(payloads, "POST")) == 2, "only the configured days should be scheduled"


def test_registration_updates_in_place_when_host_or_port_drift(tmp_path):
    """A kit change must not be silently ignored on redeploy, leaving DQR on the old PACS."""
    code, payloads, output = run_configure(
        tmp_path,
        {"PACS_HOST": "10.0.0.10", "PACS_QR_PORT": "8059"},
        pacs_state=MOCK_PACS_REGISTRATION,
    )
    assert code == 0, output
    assert "updating to 10.0.0.10:8059" in output

    pacs = payload_for(payloads, "/xapi/pacs")
    assert pacs["host"] == "10.0.0.10"
    assert pacs["queryRetrievePort"] == 8059


def test_registration_updates_in_place_when_flags_drift(tmp_path):
    """Drift in a kit-managed field other than host/port must also land, not log "leaving as-is".

    supportsExtendedNegotiations is the documented lever for a real PACS that rejects extended
    negotiation, and the k8s init job re-runs this script on every helm upgrade against persistent
    XNAT data — a host/port-only comparison keeps the old flag forever with no signal.
    """
    code, payloads, output = run_configure(
        tmp_path,
        {"PACS_SUPPORTS_EXTENDED_NEGOTIATIONS": "false"},
        pacs_state=MOCK_PACS_REGISTRATION,
    )
    assert code == 0, output
    assert "leaving as-is" not in output
    assert "supportsExtendedNegotiations" in output

    pacs = payload_for(payloads, "/xapi/pacs")
    assert pacs["supportsExtendedNegotiations"] is False
    assert pacs["host"] == "orthanc"
    assert pacs["queryRetrievePort"] == 4242


def pacs_writes(payloads: str) -> list[tuple[str, str]]:
    """Every request that could change a PACS registration: POST/PUT/DELETE on /xapi/pacs[/<id>]."""
    return [
        (m, u)
        for m, u in requests_made(payloads)
        if m in ("POST", "PUT", "DELETE") and re.search(r"/xapi/pacs(/\d+)?$", u)
    ]


def test_matching_registration_is_left_alone(tmp_path):
    """An unchanged registration — the DQR default flag included — must not be rewritten on every redeploy."""
    code, payloads, output = run_configure(tmp_path, pacs_state=MOCK_PACS_REGISTRATION)
    assert code == 0, output
    assert "already registered at orthanc:4242 — leaving as-is" in output
    assert pacs_writes(payloads) == []


@pytest.mark.parametrize("flag", ["defaultQueryRetrievePacs", "queryable"])
def test_an_adopted_registration_without_a_dqr_flag_gets_it_back_in_place(tmp_path, flag):
    """A PACS registered by hand matches every kit field but lacks the flag imaging-api relies on.

    The admin UI's "Default Q/R AE" switch starts at No, and imaging-api's C-FINDs name no PACS
    (FLIP#1456 E1), so leaving this "as-is" would answer every query 404. One PUT, same id, restores it.
    """
    registration = json.loads(MOCK_PACS_REGISTRATION)
    registration[0][flag] = False

    code, payloads, output = run_configure(tmp_path, pacs_state=json.dumps(registration))
    assert code == 0, output
    assert f"drifted on {flag}" in output
    assert pacs_writes(payloads) == [("PUT", "http://xnat-web:8080/xapi/pacs/7")]
    pacs = payload_for(payloads, "/xapi/pacs")
    assert pacs["defaultQueryRetrievePacs"] is True
    assert pacs["queryable"] is True


@pytest.mark.parametrize("flag", ["defaultQueryRetrievePacs", "queryable"])
def test_a_flag_restore_that_did_not_take_fails_the_run(tmp_path, flag):
    """A 200 that stores nothing must fail the run, not leave every C-FIND answered 404 (the FLIP#822 class)."""
    wrap = tmp_path / "wrap"
    wrap.mkdir()
    # Ahead of the stub on PATH: a PUT to a registration answers 200 and is dropped; the rest pass through.
    (wrap / "curl").write_text(
        '#!/bin/bash\nmethod=GET; url=""; prev=""\n'
        'for a in "$@"; do [ "$prev" = "-X" ] && method="$a"; case "$a" in http*) url="$a";; esac; prev="$a"; done\n'
        'if [ "$method" = PUT ] && [[ "$url" =~ /xapi/pacs/[0-9]+$ ]]; then printf "{}\\n200"; exit 0; fi\n'
        'exec "$REAL_CURL" "$@"\n'
    )
    (wrap / "curl").chmod(0o755)
    registration = json.loads(MOCK_PACS_REGISTRATION)
    registration[0][flag] = False

    code, _, output = run_configure(
        tmp_path,
        {"PATH": f"{wrap}:{tmp_path / 'bin'}:{os.environ['PATH']}", "REAL_CURL": str(tmp_path / "bin" / "curl")},
        pacs_state=json.dumps(registration),
    )
    assert code != 0, "a flag that never reached XNAT was treated as configured"
    assert "is not registered as the DQR default queryable PACS" in output


def test_a_default_flag_taken_by_a_foreign_pacs_comes_back_to_ours(tmp_path):
    """A default PACS added through the UI clears our flag; removing it as foreign must not leave us unflagged."""
    ours = {
        "id": 7,
        "aeTitle": "SECTRA_QR",
        "host": "10.0.0.10",
        "queryRetrievePort": 8059,
        "label": "Test PACS instance",
        "supportsExtendedNegotiations": True,
        "defaultQueryRetrievePacs": False,
        "queryable": True,
    }
    foreign = {
        "id": 8,
        "aeTitle": "STRAY",
        "host": "10.0.0.99",
        "queryRetrievePort": 104,
        "defaultQueryRetrievePacs": True,
        "queryable": True,
    }

    code, payloads, output = run_configure(
        tmp_path,
        {"PACS_AETITLE": "SECTRA_QR", "PACS_HOST": "10.0.0.10", "PACS_QR_PORT": "8059"},
        pacs_state=json.dumps([ours, foreign]),
    )
    assert code == 0, output
    assert pacs_writes(payloads) == [
        ("PUT", "http://xnat-web:8080/xapi/pacs/7"),
        ("DELETE", "http://xnat-web:8080/xapi/pacs/8"),
    ]
    remaining = json.loads((tmp_path / "pacs.json").read_text())
    assert [(p["id"], p["aeTitle"], p["defaultQueryRetrievePacs"]) for p in remaining] == [(7, "SECTRA_QR", True)]


def test_availability_uses_the_resolved_pacs_id(tmp_path):
    """The schedule must be written against the real registration, not a hardcoded id of 1."""
    code, payloads, output = run_configure(tmp_path, pacs_state=MOCK_PACS_REGISTRATION)
    assert code == 0, output
    assert payload_for(payloads, "/availability")["pacsId"] == 7


@pytest.mark.parametrize("var", ["XNAT_AETITLE", "PACS_HOST", "PACS_AETITLE", "PACS_QR_PORT"])
def test_empty_values_fail_loudly(tmp_path, var):
    """An empty value would produce malformed JSON that XNAT rejects silently (FLIP#822/#862)."""
    code, _, output = run_configure(tmp_path, {var: ""})
    assert code != 0, f"empty {var} should abort the run"
    assert var in output


def deletes(payloads: str) -> list[str]:
    """URLs the script issued a DELETE against."""
    return [b.partition("\n")[0].split()[-1] for b in payloads.split("=== ") if b.startswith("DELETE ")]


def scp_writes(payloads: str) -> list[tuple[str, str]]:
    """Every write the script sent to ``/xapi/dicomscp``, in order."""
    return [(m, u) for m, u in requests_made(payloads) if m in {"POST", "PUT", "DELETE"} and "/xapi/dicomscp" in u]


def receivers_after(tmp_path) -> list[dict]:
    """The SCP receivers the stub's XNAT holds once the run is over."""
    return json.loads((tmp_path / "scp.json").read_text())


def listener_restarts(tmp_path) -> list[str]:
    """Every listener restart the run caused, as the stub logs them (``"PUT 2"``, ``"DELETE 1"``)."""
    log = tmp_path / "scp.json.restarts"
    return log.read_text().splitlines() if log.exists() else []


def live_receiver(**drift) -> str:
    """dev trust 1's receiver as a one-receiver listing, with ``drift`` applied to its fields."""
    return json.dumps([{**LIVE_RECEIVER, **drift}])


SCP = "http://xnat-web:8080/xapi/dicomscp"


def test_a_renamed_ae_title_updates_flips_receiver_in_place(tmp_path):
    """A rename must reach the receiver FLIP already has, not strand it beside a new one."""
    code, payloads, output = run_configure(
        tmp_path,
        scp_state=f"[{FLIP_OWNED_RECEIVER}]",
    )
    assert code == 0, output
    assert scp_writes(payloads) == [("PUT", f"{SCP}/3")]
    [receiver] = receivers_after(tmp_path)
    assert (receiver["id"], receiver["aeTitle"], receiver["port"]) == (3, "FLIP_XNAT", 8104)


def test_a_receiver_this_script_does_not_own_survives_the_reconcile(tmp_path):
    """An operator's second receiver must not be collateral damage of every redeploy.

    Reclamation is scoped to what FLIP created (identifier ``dqrObjectIdentifier``) plus XNAT's
    stock receiver. A receiver registered by hand for another local DICOM source carries neither
    marker, and deleting it would be silent: on Kubernetes the only record is a Job pod log the
    hook-delete-policy discards on success.
    """
    code, payloads, output = run_configure(
        tmp_path,
        scp_state=f"[{OPERATOR_RECEIVER}, {FLIP_OWNED_RECEIVER}, {STOCK_RECEIVER}]",
    )
    assert code == 0, output

    deleted = deletes(payloads)
    assert not any(u.endswith("/xapi/dicomscp/9") for u in deleted), "deleted a receiver FLIP does not own"
    assert "Removing SCP receiver 'WARDCT" not in output
    # XNAT's stock receiver still goes, or it fights FLIP's for the AE title and port. FLIP's own is
    # kept and updated in place rather than deleted and re-created.
    assert deleted == [f"{SCP}/1"], "the stock receiver should be the only one deleted"
    assert ("PUT", f"{SCP}/3") in scp_writes(payloads), "FLIP's own receiver was not updated in place"
    assert sorted(r["id"] for r in receivers_after(tmp_path)) == [3, 9]


def test_a_receiver_squatting_our_port_is_refused_before_anything_is_written(tmp_path):
    """Refusing has to happen before any receiver write.

    An unowned receiver on the port this deployment binds is left alone (correctly — it is not
    ours), and this script will not share the port with it. If the writes had already run by that
    point, a redeploy that changed nothing else would end with FLIP's own receiver deleted or
    rewritten and the run failed: worse than the state it started in, and on Kubernetes the only
    record is a Job pod log discarded on success. The PACS-side guard further down refuses ahead of
    its deletes; this asserts the SCP side matches.
    """
    code, payloads, output = run_configure(
        tmp_path,
        scp_state=f"[{FLIP_OWNED_RECEIVER}, {SQUATTING_RECEIVER}]",
    )
    assert code != 0, "a squatted port should abort the run"
    assert not scp_writes(payloads), f"wrote a receiver before refusing: {scp_writes(payloads)}"
    assert "WARDCT" in output, "the refusal must name the receiver holding the port"
    assert "8104" in output


def test_foreign_pacs_registrations_are_removed(tmp_path):
    """A trust XNAT retrieves from one PACS; a stale entry would leave DQR's choice ambiguous."""
    code, payloads, output = run_configure(
        tmp_path,
        {
            "PACS_AETITLE": "SECTRA_QR",
            "PACS_HOST": "10.0.0.10",
            "PACS_QR_PORT": "8059",
        },
        pacs_state='[{"id":1,"aeTitle":"ORTHANC","host":"orthanc","queryRetrievePort":4242}]',
    )
    assert code == 0, output
    assert "Removing PACS ORTHANC at orthanc:4242 (id 1)" in output
    assert any(u.endswith("/xapi/pacs/1") for u in deletes(payloads))


def test_receiver_is_updated_in_place_when_port_and_title_both_change(tmp_path):
    """Matching on our port *or* our AE title left an orphan when both moved in one change.

    Ownership is read from the identifier, so the receiver is found whatever it now carries, and one
    PUT moves it: nothing is left enabled and bound to the old port.
    """
    code, payloads, output = run_configure(
        tmp_path,
        {"XNAT_PORT": "11112", "XNAT_AETITLE": "FLIPXNAT2"},
        scp_state=f"[{FLIP_OWNED_RECEIVER}]",
    )
    assert code == 0, output
    assert scp_writes(payloads) == [("PUT", f"{SCP}/3")]
    [receiver] = receivers_after(tmp_path)
    assert (receiver["id"], receiver["aeTitle"], receiver["port"]) == (3, "FLIPXNAT2", 11112)


# ── The receiver is converged in place, not re-created on every run (FLIP#1456) ──────────────


def test_a_receiver_that_already_matches_is_not_written(tmp_path):
    """No drift, no write: XNAT 1.10's PUT restarts the listener even when nothing in it changed.

    A restart drops the C-STORE return leg of any retrieval in flight, and this step runs on every
    redeploy and every ``helm upgrade``.
    """
    code, payloads, output = run_configure(tmp_path, scp_state=live_receiver())
    assert code == 0, output
    assert scp_writes(payloads) == []
    assert listener_restarts(tmp_path) == []
    assert receivers_after(tmp_path) == [LIVE_RECEIVER]
    assert "'FLIP_XNAT:8104' (id 2) already matches the kit" in output


def test_routing_expressions_returned_as_null_are_not_drift(tmp_path):
    """A receiver made another way can hold null where the kit sends "": with routing off, both are none."""
    code, payloads, output = run_configure(
        tmp_path,
        scp_state=live_receiver(
            projectRoutingExpression=None, subjectRoutingExpression=None, sessionRoutingExpression=None
        ),
    )
    assert code == 0, output
    assert scp_writes(payloads) == []


# Every field the kit manages, drifted one at a time: either through the kit (title, port) or on the
# receiver itself (an administrator's edit in XNAT's UI).
RECEIVER_DRIFTS = {
    "aeTitle": ({"XNAT_AETITLE": "FLIPXNAT"}, {}),
    "port": ({"XNAT_PORT": "11112"}, {}),
    "enabled": ({}, {"enabled": False}),
    "customProcessing": ({}, {"customProcessing": False}),
    "directArchive": ({}, {"directArchive": False}),
    "anonymizationEnabled": ({}, {"anonymizationEnabled": False}),
    "whitelistEnabled": ({}, {"whitelistEnabled": True}),
    "whitelist": ({"PACS_STORE_SENDERS": "PACSSTORE@10.0.0.10"}, {}),
    "routingExpressionsEnabled": ({}, {"routingExpressionsEnabled": True}),
    "projectRoutingExpression": ({}, {"projectRoutingExpression": "(0008,1030):^(.*)$:1"}),
    "subjectRoutingExpression": ({}, {"subjectRoutingExpression": "(0010,0020):^(.*)$:1"}),
    "sessionRoutingExpression": ({}, {"sessionRoutingExpression": "(0008,0050):^(.*)$:1"}),
}


@pytest.mark.parametrize(("env", "drift"), RECEIVER_DRIFTS.values(), ids=RECEIVER_DRIFTS.keys())
def test_a_drifted_receiver_is_updated_in_place_under_the_same_id(tmp_path, env, drift):
    """One PUT to the receiver's own id, carrying the kit's receiver; then a re-run writes nothing."""
    code, payloads, output = run_configure(tmp_path, env, scp_state=live_receiver(**drift))
    assert code == 0, output
    assert scp_writes(payloads) == [("PUT", f"{SCP}/2")]
    assert listener_restarts(tmp_path) == ["PUT 2"]
    assert "id" not in payload_for(payloads, "/xapi/dicomscp/2"), "XNAT would merge a body id into the receiver"

    [receiver] = receivers_after(tmp_path)
    assert receiver["id"] == 2
    assert (receiver["aeTitle"], receiver["port"]) == (
        env.get("XNAT_AETITLE", "FLIP_XNAT"),
        int(env.get("XNAT_PORT", "8104")),
    )
    for field in ("enabled", "customProcessing", "directArchive", "anonymizationEnabled"):
        assert receiver[field] is True, field
    assert receiver["routingExpressionsEnabled"] is False
    senders = env.get("PACS_STORE_SENDERS", "")
    assert (receiver["whitelistEnabled"], receiver["whitelist"]) == (bool(senders), [senders] if senders else [])
    for field in ("projectRoutingExpression", "subjectRoutingExpression", "sessionRoutingExpression"):
        assert receiver[field] == "", field

    code, payloads, output = run_configure(tmp_path / "again", env, scp_state=json.dumps([receiver]))
    assert code == 0, output
    assert scp_writes(payloads) == [], "the re-run rewrote a receiver that already matched"


@pytest.mark.parametrize("scp_state", ["[]", f"[{OPERATOR_RECEIVER}]"], ids=["none", "only-an-operators"])
def test_a_receiver_is_created_only_when_flip_has_none(tmp_path, scp_state):
    code, payloads, output = run_configure(tmp_path, scp_state=scp_state)
    assert code == 0, output
    assert scp_writes(payloads) == [("POST", SCP)]
    flip = [r for r in receivers_after(tmp_path) if r["identifier"] == "dqrObjectIdentifier"]
    assert [(r["aeTitle"], r["port"]) for r in flip] == [("FLIP_XNAT", 8104)]


def test_first_boot_replaces_the_stock_receiver_rather_than_updating_it(tmp_path):
    """The stock receiver is deleted and FLIP's created, because the POST is the write XNAT validates.

    The delete has to come first: under ``XNAT_AETITLE=XNAT`` the stock receiver already holds
    XNAT:8104, and XNAT refuses a second receiver at the same AE title and port.
    """
    code, payloads, output = run_configure(tmp_path, scp_state=f"[{STOCK_RECEIVER}]")
    assert code == 0, output
    assert scp_writes(payloads) == [("DELETE", f"{SCP}/1"), ("POST", SCP)]
    [receiver] = receivers_after(tmp_path)
    assert receiver["identifier"] == "dqrObjectIdentifier"
    assert receiver["id"] != 1


def test_a_second_flip_receiver_left_by_a_rename_is_deleted(tmp_path):
    """The receiver already at the kit's title and port is the one kept, untouched; the other goes.

    The leftover has the lower id on purpose: "keep the oldest" alone would keep it and rewrite the
    receiver that was already right.
    """
    leftover = {**LIVE_RECEIVER, "id": 1, "aeTitle": "FLIPOLD", "port": 11112, "label": "FLIPOLD:11112"}
    code, payloads, output = run_configure(tmp_path, scp_state=json.dumps([leftover, LIVE_RECEIVER]))
    assert code == 0, output
    assert scp_writes(payloads) == [("DELETE", f"{SCP}/1")]
    assert receivers_after(tmp_path) == [LIVE_RECEIVER]


def test_with_none_at_the_kits_title_and_port_the_oldest_flip_receiver_is_kept(tmp_path):
    """The choice is deterministic: the lowest id is updated in place and the newer one deleted."""
    older = {**LIVE_RECEIVER, "id": 2, "aeTitle": "OLDA", "label": "OLDA:8104"}
    newer = {**LIVE_RECEIVER, "id": 6, "aeTitle": "OLDB", "label": "OLDB:8104"}
    code, payloads, output = run_configure(tmp_path, scp_state=json.dumps([newer, older]))
    assert code == 0, output
    assert scp_writes(payloads) == [("DELETE", f"{SCP}/6"), ("PUT", f"{SCP}/2")]


def test_the_deletes_run_before_the_update(tmp_path):
    """The PUT runs no duplicate check, so the receiver holding the target title and port goes first."""
    code, payloads, output = run_configure(tmp_path, scp_state=f"[{STOCK_RECEIVER}, {FLIP_OWNED_RECEIVER}]")
    assert code == 0, output
    assert scp_writes(payloads) == [("DELETE", f"{SCP}/1"), ("PUT", f"{SCP}/3")]


@pytest.mark.parametrize(
    ("scp_state", "env", "problem"),
    [
        # A 200 that persisted nothing.
        (live_receiver(directArchive=False), {"SWALLOW_SCP_WRITES": "1"}, "it still differs on directArchive"),
        (f"[{STOCK_RECEIVER}]", {"SWALLOW_SCP_WRITES": "1"}, "0 receivers this script owns are left, not one"),
        # The same with no delete ahead of the POST: the POST alone must trigger the read-back.
        ("[]", {"SWALLOW_SCP_WRITES": "1"}, "0 receivers this script owns are left, not one"),
        # A 200 with no body at all reads as no receivers, not as nothing to check.
        ("[]", {"SCP_LISTING_AFTER_WRITE": "EMPTY"}, "0 receivers this script owns are left, not one"),
        # Created, but not with FLIP's identifier: studies would land Unassigned (TROUBLESHOOTING §2.2).
        # Titled "XNAT", the one title the script still owns a receiver by without that identifier.
        (
            f"[{STOCK_RECEIVER}]",
            {
                "XNAT_AETITLE": "XNAT",
                "SCP_LISTING_AFTER_WRITE": json.dumps(
                    [{**LIVE_RECEIVER, "aeTitle": "XNAT", "identifier": "dicomObjectIdentifier"}]
                ),
            },
            "it still differs on identifier",
        ),
        # An update that re-created the receiver under a new id: the churn this step exists to stop.
        (
            live_receiver(directArchive=False),
            {"SCP_LISTING_AFTER_WRITE": json.dumps([{**LIVE_RECEIVER, "id": 9}])},
            "its id changed from 2 to 9",
        ),
        # A delete XNAT answered but did not apply.
        (
            json.dumps([{**LIVE_RECEIVER, "id": 1, "aeTitle": "FLIPOLD"}, LIVE_RECEIVER]),
            {"SCP_LISTING_AFTER_WRITE": json.dumps([{**LIVE_RECEIVER, "id": 1, "aeTitle": "FLIPOLD"}, LIVE_RECEIVER])},
            "2 receivers this script owns are left, not one",
        ),
    ],
    ids=[
        "put-not-stored",
        "post-not-stored",
        "post-not-stored-nothing-deleted",
        "empty-listing",
        "post-wrong-identifier",
        "id-changed",
        "delete-not-applied",
    ],
)
def test_a_write_the_read_back_does_not_show_fails_the_run(tmp_path, scp_state, env, problem):
    """XNAT answering 200 without persisting is how FLIP#822 stayed hidden, and the PUT checks nothing."""
    code, _, output = run_configure(tmp_path, env, scp_state=scp_state)
    assert code == 1, output
    assert f"did not converge on '{env.get('XNAT_AETITLE', 'FLIP_XNAT')}:8104': {problem}" in output


def test_a_read_back_that_fails_fails_the_run(tmp_path):
    code, payloads, output = run_configure(
        tmp_path, {"FAIL_SCP_READBACK": "1"}, scp_state=live_receiver(directArchive=False)
    )
    assert code != 0, output
    assert scp_writes(payloads) == [("PUT", f"{SCP}/2")]
    assert "HTTP 500" in output
    assert "is configured" not in output


@pytest.mark.parametrize(
    ("scp_state", "bad_id"),
    [
        (json.dumps([{**LIVE_RECEIVER, "id": "2/../../users", "directArchive": False}]), "2/../../users"),
        (json.dumps([{**LIVE_RECEIVER, "id": "7;x", "aeTitle": "FLIPOLD"}, LIVE_RECEIVER]), "7;x"),
    ],
    ids=["kept", "deleted"],
)
def test_a_receiver_id_that_is_not_a_plain_number_never_reaches_a_url(tmp_path, scp_state, bad_id):
    """XNAT generates the ids, but each goes into a PUT or DELETE URL, so it is checked first."""
    code, payloads, output = run_configure(tmp_path, scp_state=scp_state)
    assert code == 1, output
    assert f"DICOM SCP receiver with id '{bad_id}'" in output
    assert scp_writes(payloads) == []


@pytest.mark.parametrize("title", [" XNAT", "XNAT ", "XN\\AT", "X" * 17, "XNÄT", "XN\tAT"])
def test_an_ae_title_xnat_would_refuse_is_refused_before_xnat_is_touched(tmp_path, title):
    """XNAT checks the AE title when a receiver is created, not when one is updated in place."""
    code, payloads, output = run_configure(tmp_path, {"XNAT_AETITLE": title}, scp_state=live_receiver())
    assert code == 1, output
    assert "XNAT_AETITLE must be 1 to 16 printable ASCII characters" in output
    assert payloads == "", "XNAT was contacted before the AE title was checked"


@pytest.mark.parametrize("title", ["FLIP XNAT", "X" * 16, "A", "XNAT-1_GSTT.2"])
def test_an_ae_title_xnat_accepts_reaches_the_receiver(tmp_path, title):
    """Created through the stub's POST, which applies XNAT's own pattern, so the two rules must agree."""
    code, payloads, output = run_configure(tmp_path, {"XNAT_AETITLE": title}, scp_state=f"[{STOCK_RECEIVER}]")
    assert code == 0, output
    assert [r["aeTitle"] for r in receivers_after(tmp_path)] == [title]


def test_refuses_to_delete_a_foreign_pacs_while_still_on_mock_defaults(tmp_path):
    """An unrelated redeploy must not delete a PACS the operator registered by hand."""
    code, payloads, output = run_configure(
        tmp_path,
        pacs_state='[{"id":1,"aeTitle":"SECTRA_QR","host":"10.0.0.10","queryRetrievePort":8059}]',
    )
    assert code != 0, "should refuse rather than delete a registration it may not own"
    assert "SECTRA_QR at 10.0.0.10:8059" in output
    assert not any("/xapi/pacs/1" in u for u in deletes(payloads)), "deleted it anyway"


def test_injected_json_in_a_pacs_value_cannot_change_other_fields(tmp_path):
    """Values are data, not JSON fragments: a crafted host must not flip defaultQueryRetrievePacs."""
    code, payloads, output = run_configure(
        tmp_path,
        {"PACS_HOST": 'x", "defaultQueryRetrievePacs": false, "z": "y'},
    )
    assert code == 0, output
    pacs = payload_for(payloads, "/xapi/pacs")
    assert pacs["defaultQueryRetrievePacs"] is True, "injected key won"
    assert pacs["host"] == 'x", "defaultQueryRetrievePacs": false, "z": "y'


def test_non_numeric_port_fails_naming_the_variable(tmp_path):
    """A bad port must fail here, not reach XNAT as an opaque 400."""
    code, _, output = run_configure(tmp_path, {"PACS_QR_PORT": "8059abc"})
    assert code != 0, "a non-numeric port was accepted"


def test_scp_receiver_binds_the_configured_port(tmp_path):
    """XNAT_PORT is the C-MOVE destination port; a receiver on any other port never gets the study."""
    code, payloads, output = run_configure(tmp_path, {"XNAT_PORT": "11112"})
    assert code == 0, output
    assert payload_for(payloads, "/xapi/dicomscp")["port"] == 11112


def test_scp_receiver_keeps_the_settings_the_dqr_import_path_depends_on(tmp_path):
    """These four are why the receiver is re-created rather than left at XNAT's defaults.

    ``dqrObjectIdentifier`` is what routes an arriving study to the project DQR requested it for;
    without ``directArchive`` + ``customProcessing`` the study lands in the prearchive and is never
    archived; ``anonymizationEnabled`` is what applies the site-wide anonymization script, so
    turning it off sends identifiable DICOM into the archive.
    """
    code, payloads, output = run_configure(tmp_path)
    assert code == 0, output

    receiver = payload_for(payloads, "/xapi/dicomscp")
    assert receiver["identifier"] == "dqrObjectIdentifier"
    assert receiver["directArchive"] is True
    assert receiver["customProcessing"] is True
    assert receiver["anonymizationEnabled"] is True
    assert receiver["enabled"] is True
    # Routing is off: FLIP routes by DQR's identifier. The whitelist is off until the kit names the
    # PACS's senders (see the PACS_STORE_SENDERS tests), since a wrong one drops the studies FLIP asked for.
    assert receiver["whitelistEnabled"] is False
    assert receiver["whitelist"] == []
    assert receiver["routingExpressionsEnabled"] is False


def test_store_senders_turn_the_whitelist_on_with_xnats_entries(tmp_path):
    """PACS_STORE_SENDERS becomes XNAT's sender whitelist: entries trimmed, blanks and repeats dropped (FLIP#1143)."""
    env = {"PACS_STORE_SENDERS": " PACSSTORE@10.0.0.10, 10.0.0.0/24 ,,PACSSTORE@10.0.0.10"}
    code, payloads, output = run_configure(tmp_path, env)
    assert code == 0, output
    receiver = payload_for(payloads, "/xapi/dicomscp")
    assert receiver["whitelistEnabled"] is True
    assert receiver["whitelist"] == ["10.0.0.0/24", "PACSSTORE@10.0.0.10"]
    assert "accepts C-STORE only from: 10.0.0.0/24, PACSSTORE@10.0.0.10" in output

    code, payloads, output = run_configure(tmp_path / "again", env, scp_state=json.dumps(receivers_after(tmp_path)))
    assert code == 0, output
    assert scp_writes(payloads) == [], "the re-run rewrote a receiver that already matched"


def test_whitelist_order_xnat_returns_is_not_drift(tmp_path):
    """XNAT keeps the whitelist as a set and lists it in its own order; that is not a change to write."""
    scp_state = live_receiver(whitelistEnabled=True, whitelist=["PACSSTORE@10.0.0.10", "10.0.0.0/24"])
    env = {"PACS_STORE_SENDERS": "10.0.0.0/24,PACSSTORE@10.0.0.10"}
    code, payloads, output = run_configure(tmp_path, env, scp_state=scp_state)
    assert code == 0, output
    assert scp_writes(payloads) == []


def test_unsetting_store_senders_turns_the_whitelist_off_in_place(tmp_path):
    """A kit that drops the setting gets an open receiver back, under the same id, with a line saying so."""
    scp_state = live_receiver(whitelistEnabled=True, whitelist=["PACSSTORE@10.0.0.10"])
    code, payloads, output = run_configure(tmp_path, scp_state=scp_state)
    assert code == 0, output
    assert scp_writes(payloads) == [("PUT", f"{SCP}/2")]
    [receiver] = receivers_after(tmp_path)
    assert (receiver["whitelistEnabled"], receiver["whitelist"]) == (False, [])
    assert "accepts C-STORE from any sender that reaches port 8104" in output


def test_site_wide_anonymization_is_uploaded_and_enabled(tmp_path):
    """The receiver's anonymizationEnabled only matters if the site script is on."""
    code, payloads, output = run_configure(tmp_path)
    assert code == 0, output
    assert body_for(payloads, "/xapi/anonymize/site/enabled") == "true"
    assert ("PUT", "http://xnat-web:8080/xapi/anonymize/site") in requests_made(payloads)


def _java_string_hash(value: str) -> int:
    h = 0
    for char in value:
        h = (31 * h + ord(char)) & 0xFFFFFFFF
    return h


def _xnat_file_name(template: str, header: dict[str, str]) -> str:
    """The name XNAT 1.10's TemplatizedDicomFileNamer gives an object: each ``Hash…With…`` variable is
    ``Long.toString(List.hashCode() & 0xffffffffL, 36)`` of the named values."""

    def render(match: re.Match[str]) -> str:
        h = 1
        for keyword in match.group(1).split("With"):
            h = (31 * h + _java_string_hash(header[keyword])) & 0xFFFFFFFF
        digits = ""
        while True:
            h, digit = divmod(h, 36)
            digits = "0123456789abcdefghijklmnopqrstuvwxyz"[digit] + digits
            if not h:
                return digits

    return re.sub(r"\$\{Hash([A-Za-z0-9]+)\}", render, template)


def test_archived_files_are_named_from_hashes_only(tmp_path):
    """XNAT names each archived file from the header as it arrived, before the anonymization script runs.

    A plain variable copies the sender's header text into every file name unchecked: the original value
    of an identifying attribute, as the default template did with the Study Instance UID, or any text at
    all. A ``Hash…With…`` variable carries only a hash of its inputs.
    """
    code, payloads, output = run_configure(tmp_path)
    assert code == 0, output
    naming = [p for p in site_config_payloads(payloads) if "dicomFileNameTemplate" in p]
    assert len(naming) == 1, "the file-name template is not set"
    assert naming[0]["useSopInstanceUidToUniquelyIdentifyDicom"] is True

    template = naming[0]["dicomFileNameTemplate"]
    variables = re.findall(r"\$\{([A-Za-z0-9]+)\}", template)
    for name in variables:
        assert re.fullmatch(r"Hash\w+WithSOPInstanceUID", name), f"${{{name}}} puts header text in the file name"
    assert re.fullmatch(r"[-_]*", re.sub(r"\$\{[A-Za-z0-9]+\}", "", template)), f"literal text in {template!r}"


def test_archived_file_names_survive_a_sop_instance_uid_hash_collision(tmp_path):
    """Names that collide overwrite each other without a warning.

    XNAT's hash is 32 bits and linear in each value, so every hash of the SOP Instance UID with a value
    the whole series shares collides when the UIDs' own hashes do. The template needs a hash over a value
    that differs between the instances of a scan. "Aa" and "BB" have the same Java string hash.
    """
    code, payloads, output = run_configure(tmp_path)
    assert code == 0, output
    template = next(p for p in site_config_payloads(payloads) if "dicomFileNameTemplate" in p)["dicomFileNameTemplate"]
    series = {
        "StudyInstanceUID": "1.2.3",
        "SeriesInstanceUID": "1.2.3.4",
        "SOPClassUID": "1.2.840.10008.5.1.4.1.1.2",
        "SeriesNumber": "1",
    }
    first = _xnat_file_name(template, series | {"SOPInstanceUID": "1.2.3.4.Aa", "InstanceNumber": "1"})
    second = _xnat_file_name(template, series | {"SOPInstanceUID": "1.2.3.4.BB", "InstanceNumber": "2"})
    assert first != second, f"two instances of one scan are both named {first}"


def test_dqr_stays_restricted_to_authorised_accounts(tmp_path):
    """allowAllUsersToUseDqr would let any XNAT account pull arbitrary studies from the trust PACS."""
    code, payloads, output = run_configure(tmp_path)
    assert code == 0, output
    assert payload_for(payloads, "/xapi/dqr/settings")["allowAllUsersToUseDqr"] is False


def test_the_processing_url_goes_out_with_the_site_activation(tmp_path):
    """Container Service jobs reach XNAT at processingUrl; it rides on the one POST that initialises the site."""
    url = "http://127.0.0.1:8104"
    code, payloads, output = run_configure(tmp_path, {"XNAT_PROCESSING_URL": url})
    assert code == 0, output
    activation = [p for p in site_config_payloads(payloads) if "initialized" in p]
    assert len(activation) == 1, activation
    assert activation[0]["initialized"] is True, activation
    assert activation[0]["siteUrl"], activation
    assert activation[0]["processingUrl"] == url, activation


def test_without_a_processing_url_the_activation_sends_none(tmp_path):
    code, payloads, output = run_configure(tmp_path)
    assert code == 0, output
    assert not any("processingUrl" in p for p in site_config_payloads(payloads)), payloads


def test_only_administrators_create_projects_and_projects_are_private(tmp_path):
    """A project another account made could stand in for a hub project's, and a protected one lists its hub id."""
    projects = json.dumps({"ResultSet": {"Result": [{"ID": "PROTECTED1"}, {"ID": "PRIVATE1"}]}})
    code, payloads, output = run_configure(tmp_path, {"PROJECTS_BODY": projects})
    assert code == 0, output
    settings = [p for p in site_config_payloads(payloads) if "uiAllowNonAdminProjectCreation" in p]
    assert settings == [
        {
            "uiAllowNonAdminProjectCreation": False,
            "securityAllowNonPrivateProjects": False,
            "securityNewUserRegistrationDisabled": True,
            "restrictUserListAccessToAdmins": True,
        }
    ]

    made = requests_made(payloads)
    made_private = [url for method, url in made if method == "PUT" and url.endswith("/accessibility/private")]
    assert made_private == ["http://xnat-web:8080/data/projects/PROTECTED1/accessibility/private"]
    # XNAT refuses an accessibility change once non-private projects are off.
    settings_post = [i for i, (m, u) in enumerate(made) if m == "POST" and u.endswith("/xapi/siteConfig")]
    assert made.index(("PUT", made_private[0])) < settings_post[-1]


def test_a_project_setting_xnat_did_not_take_fails_the_run(tmp_path):
    code, _, output = run_configure(tmp_path, {"PROJECT_SETTING_BODY": "true"})
    assert code != 0
    assert "uiAllowNonAdminProjectCreation=true" in output


@pytest.mark.parametrize(
    ("body", "setting"),
    [
        ("REGISTRATION_DISABLED_BODY", "securityNewUserRegistrationDisabled"),
        ("USER_LIST_RESTRICTED_BODY", "restrictUserListAccessToAdmins"),
    ],
)
def test_a_user_setting_xnat_did_not_take_fails_the_run(tmp_path, body, setting):
    """Self-registration or a user list open to every account must not pass unnoticed."""
    code, _, output = run_configure(tmp_path, {body: "false"})
    assert code != 0
    assert f"{setting}=false after it was set to true" in output


def test_guest_account_is_disabled(tmp_path):
    """An enabled guest is an unauthenticated reader of an archive holding patient imaging."""
    code, payloads, output = run_configure(tmp_path)
    assert code == 0, output
    assert ("PUT", "http://xnat-web:8080/xapi/users/guest/enabled/false") in requests_made(payloads)


def test_pacs_registration_carries_the_flags_dqr_selects_on(tmp_path):
    """defaultQueryRetrievePacs is how DQR picks this PACS, and imaging-api how it resolves the id."""
    code, payloads, output = run_configure(tmp_path)
    assert code == 0, output

    pacs = payload_for(payloads, "/xapi/pacs")
    assert pacs["defaultQueryRetrievePacs"] is True
    assert pacs["defaultStoragePacs"] is True
    assert pacs["queryable"] is True
    assert pacs["storable"] is True


def test_extended_negotiation_defaults_on_and_is_configurable(tmp_path):
    """A PACS without relational-query support rejects the association unless this is off."""
    code, payloads, output = run_configure(tmp_path)
    assert code == 0, output
    assert payload_for(payloads, "/xapi/pacs")["supportsExtendedNegotiations"] is True

    code, payloads, output = run_configure(tmp_path / "off", {"PACS_SUPPORTS_EXTENDED_NEGOTIATIONS": "false"})
    assert code == 0, output
    assert payload_for(payloads, "/xapi/pacs")["supportsExtendedNegotiations"] is False


@pytest.mark.parametrize("value", ["yes", "True", "1", ""])
def test_non_boolean_extended_negotiation_is_refused(tmp_path, value):
    """jq would take `1` as the number 1 and reject `yes` with a message naming neither the
    variable nor the accepted values."""
    code, _, output = run_configure(tmp_path, {"PACS_SUPPORTS_EXTENDED_NEGOTIATIONS": value})
    assert code != 0, f"{value!r} was accepted as a boolean"
    assert "PACS_SUPPORTS_EXTENDED_NEGOTIATIONS" in output


def test_availability_window_is_written_enabled(tmp_path):
    """A window is never written disabled.

    DQR 3.1.0 does not read an interval's ``enabled`` flag (only ``isAvailableNow``, which it computes
    from the clock and which has no setter, so the script no longer sends ``availableNow``), but a
    disabled write would be a trap the day a later DQR starts honouring it.
    """
    code, payloads, output = run_configure(tmp_path)
    assert code == 0, output

    availability = payload_for(payloads, "/availability")
    assert availability["enabled"] is True
    assert "availableNow" not in availability


def test_dqr_retry_and_poll_settings_reach_xnat(tmp_path):
    """The retry count and wait are the throttle a PACS team agrees to; a swap inverts it."""
    code, payloads, output = run_configure(
        tmp_path,
        {"DQR_MAX_PACS_REQUEST_ATTEMPTS": "25", "DQR_RETRY_WAIT_SECONDS": "120"},
    )
    assert code == 0, output

    dqr = payload_for(payloads, "/xapi/dqr/settings")
    assert dqr["dqrMaxPacsRequestAttempts"] == "25"
    assert dqr["dqrWaitToRetryRequestInSeconds"] == "120"
    assert dqr["pacsAvailabilityCheckFrequency"] == "1 minute"
    assert dqr["allowAllProjectsToUseDqr"] is True


def test_a_rejected_availability_window_fails_the_run(tmp_path):
    """A 400 that is not an overlap means the schedule was refused.

    Reporting it as applied is the worst outcome available: a trust that negotiated an
    out-of-hours window would be told it was in force while DQR retrieved around the clock.
    """
    code, _, output = run_configure(
        tmp_path,
        {"AVAIL_STATUS": "400", "AVAIL_BODY": '{"error":"Unknown day of week: FUNDAY"}'},
    )
    assert code != 0, "a refused availability window was reported as applied"
    assert "availability" in output.lower()


def test_a_server_error_on_availability_fails_the_run(tmp_path):
    code, _, output = run_configure(tmp_path, {"AVAIL_STATUS": "500", "AVAIL_BODY": '{"error":"boom"}'})
    assert code != 0, "a failed availability write was swallowed"


def test_an_overlap_refusal_is_a_failure_not_a_sign_the_window_is_in_place(tmp_path):
    """DQR refusing a create because it overlaps stops the run; it is never read as "already configured"."""
    code, _, output = run_configure(
        tmp_path,
        {
            "PACS_AVAILABILITY_DAYS": "MONDAY",
            "AVAIL_STATUS": "400",
            "AVAIL_BODY": "User admin tried to create an availability interval for PACS 7 but the interval was "
            "invalid (probable overlap with existing interval).",
        },
    )
    assert code != 0, "an overlap refusal was read as the window being in place"


def test_a_registration_that_did_not_take_fails_rather_than_configuring_nothing(tmp_path):
    """XNAT answering 200 without persisting is exactly how FLIP#822 stayed hidden."""
    code, _, output = run_configure(tmp_path, {"SWALLOW_PACS_POST": "1"})
    assert code != 0, "an unregistered PACS was treated as configured"
    assert "not registered" in output


def test_drift_is_corrected_in_place_rather_than_re_created(tmp_path):
    """A delete-and-recreate would change the PACS id under an import that has already resolved it."""
    code, payloads, output = run_configure(
        tmp_path,
        {"PACS_HOST": "10.0.0.10", "PACS_QR_PORT": "8059"},
        pacs_state=MOCK_PACS_REGISTRATION,
    )
    assert code == 0, output
    assert ("PUT", "http://xnat-web:8080/xapi/pacs/7") in requests_made(payloads)
    assert not [u for m, u in requests_made(payloads) if m == "DELETE" and "/xapi/pacs/" in u]


@pytest.mark.parametrize(
    ("users", "failing"),
    [
        (None, "/xapi/users"),  # creating FLIP's administrator: the body carries its password
        ({**new_database(), "flipAdmin": LEFT_PART_WAY}, "/xapi/users/flipAdmin"),
        (configured_site(), "/xapi/users/flipServiceAccount"),  # setting the service password
    ],
)
def test_credentials_are_not_echoed_when_a_call_fails(tmp_path, users, failing):
    """The configure output is tee'd to a log file on the XNAT host."""
    code, _, output = run_configure(tmp_path, {"FAIL_ON_URL": failing, "FAIL_STATUS": "500"}, users=users)
    assert code != 0, "a 500 from XNAT did not abort the run"
    for secret in ("kitadmin", "svc-secret"):
        assert secret not in output, f"the {secret!r} password reached the configure log"


@pytest.mark.parametrize(("lost", "expected_exit"), [("", 0), ("1", 1)])
def test_a_failed_container_manager_grant_is_judged_by_the_roles_admin_holds(tmp_path, lost, expected_exit):
    """XNAT 1.10.2.1 can add the role on a fresh install and still answer 500 (FLIP#1954)."""
    code, _, output = run_configure(
        tmp_path, {"FAIL_ON_URL": "/roles/ContainerManager", "ROLE_GRANT_LOST": lost}, pacs_state=MOCK_PACS_REGISTRATION
    )
    assert code == expected_exit, output


# ── FLIP configures XNAT as its own administrator; the built-in admin is disabled (FLIP#1569) ──


def credentials_used(tmp_path, method: str, endpoint: str) -> list[str]:
    """The ``user:password`` every ``method`` request to ``endpoint`` authenticated with."""
    log = tmp_path / "creds.txt"
    used = []
    for line in log.read_text().splitlines() if log.exists() else []:
        made, url, creds = line.split(" ", 2)
        if made == method and url.endswith(endpoint):
            used.append(creds)
    return used


def writes(payloads: str) -> list[tuple[str, str]]:
    return [(m, u) for m, u in requests_made(payloads) if m in {"POST", "PUT", "DELETE"}]


def test_a_new_database_is_configured_through_the_builtin_admin(tmp_path):
    """make-xnat-config.sh seeds the built-in admin with the kit's password; the run makes FLIP's own."""
    code, payloads, output = run_configure(tmp_path, pacs_state=MOCK_PACS_REGISTRATION)
    assert code == 0, output
    users = users_after(tmp_path)
    assert users["flipAdmin"]["password"] == "kitadmin"  # pragma: allowlist secret
    assert users["flipAdmin"]["enabled"] is True
    assert {"Administrator", "non_expiring", "ContainerManager"} <= set(users["flipAdmin"]["roles"])
    assert users["admin"]["enabled"] is False
    assert credentials_used(tmp_path, "POST", "/xapi/siteConfig")[0] == "admin:kitadmin"  # the activation call
    assert credentials_used(tmp_path, "PUT", "/xapi/users/admin/enabled/false") == ["flipAdmin:kitadmin"]
    # Created disabled, and enabled only once it holds its roles: a run that stops between the two leaves
    # an account nobody can sign in with.
    created = [
        json.loads(b.partition("\n")[2])
        for b in payloads.split("=== ")
        if b.startswith("POST ") and b.partition("\n")[0].endswith("/xapi/users")
    ]
    assert [(u["username"], u.get("enabled")) for u in created] == [("flipAdmin", False), ("flipServiceAccount", None)]
    made = requests_made(payloads)
    base = "http://xnat-web:8080/xapi/users/flipAdmin"
    assert made.index(("PUT", f"{base}/roles")) < made.index(("PUT", f"{base}/enabled/true"))
    assert refused_logins(tmp_path) == ["flipAdmin:kitadmin"]  # the one probe before it existed


def test_the_plain_text_seed_xnat_keeps_is_cleared(tmp_path):
    """prefs-init leaves defaultAdminPassword in XNAT's preferences, readable by any site admin."""
    code, payloads, output = run_configure(tmp_path, pacs_state=MOCK_PACS_REGISTRATION)
    assert code == 0, output
    assert body_for(payloads, "/xapi/prefs/props/system/defaultAdminPassword") == '""'


def test_a_configured_site_converges_as_flips_administrator(tmp_path):
    code, payloads, output = run_configure(tmp_path, pacs_state=MOCK_PACS_REGISTRATION, users=configured_site())
    assert code == 0, output
    assert refused_logins(tmp_path) == []
    assert credentials_used(tmp_path, "POST", "/xapi/siteConfig")[0] == "flipAdmin:kitadmin"
    made = writes(payloads)
    assert not [u for m, u in made if "/xapi/users/admin" in u or u.endswith("/xapi/users/flipAdmin")], made
    assert ("POST", "http://xnat-web:8080/xapi/users") not in [w for w in made if "flipAdmin" in w[1]]
    assert any(m == "POST" and u.endswith("/xapi/dicomscp") for m, u in made), "receiver not re-applied"


def test_a_trust_from_before_flip1569_moves_to_flips_administrator(tmp_path):
    """Its built-in admin holds the kit's password; its service account an older one from the kit."""
    service = {"enabled": True, "roles": [], "password": "old"}  # pragma: allowlist secret
    users = {**new_database(), "flipServiceAccount": service}
    code, _, output = run_configure(tmp_path, pacs_state=MOCK_PACS_REGISTRATION, users=users)
    assert code == 0, output
    after = users_after(tmp_path)
    assert after["flipAdmin"]["enabled"] is True
    assert after["admin"]["enabled"] is False
    assert after["flipServiceAccount"]["password"] == "svc-secret"  # pragma: allowlist secret

    code, _, output = run_configure(tmp_path / "next", pacs_state=MOCK_PACS_REGISTRATION, users=after)
    assert code == 0, output
    assert refused_logins(tmp_path / "next") == []


def test_a_run_stopped_part_way_is_finished_by_the_next(tmp_path):
    """FLIP's administrator exists but was never enabled: the built-in admin still signs in and finishes it."""
    users = {**new_database(), "flipAdmin": LEFT_PART_WAY}
    code, payloads, output = run_configure(tmp_path, pacs_state=MOCK_PACS_REGISTRATION, users=users)
    assert code == 0, output
    after = users_after(tmp_path)["flipAdmin"]
    assert (after["password"], after["enabled"]) == ("kitadmin", True)  # pragma: allowlist secret
    assert {"Administrator", "non_expiring"} <= set(after["roles"])
    assert ("PUT", "http://xnat-web:8080/xapi/users/flipAdmin") in requests_made(payloads)


@pytest.mark.parametrize(
    ("email", "enabled"),
    [("flipadmin@nhs.net", True), ("flipadmin@nhs.net", False), ("xnat@example.com", True)],
)
def test_an_account_of_that_name_this_script_did_not_make_is_never_taken_over(tmp_path, email, enabled):
    """imaging-api names a member's XNAT account after their email, so `flipAdmin` can be a person's."""
    account = {"email": email, "enabled": enabled, "roles": [], "password": "theirs"}  # pragma: allowlist secret
    users = {**new_database(), "flipAdmin": account}
    code, payloads, output = run_configure(tmp_path, pacs_state=MOCK_PACS_REGISTRATION, users=users)
    assert code == 1, output
    assert "did not create" in output
    assert users_after(tmp_path)["flipAdmin"] == account
    assert not [u for _, u in writes(payloads) if "/xapi/users/flipAdmin" in u]


def test_a_builtin_admin_enabled_again_is_disabled(tmp_path):
    users = configured_site()
    users["admin"]["enabled"] = True
    code, _, output = run_configure(tmp_path, pacs_state=MOCK_PACS_REGISTRATION, users=users)
    assert code == 0, output
    assert users_after(tmp_path)["admin"]["enabled"] is False


def test_the_service_password_is_the_kits_on_every_run(tmp_path):
    """A kit's new service password reaches XNAT, before the plugin wait so imaging-api's 401s end soon."""
    users = configured_site()
    users["flipServiceAccount"]["password"] = "old"  # pragma: allowlist secret
    code, payloads, output = run_configure(tmp_path, pacs_state=MOCK_PACS_REGISTRATION, users=users)
    assert code == 0, output
    assert users_after(tmp_path)["flipServiceAccount"]["password"] == "svc-secret"  # pragma: allowlist secret
    made = requests_made(payloads)
    assert made.index(("PUT", "http://xnat-web:8080/xapi/users/flipServiceAccount")) < made.index(
        ("GET", "http://xnat-web:8080/xapi/plugins")
    )


def test_the_builtin_admin_is_refused_as_flips_administrator(tmp_path):
    code, payloads, output = run_configure(tmp_path, {"XNAT_ADMIN_USER": "admin"})
    assert code == 1, output
    assert "XNAT_ADMIN_USER=flipAdmin" in output
    assert requests_made(payloads) == []


def test_neither_account_signing_in_stops_before_touching_xnat(tmp_path):
    code, payloads, output = run_configure(tmp_path, users=new_database("other"))
    assert code == 1, output
    assert "accepts XNAT_ADMIN_PASSWORD for neither account" in output
    assert writes(payloads) == []


# ── A kit minted after FLIP#1413 on an XNAT still holding the old template password ────────────

OLD_TEMPLATE_PASSWORD = "admin"  # pragma: allowlist secret


def test_flips_administrator_on_the_old_template_password_takes_the_kits(tmp_path):
    users = configured_site(OLD_TEMPLATE_PASSWORD)
    code, _, output = run_configure(
        tmp_path, {"XNAT_AUTH_PROBE_ATTEMPTS": "1"}, pacs_state=MOCK_PACS_REGISTRATION, users=users
    )
    assert code == 0, output
    assert "FLIP#1413" in output
    assert users_after(tmp_path)["flipAdmin"]["password"] == "kitadmin"  # pragma: allowlist secret
    assert credentials_used(tmp_path, "PUT", "/xapi/users/flipAdmin") == ["flipAdmin:admin"]
    assert credentials_used(tmp_path, "POST", "/xapi/siteConfig")[0] == "flipAdmin:kitadmin"

    code, _, output = run_configure(tmp_path / "next", pacs_state=MOCK_PACS_REGISTRATION, users=users_after(tmp_path))
    assert code == 0, output
    assert refused_logins(tmp_path / "next") == []


def test_a_builtin_admin_on_the_old_template_password_takes_the_kits_and_moves_to_flips(tmp_path):
    """A trust from before FLIP#1569 whose kit carried the template password."""
    code, _, output = run_configure(
        tmp_path,
        {"XNAT_AUTH_PROBE_ATTEMPTS": "1"},
        pacs_state=MOCK_PACS_REGISTRATION,
        users=new_database(OLD_TEMPLATE_PASSWORD),
    )
    assert code == 0, output
    after = users_after(tmp_path)
    assert after["admin"]["password"] == "kitadmin"  # pragma: allowlist secret
    assert after["admin"]["enabled"] is False
    assert (after["flipAdmin"]["password"], after["flipAdmin"]["enabled"]) == ("kitadmin", True)


def test_the_old_template_password_is_not_tried_while_a_login_is_merely_unanswered(tmp_path):
    code, _, output = run_configure(
        tmp_path,
        {"FAIL_ON_URL": "/xapi/siteConfig/initialized", "FAIL_STATUS": "000", "XNAT_AUTH_PROBE_ATTEMPTS": "1"},
        users=configured_site(OLD_TEMPLATE_PASSWORD),
    )
    assert code == 1, output
    assert not [c for c in credentials_used(tmp_path, "GET", "/xapi/siteConfig/initialized") if c.endswith(":admin")]


def test_a_kit_still_on_the_old_template_password_gets_no_second_try(tmp_path):
    """The Make gate refuses such a kit; Helm and Snowflake reach this script without it."""
    code, _, output = run_configure(
        tmp_path,
        {"XNAT_ADMIN_PASSWORD": OLD_TEMPLATE_PASSWORD, "XNAT_AUTH_PROBE_ATTEMPTS": "1"},
        users=configured_site("other"),
    )
    assert code == 1, output
    assert len(credentials_used(tmp_path, "GET", "/xapi/siteConfig/initialized")) == 2


# ── First boot: the login page answers before the database is ready (FLIP#1384) ──────────────


def logins_probed(tmp_path) -> int:
    """How many admin logins the sign-in probes made (each failed one counts toward the lockout)."""
    return len(credentials_used(tmp_path, "GET", "/xapi/siteConfig/initialized"))


def test_first_boot_waits_out_the_window_where_no_login_works(tmp_path):
    # Two rounds of 401/401 (four logins), then XNAT is ready and the built-in admin signs in.
    code, _, output = run_configure(tmp_path, {"UNREADY_LOGINS": "4"}, pacs_state=MOCK_PACS_REGISTRATION)
    assert code == 0, output
    assert output.count("Retrying in") == 2, output
    assert "attempt 2/6" in output
    assert "attempt 3/6" not in output
    assert credentials_used(tmp_path, "POST", "/xapi/siteConfig")[0] == "admin:kitadmin"  # the activation call


def test_a_configured_site_still_converges_after_the_unready_window(tmp_path):
    code, _, output = run_configure(
        tmp_path, {"UNREADY_LOGINS": "4"}, pacs_state=MOCK_PACS_REGISTRATION, users=configured_site()
    )
    assert code == 0, output
    assert output.count("Retrying in") == 2, output
    assert credentials_used(tmp_path, "POST", "/xapi/siteConfig")[0] == "flipAdmin:kitadmin"


def test_a_wrong_password_fails_well_short_of_the_xnat_lockout(tmp_path):
    """XNAT locks an account after about 20 failed logins; the retries must not get either there."""
    code, payloads, output = run_configure(tmp_path, users=configured_site("other"))
    assert code == 1, output
    assert "after 6 attempt(s)" in output
    assert "locks an account" in output
    # Six rounds of both accounts, then one try each of the old template password (FLIP#1413).
    assert logins_probed(tmp_path) == 14
    assert writes(payloads) == []


@pytest.mark.parametrize("value", ["0", "9", "6s", "1.5", "08", "abc", ""])
def test_an_unsafe_attempt_count_is_refused_before_any_login(tmp_path, value):
    """A count outside 1-8 could pass the lockout, and a non-number would never end the loop."""
    code, _, output = run_configure(tmp_path, {"XNAT_AUTH_PROBE_ATTEMPTS": value}, users=new_database("other"))
    if value == "":  # unset → the default of 6
        assert "after 6 attempt(s)" in output
        return
    assert code == 1, output
    assert "XNAT_AUTH_PROBE_ATTEMPTS must be" in output
    assert logins_probed(tmp_path) == 0


@pytest.mark.parametrize("value", ["20s", "0", "00", "-1", "1.5"])
def test_an_unusable_wait_is_refused_before_any_login(tmp_path, value):
    """A zero wait would spend the failed logins without giving XNAT any time to initialise."""
    code, _, output = run_configure(tmp_path, {"XNAT_AUTH_PROBE_WAIT_SECONDS": value})
    assert code == 1, output
    assert "XNAT_AUTH_PROBE_WAIT_SECONDS must be" in output
    assert logins_probed(tmp_path) == 0


@pytest.mark.parametrize(
    ("status", "hint"),
    [
        ("000", "Nothing answered"),
        ("503", "server error"),
        ("401", "locks an account"),
        ("302", "expired password"),
    ],
)
def test_the_final_error_points_at_the_cause(tmp_path, status, hint):
    code, _, output = run_configure(
        tmp_path,
        {"FAIL_ON_URL": "/xapi/siteConfig/initialized", "FAIL_STATUS": status, "XNAT_AUTH_PROBE_ATTEMPTS": "2"},
    )
    assert code == 1, output
    assert f"flipAdmin: HTTP {status}, admin: HTTP {status}" in output
    assert hint in output


def test_an_expired_password_is_named(tmp_path):
    """A year after its password was set, an account without non_expiring is redirected, not refused."""
    users = configured_site()
    code, _, output = run_configure(
        tmp_path, {"EXPIRED_USERS": "flipAdmin", "XNAT_AUTH_PROBE_ATTEMPTS": "1"}, users=users
    )
    assert code == 1, output
    assert "expired password" in output


# ── The availability schedule converges onto the kit (FLIP#1455) ──────────────────────────────
#
# These run the script against a DQR that starts with a schedule, and assert the writes it made and
# what DQR holds afterwards.


@pytest.mark.parametrize(
    ("var", "value", "field", "stored"),
    [
        ("PACS_AVAILABILITY_START", "19:00", "availabilityStart", "19:00"),
        ("PACS_AVAILABILITY_END", "18:30", "availabilityEnd", "18:30"),
        ("PACS_THREADS", "3", "threads", 3),
        ("PACS_UTILIZATION_PERCENT", "40", "utilizationPercent", 40),
    ],
)
def test_a_changed_window_is_applied_in_place(tmp_path, var, value, field, stored):
    """Each throttle field the kit sets reaches a live schedule, by PUT on the existing interval."""
    code, payloads, output = run_configure(
        tmp_path, {var: value}, pacs_state=MOCK_PACS_REGISTRATION, avail_state=DEFAULT_SCHEDULE
    )
    assert code == 0, output

    expected = [("PUT", f"http://xnat-web:8080/xapi/pacs/7/availability/{40 + i}") for i in range(7)]
    assert availability_writes(payloads) == expected, "expected one in-place update per day and nothing else"
    after = schedule_after(tmp_path)
    for i, day in enumerate(WEEK):
        assert [item["id"] for item in after[day]] == [40 + i], f"{day} was not updated in place"
        assert after[day][0][field] == stored, f"{day} still has the old {field}"


def test_an_update_names_its_day_and_pacs(tmp_path):
    """DQR's PUT takes the day and the PACS from the body: without pacsId the interval moves to PACS 0."""
    code, payloads, output = run_configure(
        tmp_path, {"PACS_THREADS": "2"}, pacs_state=MOCK_PACS_REGISTRATION, avail_state=DEFAULT_SCHEDULE
    )
    assert code == 0, output

    puts = availability_bodies(payloads, "PUT")
    assert len(puts) == 7
    for (url, body), day in zip(puts, WEEK, strict=True):
        assert body["dayOfWeek"] == day, url
        assert body["pacsId"] == 7, url
    assert all(item["pacsId"] == 7 for items in schedule_after(tmp_path).values() for item in items)


def test_an_unchanged_schedule_is_left_untouched(tmp_path):
    """No write and no read-back, including against the 24:00 that DQR stores as 00:00."""
    code, payloads, output = run_configure(tmp_path, pacs_state=MOCK_PACS_REGISTRATION, avail_state=DEFAULT_SCHEDULE)
    assert code == 0, output
    assert availability_writes(payloads) == []
    assert [u for m, u in requests_made(payloads) if m == "GET" and u.endswith("/availability")] == [
        "http://xnat-web:8080/xapi/pacs/7/availability"
    ], "the schedule was read back although nothing was written"
    assert schedule_after(tmp_path) == {day: [item] for day, item in zip(WEEK, DEFAULT_SCHEDULE, strict=True)}


def test_a_removed_day_is_deleted(tmp_path):
    """Dropping a day from the kit stops retrieval on it, rather than leaving the old interval running."""
    code, payloads, output = run_configure(
        tmp_path,
        {"PACS_AVAILABILITY_DAYS": "MONDAY,TUESDAY,WEDNESDAY,THURSDAY,FRIDAY"},
        pacs_state=MOCK_PACS_REGISTRATION,
        avail_state=DEFAULT_SCHEDULE,
    )
    assert code == 0, output
    assert availability_writes(payloads) == [
        ("DELETE", "http://xnat-web:8080/xapi/pacs/7/availability/45"),
        ("DELETE", "http://xnat-web:8080/xapi/pacs/7/availability/46"),
    ]
    after = schedule_after(tmp_path)
    assert after["SATURDAY"] == []
    assert after["SUNDAY"] == []
    assert [after[day][0]["id"] for day in WEEK[:5]] == [40, 41, 42, 43, 44]


def test_a_missing_day_is_created(tmp_path):
    code, payloads, output = run_configure(
        tmp_path, pacs_state=MOCK_PACS_REGISTRATION, avail_state=[interval(40, "MONDAY")]
    )
    assert code == 0, output
    assert availability_writes(payloads) == [("POST", "http://xnat-web:8080/xapi/pacs/7/availability")] * 6
    assert [body["dayOfWeek"] for _, body in availability_bodies(payloads, "POST")] == WEEK[1:]
    after = schedule_after(tmp_path)
    assert after["MONDAY"] == [interval(40, "MONDAY")], "the day that already matched was rewritten"
    assert all(len(after[day]) == 1 for day in WEEK)


def test_a_new_pacs_gets_the_whole_schedule(tmp_path):
    """Registering through the API pre-creates nothing (only DQR's admin UI does), so every day is created."""
    code, payloads, output = run_configure(tmp_path)
    assert code == 0, output
    assert len(availability_writes(payloads, "POST")) == 7
    assert all(
        window(items[0]) == ("00:00", "00:00", 1, 100) and len(items) == 1
        for items in schedule_after(tmp_path).values()
    )


def test_a_second_interval_on_a_listed_day_is_removed(tmp_path):
    """An extra window on a listed day widens retrieval beyond the agreed one. The matching one stays."""
    code, payloads, output = run_configure(
        tmp_path,
        {"PACS_AVAILABILITY_DAYS": "MONDAY", "PACS_AVAILABILITY_START": "18:00"},
        pacs_state=MOCK_PACS_REGISTRATION,
        avail_state=[interval(40, "MONDAY", end="08:00"), interval(41, "MONDAY", start="18:00")],
    )
    assert code == 0, output
    assert availability_writes(payloads) == [("DELETE", "http://xnat-web:8080/xapi/pacs/7/availability/40")]
    assert [item["id"] for item in schedule_after(tmp_path)["MONDAY"]] == [41]


def test_with_no_matching_interval_the_oldest_is_updated_and_the_rest_removed(tmp_path):
    code, payloads, output = run_configure(
        tmp_path,
        {"PACS_AVAILABILITY_DAYS": "MONDAY", "PACS_AVAILABILITY_START": "09:00", "PACS_AVAILABILITY_END": "17:00"},
        pacs_state=MOCK_PACS_REGISTRATION,
        avail_state=[interval(40, "MONDAY", end="08:00"), interval(41, "MONDAY", start="18:00")],
    )
    assert code == 0, output
    assert availability_writes(payloads) == [
        ("DELETE", "http://xnat-web:8080/xapi/pacs/7/availability/41"),
        ("PUT", "http://xnat-web:8080/xapi/pacs/7/availability/40"),
    ]
    assert [window(item) for item in schedule_after(tmp_path)["MONDAY"]] == [("09:00", "17:00", 1, 100)]


def test_removals_run_before_updates_and_updates_before_creations(tmp_path):
    """A failure part-way must leave less retrieval scheduled than agreed, never more."""
    code, payloads, output = run_configure(
        tmp_path,
        {"PACS_AVAILABILITY_DAYS": "MONDAY,TUESDAY", "PACS_AVAILABILITY_START": "08:00"},
        pacs_state=MOCK_PACS_REGISTRATION,
        avail_state=[interval(40, "MONDAY"), interval(45, "SATURDAY")],
    )
    assert code == 0, output
    assert [m for m, _ in availability_writes(payloads)] == ["DELETE", "PUT", "POST"]


def test_a_not_modified_answer_to_an_update_is_accepted(tmp_path):
    """DQR answers 304 to a PUT with nothing to change, as when another run got there first."""
    code, payloads, output = run_configure(
        tmp_path,
        {"PACS_THREADS": "2", "AVAIL_PUT_ALREADY_APPLIED": "1"},
        pacs_state=MOCK_PACS_REGISTRATION,
        avail_state=DEFAULT_SCHEDULE,
    )
    assert code == 0, output
    assert len(availability_writes(payloads, "PUT")) == 7
    assert all(item["threads"] == 2 for items in schedule_after(tmp_path).values() for item in items)


def test_a_write_that_did_not_take_fails_the_run(tmp_path):
    """XNAT answering 200 without storing is how FLIP#822 stayed hidden, so the schedule is read back."""
    code, _, output = run_configure(
        tmp_path,
        {"PACS_THREADS": "2", "SWALLOW_AVAIL_PUT": "1"},
        pacs_state=MOCK_PACS_REGISTRATION,
        avail_state=DEFAULT_SCHEDULE,
    )
    assert code != 0, "a schedule that did not change was reported as matching the kit"


def test_a_failed_schedule_read_stops_the_run_with_one_error(tmp_path):
    """xnat_curl reports the failed GET; a second, misleading "not a schedule" error must not follow."""
    code, payloads, output = run_configure(
        tmp_path, {"FAIL_ON_URL": "/xapi/pacs/7/availability"}, pacs_state=MOCK_PACS_REGISTRATION
    )
    assert code != 0
    assert output.count("ERROR:") == 1, output
    assert availability_writes(payloads) == []


def test_a_second_run_changes_nothing(tmp_path):
    """Whatever the first run wrote, the next one reads back as matching. Covers H:MM and listing a day twice."""
    env = {"PACS_AVAILABILITY_DAYS": "MONDAY, TUESDAY,MONDAY", "PACS_AVAILABILITY_START": "7:30"}
    code, payloads, output = run_configure(tmp_path / "first", env, pacs_state=MOCK_PACS_REGISTRATION)
    assert code == 0, output
    assert len(availability_writes(payloads, "POST")) == 2, "a day listed twice was scheduled twice"
    first = json.loads((tmp_path / "first" / "availability.json").read_text())
    assert {(i["dayOfWeek"], i["availabilityStart"], i["availabilityEnd"]) for i in first} == {
        ("MONDAY", "07:30", "00:00"),
        ("TUESDAY", "07:30", "00:00"),
    }

    code, payloads, output = run_configure(
        tmp_path / "second", env, pacs_state=MOCK_PACS_REGISTRATION, avail_state=first
    )
    assert code == 0, output
    assert availability_writes(payloads) == []


@pytest.mark.parametrize(
    ("var", "value"),
    [
        ("PACS_AVAILABILITY_DAYS", "MONDAY,FUNDAY"),
        ("PACS_AVAILABILITY_DAYS", "monday"),
        ("PACS_AVAILABILITY_DAYS", ","),
        ("PACS_AVAILABILITY_START", "25:00"),
        ("PACS_AVAILABILITY_START", "7"),
        ("PACS_AVAILABILITY_START", "07:00:00"),
        ("PACS_AVAILABILITY_END", "07:60"),
        ("PACS_AVAILABILITY_END", "24:30"),
        ("PACS_THREADS", "0"),
        ("PACS_THREADS", "two"),
        ("PACS_THREADS", "1.5"),
        ("PACS_UTILIZATION_PERCENT", "0"),
        ("PACS_UTILIZATION_PERCENT", "101"),
        ("PACS_UTILIZATION_PERCENT", "50%"),
    ],
)
def test_an_invalid_schedule_is_refused_before_xnat_is_touched(tmp_path, var, value):
    """The converge removes before it writes, so a value DQR refused part-way would leave days unscheduled."""
    code, payloads, output = run_configure(tmp_path, {var: value}, avail_state=DEFAULT_SCHEDULE)
    assert code != 0, f"{var}={value!r} was accepted"
    assert var in output
    assert requests_made(payloads) == [], "XNAT was contacted before the schedule was validated"


@pytest.mark.parametrize(
    ("start", "end"),
    [
        ("19:00", "07:00"),  # the out-of-hours window the kit templates used to invite
        ("23:00", "03:00"),
        ("12:00", "12:00"),  # starts where it ends: DQR never runs it
        ("7:30", "07:30"),  # the same, through DQR's H:MM form
        ("00:30", "00:15"),
    ],
)
@pytest.mark.parametrize("schedule", [[], DEFAULT_SCHEDULE], ids=["empty", "existing"])
def test_a_kit_window_that_crosses_midnight_is_refused_before_xnat_is_touched(tmp_path, start, end, schedule):
    """DQR runs a window whose start is not before its end inverted, during the day (FLIP#1465)."""
    code, payloads, output = run_configure(
        tmp_path, {"PACS_AVAILABILITY_START": start, "PACS_AVAILABILITY_END": end}, avail_state=schedule
    )
    assert code == 1, f"{start}-{end} was accepted"
    assert requests_made(payloads) == [], "XNAT was contacted before the window was validated"
    assert json.loads((tmp_path / "availability.json").read_text()) == schedule


@pytest.mark.parametrize(
    ("start", "end"),
    [("19:00", "24:00"), ("19:00", "00:00"), ("00:00", "24:00"), ("00:00", "00:00"), ("00:00", "07:00")],
)
def test_a_kit_window_ending_at_midnight_is_accepted(tmp_path, start, end):
    """24:00, and 00:00 as DQR stores it, are the end of the day, so these windows do not cross it."""
    code, _, output = run_configure(
        tmp_path,
        {"PACS_AVAILABILITY_DAYS": "MONDAY", "PACS_AVAILABILITY_START": start, "PACS_AVAILABILITY_END": end},
        pacs_state=MOCK_PACS_REGISTRATION,
    )
    assert code == 0, output
    stored_end = "00:00" if end in ("24:00", "00:00") else end
    assert [window(item) for item in schedule_after(tmp_path)["MONDAY"]] == [(start, stored_end, 1, 100)]


def test_a_change_made_in_xnat_is_reverted(tmp_path):
    """The kit owns the schedule: an edit in XNAT's admin page is put back by the next run, in place."""
    edited = [interval(40, "MONDAY", start="08:00", end="18:00", threads=2), *DEFAULT_SCHEDULE[1:]]
    code, payloads, output = run_configure(tmp_path, pacs_state=MOCK_PACS_REGISTRATION, avail_state=edited)
    assert code == 0, output
    assert availability_writes(payloads) == [("PUT", "http://xnat-web:8080/xapi/pacs/7/availability/40")]
    assert [window(i) for i in schedule_after(tmp_path)["MONDAY"]] == [("00:00", "00:00", 1, 100)]


@pytest.mark.parametrize(
    ("env", "schedule", "printed"),
    [
        ({}, [interval(40, "MONDAY", threads=2), *DEFAULT_SCHEDULE[1:]], True),  # a drifted interval
        ({}, [*DEFAULT_SCHEDULE, interval(47, "MONDAY", start="19:00", end="20:00")], True),  # an extra one
        ({}, DEFAULT_SCHEDULE, False),  # unchanged
        ({}, [], False),  # a new schedule
        ({"PACS_AVAILABILITY_DAYS": "MONDAY"}, DEFAULT_SCHEDULE, False),  # days removed from the kit
    ],
    ids=["drifted", "extra-interval", "unchanged", "new", "days-removed"],
)
def test_the_kit_owns_line_marks_only_a_hand_edit_being_replaced(tmp_path, env, schedule, printed):
    code, _, output = run_configure(tmp_path, env, pacs_state=MOCK_PACS_REGISTRATION, avail_state=schedule)
    assert code == 0, output
    assert ("The kit owns this schedule" in output) is printed


# ── More than one PACS (FLIP#2015) ───────────────────────────────────────────────────────────────
#
# PACS_* describes the default PACS and PACS_ADDITIONAL lists the others. These seed XNAT with
# registrations and assert the writes the script made and what XNAT holds afterwards.

HOSPITAL = {"name": "hospital", "aeTitle": "HOSPITAL_PACS", "host": "pacs.example.org", "qrPort": 104}
PACS_URL = "http://xnat-web:8080/xapi/pacs"


def registered(id_, ae, host, port, default, label=None):
    """One PACS as GET /xapi/pacs lists it, in step with what the script would write for it."""
    return {
        "id": id_,
        "aeTitle": ae,
        "host": host,
        "queryRetrievePort": port,
        "label": label or ae,
        "supportsExtendedNegotiations": True,
        "defaultQueryRetrievePacs": default,
        "queryable": True,
    }


MOCK_ORTHANC = registered(7, "ORTHANC", "orthanc", 4242, True, label="Test PACS instance")
HOSPITAL_REGISTERED = registered(8, "HOSPITAL_PACS", "pacs.example.org", 104, False, label="hospital")


def additional(*entries: dict) -> dict[str, str]:
    return {"PACS_ADDITIONAL": json.dumps(list(entries))}


def pacs_after(tmp_path) -> list[tuple]:
    """(id, AE title, host, port, default flag) of every registration XNAT holds after the run."""
    return [
        (p["id"], p["aeTitle"], p["host"], p["queryRetrievePort"], p["defaultQueryRetrievePacs"])
        for p in json.loads((tmp_path / "pacs.json").read_text())
    ]


def test_two_declared_pacs_are_registered_and_only_the_default_is_flagged(tmp_path):
    code, payloads, output = run_configure(tmp_path, additional(HOSPITAL))
    assert code == 0, output

    assert pacs_writes(payloads) == [("POST", PACS_URL), ("POST", PACS_URL)]
    assert pacs_after(tmp_path) == [
        (7, "ORTHANC", "orthanc", 4242, True),  # the default first
        (8, "HOSPITAL_PACS", "pacs.example.org", 104, False),
    ]
    hospital = json.loads((tmp_path / "pacs.json").read_text())[1]
    assert hospital["label"] == "hospital", "an entry without a label takes its name"
    assert hospital["defaultStoragePacs"] is False
    assert hospital["queryable"] is True
    assert hospital["supportsExtendedNegotiations"] is True


def test_a_declared_pacs_is_updated_in_place(tmp_path):
    """A changed port and flag reach the registration under its id: an import may already hold that id."""
    moved = {**HOSPITAL, "qrPort": 11112, "supportsExtendedNegotiations": False}
    code, payloads, output = run_configure(
        tmp_path, additional(moved), pacs_state=json.dumps([MOCK_ORTHANC, HOSPITAL_REGISTERED])
    )
    assert code == 0, output

    assert "PACS 'HOSPITAL_PACS' drifted on queryRetrievePort, supportsExtendedNegotiations" in output
    assert pacs_writes(payloads) == [("PUT", f"{PACS_URL}/8")]
    assert pacs_after(tmp_path) == [
        (7, "ORTHANC", "orthanc", 4242, True),
        (8, "HOSPITAL_PACS", "pacs.example.org", 11112, False),
    ]
    assert json.loads((tmp_path / "pacs.json").read_text())[1]["supportsExtendedNegotiations"] is False


def test_declared_pacs_that_match_are_left_alone(tmp_path):
    code, payloads, output = run_configure(
        tmp_path, additional(HOSPITAL), pacs_state=json.dumps([MOCK_ORTHANC, HOSPITAL_REGISTERED])
    )
    assert code == 0, output
    assert pacs_writes(payloads) == []


def test_only_an_undeclared_registration_is_removed(tmp_path):
    stray = registered(9, "STRAY", "198.51.100.9", 104, False)
    code, payloads, output = run_configure(
        tmp_path, additional(HOSPITAL), pacs_state=json.dumps([MOCK_ORTHANC, HOSPITAL_REGISTERED, stray])
    )
    assert code == 0, output

    assert "Removing PACS STRAY at 198.51.100.9:104 (id 9)" in output
    assert pacs_writes(payloads) == [("DELETE", f"{PACS_URL}/9")]
    assert [p[:2] for p in pacs_after(tmp_path)] == [(7, "ORTHANC"), (8, "HOSPITAL_PACS")]


def test_a_registration_declared_as_additional_survives_the_mock_defaults(tmp_path):
    """The refusal protects a registration nothing declares; declaring it is how an operator keeps it."""
    code, payloads, output = run_configure(tmp_path, additional(HOSPITAL), pacs_state=json.dumps([HOSPITAL_REGISTERED]))
    assert code == 0, output
    assert pacs_writes(payloads) == [("POST", PACS_URL)]
    assert pacs_after(tmp_path) == [
        (8, "HOSPITAL_PACS", "pacs.example.org", 104, False),
        (9, "ORTHANC", "orthanc", 4242, True),
    ]


# The default settings with the hospital entry's values: the switch the docs describe.
HOSPITAL_AS_DEFAULT = {"PACS_AETITLE": "HOSPITAL_PACS", "PACS_HOST": "pacs.example.org", "PACS_QR_PORT": "104"}
ORTHANC_ENTRY = {"name": "orthanc", "aeTitle": "ORTHANC", "host": "orthanc", "qrPort": 4242}


def pacs_bodies(payloads: str) -> list[tuple[str, str, str, bool]]:
    """(method, URL, label, default flag) of every POST or PUT of a PACS registration, in order."""
    found = []
    for block in payloads.split("=== "):
        header, _, rest = block.partition("\n")
        parts = header.split()
        if len(parts) == 2 and parts[0] in ("POST", "PUT") and re.search(r"/xapi/pacs(/\d+)?$", parts[1]):
            body = json.loads(rest)
            found.append((parts[0], parts[1], body["label"], body["defaultQueryRetrievePacs"]))
    return found


def labels_after(tmp_path) -> list[tuple]:
    """(id, label, default flag) of every registration XNAT holds after the run."""
    pacs = json.loads((tmp_path / "pacs.json").read_text())
    return [(p["id"], p["label"], p["defaultQueryRetrievePacs"]) for p in pacs]


def test_moving_the_default_rewrites_two_flags_and_deletes_nothing(tmp_path):
    """Changing a trust's image source: the two sets of values change places, and both ids stay."""
    orthanc = {**ORTHANC_ENTRY, "label": "Test PACS instance"}
    code, payloads, output = run_configure(
        tmp_path,
        {**HOSPITAL_AS_DEFAULT, "PACS_LABEL": "hospital", **additional(orthanc)},
        pacs_state=json.dumps([MOCK_ORTHANC, HOSPITAL_REGISTERED]),
    )
    assert code == 0, output

    # The new default is written first, and DQR takes the flag from the old one as it saves it.
    assert pacs_writes(payloads) == [("PUT", f"{PACS_URL}/8"), ("PUT", f"{PACS_URL}/7")]
    assert pacs_after(tmp_path) == [
        (7, "ORTHANC", "orthanc", 4242, False),
        (8, "HOSPITAL_PACS", "pacs.example.org", 104, True),
    ]


def test_a_switch_that_fails_part_way_leaves_xnat_a_default(tmp_path):
    """imaging-api's queries all need a default PACS: a failed write after the first must not leave XNAT none."""
    orthanc = {**ORTHANC_ENTRY, "label": "Test PACS instance"}
    code, _, output = run_configure(
        tmp_path,
        {**HOSPITAL_AS_DEFAULT, "PACS_LABEL": "hospital", **additional(orthanc), "FAIL_ON_URL": "/xapi/pacs/7"},
        pacs_state=json.dumps([MOCK_ORTHANC, HOSPITAL_REGISTERED]),
    )
    assert code != 0, output
    assert [p[0] for p in pacs_after(tmp_path) if p[4]] == [8]


def test_a_replaced_default_is_removed_only_after_the_new_one_takes_the_flag(tmp_path):
    """A new default PACS and nothing else declared: the old registration goes, last.

    It holds the label the new one takes, so it is relabelled first, keeping its flag; the new default
    takes the flag as DQR saves it, and only then is the old one deleted. A second run has nothing to do.
    """
    code, payloads, output = run_configure(
        tmp_path / "first", HOSPITAL_AS_DEFAULT, pacs_state=json.dumps([MOCK_ORTHANC])
    )
    assert code == 0, output

    assert pacs_writes(payloads) == [("PUT", f"{PACS_URL}/7"), ("POST", PACS_URL), ("DELETE", f"{PACS_URL}/7")]
    assert pacs_bodies(payloads) == [
        ("PUT", f"{PACS_URL}/7", "Test PACS instance (id 7)", True),
        ("POST", PACS_URL, "Test PACS instance", True),
    ]
    assert pacs_after(tmp_path / "first") == [(8, "HOSPITAL_PACS", "pacs.example.org", 104, True)]

    state = (tmp_path / "first" / "pacs.json").read_text()
    code, payloads, output = run_configure(tmp_path / "second", HOSPITAL_AS_DEFAULT, pacs_state=state)
    assert code == 0, output
    assert pacs_writes(payloads) == []


def test_a_new_default_that_xnat_refuses_leaves_the_old_one_the_default(tmp_path):
    """The old default is removed only once the new one is saved: if DQR refuses it, retrieval carries on."""
    code, payloads, output = run_configure(
        tmp_path / "failed", {**HOSPITAL_AS_DEFAULT, "FAIL_PACS_POST": "1"}, pacs_state=json.dumps([MOCK_ORTHANC])
    )
    assert code != 0, output
    assert ("DELETE", f"{PACS_URL}/7") not in pacs_writes(payloads)
    assert labels_after(tmp_path / "failed") == [(7, "Test PACS instance (id 7)", True)]
    assert pacs_after(tmp_path / "failed") == [(7, "ORTHANC", "orthanc", 4242, True)]

    # The next run finishes the change from there.
    state = (tmp_path / "failed" / "pacs.json").read_text()
    code, payloads, output = run_configure(tmp_path / "next", HOSPITAL_AS_DEFAULT, pacs_state=state)
    assert code == 0, output
    assert pacs_writes(payloads) == [("POST", PACS_URL), ("DELETE", f"{PACS_URL}/7")]
    assert labels_after(tmp_path / "next") == [(8, "Test PACS instance", True)]


def test_a_relabel_changes_nothing_but_the_label(tmp_path):
    """The relabel writes the registration back as XNAT lists it, under its temporary label.

    Here the old default belongs to an entry by its AE title alone, and the entry moves it to a new host.
    Until its own update it stays where it is, so a failure in between leaves XNAT retrieving from the
    address it had, not from the entry's new one.
    """
    seeded = registered(7, "HOSPITAL_PACS", "pacs-old.example.org", 104, True, label="Hospital PACS")
    env = {
        "PACS_AETITLE": "NEW_PACS",
        "PACS_HOST": "new-pacs.example.org",
        "PACS_QR_PORT": "104",
        "PACS_LABEL": "Hospital PACS",
        **additional({**HOSPITAL, "host": "pacs-new.example.org"}),
        "FAIL_PACS_POST": "1",
    }
    code, payloads, output = run_configure(tmp_path, env, pacs_state=json.dumps([seeded]))
    assert code != 0, output

    assert "labelling it 'Hospital PACS (id 7)'" in output
    relabel = payload_for(payloads, "/xapi/pacs/7")
    listed = {key: value for key, value in seeded.items() if key != "id"}
    assert {key: value for key, value in relabel.items() if value is not None} == {
        **listed,
        "label": "Hospital PACS (id 7)",
    }
    assert pacs_after(tmp_path) == [(7, "HOSPITAL_PACS", "pacs-old.example.org", 104, True)]


def test_a_temporary_label_is_cut_to_fit_100_characters(tmp_path):
    """DQR keeps at most 100 characters in a label, so a long one is shortened before its "(id N)"."""
    long_label = "L" * 95
    code, payloads, output = run_configure(
        tmp_path,
        {**HOSPITAL_AS_DEFAULT, "PACS_LABEL": long_label, **additional(ORTHANC_ENTRY)},
        pacs_state=json.dumps([registered(7, "ORTHANC", "orthanc", 4242, True, label=long_label)]),
    )
    assert code == 0, output

    temporary = "L" * 93 + " (id 7)"
    assert len(temporary) == 100
    assert pacs_bodies(payloads)[0] == ("PUT", f"{PACS_URL}/7", temporary, True)
    assert labels_after(tmp_path) == [(7, "orthanc", False), (8, long_label, True)]


def test_a_default_label_over_100_characters_is_refused_before_xnat_is_touched(tmp_path):
    code, payloads, output = run_configure(tmp_path, {"PACS_LABEL": "L" * 101}, pacs_state=MOCK_PACS_REGISTRATION)
    assert code != 0, output
    assert "PACS_LABEL (pacs.label in the Helm chart) must be at most 100 characters" in output
    assert requests_made(payloads) == []


@pytest.mark.parametrize("label", ["L" * 100, "é" * 100], ids=["ascii", "two-bytes-a-character"])
def test_a_default_label_of_100_characters_is_accepted(tmp_path, label):
    """The limit counts characters, not bytes, whatever the locale the script runs in."""
    code, payloads, output = run_configure(tmp_path, {"PACS_LABEL": label, "LC_ALL": "C"})
    assert code == 0, output
    assert labels_after(tmp_path) == [(7, label, True)]


def test_a_label_left_in_place_moves_with_the_default(tmp_path):
    """The switch with only the AE titles, hosts and ports exchanged: each label moves to the other registration.

    DQR holds one PACS per label, so the old default is first relabelled, keeping its flag until the new
    default takes it. A second run then has nothing to do.
    """
    hospital = {**HOSPITAL, "aeTitle": "ORTHANC", "host": "orthanc", "qrPort": 4242}  # the name kept
    env = {**HOSPITAL_AS_DEFAULT, **additional(hospital)}
    code, payloads, output = run_configure(
        tmp_path / "first", env, pacs_state=json.dumps([MOCK_ORTHANC, HOSPITAL_REGISTERED])
    )
    assert code == 0, output

    assert "labelling it 'Test PACS instance (id 7)'" in output
    assert pacs_bodies(payloads) == [
        ("PUT", f"{PACS_URL}/7", "Test PACS instance (id 7)", True),
        ("PUT", f"{PACS_URL}/8", "Test PACS instance", True),
        ("PUT", f"{PACS_URL}/7", "hospital", False),
    ]
    assert labels_after(tmp_path / "first") == [(7, "hospital", False), (8, "Test PACS instance", True)]

    state = (tmp_path / "first" / "pacs.json").read_text()
    code, payloads, output = run_configure(tmp_path / "second", env, pacs_state=state)
    assert code == 0, output
    assert pacs_writes(payloads) == []


def test_a_new_default_takes_the_label_of_the_pacs_it_replaces(tmp_path):
    """A new PACS made the default in one step, the old one kept as an entry: the label moves to a creation."""
    code, payloads, output = run_configure(
        tmp_path, {**HOSPITAL_AS_DEFAULT, **additional(ORTHANC_ENTRY)}, pacs_state=json.dumps([MOCK_ORTHANC])
    )
    assert code == 0, output

    assert pacs_bodies(payloads) == [
        ("PUT", f"{PACS_URL}/7", "Test PACS instance (id 7)", True),
        ("POST", PACS_URL, "Test PACS instance", True),
        ("PUT", f"{PACS_URL}/7", "orthanc", False),
    ]
    assert labels_after(tmp_path) == [(7, "orthanc", False), (8, "Test PACS instance", True)]


def test_two_entries_can_exchange_labels(tmp_path):
    """A label moving between two additional PACS: the later one in the list is relabelled first."""
    vendor = {**ORTHANC_ENTRY, "name": "vendor", "host": "vendor-orthanc"}
    seeded = [
        MOCK_ORTHANC,
        registered(8, "HOSPITAL_PACS", "pacs.example.org", 104, False, label="hospital"),
        registered(9, "ORTHANC", "vendor-orthanc", 4242, False, label="vendor"),
    ]
    code, payloads, output = run_configure(
        tmp_path,
        additional({**HOSPITAL, "label": "vendor"}, {**vendor, "label": "hospital"}),
        pacs_state=json.dumps(seeded),
    )
    assert code == 0, output

    assert pacs_bodies(payloads) == [
        ("PUT", f"{PACS_URL}/9", "vendor (id 9)", False),
        ("PUT", f"{PACS_URL}/8", "vendor", False),
        ("PUT", f"{PACS_URL}/9", "hospital", False),
    ]
    assert labels_after(tmp_path) == [(7, "Test PACS instance", True), (8, "vendor", False), (9, "hospital", False)]


def test_a_label_declared_twice_is_refused_before_xnat_is_touched(tmp_path):
    """PACS_LABEL repeated in an entry: DQR would refuse the second save part-way, after the first had
    taken the default flag away, leaving imaging-api no PACS to query."""
    seeded = json.dumps([MOCK_ORTHANC, HOSPITAL_REGISTERED])
    hospital = {**HOSPITAL, "aeTitle": "ORTHANC", "host": "orthanc", "qrPort": 4242, "label": "Hospital PACS"}
    code, payloads, output = run_configure(
        tmp_path, {**HOSPITAL_AS_DEFAULT, "PACS_LABEL": "Hospital PACS", **additional(hospital)}, pacs_state=seeded
    )
    assert code != 0, output
    assert "the label Hospital PACS is declared 2 times" in output
    assert requests_made(payloads) == []
    assert (tmp_path / "pacs.json").read_text() == seeded


def test_the_stub_saves_a_pacs_as_dqr_does(tmp_path):
    """The DQR 3.1.0 rules the order of the PACS writes rests on (read from its jar), held by the stub.

    xhbm_pacs has a unique constraint on the label and one on the AE title, host and port, and Pacs.label
    is at most 100 characters: a save that breaks one of them stores nothing. A PACS saved as the default
    takes the flag from the others.
    """
    stub = tmp_path / "curl"
    stub.write_text(STUB_CURL)
    stub.chmod(0o755)
    state = tmp_path / "pacs.json"
    state.write_text(json.dumps([MOCK_ORTHANC, HOSPITAL_REGISTERED]))
    env = {**os.environ, "PACS_STATE": str(state), "PAYLOADS": str(tmp_path / "payloads.txt")}

    def put(fields: dict) -> str:
        body = json.dumps({**HOSPITAL_REGISTERED, **fields})
        reply = subprocess.run(
            [str(stub), "-X", "PUT", f"{PACS_URL}/8", "-d", body], env=env, capture_output=True, text=True, check=True
        )
        return reply.stdout.rsplit("\n", 1)[1]

    assert put({"label": "Test PACS instance", "defaultQueryRetrievePacs": True}) == "500"
    assert put({"aeTitle": "ORTHANC", "host": "orthanc", "queryRetrievePort": 4242}) == "500"
    assert put({"label": "L" * 101}) == "500"
    assert json.loads(state.read_text()) == [MOCK_ORTHANC, HOSPITAL_REGISTERED]
    assert put({"aeTitle": "ORTHANC", "label": "L" * 100}) == "200", "an AE title alone may repeat"
    assert put({"aeTitle": "HOSPITAL_PACS", "label": "hospital"}) == "200"
    assert put({"defaultQueryRetrievePacs": True}) == "200"
    assert labels_after(tmp_path) == [(7, "Test PACS instance", False), (8, "hospital", True)]


def test_two_pacs_sharing_an_ae_title_are_told_apart_by_host_and_port(tmp_path):
    twin = {"name": "second-node", "aeTitle": "ORTHANC", "host": "orthanc-2", "qrPort": 4242}
    first = run_configure(tmp_path / "first", additional(twin))
    assert first[0] == 0, first[2]
    state = (tmp_path / "first" / "pacs.json").read_text()
    assert pacs_after(tmp_path / "first") == [
        (7, "ORTHANC", "orthanc", 4242, True),
        (8, "ORTHANC", "orthanc-2", 4242, False),
    ]

    code, payloads, output = run_configure(tmp_path / "second", additional(twin), pacs_state=state)
    assert code == 0, output
    assert pacs_writes(payloads) == [], "a second run did not recognise its own registrations"


def test_each_pacs_gets_its_own_availability_window(tmp_path):
    out_of_hours = {"days": "SATURDAY, SUNDAY", "start": "7:00", "end": "24:00", "threads": 2, "utilizationPercent": 50}
    code, payloads, output = run_configure(tmp_path, additional({**HOSPITAL, "availability": out_of_hours}))
    assert code == 0, output

    intervals = json.loads((tmp_path / "availability.json").read_text())
    hospital = [i for i in intervals if i["pacsId"] == 8]
    assert [(i["dayOfWeek"], *window(i)) for i in hospital] == [
        ("SATURDAY", "07:00", "00:00", 2, 50),
        ("SUNDAY", "07:00", "00:00", 2, 50),
    ]
    default = [i for i in intervals if i["pacsId"] == 7]
    assert [(i["dayOfWeek"], *window(i)) for i in default] == [(day, "00:00", "00:00", 1, 100) for day in WEEK]


def test_an_empty_list_is_a_single_pacs_configuration(tmp_path):
    """What the Helm chart renders for a trust that lists none must run exactly as an unset variable does."""
    unset = run_configure(tmp_path / "unset", pacs_state=MOCK_PACS_REGISTRATION, avail_state=DEFAULT_SCHEDULE)
    empty = run_configure(
        tmp_path / "empty", {"PACS_ADDITIONAL": "[]"}, pacs_state=MOCK_PACS_REGISTRATION, avail_state=DEFAULT_SCHEDULE
    )
    assert unset[0] == empty[0] == 0, unset[2] + empty[2]
    assert requests_made(unset[1]) == requests_made(empty[1])
    assert pacs_writes(empty[1]) == availability_writes(empty[1]) == []


@pytest.mark.parametrize(
    ("entries", "problem"),
    [
        ('{"name": "hospital"}', "must be a JSON list"),
        ("not json", "must be a JSON list"),
        ([{**HOSPITAL, "default": True}], "there is exactly one default PACS"),
        ([HOSPITAL, {**HOSPITAL, "host": "pacs-2.example.org"}], "the name hospital is declared 2 times"),
        ([HOSPITAL, {**HOSPITAL, "name": "again"}], "HOSPITAL_PACS at pacs.example.org:104 is declared 2 times"),
        ([{**HOSPITAL, "label": "L" * 101}], "has a label longer than 100 characters"),
        ([{**HOSPITAL, "label": "Test PACS instance"}], "the label Test PACS instance is declared 2 times"),
        (
            [HOSPITAL, {**ORTHANC_ENTRY, "host": "vendor-orthanc", "label": "hospital"}],
            "the label hospital is declared 2 times",
        ),
        (
            [{"name": "mock", "aeTitle": "ORTHANC", "host": "orthanc", "qrPort": 4242}],
            "ORTHANC at orthanc:4242 is declared",
        ),
        ([{k: v for k, v in HOSPITAL.items() if k != "name"}], "entry 1 needs a name"),
        ([{k: v for k, v in HOSPITAL.items() if k != "host"}], "the PACS named hospital needs host"),
        ([{**HOSPITAL, "qrPort": "104"}], "needs qrPort, a whole number"),
        ([{**HOSPITAL, "port": 104}], 'has an unknown key "port"'),
        ([{**HOSPITAL, "supportsExtendedNegotiations": "yes"}], "supportsExtendedNegotiations to be true or false"),
        ([{**HOSPITAL, "availability": {"days": "Monday"}}], "days must list days as MONDAY ... SUNDAY"),
        ([{**HOSPITAL, "availability": {"start": "19:00", "end": "07:00"}}], "start must be before end"),
        ([{**HOSPITAL, "availability": {"threads": 0}}], "threads must be a whole number from 1"),
        ([{**HOSPITAL, "availability": {"utilizationPercent": 101}}], "utilizationPercent must be a whole number"),
    ],
    ids=[
        "not-a-list",
        "not-json",
        "two-defaults",
        "duplicate-name",
        "duplicate-pacs",
        "label-over-100-characters",
        "the-default-label-again",
        "a-label-another-entry-takes-from-its-name",
        "the-default-again",
        "no-name",
        "no-host",
        "port-as-text",
        "unknown-key",
        "flag-as-text",
        "bad-day",
        "window-crosses-midnight",
        "no-threads",
        "over-100-percent",
    ],
)
def test_an_invalid_list_is_refused_before_xnat_is_touched(tmp_path, entries, problem):
    value = entries if isinstance(entries, str) else json.dumps(entries)
    code, payloads, output = run_configure(tmp_path, {"PACS_ADDITIONAL": value}, pacs_state=MOCK_PACS_REGISTRATION)
    assert code != 0, "an invalid PACS_ADDITIONAL was accepted"
    assert "PACS_ADDITIONAL" in output
    assert problem in output
    assert requests_made(payloads) == [], "XNAT was contacted before the list was validated"
