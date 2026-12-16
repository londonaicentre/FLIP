# AGENTS.md — FLIP

## Project Overview

FLIP (Federated Learning Interoperability Platform) — open-source platform for federated training and evaluation of
medical imaging AI models across healthcare institutions while preserving data privacy.

**License**: Apache 2.0 — all source files must include the copyright header.

## Repository Structure

```
FLIP/
├── flip-api/           # Central Hub API (Python/FastAPI)
├── flip-ui/            # Frontend UI (Vue 3 / TypeScript / TailwindCSS)
├── flip-utils/         # FLIP Python library (pip-installable flip-utils)
├── fl-services/        # FL Docker services + network provisioning, per backend (nvflare/, flower/)
├── fl-apps/            # FL app templates per backend
├── fl-tutorials/       # FL tutorials per backend, the shared dataset tooling (datasets/) and CPU-only tests (tests/)
├── map-apps/           # MONAI Application Package (MAP) templates for clinical deployment: classification/ (DICOM SR), segmentation/ (DICOM SEG), tests/
├── trust/
│   ├── trust-api/      # Trust API gateway (Python/FastAPI)
│   ├── data-access-api/# OMOP database queries (Python/FastAPI)
│   ├── imaging-api/    # DICOM image retrieval (Python/FastAPI)
│   ├── omop-db/        # Mocked OMOP database (PostgreSQL) + omop-db image build source & populate tooling (#834)
│   ├── orthanc/        # Mocked PACS server
│   ├── xnat/           # Mocked XNAT medical-imaging archive
│   ├── observability/  # Grafana + Loki monitoring stack (alloy/grafana/loki)
│   └── deploy/         # The trust node by target: compose/, scripts/, helm/, snowflake/, terraform/, ansible/
├── deploy/             # Central Hub: compose/, keycloak/, the shared *.mk
│   └── aws/            # Terraform/OpenTofu IaC for the hub only
├── docs/               # Sphinx documentation (ReadTheDocs)
└── scripts/            # Utility scripts (incl. check-fl-provisioned.sh — the `make up` FL-kit guard)
```

Detail lives with the code it describes. This file keeps what is true across the repo; each tree's own
`AGENTS.md` carries the rest. Add a fact to the nearest one, and here only when it holds across the repo:

| File | Covers |
|------|--------|
| `flip-api/AGENTS.md` | Hub service layout, migrations, the e2e smoke harness, the demo recorder, hub env vars (auth, email, model-file scanning), test data, auth rules |
| `trust/AGENTS.md` | Trust stack, kit files, trust data + seeding, XNAT/PACS env vars, trust-internal service auth, registration and keys, FL client isolation |
| `trust/*/AGENTS.md` | Per-service detail (trust-api, imaging-api, data-access-api, omop-db); the cohort security rules are in `trust/data-access-api/AGENTS.md` |
| `trust/deploy/AGENTS.md` | The trust node by target (Helm, Snowflake, Terraform on Azure and AWS, Ansible), site upgrades, the one-registry rule |
| `deploy/AGENTS.md` | Compose layer and the multi-instance knobs (`FLIP_INSTANCE`, `MAIN_ENV_FILE`, `DB_PORT`), `HUB`, dev image sourcing, Docker networks and Swarm mode |
| `deploy/aws/AGENTS.md` | Terraform, the CI plan/apply/drift flow, image tags and deploys |
| `fl-services/AGENTS.md` | FL images, provisioning, `FL_*` env vars, `FL_API_KEY`, NVFLARE project studies |
| `flip-utils/AGENTS.md` | The `flip` package: which modules are for app authors, the backend-extra and client/server rules, its release train, the PyPI README |
| `fl-tutorials/AGENTS.md` | Tutorials and the shared dataset tooling, the no-download rule for FL apps |
| `docs/AGENTS.md` | Sphinx docs index and build |
| `.github/AGENTS.md` | Every workflow, the PR path gate, image builds, the release pipeline, pre-commit hooks, issue metadata |

## Tech Stack

| Layer | Technology |
| ------- | ----------- |
| Backend APIs | Python 3.13, FastAPI, SQLAlchemy/SQLModel, Pydantic |
| Frontend | Vue 3, TypeScript, Vite, TailwindCSS, Pinia |
| Database | PostgreSQL (psycopg2 + SQLModel sync sessions; RDS with IAM auth in prod) |
| Package mgmt (Python) | UV (`uv sync`, `uv add`) |
| Package mgmt (JS) | npm |
| Testing | pytest (unit + integration), Vitest (frontend unit), Cypress (frontend e2e) |
| Linters/Formatters | Ruff (Python), MyPy (Python), ESLint (JS/TS) |
| Containers | Docker, Docker Compose, Docker Swarm mode (XNAT's Container Service jobs) |
| Infrastructure | Terraform/OpenTofu (AWS), Ansible (EC2 + on-prem provisioning) |
| FL frameworks | NVIDIA FLARE, Flower |
| Auth | AWS Cognito (stag/prod), Keycloak (development) |
| Storage | AWS S3 (stag/prod), RustFS (development) |
| CI/CD | GitHub Actions |

## Common Commands

### Running Services

```bash
make help                  # The everyday commands, by task (also `make -C trust help`, `make -C trust/deploy/helm help`, `make -C fl-tutorials help`)
make help-dev              # Every other root command, for platform developers
make -C <service dir> help  # A service Makefile's own targets (flip-api, flip-ui, flip-utils, fl-services/*, trust/*; not trust/xnat or trust/monailabel-demo)
make up                    # Start all services — pulls images from GHCR; needs no AWS. A first run also creates `.env.development` with its secrets, provisions the FL nets, fetches the trusts' XNAT plugins and turns on Swarm (FLIP#2492)
make up BUILD=true         # Same, but rebuild repo-built services from local source instead of pulling
make up-no-trust           # Start central hub only
make up-trusts             # Start trust services only
make down                  # Stop all services
make restart               # Stop and restart all
make restart-no-trust      # Recreate the flip-api container only (flip-db, FL services and trusts stay up; starts a stopped flip-db, keycloak or object-store)
make build                 # Build the hub and trust images (--no-cache; does not start); the FL images: `make build-fl`
make lock                  # Regenerate every uv.lock from its pyproject.toml
make ui                    # Start UI only
make ui-off                # Stop the UI container (no-op message when HUB is set — flip-ui runs from S3+CloudFront)
make up-pgadmin            # Start pgadmin only
make reset-keycloak        # Recreate the dev identity provider from deploy/keycloak/flip-realm.json (after editing it)
make generate-flower-hub-secrets  # Mint FLOWER_SUPEREXEC_SECRET + FLOWER_SUPERVISOR_KEY into the env file (run by `make up`; FORCE=1 rotates)
make generate-dev-secrets  # Fill the dev env file's POSTGRES_PASSWORD, AES_KEY_BASE64 and ADMIN_USER_PASSWORD placeholders (run by a first `make up`; never replaces a set value)
make clean                 # Remove the stack and its built images, then prune the whole host (asks first; YES=1 skips)
make clean-object-store    # Empty the dev object store (stop RustFS, remove ./object-store/)
make reset                 # Stop the dev stack and delete its data, hub and trusts, keeping the env file and kits; no sudo (asks first; YES=1 skips)
make recreate-networks     # Remove + recreate all networks (every one a bridge, the trust networks included)
make central-hub           # Start flip-api + database (no UI)
make print-docker-tag      # Print the resolved DOCKER_TAG value
make check-aws-access      # Verify the AWS CLI is installed and credentials resolve (no longer part of `make up`)
make deploy-trust-k8s      # Deploy trust services to Kubernetes via Helm (forwards to trust/deploy/helm)
make undeploy-trust-k8s    # Remove trust services from Kubernetes
```

In development `make up` pulls the repo-built images from GHCR and mounts local `src/` on top; pass `BUILD=true` after
a dependency or Dockerfile change. Detail: [`deploy/AGENTS.md`](deploy/AGENTS.md#dev-image-sourcing-pull-by-default).

### Testing

```bash
make unit_test             # Unit tests of flip-api, flip-ui and the trust services (from root); every other tree has its own target
make integration_test      # flip-api + trust integration tests (from root)
make tests                 # flip-ui unit + e2e tests, then flip-api test suite (from root)
make -C fl-tutorials test  # ruff + both CPU-only pytest suites (tutorial-app + per-dataset; no GPU/dataset/FL image)
make -C flip-utils unit-test  # (or unit_test) ruff + format check + mypy + pytest for the flip package (not part of root unit_test; CI: unit-tests.yml)
make -C docs test          # docs GIFs fetcher/publisher suites + rst<->spec wiring guard (no network)
make e2e_smoke             # End-to-end smoke against a running stack (see below)
# From a service directory (e.g., flip-api/):
make test                  # ruff + mypy + pytest (unit + integration)
make unit_test             # Unit tests only
make integration_test      # Integration tests only (also available from root and trust/)
make local_test            # Tests without Docker
```

`make e2e_smoke` drives a whole project lifecycle against an already-running stack and is not run in CI: flags, the
per-tutorial targets and remote hubs are in [`flip-api/AGENTS.md`](flip-api/AGENTS.md#end-to-end-smoke-test). Running
a tutorial in the simulator is in [`fl-tutorials/AGENTS.md`](fl-tutorials/AGENTS.md#running-the-tutorials).

### Linting & Type Checking

```bash
uv run ruff check . --fix  # Lint with auto-fix
uv run mypy .              # Static type checking
git ls-files -z -- '*.py' '*.pyi' | xargs -0 uvx ruff@0.14.7 check --force-exclude           # CI's lint_python.yml, from the repo root
git ls-files -z -- '*.py' '*.pyi' | xargs -0 uvx ruff@0.14.7 format --check --force-exclude  # ...and its format check (drop --check to apply)
make checkov-lint          # Static checkov security lint over deploy/aws (credential-free; FLIP#1052/#1058)
make tflint-lint           # Static tflint lint over deploy/aws (unused declarations, provider constraints, AWS values; credential-free)
make -C deploy/aws lint   # Three of validate_terraform.yml's checks over that tree (terraform fmt, TFLint, Checkov); no env file needed (FLIP#1440)
```

Commands for one tree are in that tree's `AGENTS.md` (the table above): trust registration, kits and seeding in
`trust/`, trust nodes and site upgrades in `trust/deploy/`, migrations and test data in `flip-api/`, Docker
networks in `deploy/`, the release pipeline in `.github/`.

## Workflow Requirements

### Always Use Make Commands

When a Makefile target exists, always use it instead of raw commands. Make targets encapsulate correct flags,
environment setup, and command sequences:

- `make test` instead of raw ruff + mypy + pytest
- `make build` instead of raw docker compose build
- `make up`/`make down` instead of raw docker compose

### Always Verify Changes

After code changes, run verification before committing:

1. Identify affected services.
2. Run service-level test: `make test` (or `make unit_test` if no Docker).
3. For cross-service changes, run root-level: `make unit_test`.
4. For frontend changes: `cd flip-ui && npm run lint && npm run test:unit`
5. Fix all failures before committing.

### Documentation Check

After changes, evaluate if docs need updating:

| Change Type | Documentation to Review |
|-------------|------------------------|
| New service/component | `README.md`, `CONTRIBUTING.md` ("Adding a new service"), `docs/source/components.rst` |
| New API endpoints | `docs/source/components/component-central-hub.rst` (the hub's REST endpoint table), service `README.md` |
| Changed env vars | `.env.development.example`, the `AGENTS.md` that documents the variable (see Key Environment Variables), the `docs/source/deploy-flip/` page of the deployment that sets it |
| New dependencies | `docs/developer/dependencies.md` (cooldown, security floors, third-party images), service `README.md` |
| Changed deployment config | `deploy/README.md`, the matching page under `docs/source/deploy-flip/` |
| Central Hub AWS resources (`deploy/aws/*.tf`) | The architecture diagram's node map: [`deploy/aws/AGENTS.md`](deploy/aws/AGENTS.md#after-changing-the-hubs-aws-resources) |
| Trust node Terraform (`trust/deploy/terraform/**/*.tf`) | That tree's architecture script: [`trust/deploy/AGENTS.md`](trust/deploy/AGENTS.md#after-changing-trust-node-terraform) |
| New Make targets | The `AGENTS.md` nearest the Makefile. This file only for a command used across the repo |
| User-facing workflow changes | `docs/source/user-guides.rst` |
| A diagram or figure (docs or a README) | A FLIP-themed SVG from `docs/scripts/figures.py`, never Mermaid: [`docs/AGENTS.md`](docs/AGENTS.md#figures) |
| FL framework features | `docs/source/components/component-fl-nets.rst` |
| Trust service changes | `trust/README.md`, relevant `trust/*/README.md`, `docs/source/components/component-trust-apis.rst` |
| Auth/role changes | `docs/source/sys-admin/admin-user-roles.rst` |
| Agent instructions (this file, at any level) | Edit it directly; see *Agent instruction files* below |

### Agent instruction files (`AGENTS.md`)

Edit an `AGENTS.md` directly. `AGENTS.md` is the cross-tool standard and is the only copy: there is no `CLAUDE.md` beside it at any
level, neither as a file nor as a symlink — do not add one. Claude Code reads `AGENTS.md` only from version 2.1.277
onward and only where no CLAUDE-named file takes its place, so three situations hand a session **no project instructions
at all**, silently and without an error: a CLI older than 2.1.277; the `instructionFiles` option set to `claude-md`,
which is a user or managed setting that per-project settings cannot override; and, before 2.1.281, a session on Amazon
Bedrock or with telemetry disabled (upgrading fixes it). That check is also a trap for contributors — a personal
`CLAUDE.md`, `.claude/CLAUDE.md` or `CLAUDE.local.md` at or above the working directory is read instead of the root
`AGENTS.md`, so personal instructions belong in `~/.claude/`, never in a checkout. `CONTRIBUTING.md` carries the same
warning for humans; keep the two in step.

## Code Style & Conventions

### Python

- Line length: 120. Linter: Ruff (`[tool.ruff.lint]`, `preview = true`: `select = ['I', 'F', 'E', 'W', 'PT', 'UP006',
  'UP007', 'UP035', 'UP042', 'UP045']`; `UP042` enforces `StrEnum` over the legacy `(str, Enum)` pattern). Type checker:
  mypy.
- Docstrings: Google style, with `Args`/`Returns`/`Raises` sections where they say more than the signature does (always
  in `flip-utils`, whose reference is generated from them). Naming: snake_case. Imports: alphabetically sorted.
- Source layout: one package per service, named after it — under `src/` in flip-api and trust/omop-db (`src/flip_api/`,
  `src/omop_db_tools/`), at the service root in trust-api, imaging-api and data-access-api (`trust_api/`, …), and
  `flip/` in flip-utils. Tests: `tests/unit/` + `tests/integration/` in flip-api, `tests/unit/` in flip-utils; the trust
  APIs keep unit tests directly under `tests/` (by module) beside `tests/integration/`.
- Test placement: a test goes in `tests/integration/` if and only if it touches a real backing service (Postgres via
  `session` fixture, real AWS, a running sibling API, real Orthanc/XNAT/OMOP). If every external dependency is mocked,
  it's a unit test (in `tests/unit/` where the project has one). FastAPI `TestClient` alone does not make a test
  "integration". Tests for the tutorial tree live outside any service, in `fl-tutorials/tests/` — CPU-only, running in
  flip-utils' env (`flip-utils[nvflare,flower,full]`), with fixtures synthesised in-process; anything needing real
  training stays with the GPU simulator harness. See `CONTRIBUTING.md` ("Where does my test go?") for the canonical
  rule.
- flip-api's schema is owned by Alembic: a model change ships its revision in the same PR
  ([`flip-api/AGENTS.md`](flip-api/AGENTS.md#database-migrations)).

### JavaScript/TypeScript (flip-ui)

- Line length: 120. Linter: ESLint + TypeScript + Vue plugins.
- Components: PascalCase in `src/partials/` (reusable) and `src/pages/`.
- State: Pinia stores in `src/store/`. Icons: Iconify sets through unplugin-icons (`ph`, `mdi`, `heroicons-outline`,
  `healthicons`), each from its own `@iconify-json/*` devDependency; a new set needs its package added.

### General

- All files include Apache 2.0 copyright header.
- Commits must be signed off (DCO) as the configured git user, with no co-author or tool trailer: `git commit -s`
- Every issue is created with its type, an area label and the FLIP project, none of which `gh issue create` sets for
  you: [`.github/AGENTS.md`](.github/AGENTS.md#issues).
- PRs target `develop`. Branch naming: `[ticket_id]-[task_name]`.
- A PR body says why, what changes, how it was checked (the commands and what they printed) and what was not checked or
  is still owed. `gh pr create --body` does not apply `.github/pull_request_template.md`, so write those sections
  yourself, and give the PR one of the release-notes labels `.github/release.yml` sorts by (`make release-prepare`
  catches only a PR with no label at all; one with only an area label lands under "Other Changes").
- Comments describe the code as it is and the reason for it. What it used to be, and the review that changed it, belong
  in the commit message.
- A PR links its issue on the template's `Fixes #<issue>` line and has a title written for the release notes, which
  are built from PR titles: the issue's title usually fits, the branch name never does. The reviewer checks the change
  against the issue's acceptance criteria. No bot does either (FLIP#2257).
- A PR's assignee is whoever acts next: a review that leaves comments is a **Request changes** review, and each
  hand-over assigns the other person and unassigns yourself. Changes for someone else's PR go in a suggestion PR into
  their branch (`Suggestions for #<N>: …`). See `CONTRIBUTING.md` ("Reviewing pull requests").

## Environment Setup

1. Nothing for the env file: the first `make up` creates `.env.development` from the example with its secrets
   generated (`make generate-dev-secrets`). Copy it yourself first only to change a setting.
2. Per service: `cd <service-dir> && uv sync`
3. UI: `cd flip-ui && npm install`
4. AWS: `aws configure sso` (only for the optional OMOP vocabulary load, FL kit uploads and the AWS deploy targets — the
   dev hub and the example trusts need no AWS, FLIP#919/#1291/#1292)
5. Install AWS Session Manager plugin
6. `make create-networks`

### Key Environment Variables

Cross-cutting keys and URLs live here. The rest are documented where they are consumed:
**FL** (`FL_BACKEND`, `FL_PROVISIONED_DIR`, `FL_APP_BASE_DIR`, `BUNDLE_URL_ALLOWED_ORIGINS`,
`FL_KIT_SLOT_NAMES`) in
[`fl-services/AGENTS.md`](fl-services/AGENTS.md#environment-variables) ·
**dev object store** (`OBJECT_STORE_*`) in
[`deploy/AGENTS.md`](deploy/AGENTS.md#dev-object-store-flip1291) ·
**multi-instance** (`FLIP_INSTANCE`, `MAIN_ENV_FILE`, `DB_PORT`) in
[`deploy/AGENTS.md`](deploy/AGENTS.md#multi-instance-environment-variables) ·
**XNAT/PACS** (`XNAT_PORT`, `PACS_*`, `DQR_*`) in
[`trust/AGENTS.md`](trust/AGENTS.md#xnat-and-pacs-environment-variables) ·
**hub auth, email, kit download and model-file scanning** (`ENFORCE_MFA`, `EMAIL_BACKEND`, `FL_KITS_URI`,
`MAX_MODEL_FILE_BYTES`, `MAX_RESULTS_FILE_BYTES`,
`PRE_SIGNED_URL_EXPIRATION_SECONDS`, the two model-file buckets, `ALLOWED_MODEL_FILE_EXTENSIONS`,
`PICKLESCAN_*`, `BANDIT_TIMEOUT_SECONDS`, `SCHEDULER_MALWARE_SCAN_RECONCILE_RATE`, DB auth) in
[`flip-api/AGENTS.md`](flip-api/AGENTS.md#hub-environment-variables).

- `HUB` — the hub a command targets: `prod`, `stag`, or unset for development. Derived once, in `deploy/env_mode.mk`:
  [`deploy/AGENTS.md`](deploy/AGENTS.md#hub-the-hub-a-command-targets).
- `AES_KEY_BASE64` — the platform-wide key for the hub↔trust payload envelope (AES-256-GCM); byte-identical on the hub
  and every trust container that decrypts. `TRUST_API_KEY` and `TRUST_INTERNAL_SERVICE_KEY` are per-trust and live
  only in that trust's kit file; the kit files are the trust roster:
  [`trust/AGENTS.md`](trust/AGENTS.md#keys-and-the-trust-roster).
- `FL_API_KEY` — the key flip-api presents to every FL API:
  [`fl-services/AGENTS.md`](fl-services/AGENTS.md#environment-variables).
- The per-job credential and the dev `KEYCLOAK_ADMIN_*` secrets:
  [`flip-api/AGENTS.md`](flip-api/AGENTS.md#hub-environment-variables).
- `CENTRAL_HUB_API_URL` — public base URL of flip-api (with `/api`); read by flip-ui and trust-api. In prod this is the
  CloudFront URL.
- `FLIP_API_INTERNAL_URL` — Central-Hub-internal base URL of flip-api (with `/api`); read **only** by the FL server
  side: fl-server on NVFLARE, each run's ServerApp container (`fl-serverapp-net-<N>`) on Flower. Must resolve over the
  Docker network (e.g. `http://flip-api:8000/api`), never the CloudFront URL: the FL server's callbacks stay on the
  hub's own network, and on a platform-managed estate it has no route to the public edge.

## Deployment Architecture

- **Cloud-Only**: Central Hub (ECS Fargate) + Trust (EC2) on AWS
- **Hybrid**: Central Hub on AWS + Trust on local/on-prem host
- Trusts poll Central Hub over HTTPS (outbound only). No inbound ports on trust hosts.
- SSH access via AWS SSM Session Manager only (no port 22 open).

## CI/CD

GitHub Actions. Every workflow, the PR path gate, Terraform in CI and the image builds are described in
[`.github/AGENTS.md`](.github/AGENTS.md). What any change should know:

- On a PR into `develop` a service test suite runs only when the PR touches the paths it covers; a skipped job is the
  normal result otherwise. A PR into `main` runs everything.
- `lint_python.yml` runs `ruff check` and `ruff format --check` over every tracked Python file (the two `uvx` lines
  under Linting above).
- **Merging to `main` changes production infrastructure**, and a push to `develop` applies to staging.
- An image is published only after its service's tests pass on `develop` or `main`. A branch push builds no image:
  dispatch the build workflow (`gh workflow run docker_build_<service>.yml --ref <branch>`).
- A new workflow with a `pull_request` trigger carries the shared `concurrency` block, and a new service test workflow
  with a push path filter is gated the same way as the others and listed in `GATED_WORKFLOWS`.
- Pre-commit hooks (secret scanning, lock-file sync, generated files): `pre-commit install`. CI enforces the same.

## Security Rules

- Never commit secrets/credentials (pre-commit hooks enforce this).
- SSH-over-SSM mandatory (no port 22 exposed).
- Never bypass TLS (`curl -k` prohibited).
- No workflow runs on `pull_request_target` (FLIP#2257): it gives a run that any fork PR can start the repository's
  write token and secrets, and GitHub blocks it in public repositories by default since 2 December 2026. We removed
  our one use rather than allow it through an org policy; see `docs/developer/ci-checks.md`, "CI checks on forks".
  `.github/tests/workflows/test_no_pull_request_target.py` fails if one is added.
- Use `AES_KEY_BASE64` for trust communication encryption (AES-256-GCM envelope; the key-match and flag-day rules are in
  [`trust/AGENTS.md`](trust/AGENTS.md#keys-and-the-trust-roster)).
- Hub user auth is provider-shaped (`AUTH_BACKEND`): Cognito in stag/prod, Keycloak in development. Trusts
  authenticate to the hub with per-trust API keys, and fl-server callbacks with a per-job credential bound to the
  model: [`flip-api/AGENTS.md`](flip-api/AGENTS.md#authentication-rules).
- Trust-internal service key for trust-api / imaging-api → imaging-api / data-access-api auth (per-trust; minted by the
  hub at registration, never stored there); the fl-client holds only a key derived from it. See **Trust-internal
  Service Authentication** below.
- FL clients intentionally have no Central Hub credentials.
- FL apps never download at run time, and every `torch.load` in them passes `weights_only=True`:
  [`fl-tutorials/AGENTS.md`](fl-tutorials/AGENTS.md#fl-apps-never-download-at-run-time-1206).
- The fl-client is on its own network, not the trust network, and mounts only its own net's slice of the images tree:
  [`trust/AGENTS.md`](trust/AGENTS.md#fl-client-isolation).
- An NVFLARE job is submitted in its project's NVFLARE study, which is what narrows a job pod's mount to one project:
  [`fl-services/AGENTS.md`](fl-services/AGENTS.md#nvflare-project-studies-flip1678).
- Cohort queries are validated trust-side; the hub and UI checks are not security controls, and no layer uses a
  keyword denylist. Cohort SQL runs as one read-only statement, and database error text never leaves
  data-access-api. Row-level routes serve only the approved cohort's frozen membership and are gated on
  `COHORT_QUERY_THRESHOLD` distinct subjects:
  [`trust/data-access-api/AGENTS.md`](trust/data-access-api/AGENTS.md#cohort-security-rules).
- Do not hardcode env values in Dockerfiles or compose files.
- CI writes to Hugging Face by trusted publishing (an OIDC exchange per run), never a stored `HF_TOKEN`; people use
  their own fine-grained tokens. FLIP's repos are in the `londonaicentre` organisation, and the `aicentreflip`
  account is kept only so its old URLs keep redirecting:
  [`docs/developer/hugging-face.md`](docs/developer/hugging-face.md).
- A trust node pulls every image from `ghcr.io/londonaicentre`, third-party ones as digest-pinned mirrors, and never
  from `docker.io`: [`trust/deploy/AGENTS.md`](trust/deploy/AGENTS.md#a-trust-node-pulls-from-one-registry-1721).
- 72-hour supply-chain cooldown on Python/npm package installs — enforced by uv `exclude-newer` (`[tool.uv]` in every
  locked uv project's `pyproject.toml`) and npm `min-release-age` (`flip-ui/.npmrc`, requires npm >= 11.10 which Node 24
  LTS ships), backstopped by a `uv lock --check` CI gate in `secret-scanning.yml`. See `docs/developer/dependencies.md`.

## Trust-internal Service Authentication

Every trust-internal call (trust-api, imaging-api, fl-client → imaging-api / data-access-api) carries
a shared-secret header named by `TRUST_INTERNAL_SERVICE_KEY_HEADER`, compared with `hmac.compare_digest`.
trust-api and imaging-api send the per-trust `TRUST_INTERNAL_SERVICE_KEY` from the kit file, which opens
every control route. The fl-client runs researcher code, so it gets only `TRUST_FL_CLIENT_KEY` — the
SHA-256 of `flip-fl-client:<key>`, derived by `trust/Makefile` and the Helm chart — which opens only
`/cohort/dataframe` and the image download/upload routes. Each route accepts exactly one of the two.
Each trust gets a distinct key, which the hub mints at registration and never stores. `/health` stays
unauthenticated, as do FastAPI's `/docs`,
`/redoc` and `/openapi.json` outside `ENV=production` (the route map, no data). User-uploaded
training code never handles the header — it calls `flip.*` and the package forwards it.

Threat model, per-service code paths and key rotation:
[`trust/AGENTS.md`](trust/AGENTS.md#trust-internal-service-authentication).
