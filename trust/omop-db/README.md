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

# Trust OMOP database

Postgres database containing OMOP-ified data. This directory is both the
**build source** for the `ghcr.io/londonaicentre/omop-db` image (OMOP CDM 5.4
schema with the MI-CDM imaging extension — `image_occurrence`,
`image_feature` — plus read-only role setup; imported from the retired private
`flip-omop-db` repo, FLIP#834) and the **seeding tools** that load each trust's
slice of the published tables into a running database (`make seed-omop`).

**Every published artifact is licence-clean (FLIP#842/#843)**: the image and
the published tables are *vocab-free* — the licensed core vocabulary is
streamed into each running database as a one-time seeding step
(`files/load_core_vocab.sh`), from a source each environment is licensed to
use.

## Using the database (dev trust stacks)

The mock data for the dev trusts is the canonical per-project tables published to the public
Hugging Face dataset [`londonaicentre/trust-data`](https://huggingface.co/datasets/londonaicentre/trust-data)
(`omop-csv/<project>/`), fetched anonymously over HTTPS — no AWS CLI or credentials required.
`make -C trust up-trust` starts the container on an empty data dir — the image's init scripts create
the schema and the `data_analyst_reader` role (the compose file passes `DATA_ACCESS_POSTGRES_PASSWORD`
for that) — and then seeds this trust's slice of the default projects into it (see "Seeding a
running trust" below). The seeded volume persists; a later `up` does nothing. The version is
`trust/.data_version` — a git tag on that dataset, one pin for the OMOP and Orthanc data together;
see "Data versions" in [trust/README.md](../README.md).

The OMOP database container is normally started as part of a full trust stack from the repository root:

```sh
make up-trusts                     # both trusts
make -C trust up-trust KIT=GSTT    # GSTT only
make -C trust up-trust KIT=KCH     # KCH only
```

The seeded databases carry **no licensed vocabulary**: after the stack is
up, load the core vocabulary into each trust database once (idempotent — safe
to re-run; needs the bundle, see "The core vocabulary bundle" below, and
`psql` on the host). These targets live in this directory's Makefile. From the repository root, run them with `make -C trust/omop-db`:

```sh
make -C trust/omop-db load-omop-vocab                    # Trust_1 (GSTT, port 5434)
make -C trust/omop-db load-omop-vocab OMOP_DB_PORT=5436  # Trust_2 (KCH)
```

Cohort queries that join `omop.concept` return nothing until this step has
run. On EC2 trusts the equivalent load is part of the EC2 root's `make seed` (Ansible);
on Kubernetes it is the chart's `omop-vocab-load` post-install job, which loads
the unpacked bundle the operator staged onto the node (`make -C trust/deploy/helm
download-vocab` or an Athena export, then `stage-vocab`; FLIP#923) — the chart
README's "OMOP core vocabulary".

To ask a database whether it has been loaded — without a bundle, and without
loading anything — run the script's probe mode. It exits 0 only when every
vocabulary table already holds core rows:

```sh
cd trust/omop-db && OMOP_DB_PORT=5434 OMOP_POSTGRES_USER=… OMOP_POSTGRES_PASSWORD=… \
  OMOP_POSTGRES_DB=… ./files/load_core_vocab.sh --check
```

### Seeding a running trust with datasets

Seeding is how every trust gets its data:

- At bring-up, `up-trust` seeds the default projects into an empty database (`ensure-seeded`, which skips itself once `omop.image_occurrence` holds a row). A seeded trust moves to a new `.data_version` only when re-seeded: `make -C trust seed KIT=<CODE> PROJECTS="…" CLEAR=1`.
- On a **running** trust, the targets below load any other published project: a different set, or a third trust.

Seeding is idempotent and persists in the bind-mounted volume.
Run from the repository root with `KIT=<CODE>`. The kit supplies the slot number, the port and the credentials:

```sh
make -C trust seed-omop KIT=GSTT PROJECTS="spleen_project cxr_project"   # OMOP rows only
make -C trust seed KIT=GSTT PROJECTS="cxr_project"                       # + this trust's DICOMs into Orthanc
make -C trust seed-trusts PROJECTS="cxr_project"                         # both dev trusts
```

What it does: fetches the canonical CSVs at the pinned data version
(`omop-csv/<project>/` at the commit `trust/.data_manifest.json` names for the tag in
`trust/.data_version`, each file checked against the manifest's sha256; `HF_TRUST_DATA_REVISION`
overrides, unchecked), selects this trust's rows by their
`source_trust` column, deletes the listed projects' existing rows (by their own
`person_id`s — Synthea EHR rows and other projects are untouched) and loads the
slice, one transaction per project. It works on the fresh, unconstrained database a
trust starts as and on the constrained, vocab-loaded one it becomes after
`load-omop-vocab`: the (Apache-licensed) DICOM vocabulary is loaded first
(`load-dicom-vocab`, skipped when present), so the rows' imaging concepts resolve
either way. `seed-orthanc` (see [trust/orthanc/README.md](../orthanc/README.md)) puts the same trust's
studies into its PACS, selected by the same column, so OMOP and PACS agree by
construction rather than by keeping two snapshots in lockstep.

No record of a seed is kept beside the data (FLIP#2111): `ensure-seeded` asks the
database whether it holds imaging rows. A re-seed replaces only the listed projects' rows.

#### Starting the database alone

For database-only debugging, without the rest of the trust stack, start just the first dev trust's OMOP container:

```sh
make -C trust/omop-db up-test-omop-trust1
```

On its first start on an empty data dir the container runs the image's init scripts (schema, primary keys, indices, the read-only role). Later starts find `PG_VERSION` and skip them.

### Tutorial cohorts: Synthea EHR and ADNI

The shipped mock OMOP is built from the imaging projects and carries **no `condition_occurrence`
rows**. The EHR risk-prediction tutorial
([`fl-tutorials/{nvflare,flower}/tabular_classification/ehr_risk_prediction`](../../fl-tutorials))
runs a cohort query over person demographics, conditions, visits, observations, measurements and
deaths, so it needs those tables populated. `load-synthea-ehr` fetches a fully synthetic
29,028-person Synthea cohort from
[`londonaicentre/trust-data`](https://huggingface.co/datasets/londonaicentre/trust-data)
(`omop-csv/synthea_ehr_project` at the pinned data version; anonymous HTTPS, no credentials,
~120 MB, downloaded at run time and cached under `data/synthea-ehr/`, never committed; each table,
downloaded or cached, is checked against the sha256 `trust/.data_manifest.json` pins, so a cache
left by an older data version is refused with the directory to remove) and appends each trust's `person_id`-modulo slice into a
**running** trust database — once per trust, the same shape as `load-omop-vocab`:

```sh
make -C trust/omop-db load-synthea-ehr TRUST_INDEX=1 OMOP_DB_PORT=5434   # Trust_1 (GSTT)
make -C trust/omop-db load-synthea-ehr TRUST_INDEX=2 OMOP_DB_PORT=5436   # Trust_2 (KCH)
```

The biomarker causal-discovery tutorial's cohort is **ADNI**, which is access-controlled, so there is
no download: `load-adni-cohort` reads the cohort the licence holder built from their own IDA download
(`make -C fl-tutorials convert-adni-cohort`, gitignored) and appends each trust's `person_id`-modulo
slice as `person` / `measurement` / `observation` rows — for a **local** dev stack only, nothing
ADNI-derived may reach a shared trust:

```sh
make -C trust/omop-db load-adni-cohort TRUST_INDEX=1 OMOP_DB_PORT=5434   # Trust_1 (GSTT)
make -C trust/omop-db load-adni-cohort TRUST_INDEX=2 OMOP_DB_PORT=5436   # Trust_2 (KCH)
```

A Kubernetes trust publishes no host port: port-forward `svc/omop-db` and pass the connection as
`make` variables instead — recipe in
[`trust/deploy/helm/README.md`](../deploy/helm/README.md), "OMOP core vocabulary".

Design (see `src/omop_db_tools/synthea_ehr.py`): Synthea ids are shifted by `PERSON_ID_OFFSET` so
they never collide with the imaging cohorts' existing keys at insert time, and the tutorial's
`query.sql` scopes to persons that have at least one condition — i.e. exactly the rows loaded here,
transparently excluding the imaging-only persons. That offset is not what makes reloading safe,
though: imaging `person_id` is derived from a real NHS number and scatters across the whole 9-digit
range, so idempotency deletes by **provenance** (the `synthea-` prefix each loaded row carries in
`person_source_value`). Do not change this to an id-range threshold: that silently deletes part of the
imaging cohort (and its cascaded rows) on every reload. The load is
FK-safe (it keeps Synthea's standard gender concepts and zeroes the rest, matching conditions on
their SNOMED `condition_source_value`) and idempotent. It is a dev/demo convenience: a real trust
already holds real condition data, so `query.sql` runs against it unchanged.

## Seeding a Snowflake-hosted OMOP (FLIP#1580)

A trust whose OMOP lives in Snowflake rather than in this Postgres image is seeded by
`src/omop_db_tools/snowflake_seed.py`, the twin of `import_tables.py`. It shares this package's
dataset fetch (`dataset.fetch_canonical`) and partition split (`dataset.split_for_trust`), so a
Snowflake trust and a Postgres trust holding the same `source_trust` hold the same rows, and only
the load mechanism differs: internal stage + `COPY INTO` instead of row inserts.

```sh
# Print the whole seed as SQL (no account, no credentials, no network)
make -C trust/omop-db seed-omop-snowflake KIT=GSTT SNOW_CONNECTION=<name> DRY_RUN=1

# Run it, as FLIP_GSTT_OMOP_LOADER, through a `snow connection add` entry
make -C trust/omop-db seed-omop-snowflake KIT=GSTT SNOW_CONNECTION=<name> SOURCE_TRUST=1 PROJECTS="cxr_project"

# Only into an OMOP with no IMAGE_OCCURRENCE row yet (the ensure-seeded equivalent)
make -C trust/omop-db ensure-seeded-snowflake KIT=GSTT SNOW_CONNECTION=<name>

# Take a project out, as the tables at a given revision describe it
make -C trust/omop-db unseed-omop-snowflake KIT=GSTT SNOW_CONNECTION=<name> PROJECTS=spleen_project HF_TRUST_DATA_REVISION=20260911
```

What a run does, in order:

1. **Creates the tables.** The OMOP CDM DDL is translated from this directory's own
   `files/OMOPCDM_postgresql_5.4_ddl.sql` by `snowflake_ddl.py`: one schema of record, so a column
   added for Postgres (as `image_occurrence.accession_id` was) reaches Snowflake with no second
   edit. `tests/unit/test_snowflake_ddl.py` fails if the translation misses a table. Foreign keys
   and indices are not translated: Snowflake enforces neither and prunes micro-partitions instead.
2. **Loads the DICOM vocabulary first**, and skips it when already present, because `concept_relationship`
   carries no unique key, so a blind re-load would duplicate its rows. Same rule, same reason, as
   `load-dicom-vocab`.
3. **Replaces the listed projects' rows.** Per project it `PUT`s the filtered CSVs to
   `FLIP_TRUST_<CODE>.STAGES.SEED`, then deletes the project's rows by their own `person_id`s and
   `COPY INTO`s the CSVs as one transaction, so a failed upload costs nothing and a failed load
   leaves the previous rows in place. `COPY INTO` carries `FORCE = TRUE`: Snowflake otherwise skips
   a staged file it has loaded before, which emptied the tables on a re-seed.
4. **Counts what it loaded.** Each table's rows for the project are compared with the staged CSV.
   A mismatch fails the run; since the OMOP then holds rows, `ensure-seeded-snowflake` would skip
   it, so re-run `seed-omop-snowflake`.

Like the Postgres seed it keeps no record of what it loaded (FLIP#2111): `ensure-seeded-snowflake` first
asks whether `IMAGE_OCCURRENCE` holds a row (`--holds-data`, so a seeded trust downloads nothing), and a
`.data_version` bump is an explicit `seed-omop-snowflake`, which always seeds. A
`_FLIP_SEED_MARKER` table an earlier release created is no longer read and can be dropped.

Object names follow the epic #1589 naming contract: database `FLIP_TRUST_<CODE>`, schemas `OMOP`
and `STAGES`, stage `STAGES.SEED`, role `FLIP_<CODE>_OMOP_LOADER`, warehouse `FLIP_<CODE>_WH`.
Those objects are created by the Terraform root (FLIP#1581); this seeder only writes inside them,
and `USE ROLE` pins the loader explicitly so a connection with a broader default role still seeds
as the loader and nothing else. The read side is the separate SELECT-only
`FLIP_<CODE>_OMOP_READER`, granted by
[`trust/data-access-api/sql/snowflake_readonly_grants.sql`](../data-access-api/sql/snowflake_readonly_grants.sql).

`SNOW_CONNECTION` (required, no default) names a `snow connection add` entry; it is a connection
name, never a credential. The Snowflake node shape (FLIP#1582, `trust/deploy/snowflake/`) has no OMOP
seed target of its own: its operator runs these targets
(`docs/source/deploy-flip/deploy-flip-node-snowflake.rst`).

## Building the image

The image bakes the schema init chain (`files/`: schema DDL → primary keys →
indices → read-only users) plus the seed-time helpers
(`load_core_vocab.sh`, `constraints.sql`) into `postgres:17` — **no
vocabulary, no data**, so the build needs no credentials and is published by
CI (`docker_build_omop_db.yml`, test-gated like the other services). FK
constraints are deliberately **not** applied at init — data must load first
(see `apply-constraints` below).

```sh
cp .env.build.example .env.build   # local build credentials (gitignored)
make build                         # plain docker build — no data inputs
```

### The core vocabulary bundle

`vocab_aicentre_core_20240916` is an [OHDSI Athena](https://athena.ohdsi.org/)
vocabulary export (snapshot `v5.0 30-AUG-24`): nine tab-separated files
(~600 MB as the distributed zip, ~3.6 GB unpacked — a loader that unpacks
beside the zip needs ~4.2 GB of scratch space; the Kubernetes vocab-load Job
needs none, as it reads the ~3.6 GB folder staged onto the node in place —
`CONCEPT.csv` 819 MB, `CONCEPT_RELATIONSHIP.csv` 2.0 GB,
`CONCEPT_ANCESTOR.csv` 704 MB, `CONCEPT_SYNONYM.csv` 139 MB,
`DRUG_STRENGTH.csv` 159 MB, plus the small `CONCEPT_CLASS` / `DOMAIN` /
`RELATIONSHIP` / `VOCABULARY` tables) that
`load_core_vocab.sh` streams into the `omop` schema at seed time. It carries
**59 vocabularies** — the load-bearing ones for
FLIP's cohort queries and the licensing-relevant ones are:

| Vocabulary | Version in bundle | Licensing |
|---|---|---|
| SNOMED CT | 2024-02 Int / 2024-03 US / 2024-04 UK editions | Affiliate licence (SNOMED International / NHS) |
| LOINC | 2.77 | Regenstrief terms of use |
| Read v2 | NHS READV2 21.0.0 | NHS TRUD licence |
| dm+d | 2023-05-22 | NHS |
| ICD-10 | WHO 2021 release | WHO |
| ICD-9-CM / ICD-10-CM / ICD-10-PCS | v32 / FY2025 / 2024 | Public domain (US) |
| RxNorm / RxNorm Ext / NDC | 20240506 / 20240701 / 20240825 | UMLS terms (RxNorm) |
| OMOP structural vocabularies (Domain, Concept Class, Type Concept, Visit, ...) | — | Apache 2.0 (OHDSI) |

Because of the licensed entries the bundle is **never tracked in git**, never
part of the published image, and not fetchable in CI. You do not need it to build the image. You do need it to populate fresh datasets and to run the one-time `make load-omop-vocab` on any stack (see "Using the database (dev trust stacks)" above, including what happens if you skip it). Two ways to obtain it:

1. **AI Centre developers** — `AWS_PROFILE=dev make fetch-vocab-core`:
   downloads `s3://flip-lza-stag-aicentre/vocab/vocab_aicentre_core_20240916.zip`
   and unpacks it into `data/`. The `dev` profile is the `FLIPDeveloperAccess`
   role, which can read that prefix and nothing else; set it up as in
   [Step 3 of the local deployment guide](../../docs/source/deploy-flip/deploy-local-dev.rst).
   `VOCAB_S3_BUCKET=<bucket>` names another bucket. Each deploy environment reads
   from its **own** bucket (`AICENTRE_BUCKET_NAME`; no cross-account access) —
   when staging the zip in an env bucket, upload it with `--sse AES256`: the
   trust EC2 role has no `kms:Decrypt` on the buckets' default KMS keys.
2. **Anyone, under their own licences** — build an equivalent bundle from
   [OHDSI Athena](https://athena.ohdsi.org/): request an export containing the
   vocabularies in the roster above (SNOMED CT and LOINC require accepting
   their licences on Athena; the UK SNOMED / Read / dm+d editions come via
   [NHS TRUD](https://isd.digital.nhs.uk/)), then place the export's CSV files
   at `data/vocab_aicentre_core_20240916/`. Concept coverage may differ
   slightly from the org snapshot depending on release dates.

Either folder is what the Helm chart loads too: `make -C trust/deploy/helm download-vocab` runs
route 1 for you, and `make -C trust/deploy/helm stage-vocab KIT=<CODE> HUB=<env> VOCAB_DIR=<folder> KUBE_CONTEXT=<ctx>` puts the folder
on the node (chart README, "OMOP core vocabulary").

### The DICOM vocabulary bundle

`vocab_dicom_paulnagy_20260109` (loaded at populate time by
`load_dicom_vocab.py`) is an exact, byte-for-byte copy of four files from the
Apache-2.0 [DICOM2OMOP](https://github.com/paulnagy/DICOM2OMOP) project's
`files/OMOP CDM Staging/` directory as of upstream commit `1ef3354`
(2026-01-08, "Update notebook with new numbering and regenerate tables"):
`omop_table_staging_v5.csv`, `cs_values_maps_to.csv`,
`cs_values_maps_to_value.csv`, and `part3_to_part16_relationship_via_CID` —
the last converted from the upstream pickle to CSV when the bundle was
published to the Hugging Face dataset, so the loader deserialises no pickles.
It is NEMA PS3-derived and freely redistributable; `make fetch-vocab-dicom`
fetches it anonymously.

## Populating (the canonical dataset and N-trust splitting)

The synthetic mock rows live as **one canonical CSV dataset** on the public
Hugging Face dataset at `omop-csv/<project>/` — one copy, read at the data-version
tag pinned in `trust/.data_version` (`HF_TRUST_DATA_REVISION` overrides, e.g.
`main` for tables uploaded but not tagged yet). Every row carries a `source_trust`
column — the trust it belongs to, decided by the dataset's own generator — and
standing up N trusts is a deterministic split (`src/omop_db_tools/dataset.py`):

- `source_trust` (default): partition by that column. The partition is *data*:
  explicit, inspectable, versioned with the dataset, and the per-project DICOM
  sets are keyed on it too (`trust/orthanc/seed_orthanc.py`), so a trust's OMOP
  rows and the studies in its PACS agree by construction. Any trust count the
  column carries.
- `modulo`: partition by `person_id % NUM_TRUSTS` — for a dataset that carries
  no partition column, and only then: it ignores whatever the generator decided.

```sh
uv sync
make up-build                        # builds if needed, then starts the two build DBs
make populate                        # core vocab + DICOM vocab + each trust's dataset slice
make apply-constraints               # FK constraints go on AFTER the load
```

`up-build` creates the bind-mount sources (`volumes/Trust_<N>/db_data`) as the invoking user
before starting anything: left to Docker, a missing source is created by the daemon as root, and
the invoking user can then neither reuse nor remove it. A `volumes/` you cannot write to fails that target loudly,
with the `chown` to run.

Populating runs from the host and needs `psql`/`pg_isready`
(postgresql-client). The shipped build stack is **two-trust**: `NUM_TRUSTS` /
`PARTITION` thread through to the split tooling, but standing up more than two
trusts additionally needs an `omop-db-trust<N>` service in `compose.yml` and
an `OMOP_DB_PORT_TRUST_<N>` in `.env.build` — `make populate NUM_TRUSTS=3
PARTITION=modulo` fails fast until they exist (and `modulo` implies
regenerating the matching imaging data).

`populate` and `seed-omop` are the same loader (`omop_db_tools.import_tables`) with different defaults:

- `populate` passes `--clean all` (empty build databases).
- `seed-omop` uses the default `--clean projects`. `CLEAN=all` overrides it. You need that once when a project is re-cut and all its person ids change (e.g. spleen at the FLIP#1221 cut), because `projects` deletes by the *new* ids and would leave the old rows behind.
- `seed-omop` fetches the published tables at the pinned tag (`fetch-dataset --projects $(PROJECTS)`). `CANONICAL_DIR=<dir>` loads a local canonical tree instead (`<dir>/<project>/<table>.csv`, what `omop_db_tools.dataset build` writes). This is how a project is proven on a running trust before its data version is tagged (`make -C fl-tutorials seed-brain-mri KIT=<CODE>`).
- `unseed-omop` (`import_tables --remove-only`) is the surgical reverse: it deletes the listed projects' rows by the person ids in the given tables and loads nothing. Point it at the cut the trust actually holds, e.g. `HF_TRUST_DATA_REVISION=20260911`.
- `remove-stray-studies` (`import_tables --remove-strays`) deletes the persons holding the listed projects' studies (matched by `accession_id`) under person ids the projects' tables do not give, and loads nothing. Those are rows another loader wrote, so no person-id clean finds them: the Ark+ rows the pre-FLIP#2084 loader put on AICP and BDMS. `DRY_RUN=1` only counts. Run it from the trust: `make -C trust remove-stray-studies KIT=<CODE> PROJECTS=arkplus_project DRY_RUN=1`.

### Publishing the image and the canonical tables

To publish the image manually (CI normally does this): `make push`
(GHCR write access required; `OMOP_DB_TAG` overrides the tag, and the target
asks for confirmation — CI publishes `:latest` only from `main`, so an
unqualified push repoints the "newest release" pointer at a local build).

The canonical dataset is regenerated from per-trust CSV exports with
`uv run python -m omop_db_tools.dataset build --trust-dirs <dir1> <dir2> --dest <out>`
and published as part of a new data version — one commit on the dataset that
replaces `omop-csv/<project>/`, plus a tag — then `trust/.data_version` is
bumped to that tag (`make -C trust publish-trust-data VERSION=… OMOP_CSV=<out>`).
The previous version's bytes remain at the previous tag; nothing is copied or renamed.

## Other Make targets

| Target | What it does |
| --- | --- |
| `make fetch-dataset` | Download the canonical OMOP tables (`omop_db_tools.dataset fetch`) at `HF_TRUST_DATA_REVISION` into `data/canonical/`. A prerequisite of both `populate` and `seed-omop`; run it alone to prime the cache or to inspect the tables. |
| `make down-build` | `docker compose down --remove-orphans` on the two build databases started by `up-build`. Leaves `volumes/Trust_<N>/db_data` in place. |
| `make shell` | `docker exec -it` a `/bin/bash` in the running `omop-db` container, found by `docker ps -qf "name=omop-db"`. That filter is a substring match with no project scoping, so it only works while exactly one container matches: with two dev trusts up it substitutes both IDs and `docker exec` fails. Use `docker exec -it trust<N>-omop-db-1 /bin/bash` (the compose-project name) on a multi-trust host. |
| `make lint` / `make mypy` | Ruff and mypy over the populate tooling (aliases for `local_lint` / `local_mypy`). |
| `make test` / `make unit_test` / `make local_test` | All three are the same target: ruff + mypy + the pytest suite with coverage + `tests/test_load_core_vocab.sh` (bash, driving `files/load_core_vocab.sh` against a stubbed `psql`). No Postgres, no Docker. |

## Further Reading

- [Trust deployment overview](../README.md)
- [Contributing & Development Guide](../../CONTRIBUTING.md)
