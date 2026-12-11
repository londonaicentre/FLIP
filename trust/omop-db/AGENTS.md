# AGENTS.md — trust/omop-db

## What this directory is

Two halves of one pipeline (merged from the retired private `flip-omop-db` repo, FLIP#834):

1. **Image build source** for `ghcr.io/londonaicentre/omop-db`: `Dockerfile` on `postgres:17` bakes the
   `files/` init chain (create `omop` schema → OMOP CDM 5.4 DDL → primary keys → indices → read-only
   roles) plus the seed-time helpers (`load_core_vocab.sh`, `OMOPCDM_postgresql_5.4_constraints.sql`). It also
   still bakes `unzip` and Debian's `awscli` (FLIP#1721) for the k8s vocab-load Job's in-cluster S3 fetch, which
   FLIP#923 removed: that Job now reads an unpacked folder from the node and reaches no host, so nothing in the
   chart uses them. The image is
   **vocab-free** (FLIP#842) — nothing licensed in any layer — so it is published by CI
   (`docker_build_omop_db.yml`, gated on the "Trust - OMOP DB CI" test workflow like the other
   services). FK **constraints are deliberately absent from init** — they are applied only AFTER data
   load (loading after constraints fails).
2. **Seed loaders** for the dev trust stacks (FLIP#1187): the container initialises an empty schema on
   `volumes/Trust_<N>/db_data` (which `trust/deploy/compose/compose_trust.<env>.yml` mounts) and
   `omop_db_tools.import_tables` then loads this trust's `source_trust` slice of the published
   per-project tables (`omop-csv/<project>/`, fetched anonymously from the public HF dataset
   `londonaicentre/trust-data` at the tag pinned by `trust/.data_version`). Bring-up downloads no
   pgdata snapshot — `make -C trust up-trust` runs the seed.

`compose.yml` here is the **standalone build/populate stack** (one empty DB per trust + opt-in pgadmin
profile; config from gitignored `.env.build`), NOT the runtime trust stack.

## The vocabulary seeding model (FLIP#842/#843)

No published artifact (image, HF dataset) carries the licensed core vocabulary. Every
environment loads it ONCE into the running database via `files/load_core_vocab.sh` (client-side
`COPY FROM STDIN` over TCP — no mounts, no server-side files; idempotent via core-aware guards that
tolerate the DICOM vocab the seed has already loaded). Each table loads in one transaction that drops
its plain indexes, copies, and rebuilds them from their catalog definitions: a COPY into the indexed
`concept_relationship` took over five hours on a spinning disk. An interrupted load rolls back with its
indexes intact, and the table is locked against readers until it commits:

- **Dev**: `make load-omop-vocab [OMOP_DB_PORT=5436]` (after the stack is up and seeded). Cohort
  queries joining `omop.concept` return nothing until this runs.
- **EC2**: the `flip_omop_vocab` Ansible role (part of the EC2 root's `make seed`; throwaway container on
  loopback port 15499; kit credentials passed by that root's Makefile).
- **Kubernetes**: the chart's `omop-vocab-load` post-install/post-upgrade hook Job
  (`omopDb.vocabLoad.hostPath`: the unpacked bundle staged onto the node with the chart's
  `stage-vocab`, loader + constraints from the image; no S3 fetch since FLIP#923). The hook runs on
  every upgrade, so it is on the critical path of each one (a failed hook fails the release): it asks
  the database first and, with the vocabulary loaded, reads nothing from the folder and only re-applies
  the constraints. The folder is needed for the first load only, and the volume is
  `DirectoryOrCreate` so a folder removed afterwards (or a rebuilt node) does not hold the pod.
  On a multi-node cluster `omopDb.vocabLoad.nodeSelector` pins the Job to the node holding it.

## Load-bearing facts

- **`trust/.data_version` is THE pin and must not move**: one value for the OMOP and Orthanc mock
  data together, a git tag on `londonaicentre/trust-data` (the dataset holds one copy of every artefact
  at an unversioned path; consumers fetch `resolve/<tag>/<path>`). `trust/.data_manifest.json` beside it
  holds the tag's commit and each file's sha256: a fetch at the pin resolves at that commit and refuses
  other bytes. The pin's path is hardcoded in
  `trust/deploy/terraform/aws/ec2/Makefile` (→ Ansible `-e trust_data_version=`, which `trust/seed_trust.sh`
  receives), this Makefile, `seed_orthanc.py`, the spleen uploader and `fl-tutorials/datasets/Makefile`; the
  Helm chart carries the same value as
  `trustData.version` (`TRUST_DATA_VERSION` in `generate_values.py`). Publish with
  `make -C trust publish-trust-data VERSION=<tag> …`, then bump the pin. Never upload a versioned
  filename or `omop-csv/<v>/` directory again.
- **Vocabulary licensing**: the core vocab bundle — an OHDSI Athena export, 59 vocabularies incl.
  SNOMED CT, LOINC, Read, dm+d (roster + versions in README "The core vocabulary bundle") — is licensed
  material: `data/` is gitignored and must never be committed or published. Acquisition: org members via
  `AWS_PROFILE=dev make fetch-vocab-core` from `s3://$(VOCAB_S3_BUCKET)/vocab/` (default
  `flip-lza-stag-aicentre`; the `dev` profile is the read-only `FLIPDeveloperAccess` role, FLIP#1623); external users self-serve an equivalent export from OHDSI Athena under their own licences.
  The DICOM vocab (byte-identical to DICOM2OMOP `files/OMOP CDM Staging/` @ upstream `1ef3354`, Apache
  2.0, pickle converted to CSV) is freely redistributable: it lives on the HF dataset, and the seed loads it
  before the OMOP rows.
- **Read-only roles are a security boundary**: `files/create_readonly_users.sql` creates
  `omop_readonly_base` + `data_analyst_reader` (SELECT-only, explicit REVOKEs) — the database half of
  data-access-api's SQL-injection defence-in-depth (`data_access_api/services/cohort.py`). It also
  sets `default_transaction_read_only` for the reader and revokes from `PUBLIC` what a SELECT-only
  grant leaves in place: `TEMPORARY` on the database and `EXECUTE` on `query_to_xml*`, `lo_*`,
  `set_config`, `pg_sleep*`, advisory locks, `pg_notify`, `pg_cancel_backend` / `pg_terminate_backend`;
  and `CONNECT` + `TEMPORARY` on every OTHER database of the cluster (`postgres`, `template1`), so the
  reader logs in to the OMOP database only. Any new non-superuser role for this cluster needs explicit grants.
  The file runs at first initdb on Compose, at every pod start on Kubernetes, and again from
  `make -C trust upgrade-trust` / `omop-db-roles`, so every statement in it must stay re-runnable. The analyst
  password is NOT in the image — it is set at first init from `DATA_ACCESS_POSTGRES_PASSWORD` and lives
  in the pgdata volume; rotate via `ALTER ROLE` + kit update, or re-initialise the trust's data dir
  with the new kit value (see CONTRIBUTING.md).
- **Canonical dataset + N-trust split** (`src/omop_db_tools/dataset.py`): mock rows are ONE dataset on
  HF (`omop-csv/<project>/`, read at the pinned tag), each row carrying `source_trust` — the trust it
  belongs to, decided by the dataset's generator. Partition modes: `source_trust` (default) and `modulo`
  (`person_id % N`, only for a dataset with no partition column). The partition is *data*, and the
  per-project DICOM sets are keyed on the same column, so OMOP and PACS agree by construction (#1100).
  All tables carry `person_id`, so person-level partitioning preserves referential integrity.
  `CANONICAL_TABLES` is in FK-safe order — loads as listed, cleans reversed — because the seed path
  targets a constrained, vocab-loaded running trust.
- **Seeding a running trust** (#1100): `make -C trust seed KIT=<CODE> PROJECTS="…"` loads the listed
  projects' rows (`import_tables --clean projects`, by the projects' own `person_id`s — Synthea rows
  and other projects untouched, one transaction per project) and their DICOMs (`orthanc/seed_orthanc.py`)
  into that trust, selected by `source_trust == SOURCE_TRUST` (the kit's, else `FL_KIT_SLOT_NUMBER` wrapped
  round the dataset's `NUM_TRUSTS` partitions: slot 3 of two gets 1, FLIP#2234). Same lifecycle as
  `load-omop-vocab`: idempotent, persists in the bind-mounted volume. `up-trust` runs it at bring-up
  (`make -C trust ensure-seeded`, #1187) on the empty database the container initialises, and only
  there: it asks `omop.image_occurrence` for a row, so a later `up` skips a seeded trust and a
  `.data_version` bump is an explicit `make -C trust seed … CLEAR=1` (FLIP#2111; no marker file).
  `load-dicom-vocab` runs first (skipped when present — its
  relationship rows have no unique key). `populate` is the same loader with `--clean all`
  (`seed-omop CLEAN=all` does the same on a running trust — the one-time move off a re-cut project
  whose person ids all changed). `seed-omop CANONICAL_DIR=<dir>` loads a local canonical tree
  instead of fetching the tag (#1221): spleen and brain_mri regenerate their DICOMs locally and are
  seeded from `make -C fl-tutorials seed-<dataset> KIT=<CODE>`, both halves local. `unseed-omop` (`import_tables --remove-only`) deletes
  the listed projects' rows by the person ids in the given tables and loads nothing — the surgical
  move off a re-cut project (point `HF_TRUST_DATA_REVISION` at the cut the trust holds).
  `remove-stray-studies` (`import_tables --remove-strays`, FLIP#2084) deletes the persons holding a
  project's studies (by `accession_id`) under person ids its tables do not give — rows another loader
  wrote, which no person-id clean reaches; `DRY_RUN=1` only counts.
- **Seeding a Snowflake trust** (#1580): `omop_db_tools.snowflake_seed` is the twin of `import_tables`,
  reached by `make -C trust/omop-db seed-omop-snowflake KIT=<CODE>` (and `ensure-seeded-snowflake` /
  `unseed-omop-snowflake`). Same canonical source, same `source_trust` selection (it calls
  `dataset.split_for_trust`, it does not reimplement it); the load is an internal stage PUT + `COPY INTO`,
  and `ensure-seeded-snowflake` asks first (`snowflake_seed --holds-data`, before any download) and seeds
  only an OMOP with no `IMAGE_OCCURRENCE` row, as on Postgres (FLIP#2111). The OMOP tables are **translated from
  `files/OMOPCDM_postgresql_5.4_ddl.sql`** by `snowflake_ddl.py`, never maintained separately, and
  `tests/unit/test_snowflake_ddl.py` fails if a table is missed. The DICOM vocabulary is loaded first and
  skipped when present. Everything runs through `snow sql --stdin` as `FLIP_<CODE>_OMOP_LOADER` (role pinned
  by `USE ROLE`); `DRY_RUN=1` prints the SQL and executes nothing. Object names follow the epic #1589
  contract. The loader lives here, not in `trust/deploy/snowflake/` (#1582), so the fetch and the split
  have one implementation; a Snowflake node runs these targets directly.
- **Synthea EHR cohort** (`src/omop_db_tools/synthea_ehr.py`, `make load-synthea-ehr`; on a site's trust
  `make -C trust load-synthea-ehr KIT=<CODE>`, which hands it the kit's OMOP login and port and the
  trust's `SOURCE_TRUST` as `TRUST_INDEX`, FLIP#2107 — this directory's Makefile alone falls back to the
  GSTT dev template's credentials): the populate
  side of the EHR risk-prediction tutorial. The shipped mock OMOP has NO `condition_occurrence`
  rows, so that tutorial's `query.sql` returns nothing until this loads the synthetic 29,028-person
  Synthea cohort (`omop-csv/synthea_ehr_project` on `londonaicentre/trust-data` at the pinned data
  version, anonymous HTTPS, ~120 MB, downloaded at run time, never committed; six tables: persons,
  conditions, visits, observations, measurements, deaths) into a running DB, each file checked
  against the manifest's sha256 like the seeders' (`SYNTHEA_EHR_BASE_URL=` loads from elsewhere,
  unchecked). Synthea ids are
  shifted by `PERSON_ID_OFFSET` so they never collide
  with the imaging cohorts' keys at INSERT time (the per-trust split is taken on the raw id before
  the shift, and the raw id is kept in `person_source_value` — never re-derive a trust from a
  shifted id) — but that offset is not what makes reloading safe: imaging `person_id` is
  `person_id(PatientID)`, the first 9 digits of a real NHS number, so it scatters across
  the whole 9-digit range rather than staying "small", and a plain id-range delete silently destroys
  imaging persons (and, via `ON DELETE CASCADE`, their `image_occurrence`/`procedure_occurrence`
  rows) that happen to land above the threshold — confirmed live at ~10% of one trust's imaging
  cohort per reload before this was fixed. `clean_reserved_band` therefore deletes by
  **provenance**: only rows whose `person_source_value` carries this loader's `synthea-` prefix are
  ever removed, never by `person_id` range. The tutorial's `query.sql` scopes to persons that HAVE a
  condition — i.e. exactly these rows. FK-safe: `gender_concept_id` keeps Synthea's standard
  8507/8532 (`query.sql` reads it), every other `*_concept_id` is zeroed to `0` ("No matching
  concept"), conditions match on the `condition_source_value` SNOMED string. Idempotent; unit-tested
  in `tests/unit/test_synthea_ehr.py`.
- **ADNI biomarker cohort** (`src/omop_db_tools/adni_cohort.py`, `make load-adni-cohort`): the populate
  side of the biomarker causal-discovery tutorial on a LOCAL dev stack. Downloads nothing — ADNI is
  access-controlled, so it reads the licence holder's own converted cohort
  (`fl-tutorials/data/ad_biomarkers/dataframe.csv`, from `make -C fl-tutorials convert-adni-cohort`) and
  appends this trust's `person_id`-modulo slice as `person` / `measurement` / `observation` rows, ids
  shifted to `PERSON_ID_OFFSET` (1.2e9, clear of the imaging and Synthea bands), reloads deleting by
  provenance (`person_source_value` `adni-cohort-…`). Never point it at a shared or published trust.
- The populate scripts run on the **host** against published ports (`OMOP_DB_HOST` defaults to
  localhost) and need postgresql-client (`psql`/`pg_isready`).

## Commands

```bash
make load-omop-vocab [OMOP_DB_PORT=5436]  # seed the licensed vocab + constraints into a running trust DB
make load-dicom-vocab [OMOP_DB_PORT=5436] # the Apache-licensed DICOM vocab (anonymous HF fetch); no-op when present
make load-adni-cohort TRUST_INDEX=1 OMOP_DB_PORT=5434  # biomarker causal-discovery tutorial: load the user's
                                    # OWN converted ADNI cohort (fl-tutorials/data/ad_biomarkers/dataframe.csv,
                                    # from `make -C fl-tutorials convert-adni-cohort`) into a LOCAL trust DB —
                                    # nothing downloaded, nothing ADNI-derived may reach a shared trust
make load-synthea-ehr TRUST_INDEX=1 OMOP_DB_PORT=5434  # EHR risk-prediction tutorial: load public
                                    # Synthea persons and their records into a running trust DB
                                    # (once per trust; downloads ~5MB from AWS Open Data at run time)
cp .env.build.example .env.build    # once, before any build-pipeline target
make build                          # plain docker build — no data inputs, no credentials
make up-build / down-build          # the standalone per-trust build DBs
make populate [NUM_TRUSTS=N PARTITION=modulo]  # core vocab + DICOM vocab + N trust slices (shipped
                                               # stack is two-trust; N>2 needs a compose service + port)
make populate CORE_VOCAB=0          # skip the licensed core vocab (then skip apply-constraints!)
make seed-omop TRUST_INDEX=2 OMOP_DB_PORT=5436 PROJECTS="…"  # seed a RUNNING trust; normally via `make -C trust seed KIT=…`
make apply-constraints              # AFTER a full populate
make push [OMOP_DB_TAG=...]         # manual publish escape hatch (CI publishes normally); confirms first
make local_test                     # ruff + mypy + pytest tests/unit + tests/test_load_core_vocab.sh (no DB needed)
```

## Conventions

- uv project `omop-db-tools` (`src/omop_db_tools/` layout); registered in root `Makefile` `UV_PROJECTS`
  and the `uv-lock` pre-commit hooks. Tests live in `tests/unit/` (plus the stubbed-psql bash
  `tests/test_load_core_vocab.sh`) — anything touching a real
  Postgres belongs in `tests/integration/` (none yet).
- SQL identifiers interpolated into statements must pass `import_tables.validate_identifier`.
- The vocab/dataset bundles under `data/` and the build env (`.env.build`) are gitignored — keep it
  that way.
