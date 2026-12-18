# AGENTS.md — flip-api (Central Hub API)

## Service Overview

Central Hub REST API. FastAPI + psycopg2 + SQLModel (sync sessions). Handles user auth (Cognito; Keycloak in development), project management, trust coordination, FL run orchestration, cohort queries, file management, and scheduling.

## Key Files

| File | Purpose |
|------|---------|
| `src/flip_api/main.py` | FastAPI app factory, middleware, router registration |
| `src/flip_api/config.py` | Pydantic settings, env var loading |
| `src/flip_api/db/database.py` | SQLModel sync `Session` via `get_session()`; lazily-built engine; IAM auth `do_connect` hook in prod (FLIP#2456); `with Session(...)` block load-bearing on error paths (FLIP#773) |
| `src/flip_api/db/models/main_models.py` | SQLModel ORM: Project, Trust, Model, File, etc. |
| `src/flip_api/db/models/user_models.py` | User, Role, Permission models |
| `src/flip_api/db/seed/` | DB seed data: roles, permissions, FL kit slots, FL scheduler, banners |
| `src/flip_api/db/migrations/` | Alembic migrations (`env.py`, `versions/`); `alembic.ini` at the service root. **Alembic owns the schema** |
| `src/flip_api/domain/schemas/` | Pydantic request/response schemas |
| `src/flip_api/domain/interfaces/` | Repository interfaces (Dependency Inversion) |
| `src/flip_api/auth/` | Provider-agnostic auth (FLIP#919): `token_verifier.py` (one generic OIDC verifier; per-backend `TokenRules` for Cognito and Keycloak), `dependencies.py` (`verify_token` + the MFA gate + `require_provisioned_user`: a signed token is accepted only for a subject with a `UserProfile` or `UserRole` row, so an identity-provider account the hub never invited gets 403; the Cognito pool also sets `allow_admin_create_user_only`; and `require_enabled_account`: tokens are verified offline and outlive a disable by up to their lifetime, so both token dependencies ask the provider's `is_enabled` (a yes cached 60 s per process, emptied by `set_enabled`, which also signs the user out at the provider) and answer 401 for an account disabled, or removed, at the provider), `identity/` (the `IdentityProvider` seam — `base.py` interface, `cognito.py`, `keycloak.py`, `http.py` the one error→status translation, `factory.py` selects by `AUTH_BACKEND`), access manager, trust auth, `job_callback.py` (the fl-server's status/log/metric callbacks and its results upload, `private_services/results_upload.py`, which presigns one multipart part at a time for `<model_id>/<file>.zip` so the fl-server holds no object-store credentials; the upload handle it returns is the upload id, file name and declared size sealed with `utils/encryption.py` under a per-model context, so later calls act only on an upload the hub started for that model and only within the declared size, capped by `MAX_RESULTS_FILE_BYTES` (default 50 GiB), one upload per model at a time: the calling job's own credential, hashed on `fl_job.credential_hash`, matched to the model in the path while that job is still reporting — IN_PROGRESS, or newest-and-COMPLETED with the model in ERROR, since Flower trains on after a client error; every refusal is one 403) |
| `src/flip_api/scripts/` | Trust registration + deletion CLIs (`register_trust.py`, `delete_trust.py`), FL-API-key + trust-key + XNAT-credential generation, demo user seeding (`create_demo_users.py`), cohort-snapshot backfill (`backfill_cohort_snapshots.py`), env utils |

## Service Modules

| Module | Purpose |
| -------- | --------- |
| `user_services/` | Register, authenticate, update/delete users, roles, permissions |
| `project_services/` | Project CRUD, approval workflows |
| `model_services/` | ML model management, metrics, logs, approvals |
| `fl_services/` | FL training initiation, status, stop, quiesce status, job scheduling |
| `trusts_services/` | Trust registration, health checks, imaging creation, kit download (`trust_kit.py`: `GET`/`POST /trust/{trust_id}/kit`, `POST /trust/{trust_id}/kit/rotate`, FLIP#1852) |
| `cohort_services/` | Cohort query submission, results retrieval |
| `file_services/` | S3 model-file upload/download, plus the scan-and-promote pipeline (`services/malware_scan_service.py`) that gates the `uploaded/` → `scanned/` quarantine boundary (#52) |
| `private_services/` | Trust-to-hub internal endpoints (tasks, cohort results) and the FL server's callbacks (logs, metrics, status, results upload) |
| `site_services/` | Site configuration, details |
| `role_services/` | Role CRUD |
| `scheduler/` | APScheduler background jobs (FL job pickup and watchdog, fl-api keep-alive, imaging re-import, stale-task recovery, malware-scan reconcile sweep, staged trust-key expiry, daily access-request summary) |
| `utils/` | Cross-cutting helpers: `s3_client.py` (presigned POST/GET, `MAX_PRESIGNED_URL_TTL_SECONDS` clamp), `email_sender.py::send_templated_email` (SES/console dispatch, secret redaction), `encryption.py` (the AES-256-GCM envelope, the same file in the trust APIs; the repo root's `scripts/check_encryption_sync.sh` checks it) and `aes_key_source.py` (where the key comes from: Secrets Manager in production, else `AES_KEY_BASE64`), `user_roles.py` (role/permission lookups + validation) |

## Commands (from `flip-api/`)

```bash
make test          # ruff + mypy + pytest (unit + integration)
make unit_test     # ruff + mypy + the unit tests
make integration_test  # ruff + mypy + the integration tests (a throwaway Postgres via Testcontainers)
make local_test    # Tests without Docker (same suite as unit_test)
make lint          # ruff check --fix (this host's venv)
make mypy          # mypy type check (this host's venv)
make build         # docker compose build
make up            # Start flip-db then flip-api
make down          # Stop flip-api then flip-db
make migrate       # alembic upgrade head (apply migrations)
make migration MESSAGE="..."   # autogenerate a revision from the model diff (flip-db must be up)
make migration_downgrade       # alembic downgrade -1
make migration_history         # alembic history
make migration_current         # alembic current
make demo_video    # record the end-to-end demo video against the running stack (tests/demo_video.py; DEMO_ARGS=...)
make create_demo_users         # provision the demo users in the identity provider (DEMO_*_PASSWORD from env; restart flip-api after)
make seed_demo_projects        # seed the curated radiology catalogue (EXTRA_ARGS="--cleanup" removes it)
make backfill_cohort_snapshots # queue PERSIST_COHORT for approved projects with no snapshot record (EXTRA_ARGS="--dry-run")
```

## Conventions

- FastAPI `Depends()` for DI. Repository pattern in `domain/interfaces/`.
- Sync SQLModel `Session` via `get_session()` dependency (`db/database.py`); the `with Session(...)` context is load-bearing on FastAPI error paths — a bare `yield` + `session.close()` strands the connection `idle in transaction` (FLIP#773).
- DB schema is owned by **Alembic** (`db/migrations/`), not `SQLModel.metadata.create_all`. The entrypoint runs `alembic upgrade head` before seeding at boot (fail-fast). Every schema-affecting change to `db/models/*.py` must ship a revision — the integration drift guard (`tests/integration/test_migrations.py`) enforces it. Native-PG-enum gotcha: `ALTER TYPE … ADD VALUE` needs `op.get_context().autocommit_block()`, and downgrades dropping an enum-typed table must `DROP TYPE`.
- pytest + factory_boy for test data. Fixtures in `conftest.py`.
- Ruff config (`[tool.ruff.lint]`, `preview = true`): line-length 120, select I/F/E/W/PT + UP006/UP007/UP035/UP042/UP045 (`UP042` enforces `StrEnum` over the legacy `(str, Enum)` pattern).
- All tests in `tests/unit/` and `tests/integration/`.

- Dependency injection: FastAPI `Depends()`. DB: sync SQLModel `Session` via `get_session()` — the `with Session(...)` block is load-bearing on error paths (FLIP#773). Prod authenticates to RDS with a per-connection IAM token (SQLAlchemy `do_connect` hook, passwordless engine URL).

## End-to-End Smoke Test

`make e2e_smoke` (from root) drives a full project lifecycle against an **already-running stack**: create project → submit cohort query → wait for image pull → run FL training → download results. It is the scripted form of the manual UI sanity-check and is **not run in CI**. Long-running (image pull + FL training) — run it in the background.

Prerequisites:
- Stack up via `make up` (central hub + trusts + XNAT) with trusts registered; Orthanc PACS seeded with DICOM data so image pull has something to pull.
- No smoked trust has a Trust Admin (FLIP#1258): the smoke approves as the hub admin, and a trust with a Trust Admin refuses the hub, so the whole approve call answers 403.
- The tutorial files are in-tree at `fl-tutorials/<backend>/` (FLARE and Flower both migrated from the legacy fl-base repos).

Defaults track `FL_BACKEND` (default `nvflare`): `MODEL_FILES_DIR` and `QUERY_FILE` point at `fl-tutorials/nvflare/image_classification/xray_classification/`. For Flower, they point at the in-tree `fl-tutorials/flower/image_classification/xray_classification/`. Common overrides:

```bash
make e2e_smoke FL_BACKEND=flower                               # use the Flower tutorial
make e2e_smoke MODEL_FILES_DIR=/path/app QUERY_FILE=/path/q.sql
make e2e_smoke EXTRA_ARGS="--abort-midway"                     # exercise the FL stop-training path
make e2e_smoke EXTRA_ARGS="--image-pull-threshold 0.5 --image-pull-timeout 1200"
make e2e_smoke EXTRA_ARGS="--project-id <UUID>"               # reuse an approved project (see below)
make e2e_smoke EXTRA_ARGS="--trusts GSTT"                     # subset of trusts (codes/names, comma-separated);
                                                              # a registered-but-offline trust does not block the run
make e2e_smoke EXTRA_ARGS="--gpus 0"                          # the run's GPUs per trust (FLIP#70); omitted, the
                                                              # job's meta.json resource_spec or the FL API default
```

**Second instance (FLIP#1604).** The smoke runs host-side, so it finds its hub from the env file, not compose:
`BASE_URL` takes `API_PORT` and the dev `KEYCLOAK_PUBLIC_URL` takes `KEYCLOAK_PORT`, the same variables the
compose publishes them on. `make e2e_smoke FLIP_INSTANCE=b MAIN_ENV_FILE=.env.b.development` therefore smokes
stack `b`, not the default one; explicit `FLIP_E2E_BASE_URL` / `KEYCLOAK_PUBLIC_URL` still win. The first lines
printed name the target hub and the sign-in URL — check them on a shared host.

The `--project-id <UUID>` override (printed as `project_id=<UUID>` at the start of any run) reuses an
existing approved project: it skips cohort submission + approval and jumps straight to model
create → upload → train → download. The image-pull wait still runs but returns immediately when the
studies are already pulled — so it lets you iterate on training/app code (and re-run after an upload
or fl-api change) without re-creating the project and re-pulling DICOM (~6 min/backend) each time.

**Smoking the spleen segmentation app requires a data-enrichment step (it needs labels).** *Data enrichment*
is the platform stage where a model developer adds whatever an app needs on top of the pulled imaging data in
XNAT (`docs/source/user-guides/user-data-enrichment.rst` — a project cannot start training until enrichment is
confirmed complete, even when nothing was added).

**Which supervised apps need it:** only those whose labels are **not in OMOP**. A segmentation mask is a 3D
volume with nowhere to live in the cohort query, so the spleen apps
(`fl-tutorials/flower/image_segmentation/3d_spleen_segmentation*`, `fl-tutorials/nvflare/image_segmentation/3d_spleen_segmentation`) pair each converted `input_*.nii.gz` with a sibling
`label_*.nii.gz` that has to be uploaded to XNAT. The xray classification tutorial is the counter-example: its
labels *are* in OMOP, projected as dataframe columns by `query.sql` (`image_feature` → `observation`), and it
needs no enrichment. Skip a required enrichment and the smoke pulls, converts, starts training and then fails
with `No image/label pairs found: N image(s) …, none with a matching label_*.nii.gz` — which names the actual
cause. (Older app copies die with torch's opaque `num_samples=0` instead.)

`e2e_smoke` has a hook for exactly this: `--data-enrichment-cwd` + `--data-enrichment-cmd` run a shell command
**between the image pull and training**, with `FLIP_PROJECT_ID` exported. Since FLIP#776 the spleen uploader is
in-tree at `fl-tutorials/datasets/spleen/upload_spleen_labels_to_xnat.py` (the shared dataset-tooling tree)
— **no private repo required**. It resolves each trust's XNAT project by `secondary_ID == <FLIP project_id>`,
fetches the accession→MSD-case mapping at run time from the public `londonaicentre/trust-data` dataset
(`omop-csv/spleen_project/image_occurrence.csv` at the pinned data-version tag, which also carries `source_trust`), and writes each
label into the scan's existing `NIFTI` resource, renaming `input_` → `label_`. The XNAT protocol work lives in
`flip.xnat` (`flip-utils/flip/xnat/`), also exposed as the `flip-xnat` CLI.

**Enrich every trust, not one.** Each trust's XNAT holds only its own studies, so a trust left without
labels takes the run down at the zero-pairs guard. One invocation covers the roster: pass a
space-separated `XNAT_URLS` (credentials from `XNAT_USER`/`XNAT_PASS`) or repeat `XNAT_CREDENTIALS_FILES`
for per-trust logins. The whole mapping goes to every server and each ignores the others' studies, so no
per-trust splitting is needed. A run that resolves **no** destination anywhere exits non-zero, so the
smoke cannot walk past a wholly-skipped enrichment into a doomed training run (`--allow-no-op`
opts out). `TRUST=N` filters by the OMOP `source_trust` column (1=GSTT, 2=KCH) and is rarely needed —
note that is the OMOP partition, **not** the FL kit slot of the same `Trust_N` name.

Prereqs: `make -C fl-tutorials download-spleen-data NUM_CASES=41` (a smaller download enriches only part
of the cohort — the command warns, naming the missing cases) and `XNAT_USER`/`XNAT_PASS`. Standalone,
outside the smoke:

```bash
make -C fl-tutorials upload-spleen-labels FLIP_PROJECT_ID=<uuid> \
  XNAT_URLS="http://127.0.0.1:18105 http://127.0.0.1:18107" DRY_RUN=1   # then drop DRY_RUN
```

The mapping is cached beside the labels dir (so a re-run needs no huggingface.co egress) and
`HF_TRUST_DATA_REVISION=<sha|main>` overrides the dataset revision, which defaults to the tag in
`trust/.data_version`. The uploader speaks REST to XNAT, so those URLs carry each trust's xnat-web
**loopback port** — 18105 (GSTT) and 18107 (KCH), plain HTTP bound to 127.0.0.1, each `XNAT_WEB_PORT`
+ 10000 unless the kit sets `XNAT_LOOPBACK_PORT`. `XNAT_WEB_PORT` (8105, 8107) is HTTPS under the
trust's own CA since FLIP#2524. Not 8104/8106, which are the DICOM SCP receiver ports: dialling those
reaches a DIMSE listener and hangs rather than refusing the connection.

Through the smoke, `make -C flip-api e2e_smoke_spleen` (or `e2e_smoke_spleen_evaluation`) carries the
in-tree command already, targeting both dev trusts via `SPLEEN_XNAT_URLS` (override for another roster;
`SPLEEN_LABELS_DIR` likewise). The enrichment flags ride in `ENRICHMENT_ARGS`, deliberately *not*
`EXTRA_ARGS` — a command-line variable beats a target-specific one, so folding them together made
`make e2e_smoke_spleen EXTRA_ARGS="--project-id <uuid>"` silently skip enrichment. To invoke it directly
instead:

```bash
cd flip-api && uv run python -m tests.e2e_smoke \
  --model-files-dir ../fl-tutorials/nvflare/image_segmentation/3d_spleen_segmentation/app_files \
  --query-file ../fl-tutorials/nvflare/image_segmentation/3d_spleen_segmentation/query.sql \
  --data-enrichment-cwd ../fl-tutorials/datasets/spleen \
  --data-enrichment-cmd 'uv run --no-project --with ../../../flip-utils python upload_spleen_labels_to_xnat.py --flip-project-id "$FLIP_PROJECT_ID" --labels-dir ../../data/spleen/images --xnat-url http://127.0.0.1:18105 --xnat-url http://127.0.0.1:18107'
```

(The `$`-escaping trap still applies to any hand-written `EXTRA_ARGS`: `make -C flip-api …` expands once, so
`$$FLIP_PROJECT_ID` survives; the **root** `make e2e_smoke` re-expands through a second make and shell, so no
`$`-escape survives it — `$$` lands empty and `$$$$` injects the recipe shell's PID. Pass the id literally
there. The in-Makefile targets handle this for you. `e2e_smoke_spleen` and `e2e_smoke_spleen_evaluation`
upload the tutorial matching `FL_BACKEND` (FLARE's `app_files/` by default, Flower's `app/` with
`FL_BACKEND=flower`, FLIP#1695); the evaluation app dir must hold `model.safetensors` from that tutorial's
`make download-checkpoints`. The enrichment step itself is backend-agnostic and runs out of the
shared `fl-tutorials/datasets/spleen/` tree either way.)

`make -C flip-api e2e_smoke_totalsegmentator_inference` runs the `inference` job type on the same spleen
cohort: no labels to upload and no checkpoint, because TotalSegmentator and its weights are
in the FLARE client image (FLIP#1945). FLARE only. Its enrichment hook waits for XNAT's DICOM-to-NIfTI conversion
(`tests/xnat_nifti_wait.py`, up to `TOTALSEG_CONVERSION_TIMEOUT` seconds, default 1800) and fails the smoke if a scan
is still unconverted: the pull counts a study before it is converted, and the app skips a study with no NIfTI, so
without the wait the job passes on part of the cohort. It needs `XNAT_USER`/`XNAT_PASS` and uses `SPLEEN_XNAT_URLS`,
as the spleen smokes do; the account must be able to read the project (the kit's `XNAT_SERVICE_USER`: `XNAT_ADMIN_USER`
sees no project, and the wait then times out saying so). The result's `studies_skipped` must be 0. Each mask is stored on its scan in the trust's XNAT as
`pred_*.nii.gz` with a `labels.json` in the `NIFTI_SEG` resource (`flip.add_mask`), which refuses a second file of the same name, so a re-run on
the same project reports `masks_saved` as 0.

**Prostate.** `make -C flip-api e2e_smoke_prostate FL_BACKEND=flower` does the same for the PI-CAI
tutorial (`fl-tutorials/flower/image_segmentation/3d_prostate_segmentation`, Flower only). The cohort is `prostate_project`
(`make -C trust seed-trusts PROJECTS=prostate_project`), and enrichment uploads two masks per study with
`fl-tutorials/datasets/prostate/upload_prostate_labels_to_xnat.py`: the whole gland as `label_*` and the
PZ/TZ zones as `zonal_*`. No mapping is fetched, because the accession number is the label file's name.
Prereqs: `make -C fl-tutorials download-prostate-data FOLDS=0` (for the labels) and `XNAT_USER`/`XNAT_PASS`.
Standalone, outside the smoke:

```bash
make -C fl-tutorials upload-prostate-labels FLIP_PROJECT_ID=<uuid> \
  XNAT_URLS="http://127.0.0.1:18105 http://127.0.0.1:18107" DRY_RUN=1   # then drop DRY_RUN
```

Enrichment must land **after** the pull and after DICOM→NIfTI conversion; the hook's position guarantees that.
The uploader derives each target filename from the converted `input_*.nii.gz`, so with no `NIFTI` resource it
skips every scan (reported as *skipped (no image in resource)*) — i.e. a broken XNAT Container Service surfaces
as "no labels".

**Smoking a REMOTE hub (stag / prod / an LZA account).** The smoke's base URL is `flip_api.utils.constants.BASE_URL`,
which defaults to `http://localhost:${API_PORT:-8080}/api` — the *local dev hub* — unless `FLIP_E2E_BASE_URL` is set; forgetting it
hands your remote token to the dev hub, which answers `500 Internal server error during authentication`, and nothing on
the remote hub logs a request. Remote hubs enforce MFA, so the Cognito password flow is out: pass a pre-obtained bearer
as `FLIP_E2E_TOKEN` (the Cognito **AccessToken** of a TOTP-enrolled admin) plus `FLIP_E2E_REFRESH_TOKEN` so the smoke
can renew it across a long training run (through Cognito: a supplied token is never sent to the local Keycloak, even
when `.env.development` makes it the configured backend). The module also imports flip-api `Settings`, whose dev class requires
`POSTGRES_PASSWORD` even though the smoke never opens the database — export any dummy value on an LZA env, which has
none (IAM DB auth). The same holds for `KEYCLOAK_ADMIN_CLIENT_SECRET` where the env file sets none: without it the
import fails with `AUTH_BACKEND=keycloak requires KEYCLOAK_ADMIN_CLIENT_SECRET`, and a supplied token never reaches
Keycloak, so any value does. `HUB` selects the env file, from the root or with `make -C flip-api` (FLIP#2127):
`FLIP_E2E_BASE_URL=https://<edge>/api FLIP_E2E_TOKEN=… FLIP_E2E_REFRESH_TOKEN=… POSTGRES_PASSWORD=x KEYCLOAK_ADMIN_CLIENT_SECRET=x make e2e_smoke_ehr HUB=stag FL_BACKEND=nvflare EXTRA_ARGS="--trusts <CODE>"`.
The targets with no root form run the same way, `make -C flip-api e2e_smoke_spleen HUB=prod …`: flip-api's
Makefile loads the hub's env file itself when `HUB` is set. A CPU-only trust also needs `--gpus 0` in
`EXTRA_ARGS` and the tutorial's CPU settings (its README, "On a CPU-only trust").

When the trust's XNAT is not reachable from where the smoke runs (a trust in a TRE), the label upload has to
run on the trust host. Let the enrichment step wait for it: it writes the project id to a file, then blocks
until a marker appears.

```bash
mkdir -p /tmp/spleen && FLIP_E2E_BASE_URL=… FLIP_E2E_TOKEN=… FLIP_E2E_REFRESH_TOKEN=… POSTGRES_PASSWORD=x \
  KEYCLOAK_ADMIN_CLIENT_SECRET=x \
  make -C flip-api e2e_smoke_spleen HUB=prod FL_BACKEND=nvflare EXTRA_ARGS="--trusts <CODE>" \
  ENRICHMENT_ARGS="--data-enrichment-cwd /tmp/spleen --data-enrichment-cmd 'echo \$\$FLIP_PROJECT_ID > /tmp/spleen/project-id; until [ -f /tmp/spleen/labels-done ]; do sleep 10; done'"
# when /tmp/spleen/project-id appears: on the trust host, run upload_spleen_labels_to_xnat.py with that
# --flip-project-id, the trust's own --xnat-url and --require-full-coverage; then touch /tmp/spleen/labels-done
```

A command-line `ENRICHMENT_ARGS` replaces the target's default label upload, and `make -C flip-api` expands it
once, so its `$$FLIP_PROJECT_ID` survives (the `$`-escaping note above). `--stop-after-enrichment` in
`EXTRA_ARGS` stops after the labels, to check the data path without training.

**A trust without the OMOP vocabulary (FLIP#1390).** A Helm trust deployed with `NO_VOCAB_LOAD=1` (the AKS path)
holds the x-ray data but only a sliver of `omop.concept`, so the x-ray tutorial's `query.sql` — which names the
Yes/No answers, the modality and the anatomy through concept joins — returns no rows and staging fails with
"returned no cohort records". `make e2e_smoke` with `HUB` unset runs the sibling `query_novocab.sql` instead: the same
studies and findings, with the two answer concepts named inline (`fl-tutorials/tests/test_xray_no_vocab_query.py`
runs both against one synthetic OMOP database and fails if they disagree). A test-trust switch only; an explicit
`QUERY_FILE` still wins, and the spleen and EHR variants pin their own queries. With `HUB` set (a deployed hub)
such a trust needs it passed by hand:
`QUERY_FILE=fl-tutorials/nvflare/image_classification/xray_classification/query_novocab.sql` (Flower:
`fl-tutorials/flower/image_classification/xray_classification/query_novocab.sql`).

**Tabular-only projects (no imaging stage — FLIP#1071).** A project created with "Includes imaging data"
off (`has_imaging=false`, creation-time and immutable like `dicom_to_nifti`) is approved without the
CREATE_IMAGING fan-out: no XNAT project, no accession-ids call, no pull, and `GET /projects/{id}/image/status`
returns `200 []`. Each approved trust still gets its PERSIST_COHORT task (FLIP#857, `queue_cohort_snapshot`):
training reads the cohort through `/cohort/dataframe`, which serves only the membership frozen at approval. The EHR risk-prediction tutorials are the first such cohort (the biomarker causal-discovery tutorial the second: `make e2e_smoke_causal`, after `make -C trust load-adni-cohort` on every trust; the FL images carry causal-learn through flip-utils' `full` extra): `make e2e_smoke_ehr [FL_BACKEND=flower]`
(root or `-C flip-api`) picks that tutorial for the backend and pins `--no-imaging`, which creates the project
with the flag off and skips the image-pull wait (the smoke reads `has_imaging` back off the project, so
`--project-id` reuse honours it too; `make e2e_smoke EXTRA_ARGS="--no-imaging"` is the generic form). The flag
rides in `TARGET_ARGS`, a third recipe slot placed between `ENRICHMENT_ARGS` and `EXTRA_ARGS`, for the same reason
enrichment does not use `EXTRA_ARGS`. Prereq on the dev stack: `make -C trust load-synthea-ehr` on every trust
(TRUST_INDEX=1 OMOP_DB_PORT=5434, TRUST_INDEX=2 OMOP_DB_PORT=5436; a kind/Helm trust has no host port — port-forward
form in `trust/deploy/helm/README.md`, "Local clusters (kind)"), then restart both data-access-apis if the
EHR query was ever submitted before the load (results are cached by query text). Imaging projects
get fast feedback instead: submitting a cohort whose explicit SELECT list
has no `accession_id` column is a 400 at submission (hub pre-check, not a security control — `SELECT *` passes
through to the trust's authoritative check). Every project gets the same for an explicit SELECT list with no
`person_id` (`projection_lacks_subject_column`, FLIP#1219, FLIP#2582), which the trusts refuse anyway. Only a trust can
see the rows, so the one-row-per-study rule is trust-side alone (`trust/data-access-api/AGENTS.md`). A tabular cohort
may have a row per visit: each trust reports `subject_count` beside `record_count`, the aggregate sums it
(`AggregatedCohortStats.subject_count`, None while any trust that answered with rows did not report it) and the
project query serves it as `totalSubjects` (`cohort_totals_from_stats`).

**Testing a change on BOTH FL backends in one sitting (the backend switch).** The pulled DICOM lives in
each trust's Orthanc/XNAT, which `make restart-fl` leaves untouched — so you can pull once on the first
backend and *reuse the same project* for the second, skipping the second image pull entirely:

```bash
# 0. Rebuild the fl-api image(s) from your branch first — the running stack serves PUBLISHED images,
#    not your code. Full: `make build-fl FL_BACKEND=<backend>`; fl-api-only fast path:
#    DOCKER_GID=$(id -g) docker compose -f fl-services/<backend>/compose.dev.yml build <fl-api|flip-fl-api>
make e2e_smoke FL_BACKEND=flower                                          # note the printed project_id=<UUID>
make restart-fl FL_BACKEND=nvflare DOCKER_FL_REGISTRY= DOCKER_FL_TAG=dev  # switch backend onto rebuilt :dev images
make e2e_smoke FL_BACKEND=nvflare EXTRA_ARGS="--project-id <UUID>"        # reuse project → skip cohort + re-pull
```

Before trusting either run, confirm the live container actually carries your code (the stack silently
runs old images otherwise): `docker exec deploy-fl-api-net-1-1 cat fl_api/utils/upload.py`
(the compose SERVICE name — dev containers set no `container_name`, so they are named by the project). See
[`fl-services/AGENTS.md`](../fl-services/AGENTS.md) for `make build-fl` / `:dev` image details.

### The targets at the repo root

```bash
make e2e_smoke                                  # defaults track FL_BACKEND (default nvflare)
make e2e_smoke FL_BACKEND=flower
make e2e_smoke EXTRA_ARGS="--project-id <UUID>" # reuse an approved project, skip the ~6 min re-pull
make e2e_smoke EXTRA_ARGS="--no-imaging"        # tabular-only project (has_imaging=false, FLIP#1071)
make e2e_smoke EXTRA_ARGS="--trusts <CODE>"  # HUB unset: vocabulary-free query_novocab.sql, so a Helm NO_VOCAB_LOAD=1 trust works
```

The spleen and prostate tutorials additionally need a **data-enrichment** step (label upload to XNAT)
between the image pull and training; `make -C flip-api e2e_smoke_spleen` and `e2e_smoke_prostate` carry it.

Tabular-only cohorts (`has_imaging=false`, FLIP#1071) skip the imaging stage entirely; the EHR
risk-prediction tutorials are the first such cohort and have their own target,
`make e2e_smoke_ehr [FL_BACKEND=flower]`, which pins `--no-imaging` for you. The biomarker causal-discovery
tutorial is the second: `make e2e_smoke_causal [FL_BACKEND=flower]`, after the licence holder's converted ADNI
cohort has been loaded into the **local** dev trusts (`make -C trust load-adni-cohort TRUST_INDEX=<1|2>
OMOP_DB_PORT=<5434|5436>`); the FL images carry causal-learn through flip-utils' `full` extra.

## Approved-cohort snapshots (FLIP#857)

At approval the hub queues a PERSIST_COHORT task per approved trust (before CREATE_IMAGING, and for tabular
projects too); the trust freezes the approved cohort's membership, and its row-level routes then serve only those
members (the membership can shrink, never grow; their records are read live, so a member's row count can rise).
The hub keeps one `cohort_snapshot_status` row per (project, trust) with the approval-time facts, written by the
task's post-processing (retried by the stale-task recovery job).

- `GET /projects/{id}/cohort-snapshots` — one entry per approved trust with `status` `frozen` / `pending` /
  `failed`, derived from the latest PERSIST_COHORT task (`project_services/services/cohort_snapshot_service.py`).
  `failed` carries a category-only `error`, never the trust's raw error text; it also covers a trust that was never
  asked (a project approved before the feature). Training at a trust never frozen is refused there. A `frozen` trust
  whose last re-check (`include_frozen`) failed stays `frozen` with an `error` saying so — the hub cannot tell whether
  it still holds its membership. A result the hub cannot parse fails the task (category "could not be read") rather
  than leaving the trust `pending`; a trust's first record after its XNAT project exists resets that project's
  reimport budget, so a late freeze still gets its studies pulled.
- `POST /projects/{id}/cohort-snapshots` — re-queues PERSIST_COHORT on an APPROVED project at each approved trust
  the caller may decide (the approval authority: that trust's Trust Admin, else the hub admin) whose snapshot is
  missing or failed. Pending trusts are reported, never re-queued; frozen ones too unless `?include_frozen=true` —
  the recovery for a trust that lost its snapshot store, which the hub cannot see. That is safe because a trust never
  replaces a membership it holds (it answers with the frozen facts); only one that lost its record re-freezes.
- `make backfill_cohort_snapshots` — the fleet-wide form for projects approved before the feature: queues
  PERSIST_COHORT at every approved trust of every APPROVED project with no `cohort_snapshot_status` row (pending
  trusts skipped, so it is idempotent). Runs `flip_api.scripts.backfill_cohort_snapshots` via `docker compose exec`
  in the running flip-api container; `EXTRA_ARGS="--dry-run"` previews, `EXTRA_ARGS="--include-frozen"` also
  re-queues trusts with a record (the fleet-wide store-loss recovery).

## Demo Video Recorder

`make demo-video` records the full end-to-end walkthrough (researcher creates project + cohort → admin checks
Connection Status, stages + approves → XNAT/OHIF DICOM view at a trust → model + app upload → training → results
download) against the **live dev stack** and assembles one mp4. Local dev tool, not run in CI. One Python process,
`tests/demo_video.py`, plays the six segments (`tests/demo_segments.py`) in a Playwright Chromium on the host and does
the slow platform waits (cohort responses, ~6 min imaging import, FL training) **off-camera** between them, reusing
`tests/e2e_smoke.py`'s wait functions. Prerequisites: stack up, Playwright's browser (`uv run playwright install
chromium`; ffmpeg comes with the dev group as imageio-ffmpeg's static build, and `FFMPEG=<path>` picks another), and ideally the demo users (created in the dev Keycloak realm) — `make demo-users` (reads
`DEMO_RESEARCHER_PASSWORD` / `DEMO_ADMIN_PASSWORD` / `DEMO_TRUST_ADMIN_PASSWORD` from env, never committed) then
restart flip-api so seeding grants their roles; without them the recorder falls back to the well-known admin for both
parts, and says so on camera. Segment 2 is the demo Trust Admin approving on **My Trust** for the first trust; the
recorder grants it Trust Admin there only for that segment (while it holds it, the hub admin cannot approve at that
trust) and approves the other trusts off camera. Without `DEMO_TRUST_ADMIN_*` the admin approves at every trust.

How a segment is recorded (`tests/demo_recorder.py`): each is a fresh browser context, signed in and loaded off camera,
then recorded through Chromium's screencast from `rec.start()`; every frame is written with its timestamp and encoded to
h264 by ffmpeg (Playwright's built-in recorder is VP8 at a low bitrate, soft on movement at 4K). A still page emits no
frames, so each frame is held until the next and a still page keeps its real length. The browser runs with
`--force-device-scale-factor` — a context's `device_scale_factor` alone yields CSS-pixel frames, upscaled. Captions are
screencast overlays (they survive navigations), the pointer a page-injected arrow driven by the real mouse events.
`flip-ui/scripts/assemble-demo-video.sh` then concatenates the segments, with a blur between 04 and 05.

Useful `DEMO_ARGS`: `--app ehr` (record the tabular EHR risk-prediction tutorial: the project is created with imaging
off and the XNAT segment is skipped), `--app spleen` (record the 3D spleen segmentation tutorial instead of chest
X-ray; pair with `--data-enrichment-cwd/-cmd` for the off-camera label upload, same contract as `e2e_smoke`),
`--app prostate` (the prostate MRI zonal segmentation tutorial: Flower only, so `--fl-backend flower`; a backend an app
lacks is refused before the take starts), `--publish-segmentations` (republish those NIfTI labels as DICOM-SEG ROI collections via
`flip-api/tests/xnat_seg_upload.py` so segment 3 shows the segmentation overlaid in OHIF — dcmqi in Docker for the
conversion, the viewer's own `PUT /xapi/roi/…?type=SEG` for the upload, signed by the kit's service account, which owns the
project; `--seg-limit` caps how many sessions per trust
are converted; the label, collection name and source scan come from the app's profile, so the prostate SEG is built
from the T2W its masks are drawn on, XNAT scan 1 (scans are numbered by SeriesNumber, and a pulled study's scans carry
no type or description); `--seg-segment-label`, `--seg-collection-name` and `--seg-scan-id` override them; on a stack with offset ports, name each trust's XNAT loopback URL with a
repeatable `--seg-xnat-url`, or the upload goes to the default stack's ports), `--skip-xnat`, `--project-id <uuid> --from-segment <n>` (iterate on later segments without re-running
the pull; `--model-id` for 5–6; `--to-segment <n>` stops after segment n, so `--from-segment 3 --to-segment 3` re-records one segment and
leaves the cut unassembled), `--keep-workspace` (a fresh run otherwise first deletes every project the demo
researcher owns outside the demo catalogue, then seeds that catalogue (`make seed-demo-projects`) as the researcher, so
each take opens on the same workspace of its own projects; never for the fallback admin. A catalogue seeded earlier
under another owner is only reported: `make seed-demo-projects EXTRA_ARGS=--cleanup` once to re-seed it; the catalogue
queries the x-ray and spleen cohorts, so both trusts need `cxr_project`, seeded at bring-up, and `spleen_project`,
whose DICOM is regenerated rather than published: `make -C fl-tutorials seed-spleen KIT=<CODE>` per trust; its x-ray
query needs the OMOP core vocabulary loaded, unlike the smoke's `query_novocab.sql`), `--keep-project <uuid>` (repeatable: reset as usual but spare that project, e.g. the spleen project MONAI Label points at), `--trusts GSTT`, `--fl-backend flower`, `--ui-url`, `--viewport` and `--video-scale 1` (fast drafts;
the defaults lay FLIP out at 1512x850, a 14-inch MacBook Pro's Chrome window, and record it at 2×: 3024x1700, 16:9). Segment mp4s, `state.json` and the final cut land under
`flip-api/demo-video/` (gitignored); the final mp4 is named for the recorded app (`flip-demo-xray.mp4` /
`flip-demo-spleen.mp4`), and a failed segment leaves a `*.failure.png` of the page beside its mp4. Segment 3 signs in to XNAT as the kit's
`XNAT_ADMIN_USER`, which holds no data access (FLIP#1569), so the recorder first adds it to the demo project's
Members through the kit's service account, as imaging-api adds a person. Segment 2 approves at that same trust,
the one whose kit publishes `--xnat-url`; the other trusts follow by code. The spleen take:

```bash
make -C flip-api demo_video DEMO_ARGS="--app spleen --publish-segmentations \
  --data-enrichment-cwd ../fl-tutorials/datasets/spleen \
  --data-enrichment-cmd 'uv run --no-project --with ../../../flip-utils python upload_spleen_labels_to_xnat.py --flip-project-id \"\$\$FLIP_PROJECT_ID\" --labels-dir ../../data/spleen/images'"
```

The prostate take needs the PI-CAI cohort seeded on the trusts (`make -C trust seed-trusts PROJECTS="cxr_project
prostate_project"`), its labels (`make -C fl-tutorials download-prostate-data FOLDS=0`), a Flower hub (`FL_BACKEND=flower`
in its env file, which `make restart-no-trust` reads) and
`XNAT_USER` / `XNAT_PASS` exported. The enrichment command is `e2e_smoke_prostate`'s:

```bash
make -C flip-api demo_video DEMO_ARGS="--app prostate --fl-backend flower --publish-segmentations \
  --data-enrichment-cwd ../fl-tutorials/datasets/prostate \
  --data-enrichment-cmd 'uv run --no-project --with ../../../flip-utils python upload_prostate_labels_to_xnat.py --flip-project-id \"\$\$FLIP_PROJECT_ID\" --labels-dir ../../data/prostate/labels --zonal-labels-dir ../../data/prostate/zonal_labels --xnat-url http://127.0.0.1:18105 --xnat-url http://127.0.0.1:18107 --require-full-coverage'"
```

XNAT is reached from Python by IPv4 literal (`--xnat-url`, default `http://127.0.0.1:18105`). Before segment 3 the recorder waits for the XNAT project's container
jobs (the dcm2niix burst right after the import, during which a page takes ~40 s to open) to drain, giving up with a
warning after 90 s without progress (a finalize stall) or 15 min, then deletes the XNAT user's sessions last, which
otherwise surface on camera as a sessions-per-IP banner or a greyed "Session Expired" page. Segment 6 switches the
metrics to the grid so the finished curves are on camera before the download.

## Hub Environment Variables

Auth, email, and the model-file upload/scan pipeline. The cross-cutting keys
(`AES_KEY_BASE64`, `FL_API_KEY`, `CENTRAL_HUB_API_URL`) stay in the root
[`AGENTS.md`](../AGENTS.md#key-environment-variables); FL knobs live in
[`../fl-services/AGENTS.md`](../fl-services/AGENTS.md).

- Database auth — In production (`ENV=production`) flip-api authenticates to the RDS instance with a short-lived AWS IAM auth token minted per-connection by a SQLAlchemy `do_connect` hook in `flip_api/db/database.py` (passwordless engine URL, `sslmode=verify-full` against the RDS CA bundle the Dockerfile adds to the image, `pool_pre_ping` + `pool_recycle`). It logs in as its own role `flip_api`, not the RDS master user, and its sessions act as `flip_owner`, which owns the schema (so `current_user` is `flip_owner`): `db/app_role.sql` creates both roles and hands the schema over, and Terraform runs it as a one-shot task (`deploy/aws/db_app_role.tf`, FLIP#2456). The app holds no static DB credential, so rotation of the master secret causes no outage (FLIP#556). Dev (`ENV=development`) uses the static `POSTGRES_PASSWORD` from the environment. There is no separate toggle — the path is selected by `ENV`.
- `FL_KITS_URI` — where the pre-provisioned FL participant kits live, for building a trust's downloadable kit (FLIP#1852): a directory or `s3://bucket/prefix` that holds `net-N/`. Dev compose mounts `FL_PROVISIONED_DIR` read-only at `/fl-kits`; Terraform sets it to the kit bucket prefix of the active backend's kit date (`locals.tf`). Unset, every kit download is a 409. The kit's hub-shared block is read from flip-api's own environment (`HUB_SHARED_ENV_KEYS`; `AES_KEY_BASE64` from the key it decrypts with), and a production hub missing one refuses to issue kits. The first `POST /trust/{trust_id}/kit` mints the trust's keys (a full kit, `KEYS_ISSUED` + `KIT_DOWNLOADED` in `trusts_audit`); later ones are update kits without keys; `POST .../kit/rotate` reissues them and cuts the old key off at once. Gate: trust-scoped `CAN_MANAGE_TRUST_KIT` (Trust Admin) or `CAN_ACCESS_ADMIN_PANEL`. `POST /admin/trusts` mints no keys. Nothing is stored: no kit, passphrase or plaintext key.
- `ENFORCE_MFA` — `true` (the `Settings` default; do **not** set in `.env*` files for stag/prod) gates every authenticated route on TOTP enrolment via the app-layer MFA check in `verify_token`. The dev override lives in `deploy/compose/compose.development.yml` (`ENFORCE_MFA=false`) so local development doesn't force enrolment on a burner authenticator app. Prod compose (`compose.prod.yml`) passes `ENFORCE_MFA=${ENFORCE_MFA:-true}` so the env var can be overridden from `.env.stag`/`.env.prod` for testing, but falls back to the secure `true` default when unset. Left unset in `.env.development.example` (a commented-out line only) and absent from AWS Secrets Manager — the Settings default (`true`) is the canonical secure anchor. The UI mirrors this flag from `/users/me/mfa/status` and skips the enrolment redirect when it's false. Parsing fails closed: `false`/`0`/`no`/`off` (trimmed, any case) are the only values that turn MFA off; `true`/`1`/`yes`/`on`, empty and unset keep it on, and any other value keeps it on with a startup warning naming the value.
- `AUTO_UPGRADE_TARGET_RELEASE` — the release trusts with automatic upgrades on are moved to (FLIP#1644), a stable `vX.Y.Z` or a staging candidate `vX.Y.Z-dev.N` (FLIP#2173; Terraform admits the candidate on staging only); anything else is a boot-time `ValidationError`, and empty/unset means the release the hub itself runs (`auto_upgrade.target_release`). Staging sets it, because its hub runs `sha-` builds and would otherwise offer no target; production sets it only to hold a release back. Reaches ECS through `var.AUTO_UPGRADE_TARGET_RELEASE` (omitted from the task env when empty, like `ENFORCE_MFA`) and the GitHub environment variable of the same name.
- `AUTH_BACKEND` — `cognito` (AWS Cognito) or `keycloak` (the `keycloak` service in `deploy/compose/compose.development.yml`, realm in `deploy/keycloak/flip-realm.json`) selects the identity provider (FLIP#919): both the `TokenRules` the generic OIDC verifier applies in `auth/token_verifier.py` (issuer, JWKS URL, audience or `client_id`, `token_use`/`typ`, principal-name claim) and the `IdentityProvider` implementation in `auth/identity/` that lists, invites, disables and deletes users and reads/clears MFA state — routers receive it through `Depends(get_identity_provider)`, the boot seed and scripts through `build_identity_provider()`, and the CORS allowlist is its `allowed_origins()` (Cognito callback URLs, Keycloak client redirect URIs). Same selection pattern as `EMAIL_BACKEND`, one value per environment: `DevSettings` pins `Literal[\"keycloak\"]` (with working defaults for `KEYCLOAK_URL=http://keycloak:8080`, `KEYCLOAK_PUBLIC_URL=http://localhost:${KEYCLOAK_PORT:-8180}`, `KEYCLOAK_REALM=flip`, `KEYCLOAK_CLIENT_ID=flip-ui`, `KEYCLOAK_AUDIENCE=flip-api`, `KEYCLOAK_ADMIN_CLIENT_ID=flip-api-admin`; `KEYCLOAK_ADMIN_CLIENT_SECRET` has no default, `make up` mints it into the env file with the admin console's `KEYCLOAK_ADMIN_PASSWORD` (`make generate-keycloak-secrets`) and a dev hub without it fails at boot) and `ProdSettings` `Literal[\"cognito\"]`, so the AWS provider is a boot-time `ValidationError` in development and the local one in stag/prod; the base `Settings` selects none, so the two `AWS_COGNITO_*` ids are optional there and required (an empty value counts as missing) whenever `AUTH_BACKEND=cognito` — stag/prod; a deployment on another cloud adds `auth/identity/<name>.py` + a rules builder and widens `ProdSettings` deliberately — never an `if AUTH_BACKEND` in a router. The two Keycloak URLs differ on purpose: the public one is what the browser signs in through and therefore the `iss` every token carries (pinned by `KC_HOSTNAME` in the compose), the internal one is where flip-api fetches the JWKS and calls the Admin REST API (never OIDC discovery, which would advertise the unreachable public `jwks_uri`). Errors leave every provider as the neutral exceptions in `auth/identity/errors.py` and become HTTP status codes in exactly one place (`auth/identity/http.py`: 404/400/503/500), which the routers' existing `except HTTPException` branches rely on. Under keycloak a user registered from the Admin Area is given `ADMIN_USER_PASSWORD` as a temporary password when the realm has no SMTP (dev only, `ENV == development`; the log names the variable, never the value — CodeQL flags clear-text password logging), and `ENFORCE_MFA=true` only logs a warning: the hub gate works off OTP credentials, but the UI's password grant cannot enrol or answer TOTP. The provider is also what `tests/integration/utils.py::admin_authentication` (e2e smoke, `create_testing_projects`, demo tooling) signs in through — Keycloak's password grant against the public URL, or the IAM-gated Cognito flow.
- `EMAIL_BACKEND` — `ses` (send through AWS SESv2) or `console` (log the would-be email instead). The **default** is selected per environment class in `flip_api/config.py` rather than by an env file: `DevSettings` defaults to `console`, so a local stack needs no SES identity, templates or verified address (FLIP#919), and `ProdSettings` narrows the type to `Literal["ses"]`, making `console` a boot-time `ValidationError` in stag/prod. `DevSettings` pins `Literal[\"console\"]`, so the SES path is a boot-time `ValidationError` in development too — the dev stack reaches no AWS service; the integration tests select SES on the base `Settings` (`tests/integration/test_console_email_backend.py` pins console for the same reason) — and `deploy/compose/compose.development.yml` passes neither `EMAIL_BACKEND` nor the `AWS_SES_*` addresses. A dedicated flag rather than an `ENV` branch (same rationale as `ENFORCE_MFA`) so tests can select the SES path without also flipping DB auth, encryption and docs exposure. The base `Settings` default (`ses`) is *not* a safety net for a misconfigured deploy — an unset `ENV` resolves to `DevSettings` and hence `console` — it exists so the field is declared for `ProdSettings` to narrow. All email dispatch goes through `flip_api/utils/email_sender.py::send_templated_email`; the console backend redacts secret-shaped keys (`setup_path` included) so the decrypted XNAT set-password link never reaches the logs. The two `AWS_SES_*` addresses are consumed only by the SES path and remain **required** in stag/prod. Terraform sets both from the hub env file (`deploy/aws/locals.tf`): the admin address is `SES_VERIFIED_EMAIL`, the sender is `SES_SENDER_EMAIL` (an address on the hub's own SES-verified domain) or, while that is unset, `SES_VERIFIED_EMAIL` again. Cognito's invitations and reset codes go through SES only with `COGNITO_EMAIL_VIA_SES=true`, which needs SES production access first (FLIP#592; docs "Deploy the Central Hub → Email setup").
- `S3_PUBLIC_ENDPOINT_URL` — the URL of the dev object store's published host port (FLIP#1291): development runs an S3-compatible RustFS container (`object-store` in `deploy/compose/compose.development.yml`) instead of AWS S3, reached through boto3's native `AWS_ENDPOINT_URL_S3` and `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` env like any endpoint (never an `endpoint_url` in code — the moto tests rely on a vanilla client; the static keys are the only AWS credentials the dev hub holds, since sign-in and email are local too). The one dev-only piece is a setting: SigV4 signs the host, so `S3Client.get_presigned_url(..., audience=PresignAudience.BROWSER)` (required, no default — downloads, results, and always the upload POST policy) uses a second client pointed at this URL — what the browser or a host-side script opens — while `PresignAudience.INTERNAL` (`get_bundle_urls`, fetched by the fl-api over the docker network) signs against `AWS_ENDPOINT_URL_S3`. The base `Settings` declares it `None` — one endpoint for every audience, production's shape, where the audience distinction is moot — and only `DevSettings` sets it (`http://localhost:9000`); it is not pinned in `ProdSettings`, since a stray value there breaks browser downloads visibly rather than anything security-relevant. An empty string coerces to the per-class default (commented-out env lines).
- `MAX_MODEL_FILE_BYTES` — Hard cap on the file size of a single model-file upload, in bytes. Bound on the presigned POST policy so S3 rejects oversized payloads at the edge — the hub never sees them. Default `5368709120` (5 GiB) — raised from 100 MiB so large evaluation checkpoints (e.g. the ~759 MiB Ark+ weights, ~1.5 GiB for the multimodel variant) can be uploaded; such checkpoints are staged server-side by the FL API and loaded by the fl-server, not bundled into the app deployed to clients. The S3 policy condition allows a small fixed overhead above this for multipart/form-data framing (see `_MULTIPART_OVERHEAD_BUFFER_BYTES` in `flip_api/utils/s3_client.py`); the UI guard at `flip-ui/src/utils/file.ts` compares against this raw value so a file at exactly the cap is accepted on both sides. **A deployed hub caps uploads at `5000000000` bytes (5 GB), not 5 GiB**: the ECS task definition sets the value itself (`deploy/aws/locals.tf`), because the upload is one presigned S3 POST, which S3 limits to 5 GiB including the form framing. Like the settings below down to `SCHEDULER_MALWARE_SCAN_RECONCILE_RATE`, and `TRUST_KEY_ROTATION_GRACE_DAYS`, it is read from the env file only in development, where `deploy/compose/compose.development.yml` passes each as `${NAME:-}` (empty keeps the default); `compose.prod.yml` runs the code defaults, and so does the ECS task for all but this cap. `FL_APP_BASE_DIR` and `FL_API_KEY_HEADER` are passed nowhere.
- `MAX_RESULTS_FILE_BYTES` — Hard cap on the results zip an FL job uploads through `private_services/results_upload.py`, in bytes: a larger declared size is refused with 413 before anything is created, and each part URL is signed for its exact size. Default 50 GiB, at most 10,000 parts of 64 MiB. Passed by the development compose only; a deployed hub runs the default.
- `PRE_SIGNED_URL_EXPIRATION_SECONDS` — Setting default for presigned-URL TTLs, in seconds: the model-file presigned POST policy (upload) and the presigned GET URLs for model-file downloads (FLIP#784). The hub silently clamps to the 1800s (30 min) security ceiling encoded as `MAX_PRESIGNED_URL_TTL_SECONDS` in `flip_api/utils/s3_client.py` (a leaked URL is a capability against the bucket in either direction — writable for POST, readable for GET — so the leak window must stay tight). The ceiling is 1800s rather than the original 600s to give larger transfers (up to the `MAX_MODEL_FILE_BYTES` cap) enough time to complete. Setting default equals the ceiling (1800) so default-configured deployments never trip the clamp; over-ceiling operator values leave a warning in the logs and are clamped.
- `UPLOADED_MODEL_FILES_BUCKET` / `SCANNED_MODEL_FILES_BUCKET` — the two model-file prefixes, and the platform's quarantine boundary (FLIP#52). Researcher uploads are written to the `uploaded/` staging prefix by the presigned POST policy; `POST /files/process-scanned-file/{model_id}/{file}` registers the row as `SCANNING` and schedules the scan, which promotes clean files into `scanned/` and deletes rejected ones. Every consumer — the FL app bundler (`fl_services/services/fl_service.py`), model-file downloads, and listings — reads `scanned/` only, so an unscanned or rejected file can never be bundled to a trust. **They must point at distinct prefixes**: pointed at the same location the promote step degrades to a no-op (logged) and the boundary disappears.
- `ALLOWED_MODEL_FILE_EXTENSIONS` — extension whitelist enforced before a presigned POST policy is minted, so a disallowed type never reaches S3. JSON list or comma-separated string, matched case-insensitively; default `.py .json .toml .pt .pth .pkl .txt .yaml .yml .safetensors`. `.toml` is **required by the Flower backend** — every Flower app and tutorial ships a `config.toml` run-config that fl-api-flower feeds to `flwr run --run-config`, so dropping it rejects every Flower upload. Opaque archives (`.zip`/`.tar`) are excluded — the scan pipeline cannot gate their contents. A value that normalises to nothing (`",,,"`) falls back to the default rather than an empty list, which would otherwise reject everything (or, for `PICKLESCAN_FILE_SUFFIXES`, silently skip all scanning). A rejection returns 400 with the allowed set, which the UI surfaces verbatim.
- `PICKLESCAN_FILE_SUFFIXES` / `PICKLESCAN_TIMEOUT_SECONDS` — which uploads get a structural picklescan before promotion (default `.pt .pth .pkl .pickle`, plus any non-text upload inspected by content under FLIP#2337) and the wall-clock cap per scan (default 120s). Binary uploads are gated by content rather than filename extension: `.safetensors` files are validated against the safetensors header layout (an 8-byte little-endian header length within the file, valid JSON object header, valid tensor offsets, and no embedded archive), and TorchScript (`code/`/`constants.pkl` zip or `PTMF` flatbuffer at bytes 4-8), pickle streams, zips, or tars are scanned and refused regardless of upload extension. Dangerous globals mark the file `INFECTED` and delete the object, and so does TorchScript, whose pickles scan clean but whose program runs when it loads; a scan that errors or times out fails closed to `ERROR`. picklescan is not the gate on its own (FLIP#2396): before it runs, the worker unpickles every pickle `torch.load` or `pickle.load` would read from the file, with CPython's own unpickler and the globals `torch.load(weights_only=True)` accepts (torch 2.13's list, written out in the worker), each resolved to an inert stand-in so nothing runs. Any other global marks the file `INFECTED`, and so does a zip holding one member name twice (compared case-folded, as torch's reader matches them), a zip behind other content, or a tar. A stream the unpickler cannot read on a strict pickle suffix or detected binary pickle/archive is `ERROR`. A file that passes names only what FLIP's loaders already accept, so it runs no code even for a loader that skips `weights_only`. The scan itself runs **out of process** (`file_services/services/picklescan_worker.py`, spawned in isolated mode — `-I`, and with only `PATH` in its environment — with `sys.executable`, so it is the same venv and the same picklescan install), capped with `RLIMIT_AS` (`PICKLESCAN_ADDRESS_SPACE_BYTES`, 512 MiB, deliberately below the 1 GiB Fargate task so the child's own cap binds first) and `RLIMIT_CPU` (the timeout above, which also bounds an orphaned child) — the memory a scan takes is decided by the uploaded file, and `run_bandit` already shelled out for the same reason. The cap is a module constant, not a setting: retune it in code if a legitimate checkpoint ever trips it. Two details make the cap actually hold: the worker raises its own `oom_score_adj` so the task's OOM killer picks the scan over the API, and it watches picklescan's own log for the `MemoryError` picklescan swallows (`_list_globals` logs it at DEBUG inside `except Exception`, then reports the file as not-a-pickle, i.e. clean — the one case where the scan did not finish and cannot say so), failing the scan when it sees one. Watching the exception picklescan actually caught is what makes that exact: an earlier version walked the streams itself, and it only stood in for the scan while both happened to need the same memory — a `BINBYTES` argument is one exact-size allocation, so a file sized into the few MiB between them came back clean. A non-zero child exit (what a hit limit looks like), a timeout or unparseable child output are all the same fail-closed `ERROR` as a scan error. Signature-based AV (GuardDuty Malware Protection for S3) is tracked separately in FLIP#838.
- `BANDIT_TIMEOUT_SECONDS` — wall-clock cap (default 60s) on the non-blocking Bandit pass over `.py` uploads (FLIP#877, GHSA-8465). Unlike `PICKLESCAN_TIMEOUT_SECONDS` a timeout here just means no findings are recorded (fail-open, never `ERROR`) — Bandit is advisory only and never gates promotion. Findings land on `UploadedFiles.bandit_findings` (`[]` = scanned clean, `NULL` = never scanned) and surface in the UI as an amber indicator. `bandit` is a dependency baked into the `flip-api` image, not the mounted `src/`: under the dev pull-by-default sourcing above, running without `BUILD=true` after picking up this dependency serves an image with no `bandit` binary, so every upload silently records `NULL` findings while the UI and docs still claim a scan ran.
- `SCHEDULER_MALWARE_SCAN_RECONCILE_RATE` — how often (minutes, default 1) the sweep re-checks uploads left `SCANNING` by an app restart mid-scan.
- `TRUST_KEY_ROTATION_GRACE_DAYS` — how long (days, default 14) a staged rotated trust key may stay unused (FLIP#1714). `issue_trust_keys` in `register_trust.py` is the one writer of the key columns: it stages only for a CLI rotation of a trust that has a live key, and every other change (first issue, UI rotate, `--revoke-old`) is a cutover that also clears any staged key. `authenticate_trust` promotes a staged key on its first use with a conditional `UPDATE` (one `KEY_PROMOTED` row, never over a later cutover) and writes nothing else; passed by the development compose only, so a deployed hub uses the default.
- `SCHEDULER_TRUST_KEY_EXPIRY_RATE` — how often (minutes, default 15) `expire_staged_trust_keys` clears staged keys past their deadline and audits `KEY_EXPIRED`. Cleanup only: an expired staged key stops authenticating at its deadline either way.

- Job credential — not an env var: flip-api mints one per FL job at dispatch (`fl_service.start_training`), stores its SHA-256 on `fl_job.credential_hash` and sends the plaintext to the FL API with the app. The fl-server callback routes (`/model/{id}/status|logs|metrics` and the results upload, `/model/{id}/results-upload[/part|/complete|/abort]`) require it in `X-Job-Credential`, and accept it only for the model of that job, while the job is still reporting (`flip_api/auth/job_callback.py`). Delivery to the job is `JOB_CREDENTIAL_DIR` in [`fl-services/AGENTS.md`](../fl-services/AGENTS.md#environment-variables).
- `KEYCLOAK_ADMIN_PASSWORD` / `KEYCLOAK_ADMIN_CLIENT_SECRET` — dev only: the local Keycloak's admin-console password and the secret of its `flip-api-admin` client (shared by the realm import and flip-api). Neither has a default in the compose or in `DevSettings`; `make up` mints both into the env file (`make generate-keycloak-secrets`, `FORCE=1` rotates), and a dev hub without the secret fails at boot.

## Test data

```bash
make -C flip-api create_testing_projects   # Create test projects
make -C flip-api backfill_cohort_snapshots # Freeze the approved-cohort membership of approved projects that have none
                                           # (e.g. approved before FLIP#857); EXTRA_ARGS="--dry-run" previews
make -C flip-api delete_testing_projects   # Clean up test data
make seed-demo-projects                    # Curated radiology catalogue in honest lifecycle states
                                           # (EXTRA_ARGS="--cleanup" removes it again)
make capture-demo-project EXTRA_ARGS="--project-id <uuid> --slug <name>"  # Capture a project from the running hub as
                                           # public-demo fixtures under flip-ui/mocks/demo/projects/<name>/ (FLIP#1746)
```

## Database migrations

flip-api's PostgreSQL schema is owned by **Alembic** (`flip-api/src/flip_api/db/migrations/`), not `SQLModel.metadata.create_all`. The flip-api entrypoint runs `alembic upgrade head` before seeding at boot (fail-fast). Any schema-affecting change to `flip-api/src/flip_api/db/models/*.py` **must** ship a revision in the same PR — the integration drift guard (`flip-api/tests/integration/test_migrations.py`) fails otherwise.

```bash
make -C flip-api migration MESSAGE="..."   # autogenerate a revision (flip-db must be up); then review it
make -C flip-api migrate                   # alembic upgrade head
make -C flip-api migration_current         # show current revision
```

## Authentication rules

- AWS Cognito for hub auth in stag/prod, per-trust API keys for trust-to-hub auth. Hub user auth is provider-shaped (FLIP#919): `AUTH_BACKEND` selects the identity provider behind one generic OIDC verifier and one `IdentityProvider` interface (`flip-api/src/flip_api/auth/`), `keycloak` the only value `DevSettings` accepts (the `keycloak` service + `deploy/keycloak/flip-realm.json`, no AWS account needed to sign in) and `cognito` the only value `ProdSettings` accepts. Keep Cognito-specific claims and calls inside the Cognito rules/provider, never in a router; a new cloud's IdP is a new provider module plus a deliberate `ProdSettings` widening. Detail in [`flip-api/AGENTS.md`](AGENTS.md#hub-environment-variables).
- Per-job credential for fl-server-to-hub auth (separate from trust keys): the callback routes require the calling job's own credential, bound to the model in the path (`flip_api/auth/job_callback.py`), and nothing hub-wide stands beside it. A new fl-server-facing route that names a model takes `authorise_job_callback`.
