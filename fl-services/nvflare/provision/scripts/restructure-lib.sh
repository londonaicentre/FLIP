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

# Shared helpers for turning `nvflare provision` output into FLIP's services/ layout.
#
# Sourced by both provision-network.sh (full network) and add-client.sh (single
# incremental client) so the restructure logic lives in one place. This file only
# DEFINES functions — it runs nothing at top level — so the caller stays in control
# of `set -euo pipefail` and argument parsing.
#
# Contract (globals the caller must set before calling restructure_participant):
#   PROD_DIR      absolute/relative path to the `prod_NN` dir nvflare provision wrote
#   SERVICES_DIR  destination services/ dir the kits are restructured into
#   VERBOSE       "true" to emit vlog lines (any other value silences them)
# What a FLIP kit holds that NVFLARE's does not (the authorization policy, a foreground
# start.sh) is written during provisioning itself, by the project file's
# FlipKitBuilder (../flip_kit_builder.py); the callers put that directory on PYTHONPATH.

log() { echo "$*"; }
vlog() { if [[ "${VERBOSE:-false}" == "true" ]]; then echo "   [verbose] $*"; fi }

# Get the first participant name of a given type from the project YAML.
# This avoids hardcoding participant (server, admin) names in the script.
# Selects the first match inside yq instead of piping to `head -n 1`, so it stays
# pipefail-safe: a multi-match YAML can't SIGPIPE yq into a cryptic 141. Emits an
# empty string when no participant of the type exists, so callers guard on `-z`.
get_participant_name_by_type() {
  local project_yaml="$1"
  local participant_type="$2"

  yq -r \
    "[.participants[] | select(.type == \"${participant_type}\")][0].name // \"\"" \
    "$project_yaml"
}

# Like get_participant_name_by_type but returns every matching name (one per
# line), not just the first. Used to restructure all clients regardless of how
# many the project YAML declares — the generator may have expanded it to N (see
# generate-project-yaml.sh).
get_participant_names_by_type() {
  local project_yaml="$1"
  local participant_type="$2"

  yq -r \
    ".participants[] | select(.type == \"${participant_type}\") | .name" \
    "$project_yaml"
}

# Print a project YAML with the two builders that make keys removed, for KEYLESS=1 (FLIP#1851):
# the kits are then complete but hold no key, certificate or root, and no state/cert.json is written.
# SignatureBuilder goes too because it raises without CertBuilder.
keyless_project_yaml() {
  yq 'del(.builders[] | select(.path == "nvflare.lighter.impl.cert.CertBuilder"
        or .path == "nvflare.lighter.impl.signature.SignatureBuilder"))' "$1"
}

# Restructure a single participant's kit from PROD_DIR into SERVICES_DIR.
restructure_participant() {
    local participant_name="$1"
    local participant_name_dest="$2"

    local src_path="${PROD_DIR}/${participant_name}"
    local dest_path="${SERVICES_DIR}/${participant_name_dest}"

    # Fail fast if `nvflare provision` did not produce this participant's kit.
    # Without this, the restructure below would silently mkdir an empty dest and
    # report success, masking a malformed project YAML or a partial provision.
    if [[ ! -d "${src_path}" ]]; then
        echo "Error: provisioned participant directory not found: ${src_path}" >&2
        exit 1
    fi

    echo " - Restructuring ${participant_name}"

    mkdir -p "${dest_path}"

    # Move standard directories
    for dir in startup local transfer; do
        if [[ -d "${src_path}/${dir}" ]]; then
            vlog "Moving '${src_path}/${dir}' to '${dest_path}/'"
            mv "${src_path}/${dir}" "${dest_path}/"
        fi
    done

    # Move readme.txt
    if [[ -f "${src_path}/readme.txt" ]]; then
        vlog "Moving 'readme.txt' to '${dest_path}/'"
        mv "${src_path}/readme.txt" "${dest_path}/"
    fi
}
