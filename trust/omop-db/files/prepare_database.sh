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

# Prepare an OMOP database that FLIP does not run: an empty PostgreSQL database the site already has, such as
# Azure Database for PostgreSQL or Amazon RDS (FLIP#2604). Creates what this image's init scripts create in its
# own database: the omop schema (OMOP CDM 5.4 and the MI-CDM tables) and the data_analyst_reader login
# data-access-api uses. A database that already holds omop.person keeps its tables, so a re-run only
# re-applies the login, its grants and its password.
#
# Run by `prepare-omop` (make -C trust, make -C trust/deploy/helm), which then loads the sample data.
# From the environment:
#   OMOP_DB_HOST OMOP_DB_PORT OMOP_POSTGRES_DB       the database
#   OMOP_POSTGRES_USER OMOP_POSTGRES_PASSWORD        its admin, used by this step alone
#   DATA_ACCESS_POSTGRES_PASSWORD                    the password data_analyst_reader is given
#   PGSSLMODE (default verify-full: the server's certificate is checked against this image's CA bundle)
#   WORK_DIR (optional)  a directory to leave the CA bundle in, for the sample-data loader
set -euo pipefail

: "${OMOP_DB_HOST:?}" "${OMOP_POSTGRES_DB:?}" "${OMOP_POSTGRES_USER:?}" "${OMOP_POSTGRES_PASSWORD:?}"
: "${DATA_ACCESS_POSTGRES_PASSWORD:?}"
CA_BUNDLE=/etc/ssl/certs/omop-ca-bundle.pem
INIT_SQL=/docker-entrypoint-initdb.d

export PGHOST="${OMOP_DB_HOST}" PGPORT="${OMOP_DB_PORT:-5432}" PGDATABASE="${OMOP_POSTGRES_DB}"
export PGUSER="${OMOP_POSTGRES_USER}" PGPASSWORD="${OMOP_POSTGRES_PASSWORD}"
export PGSSLMODE="${PGSSLMODE:-verify-full}" PGCONNECT_TIMEOUT=15
# Named for the verify modes only: libpq also checks a certificate under sslmode=require once it has a CA file.
case "${PGSSLMODE}" in verify-*) export PGSSLROOTCERT="${CA_BUNDLE}" ;; esac
sql() { psql -X -q -v ON_ERROR_STOP=1 "$@"; }

[ -z "${WORK_DIR:-}" ] || cp "${CA_BUNDLE}" "${WORK_DIR}/ca-bundle.pem"

echo "prepare_database: ${PGDATABASE} on ${PGHOST}:${PGPORT} (sslmode ${PGSSLMODE})"
prepared="$(sql -tAc "SELECT to_regclass('omop.person') IS NOT NULL")"
if [ "${prepared}" = t ]; then
  echo "prepare_database: omop.person is there, the schema is left as it is"
else
  # One transaction: the index script is not re-runnable, so a failure must leave nothing behind.
  sql --single-transaction -c "CREATE SCHEMA IF NOT EXISTS omop" \
    -f "${INIT_SQL}/10_ddl.sql" -f "${INIT_SQL}/20_primary_keys.sql" -f "${INIT_SQL}/30_indices.sql"
  echo "prepare_database: created the omop schema"
fi

# The script creates the login once and never changes its password; here the kit's password wins.
sql -v "data_analyst_password=${DATA_ACCESS_POSTGRES_PASSWORD}" -f /flip/omop/create_readonly_users.sql
sql -v "data_analyst_password=${DATA_ACCESS_POSTGRES_PASSWORD}" <<'SQL'
ALTER ROLE data_analyst_reader WITH PASSWORD :'data_analyst_password';
SQL
echo "prepare_database: done"
