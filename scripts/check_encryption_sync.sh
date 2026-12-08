#!/bin/bash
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
# Verify that the hub-trust payload envelope is the same code in every service that ships it.
#
# flip-api, trust-api, imaging-api and data-access-api each carry utils/encryption.py (the
# AES-256-GCM envelope) and its test suite. A change to the envelope that reaches three copies
# and not the fourth fails closed on every task for that service, or leaves it accepting what the
# others refuse. The copies may differ in one thing only: the package name.
#
# They are copies rather than a shared package for the reason given in
# check_fl_api_validation_sync.sh: four Docker build contexts, four uv projects, four images.
# Where a service reads the key from does differ, and is in its aes_key_source.py, not here.
#
# Paths are relative to the repo root (this script lives in scripts/, so cd up one).
cd "$(dirname "$0")/.." || exit 1

# "<package>:<module>:<test suite>"; the first entry is the reference the others are compared with.
COPIES=(
    "flip_api:flip-api/src/flip_api/utils/encryption.py:flip-api/tests/unit/utils/test_encryption.py"
    "trust_api:trust/trust-api/trust_api/utils/encryption.py:trust/trust-api/tests/utils/test_encryption.py"
    "imaging_api:trust/imaging-api/imaging_api/utils/encryption.py:trust/imaging-api/tests/utils/test_encryption.py"
    "data_access_api:trust/data-access-api/data_access_api/utils/encryption.py:trust/data-access-api/tests/utils/test_encryption.py"
)

# A file with its own package name replaced, so two copies compare equal when nothing else differs.
normalised() {
    sed "s/$1/PACKAGE/g" "$2"
}

status=0

compare() {
    local ref_pkg="$1" ref_file="$2" pkg="$3" file="$4"
    for f in "$ref_file" "$file"; do
        if [ ! -f "$f" ]; then
            echo "ERROR: $f not found"
            status=1
            return
        fi
    done
    if ! diff <(normalised "$ref_pkg" "$ref_file") <(normalised "$pkg" "$file") >/dev/null; then
        echo "ERROR: $file has drifted from $ref_file."
        diff <(normalised "$ref_pkg" "$ref_file") <(normalised "$pkg" "$file") | sed 's/^/    /'
        echo "Resync: sed 's/$ref_pkg/$pkg/g' $ref_file > $file (or the other way round)."
        status=1
    fi
}

IFS=: read -r ref_pkg ref_module ref_tests <<<"${COPIES[0]}"
for copy in "${COPIES[@]:1}"; do
    IFS=: read -r pkg module tests <<<"$copy"
    compare "$ref_pkg" "$ref_module" "$pkg" "$module"
    compare "$ref_pkg" "$ref_tests" "$pkg" "$tests"
done

if [ "$status" -eq 0 ]; then
    echo "The payload envelope and its tests are the same in all ${#COPIES[@]} services."
fi

exit "$status"
