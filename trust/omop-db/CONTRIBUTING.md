<!--
    Copyright (c) 2026 Guy's and St Thomas' NHS Foundation Trust & King's College London
    Licensed under the Apache License, Version 2.0 (the "License");
    you may not use this file except in compliance with the License.
    You may obtain a copy of the License at
        http://www.apache.org/licenses/LICENSE-2.0
    Unless required by applicable law or agreed to in writing, software
    distributed under the License is distributed on an "AS IS" BASIS,
    WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
    See the License for the specific language governing permissions and
    limitations under the License.
-->

# Contributing to omop-db

For general contribution guidelines (coding style, testing, pull requests), see the
[root CONTRIBUTING.md](../../CONTRIBUTING.md).

## Local development

The loaders are a small uv project (`src/omop_db_tools/`); its unit
tests need no database:

```bash
uv sync
make local_test    # ruff + mypy + pytest tests/unit
```

To exercise the loaders against a real database, bring up a development trust
(`make -C trust up-trust KIT=GSTT`): it seeds its own omop-db, and
`make load-omop-vocab` adds the core vocabulary and the constraints. The
[README](README.md) has the rest.

## Connecting a client to a trust's OMOP database

A trust's omop-db is reachable only from inside that trust and from the host, on its loopback port
(`OMOP_DB_PORT` in the kit file: 5434 for the GSTT development kit, 5436 for KCH). The hub's
pgAdmin (`make up-pgadmin`) is on the hub network and cannot reach it. Use `psql` or a desktop client
(pgAdmin, DBeaver) on the host:

```bash
psql -h 127.0.0.1 -p 5434 -U postgres trustomopdb   # user and database: OMOP_POSTGRES_USER / OMOP_POSTGRES_DB
```

If the trust runs on a remote machine, tunnel the port first: `ssh -L 5434:127.0.0.1:5434 <your-server>`.

> Importing CSV data via pgAdmin is possible but not recommended — use the provided scripts instead.

## Developer notes

### Read-only roles

`files/create_readonly_users.sql` (run at image init via
`create_readonly_users.sh`) creates the `omop_readonly_base` role and the
`data_analyst_reader` login that `data-access-api` uses for cohort queries —
its SELECT-only grants are the database half of that API's SQL-injection
defence-in-depth (see
`trust/data-access-api/data_access_api/services/cohort.py`).

It is also the file the Kubernetes trust chart runs, from the copy the image
ships at `/flip/omop/create_readonly_users.sql`, on **every** omop-db pod start
(a PVC that already holds a database skips `/docker-entrypoint-initdb.d`, so
the chart cannot rely on init — FLIP#904). So it has to stay safe to re-run
against a cluster that already holds the roles, and converge an existing
`data_analyst_reader` on the same membership and limits rather than skip it;
`tests/unit/test_create_readonly_users_sql.py` asserts both, and this
service's CI (`test_trust_omop_db.yml`) asserts every published image carries
the file.

Beyond the grants, the file narrows what the role inherits from `PUBLIC`,
which a SELECT-only grant leaves untouched: it sets
`default_transaction_read_only = on` for `data_analyst_reader`, revokes
`TEMPORARY` on the database from `PUBLIC`, and revokes `EXECUTE` from `PUBLIC`
on built-in functions that do more than compute a value (`query_to_xml` and its
relatives, the large-object functions, `set_config`, `pg_sleep*`, the
advisory-lock functions, `pg_notify`, `pg_cancel_backend`,
`pg_terminate_backend`). It also revokes `CONNECT` and `TEMPORARY` from
`PUBLIC` on every other database of the cluster (`postgres`, `template1`, and
any added later), so the reader can log in to the OMOP database only. The
revokes are from `PUBLIC` because that is where the role gets these; revoking
them from the role itself would change nothing. A superuser is subject to none
of it, so the loaders and `pg_dump` are unaffected, and `pg_isready` never logs
in. On a Compose trust the entrypoint runs the file at
first initdb only; `make -C trust upgrade-trust` re-runs it in the running
container after the recreate, and `make -C trust omop-db-roles KIT=<CODE>` does
so on its own.

### Rotating the data analyst password

The `data_analyst_reader` password is **not baked into the image**: the init
hook reads `DATA_ACCESS_POSTGRES_PASSWORD` from the container environment at
*first* init and stores it in the database cluster — i.e. it lives in the
pgdata volume. Two rotation paths:

- **Live database** (no rebuild):
  ``ALTER ROLE data_analyst_reader WITH PASSWORD '<new>';`` then update
  `DATA_ACCESS_POSTGRES_PASSWORD` in the trust kit file so data-access-api
  matches.
- **Fresh volumes**: set the new value in the trust kit file, remove the trust's
  OMOP data dir (`OMOP_DATA_DIR`; unset, `trust/omop-db/volumes/Trust_<N>/db_data` in
  development and `/opt/flip/omop/db_data` on a deployed trust, or `omop/` under
  `FLIP_DATA_ROOT`) and bring the trust up again: first init reads the kit and
  `ensure-seeded` seeds the empty database.

### Accession ID encryption

Accession IDs are currently stored unencrypted in the OMOP database (the mock
data uses synthetic `FAK`-prefixed IDs). Encrypting them at rest is a known
limitation.
