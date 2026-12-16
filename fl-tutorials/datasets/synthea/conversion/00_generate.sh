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
# Generate the cohort: Synthea v3.3.0, 25,000 living persons (the dead come on top), full history,
# fixed seeds and reference date. Needs Java 11+ and synthea.jar in SYNTHEA_WORK:
#   https://github.com/synthetichealth/synthea/releases/download/v3.3.0/synthea-with-dependencies.jar
#   sha256 8ba04f7d73abadd5a377e41edf24c5c83935a1cb07c6d982cd5db731ef1cf445
# -e pins the end of the simulation. Without it Synthea simulates up to the moment it starts, so a
# later run sees a few more deaths, generates as many replacements to keep 25,000 alive, and the
# cohort differs (29,036 persons on 15 Dec against the 29,028 published). With the date pinned, two
# runs on the default thread pool agree on every row the export reads.
set -euo pipefail
source "$(dirname "$0")/env.sh"
cd "$SYNTHEA_WORK"
echo "8ba04f7d73abadd5a377e41edf24c5c83935a1cb07c6d982cd5db731ef1cf445  synthea.jar" | sha256sum -c -
exec java -Xmx16g -jar synthea.jar -p 25000 -s 2517 -cs 2517 -r 20261201 -e 20261211 \
  --exporter.csv.export true --exporter.fhir.export false \
  --exporter.hospital.fhir.export false --exporter.practitioner.fhir.export false \
  --exporter.years_of_history 0 \
  --exporter.csv.excluded_files claims.csv,claims_transactions.csv \
  --exporter.baseDirectory ./out25k
