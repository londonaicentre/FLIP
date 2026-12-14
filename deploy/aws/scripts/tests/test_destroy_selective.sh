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
#

# Black-box tests for scripts/destroy-selective.sh, the recipe of `make destroy` (FLIP#2372).
#
# Drives the REAL script with stub `aws`, `terraform` and `sleep` on PATH. The stubs record every call, so the tests
# assert which database delete was asked for and whether anything was destroyed after a refusal, with no credentials
# and without reaching AWS. Operators run `make destroy` from their own machines, so this harness also runs on the
# stock macOS bash 3.2 in CI.
#
# Usage:
#     bash deploy/aws/scripts/tests/test_destroy_selective.sh

set -u

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCRIPT="$(cd "${HERE}/.." && pwd)/destroy-selective.sh"

TEST_ROOT="$(mktemp -d)"
trap 'rm -rf "${TEST_ROOT}"' EXIT

PASS=0
FAIL=0

ok() {
    echo "   ✅ $1"
    PASS=$((PASS + 1))
}

no() {
    echo "   ❌ $1"
    shift
    for line in "$@"; do echo "      ${line}"; done
    FAIL=$((FAIL + 1))
}

section() {
    echo ""
    echo "-- $1"
}

# ---------------------------------------------------------------------------
# Stubs. The aws stub answers from STUB_* variables, so each test sets its world.
# ---------------------------------------------------------------------------

BIN="${TEST_ROOT}/bin"
mkdir -p "${BIN}"

cat >"${BIN}/aws" <<'STUB'
#!/usr/bin/env bash
echo "aws $*" >>"${CALLS}"
case "$*" in
    "rds describe-db-instances --query"*)
        echo "${STUB_DB_ID:-}" ;;
    "rds describe-db-instances --db-instance-identifier"*)
        echo "${STUB_PROTECTION:-False}" ;;
    "rds delete-db-instance"*)
        if [ -n "${STUB_DELETE_ERROR:-}" ]; then echo "${STUB_DELETE_ERROR}" >&2; exit 254; fi
        echo "deleting" ;;
    "rds wait db-instance-deleted"*)
        if [ -n "${STUB_WAIT_TIMEOUT:-}" ]; then
            echo "Waiter DBInstanceDeleted failed: Max attempts exceeded" >&2
            exit 255
        fi
        : >"${CALLS}.deleted" ;;
    "rds describe-db-snapshots"*)
        if [ -n "${STUB_SNAPSHOT_MISSING:-}" ]; then echo "DBSnapshotNotFound" >&2; exit 254; fi
        if [ -n "${STUB_CLI_WARNING:-}" ]; then echo "WARNING: this AWS CLI version is deprecated" >&2; fi
        # RDS keeps a deleting instance in `deleting` until its final snapshot is created, so the snapshot is
        # `creating` for as long as the instance exists.
        status="${STUB_SNAPSHOT_STATUS:-available}"
        [ -e "${CALLS}.deleted" ] || status=creating
        case "$*" in
            *"--output text"*) echo "${status}" ;;
            *) echo "\"${status}\"" ;;
        esac ;;
    *)
        echo "unexpected aws call: $*" >&2; exit 99 ;;
esac
STUB

cat >"${BIN}/terraform" <<'STUB'
#!/usr/bin/env bash
echo "terraform $*" >>"${CALLS}"
if [ -n "${STUB_TF_ERROR:-}" ]; then echo "${STUB_TF_ERROR}"; exit 1; fi
echo "Destroy complete! Resources: 0 destroyed."
STUB

cat >"${BIN}/sleep" <<'STUB'
#!/usr/bin/env bash
exit 0
STUB

chmod +x "${BIN}/aws" "${BIN}/terraform" "${BIN}/sleep"

# Runs the script in a clean environment. Arguments are VAR=value pairs for the world; prints nothing, sets
# RC and CALLS (the recorded calls) and OUT (the script's output).
# HUB follows TF_VAR_environment, as the Makefile exports both, unless a test passes its own.
run_script() {
    CALLS="${TEST_ROOT}/calls.$((PASS + FAIL))"
    : >"${CALLS}"
    rm -f "${CALLS}.deleted"
    local hub="" arg
    for arg in "$@"; do
        case "${arg}" in
            TF_VAR_environment=*) [ -n "${hub}" ] || hub="${arg#TF_VAR_environment=}" ;;
            HUB=*) hub="${arg#HUB=}" ;;
        esac
    done
    OUT=$(env -i PATH="${BIN}:/usr/bin:/bin" HOME="${TEST_ROOT}" CALLS="${CALLS}" \
        AWS_REGION=eu-west-2 AWS_PROFILE=test HUB="${hub}" "$@" bash "${SCRIPT}" 2>&1)
    RC=$?
}

delete_call() { grep '^aws rds delete-db-instance' "${CALLS}" || true; }
terraform_calls() { grep -c '^terraform destroy' "${CALLS}" || true; }

# ---------------------------------------------------------------------------

section "production deletes the database with a final snapshot"
run_script TF_VAR_environment=prod STUB_DB_ID=flip-database
if [ "${RC}" -eq 0 ]; then ok "exits 0"; else no "exits 0" "rc=${RC}" "${OUT}"; fi
if delete_call | grep -Eq -- '--final-db-snapshot-identifier flip-database-final-[0-9]{8}-[0-9]{6}( |$)'; then
    ok "asks for a final snapshot named flip-database-final-<UTC time>"
else
    no "asks for a final snapshot named flip-database-final-<UTC time>" "$(delete_call)"
fi
if delete_call | grep -q -- '--skip-final-snapshot'; then
    no "does not skip the final snapshot" "$(delete_call)"
else
    ok "does not skip the final snapshot"
fi
SNAP_ID=$(delete_call | sed -n 's/.*--final-db-snapshot-identifier \([^ ]*\).*/\1/p')
if grep -q -- "^aws rds describe-db-snapshots --db-snapshot-identifier ${SNAP_ID} " "${CALLS}"; then
    ok "checks that the same snapshot is available afterwards"
else
    no "checks that the same snapshot is available afterwards" "$(cat "${CALLS}")"
fi
if [ "$(terraform_calls)" -eq 2 ]; then
    ok "then destroys the rest"
else
    no "then destroys the rest" "$(cat "${CALLS}")"
fi

section "staging deletes the database with no final snapshot, as Terraform does"
run_script TF_VAR_environment=stag STUB_DB_ID=flip-database
if [ "${RC}" -eq 0 ]; then ok "exits 0"; else no "exits 0" "rc=${RC}" "${OUT}"; fi
if delete_call | grep -q -- '--skip-final-snapshot' && ! delete_call | grep -q -- '--final-db-snapshot-identifier'; then
    ok "skips the final snapshot"
else
    no "skips the final snapshot" "$(delete_call)"
fi
if grep -q '^aws rds describe-db-snapshots' "${CALLS}"; then
    no "looks for no snapshot" "$(cat "${CALLS}")"
else
    ok "looks for no snapshot"
fi

section "an environment other than prod or stag is refused before any call"
for env_value in "" production development; do
    if [ -n "${env_value}" ]; then
        run_script TF_VAR_environment="${env_value}" STUB_DB_ID=flip-database
    else
        run_script STUB_DB_ID=flip-database
    fi
    label="TF_VAR_environment='${env_value}'"
    if [ "${RC}" -ne 0 ] && [ ! -s "${CALLS}" ] && printf '%s' "${OUT}" | grep -q 'must be prod or stag'; then
        ok "${label}: refused, nothing called"
    else
        no "${label}: refused, nothing called" "rc=${RC}" "$(cat "${CALLS}")"
    fi
done

section "HUB and TF_VAR_environment must agree"
run_script HUB=prod TF_VAR_environment=stag STUB_DB_ID=flip-database
if [ "${RC}" -ne 0 ] && [ ! -s "${CALLS}" ] && printf '%s' "${OUT}" | grep -q 'disagree'; then
    ok "HUB=prod with TF_VAR_environment=stag: refused, nothing called"
else
    no "HUB=prod with TF_VAR_environment=stag: refused, nothing called" "rc=${RC}" "${OUT}" "$(cat "${CALLS}")"
fi

section "a refused delete stops the script before anything else is destroyed"
run_script TF_VAR_environment=prod STUB_DB_ID=flip-database \
    STUB_DELETE_ERROR="An error occurred (DBSnapshotAlreadyExists) when calling the DeleteDBInstance operation"
if [ "${RC}" -ne 0 ]; then ok "exits non-zero"; else no "exits non-zero" "${OUT}"; fi
if [ "$(terraform_calls)" -eq 0 ]; then
    ok "runs no terraform destroy"
else
    no "runs no terraform destroy" "$(cat "${CALLS}")"
fi
if printf '%s' "${OUT}" | grep -q 'DBSnapshotAlreadyExists'; then
    ok "shows AWS's reason"
else
    no "shows AWS's reason" "${OUT}"
fi

section "a final snapshot that is not available stops the script"
run_script TF_VAR_environment=prod STUB_DB_ID=flip-database STUB_SNAPSHOT_STATUS=creating
if [ "${RC}" -ne 0 ] && [ "$(terraform_calls)" -eq 0 ]; then
    ok "status 'creating': stops, runs no terraform destroy"
else
    no "status 'creating': stops, runs no terraform destroy" "rc=${RC}" "$(cat "${CALLS}")"
fi
run_script TF_VAR_environment=prod STUB_DB_ID=flip-database STUB_SNAPSHOT_MISSING=1
if [ "${RC}" -ne 0 ] && [ "$(terraform_calls)" -eq 0 ]; then
    ok "snapshot missing: stops, runs no terraform destroy"
else
    no "snapshot missing: stops, runs no terraform destroy" "rc=${RC}" "$(cat "${CALLS}")"
fi

run_script TF_VAR_environment=prod STUB_DB_ID=flip-database STUB_WAIT_TIMEOUT=1
if [ "${RC}" -ne 0 ] && [ "$(terraform_calls)" -eq 0 ] && printf '%s' "${OUT}" | grep -q 'creating'; then
    ok "waiter timed out, snapshot still creating: stops, runs no terraform destroy"
else
    no "waiter timed out, snapshot still creating: stops, runs no terraform destroy" "rc=${RC}" "${OUT}"
fi

section "a warning on stderr does not hide an available snapshot"
run_script TF_VAR_environment=prod STUB_DB_ID=flip-database STUB_CLI_WARNING=1
if [ "${RC}" -eq 0 ] && [ "$(terraform_calls)" -eq 2 ]; then
    ok "proceeds to destroy the rest"
else
    no "proceeds to destroy the rest" "rc=${RC}" "${OUT}"
fi

section "deletion protection still stops it"
run_script TF_VAR_environment=prod STUB_DB_ID=flip-database STUB_PROTECTION=True
if [ "${RC}" -ne 0 ] && [ -z "$(delete_call)" ] && [ "$(terraform_calls)" -eq 0 ]; then
    ok "no delete, no terraform destroy"
else
    no "no delete, no terraform destroy" "rc=${RC}" "$(cat "${CALLS}")"
fi

section "no database left: skips the delete and destroys the rest"
run_script TF_VAR_environment=prod STUB_DB_ID=""
if [ "${RC}" -eq 0 ] && [ -z "$(delete_call)" ] && [ "$(terraform_calls)" -eq 2 ]; then
    ok "no delete, both terraform destroys"
else
    no "no delete, both terraform destroys" "rc=${RC}" "$(cat "${CALLS}")"
fi

section "a failed destroy of the database's resources stops it"
run_script TF_VAR_environment=stag STUB_DB_ID="" STUB_TF_ERROR="Error: deleting RDS DB Parameter Group: InvalidDBParameterGroupState"
if [ "${RC}" -ne 0 ] && [ "$(terraform_calls)" -eq 1 ] && ! printf '%s' "${OUT}" | grep -q 'Infrastructure destroyed'; then
    ok "stops after the first terraform destroy, claims no success"
else
    no "stops after the first terraform destroy, claims no success" "rc=${RC}" "${OUT}"
fi

echo ""
echo "${PASS} passed, ${FAIL} failed"
[ "${FAIL}" -eq 0 ]
