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
# flip-node: the on-node helper for an Azure FLIP trust node (FLIP#1390). Installed by
# cloud-init at /usr/local/sbin/flip-node and driven over `az vm run-command`, so the node
# needs no inbound access. Long steps run as transient systemd units, so Run Command's
# output and time limits never cut them off: read them back with `flip-node logs <unit>`.

set -euo pipefail

NODE_ENV="${FLIP_NODE_ENV:-/etc/flip/node.env}"
FLIP_DIR="${FLIP_DIR:-/opt/flip}"
DISK_CANDIDATES="${FLIP_DISK_CANDIDATES:-/dev/disk/azure/data/by-lun/0 /dev/disk/azure/scsi1/lun0}"
DISK_WAIT_SECONDS="${FLIP_DISK_WAIT_SECONDS:-300}"
FSTAB="${FLIP_FSTAB:-/etc/fstab}"
REPO_DIR="${FLIP_DIR}/FLIP"
FLIP_NODE_BIN="${FLIP_NODE_BIN:-/usr/local/sbin/flip-node}"
IMDS_TOKEN_URL="${FLIP_IMDS_TOKEN_URL:-http://169.254.169.254/metadata/identity/oauth2/token?api-version=2018-02-01&resource=https://storage.azure.com/}"
FETCH_ATTEMPTS="${FLIP_FETCH_ATTEMPTS:-10}"
FETCH_BACKOFF_SECONDS="${FLIP_FETCH_BACKOFF_SECONDS:-30}"
FL_KIT_DIR="${FLIP_FL_KIT_DIR:-${FLIP_DIR}/fl-kit}"

# shellcheck disable=SC1090
source "${NODE_ENV}"

usage() {
    echo "usage: flip-node provision [REF] | reprovision [REF] | status | fetch-kit NAME.tar.gz | selftest nvflare|flower | prepare-omop NAME.tar.gz KIT HUB | join NAME.tar.gz KIT HUB | upgrade KIT HUB [vX.Y.Z] | logs UNIT [LINES] | report nvflare|flower" >&2
    exit 2
}

# Terraform attaches the data disk as its own resource, so it can appear after first boot
# starts. Wait for it; never fall back to the OS disk.
find_data_disk() {
    local waited=0 dev
    while [ "${waited}" -le "${DISK_WAIT_SECONDS}" ]; do
        for dev in ${DISK_CANDIDATES}; do
            if [ -e "${dev}" ]; then
                echo "${dev}"
                return 0
            fi
        done
        sleep 1
        waited=$((waited + 1))
    done
    echo "ERROR: the data disk did not appear within ${DISK_WAIT_SECONDS}s (looked for: ${DISK_CANDIDATES})." >&2
    echo "       Refusing to provision onto the OS disk. Check the disk attachment, then: flip-node reprovision" >&2
    return 1
}

mount_data_disk() {
    local dev
    dev="$(find_data_disk)"
    if ! blkid "${dev}" >/dev/null 2>&1; then
        echo "Formatting blank data disk ${dev}"
        mkfs.ext4 -L flipdata "${dev}"
    fi
    mkdir -p "${FLIP_DIR}"
    if ! grep -q "LABEL=flipdata" "${FSTAB}" 2>/dev/null; then
        echo "LABEL=flipdata ${FLIP_DIR} ext4 defaults,nofail 0 2" >> "${FSTAB}"
    fi
    if ! mountpoint -q "${FLIP_DIR}"; then
        mount "${FLIP_DIR}"
    fi
}

# The rule Terraform applies to flip_ref, enforced on every checkout path (first boot and
# reprovision alike): a full commit or a release tag, never a branch, so the node stays pinned.
check_ref() {
    if ! [[ "${1}" =~ ^([0-9a-f]{40}|v[0-9]+\.[0-9]+\.[0-9]+)$ ]]; then
        echo "ERROR: the ref must be a full commit sha or a vX.Y.Z tag, never a branch (got '${1}')" >&2
        exit 2
    fi
}

# Without a REF the node stays where its last checkout left it (a detached HEAD): FLIP_REF is first
# boot's ref, and returning to it would undo every `reprovision REF=` under a running trust. A clone
# still on its branch (symbolic-ref exits 0) was never pinned, so it takes FLIP_REF. Detached is
# symbolic-ref's exit 1 on a HEAD that resolves; any other answer (a damaged repo, one git refuses to
# open) stops here rather than provision from what is on disk.
checkout() {
    if [ ! -d "${REPO_DIR}/.git" ]; then
        git clone --quiet "${FLIP_REPO_URL}" "${REPO_DIR}"
    fi
    if [ -z "${1:-}" ]; then
        local on_branch=0
        git -C "${REPO_DIR}" symbolic-ref --quiet HEAD >/dev/null || on_branch=$?
        if [ "${on_branch}" -ne 0 ]; then
            if [ "${on_branch}" -ne 1 ] || ! git -C "${REPO_DIR}" rev-parse --verify --quiet HEAD >/dev/null; then
                echo "ERROR: cannot read ${REPO_DIR}'s HEAD; not provisioning from it." >&2
                exit 1
            fi
            return 0
        fi
    fi
    local ref="${1:-${FLIP_REF}}"
    check_ref "${ref}"
    git -C "${REPO_DIR}" fetch --quiet --tags origin
    git -C "${REPO_DIR}" checkout --quiet --detach "${ref}"
}

# cloud-init wrote flip-node once, at first boot; the checkout's copy is the one for its ref.
# Refs before FLIP#1438 ship it under deploy/providers/azure. install removes the old file before
# writing the new one, so a flip-node that is running this keeps reading its own copy.
install_shipped_flip_node() {
    local shipped="${REPO_DIR}/trust/deploy/terraform/azure/vm/templates/flip-node.sh"
    [ -f "${shipped}" ] || shipped="${REPO_DIR}/deploy/providers/azure/vm/templates/flip-node.sh"
    if [ -f "${shipped}" ]; then
        install -m 0755 "${shipped}" "${FLIP_NODE_BIN}"
    fi
}

provision() {
    check_ref "${1:-${FLIP_REF}}"
    mount_data_disk
    checkout "${1:-}"
    install_shipped_flip_node
    ansible-galaxy install -r "${REPO_DIR}/trust/deploy/ansible/requirements.yml"
    ansible-playbook -i localhost, -c local "${REPO_DIR}/trust/deploy/ansible/azure.yml" \
        -e "flip_owner=${FLIP_ADMIN_USER}" -e "fl_backend=${FL_BACKEND}"
    date -u +%Y-%m-%dT%H:%M:%SZ > "${FLIP_DIR}/.provisioned"
    echo "Provisioned at ref $(git -C "${REPO_DIR}" rev-parse HEAD)"
}

# Download a kit from the kit drop with the node's managed identity, refuse any member that
# could land outside the kit dir, extract it owner-only under ${FLIP_DIR}/kits/<name>/ and delete
# the tarball. The identity's read role can take minutes to propagate after an apply, so a
# refusal is retried before giving up.
fetch_kit() {
    local name="$1" token status attempt=1 kits dest tarball
    if ! [[ "${name}" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*\.tar\.gz$ ]]; then
        echo "ERROR: fetch-kit takes a blob name like flip-trust-kit-Trust_3.tar.gz (got '${name}')" >&2
        exit 2
    fi
    if [ -z "${KIT_DROP_URL:-}" ]; then
        echo "ERROR: this node has no kit drop (KIT_DROP_URL is empty in ${NODE_ENV})." >&2
        exit 1
    fi
    kits="${FLIP_DIR}/kits"
    dest="${kits}/${name%.tar.gz}"
    tarball="${kits}/${name}"
    mkdir -p "${kits}"
    chmod 700 "${kits}"
    while :; do
        token="$(curl -fsS --max-time 10 -H Metadata:true "${IMDS_TOKEN_URL}" |
            python3 -c 'import json, sys; print(json.load(sys.stdin)["access_token"])')"
        status="$(curl -sS --max-time 300 -o "${tarball}" -w '%{http_code}' \
            -H "Authorization: Bearer ${token}" -H "x-ms-version: 2021-08-06" \
            "${KIT_DROP_URL}/${name}" || echo 000)"
        [ "${status}" = 200 ] && break
        rm -f "${tarball}"
        if [ "${attempt}" -ge "${FETCH_ATTEMPTS}" ]; then
            echo "ERROR: could not fetch ${name} from the kit drop (HTTP ${status} after ${attempt} attempts)." >&2
            echo "  403: the node's read role may still be propagating (minutes after an apply), or the" >&2
            echo "       storage firewall does not admit the node subnet. 404: the blob was never uploaded," >&2
            echo "       or has expired (deleted within about 48 hours of upload): run make kit-upload again." >&2
            exit 1
        fi
        echo "Kit drop answered HTTP ${status}; retrying (${attempt}/${FETCH_ATTEMPTS})..."
        attempt=$((attempt + 1))
        sleep "${FETCH_BACKOFF_SECONDS}"
    done
    # A kit is plain files and directories. An absolute path or a .. component could write outside
    # the kit dir, and so could a symlink or hard link, which no check of the names can see: refuse
    # the whole kit if any member is one of them.
    if ! python3 -I - "${tarball}" <<'PY'
import sys
import tarfile

with tarfile.open(sys.argv[1]) as kit:
    for member in kit.getmembers():
        if member.name.startswith("/") or ".." in member.name.split("/") or not (member.isfile() or member.isdir()):
            sys.exit(1)
PY
    then
        rm -f "${tarball}"
        echo "ERROR: ${name} has an unsafe member (absolute path, .. or a link); nothing was extracted." >&2
        exit 1
    fi
    rm -rf "${dest}"
    mkdir -p "${dest}"
    chmod 700 "${dest}"
    tar -xzf "${tarball}" -C "${dest}" --no-same-owner
    rm -f "${tarball}"
    echo "Kit ${name} extracted to ${dest}"
}

# The self-test is the acceptance check before a node joins a hub. It brings up a throwaway trust
# whose first-install step empties its XNAT directory, on the same ports and slot as a real one, so
# it refuses on a node that has joined: run_join leaves this marker.
JOINED_MARKER="${FLIP_DIR}/.joined"
refuse_if_joined() {
    if [ -f "${JOINED_MARKER}" ]; then
        echo "ERROR: this node has joined a hub as trust $(cat "${JOINED_MARKER}"); the self-test would" >&2
        echo "       start a second trust beside it. Run the self-test before joining, or on a fresh node." >&2
        exit 1
    fi
}

# The self-test runs on a kit the operator packed and delivered (make selftest-kit), as a real
# trust runs on the kit its hub admin sends: the node carries no provisioning tooling. It stages
# that kit in its own directory, never in ${FL_KIT_DIR}, where a joined trust's kit lives.
run_selftest() {
    local backend="$1"
    refuse_if_joined
    if ! (fetch_kit "selftest-${backend}.tar.gz"); then
        echo "ERROR: no ${backend} self-test kit could be fetched. From the operator's machine:" >&2
        echo "       make -C trust/deploy/terraform/azure/vm selftest-kit FL_BACKEND=${backend}" >&2
        exit 1
    fi
    SELFTEST_SKIP_PROVISION=1 SELFTEST_DEV_KIT_DIR="${FLIP_DIR}/kits/selftest-${backend}/fl-kit" \
        SELFTEST_FL_KIT_DIR="${FLIP_DIR}/selftest/fl-kit" \
        make -C "${REPO_DIR}/trust" selftest-node "FL_BACKEND=${backend}"
}

# Stage an FL kit where the stack reads it, owned for the client that reads it: neither runs as
# root. NVFLARE's client is uid 1000 and writes into its slot's local/; Flower's supernode is
# gid 49999 and must read its private key.
stage_fl_kit() {
    local backend="$1" src="$2"
    rm -rf "${FL_KIT_DIR}/net-1"
    mkdir -p "${FL_KIT_DIR}"
    if [ "${backend}" = nvflare ]; then
        cp -R "${src}/net-1" "${FL_KIT_DIR}/net-1"
        chown -R 1000:1000 "${FL_KIT_DIR}/net-1"
    else
        # The CA certificate and the node's credential, by name: a kit packed before the packager
        # named its files also carries the SuperLink's TLS key in certificates/.
        mkdir -p "${FL_KIT_DIR}/net-1/certificates"
        cp "${src}/net-1/certificates/ca.crt" "${FL_KIT_DIR}/net-1/certificates/ca.crt"
        chmod 0644 "${FL_KIT_DIR}/net-1/certificates/ca.crt"
        cp -R "${src}/net-1/keys" "${FL_KIT_DIR}/net-1/keys"
        local key
        for key in "${FL_KIT_DIR}"/net-1/keys/*; do
            chgrp 49999 "${key}"
            chmod 0640 "${key}"
        done
    fi
}

check_join_args() { # NAME KIT HUB
    if ! [[ "${2:-}" =~ ^[A-Za-z0-9_]+$ ]] || ! [[ "${3:-}" =~ ^(stag|prod)$ ]] ||
        ! [[ "${1:-}" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*\.tar\.gz$ ]]; then
        echo "usage: flip-node join NAME.tar.gz KIT HUB (e.g. join flip-trust-kit-AZ1-20261009.tar.gz AZ1 stag)" >&2
        exit 2
    fi
}

# Fetch a hub-registered kit (package-onprem-trust-kit's tarball, via the kit drop), check it and install
# its kit file. Sets src, backend and kit_file for the caller.
install_trust_kit() {
    local name="$1" kit="$2" hub="$3"
    fetch_kit "${name}"
    src="${FLIP_DIR}/kits/${name%.tar.gz}"
    if [ ! -f "${src}/.env.${kit}.${hub}" ] || [ ! -d "${src}/fl-kit/net-1" ]; then
        echo "ERROR: ${name} has no .env.${kit}.${hub} and fl-kit/; is KIT the code it was packaged for?" >&2
        exit 1
    fi
    backend="$(sed -n 's/^FL_BACKEND=//p' "${src}/.env.${kit}.${hub}" | tail -1)"
    case "${backend}" in
        nvflare | flower) ;;
        *)
            echo "ERROR: .env.${kit}.${hub} names no FL_BACKEND (nvflare or flower)." >&2
            exit 1
            ;;
    esac
    kit_file="${REPO_DIR}/trust/.env.${kit}.${hub}"
    install -m 0600 "${src}/.env.${kit}.${hub}" "${kit_file}"
}

# Test trusts: set up the empty OMOP database the kit names (OMOP_EXTERNAL_HOST), before the join. The tarball
# carries the database admin's login beside the kit file, in omop-admin.env; it is deleted here.
run_prepare_omop() {
    local kit="$2" hub="$3" src backend kit_file
    install_trust_kit "$@"
    trap 'rm -f "'"${src}"'/omop-admin.env"' EXIT
    make -C "${REPO_DIR}/trust" prepare-omop "KIT=${kit}" "HUB=${hub}" "OMOP_ADMIN_ENV_FILE=${src}/omop-admin.env"
}

# The node runs no OMOP database: without one of these lines the stack would start a database container.
refuse_without_omop() { # KIT HUB
    if ! grep -qE '^OMOP_(EXTERNAL_HOST=.|BACKEND=snowflake)' "${REPO_DIR}/trust/.env.$1.$2"; then
        echo "ERROR: .env.$1.$2 sets no OMOP_EXTERNAL_HOST: this node reads its OMOP from a PostgreSQL" >&2
        echo "       the site runs, such as Azure Database for PostgreSQL." >&2
        exit 1
    fi
}

# Bring the trust up through the on-prem verb, whose checklist gates the start.
run_join() {
    local kit="$2" hub="$3" src backend kit_file
    install_trust_kit "$@"
    rm -f "${src}/omop-admin.env" # for prepare-omop alone
    refuse_without_omop "${kit}" "${hub}"
    echo "${kit}" > "${JOINED_MARKER}"
    # The node's own settings go last so they win over the template's (the kit file is make syntax).
    cat >> "${kit_file}" <<NODE

# ── Node-local settings, written by flip-node join ──
NUM_AVAILABLE_GPUS=0
MEMORY_PER_GPU_IN_GIB=0
FL_KIT_DIR=${FL_KIT_DIR}
ORTHANC_STORAGE_DIR=${FLIP_DIR}/data/${kit}/orthanc-storage
BASE_IMAGES_DOWNLOAD_DIR=${FLIP_DIR}/data/images
XNAT_DATA_DIR=${FLIP_DIR}/xnat
NODE
    stage_fl_kit "${backend}" "${src}/fl-kit"
    make -C "${REPO_DIR}" up-onprem-trust "KIT=${kit}" "HUB=${hub}"
}

check_upgrade_args() { # KIT HUB [TAG [xnat-prepared]]
    if [ "$#" -lt 2 ] || [ "$#" -gt 4 ] || ! [[ "$1" =~ ^[A-Za-z0-9_]+$ ]] || ! [[ "$2" =~ ^(stag|prod)$ ]] ||
        { [ -n "${3:-}" ] && ! [[ "$3" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]]; } ||
        { [ "$#" -eq 4 ] && { [ "$4" != xnat-prepared ] || [ -z "$3" ]; }; }; then
        echo "usage: flip-node upgrade KIT HUB [vX.Y.Z [xnat-prepared]] (e.g. upgrade AZ1 stag v0.19.0; no tag: the" >&2
        echo "       release the hub runs; xnat-prepared resumes an upgrade to that tag whose XNAT is backed up)" >&2
        exit 2
    fi
}

# An upgrade moves the trust that join installed, so it needs that trust's marker and kit file.
refuse_unless_installed() { # KIT HUB
    local joined=""
    if [ -f "${JOINED_MARKER}" ]; then joined="$(cat "${JOINED_MARKER}")"; fi
    if [ -z "${joined}" ]; then
        echo "ERROR: this node has not joined a hub, so it has no trust to upgrade: make join installs one." >&2
        exit 1
    fi
    if [ "${joined}" != "$1" ]; then
        echo "ERROR: this node joined as trust ${joined}, not $1: pass KIT=${joined}." >&2
        exit 1
    fi
    if [ ! -f "${REPO_DIR}/trust/.env.$1.$2" ]; then
        echo "ERROR: trust $1 has no kit file for HUB=$2 (${REPO_DIR}/trust/.env.$1.$2): pass the HUB it joined." >&2
        exit 1
    fi
    refuse_without_omop "$1" "$2"
}

site_upgrade() {
    uv run --no-config "${REPO_DIR}/trust/deploy/scripts/site_upgrade.py" "$@"
}

# Move the installed trust to a release, data kept: the on-prem upgrade verb, never up-onprem-trust,
# the first install. The compose files and the verb itself come from the checkout, so it moves to
# the release first. Before it moves, the current checkout's resolver names the release the hub runs
# (when no tag is given) and its planner checks the target, so a downgrade or an unpublished release
# is refused while the checkout still matches the running trust. The move is a fetch and checkout,
# not provision: the Ansible play sets up the host, which a Compose upgrade does not need, and it
# resets the owner of the net-N images dirs for first boot's FL_BACKEND, not the joined kit's.
# The release's own flip-node replaces this one only once the upgrade has finished: until then the
# retry the error asks for runs this flip-node, which has the verb, whatever the release ships.
# xnat-prepared resumes an upgrade that stopped once XNAT was backed up and stopped (migrate-trust-layout
# says so): the checkout is already at the tag, and the backup cannot be taken again with XNAT down.
run_upgrade() {
    local kit="$1" hub="$2" target="${3:-}" prepared="${4:-}" kit_file
    kit_file="${REPO_DIR}/trust/.env.${kit}.${hub}"
    refuse_unless_installed "${kit}" "${hub}"
    if [ -n "${prepared}" ]; then
        if [ "$(git -C "${REPO_DIR}" rev-parse HEAD)" != "$(git -C "${REPO_DIR}" rev-parse "${target}^{commit}")" ]; then
            echo "ERROR: XNAT_PREPARED=1 resumes an upgrade that stopped at ${target}, but the checkout is not at" >&2
            echo "       ${target}; nothing changed. Run make upgrade TAG=${target} without it." >&2
            exit 1
        fi
        make -C "${REPO_DIR}" upgrade-onprem-trust "KIT=${kit}" "HUB=${hub}" "TAG=${target}" YES=1 XNAT_PREPARED=1 ||
            { upgrade_stopped "${kit}" "${hub}" "${target}"; exit 1; }
        install_shipped_flip_node
        return
    fi
    git -C "${REPO_DIR}" fetch --quiet --tags origin
    if [ -z "${target}" ]; then
        if ! target="$(site_upgrade resolve --kit-file "${kit_file}")"; then
            echo "ERROR: no release to move to (above); nothing changed. Pass one: make upgrade TAG=vX.Y.Z" >&2
            exit 1
        fi
        if ! [[ "${target}" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
            echo "ERROR: the resolver named '${target}', not a vX.Y.Z release; nothing changed." >&2
            exit 1
        fi
        echo "The hub runs ${target}."
    fi
    echo "Checking ${target} from the checkout the trust runs now (so it is not at ${target} yet):"
    if ! site_upgrade plan --kit-file "${kit_file}" --tag "${target}" --dry-run --allow-checkout-drift; then
        echo "ERROR: ${target} was refused (above); nothing changed." >&2
        exit 1
    fi
    git -C "${REPO_DIR}" checkout --quiet --detach "${target}"
    if ! make -C "${REPO_DIR}" upgrade-onprem-trust "KIT=${kit}" "HUB=${hub}" "TAG=${target}" YES=1; then
        upgrade_stopped "${kit}" "${hub}" "${target}"
        exit 1
    fi
    install_shipped_flip_node
}

upgrade_stopped() { # KIT HUB TAG
    echo "ERROR: the upgrade to $3 stopped (above). The checkout stays at $3: fix what it" >&2
    echo "       names, then run the same make upgrade again (KIT=$1 HUB=$2 TAG=$3). If it says XNAT was" >&2
    echo "       backed up and stopped, add XNAT_PREPARED=1." >&2
}

start_unit() {
    local unit="$1"
    shift
    systemd-run --unit="${unit}" --collect --property=TimeoutStartSec=infinity -- "$@"
    echo "Started ${unit}. Follow it with: flip-node logs ${unit}"
}

check_backend() {
    case "${1:-}" in
        nvflare | flower) ;;
        *)
            echo "ERROR: backend must be nvflare or flower (got '${1:-}')" >&2
            exit 2
            ;;
    esac
}

cmd="${1:-}"
if [ -z "${cmd}" ]; then
    usage
fi
shift
case "${cmd}" in
    provision) provision "${1:-}" ;;
    reprovision)
        if [ -n "${1:-}" ]; then check_ref "$1"; fi
        start_unit flip-reprovision "${FLIP_NODE_BIN}" provision "${1:-}"
        ;;
    status)
        cloud-init status --long || true
        if [ -f "${FLIP_DIR}/.provisioned" ]; then echo "provisioned: $(cat "${FLIP_DIR}/.provisioned")"; else echo "provisioned: no"; fi
        systemctl list-units 'flip-*' --all --no-pager || true
        ;;
    fetch-kit) fetch_kit "${1:-}" ;;
    join)
        check_join_args "$@"
        start_unit "flip-join-$2" "${FLIP_NODE_BIN}" run-join "$1" "$2" "$3"
        ;;
    prepare-omop)
        check_join_args "$@"
        start_unit "flip-prepare-omop-$2" "${FLIP_NODE_BIN}" run-prepare-omop "$1" "$2" "$3"
        ;;
    run-prepare-omop)
        check_join_args "$@"
        run_prepare_omop "$1" "$2" "$3"
        ;;
    run-join)
        check_join_args "$@"
        run_join "$1" "$2" "$3"
        ;;
    upgrade)
        check_upgrade_args "$@"
        refuse_unless_installed "$1" "$2"
        start_unit "flip-upgrade-$1" "${FLIP_NODE_BIN}" run-upgrade "$@"
        ;;
    run-upgrade)
        check_upgrade_args "$@"
        run_upgrade "$@"
        ;;
    run-selftest)
        check_backend "${1:-}"
        run_selftest "$1"
        ;;
    selftest)
        check_backend "${1:-}"
        refuse_if_joined
        start_unit "flip-selftest-$1" "${FLIP_NODE_BIN}" run-selftest "$1"
        ;;
    logs)
        if ! [[ "${1:-}" =~ ^[A-Za-z0-9][A-Za-z0-9@._-]*$ ]] || ! [[ "${2:-80}" =~ ^[0-9]{1,5}$ ]]; then
            echo "usage: flip-node logs UNIT [LINES] (e.g. logs flip-selftest-nvflare 80)" >&2
            exit 2
        fi
        journalctl -u "$1" -n "${2:-80}" --no-pager
        ;;
    report)
        check_backend "${1:-}"
        cat "${FLIP_DIR}/selftest/latest-$1.md"
        ;;
    *) usage ;;
esac
