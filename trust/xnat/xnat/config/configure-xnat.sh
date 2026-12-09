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


# This script configures the XNAT instance
#
# Note the rest of the environment variables are available from the file
# - trust/xnat/.env
#

set -euo pipefail

# shellcheck source=./xnat-lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/xnat-lib.sh"

# Required, non-empty (":?" also rejects set-but-empty, which `set -u` does
# not): an empty value interpolated into a JSON payload produces invalid JSON
# that XNAT rejects — the failure mode behind the silent PACS registration
# bug (FLIP#822 / FLIP#862).
: "${XNAT_ADMIN_USER:?}" "${XNAT_ADMIN_PASSWORD:?}"
: "${XNAT_SERVICE_USER:?}" "${XNAT_SERVICE_PASSWORD:?}" "${XNAT_PORT:?}"

# FLIP configures XNAT as its own administrator and disables XNAT's built-in `admin` (FLIP#1569), so
# the two cannot be the same account.
XNAT_BUILTIN_ADMIN="admin"
if [[ "${XNAT_ADMIN_USER}" == "${XNAT_BUILTIN_ADMIN}" ]]; then
  echo "ERROR: XNAT_ADMIN_USER is '${XNAT_BUILTIN_ADMIN}', XNAT's built-in account, which this script disables" \
    "(FLIP#1569). Set XNAT_ADMIN_USER=flipAdmin in the kit; the next run creates it with XNAT_ADMIN_PASSWORD." >&2
  exit 1
fi

# ${VAR-default} rather than ${VAR:-default} throughout: an *unset* variable takes the default,
# but one set to the empty string stays empty and trips the guard below. An operator who writes
# PACS_HOST= in a kit file must get a loud failure, not a silent fallback to the mocked PACS.
# The bare-dash form is also the marker test_deploy_wiring.py derives the operator-knob roster
# from, so XNAT_URL keeps the colon form deliberately: it is container-network wiring that
# neither compose nor the Helm init job exposes to kit files, not a knob.
#
# XNAT's own identity and the upstream PACS. Defaults reproduce the mocked Orthanc that ships for
# development, so an unconfigured deployment behaves exactly as before; a real trust overrides them
# from its kit file (Compose) or Helm values (Kubernetes).
#
# XNAT_AETITLE is XNAT's AE title in three places that must agree: the DICOM SCP receiver, the DQR
# calling AE, and the C-MOVE destination that imaging-api hands to the PACS. The PACS opens the
# C-STORE association addressed to the AE title it has registered, so a receiver configured under a
# different title rejects it.
XNAT_URL="${XNAT_URL:-http://xnat-web:8080}" # internal to the container network
XNAT_AETITLE="${XNAT_AETITLE-FLIP_XNAT}"
PACS_HOST="${PACS_HOST-orthanc}"            # service name in compose / k8s, or a real PACS host
PACS_AETITLE="${PACS_AETITLE-ORTHANC}"
PACS_QR_PORT="${PACS_QR_PORT-4242}"
PACS_LABEL="${PACS_LABEL-Test PACS instance}"
# Relational queries / extended negotiation. On by default because both the mocked Orthanc and
# every PACS we have integrated with support it, but it is a genuine per-PACS capability: a PACS
# that does not support it must have this off or it rejects the association (FLIP#993).
PACS_SUPPORTS_EXTENDED_NEGOTIATIONS="${PACS_SUPPORTS_EXTENDED_NEGOTIATIONS-true}"
# Who may C-STORE into the receiver (FLIP#1143): comma-separated entries in XNAT's whitelist formats,
# an AE title, an IP or CIDR, or AE@IP. DICOM has no authentication and the sender chooses its own
# AE title, so AE@IP (the PACS's sending AE title at its sending address) is the entry that actually
# restricts. Empty, the default, leaves the whitelist off: a wrong list rejects the PACS's own C-STORE
# leg, and retrievals then time out with nothing logged on the PACS side. A PACS often stores from a
# different AE title, or host, than the one that answers queries.
PACS_STORE_SENDERS="${PACS_STORE_SENDERS-}"

# DQR retry behaviour and the PACS availability schedule — the throttle for a production PACS, which
# may refuse further associations after a certain volume (FLIP#993). Defaults are today's values.
DQR_MAX_PACS_REQUEST_ATTEMPTS="${DQR_MAX_PACS_REQUEST_ATTEMPTS-100}"
DQR_RETRY_WAIT_SECONDS="${DQR_RETRY_WAIT_SECONDS-300}"
PACS_AVAILABILITY_DAYS="${PACS_AVAILABILITY_DAYS-MONDAY,TUESDAY,WEDNESDAY,THURSDAY,FRIDAY,SATURDAY,SUNDAY}"
PACS_AVAILABILITY_START="${PACS_AVAILABILITY_START-00:00}"
PACS_AVAILABILITY_END="${PACS_AVAILABILITY_END-24:00}"
PACS_THREADS="${PACS_THREADS-1}"
PACS_UTILIZATION_PERCENT="${PACS_UTILIZATION_PERCENT-100}"
# The PACS registered beside the one above (FLIP#2015). The PACS_* values describe the default PACS,
# the one every retrieval uses; PACS_ADDITIONAL is a JSON list of the others, each {"name", "aeTitle",
# "host", "qrPort"} with optional "label" (the name when left out), "supportsExtendedNegotiations"
# (true) and "availability" {"days", "start", "end", "threads", "utilizationPercent"} (all week, all
# day, one thread, 100%). Empty, the default, declares none.
PACS_ADDITIONAL="${PACS_ADDITIONAL-}"

# Same fail-loud contract as the credentials above: a default must never resolve to empty, or the
# interpolated JSON is malformed and XNAT rejects it silently (FLIP#822 / FLIP#862).
: "${XNAT_URL:?}" "${XNAT_AETITLE:?}" "${PACS_HOST:?}" "${PACS_AETITLE:?}" "${PACS_QR_PORT:?}"
: "${PACS_LABEL:?}" "${DQR_MAX_PACS_REQUEST_ATTEMPTS:?}" "${DQR_RETRY_WAIT_SECONDS:?}"
: "${PACS_AVAILABILITY_DAYS:?}" "${PACS_AVAILABILITY_START:?}" "${PACS_AVAILABILITY_END:?}"
: "${PACS_THREADS:?}" "${PACS_UTILIZATION_PERCENT:?}" "${PACS_SUPPORTS_EXTENDED_NEGOTIATIONS:?}"

# Validated here rather than left to jq: --argjson accepts any JSON, so a "yes" or "True" would
# fail inside the filter with a parse error that names neither the variable nor the accepted
# values, and a bare `1` would silently register as the number 1 rather than a boolean.
case "${PACS_SUPPORTS_EXTENDED_NEGOTIATIONS}" in
  true|false) ;;
  *) echo "ERROR: PACS_SUPPORTS_EXTENDED_NEGOTIATIONS must be true or false, got '${PACS_SUPPORTS_EXTENDED_NEGOTIATIONS}'" >&2; exit 1 ;;
esac

# The availability schedule is validated before XNAT is touched: the converge at the end removes
# intervals before it writes, so a value DQR refused part-way would leave days with no window. The
# accepted forms are DQR 3.1.0's: DayOfWeek names in capitals, HH:MM / H:MM / 24:00, and threads and
# utilisation of at least 1 (DQR stores 0 for both if either is 0, and 0% never runs). Commas and
# spaces both separate days.
read -r -a avail_day_list <<< "${PACS_AVAILABILITY_DAYS//,/ }"
if [[ ${#avail_day_list[@]} -eq 0 ]]; then
  echo "ERROR: PACS_AVAILABILITY_DAYS lists no days, got '${PACS_AVAILABILITY_DAYS}'. DQR retrieves only" \
    "inside a scheduled window, so an empty schedule would stop retrieval altogether." >&2
  exit 1
fi
for avail_day in "${avail_day_list[@]}"; do
  case "$avail_day" in
    MONDAY|TUESDAY|WEDNESDAY|THURSDAY|FRIDAY|SATURDAY|SUNDAY) ;;
    *) echo "ERROR: PACS_AVAILABILITY_DAYS must list days as MONDAY ... SUNDAY in capitals, separated by" \
         "commas, got '${avail_day}' in '${PACS_AVAILABILITY_DAYS}'" >&2; exit 1 ;;
  esac
done
for avail_var in PACS_AVAILABILITY_START PACS_AVAILABILITY_END; do
  if ! [[ "${!avail_var}" =~ ^(([01][0-9]|2[0-3]):[0-5][0-9]|[0-9]:[0-5][0-9]|24:00)$ ]]; then
    echo "ERROR: ${avail_var} must be a time of day, HH:MM from 00:00 to 23:59 or 24:00 for the end of" \
      "the day, got '${!avail_var}'" >&2
    exit 1
  fi
done
if ! [[ "${PACS_THREADS}" =~ ^[1-9][0-9]{0,8}$ ]]; then
  echo "ERROR: PACS_THREADS must be a whole number from 1, got '${PACS_THREADS}'" >&2
  exit 1
fi
if ! [[ "${PACS_UTILIZATION_PERCENT}" =~ ^([1-9][0-9]?|100)$ ]]; then
  echo "ERROR: PACS_UTILIZATION_PERCENT must be a whole number from 1 to 100, got '${PACS_UTILIZATION_PERCENT}'" >&2
  exit 1
fi

# A time as DQR stores and returns it: H:MM zero-padded, 24:00 as 00:00 (still the end of the day).
# The converge compares the kit with what DQR returns, so the kit's times get the same form.
dqr_time() {
  case "$1" in
    24:00) printf '00:00' ;;
    ?:??) printf '0%s' "$1" ;;
    *) printf '%s' "$1" ;;
  esac
}
avail_start=$(dqr_time "${PACS_AVAILABILITY_START}")
avail_end=$(dqr_time "${PACS_AVAILABILITY_END}")

# DQR (PacsAvailability.isAvailableAtTime) runs a window whose start is not before its end inverted,
# during the day, so refuse one (FLIP#1465). An end of 24:00, stored as 00:00, is the end of the day.
avail_minutes() { printf '%d' $(( 10#${1%%:*} * 60 + 10#${1##*:} )); }  # HH:MM, already validated
avail_end_minutes=1440
[[ "$avail_end" == "00:00" ]] || avail_end_minutes=$(avail_minutes "$avail_end")
if (( $(avail_minutes "$avail_start") >= avail_end_minutes )); then
  echo "ERROR: PACS_AVAILABILITY_START=${PACS_AVAILABILITY_START} must be before" \
    "PACS_AVAILABILITY_END=${PACS_AVAILABILITY_END}: DQR runs a window that crosses midnight inverted, during the" \
    "day (FLIP#1465). For out-of-hours retrieval use 19:00-24:00, 00:00-07:00 or whole days." >&2
  exit 1
fi

# jq parses the /xapi/dicomscp and /xapi/pacs listings below. It ships in the xnat-web image
# (trust/xnat/xnat/Dockerfile), but fail loudly here rather than let a missing binary degrade into a
# silently-empty lookup that would re-register a PACS that already exists.
command -v jq >/dev/null || { echo "ERROR: jq is required by configure-xnat.sh" >&2; exit 1; }

# XNAT_AETITLE against XNAT's own AE-title rule (DicomSCPManager.AE_TITLE_PATTERN in XNAT 1.10): 1 to
# 16 printable ASCII characters, no backslash, neither starting nor ending with a space. XNAT applies
# it when a receiver is created, but not when one is updated in place, and in-place update is how a
# changed XNAT_AETITLE now reaches an existing receiver (FLIP#1456). So the script applies it itself,
# before XNAT is touched. jq rather than [[ =~ ]]: its ranges are code points whatever the locale.
if ! jq -en --arg ae "${XNAT_AETITLE}" \
    '$ae | test("^[!-~]([ -~]{0,14}[!-~])?$") and (contains("\\") | not)' >/dev/null; then
  echo "ERROR: XNAT_AETITLE must be 1 to 16 printable ASCII characters, with no backslash and no" \
    "leading or trailing space (XNAT's own rule for a DICOM AE title), got '${XNAT_AETITLE}'" >&2
  exit 1
fi

# DQR keeps a PACS label in at most 100 characters (Pacs.label is @Size(max = 100)) and fails a save
# that breaks the limit, part-way through the writes below. jq counts code points whatever the locale.
if ! jq -en --arg label "${PACS_LABEL}" '$label | length <= 100' >/dev/null; then
  echo "ERROR: PACS_LABEL (pacs.label in the Helm chart) must be at most 100 characters, XNAT's limit for a" \
    "PACS label, got '${PACS_LABEL}'" >&2
  exit 1
fi

# PACS_ADDITIONAL, held to the rules the default PACS's values are held to above, before XNAT is
# touched. A PACS is one AE title at one host and port, so two entries may share an AE title. They
# may not share a label, the default's PACS_LABEL included: DQR keeps one registration per label (a
# unique constraint), and a clash would fail the run part-way through the writes below (FLIP#2368).
pacs_additional="${PACS_ADDITIONAL:-[]}"
if ! jq -e 'type == "array"' <<< "$pacs_additional" >/dev/null 2>&1; then
  echo "ERROR: PACS_ADDITIONAL must be a JSON list of PACS, got '${PACS_ADDITIONAL}'" >&2
  exit 1
fi
pacs_problem=$(jq -rn --argjson additional "$pacs_additional" --arg label "${PACS_LABEL}" \
  --arg ae "${PACS_AETITLE}" --arg host "${PACS_HOST}" --arg port "${PACS_QR_PORT}" '
  def whole($min; $max): type == "number" and . == floor and . >= $min and . <= $max;
  def time_of_day: type == "string" and test("^(([01][0-9]|2[0-3]):[0-5][0-9]|[0-9]:[0-5][0-9]|24:00)$");
  def minutes: split(":") | (.[0] | tonumber) * 60 + (.[1] | tonumber);
  def day: "(MONDAY|TUESDAY|WEDNESDAY|THURSDAY|FRIDAY|SATURDAY|SUNDAY)";
  def unknown($allowed): (keys - $allowed)[] | "has an unknown key \(tojson)";
  def window_problems:
    if type != "object" then "must be an object"
    else
      unknown(["days", "start", "end", "threads", "utilizationPercent"]),
      ( select(has("days") and (.days | type != "string" or (test("^[ ,]*\(day)([ ,]+\(day))*[ ,]*$") | not)))
        | "days must list days as MONDAY ... SUNDAY in capitals, separated by commas" ),
      ( ("start", "end") as $key | select(has($key) and (.[$key] | time_of_day | not))
        | "\($key) must be a time of day, HH:MM from 00:00 to 23:59 or 24:00 for the end of the day" ),
      ( {start: "00:00", end: "24:00"} + . | select((.start | time_of_day) and (.end | time_of_day))
        | select((.start | minutes) >= (.end | minutes))
        | "start must be before end: DQR runs a window that crosses midnight inverted (FLIP#1465)" ),
      ( select(has("threads") and (.threads | whole(1; 999999999) | not)) | "threads must be a whole number from 1" ),
      ( select(has("utilizationPercent") and (.utilizationPercent | whole(1; 100) | not))
        | "utilizationPercent must be a whole number from 1 to 100" )
    end;
  def entry_problems:
    unknown(["name", "aeTitle", "host", "qrPort", "label", "supportsExtendedNegotiations", "default", "availability"]),
    ( ("aeTitle", "host") as $key | select(.[$key] | type != "string" or . == "")
      | "needs \($key), a non-empty string" ),
    ( select(.qrPort | whole(1; 65535) | not) | "needs qrPort, a whole number from 1 to 65535" ),
    ( select(has("label") and (.label | type != "string" or . == "")) | "has a label that is not a non-empty string" ),
    ( select(.label | type == "string" and length > 100)
      | "has a label longer than 100 characters, the most XNAT keeps in a PACS label" ),
    ( select(has("supportsExtendedNegotiations") and (.supportsExtendedNegotiations | type != "boolean"))
      | "needs supportsExtendedNegotiations to be true or false" ),
    ( select(has("default") and .default != false)
      | "sets default, but there is exactly one default PACS and PACS_HOST / PACS_AETITLE (pacs.host / pacs.aeTitle"
        + " in the Helm chart) describe it. To change the default, exchange the two sets of values" ),
    ( select(has("availability")) | .availability | "has an availability whose " + window_problems );
  def problems:
    ( $additional | to_entries[] | "entry \(.key + 1)" as $nth | .value
      | if type != "object" then "\($nth) is not an object"
        elif (.name | type != "string" or (test("^[A-Za-z0-9][A-Za-z0-9_.-]{0,31}$") | not)) then
          "\($nth) needs a name: 1 to 32 letters, digits, dots, hyphens or underscores, starting with a letter or digit"
        else "the PACS named \(.name) " + entry_problems
        end ),
    ( [$additional[] | objects | .name] | group_by(.)[] | select(length > 1)
      | "the name \(.[0]) is declared \(length) times" ),
    ( [$label] + [$additional[] | objects | .label // .name] | group_by(.)[] | select(length > 1)
      | "the label \(.[0]) is declared \(length) times, counting PACS_LABEL (pacs.label in the Helm chart) and"
        + " the name of an entry without a label: XNAT keeps one PACS per label" ),
    ( [{aeTitle: $ae, host: $host, qrPort: $port}] + [$additional[] | objects]
      | group_by([.aeTitle, .host, (.qrPort | tostring)])[] | select(length > 1)
      | "\(.[0].aeTitle) at \(.[0].host):\(.[0].qrPort) is declared \(length) times" );
  first(problems) // empty')
if [[ -n "$pacs_problem" ]]; then
  echo "ERROR: PACS_ADDITIONAL: ${pacs_problem}." >&2
  exit 1
fi

wait_for_xnat 900

# NOTE: the plugin-readiness wait deliberately does NOT run here. It cannot: the probe is an
# authenticated plugin route, and an uninitialized XNAT redirects every authenticated route to
# /setup, so it can only answer once the site has been initialized below. See FLIP#966 — running
# it here deadlocked every fresh bring-up against a step downstream of itself.

# FLIP configures XNAT as its own administrator, XNAT_ADMIN_USER, and disables XNAT's built-in
# `admin`, as XNAT advises for a production site (FLIP#1569). make-xnat-config.sh seeds `admin` with the
# kit's XNAT_ADMIN_PASSWORD on a new database, so XNAT never runs on its factory password; a trust set
# up before FLIP#1569 holds the same password on `admin`.

# Which account signs in decides the path: FLIP's administrator on every run after the first, else the
# built-in admin (a new database, a trust from before FLIP#1569, or a run that stopped before FLIP's
# administrator was enabled), which then makes FLIP's administrator below.
# (These probes check status codes explicitly — a non-200 here is a signal, not an error, so they use
# xnat_request rather than xnat_curl, with their own deadlines. A timeout reads as status 000 and
# reaches the checks below: the wait above proves XNAT serves the login page, not that an
# authenticated route answers.)
#
# On a first boot XNAT serves that login page before its database initialisation finishes, and until
# then every login gets 401 (FLIP#1384), so the probes are retried a few times. The cap is a count,
# not a deadline: a genuinely wrong password costs one failed login per probe, XNAT locks the account
# after about 20, and a run must fail well short of that. Hence the 1-8 bound below. The Helm
# xnat-init Job sets one attempt: Kubernetes restarts the failed container, which is its retry.
auth_attempts="${XNAT_AUTH_PROBE_ATTEMPTS:-6}"
auth_wait="${XNAT_AUTH_PROBE_WAIT_SECONDS:-20}"
if ! [[ "$auth_attempts" =~ ^[1-8]$ ]]; then
  echo "ERROR: XNAT_AUTH_PROBE_ATTEMPTS must be a whole number from 1 to 8 (each attempt can be a" \
    "failed admin login, and XNAT locks the account after about 20), got '${auth_attempts}'" >&2
  exit 1
fi
# At least a second: a zero wait still spends a failed login per round but gives XNAT no time to
# finish initialising, which is all the retry is for.
if ! [[ "$auth_wait" =~ ^[1-9][0-9]*$ ]]; then
  echo "ERROR: XNAT_AUTH_PROBE_WAIT_SECONDS must be a whole number of seconds from 1, got '${auth_wait}'" >&2
  exit 1
fi
# The kit templates shipped XNAT_ADMIN_PASSWORD=admin until FLIP#1413. An XNAT set up from such a kit
# keeps that password after the kit is minted, so XNAT refuses the kit's for both accounts. Only then,
# once, sign in with the old one (it is public, so trying it gives nothing away) and give that account
# the kit's password.
XNAT_OLD_TEMPLATE_PASSWORD="admin" # pragma: allowlist secret
adopt_kit_admin_password() {
  local account
  [[ "$XNAT_ADMIN_PASSWORD" != "$XNAT_OLD_TEMPLATE_PASSWORD" ]] || return 1
  for account in "$XNAT_ADMIN_USER" "$XNAT_BUILTIN_ADMIN"; do
    xnat_request 5 15 -u "${account}:${XNAT_OLD_TEMPLATE_PASSWORD}" "$XNAT_URL/xapi/siteConfig/initialized"
    [[ "$xnat_status" == "200" ]] || continue
    initialized=$xnat_body
    echo "${account} still has the password the kit template used to ship; setting the kit's" \
      "XNAT_ADMIN_PASSWORD (FLIP#1413)."
    xnat_curl -X PUT "$XNAT_URL/xapi/users/${account}" -u "${account}:${XNAT_OLD_TEMPLATE_PASSWORD}" \
      -H "Content-Type: application/json" -d "$(jq -n --arg p "$XNAT_ADMIN_PASSWORD" '{password: $p}')" >/dev/null
    SIGNED_IN_AS="$account"
    return 0
  done
  return 1
}

for ((attempt = 1; ; attempt++)); do
  xnat_request 5 15 -u "${XNAT_ADMIN_USER}:${XNAT_ADMIN_PASSWORD}" "$XNAT_URL/xapi/siteConfig/initialized"
  flip_status=$xnat_status initialized=$xnat_body
  if [[ "$flip_status" == "200" ]]; then SIGNED_IN_AS="${XNAT_ADMIN_USER}"; break; fi
  xnat_request 5 15 -u "${XNAT_BUILTIN_ADMIN}:${XNAT_ADMIN_PASSWORD}" "$XNAT_URL/xapi/siteConfig/initialized"
  builtin_status=$xnat_status initialized=$xnat_body
  if [[ "$builtin_status" == "200" ]]; then SIGNED_IN_AS="${XNAT_BUILTIN_ADMIN}"; break; fi
  statuses="${XNAT_ADMIN_USER}: HTTP ${flip_status:-000}, ${XNAT_BUILTIN_ADMIN}: HTTP ${builtin_status:-000}"
  if [[ "$attempt" -ge "$auth_attempts" ]]; then
    if [[ "${flip_status} ${builtin_status}" == "401 401" ]] && adopt_kit_admin_password; then break; fi
    echo "ERROR: XNAT accepts XNAT_ADMIN_PASSWORD for neither account (${statuses}) after ${attempt} attempt(s)." >&2
    case " ${flip_status:-000} ${builtin_status:-000} " in
      *" 3"[0-9][0-9]" "*)
        echo "  XNAT redirected the login, which is how it refuses an expired password (an account" \
          "without the non_expiring role, a year after its password was set)." >&2 ;;
      *" 401 "*)
        echo "  Check XNAT_ADMIN_PASSWORD in the kit: it must be ${XNAT_ADMIN_USER}'s password in XNAT. After" \
          "about 20 failed logins XNAT locks an account and rejects even the right password." >&2 ;;
      " 000 000 ")
        echo "  Nothing answered at $XNAT_URL — check that the xnat-web container is running and reachable." >&2 ;;
      *" 5"[0-9][0-9]" "*)
        echo "  XNAT returned a server error — check the xnat-web logs." >&2 ;;
    esac
    exit 1
  fi
  echo "XNAT accepts no admin login yet (${statuses}); it may still be initialising its database." \
    "Retrying in ${auth_wait}s (attempt ${attempt}/${auth_attempts})."
  sleep "$auth_wait"
done
echo "Signed in as ${SIGNED_IN_AS} (site initialized: ${initialized})."

echo "Configuring XNAT instance..."
sleep 10 # Additional wait to ensure XNAT is fully up before proceeding

# Activate XNAT instance. siteUrl must be non-empty on XNAT >= 1.10.0: the Restlet create
# paths (e.g. POST /data/projects) resolve response references through the siteUrl preference
# via URI.create(), which throws an uncaught NPE on null — the entity is created but the
# request returns 500, so imaging-api treats every create as failed. The UI setup wizard
# normally sets this; our headless configure must set it explicitly. Nothing in FLIP consumes
# the rewritten references, so the Docker-internal base URL is the honest default; override
# with XNAT_SITE_URL if an externally reachable URL is ever needed (e.g. for SMTP links).
# Re-issued on converge too: idempotent, and an instance migrated from 1.9.x boots with siteUrl
# empty and re-reports itself uninitialised (every request 302s to /setup) until this lands.
#
# processingUrl is the URL the Container Service hands its jobs as XNAT_HOST (else siteUrl). Set by
# the Compose deploy, whose converter jobs run on the host's network and reach xnat-web through its
# published port (docker-compose-stack.yml, FLIP#2356); elsewhere jobs resolve the siteUrl.
site_config="\"initialized\": true, \"siteUrl\": \"${XNAT_SITE_URL:-$XNAT_URL}\""
if [[ -n "${XNAT_PROCESSING_URL:-}" ]]; then
  echo "Container Service jobs will reach XNAT at ${XNAT_PROCESSING_URL}."
  site_config+=", \"processingUrl\": \"${XNAT_PROCESSING_URL}\""
fi
echo "Activating XNAT instance..."
xnat_curl -X POST "$XNAT_URL/xapi/siteConfig" \
  -u "${SIGNED_IN_AS}:${XNAT_ADMIN_PASSWORD}" \
  -H "Content-Type: application/json" \
  -d "{${site_config}}"

# Make FLIP's administrator, signed in as the built-in admin. It is created disabled and enabled only
# once it holds its roles, so a run that stops part-way leaves an account that cannot sign in, and the
# next run finishes it here. non_expiring: a year after a password is set XNAT redirects every API
# call it signs (passwordExpirationInterval), which would stop this script on every deploy.
if [[ "$SIGNED_IN_AS" == "$XNAT_BUILTIN_ADMIN" ]]; then
  echo "Creating XNAT administrator ${XNAT_ADMIN_USER}..."
  builtin_admin=("-u" "${XNAT_BUILTIN_ADMIN}:${XNAT_ADMIN_PASSWORD}" "-H" "Content-Type: application/json")
  xnat_request 10 120 -X POST "$XNAT_URL/xapi/users" "${builtin_admin[@]}" -d "$(jq -n \
    --arg u "$XNAT_ADMIN_USER" --arg p "$XNAT_ADMIN_PASSWORD" \
    '{username: $u, password: $p, firstName: "FLIP", lastName: "Administrator", email: "xnat@example.com",
      enabled: false, verified: true}')"
  case "$xnat_status" in
    2*) ;;
    409)
      # Finished only if it is the account an earlier run left: disabled, with the placeholder email.
      # imaging-api names a project member's account after their email address, so an account of this
      # name can be a person's, and giving it the kit's password and Administrator would hand them XNAT.
      xnat_curl "$XNAT_URL/xapi/users/${XNAT_ADMIN_USER}" "${builtin_admin[@]}" \
        | jq -e '.enabled == false and .email == "xnat@example.com"' >/dev/null || {
        echo "ERROR: XNAT already has an account named ${XNAT_ADMIN_USER} that this script did not create." \
          "Set XNAT_ADMIN_USER in the kit to a name XNAT does not use." >&2
        exit 1
      }
      xnat_curl -X PUT "$XNAT_URL/xapi/users/${XNAT_ADMIN_USER}" "${builtin_admin[@]}" \
        -d "$(jq -n --arg p "$XNAT_ADMIN_PASSWORD" '{password: $p}')" >/dev/null ;;
    *)
      echo "ERROR: creating ${XNAT_ADMIN_USER} failed (HTTP $xnat_status)" >&2
      printf '%s\n' "$xnat_body" >&2
      exit 1 ;;
  esac
  xnat_curl -X PUT "$XNAT_URL/xapi/users/${XNAT_ADMIN_USER}/roles" "${builtin_admin[@]}" \
    -d '["Administrator", "non_expiring"]' >/dev/null
  xnat_curl "$XNAT_URL/xapi/users/${XNAT_ADMIN_USER}/roles" "${builtin_admin[@]}" \
    | jq -e 'index("Administrator") and index("non_expiring")' >/dev/null \
    || { echo "ERROR: ${XNAT_ADMIN_USER} does not hold the Administrator and non_expiring roles" >&2; exit 1; }
  xnat_curl -X PUT "$XNAT_URL/xapi/users/${XNAT_ADMIN_USER}/enabled/true" "${builtin_admin[@]}" >/dev/null
fi

# From here on FLIP's administrator signs every call. XNAT's built-in admin is disabled, as XNAT advises,
# so the one account a stranger can guess the name of signs nobody in; and the plain-text copy of its
# seed password that prefs-init leaves in XNAT's preferences, readable by any site administrator, is
# cleared. Both on every run: they are cheap, and a site restored from an older backup gets them back.
xnat_curl "$XNAT_URL/xapi/users/${XNAT_BUILTIN_ADMIN}" -u "${XNAT_ADMIN_USER}:${XNAT_ADMIN_PASSWORD}" \
  | jq -e '.enabled == false' >/dev/null || {
  echo "Disabling XNAT's built-in ${XNAT_BUILTIN_ADMIN} account..."
  xnat_curl -X PUT "$XNAT_URL/xapi/users/${XNAT_BUILTIN_ADMIN}/enabled/false" \
    -u "${XNAT_ADMIN_USER}:${XNAT_ADMIN_PASSWORD}" >/dev/null
}
xnat_curl -X PUT "$XNAT_URL/xapi/prefs/props/system/defaultAdminPassword" \
  -u "${XNAT_ADMIN_USER}:${XNAT_ADMIN_PASSWORD}" -H "Content-Type: application/json" -d '""' >/dev/null

# The service account's password is the kit's, set on every run, so a kit change reaches XNAT (it was
# only ever set at creation). Setting the password it already holds changes nothing; a new one also
# clears a lockout that imaging-api, restarted on it first, ran into meanwhile. Here rather than after
# the plugin wait, to keep that window short.
echo "Setting up service account ${XNAT_SERVICE_USER}..."
service_account=$(jq -n --arg u "$XNAT_SERVICE_USER" --arg p "$XNAT_SERVICE_PASSWORD" \
  '{username: $u, password: $p, firstName: "flip Service Account", lastName: "flip Service Account",
    email: "xnat@example.com"}')
xnat_request 10 120 -X POST "$XNAT_URL/xapi/users" -u "${XNAT_ADMIN_USER}:${XNAT_ADMIN_PASSWORD}" \
  -H "Content-Type: application/json" -d "$service_account"
case "$xnat_status" in
  2*) ;;
  409)
    xnat_curl -X PUT "$XNAT_URL/xapi/users/${XNAT_SERVICE_USER}" -u "${XNAT_ADMIN_USER}:${XNAT_ADMIN_PASSWORD}" \
      -H "Content-Type: application/json" -d "$(jq -n --arg p "$XNAT_SERVICE_PASSWORD" '{password: $p}')" >/dev/null ;;
  *)
    echo "ERROR: creating service account failed (HTTP $xnat_status)" >&2
    printf '%s\n' "$xnat_body" >&2
    exit 1 ;;
esac

# Now that the site is initialized, authenticated routes stop redirecting to /setup and the
# plugin-readiness probe can actually answer.
#
# Tomcat serves the login page before plugin routes have registered, so everything below that
# touches a plugin — the DQR settings, the OHIF viewer preferences — would otherwise race into a
# stream of 404s and leave XNAT half-configured. This is the earliest point the wait can succeed,
# and still ahead of every plugin-dependent call. Nothing above touches a plugin route or role.
#
# XNAT_URL is passed explicitly: it is a plain (unexported) variable here and the helper otherwise
# falls back to its own default, so the two could silently probe and configure different hosts.
XNAT_URL="$XNAT_URL" bash wait-for-xnat-plugins.sh

# Add ContainerManager role to admin user
# NOTE This was added when the ContainerManager role was introduced in Container Service 3.7.0 (see
# release notes in https://bitbucket.org/xnatdev/container-service/src/master/CHANGELOG.md) and
# https://wiki.xnat.org/container-service/container-service-administration#ContainerServiceAdministration-EnablingaContainerManager
echo " "
echo "Assigning role 'ContainerManager' to ${XNAT_ADMIN_USER}..."
# On a fresh install XNAT 1.10.2.1 can add the role and still answer 500 (a duplicate-key error
# within the same request, FLIP#1954), so a failed grant is judged by the roles admin holds after it.
if ! xnat_curl -X PUT "$XNAT_URL/xapi/users/${XNAT_ADMIN_USER}/roles/ContainerManager" \
  -u "${XNAT_ADMIN_USER}:${XNAT_ADMIN_PASSWORD}" \
  -H "accept: application/json"; then
  xnat_curl "$XNAT_URL/xapi/users/${XNAT_ADMIN_USER}/roles" -u "${XNAT_ADMIN_USER}:${XNAT_ADMIN_PASSWORD}" \
    | jq -e 'index("ContainerManager")' >/dev/null \
    || { echo "ERROR: ${XNAT_ADMIN_USER} does not hold the ContainerManager role" >&2; exit 1; }
  echo "${XNAT_ADMIN_USER} holds ContainerManager despite the error above; continuing."
fi

# Assign roles to service account (including 'ContainerManager' role)
echo " "
echo "Assigning roles to service account..."
xnat_curl -X PUT "$XNAT_URL/xapi/users/${XNAT_SERVICE_USER}/groups/" \
  -u "${XNAT_ADMIN_USER}:${XNAT_ADMIN_PASSWORD}" \
  -H "Content-Type: application/json" \
  -d '[
    "ALL_DATA_ADMIN"
  ]'

xnat_curl -X PUT "$XNAT_URL/xapi/users/${XNAT_SERVICE_USER}/roles/" \
  -u "${XNAT_ADMIN_USER}:${XNAT_ADMIN_PASSWORD}" \
  -H "Content-Type: application/json" \
  -d '[
    "ContainerManager",
    "DataManager",
    "SiteUser",
    "Administrator",
    "Dqr",
    "non_expiring"
  ]'

# Disable guest account
echo " "
echo "Disabling guest account..."
xnat_curl -X PUT "$XNAT_URL/xapi/users/guest/enabled/false" \
  -u "${XNAT_ADMIN_USER}:${XNAT_ADMIN_PASSWORD}"

# Only site administrators create projects, and every project is private (FLIP#2225). imaging-api
# finds a hub project's XNAT project by its secondary_ID and gives each one a data account, so a
# project another account made could stand in for a hub project's. XNAT's default accessibility,
# protected, also shows every project's name and hub id to every account. The projects already here
# are made private first: with non-private projects off, XNAT refuses any accessibility change. That
# is done as the provisioning account, which is in the all-data administrators group: XNAT asks for
# the right to delete the project, which a site administrator alone does not have (403, XNAT 1.10.2.1).
echo "Restricting project creation to site administrators and making projects private..."
xnat_curl "$XNAT_URL/data/projects?format=json" -u "${XNAT_SERVICE_USER}:${XNAT_SERVICE_PASSWORD}" \
  | jq -r '.ResultSet.Result[].ID' \
  | while read -r project; do
      access=$(xnat_curl "$XNAT_URL/data/projects/${project}/accessibility" \
        -u "${XNAT_SERVICE_USER}:${XNAT_SERVICE_PASSWORD}")
      if [[ "$access" != "private" ]]; then
        echo "Project ${project} was ${access}; making it private."
        xnat_curl -X PUT "$XNAT_URL/data/projects/${project}/accessibility/private" \
          -u "${XNAT_SERVICE_USER}:${XNAT_SERVICE_PASSWORD}" >/dev/null
      fi
    done
# Accounts are made only here (the admin and service users) and by imaging-api, so nobody registers
# themselves, and only site administrators list the site's users (their e-mails and last logins).
xnat_curl -X POST "$XNAT_URL/xapi/siteConfig" \
  -u "${XNAT_ADMIN_USER}:${XNAT_ADMIN_PASSWORD}" \
  -H "Content-Type: application/json" \
  -d '{"uiAllowNonAdminProjectCreation": false, "securityAllowNonPrivateProjects": false,
       "securityNewUserRegistrationDisabled": true, "restrictUserListAccessToAdmins": true}'
# Read each back: the POST's 200 does not say XNAT has a property of that name.
for expected in uiAllowNonAdminProjectCreation=false securityAllowNonPrivateProjects=false \
  securityNewUserRegistrationDisabled=true restrictUserListAccessToAdmins=true; do
  setting="${expected%%=*}"
  value=$(xnat_curl "$XNAT_URL/xapi/siteConfig/${setting}" -u "${XNAT_ADMIN_USER}:${XNAT_ADMIN_PASSWORD}")
  if [[ "$value" != "${expected#*=}" ]]; then
    echo "ERROR: XNAT reports ${setting}=${value} after it was set to ${expected#*=}." >&2
    exit 1
  fi
done

# Configure DQR plugin. allowAllUsersToUseDqr stays FALSE (FLIP#846): PACS query/retrieve is
# restricted to site admins and holders of the DQR plugin's "Dqr" role — the service account is
# granted both above, and it is the only account that legitimately drives imports (via imaging-api).
# With the flag true, ANY XNAT account could pull arbitrary studies from the trust PACS.
echo "Configuring DQR plugin..."
xnat_curl -X POST "$XNAT_URL/xapi/dqr/settings" \
  -u "${XNAT_ADMIN_USER}:${XNAT_ADMIN_PASSWORD}" \
  -H "Content-Type: application/json" \
  -d "$(jq -n --arg ae "${XNAT_AETITLE}" \
        --argjson retry "${DQR_RETRY_WAIT_SECONDS}" --argjson attempts "${DQR_MAX_PACS_REQUEST_ATTEMPTS}" '{
    pacsAvailabilityCheckFrequency: "1 minute",
    dqrWaitToRetryRequestInSeconds: ($retry | tostring),
    assumeSameSessionIfArrivedWithin: "30 minutes",
    allowAllUsersToUseDqr: false,
    dqrCallingAe: $ae,
    notifyAdminOnImport: false,
    allowAllProjectsToUseDqr: true,
    leavePacsAuditTrail: false,
    dqrMaxPacsRequestAttempts: ($attempts | tostring)
  }')"

# Configure site-wide anonymization script
echo "Configuring site-wide anonymization script..."
xnat_curl -X PUT "$XNAT_URL/xapi/anonymize/site" \
  -u "${XNAT_ADMIN_USER}:${XNAT_ADMIN_PASSWORD}" \
  -H "Content-Type: text/plain" \
  --data-binary @anon_script.das

# Enable site-wide anonymization
echo "Enabling site-wide anonymization..."
xnat_curl -X PUT "$XNAT_URL/xapi/anonymize/site/enabled" \
  -u "${XNAT_ADMIN_USER}:${XNAT_ADMIN_PASSWORD}" \
  -H "Content-Type: application/json" \
  -d 'true'

# XNAT names each archived DICOM file from the header as it arrived, before the anonymization
# script runs, and its default template starts with the original Study Instance UID. The file
# names reach the FL client, which unpacks the downloads as they are. Name files from hashes only:
# a plain variable copies the sender's header text into the name unchecked, while a hash is a few
# base-36 characters whatever the header holds, and no easier to reverse than the script's own
# hashUID. XNAT's hash is Java's List.hashCode, 32 bits and linear in each value, so a second hash
# over the SOP Instance UID and a value shared by the whole series collides exactly when the first
# does. Hashing it with the Instance Number instead means two names in a scan collide only when the
# SOP Instance UIDs collide and the Instance Numbers match, as with the template this replaced; a
# collision overwrites a file without a warning. Duplicates are still detected by SOP Instance UID,
# which the script hashes the same way every time, so a re-sent study merges.
echo "Setting the archive's DICOM file names..."
xnat_curl -X POST "$XNAT_URL/xapi/siteConfig" \
  -u "${XNAT_ADMIN_USER}:${XNAT_ADMIN_PASSWORD}" \
  -H "Content-Type: application/json" \
  -d '{"dicomFileNameTemplate": "${HashInstanceNumberWithSOPInstanceUID}-${HashSOPClassUIDWithSOPInstanceUID}", "useSopInstanceUidToUniquelyIdentifyDicom": true}'

# The DICOM SCP receiver is converged onto the kit, not re-created (FLIP#1456): this runs on every
# redeploy and `helm upgrade`, and a delete-then-POST left no receiver for the C-STORE return leg of a
# retrieval in flight. FLIP's receiver is kept (the one at XNAT_AETITLE:XNAT_PORT, else the oldest), and:
#   - it is PUT only when a field drifted, because XNAT restarts the port's listener on every PUT;
#   - the PUT is not validated as the POST is, so the AE title is checked at the top of this script, and
#     a receiver is only created by POST (on first boot, after the stock one is deleted);
#   - the other receivers this script owns are deleted first, so the PUT never takes a title and port
#     another receiver holds.
#
# Which receivers this script owns is a property of the receiver itself, not of the port it binds or the
# title it carries: every receiver FLIP creates is stamped with identifier "dqrObjectIdentifier" by the
# POST below, and XNAT's stock receiver — created by the webapp on first boot, always called "XNAT" — is
# the other one it reclaims. `GET /xapi/dicomscp` returns `identifier` per receiver, so both markers are
# readable from the listing.
#
# Matching instead on "our port or our AE title" left an orphan whenever both moved in one change:
# an existing FLIPXNAT:8104 under new config XNAT_AETITLE=FLIPXNAT2 XNAT_PORT=11112 matched neither,
# so the old receiver stayed enabled and bound (FLIP#993).
#
# A receiver an operator registered for some other local DICOM source carries neither marker and is
# left alone — it would otherwise be deleted on every redeploy and `helm upgrade`, with the deletion
# visible only in a Job pod log that is discarded on success.
#
# Both markers are literals in the filters, so nothing operator-supplied is spliced into jq.
response=$(xnat_curl -u "$XNAT_ADMIN_USER:$XNAT_ADMIN_PASSWORD" "$XNAT_URL/xapi/dicomscp")

if [[ -z "$response" || "$response" == "[]" ]]; then
    echo "No SCP receivers found."
    response='[]'
else
    # Pre-flight: a receiver carrying neither ownership marker, already bound to the port this
    # deployment is about to register, is refused before anything is written, as the PACS-side guard
    # further down refuses ahead of its deletes. XNAT itself would accept a second AE title on the
    # port; this refusal is also what keeps the unvalidated PUT below off a port another receiver holds.
    squatters=$(printf '%s' "$response" \
      | jq -r --argjson port "${XNAT_PORT}" \
              '.[] | select(.port == $port)
                   | select(.identifier != "dqrObjectIdentifier" and .aeTitle != "XNAT")
                   | "\(.aeTitle):\(.port) (id \(.id))"')
    if [[ -n "$squatters" ]]; then
        echo "ERROR: another DICOM SCP receiver already holds port ${XNAT_PORT}, and it carries" >&2
        echo "       neither FLIP ownership marker (identifier 'dqrObjectIdentifier', AE title" >&2
        echo "       'XNAT'). Refusing to configure this deployment's receiver on a port it would" >&2
        echo "       share with a receiver it does not own. Free the port or remove the receiver in" >&2
        echo "       XNAT's admin UI, or point this deployment at another port via XNAT_PORT. Found:" >&2
        printf '         %s\n' "$squatters" >&2
        exit 1
    fi
fi

# The kit's receiver. dqrObjectIdentifier (the default identifier is not it) is what routes an arriving
# study to the project DQR requested it for, and it is also what marks the receiver as FLIP-owned. The
# body never carries an id: the PUT merges every property of the body into the stored receiver, an id
# included.
scp_payload=$(jq -n --arg ae "${XNAT_AETITLE}" --argjson port "${XNAT_PORT}" --arg senders "${PACS_STORE_SENDERS}" '
  ($senders | split(",") | map(gsub("^\\s+|\\s+$"; "")) | map(select(length > 0)) | unique) as $whitelist | {
    aeTitle: $ae,
    port: $port,
    enabled: true,
    customProcessing: true,
    directArchive: true,
    identifier: "dqrObjectIdentifier",
    anonymizationEnabled: true,
    whitelistEnabled: ($whitelist | length > 0),
    whitelist: $whitelist,
    routingExpressionsEnabled: false,
    projectRoutingExpression: "",
    subjectRoutingExpression: "",
    sessionRoutingExpression: ""
  }')

# Drift is any field of the payload that differs. A routing expression XNAT returns as null is the
# empty one the kit sends, or a receiver made another way would drift on every run. XNAT keeps the
# whitelist as a set, so its order is not the kit's: both sides are compared sorted (scp_norm).
# shellcheck disable=SC2016 # jq's variables, not the shell's
scp_jq_defs="$XNAT_JQ_DRIFT"'
def owned: .identifier == "dqrObjectIdentifier" or .aeTitle == "XNAT";
def scp_norm: .whitelist |= ((. // []) | unique);
'

scp_keep=$(printf '%s' "$response" | jq -c --arg ae "${XNAT_AETITLE}" --argjson port "${XNAT_PORT}" \
  'map(select(.identifier == "dqrObjectIdentifier")) | sort_by(.id)
   | (map(select(.aeTitle == $ae and .port == $port)) + .) | .[0] // empty')
scp_keep_id=""
if [[ -n "$scp_keep" ]]; then
    scp_keep_id=$(printf '%s' "$scp_keep" | jq -r '.id')
    require_numeric_id "XNAT listed the DICOM SCP receiver" "$scp_keep_id"
fi

stale_ids=$(printf '%s' "$response" | jq -r --argjson keep "${scp_keep_id:-null}" "$scp_jq_defs"'
  .[] | select(owned and .id != $keep) | "\(.id):\(.aeTitle):\(.port)"')

scp_written=false
while IFS=: read -r scp_receiver_id scp_receiver_ae scp_receiver_port; do
    [[ -n "$scp_receiver_id" ]] || continue
    require_numeric_id "XNAT listed a DICOM SCP receiver" "$scp_receiver_id"
    echo "Removing SCP receiver '${scp_receiver_ae}:${scp_receiver_port}' (id ${scp_receiver_id})..."
    xnat_curl -u "$XNAT_ADMIN_USER:$XNAT_ADMIN_PASSWORD" \
        -X DELETE "$XNAT_URL/xapi/dicomscp/$scp_receiver_id" >/dev/null
    scp_written=true
done <<< "$stale_ids"

if [[ -z "$scp_keep_id" ]]; then
    echo "Creating SCP receiver '${XNAT_AETITLE}' on port ${XNAT_PORT}..."
    xnat_curl -X POST "$XNAT_URL/xapi/dicomscp" \
      -u "${XNAT_ADMIN_USER}:${XNAT_ADMIN_PASSWORD}" \
      -H "Content-Type: application/json" \
      -d "$scp_payload"
    scp_written=true
else
    scp_drift=$(jq -cn --argjson entry "$scp_keep" --argjson desired "$scp_payload" \
      "$scp_jq_defs"'drift($entry | scp_norm; $desired)')
    if [[ "$scp_drift" == "[]" ]]; then
        echo "SCP receiver '${XNAT_AETITLE}:${XNAT_PORT}' (id ${scp_keep_id}) already matches the kit" \
             "— leaving as-is."
    else
        echo "SCP receiver id ${scp_keep_id} drifted on $(printf '%s' "$scp_drift" | jq -r 'join(", ")')," \
             "updating it in place to '${XNAT_AETITLE}:${XNAT_PORT}'..."
        xnat_curl -X PUT "$XNAT_URL/xapi/dicomscp/${scp_keep_id}" \
          -u "${XNAT_ADMIN_USER}:${XNAT_ADMIN_PASSWORD}" \
          -H "Content-Type: application/json" \
          -d "$scp_payload" >/dev/null
        scp_written=true
    fi
fi

# After any write, read the receivers back and fail unless exactly one that this script owns is left,
# at the kit's values, under the id it was kept with. A 200 that persisted nothing is how FLIP#822
# stayed hidden on the PACS side, and the PUT runs none of XNAT's own checks to catch a body it
# misapplied. With nothing written, the listing above already is the read-back.
if [[ "$scp_written" == true ]]; then
    scp_after=$(xnat_curl -u "$XNAT_ADMIN_USER:$XNAT_ADMIN_PASSWORD" "$XNAT_URL/xapi/dicomscp")
    scp_problem=$(printf '%s' "${scp_after:-[]}" \
      | jq -r --argjson desired "$scp_payload" --argjson keep "${scp_keep_id:-null}" "$scp_jq_defs"'
          map(select(owned)) as $ours
          | if ($ours | length) != 1 then "\($ours | length) receivers this script owns are left, not one"
            elif $keep != null and $ours[0].id != $keep then "its id changed from \($keep) to \($ours[0].id)"
            else drift($ours[0] | scp_norm; $desired) | select(length > 0) | "it still differs on \(join(", "))"
            end')
    if [[ -n "$scp_problem" ]]; then
        echo "ERROR: the DICOM SCP receiver did not converge on '${XNAT_AETITLE}:${XNAT_PORT}': ${scp_problem}" >&2
        exit 1
    fi
    echo "SCP receiver '${XNAT_AETITLE}:${XNAT_PORT}' is configured."
fi
if [[ "$(printf '%s' "$scp_payload" | jq '.whitelistEnabled')" == true ]]; then
    echo "SCP receiver accepts C-STORE only from: $(printf '%s' "$scp_payload" | jq -r '.whitelist | join(", ")')."
else
    echo "SCP receiver accepts C-STORE from any sender that reaches port ${XNAT_PORT} (PACS_STORE_SENDERS unset)."
fi

# Configure OHIF viewer
echo "Configuring OHIF viewer..."
xnat_curl -X POST "$XNAT_URL/xapi/siteConfig" \
  -u "${XNAT_ADMIN_USER}:${XNAT_ADMIN_PASSWORD}" \
  -H "Content-Type: application/json" \
  -d '{"addOhifViewLinkToProjectListingDefaults": true }'

# Register the declared PACS: the default one (PACS_*) and those in PACS_ADDITIONAL.
#
# queryRetrievePort is the port XNAT dials the PACS on and must be the port that is actually
# reachable from the XNAT container: the mock Orthanc's fixed container port 4242 over the container
# network, or the trust PACS's real query/retrieve port. The retired ${PACS_DICOM_PORT} variable
# meant the *host-published* port, which is not the same thing, so a kit setting it silently broke
# registration (FLIP#822 / FLIP#862) — hence PACS_QR_PORT is guarded non-empty above and documented
# as the reachable port.
#
# This script owns the registration list: every declared PACS is created or updated in place, the
# default one alone is flagged defaultQueryRetrievePacs, and any *other* registration is removed. Two
# things make that the right behaviour rather than merely tidy. A duplicate surfaces as an unspecific
# 500 (DB unique-constraint violation) if we re-POST, and — more importantly — imaging-api retrieves
# from the one PACS flagged default, so a leftover entry claiming the same default leaves that choice
# ambiguous. Changing PACS_AETITLE would otherwise strand the old entry exactly as a changed
# XNAT_AETITLE used to strand the old SCP receiver.
#
# Updating in place rather than delete-and-recreate keeps the PACS id stable, and means a kit change
# actually takes effect. A registration belongs to the declared PACS with its AE title, host and
# port; failing that, to the one with its AE title when no other declared PACS shares that title, so
# a changed host or port is an update of the same registration. Moving the default from one declared
# PACS to another therefore rewrites two flags and deletes nothing.
# Built with jq rather than string interpolation. Splicing operator-supplied values straight into
# JSON is an injection point: a PACS_HOST of `x", "defaultQueryRetrievePacs": false, "z": "y`
# produces *valid* JSON whose duplicate key wins, silently disabling the flag on the registration
# this script exists to make authoritative; a label containing a quote produces malformed JSON that
# XNAT rejects with an opaque 400 mid-run. --arg/--argjson keep them data. --argjson also parses the
# numeric fields, so a non-numeric port fails here naming the variable, rather than as an
# unexplained 400 (FLIP#993).
#
# Every declared PACS, the default first, each with the availability window the converge below gives
# it, its times as DQR stores them.
pacs_declared=$(jq -cn \
  --arg ae "${PACS_AETITLE}" \
  --arg host "${PACS_HOST}" \
  --arg label "${PACS_LABEL}" \
  --argjson port "${PACS_QR_PORT}" \
  --argjson ext "${PACS_SUPPORTS_EXTENDED_NEGOTIATIONS}" \
  --arg start "$avail_start" --arg end "$avail_end" \
  --argjson threads "${PACS_THREADS}" --argjson util "${PACS_UTILIZATION_PERCENT}" \
  --argjson additional "$pacs_additional" '
  def dqr_time: if . == "24:00" then "00:00" elif test("^[0-9]:") then "0" + . else . end;
  [{aeTitle: $ae, host: $host, queryRetrievePort: $port, label: $label, supportsExtendedNegotiations: $ext,
    default: true, days: $ARGS.positional, start: $start, end: $end, threads: $threads, utilizationPercent: $util}]
  + [$additional[] | (.availability // {}) as $window | {
      aeTitle, host, queryRetrievePort: .qrPort, label: (.label // .name),
      supportsExtendedNegotiations: (.supportsExtendedNegotiations != false), default: false,
      days: [$window.days // "MONDAY,TUESDAY,WEDNESDAY,THURSDAY,FRIDAY,SATURDAY,SUNDAY" | scan("[A-Z]+")],
      start: ($window.start // "00:00" | dqr_time), end: ($window.end // "24:00" | dqr_time),
      threads: ($window.threads // 1), utilizationPercent: ($window.utilizationPercent // 100)}]' \
  --args "${avail_day_list[@]}")

# shellcheck disable=SC2016 # jq's variables, not the shell's
pacs_jq_defs='
def identity: [.aeTitle, .host, .queryRetrievePort];
def payload: {
  aeTitle,
  defaultQueryRetrievePacs: .default,
  defaultStoragePacs: .default,
  host,
  label,
  ormStrategySpringBeanId: "dicomOrmStrategy",
  queryRetrievePort,
  queryable: true,
  storable: true,
  supportsExtendedNegotiations
};
# "<label> (id <id>)", the label cut short when the whole would pass the 100 characters DQR keeps.
def temporary_label: " (id \(.id))" as $suffix | .label[:100 - ($suffix | length)] + $suffix;
'

pacs_payload() {  # pacs_payload <index into pacs_declared>
  jq -c --argjson i "$1" "$pacs_jq_defs"'.[$i] | payload' <<< "$pacs_declared"
}

# A relabel's body: the registration's fields as XNAT lists them, under its temporary label. Its
# address and default flag stay as they are, so a run that stops after a relabel leaves retrieval as
# it was. DQR's PUT sets only the fields a body carries (Pacs.copySettings skips nulls).
pacs_relabel_payload() {  # pacs_relabel_payload <registration id>
  jq -c --argjson id "$1" "$pacs_jq_defs"'
    first(.[] | select(.id == $id))
    | {aeTitle, defaultQueryRetrievePacs, defaultStoragePacs, host, ormStrategySpringBeanId, queryRetrievePort,
       queryable, storable, supportsExtendedNegotiations, label: temporary_label}' <<< "$existing_pacs"
}

# What to do to each registration, as tab-separated lines: action, registration id ("-" for a
# creation, since `read` collapses an empty field), index into pacs_declared ("-" for a relabel or a
# removal), AE title, host:port and the drifted fields (a relabel's temporary label). Relabels come
# first, then the default PACS, then the others, and removals last. DQR takes the default flags from
# every other registration itself when it saves a new default, and a relabel leaves the flag where it
# is, so nothing takes the default away before the new one holds it: a run that stops part-way
# leaves XNAT the default PACS it had or the new one. Every query imaging-api makes relies on it.
#
# DQR also keeps one registration per label and one per AE title, host and port (unique constraints,
# FLIP#2368), and the validation above refuses either declared twice. A declared AE title, host and
# port belongs to the registration that already holds it (the match below), so no write takes one
# from another registration, and a registration that is removed holds none. A label can move, though:
# to the other registration when the default is changed by exchanging AE titles, hosts and ports but
# not labels, or from a registration being removed to a declared PACS. Each registration's turn is its
# declared PACS's place in the list, or after them all when it is removed. One holding the label of a
# PACS written before its turn is first relabelled with its temporary label, and in its turn takes its
# own label or is removed.
#
# Drift is judged over every kit-managed field, not just host+port: label and
# supportsExtendedNegotiations come from the kit too, and the k8s init job re-runs this script on
# every helm upgrade against persistent XNAT data — a narrower comparison logs "leaving as-is"
# and keeps the old flag forever, exactly the silently-ignored kit change the in-place update
# exists to prevent. Comparison against the desired payload rather than the env vars keeps type
# handling in jq (port and the flag are JSON number/boolean in both documents, not strings).
# The two DQR flags are compared too: imaging-api's queries need the default one, and a PACS
# registered by hand (the admin UI's "Default Q/R AE" starts at No) is adopted without it.
pacs_plan() {  # pacs_plan <listing JSON from GET /xapi/pacs>
  jq -rn --argjson existing "$1" --argjson declared "$pacs_declared" "$pacs_jq_defs"'
    [$declared[] as $d | first($existing[] | select(identity == ($d | identity)) | .id) // null] as $exact
    | [ range(0; $declared | length) as $i | $declared[$i].aeTitle as $ae
        | $exact[$i]
          // if ([$declared[] | select(.aeTitle == $ae)] | length) == 1 then
               first($existing[] | select(.aeTitle == $ae and (.id as $id | any($exact[]; . == $id) | not)) | .id)
               // null
             else null end ] as $ids
    | ( $existing[] | . as $entry
        | (first(range(0; $ids | length) | select($ids[.] == $entry.id)) // ($ids | length)) as $turn
        | select(any($declared[:$turn][]; .label == $entry.label))
        | ["relabel", .id, "-", (.aeTitle | tostring), "\(.host):\(.queryRetrievePort)", temporary_label] ),
      ( range(0; $declared | length) as $i | $declared[$i] as $d
        | ["\($d.host):\($d.queryRetrievePort)"] as $place
        | if $ids[$i] == null then ["create", "-", $i, $d.aeTitle] + $place + [""]
          else
            first($existing[] | select(.id == $ids[$i])) as $entry | ($d | payload) as $want
            | [ ("host", "queryRetrievePort", "label", "supportsExtendedNegotiations",
                 "defaultQueryRetrievePacs", "queryable") | select($entry[.] != $want[.]) ] as $drift
            | [(if $drift == [] then "unchanged" else "update" end), $entry.id, $i, $d.aeTitle] + $place
              + [$drift | join(", ")]
          end ),
      ( $existing[] | select(.id as $id | any($ids[]; . == $id) | not)
        | ["remove", .id, "-", (.aeTitle | tostring), "\(.host):\(.queryRetrievePort)", ""] )
    | @tsv'
}

existing_pacs=$(xnat_curl -u "${XNAT_ADMIN_USER}:${XNAT_ADMIN_PASSWORD}" "$XNAT_URL/xapi/pacs")
pacs_todo=$(pacs_plan "$existing_pacs")

# Removals are logged per entry: they delete configuration an administrator may have added through
# the XNAT UI, and that should be visible in the deploy output rather than silent.
#
# Refuse rather than delete when the configuration is still the shipped default with nothing else
# declared. An operator whose XNAT already carries a hand-registered real PACS, running an unrelated
# upgrade without having set PACS_AETITLE, would otherwise have that registration deleted and
# replaced with the mock — a retrieval outage caused by a deploy that changed nothing else. Deleting
# is right only once the operator has said which PACS are theirs (FLIP#993).
if grep -q $'^remove\t' <<< "$pacs_todo" && [[ "${PACS_AETITLE}" == "ORTHANC" && "${PACS_HOST}" == "orthanc" ]] \
    && jq -e 'length == 1' <<< "$pacs_declared" >/dev/null; then
  echo "ERROR: XNAT has PACS registrations other than the configured one, but PACS_AETITLE and" >&2
  echo "       PACS_HOST are still the mocked-Orthanc defaults. Refusing to delete a registration" >&2
  echo "       this deployment may not own. Set PACS_AETITLE/PACS_HOST to the trust's PACS, declare" >&2
  echo "       the registration in PACS_ADDITIONAL, or remove it in XNAT's admin UI. Found:" >&2
  grep $'^remove\t' <<< "$pacs_todo" | awk -F'\t' '{ printf "         %s at %s (id %s)\n", $4, $5, $2 }' >&2
  exit 1
fi

while IFS=$'\t' read -r pacs_op pacs_id pacs_index pacs_ae pacs_place pacs_drift; do
  [[ -n "$pacs_op" ]] || continue
  [[ "$pacs_op" == "create" ]] || require_numeric_id "XNAT listed a PACS registration" "$pacs_id"
  case "$pacs_op" in
    remove)
      echo "Removing PACS ${pacs_ae} at ${pacs_place} (id ${pacs_id}): this deployment does not declare it."
      xnat_curl -u "${XNAT_ADMIN_USER}:${XNAT_ADMIN_PASSWORD}" \
        -X DELETE "$XNAT_URL/xapi/pacs/${pacs_id}" >/dev/null
      ;;
    relabel)
      echo "PACS ${pacs_ae} at ${pacs_place} (id ${pacs_id}) holds a label that a PACS written before it takes:" \
        "labelling it '${pacs_drift}' until its own update or removal below..."
      pacs_body=$(pacs_relabel_payload "$pacs_id")
      xnat_curl -X PUT "$XNAT_URL/xapi/pacs/${pacs_id}" \
        -u "${XNAT_ADMIN_USER}:${XNAT_ADMIN_PASSWORD}" \
        -H "Content-Type: application/json" \
        -d "$pacs_body"
      ;;
    create)
      echo "Registering PACS '${pacs_ae}' at ${pacs_place}..."
      pacs_body=$(pacs_payload "$pacs_index")
      xnat_curl -X POST "$XNAT_URL/xapi/pacs" \
        -u "${XNAT_ADMIN_USER}:${XNAT_ADMIN_PASSWORD}" \
        -H "Content-Type: application/json" \
        -d "$pacs_body"
      ;;
    update)
      echo "PACS '${pacs_ae}' drifted on ${pacs_drift}, updating to ${pacs_place}..."
      pacs_body=$(pacs_payload "$pacs_index")
      xnat_curl -X PUT "$XNAT_URL/xapi/pacs/${pacs_id}" \
        -u "${XNAT_ADMIN_USER}:${XNAT_ADMIN_PASSWORD}" \
        -H "Content-Type: application/json" \
        -d "$pacs_body"
      ;;
    unchanged)
      echo "PACS '${pacs_ae}' already registered at ${pacs_place} — leaving as-is."
      ;;
  esac
done <<< "$pacs_todo"

# Read the registrations back: each declared PACS must be there with the flags DQR selects on, and
# the availability schedule below is written against the id XNAT gave it.
existing_pacs=$(xnat_curl -u "${XNAT_ADMIN_USER}:${XNAT_ADMIN_PASSWORD}" "$XNAT_URL/xapi/pacs")
pacs_todo=$(pacs_plan "$existing_pacs")
while IFS=$'\t' read -r pacs_op pacs_id pacs_index pacs_ae pacs_place pacs_drift; do
  [[ "$pacs_op" == create || "$pacs_op" == update || "$pacs_op" == unchanged ]] || continue  # one per declared PACS
  if [[ "$pacs_op" == "create" || "$pacs_drift" == *defaultQueryRetrievePacs* || "$pacs_drift" == *queryable* ]]; then
    if [[ "$pacs_index" == 0 ]]; then
      echo "ERROR: PACS '${pacs_ae}' is not registered as the DQR default queryable PACS after configuration" >&2
    else
      echo "ERROR: PACS '${pacs_ae}' at ${pacs_place} is not registered as a queryable PACS that is not DQR's" \
        "default after configuration" >&2
    fi
    exit 1
  fi
done <<< "$pacs_todo"

# Converge a PACS's availability schedule (the retrieval throttle, FLIP#993) onto the kit, which owns
# it: one window per listed day. Removals come first (days no longer listed, extra intervals on a
# listed day), then in-place updates of drifted intervals, then creations, so a run that fails
# part-way leaves less retrieval scheduled, never more. A day that matches is not written, and the
# schedule is read back whenever something was. DQR 3.1.0 behaviour this relies on (DqrPacsApi):
#   - PUT {pacsId}/availability/{id} answers 304 when nothing it copies has changed;
#   - PUT takes the day and pacsId from the body, so both are sent (without pacsId the interval would
#     move to PACS 0);
#   - overlap is judged per day, so a create on a day emptied above cannot collide; POST answers 400
#     on overlap, which xnat_curl turns into a failed run.
# The functions below read the PACS and its window from PACS_ID, avail_url, avail_days_json,
# avail_start, avail_end, avail_threads and avail_util, which the loop at the end sets per PACS.

# The kit's window for one day, as DQR's PacsAvailability takes it.
availability_payload() {  # availability_payload <day>
  jq -cn --arg day "$1" --arg start "$avail_start" --arg end "$avail_end" \
    --argjson pacs "${PACS_ID}" --argjson threads "${avail_threads}" \
    --argjson util "${avail_util}" '{
      dayOfWeek: $day,
      availabilityStart: $start,
      availabilityEnd: $end,
      threads: $threads,
      utilizationPercent: $util,
      pacsId: $pacs,
      enabled: true
    }'
}

# What to do to each day, as tab-separated lines: action, day, interval id ("-" for a creation, since
# `read` collapses an empty field) and a description for the log, ordered removals, updates,
# creations, unchanged. Drift is judged on the four fields the kit sets. When a listed day has
# several intervals, one matching the kit is kept, otherwise the oldest. The plan walks the week, so
# a day listed twice is scheduled once.
availability_plan() {  # availability_plan <schedule JSON from GET {pacsId}/availability>
  jq -rn --argjson current "$1" --argjson days "$avail_days_json" \
    --arg start "$avail_start" --arg end "$avail_end" \
    --argjson threads "${avail_threads}" --argjson util "${avail_util}" '
    def window: {availabilityStart, availabilityEnd, threads, utilizationPercent};
    def shown: "\(.availabilityStart)-\(if .availabilityEnd == "00:00" then "24:00" else .availabilityEnd end),"
      + " \(.threads) thread(s), \(.utilizationPercent)%";
    {availabilityStart: $start, availabilityEnd: $end, threads: $threads, utilizationPercent: $util} as $want
    | ["MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY"]
    | [ to_entries[]
        | .key as $order | .value as $day
        | (($current[$day] // []) | sort_by(.id)) as $intervals
        | if any($days[]; . == $day) | not then
            $intervals[] | {rank: 0, $order, op: "remove", $day, id, detail: (window | shown)}
          else
            (first($intervals[] | select(window == $want)) // $intervals[0]) as $keep
            | ( $intervals[] | select(.id != $keep.id)
                | {rank: 0, $order, op: "remove-extra", $day, id, detail: (window | shown)} ),
              ( if $keep == null then
                  {rank: 2, $order, op: "create", $day, id: null, detail: ($want | shown)}
                elif ($keep | window) == $want then
                  {rank: 3, $order, op: "unchanged", $day, id: $keep.id, detail: ($want | shown)}
                else
                  {rank: 1, $order, op: "update", $day, id: $keep.id,
                   detail: (([$want | keys_unsorted[] | select($keep[.] != $want[.])] | join(", "))
                     + " (\($keep | window | shown) -> \($want | shown))")}
                end )
          end ]
    | sort_by(.rank, .order, .id)[]
    | [.op, .day, (.id // "-" | tostring), .detail] | @tsv'
}

# The current schedule, shape-checked so an unexpected answer fails naming the call.
availability_schedule() {
  local schedule
  schedule=$(xnat_curl -u "${XNAT_ADMIN_USER}:${XNAT_ADMIN_PASSWORD}" "$avail_url") || return 1
  if ! printf '%s' "$schedule" | jq -e 'type == "object" and all(.[]; type == "array")' >/dev/null 2>&1; then
    echo "ERROR: GET $avail_url did not return DQR's schedule (intervals listed by day), got: ${schedule}" >&2
    return 1
  fi
  printf '%s' "$schedule"
}

converge_availability() {  # converge_availability <AE title> <host:port>
  local avail_current avail_plan avail_wrote avail_op avail_day avail_id avail_detail avail_payload avail_residue
  echo "Converging the availability schedule of PACS '$1' at $2 onto the kit (days ${avail_days}," \
    "${avail_start}-${avail_end/#00:00/24:00}, ${avail_threads} thread(s), ${avail_util}%)..."
  # Two assignments rather than a nested $(...): set -e does not see a failure inside an argument.
  avail_current=$(availability_schedule)
  avail_plan=$(availability_plan "$avail_current")
  if printf '%s\n' "$avail_plan" | grep -qE $'^(update|remove-extra)\t'; then
    echo "  The kit owns this schedule: a change made in XNAT's DQR admin page is replaced below."
  fi
  avail_wrote=false
  while IFS=$'\t' read -r avail_op avail_day avail_id avail_detail; do
    [[ -n "$avail_op" ]] || continue
    [[ "$avail_op" == "create" ]] || require_numeric_id "DQR reported an availability interval for ${avail_day}" "$avail_id"
    case "$avail_op" in
      remove|remove-extra)
        if [[ "$avail_op" == "remove" ]]; then
          echo "  ${avail_day}: removing interval ${avail_id} (${avail_detail}); ${avail_day} is no longer in the kit's days."
        else
          echo "  ${avail_day}: removing extra interval ${avail_id} (${avail_detail}); the kit sets one window per day."
        fi
        xnat_curl -u "${XNAT_ADMIN_USER}:${XNAT_ADMIN_PASSWORD}" -X DELETE "${avail_url}/${avail_id}" >/dev/null
        ;;
      update)
        echo "  ${avail_day}: interval ${avail_id} drifted on ${avail_detail}; updating it in place."
        avail_payload=$(availability_payload "$avail_day")
        xnat_curl --allow-not-modified -X PUT "${avail_url}/${avail_id}" \
          -u "${XNAT_ADMIN_USER}:${XNAT_ADMIN_PASSWORD}" \
          -H "Content-Type: application/json" \
          -d "$avail_payload" >/dev/null
        ;;
      create)
        echo "  ${avail_day}: no interval scheduled; creating ${avail_detail}."
        avail_payload=$(availability_payload "$avail_day")
        xnat_curl -X POST "$avail_url" \
          -u "${XNAT_ADMIN_USER}:${XNAT_ADMIN_PASSWORD}" \
          -H "Content-Type: application/json" \
          -d "$avail_payload" >/dev/null
        ;;
      unchanged)
        echo "  ${avail_day}: already ${avail_detail}; leaving as-is."
        continue
        ;;
      *)
        echo "ERROR: unexpected availability action '${avail_op}' for ${avail_day}" >&2
        exit 1
        ;;
    esac
    avail_wrote=true
  done <<< "$avail_plan"

  # Read back what was written rather than trust each 2xx: XNAT answering 2xx without persisting is
  # how the PACS registration bug stayed hidden (FLIP#822).
  if [[ "$avail_wrote" == true ]]; then
    avail_current=$(availability_schedule)
    avail_residue=$(availability_plan "$avail_current")
    avail_residue=$(printf '%s\n' "$avail_residue" | grep -v $'^unchanged\t' || true)
    if [[ -n "$avail_residue" ]]; then
      echo "ERROR: after configuration DQR's availability schedule for PACS ${PACS_ID} still differs from the kit." \
        "Outstanding (action, day, interval id, detail):" >&2
      printf '%s\n' "$avail_residue" | sed 's/^/         /' >&2
      exit 1
    fi
  fi
  echo "PACS availability schedule matches the kit."
}

while IFS=$'\t' read -r pacs_op PACS_ID pacs_index pacs_ae pacs_place pacs_drift; do
  [[ "$pacs_op" == create || "$pacs_op" == update || "$pacs_op" == unchanged ]] || continue  # one per declared PACS
  require_numeric_id "XNAT listed a PACS registration" "$PACS_ID"
  avail_url="$XNAT_URL/xapi/pacs/${PACS_ID}/availability"
  avail_window=$(jq -r --argjson i "$pacs_index" \
    '.[$i] | [(.days | join(",")), .start, .end, .threads, .utilizationPercent] | @tsv' <<< "$pacs_declared")
  IFS=$'\t' read -r avail_days avail_start avail_end avail_threads avail_util <<< "$avail_window"
  avail_days_json=$(jq -c --argjson i "$pacs_index" '.[$i].days' <<< "$pacs_declared")
  converge_availability "$pacs_ae" "$pacs_place"
done <<< "$pacs_todo"

# Configure FLIP site branding on the login page: a trust-named welcome description and the FLIP
# FLIP logo (baked into the webapp image at /images/flip-logo.png). XNAT is enclave-only and this is a
# mocked site, so the branding tells users which trust's XNAT they are on. TRUST_NAME is passed
# through from the trust kit (trust/xnat/Makefile exports it); XNAT_SITE_DESCRIPTION overrides the
# whole string. The JSON is built with jq so a trust name containing quotes/apostrophes stays valid.
#
# Applied last, after PACS registration and availability: this is cosmetic, and the script is
# fail-loud by design (every xnat_curl rejection aborts), so it must not sit upstream of the
# registration that data ingestion depends on. A rejected branding write still fails the deploy —
# visibly, at the very end, with nothing left undone before it.
echo "Configuring FLIP site branding..."
site_description="${XNAT_SITE_DESCRIPTION:-}"
if [[ -z "$site_description" && -n "${TRUST_NAME:-}" ]]; then
  site_description="Welcome to FLIP's XNAT at ${TRUST_NAME}"
fi
if [[ -n "$site_description" ]]; then
  branding_json=$(jq -n --arg d "$site_description" \
    '{siteDescriptionType: "Text", siteDescriptionText: $d, siteLogoPath: "/images/flip-logo.png"}')
else
  echo "  No TRUST_NAME/XNAT_SITE_DESCRIPTION set — applying FLIP logo only, leaving description as-is."
  branding_json='{"siteLogoPath": "/images/flip-logo.png"}'
fi
xnat_curl -X POST "$XNAT_URL/xapi/siteConfig" \
  -u "${XNAT_ADMIN_USER}:${XNAT_ADMIN_PASSWORD}" \
  -H "Content-Type: application/json" \
  -d "$branding_json"

echo "XNAT configuration complete!"
