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
# Postgres, the CDM 5.4 and Synthea DDL, and the vocabulary. The database is tuned for a bulk load
# that can be thrown away (fsync off): it is a workbench, never a store.
set -euo pipefail
source "$(dirname "$0")/env.sh"
: "${SYNTHEA_VOCAB:?directory of an OHDSI Athena vocabulary export (CONCEPT.csv, VOCABULARY.csv, ...)}"
cd "$SYNTHEA_WORK"
[ -f pg.pass ] || (umask 077; openssl rand -hex 16 > pg.pass)
mkdir -p pgdata
docker network inspect "$NAME" >/dev/null 2>&1 || docker network create "$NAME"
if ! docker container inspect "$NAME" >/dev/null 2>&1; then
  docker run -d --name "$NAME" --network "$NAME" --user "$(id -u):$(id -g)" --shm-size 4g \
    -e POSTGRES_PASSWORD="$(cat pg.pass)" -e POSTGRES_DB=synthea \
    -v "$SYNTHEA_WORK/pgdata:/var/lib/postgresql/data" -v "$SYNTHEA_WORK:/w:ro" -v "$SYNTHEA_VOCAB:/vocab:ro" \
    postgres:16 -c work_mem=2GB -c maintenance_work_mem=4GB -c shared_buffers=8GB \
    -c fsync=off -c synchronous_commit=off -c full_page_writes=off -c max_wal_size=32GB -c max_parallel_workers_per_gather=4
fi
for _ in $(seq 60); do docker exec "$NAME" pg_isready -U postgres -d synthea >/dev/null 2>&1 && break; sleep 2; done
psql_run -c "create schema if not exists cdm; create schema if not exists native;"
etl_run 02_ddl.R
for t in CONCEPT VOCABULARY DOMAIN CONCEPT_CLASS RELATIONSHIP CONCEPT_RELATIONSHIP CONCEPT_SYNONYM CONCEPT_ANCESTOR DRUG_STRENGTH; do
  lt=$(echo $t | tr '[:upper:]' '[:lower:]')
  psql_run -c "copy cdm.$lt from '/vocab/$t.csv' with (format csv, delimiter E'\t', header, quote E'\b')" | sed "s/^/$lt: /"
done
psql_run -c "analyze cdm.concept; analyze cdm.concept_relationship;"
echo "SETUP DONE"
