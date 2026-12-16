# shellcheck shell=bash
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
# Sourced by the numbered scripts: where the run lives and what its containers are called.
: "${SYNTHEA_WORK:?directory of the run (about 100 GB: synthea.jar, the CSVs and the database)}"
NAME=${SYNTHEA_ETL_NAME:-flip-synthea-etl}          # the Postgres container and its Docker network
IMAGE=${SYNTHEA_ETL_IMAGE:-flip-etl-synthea:latest}  # built from the Dockerfile beside this file
ETL_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
psql_run() { docker exec -i "$NAME" psql -v ON_ERROR_STOP=1 -U postgres -d synthea "$@"; }
etl_run() { docker run --rm --network "$NAME" -e PGHOST="$NAME" -e PGPW="$(cat "$SYNTHEA_WORK/pg.pass")" -v "$ETL_DIR:/etl:ro" "$IMAGE" Rscript "/etl/$1"; }
