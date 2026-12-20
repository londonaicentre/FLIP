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

# Data Access API

[![Python 3.13+](https://img.shields.io/badge/python-3.13%2B-blue.svg)](https://www.python.org/downloads/)
[![FLIP Data Access API CI](https://github.com/londonaicentre/FLIP/actions/workflows/test_trust_data_access_api.yml/badge.svg)](https://github.com/londonaicentre/FLIP/actions/workflows/test_trust_data_access_api.yml)
[![data-access-api](https://ghcr-badge.egpl.dev/londonaicentre/data-access-api/latest_tag?trim=major&label=data-access-api)](https://github.com/londonaicentre/FLIP/pkgs/container/data-access-api)
[![Coverage](https://codecov.io/gh/londonaicentre/FLIP/branch/main/graph/badge.svg?flag=data-access-api)](https://codecov.io/gh/londonaicentre/FLIP)

The **data-access-api** executes researcher-supplied SQL queries against the Trust's local OMOP database and returns
aggregated statistics and dataframes. It is an internal Trust-side service called by the
[trust-api](../trust-api/) (`/cohort`), [imaging-api](../imaging-api/) (`/cohort/accession-ids`),
and the [`flip` Python package](https://github.com/londonaicentre/FLIP/tree/develop/flip-utils/flip)
shipped to fl-client containers (`/cohort/dataframe`, via `flip.get_dataframe(...)`). All callers
must authenticate with the trust-internal service key — see [Authentication](#authentication)
below.

## Role in the FLIP Platform

When a researcher submits a cohort query for a federated learning study, the [trust-api](../trust-api/) delegates
the query execution to the data-access-api. The service:

1. Receives a SQL query (restricted to `SELECT` operations on the OMOP schema)
2. Executes it against the local [OMOP database](../omop-db/)
3. Returns aggregated results (counts, statistics) on `/cohort`. Only aggregates reach the hub. Row-level data stays inside the trust: records go to the FL client training on the approved cohort (`/cohort/dataframe`), and accession IDs go to imaging-api (`/cohort/accession-ids`; see [Row-level data and the disclosure threshold](#row-level-data-and-the-disclosure-threshold)).

This service is not directly accessible from outside the Trust network.

## Deployment

The data-access-api starts as part of the Trust-side stack:

```bash
make up-trusts
```

or the full platform:

```bash
make up
```

It requires the [OMOP database](../omop-db/) to be running and populated with data.

## Configuration

Key environment variables. Most come from the trust kit file — template at [`../.env.example`](../.env.example), copied per trust to `trust/.env.<CODE>.<env>`. The Postgres backend's are the container's own `POSTGRES_*` names, which Compose and Helm fill from the kit lines named below; `POSTGRES_HOST` is an internal-topology constant with a default in `data_access_api/db/backend.py` (`"omop-db"`), which only an OMOP outside the node changes.

| Variable | Description |
| --- | --- |
| `OMOP_BACKEND` | Which OMOP backend to read: `postgres` (default) or `snowflake`. Unset or empty = `postgres`, so a kit file carrying only the `*POSTGRES*` variables keeps working untouched. See [OMOP backends](#omop-backends) |
| `POSTGRES_HOST` | Docker service name or hostname of the OMOP database (`postgres` backend; default `omop-db`) |
| `POSTGRES_PORT` | Port of the OMOP database (`postgres` backend; default 5432) |
| `POSTGRES_SSLMODE` | libpq `sslmode`; unset for the node's own database, which has no certificate. A trust whose OMOP is in a PostgreSQL it does not run (kit: `OMOP_EXTERNAL_HOST`) gets `verify-full`, checked against the CA bundle in this image |
| `POSTGRES_USER` | PostgreSQL username for OMOP database access (kit: `DATA_ACCESS_POSTGRES_USER`) |
| `POSTGRES_PASSWORD` | PostgreSQL password for OMOP database access (kit: `DATA_ACCESS_POSTGRES_PASSWORD`). Give it raw, never percent-encoded: the service URL-escapes it when it builds the connection URL |
| `POSTGRES_DB` | Name of the OMOP PostgreSQL database (kit: `OMOP_POSTGRES_DB`) |
| `POSTGRES_SCHEMA` | Schema the OMOP tables are in (default `omop`). Cohort SQL calls it `omop` whatever it is; see [OMOP backends](#omop-backends) |
| `SNOWFLAKE_ACCOUNT` | Snowflake account locator (`snowflake` backend) |
| `SNOWFLAKE_HOST` | Hostname SPCS injects inside a container service; unset off SPCS |
| `SNOWFLAKE_WAREHOUSE` | Warehouse the cohort query runs on |
| `SNOWFLAKE_DATABASE` | Database holding the OMOP schema (`FLIP_TRUST_<CODE>`) |
| `SNOWFLAKE_SCHEMA` | Schema holding the OMOP views (default `OMOP`). Cohort SQL calls it `omop` whatever it is |
| `SNOWFLAKE_ROLE` | Read-only role to run as (`FLIP_<CODE>_OMOP_READER`) |
| `SNOWFLAKE_USER` | Service user the key or access token belongs to; unset on SPCS, where the token carries the identity |
| `SNOWFLAKE_PRIVATE_KEY_FILE` | Unencrypted PKCS#8 PEM private key for key-pair auth, as a path in the container; when set, the service signs in with it. With neither this nor `SNOWFLAKE_PAT_FILE` it uses the SPCS token. In a kit file it is the key's path on the trust host (Compose) or on the machine that runs the deploy (Helm), and the deployment mounts it. Unset on SPCS |
| `SNOWFLAKE_PAT_FILE` | File holding a programmatic access token for `SNOWFLAKE_USER`, used in place of the key and handled the same way; setting both is refused. Unset on SPCS |
| `SNOWFLAKE_TOKEN_FILE` | SPCS OAuth token path (default `/snowflake/session/token`) |
| `AES_KEY_BASE64` | AES-256 key shared with the hub, used to open the AES-256-GCM-enveloped project identifiers the FL client forwards (FLIP#1179). Must be byte-identical to the hub's and to trust-api's; a mismatch fails closed |
| `TRUST_INTERNAL_SERVICE_KEY_HEADER` | Header name for trust-internal service auth (default `X-Trust-Internal-Service-Key`) |
| `TRUST_INTERNAL_SERVICE_KEY` | Per-trust plaintext key. Required on every `/cohort` request. |
| `COHORT_SNAPSHOT_DIR` | Container path of the approved-cohort membership store (the compose files fix it to `/snapshots` and bind-mount the kit's host-side `COHORT_SNAPSHOT_STORAGE_DIR` there). Empty = store disabled, so row-level routes refuse every project — fail-closed. |
| `COHORT_REFRESH_DAYS` | How old, in days, an approved project's saved rows may be before training reads OMOP again (default 10, at least 1). See [The saved rows](#the-saved-rows-flip2594) |
| `SNAPSHOT_MAX_BYTES` | Hard cap on one serialized membership record (default 512 MiB). An over-cap cohort is refused, never truncated. |
| `COHORT_QUERY_THRESHOLD` | The trust's minimum cohort size in distinct subjects (default `10`; see below) |
| `ACCESS_POLICY_FILE` | Optional path to the trust's governance document (FLIP#1259, see below). Unset = platform defaults |
| `CACHE_TTL_DAYS` | Age (days, default `60`) at which a cached result is treated as expired and dropped on the next lookup |
| `CACHE_MAX_RESULT_ROWS` | Largest result (rows, default `50000`) that is cached at all — anything bigger is returned but not stored, keeping memory bounded |
| `CACHE_MAX_ENTRIES` | Maximum number of cached results (default `64`); inserting past the limit evicts the oldest entry |

`SNAPSHOT_MAX_BYTES` and the three `CACHE_*` settings run at their code defaults on a deployed trust: no
compose file, Helm template or Snowflake spec passes them into the container, so a kit-file line for them
has no effect.

<a id="omop-backends"></a>
### OMOP backends (FLIP#13)

A trust's OMOP is read through one configured backend (`data_access_api/db/backend.py`), selected by the
`OMOP_BACKEND` environment variable of this service; the hub is not involved. Each backend is a settings
model that reads its own variables from the table above (`POSTGRES_*` or `SNOWFLAKE_*`), from the process
environment only: the repo-root `.env.development` is the hub's file, and its `POSTGRES_*` lines are
flip-db's. The service builds it once at start-up, so a missing or empty setting stops the service with that
setting's name; the engine itself is built on first use. The connector reads the key file or the SPCS token
file itself, on every new session, so a token SPCS rotates is picked up without a restart.

Cohort SQL always names the OMOP schema `omop`, so the hub's one query string serves every trust. Its real
name is the backend's `POSTGRES_SCHEMA` (default `omop`) or `SNOWFLAKE_SCHEMA` (default `OMOP`): the
validator admits `omop` only, then points every table and column reference at the real schema before it
emits the SQL, and FLIP's own statistics SQL is rewritten the same way (`_omop_sql`). A query that names the
real schema directly is refused, so there is one name to check and one to grant. A worked example, and the
views a trust with differently named tables creates, are in `docs/source/components/component-omop-database.rst`
("Where `omop` points at each Trust").

Every node shape sets it from the kit. The SPCS service spec (`trust/deploy/snowflake/spec_templates.py`)
derives it and the `SNOWFLAKE_*` variables from the trust's object names. On Compose, `trust/Makefile` adds
`deploy/compose/compose_trust.snowflake-omop.yml` when the kit has `OMOP_BACKEND=snowflake`; on Kubernetes,
`sync-kit` writes `dataAccessApi.omop` into the trust's override (FLIP#2355). On both the node then runs no
`omop-db`, and the private key reaches this service as a read-only file: a bind mount on Compose, a Secret of
its own (`make -C trust/deploy/helm snowflake-key-secret`) on Kubernetes.

| `OMOP_BACKEND` | Where OMOP is | Notes |
| --- | --- | --- |
| `postgres` (default) | The trust node's PostgreSQL `omop-db`, or the server the kit's `OMOP_EXTERNAL_HOST` names (`docs/source/components/component-omop-database.rst` ("OMOP in a managed PostgreSQL")) | Dev/CI default. Behaviourally unchanged by the seam: same URL, same `create_engine(echo=False)`, same psycopg2 diagnostics, same emitted SQL |
| `snowflake` | The trust's own Snowflake warehouse | Reached over outbound HTTPS 443. Snowflake drops idle sessions, so the pool checks each connection with the driver's heartbeat (no SQL) and replaces it after an hour |

**One query string, every backend.** The hub fans out a single cohort query, authored in PostgreSQL
dialect (every `query.sql` in this repo is). `validate_query` always **parses and identifier-folds as
PostgreSQL** and **emits in the backend's dialect**, so transpilation happens at emit time on the trust
and needs no hub change and no per-trust query authoring. Because the string handed to the engine was
always re-emitted from the checked AST rather than forwarded, transpiling adds no new trust in the
caller's text.

**The guarantees do not vary; the implementation does.** Single statement, SELECT-only including writable
CTEs, the `omop` schema pin, literal `LIMIT`/`OFFSET`, re-emission from the checked AST — identical on
both backends, and `tests/services/test_cohort_dialects.py` runs the same attack corpus against both.
What is backend-specific:

- **The dangerous-surface allowlist.** PostgreSQL's is about `pg_catalog` reachability (`query_to_xml`,
  `pg_read_file`, `dblink`). Snowflake's is about `SYSTEM$…`, `TABLE(RESULT_SCAN(LAST_QUERY_ID()))`,
  external functions and stage references — all of which parse perfectly cleanly and would sail past the
  Postgres list. The shared posture is to reject every unrecognised (`exp.Anonymous`) function, so each
  list only has to name what a cohort query legitimately needs. `age()` is allowed on PostgreSQL and
  refused on Snowflake, which has no such function. The Snowflake list is empty: `flatten` is not on it,
  because the query is parsed as PostgreSQL and sqlglot would emit it as `ARRAY_FLATTEN`; write `unnest`,
  which is emitted as `TABLE(FLATTEN(INPUT => ...))`. A stage reference (`FROM @stage`) is refused by its
  shape, qualified or not.
- **Functions sqlglot types.** The unrecognised-function rule cannot see a function sqlglot parses into
  its own node type. Snowflake's `AI_AGG`, `AI_CLASSIFY`, `AI_EMBED`, `AI_SIMILARITY` and `AI_SUMMARIZE_AGG`
  are such functions and would hand patient values to a model, so the Snowflake backend refuses them by
  node class (`refused_functions`). This one is an explicit list, not an allowlist: sqlglot has several
  hundred typed functions and no common base for these. `tests/db/test_backend.py` fails when a sqlglot
  upgrade types another `AI_*` function that the list lacks. The untyped ones (`AI_COMPLETE`,
  `SNOWFLAKE.CORTEX.*`) are refused as unrecognised. Since the validator's node list (rule 8 under
  [Cohort query validation](#cohort-query-validation)) every typed function it does not name is refused
  on both backends anyway; this list is kept so these keep their own refusal and their own test.
- **Table clauses.** On both backends a table reference may carry only an allowlisted set of clauses
  (alias, joins, `TABLESAMPLE`, `ONLY`, `PIVOT`, `WITH ORDINALITY`). Snowflake time travel
  (`AT(...)` / `BEFORE(...)`) and `CHANGES(...)` are therefore refused: they read rows as they were before
  a patient was withdrawn. A `PIVOT` must list literal values; `IN (ANY ...)` and a sub-query are refused
  on both backends. `PIVOT` is not PostgreSQL and `ONLY` is not Snowflake, so each is refused on the
  backend whose generator cannot print it back (see "The emitted text is read back").
- **Three-part names.** `otherdb.omop.person` is rejected on PostgreSQL, which has no cross-database
  references. On Snowflake `DB.SCHEMA.TABLE` is the ordinary form, so the rule is *pin the catalog too*:
  only `SNOWFLAKE_DATABASE` is admissible, and unqualified tables are pinned to it as well as to `omop`.
- **How a schema or database name resolves.** The pins compare the way the engine does. PostgreSQL folds
  unquoted names to lower case, so `"OMOP"` is a different schema from `omop` and is refused. Snowflake
  folds them to upper case and keeps a quoted name exact, so `"OMOP"` and `"FLIP_TRUST_GSTT"` are
  accepted, while `"omop"` and `"flip_trust_gstt"` name different objects and are refused.
- **Error classification.** Missing-table / missing-column diagnostics come from the backend, not from an
  `isinstance` against psycopg2's error classes, so they do not degrade to an opaque 500 on a driver that
  is not psycopg2. What the caller is then told is the same on every backend: see
  [Database errors](#database-errors).
- **Result column names.** Snowflake upper-folds unquoted identifiers. Results are folded back before
  anything downstream — including the cache — sees the frame, so `flip.get_dataframe()` consumers, the
  tutorial transform chains and this service's own `df["accession_id"]` see the same names on both
  backends. A name that is not entirely upper case came from a *quoted* identifier and is left alone,
  which is what PostgreSQL does too.
- **Age.** `/cohort`'s age chart is this year less `person.year_of_birth`, spelled the same on both
  backends. The CDM requires that field and leaves `birth_datetime` optional, so the chart never reads
  the latter. The age reads one too high until the birthday.

**Authentication: never a password.** There is no password setting. Three modes, resolved at connect time:

1. **SPCS OAuth token** — a service on Snowpark Container Services reads `/snowflake/session/token` and
   connects back through `SNOWFLAKE_HOST`. Re-read on every connect, so a rotated token is picked up.
2. **Key-pair** — off SPCS, as `SNOWFLAKE_USER` with the PEM key at `SNOWFLAKE_PRIVATE_KEY_FILE`.
3. **Programmatic access token** — off SPCS, as `SNOWFLAKE_USER` with the token at `SNOWFLAKE_PAT_FILE`, for a
   site that issues no key pairs. Re-read on every connect, so a renewed token is picked up.

**Read-only role (prerequisite).** `sql/snowflake_readonly_grants.sql` is run by the **trust's own
Snowflake admin** before onboarding: `SELECT` on the OMOP schema only, no write or DDL, and a statement
timeout. FLIP cannot create it; the trust owns the account. It is the Snowflake counterpart of
`trust/omop-db/files/create_readonly_users.sql` and is treated the same way.

**Health.** `GET /health/omop` (unauthenticated, like `/health`) opens a session and reports
`{"status": "ok" | "down", "backend": ...}`, adding `"reason": "no-omop-schema"` when a PostgreSQL OMOP answers but
holds no OMOP schema (on Snowflake the probe checks reachability only, not the schema). trust-api uses it instead of its TCP port probe whenever trust-api's own `OMOP_BACKEND` is
`snowflake` or `postgres-external` (an `OMOP_EXTERNAL_HOST` trust, where this service itself runs the `postgres`
backend), so a trust without its own omop-db does not report a permanently red OMOP.

**Testing.** No live account exists and CI must not gain one: `tests/db/test_backend.py` covers the URL,
connect arguments, auth-mode selection, error classification and column folding with mocks, and
`tests/services/test_cohort_dialects.py` covers the validator against both dialects. Both are pure
sqlglot plus the backend objects — no account, no network.

### Query cache

Executed cohort SQL is memoised in an **in-process, per-container** dictionary
(`services/query_cache.py`), keyed by a SHA-256 of the exact query text (cohort SQL as re-emitted by
`validate_query`, never case- or whitespace-folded, which would merge `'F'` with `'f'`) plus its
bound parameters. The statistics route receives the same cohort SQL repeatedly, and the
subject count resolves accession numbers through `omop.image_occurrence`; the cache spares OMOP the
repeat scan. (The row-level routes never execute the caller's SQL — they run the query of record
frozen below — and whatever they and snapshot creation read from OMOP, `image_occurrence` lookups
included, deliberately bypasses the cache.) It holds DataFrames in memory and is copied in and out, is not shared between replicas, and is
lost on restart, which is why all three bounds above exist. Note it is a *result* cache with no
invalidation hook: within `CACHE_TTL_DAYS`, a query re-run after the underlying OMOP rows change can
return the earlier result. The statistics route keeps no suppressed result, a zero included, so a
query run before its data was loaded sees the rows as soon as they are there, and a repeat takes
the same time whether the cohort was empty or small.

## Approved-cohort snapshots (FLIP#857)

At project approval, trust-api forwards a `POST /cohort/snapshot` request: the approved query
of record is validated and executed **once**, and its **membership** is persisted as
`COHORT_SNAPSHOT_DIR/<hub-project-uuid>/membership.json` — the raw SQL of record plus the distinct
`person_id` and/or `accession_id` values it returned, with the row/subject counts and column names
at approval (written with atomic directory renames, so a reader never sees a half-written record).
The record holds no clinical values: it is a small, human-readable file an operator can open, diff
and audit. The rows the query returned are saved beside it, for a limited time (*The saved rows* below).

From then on the two row-level routes serve **only** that membership, keyed on the encrypted hub
project id; the SQL the caller supplies is ignored (hash-compared against the query of record and
logged when it differs). Consequences:

- `/cohort/dataframe` serves the saved rows, and runs the query of record against OMOP again once
  they are `COHORT_REFRESH_DAYS` old. It keeps only the rows whose `person_id` / `accession_id` are in
  the frozen sets — every frozen column a row has a value in must hold a member, and at least one
  must — so the cohort's membership **can shrink but never grow**: a patient removed from OMOP (an
  opt-out, a correction) drops out when the rows are next read, while neither a new patient nor a new
  study of an approved patient can enter. The membership is frozen, not the records (*What is frozen*
  below);
- `/cohort/accession-ids` never runs the cohort SQL: it serves the frozen accession ids that resolve
  through `omop.image_occurrence`, looked up when the rows are read and saved with them, so the imaging
  status poll reads no OMOP until that answer is `COHORT_REFRESH_DAYS` old. `fresh: true` looks them up now and saves the answer: imaging-api asks for
  it before it deletes a study from XNAT;
- researcher FL code calling `flip.get_dataframe(...)` cannot choose the SQL executed against
  OMOP — the arbitrary-SQL exposure on `/cohort/dataframe` is closed;
- a project with no membership record is refused outright (fixed generic detail);
- a cohort frozen with no `accession_id` column returns an **empty** accession list — a
  tabular/OMOP-only project legitimately has no imaging to pull;
- freezing is once per project: a repeated `/cohort/snapshot` (the hub re-queues one whose result it
  never received, or re-checks a frozen trust with `include_frozen`) returns the frozen record's facts
  without re-running the query, so it cannot re-admit patients. There is no way to replace a membership:
  only a project with no record (never frozen, deleted, or lost with the store) is frozen afresh. The
  store is write-once at the filesystem level (a single rename the kernel refuses over an existing
  record), and a record that is present but unreadable answers 500 rather than being frozen over.
  On Snowpark Container Services (FLIP#1580) that directory is a mounted **stage volume**, i.e. an
  object-store prefix whose rename is emulated by a FUSE layer with semantics Snowflake does not
  document; no live account exists to measure it against, so it is an assumption pending the SPCS
  runtime spike (FLIP#1579). Write-once therefore does not rest on the rename alone: the service
  checks for an existing record before writing and reads back what landed afterwards, refusing
  unless it is the record that request wrote. On a real filesystem both checks are redundant;
  on a permissive mount they are what stops a re-queued snapshot overwriting an approved cohort;
- the governance policy is asked at freeze time as for `cohort.statistics` — the freeze reports the
  same counts to the hub — so a project denied statistics is not frozen, and a policy
  `min_cohort_size` raise applies to the freeze as it does to the statistics route;
- a row is served when each frozen column it has a value in holds a member and at least one does,
  so a member's row whose LEFT-JOINed `accession_id` is NULL is served as it was counted; a cohort that
  froze no accession value at all is treated as tabular;
- `POST /cohort/snapshot/delete` removes the record (the FLIP#997 teardown hook);
- both write routes (`/cohort/snapshot`, `/cohort/snapshot/delete`) take only the trust-internal
  key, which the fl-client never holds, so researcher FL code cannot define or destroy the frozen
  cohort — see [Authentication](#authentication).

**What is frozen: patients, not records.** Approval freezes **who** is in the cohort — its patients
and imaging studies — not their records. When the rows are read again, an approved patient's records
are served as OMOP holds them then, including records added after approval: a new measurement, visit or
condition for an approved patient is served by a tabular cohort, and by an imaging cohort on any row
whose `accession_id` is NULL. A query that aggregates per patient is recomputed over those records
too. What cannot happen is a new patient, or a new imaging study, entering the cohort.

That is the intended scope of the freeze. The national data opt-out is per patient, so it acts on
membership: once a patient's opt-out is applied in OMOP, they drop out when the rows are next read.

### The saved rows (FLIP#2594)

Flower starts its app afresh for every step, so it asks for the cohort twice a round, and an open
project page asks for its accessions every ten seconds. On a Snowflake OMOP each of those would be a
query on the site's billed warehouse. `services/cohort_rows.py` keeps what one query returned, in the
project's directory beside `membership.json`:

| File | Holds | Until |
| --- | --- | --- |
| `rows.json` | The rows as `/cohort/dataframe` answers them: **patient data** | `COHORT_REFRESH_DAYS` (10) after they were read. An hourly sweep then deletes the file, so the rows of a project nobody trains on, or that was deleted on the hub, do not stay |
| `imaging.json` | The approved accessions that are imaging studies: identifiers | Replaced with the rows, or by two `image_occurrence` lookups the first time it is asked for once it is `COHORT_REFRESH_DAYS` old; deleted with the record |

- **Nothing runs on a timer against OMOP.** The rows are read again by the first training read after
  they expire; others that arrive meanwhile wait for that one query. A project nobody trains on costs
  two accession lookups every `COHORT_REFRESH_DAYS`, so that someone who has left OMOP leaves XNAT too.
- **Models of one project share the copy**, and the rounds of a run see the same rows unless the copy
  expires during it.
- **A read that fails, or finds fewer subjects than the threshold, replaces nothing** and is refused;
  the next read queries again.
- **A copy that is missing, unreadable, over `SNAPSHOT_MAX_BYTES` or cannot be written** costs a query,
  never a refusal. A project approved before rows were saved gets its copy on first use.
- **Both files are readable by this service's user alone** (mode `0600`) and are not encrypted by
  FLIP: the key would sit on the same node. Keep `COHORT_SNAPSHOT_STORAGE_DIR` on an encrypted disk.

The disclosure threshold below is enforced at snapshot creation (nothing is persisted for a
below-threshold cohort, nor for one exposing neither `person_id` nor `accession_id`, which has no
membership to freeze — that is a 400 naming the column) and **on every row-level fetch**: the subjects
counted when the rows were read, against the live threshold. So a cohort found below the floor stops
being served, and an operator raising their floor takes effect on already-approved projects. The one exception is a
tabular project's empty accession list: `/cohort/accession-ids` never runs the cohort SQL and has no
accessions to resolve, so it applies the live threshold to the subject count frozen at approval.
Snapshot creation reads OMOP (and counts its subjects) with the query cache bypassed, so it freezes
the live cohort, never a result cached at submission.

## Authentication

data-access-api executes SQL against the OMOP database using a service account. To prevent any
container on the trust Docker network — or any operator with SSM port-forward access — from
running unrestricted queries against OMOP, every route under `/cohort` requires callers to send
`TRUST_INTERNAL_SERVICE_KEY` in the configured header. data-access-api compares the header
against its own copy of the same per-trust key with a constant-time compare. `/health` stays
unauthenticated so liveness probes keep working.

Callers in this repo: trust-api (`/cohort`, and `/cohort/snapshot` when the hub approves a project)
and imaging-api (`/cohort/accession-ids`). The fl-client
container calls `/cohort/dataframe` indirectly: user training code calls `flip.get_dataframe(...)`
from the [`flip` Python package](https://github.com/londonaicentre/FLIP/tree/develop/flip-utils/flip)
(consumed by both FLARE and Flower fl-client / fl-server images), and that package reads
`TRUST_INTERNAL_SERVICE_KEY` from `os.environ` and adds the header to its HTTP request. Tutorials
and user-uploaded `client_app.py` / `server_app.py` do not deal with the header directly.

**One key per caller.** The fl-client runs researcher code, so it never holds
`TRUST_INTERNAL_SERVICE_KEY`: it gets `TRUST_FL_CLIENT_KEY`, the SHA-256 of
`flip-fl-client:<TRUST_INTERNAL_SERVICE_KEY>`, which `trust/Makefile` and the Helm chart derive and
which data-access-api derives from its own copy (`fl_client_key()`). `/cohort/dataframe` accepts only
that key (`authenticate_fl_client`); `/cohort` statistics, `/cohort/accession-ids` and the snapshot
routes accept only the trust-internal key (`authenticate_internal_service`), sent by trust-api and
imaging-api. So researcher FL code can read its own approved cohort and nothing else: no live OMOP
aggregates, and no way to define or destroy a frozen cohort. The wrong key gets **401**.

Each trust has a distinct key. A trust's `TRUST_INTERNAL_SERVICE_KEY` is minted by `register_trust`
(`make register-trusts`) and written into that trust's kit file (`trust/.env.<CODE>.<env>`), which
`trust/Makefile` `-include`s. The fl-client gets only the key derived from it.

For the threat model, see
[Trust-internal service authentication](../../docs/source/security.rst#trust-internal-service-authentication).

## Cohort query validation

A cohort query passes three layers before it runs, and they do **different jobs**. They are not
copies of each other and must not be made into copies:

| Layer | Job | Authority? |
| --- | --- | --- |
| flip-ui cohort form | Required-field validation only — "you typed something" | No |
| flip-api `submit_cohort_query.validate_query` | Fast-feedback validity pre-check before fan-out | No |
| data-access-api `services/cohort.validate_query` | Decides what may actually run against OMOP | **Yes** |

### This service is the authority

`validate_query` in [`services/cohort.py`](data_access_api/services/cohort.py) is the security
boundary, and it is deliberately self-sufficient. A trust holds patient data and the central hub
is a separate administrative domain; the trust must stay safe regardless of what the hub did or
did not check, because a compromised, misconfigured, or simply out-of-date hub must not be able to
widen what a trust will execute. Nothing here may be relaxed on the assumption that the hub
filtered first.

It performs a single parse-validate-emit pass and enforces:

1. A maximum query length (cheap DoS guard, before the parser allocates an AST).
2. Exactly one non-empty statement (defeats query stacking and stray semicolons).
3. A SELECT-shaped top-level statement (`SELECT`/`UNION`/`INTERSECT`/`EXCEPT`).
4. No `INSERT`/`UPDATE`/`DELETE`/`MERGE` node anywhere in the tree. Rule 3 only inspects the
   top-level node, and Postgres allows a writable CTE — `WITH x AS (DELETE FROM t RETURNING *)
   SELECT * FROM x` parses as a `Select` and would otherwise pass. The read-only role rejects
   the write regardless, so this is defence in depth rather than the only barrier.
5. Every table reference pinned to `omop`. A qualified reference to another schema is rejected,
   as is a three-part `db.schema.table` reference; an *unqualified* reference is rewritten to
   `omop.<table>` in the AST before emission. The rewrite is the load-bearing part: Postgres
   always has `pg_catalog` on the effective search path — implicitly ahead of the `search_path`
   schemas, or at whatever position `search_path` names it — so `FROM pg_class` would otherwise read
   the catalog no matter how the database is configured (FLIP#879). Names
   bound by a `WITH` clause are exempt — they are never schema-qualified — but only in the lexical
   SQL scope where the CTE is visible, so a nested CTE cannot exempt a table reference in its
   enclosing query, and only on Postgres-folded identifiers, so a quoted CTE name (`WITH "PG_CLASS"`)
   cannot exempt an unquoted reference (`FROM PG_CLASS`) that Postgres would resolve through
   `pg_catalog` instead.

   A set-returning function in the `FROM` clause (`FROM generate_series(1, 10)`) is checked against
   an allowlist rather than pinned: it carries no name and no schema, and it resolves in
   `pg_catalog`, not `omop`, so there is nothing to pin it to. The same allowlist is applied to any
   *unrecognised* function wherever it appears — a `LATERAL` FROM item, the select list, a `WHERE`
   predicate — since the schema pin only reaches `exp.Table` nodes and those positions reach
   `pg_catalog` just the same. Without this the function shape skipped every rule here — including
   `query_to_xml(...)`, which executes a SQL string sqlglot never parses.
6. Literal-integer `LIMIT`/`OFFSET`/`FETCH FIRST` (defeats blind extraction that makes the row
   count a function of a character value and reads it back through the cohort-size response).
   Nothing but literal integers may sit inside one of these clauses.
7. Every type the query names is an ordinary scalar on an allowlist (`_ALLOWED_DATA_TYPES`: boolean,
   integer, numeric, float, character, date, time, timestamp, interval and UUID types). That covers
   a `CAST` / `::` target, a typed literal and a column definition on a FROM-clause alias. A cast to
   an object-identifier type (`regclass`, `regtype`, `regproc`, `oid`, ...) makes PostgreSQL look the
   value up in its catalog, so those are refused, as are array, JSON, XML and user-defined types.
8. **Only named nodes.** Every node of the parsed tree must be one the validator names
   (`_ALLOWED_FUNCTION_NODES` and `_ALLOWED_SYNTAX_NODES`, by sqlglot class). This replaces "refuse a
   function sqlglot does not recognise": sqlglot types several hundred functions, and some of its
   typed nodes print a string argument as a function name, a keyword or a unit. So the list is of
   what is allowed, and a function, operator or clause sqlglot learns to parse later is refused
   until it is added. A function sqlglot does not model (`exp.Anonymous`) is still checked by name
   against the backend's list, in every position including `FROM`. What the list leaves out:
   - the nodes that print a string as a name or keyword (`ANONYMOUS_AGG_FUNC`, `COMBINED_AGG_FUNC`,
     the parameterised aggregates, `SHA2`, the date add / diff / trunc family);
   - session and catalog readers (`CURRENT_USER`, `VERSION()`, `CURRENT_SCHEMA` ...);
   - escape (`E'...'`), national, hex, bit and dollar-quoted strings, which are not re-emitted as
     they were read: only a plain `'...'` literal is accepted;
   - bind placeholders (`:x`, `$1`, `?`), locking clauses (`FOR UPDATE`), JSON and array operators,
     `OPERATOR(...)`, field selection (`(p).x`).
9. **Checked positions only.** The schema pin and the table-function list are applied scope by
   scope, and sqlglot's scopes do not cover the whole tree: the sub-query in a set operation's
   `FETCH FIRST` / `ORDER BY`, and the first relation of a parenthesised, aliased join
   (`FROM (a CROSS JOIN b) AS j`), belong to none. A table reference the walk did not reach is
   refused. Write such a join without the alias, or as a sub-query. A column written with its
   schema or database in front (`omop.person.person_id`) carries the same pin as a table.
10. **Fixed words and plain quantities.** A keyword argument sqlglot prints as bare text (the field
    of `EXTRACT` / `DATE_PART`, an interval unit, a sampling method) must be one of a fixed set of
    words (`_ALLOWED_KEYWORD_ARGUMENTS`). An `INTERVAL` quantity must be plain (`'5 years'`,
    `'01:30:00'`), because sqlglot prints it between quotes without escaping it. `TABLESAMPLE`
    takes literal numbers. A `PIVOT`'s `IN` list is a list of literal values: `IN (ANY ...)` and a
    sub-query would name the result's columns after row values.

It then returns the query **re-emitted from the AST it just checked**, without comments. Callers
pass that string to the engine, never the caller's original — so what reaches Postgres is
generated from a validated tree.

#### The emitted text is read back

Every rule above judges a tree, and the engine is sent text. The two agree only if the generator
printed each node as what it is, so the last step (`_check_emitted`) parses the emitted text again
and refuses the query unless:

- it is exactly one statement;
- on PostgreSQL, where the text is emitted in the dialect it was parsed in, its tree **equals the
  validated tree**. A string that left its quotes, or a clause the generator dropped, changes the
  tree;
- on Snowflake, where the emit is a translation and the trees legitimately differ, its **tokens**
  are the tokens of the same tree emitted with every string and quoted identifier replaced by a
  placeholder. A string that left its quotes adds tokens;
- on PostgreSQL, **PostgreSQL's own parser** reads it as one `SELECT` whose relations are all
  `omop`-qualified, or unqualified names of a CTE in the statement
  (`PostgresOmopBackend.reject_statement`).

That last check uses [pglast](https://github.com/lelit/pglast), which wraps libpg_query: the parser
the server is built from, compiled as a library. It is there because sqlglot's reading of a text
and the server's can differ (an `E'a\\'` re-emitted as `e'a\'` was one statement to sqlglot and
swallowed the next literal's quote for PostgreSQL), and because psycopg2 sends a query with the
simple protocol, in which the server runs every statement in the string. pglast 8 carries the
PostgreSQL 18 grammar and omop-db runs PostgreSQL 17; statements are split the same way in both.
It ships wheels for the image (`manylinux`, x86-64 and arm64) and for macOS, so it adds no build
step. The same check runs again in `get_records`, just before a query string is executed. There is
no equivalent for Snowflake: its grammar is not available as a library, and the connector runs one
statement per call unless told otherwise.

Underneath all of this the service connects as `data_analyst_reader`, a role with `SELECT`
only and `INSERT`/`UPDATE`/`DELETE`/`TRUNCATE`/`CREATE` never granted, so DDL and DML are refused by
Postgres itself. That is why `validate_query` does not keyword-filter for `DROP` and friends.

The role's read scope is the `omop` schema alone, on both deployment paths: Compose and the
Kubernetes chart provision it from the same `trust/omop-db/files/create_readonly_users.sql`
(the chart runs the image's copy from its omop-db `postStart` hook, since a restored PVC skips
initdb — FLIP#904; the chart used to grant `pg_read_all_data`, every table in every schema). Rule 5
is nonetheless kept as a full barrier in its own right, not a redundant layer: the grant is applied
by the *image's* copy of that file, so an image tag built before FLIP#904 leaves a Kubernetes role
as wide as before (the hook logs a warning naming it), and unqualified `pg_catalog` names resolve
regardless of any schema grant. Do not weaken it on the assumption the role is scoped.

Emitting from `validate_query` rather than from a second helper is deliberate: it keeps one parse
and one policy, so there is no second copy of the single-statement and SELECT-shape rules to drift
out of step.

### How a validated query is executed

`get_records` is the one place SQL reaches the engine. On PostgreSQL:

- **One statement.** psycopg2 sends a query with PostgreSQL's simple protocol, in which the server
  runs every statement the string holds. Nothing in the driver stops that, so the text is checked
  instead: `reject_statement` (PostgreSQL's own parser, see above) runs on every query string just
  before it is executed, whoever built it, and refuses anything that is not exactly one `SELECT`.
  The query is sent once, with SQLAlchemy's `exec_driver_sql`, and nothing else is sent with it.
- **No parameter collection.** Cohort SQL is executed with SQLAlchemy's `no_parameters` option.
  Given a collection, even an empty one, psycopg2 formats the text first, so a `%` in a literal was
  an error and `%(x)s` a parameter. FLIP's own statistics SQL is a `TextClause` with real bind
  parameters and is unaffected.
- **Exact person ids.** The result has the column types `pandas.read_sql_query` would give it, except
  that an integer `person_id` column holding a NULL keeps the driver's values. pandas would turn it
  into float64, which rounds ids beyond 2**53.
- **Read-only sessions.** Every session is opened with `default_transaction_read_only=on` and
  `standard_conforming_strings=on` (`_POSTGRES_SESSION_OPTIONS`). The first makes every transaction
  `READ ONLY`, which also covers what a missing grant does not, such as the role altering itself.
  The second fixes how the server reads a backslash in a plain literal to what the validator and
  pglast assume.
- **Nothing left behind.** The pool keeps up to five sessions and hands the next request whichever
  is free. Each one is reset with `DISCARD ALL` as it is checked out (`_postgres_reset_session`):
  settings back to the connection's defaults, temporary tables, prepared statements, cursors,
  advisory locks and `LISTEN` registrations dropped. A session that cannot be reset is discarded.

What this does not do: it does not stop a single `SELECT` from being slow (the role's
`statement_timeout` and five-connection limit bound that), and a session can still turn
`default_transaction_read_only` off for itself, which needs a `SET` or `set_config` the validator
does not let through and, with the database-side changes below, the role cannot call. On Snowflake
the connector runs one statement per call by default; sessions are not reset there.

**Database side.** `trust/omop-db/files/create_readonly_users.sql` sets
`default_transaction_read_only = on` for `data_analyst_reader`, revokes `TEMPORARY` on the database
from `PUBLIC`, and revokes `EXECUTE` from `PUBLIC` on the built-in functions a reader has no use
for (`query_to_xml` and its relatives, the large-object functions, `set_config`, `pg_sleep*`, the
advisory-lock functions, `pg_notify`, `pg_cancel_backend`, `pg_terminate_backend`). It also revokes
`CONNECT` and `TEMPORARY` from `PUBLIC` on every other database of the cluster (`postgres`,
`template1`), so the role can log in to the OMOP database and no other. The Kubernetes
chart applies the file at every omop-db start. A Compose site gets it at first install and on every
`upgrade-trust`, or with `make -C trust omop-db-roles KIT=<CODE>`. A trust whose OMOP is a database
of its own, not the `omop-db` image, should apply the same statements to the role it gives this
service.

### The hub check is fast feedback, not security

`validate_query` in `flip_api/cohort_services/submit_cohort_query.py` runs before the hub fans a
query out. Because this service is self-sufficient, anything the hub enforced for safety would
have to be enforced here anyway — so duplicating these rules on the hub would buy no security,
only two copies of one policy to keep in sync.

What it buys instead is **fast feedback**. Submitting a cohort query fans it out to every
registered trust as an encrypted task, each validating asynchronously and reporting back. Without
a pre-check, a researcher who typos their SQL waits for that entire round-trip, across N trusts,
to find out. Catching "this cannot succeed anywhere" while the request is still in hand turns a
multi-minute fan-out into an immediate 400.

So the hub check is deliberately *weaker*, and only rejects what every trust would reject too:
unparseable input, multiple statements, non-SELECT statements, and over-length queries. It
intentionally does **not** enforce trust-local policy — the `omop` schema pin, the literal-`LIMIT`
rule, the writable-CTE rejection, the read-only role, or the cohort-size threshold — because those depend on facts the hub has
no authority over and which may legitimately differ per trust.

That asymmetry makes drift harmless in the direction that matters. A hub lagging behind a trust
merely wastes a fan-out on a query the trust then refuses; it is never a bypass. A hub that got
*ahead* would reject something a trust would have allowed, which surfaces immediately as a usability
regression. Neither is a security failure — which is a far cheaper invariant to maintain than
"these two must match".

### No keyword denylists anywhere

The hub check does not use a keyword denylist, and neither does the UI. Both previously carried
the same regex banning substrings including `substring` — which blocked every legitimate use of
the standard `SUBSTRING()` function while stopping nothing an attacker would actually do. The
blind-extraction technique it was aimed at is defeated properly here by rule 6 above (literal `LIMIT`/`OFFSET`), and DDL/DML
is refused by the read-only database role.

The UI validates only that a query was entered, and reports SQL problems from the hub's response.

## Row-level data and the disclosure threshold

The threshold counts **distinct subjects, not rows**. The floor exists to stop a response revealing
that at least one *patient* matched, and rows only stood in for patients while every cohort was one
row per person. A cohort can now be one row per imaging study, where ten rows may be one patient
with ten X-rays, and tabular projects (FLIP#1071) changed the grain again. The row count is kept
as an **upper bound** on the subject count rather than assumed as a consequence of it, so counting
subjects replaces the row check without ever being weaker than it.

A cohort exposes its subjects one of two ways, resolved by `count_distinct_subjects`:

| Projected column | How subjects are counted |
|---|---|
| `person_id` | Counted directly from the dataframe, no database round trip; never more than the row count |
| `accession_id` | Resolved through `omop.image_occurrence`; the row count remains an upper bound, since nothing in the schema stops one accession number mapping to several people |

The count is taken at snapshot creation (`/cohort/snapshot`) and each time the rows are read from
OMOP, over what is served from them, and compared with the live threshold on every row-level fetch (a tabular project's empty accession list is gated on the
approval-time count). A cohort exposing neither column cannot be gated and is refused
at creation, as a **400** naming the missing column — safe to be specific about because it describes
the query's shape and never its contents — so no uncountable cohort is ever approved and the
row-level routes' refusal stays byte-identical across a zero cohort and a below-threshold one. A
failure of the count itself is treated as a count of zero (refused as below threshold).

Accession numbers that resolve to no imaging study contribute no subject, so a query aliasing an
unrelated column to that name fails closed — and they are never returned either:
`/cohort/accession-ids` releases only the frozen values that resolve through `omop.image_occurrence`
(`keep_imaging_accessions`), gated on the subjects behind those alone, so a cohort cannot ride
person data out under the alias alongside real accessions that clear the floor.

### Governance document (FLIP#1259)

A trust may raise the threshold and add permit/deny rules per project and route in a TOML document
named by `ACCESS_POLICY_FILE` (worked example: [`../governance.example.toml`](../governance.example.toml);
operator guide: [`../README.md`](../README.md#trust-governance-policy-optional)). The service loads it
once, at import, and refuses to start on an invalid one (`data_access_api/policy/loader.py`); it logs
one `[governance] policy ACTIVE from … sha256=…` line (or `[governance] no policy configured`) at
startup.

Each route asks the pure `policy.decide`:

- `/cohort` — after `validate_query`;
- the two row-level routes — before reading the frozen membership (they ignore the caller's SQL);
- `/cohort/snapshot` — as `cohort.statistics`, since it reports the same counts, before reading the frozen record.

The decision: any matching deny denies; otherwise the strictest matching permit sets the threshold;
otherwise, for a route the document mentions, the request is denied. A denial answers exactly as a below-threshold cohort does
(the fixed 403, or a suppressed `/cohort` response) and never runs the query;
the rule id goes to the log only. The decision is taken live on every call, so a rule added after
approval applies to an already-frozen cohort. `/cohort/snapshot` freezes at the threshold of its
`cohort.statistics` decision.

### Cohort charts

`/cohort` returns its aggregates as **named series** (`{"name": ..., "results": [{"value", "count"}]}`).
The series are a fixed list, each computed by this service's own SQL over `omop.person`,
`omop.condition_occurrence` or `omop.image_occurrence` (and the vocabulary) for the ids the cohort
returned. Every label is a standard concept's name, a year or a fixed band, never a `*_source_value`
(a source value is whatever text a site typed in), with one older exception: the sex chart falls back
to `gender_source_value` for a person whose gender concept is neither male nor female. A trust that omits one is skipped for it,
which is how a single roster can mix imaging and tabular trusts. The hub keeps the same list
(`COHORT_SERIES_NAMES` in `flip_api/domain/schemas/private.py`) and drops any other series a trust
sends, so adding a chart is a change on both sides.

| Chart | Emitted when | Counted in |
|---|---|---|
| Age Distribution, Sex Distribution | the cohort projects `person_id` | distinct subjects |
| Ethnicity Distribution (`person.race_concept_id`) | the cohort projects `person_id` | distinct subjects |
| Condition Distribution (body-system categories) | the cohort projects `person_id` | distinct subjects per category |
| Modality Distribution, Body Site Distribution, Study Year Distribution | the cohort projects `accession_id` | distinct studies (accessions, not series) |
| Studies Per Patient Distribution (`1`, `2-4`, `5-9`, `10+`) | the cohort projects `accession_id` | distinct subjects |

There is no series per column of the query's result, and no column name of the result appears in
the response. A result column can be any expression under any alias, so a count per column is a
count of whatever the query computed, labelled with text the query chose. The response carries the
record count and the charts above, nothing else.

Modality is counted in studies rather than people on purpose: it is a property of an imaging study,
so one patient contributing a CT and an MR is one row in the age and sex charts and two here. It
counts distinct accessions, so a three-series MR study is one MR, not three (FLIP#2582). The
concept lookup is a LEFT JOIN falling back to the raw `modality_concept_id`, so a trust missing its
OMOP vocabulary (FLIP#967) still gets an answer, just an unlabelled one. Every distribution but the
condition chart passes through `make_other_category`, so buckets below the threshold group into
"Other (grouped)", which is held to the same floor: a lone small bucket relabelled would be that
bucket's exact count.

Dropping a small remainder is not enough either, because each of these charts partitions a total
that is published elsewhere: the patient charts all sum to the cohort's patients (the sex chart is a
complete count of them) and the imaging charts to its studies. `White: 12` beside a sex chart of 20
says 8 patients have another ethnic group. So when the small buckets come to less than the
threshold, the smallest bucket shown is grouped with them (secondary suppression), and the grouped
bucket is published. What a chart leaves out is then nothing, or a whole chart whose total is below
the floor, and no sub-threshold count can be read off it by subtraction. The price is that a chart
with one large and one small bucket shows a single `Other (grouped)` bar.

The made-up labels, `Other (grouped)` and `Not recorded` (no value: NULL or concept 0, and a study
with no date), are worded so they cannot collide with a standard concept's name: OMOP has race and
site concepts called plain "Other" and "Unknown", and the UI would sum two same-named buckets into
one bar.

The condition chart is the exception to "Other (grouped)". Each standard `condition_concept_id` is rolled up
through `omop.concept_ancestor` to the SNOMED CT body-system disorders (the direct children of
"Disorder of body system", SNOMED `362965005`, looked up by code so it holds across vocabulary
releases), and each category counts the patients with at least one condition under it. One patient
can be in several categories, so a sum of the small ones counts nobody in particular:
`drop_small_buckets` drops them instead, and the chart keeps the ten largest. Rolling up is what
makes the chart safe to show before approval: a single diagnosis can be rare enough to identify
someone alongside age and sex, a body system cannot. A trust without its vocabulary loaded (FLIP#967),
or with conditions coded only to concept 0, gets no condition categories.

Ethnicity reads `race_concept_id`, the CDM field UK conversions map ethnic group to
(`ethnicity_concept_id` holds only the US Hispanic flag). It is special category data under UK GDPR;
it passes through the same threshold as every other chart, and a trust's governance should cover
releasing it. Missing values (NULL or concept 0) are `Not recorded` in the ethnicity and body-site
charts, as is a study with no date in the study-year chart.

Each of the newer charts (everything but age, sex and modality) is computed by
`_guarded_series`: a failed lookup empties that chart, logging only the exception class, rather than
failing a response the route has already agreed to give.

### What each route releases

`/cohort` returns the cohort's record count and the fixed charts in [Cohort charts](#cohort-charts).
A cohort covering fewer distinct subjects than `COHORT_QUERY_THRESHOLD`, including a genuine zero,
is answered with `record_count=0`, `subject_count=0`, no charts and `suppressed=true`, so the
response cannot reveal that at least one patient matched. Above the floor the record count is exact,
`subject_count` is the number of distinct patients behind it (FLIP#2582; the age and sex charts
already sum to it), and each chart groups its own buckets below the floor into "Other (grouped)"
(see [Cohort charts](#cohort-charts) for the secondary suppression that keeps them from being worked
out by subtraction).

Every cohort query returns `person_id` (FLIP#2582), beside `accession_id` for an imaging cohort. A
query whose SELECT list provably has no `person_id` is refused before it runs, as an invalid query
whose reason names the column to add (FLIP#1219). The hub shows that reason on the trust's row
instead of a privacy refusal. It is decided from the query text alone (`require_subject_column`),
never from the rows, so it answers the same for a query matching nothing as for one matching
thousands, and the same whether or not a policy rule denies the project. Only a SELECT list of
aliases and bare columns is judged: a star, or an item Postgres names itself (a cast, a function
call, a scalar subquery), passes, and the result is then counted from `person_id`, else from
`accession_id`, and suppressed like a small cohort when it has neither. That suppression is the
backstop, and it also covers a count that could not be taken.

An imaging cohort, one with `accession_id`, has one row per study (FLIP#2582). One that clears the
threshold with an `accession_id` on more than one row is refused as an invalid query whose reason
says how to collapse the series rows (`require_one_row_per_study`), so its record count is the study
count the import pulls. A cohort without `accession_id` may repeat a `person_id`, one row per visit
or measurement for a longitudinal cohort; its patients are `subject_count`, and the hub shows both.
This check reads the rows, so it runs only once the cohort has cleared the threshold: a suppressed
cohort is answered as suppressed whatever its shape, and the refusal says nothing about a cohort
below the floor. A row with no accession is not judged. The snapshot route does not apply it: an
approved cohort is frozen as it was approved.

The route runs the submitted query before any approval, so its outputs are what bounds it: the
record count, the charts, and a fixed error category. The record count and the charts still depend
on which rows and ids the query returns.

`/cohort/dataframe` is the training-data path — user FL code reaches it through
`flip.get_dataframe(...)` — so it necessarily returns row-level records; a model trains on rows.
The data stays inside the trust and only model updates leave it. It applies the same
`COHORT_QUERY_THRESHOLD`: a cohort below the threshold is refused with a 403 whose message is
identical for zero rows and for threshold-minus-one, so the refusal cannot be used as an oracle.
Such a cohort has no training value anyway.

There is deliberately no column allowlist on `/cohort/dataframe`. `accession_id` is load-bearing —
it is how returned rows join to the imaging studies pulled into XNAT — and shipped tutorials
legitimately select `*`, so a column filter would break every FL app while a caller could trivially
alias around it. Column-level minimisation belongs in the cohort query a project submits and in
project approval, not at this layer.

`/cohort/accession-ids` is the minimal-disclosure endpoint: it returns only accession ids from the
frozen membership, so no other column can cross the boundary. It applies the same threshold and the
same fixed refusal text, because accession IDs are still row-level identifiers — and they are the
pointer set into the imaging data, deciding whose studies get pulled into XNAT where project
members view them. Releasing them for a cohort of three is the disclosure the threshold exists to
prevent, whatever the column count.

The trust applies that check itself rather than relying on the hub. The hub does have a guard —
`stage_project` refuses to stage a trust whose cohort came back empty or suppressed — but relying
on it would be exactly the "assume the hub filtered first" this layering rejects, and the hub's own
`start_project_imaging_creation` endpoint does not re-check staging.

**Both row-level gates evaluate the approved membership as last found in OMOP** (see
[The saved rows](#the-saved-rows-flip2594)). The cohort cannot grow after approval, but it can shrink,
and a cohort that shrinks below the floor starts refusing. The imaging status poll (roughly every 10
seconds while a user has the project page open) reads the saved accession list. The threshold *value* is read live, so an operator raising their floor does bite
already-approved projects.

When `/cohort/accession-ids` refuses, imaging-api translates the 403 into a
`CohortBelowThresholdError` rather than a generic transport failure, so the initial pull logs a
clear reason and queues nothing, and the status path answers trust-api with a readable message
instead of a raw HTTP error. The hub receives that failure's status code, not its text (see
[Database errors](#database-errors)).

### Database errors

No text the database reports leaves this service, in a response or in its log. A driver message
can quote a row value (`invalid input syntax for type integer: "<value>"`), the response detail is
relayed towards the hub, and the trust's logs are read more widely than its database.

- A database error is answered with a fixed category: `query_failed` (500), or `internal_error`
  (500) for a failure outside the driver.
- A missing table or column is a 400. It names the table or column only when the query itself
  references that name as a table (or column): such a name fails when the statement is analysed,
  before any row is read. Any other name was produced while executing the query, and the answer is
  the bare `The table does not exist.` / `The column does not exist.`
- The log line carries the error class and, when the driver reports one, the SQLSTATE
  (`Database error (InvalidTextRepresentation, SQLSTATE 22P02)`). The exception raised to the route
  does not chain to the driver error, so a traceback logged further up cannot print its message,
  statement or bound parameters.

trust-api applies the same rule one hop on: an error from this service reaches the hub as its
status code and one fixed detail, and the hub stores a category.

**The validator's reason is the exception.** A refusal by `validate_query` (and by the same check
at execution) is made from the submitted text alone, before any row is read, so its detail quotes
only what the submitter wrote: `'x' is not an allowed function.` Such a response carries the header
`X-FLIP-Refusal: invalid_query` (`_invalid_query` is the only place that sets it). trust-api
recognises the refusal by that header, never by the wording, relays the detail for that kind only,
and the hub stores it beside the category `invalid_query` and shows it to the project's members as
`Invalid query: <reason>`. A database error is never marked, including the 400 that names a
missing table, because that name came back from the database. The database server's own log is
outside this rule: PostgreSQL records a failed statement and its error in the omop-db container's
log, whatever this service does.

### Configuring the threshold

`COHORT_QUERY_THRESHOLD` defaults to `10` and is the trust's own disclosure floor — set it in the
trust's kit file (`trust/.env.<CODE>.<env>`) to raise it. It is not a hub setting and trusts need
not agree on a value.

It may only be raised: a value below `10` is rejected at startup rather than accepted (FLIP#870). A
threshold of `0` would disable every check that reads it in one stroke — both row-level gates (a
subject count is never below `0`, so `/cohort/dataframe` and `/cohort/accession-ids` would release a
cohort of any size) and the statistics suppression on `/cohort` — and `1` would release a cohort of one
patient. Settings are built at import, so a bad value stops the service starting instead of leaving it
running below the floor.

Note for anyone adding settings here: a kit-file entry with no value (`KEY=`) reaches the process
as an empty string. Any non-`str` setting therefore needs
an empty-string coercion validator (see `coerce_empty_cohort_query_threshold` in `config.py`), or
the service fails at import.

## Testing

Tests are split into `tests/` (unit-level, no real backing services — `tests/routers/`, `tests/services/`, `tests/db/`, etc.) and `tests/integration/` (real OMOP database via the shared `trust/deploy/compose/compose.test.yml` stack). See [Where does my test go?](../../CONTRIBUTING.md#where-does-my-test-go) in `CONTRIBUTING.md` for the placement rule, and [`trust/README.md`](../README.md#integration-tests-cohort-query-end-to-end) for how the cohort-query end-to-end suite is wired.

```bash
make local_test         # ruff + mypy + unit suite (no Docker required)
make integration_test   # ruff + mypy + /cohort endpoint suite (Docker required)
```

## Further Reading

- [OMOP Database setup](../omop-db/README.md)
- [Trust deployment overview](../README.md)
- [Contributing & Development Guide](../../CONTRIBUTING.md)
