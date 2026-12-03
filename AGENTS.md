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
├── fl-services/        # FL Docker services + network provisioning, per backend (Makefile owns build/provision/up/down/submit; flower also up-secure): fl-services/nvflare/{fl-base,fl-server,fl-client,fl-api-base, provision/{net-*_project_*.yml, scripts/, workspace-{dev,stag,prod}/ gitignored}}, fl-services/flower/{fl-base,superlink,supernode,fl-api-flower,fleet-proxy (the SuperLink's only trust-facing listener, Fleet API routes alone — #1517; the same image with `runtime-routes.map` is the ServerApp's runtime proxy), supervisors (the SuperLink runs under a supervisor that restarts it per run with only the selected trusts' keys, and each run's ServerApp is its own one-run container — #2162), provision/{scripts/, creds/ gitignored}} (#622)
├── fl-apps/            # FL app templates per backend: fl-apps/nvflare/{standard,evaluation,fed_opt} (all Client-API), fl-apps/flower/{standard,evaluation} + check_required_files.sh (cross-backend CI validator at root)
├── fl-tutorials/       # FL tutorials per backend (all FLARE ones are Client-API apps): both trees are <backend>/<category>/<name> (#1500): fl-tutorials/nvflare/{image_*,tabular_classification,tabular_causal_discovery}/…, fl-tutorials/flower/{image_classification/xray_classification,image_segmentation/{3d_spleen_segmentation,3d_prostate_segmentation},image_evaluation/3d_spleen_segmentation_evaluation,tabular_classification/ehr_risk_prediction,tabular_causal_discovery/biomarker_causal_discovery} (`fl-tutorials/Makefile` forwards by FL_BACKEND — the repo-root Makefile forwards no tutorial target; a tutorial is addressed by <name> on both); xray classification, Ark+ fine-tuning (`arkplus_fine_tuning`) and the two Ark+ evaluations (`arkplus_baseline_classification_evaluation`, `arkplus_multimodel_classification_evaluation`; all three FLARE-only, on the raw Ark+ checkpoint from `make download-raw-checkpoint`), spleen seg/eval, prostate zonal seg (PI-CAI, nnU-Net-planned, Flower only), image generation (brain MRI latent diffusion in two jobs, chest X-ray diffusion; FLARE-only), EHR risk prediction (tabular/OMOP-only, Synthea open data → `make -C trust load-synthea-ehr`), biomarker causal discovery (tabular/OMOP-only; bootstrapped FCI federated as pooled statistics through the plain FedAvg job; real ADNI data under the reader's own licence → `make -C fl-tutorials convert-adni-cohort ADNI_DIR=<IDA download>`, nothing derived from it committed — the tutorial-contract skill's access-controlled shape). Shared dataset tooling in fl-tutorials/datasets/ (download/derive/enrich, single copy for both backends — the download-*-data + upload-spleen-labels / upload-prostate-labels targets), outputs in the shared gitignored fl-tutorials/data/. fl-tutorials/datasets/utils/ holds the OMOP CDM contract shared by the per-dataset generation chains (#1092): schemas, concept mappings, the per-project surrogate-key blocks (omop_ids.py), the one verification gate (verify_omop_tables.py --project <name>) and the deterministic NIfTI→DICOM writer + synthetic identities (dicom_writer.py, synthetic_identity.py) the converters share. fl-tutorials/datasets/arkplus/ downloads the Ark+ chest X-ray splits (TRAIN + HOLD-OUT) backing the three Ark+ tutorials; fl-tutorials/datasets/xrays_mini_300/ downloads the reference x-ray dataset backing xray_classification (both backends). spleen and brain_mri carry the full chain from a public MSD download (`convert-<dataset>-to-dicom`, `create-<dataset>-metadata-table`, `build-<dataset>-omop-tables`, `build-<dataset>-canonical`, `verify-<dataset>-dicom`, `seed-<dataset> KIT=`, plus the reproducible-path/verification targets); their DICOM sets are regenerated locally and never published (only the OMOP tables + metadata table go to HF). cxr carries the OMOP conversion only (`reproduce-cxr-omop`) because image generation lives in the private londonaicentre/xraycat. Plus fl-tutorials/tests/ — CPU-only pytest over the tutorial transform chains (#871) plus a static `min_clients` wiring guard covering fl-apps/flower too, run by `make -C fl-tutorials test`
├── map-apps/           # MONAI Application Package (MAP) templates for packaging FLIP-trained models for clinical deployment: map-apps/{classification,segmentation} (DICOM SR / DICOM SEG output templates) + map-apps/tests/
├── trust/
│   ├── trust-api/      # Trust API gateway (Python/FastAPI)
│   ├── data-access-api/# OMOP database queries (Python/FastAPI)
│   ├── imaging-api/    # DICOM image retrieval (Python/FastAPI)
│   ├── omop-db/        # Mocked OMOP database (PostgreSQL) + omop-db image build source & populate tooling (#834)
│   ├── orthanc/        # Mocked PACS server
│   ├── xnat/           # Mocked XNAT medical-imaging archive
│   ├── observability/  # Grafana + Loki monitoring stack (alloy/grafana/loki)
│   └── deploy/         # The trust node, split by artefact (#1213, #1438): compose/ (compose_trust.*.yml, Compose on a host), scripts/ (trust lifecycle + node self-test scripts: new_trust, sync/distribute kits, onboard_onprem_trust, site_upgrade, selftest_*; tests in scripts/tests/), plus the four below
│       ├── helm/       # The same stack as Helm chart `flip-trust` for Kubernetes. Holds no AWS credentials and never fetches the FL participant kit: stage it onto the node first with `make -C trust/deploy/helm stage-kit KIT=<CODE> HUB=<env> KIT_SRC=<kit dir> KUBE_CONTEXT=<ctx>`, which copies it to `fl-kit/` under the kit file's `FLIP_DATA_ROOT` (FLIP#2113), else its `FL_KIT_DIR` — the kit file is the one place the path is set (FLIP#2042): `sync-kit` renders it as `flClient.kitHostPath` (required whenever flClient.enabled with the default `flClient.kit.source=hostPath`), and a deploy that would change the path a release mounts is refused unless `KIT_MOVED=1`. On a managed node pool (AKS) the kit lives in a Secret instead: `make -C trust/deploy/helm kit-secret KIT_SRC=<slot kit dir>` (a Flower kit must hold only `ca.crt` and its own credential) and `flClient.kit.source=secret`, which `values-aks.yaml` sets along with Postgres data below `lost+found` and the vocab load off. The OMOP core vocabulary is likewise staged, never fetched in-cluster (FLIP#923): `make -C trust/deploy/helm download-vocab` (host-side, AI Centre bucket access) or an Athena export, then `stage-vocab KIT=<CODE> HUB=<env> VOCAB_DIR=<folder> KUBE_CONTEXT=<ctx>` (to `omop-vocab/` under the kit's `FLIP_DATA_ROOT`, else `/opt/flip/omop-vocab`) and the kit's `OMOP_VOCAB_DIR` set to the path it printed (→ `omopDb.vocabLoad.hostPath`). Platform overlays go in `PLATFORM_VALUES`, or in the kit file's `K8S_PLATFORM_VALUES` so every deploy and upgrade of that trust keeps them. Automatic upgrades go in `AUTO_UPGRADE=1` or the kit's `K8S_AUTO_UPGRADE=true` (FLIP#1644): the release is recorded with `HELM_DRIVER=configmap`, the trust Secret is applied outside the release by `apply-trust-secret` (the chart refuses `autoUpgrade.enabled` with `secrets.create`), and `preflight` refuses a deploy whose driver cannot see the live release, since `--install` would put a second one on top. A trust that runs XNAT upgrades the same way (FLIP#2071): the agent runs the xnat-init hook (`--set xnat.initJob.enabled=true`), and the xnat-db dump a PostgreSQL major change needs is the chart's own pre-upgrade hook (`xnat.db.migrateDump`), which stops xnat-web first and starts it again if the dump fails. On AWS the EC2 equivalent is the EC2 root's `make -C trust/deploy/terraform/aws/ec2 stage-kit KIT=<CODE>`, which stages for the trust's REGISTERED slot after `register-trusts`. Deploys carry one wait budget, `HELM_TIMEOUT` (default `30m`), bounding helm's remaining hooks, the core-workload rollout wait (one budget shared across them) and the `kubectl wait` in `xnat-init`; `deploy` is `deploy-release` (helm + rollout wait) then `xnat-init`, and which target failed says whether the release landed, since make turns every failed recipe into exit 2 (FLIP#1645). Set below a plain `helm install`'s xnat-init hook duration it fails *after* Helm has applied the new spec, so the error names helm rather than the wait that expired (FLIP#1228). `xnat-web` is `strategy: Recreate` for a related reason: a singleton on a ReadWriteOnce volume cannot surge a second pod, so under the default RollingUpdate the rollout stalls and the old pod keeps serving the old plugin jars however long the deploy waits. XNAT runs the plugins built into the `xnat-web` image and downloads none at start, so a plugin bump is one change on every platform: `trust/xnat/artifacts.manifest`, then a new image. Verify the DICOM path with `make -C trust/deploy/helm status` (checks XNAT on every running xnat-web pod lists every plugin and answers its DQR route) and `smoke-cstore` (a real C-STORE through the mocked PACS, then requires the receiver's own evidence that the object landed — a new `received.log` line or prearchive object — and fails on an importer error in `dicom.log` or the xnat-web log; `dicom.log` is XNAT's error log, so its growth never counts as receipt, FLIP#1411) — a C-ECHO never reaches XNAT's importer and passes while every store aborts. `make -C trust/deploy/helm selftest` runs the trust self-test checklist (the VM node self-test's, FLIP#1406) against the deployed release and writes a JSON + markdown report (FLIP#1390)
│       ├── snowflake/  # The same stack as Snowpark Container Services specs (epic #1589, #1582): one SPCS service per container, rendered from the kit by `render_specs.py`; `make -C trust/deploy/snowflake render|mirror-images|sync-kit|up|down|suspend|status|selftest KIT=<CODE> SNOW_CONNECTION=<name>` (`DRY_RUN=true` prints the SQL; `SNOW_CONNECTION` has no default). Object names come from `naming.py`, the same contract the Terraform root uses. Secrets reach Snowflake only through `sync-kit` (SQL on stdin, never argv); a service is CREATEd when absent, else `ALTER … FROM SPECIFICATION` (Snowflake has no `CREATE OR ALTER SERVICE`), never `OR REPLACE`, which would drop the xnat-db / Orthanc block volumes
│       ├── terraform/  # Trust infrastructure, one root per target with its own state, reading nothing from the hub (#1438). azure/ (#1390): bootstrap root (state, budget alert; no outbound IP, the node's network owns its egress), modules/network, vm root whose cloud-init installs flip-node (provisions with trust/deploy/ansible/azure.yml, runs the hubless self-test), and aks root (a one-node AKS cluster for the flip-trust chart, instead of the VM); one Makefile per root as on AWS (vm/, aks/; bootstrap, test and lint in azure/'s own, FLIP#1787), the VM over Run Command, AZ_SUBSCRIPTION mandatory. aws/ (#1528, #1439): ec2/ is one EC2 node in any account, an existing subnet by default or its own VPC + NAT gateway, no inbound rule, SSM only, kit read scoped to its slot; its Makefile needs only the kit file; inside an LZA account it needs the estate firewall to allow its pinned `PRIVATE_IP` (no internet egress there otherwise, FLIP#1784); eks/ (#1439) is an EKS cluster for the flip-trust chart (nodes in one zone, API open to the operator's IP only, EBS CSI default class, XNAT's archive on EFS so Container Service pods can mount it on any node); shares aws/modules/network with ec2/; `make join TARBALL=` installs the kit and deploys, `undeploy` must run before `destroy` (the chart's EBS volumes are not in Terraform). The Snowflake/SPCS trust (#1581, epic #1589) is THREE roots with separate state, one role each: terraform/snowflake-identity/ is the FLIP_<CODE>_* roles, their hierarchy and the SERVICE deploy user, applied once as the role that administers users (USERADMIN on an account that hands out no ACCOUNTADMIN); terraform/snowflake-platform/ is the break-glass tier, applied rarely by a PERSON user with MFA holding ACCOUNTADMIN, or with `account_admin = false` the role that owns objects, in which case nothing account-wide is applied (the single account-level grant of exactly CREATE DATABASE + CREATE COMPUTE POOL + EXECUTE TASK, the hub EAI (off by default) with USAGE to the deploy/service roles, account network/password/session policies, the event table + EVENT_TABLE parameter in a small FLIP_PLATFORM database, the resource monitor); terraform/snowflake/ is the least-privilege workload tier applied routinely as FLIP_<CODE>_DEPLOY_USER with key-pair auth (trust database + schemas, warehouse, compute pools (auto-suspend is mandatory: resource monitors do not cover SPCS, and a nightly task suspends what is left), image repository, SSE stages, and grants on those objects). FLIP_<CODE>_ADMIN is retired; the deploy role owns what it creates and grants on its own objects, which needs no MANAGE GRANTS. No remote-state coupling: all three roots derive every name from trust_code. Terraform holds no secret value: `make sync-kit` (#1582) writes the kit into Snowflake SECRETs, and the workload root only declares the future grants that cover them. Backend is a partial config (local + OpenTofu state encryption on the test account, a site-chosen remote backend in production); CI is static and credential-free
│       └── ansible/    # roles/ — ONE set of trust-host roles (base packages, docker, dirs with the uid rules, FL kit by source s3|precreate|none, observability config, S3 vocab) composed by onprem.yml (site-owned host; no data — `make -C trust up-trust` seeds it) and by aws-ec2-host.yml (EC2: AWS CLI, CloudWatch agent, seed, vocabulary, GPU host), which aws-ec2.yml (a node from terraform/aws/ec2, inventory from that root) imports. onprem.yml is still driven by `make -C deploy/aws provision-local-trust KIT=<CODE> HUB=<hub>` (needs the hub env file — the known exception to "the hub's tree holds only the hub")
├── deploy/             # Central Hub (#1438: unprefixed is the hub, trust/ is the trust, the cloud comes last): compose/ (the hub compose files, dev/prod × flower/nvflare; relative to deploy/, so every call passes --project-directory deploy), keycloak/ (the dev identity provider's realm, FLIP#919), the shared *.mk; FL network provisioning lives under fl-services/<backend>/
│   └── aws/            # Terraform/OpenTofu IaC for the hub only (no trust since #1438), plus the bastion play bastion.yml. deploy/providers/AWS/GNUmakefile forwards `make -C deploy/providers/AWS …` here for one release
├── docs/               # Sphinx documentation (ReadTheDocs)
└── scripts/            # Utility scripts (incl. check-fl-provisioned.sh — the `make up` FL-kit guard)
```

Detail lives with the code it describes. This file keeps what is true across the repo; each tree's own
`AGENTS.md` carries the rest:

| File | Covers |
|------|--------|
| `flip-api/AGENTS.md` | Hub service layout, migrations, the e2e smoke harness, the demo recorder, hub env vars (auth, email, model-file scanning) |
| `trust/AGENTS.md` | Trust stack, kit files, trust data + seeding, XNAT/PACS env vars, trust-internal service auth |
| `trust/*/AGENTS.md` | Per-service detail (trust-api, imaging-api, data-access-api, omop-db) |
| `deploy/AGENTS.md` | Compose layer and the multi-instance knobs (`FLIP_INSTANCE`, `MAIN_ENV_FILE`, `DB_PORT`) |
| `deploy/aws/AGENTS.md` | Terraform, the CI plan/apply/drift flow, image tags and deploys |
| `fl-services/AGENTS.md` | FL images, provisioning, `FL_*` env vars |
| `fl-tutorials/AGENTS.md` | Tutorials and the shared dataset tooling |
| `docs/AGENTS.md` | Sphinx docs index and build |

The `flip-utils/`, `fl-services/`, `fl-apps/`, and `fl-tutorials/` trees hold the FL base library, Docker services,
app templates, and tutorials for both FLARE and Flower. Both
backends are also provisioned in-tree (gitignored): `deploy/fl_backend.mk` points `FL_PROVISIONED_DIR` per-backend at
`fl-services/nvflare/provision/workspace-dev` (nvflare) or `fl-services/flower/provision/creds` (flower) — see
[`fl-services/nvflare/README.md`](fl-services/nvflare/README.md) and
[`fl-services/flower/README.md`](fl-services/flower/README.md).

## Tech Stack

| Layer | Technology |
| ------- | ----------- |
| Backend APIs | Python 3.13, FastAPI, SQLAlchemy/SQLModel, Pydantic |
| Frontend | Vue 3, TypeScript, Vite, TailwindCSS, Pinia |
| Database | PostgreSQL (psycopg2 + SQLModel sync sessions; RDS Proxy + IAM auth in prod) |
| Package mgmt (Python) | UV (`uv sync`, `uv add`) |
| Package mgmt (JS) | npm |
| Testing | pytest (unit + integration), Vitest (frontend unit), Cypress (frontend e2e) |
| Linters/Formatters | Ruff (Python), MyPy (Python), ESLint (JS/TS) |
| Containers | Docker, Docker Compose, Docker Swarm (XNAT) |
| Infrastructure | Terraform/OpenTofu (AWS), Ansible (EC2 + on-prem provisioning) |
| FL frameworks | NVIDIA FLARE, Flower |
| Auth | AWS Cognito (stag/prod), Keycloak (development) |
| Storage | AWS S3 (stag/prod), RustFS (development) |
| CI/CD | GitHub Actions |

## Common Commands

### Running Services

```bash
make up                    # Start all services — pulls images from GHCR; needs no AWS (run `make -C trust prepare-artifacts` first for the trusts' XNAT plugins, and again after a pull that changes `trust/xnat/artifacts.manifest`)
make up BUILD=true         # Same, but rebuild repo-built services from local source instead of pulling
make up-no-trust           # Start central hub only
make up-trusts             # Start trust services only
make down                  # Stop all services
make restart               # Stop and restart all
make restart-no-trust      # Recreate the flip-api container only (flip-db, FL services and trusts stay up; honours DEBUG; starts a stopped flip-db, keycloak or object-store)
make build                 # Build all Docker images (standalone, --no-cache; does not start)
make lock                  # Regenerate every uv.lock from its pyproject.toml
make ui                    # Start UI only
make ui-off                # Stop the UI container (no-op message when HUB is set — flip-ui runs from S3+CloudFront)
make up-pgadmin            # Start pgadmin only
make reset-keycloak        # Recreate the dev identity provider from deploy/keycloak/flip-realm.json (after editing it)
make generate-flower-hub-secrets  # Mint FLOWER_SUPEREXEC_SECRET + FLOWER_SUPERVISOR_KEY into the env file (run by `make up`; FORCE=1 rotates)
make clean                 # Remove all stopped containers, networks, and images
make clean-object-store    # Empty the dev object store (stop RustFS, remove ./object-store/)
make recreate-networks     # Remove + recreate all networks (bridge, except the two trust networks: overlay, for the XNAT swarm stack)
make central-hub           # Start flip-api + database (no UI)
make print-docker-tag      # Print the resolved DOCKER_TAG value
make check-aws-access      # Verify the AWS CLI is installed and credentials resolve (no longer part of `make up`)
make debug SERVICE=<name>  # Restart service in debug mode (port 5678)
make debug-off SERVICE=<name>
make debug-all             # Debug all API services
make debug-off-all         # Remove all debug modes
make deploy-trust-k8s      # Deploy trust services to Kubernetes via Helm (forwards to trust/deploy/helm)
make undeploy-trust-k8s    # Remove trust services from Kubernetes
```

#### Dev image sourcing: pull-by-default

In development (`HUB` unset), `make up` **pulls** the repo-built services
(`flip-api`, `trust-api`, `imaging-api`, `data-access-api`, `orthanc`, `omop-db`) from GHCR
rather than building them — they carry `image:` + `pull_policy: always` in the dev
compose, with local `src/` bind-mounted on top so live reload still runs your
working copy. Pass `BUILD=true` (e.g. `make up BUILD=true`) to rebuild from source
instead — required after a dependency (`uv.lock`/`pyproject.toml`) or Dockerfile
change, since those live in the image layer, not the mounted `src/`. It also builds the
XNAT images (`xnat-web`, `xnat-db`, `xnat-nginx`, via `make -C trust/xnat build`, which fetches
the WAR and plugins) and deploys them at the unpublished `:dev` tag — the swarm agent re-pulls a
tag on every deploy and would replace a local `:stag` build with the registry's. Tags are
daemon-wide, so a second stack on the host (a release check) passes its own: `XNAT_TAG=<tag>` on
the command line (e.g. `make up BUILD=true XNAT_TAG=rel0130`).

- **Prerequisite:** be logged into GHCR (`docker login ghcr.io`) and have the
  `${DOCKER_TAG}` tag published (dev defaults to `:stag`, the `develop` build).
  A failed pull fails the bring-up; it does not fall back to a build.
- **`flip-ui` is the exception** — it has no published GHCR image, so it always
  builds locally. `make build` remains the standalone `--no-cache` builder.
- Stag/prod are unchanged: `HUB=stag|prod` selects the prod compose (baked
  `image:`-only services, no mounts).

### Testing

```bash
make unit_test             # Unit tests of flip-api, flip-ui and the trust services (from root); every other tree has its own target
make integration_test      # flip-api + trust integration tests (from root)
make tests                 # flip-ui unit + e2e tests, then flip-api test suite (from root)
make -C fl-tutorials test  # ruff + both CPU-only pytest suites (tutorial-app + per-dataset; no GPU/dataset/FL image)
make -C flip-utils unit-test  # ruff + format check + mypy + pytest for the flip package (not part of root unit_test; CI: unit-tests.yml)
make -C docs test          # docs GIFs fetcher/publisher suites + rst<->spec wiring guard (no network)
make e2e_smoke             # End-to-end smoke against a running stack (see below)
# From a service directory (e.g., flip-api/):
make test                  # ruff + mypy + pytest (unit + integration)
make unit_test             # Unit tests only
make integration_test      # Integration tests only (also available from root and trust/)
make local_test            # Tests without Docker
```

### End-to-End Smoke Test

`make e2e_smoke` (from root) drives a full project lifecycle against an **already-running stack**:
create project → submit cohort query → wait for image pull → run FL training → download results. It
is the scripted form of the manual UI sanity-check, is **not run in CI**, and is long-running — run
it in the background.

```bash
make e2e_smoke                                  # defaults track FL_BACKEND (default nvflare)
make e2e_smoke FL_BACKEND=flower
make e2e_smoke EXTRA_ARGS="--project-id <UUID>" # reuse an approved project, skip the ~6 min re-pull
make e2e_smoke EXTRA_ARGS="--no-imaging"        # tabular-only project (has_imaging=false, FLIP#1071)
make e2e_smoke EXTRA_ARGS="--trusts <CODE>"  # HUB unset: vocabulary-free query_novocab.sql, so a Helm NO_VOCAB_LOAD=1 trust works
```

The spleen and prostate tutorials additionally need a **data-enrichment** step (label upload to XNAT)
between the image pull and training; `make -C flip-api e2e_smoke_spleen` and `e2e_smoke_prostate` carry it. Full flag reference, the
enrichment contract, the `$`-escaping trap, smoking a remote (stag / prod / LZA) hub and the
both-backends switch: [`flip-api/AGENTS.md`](flip-api/AGENTS.md#end-to-end-smoke-test).

Tabular-only cohorts (`has_imaging=false`, FLIP#1071) skip the imaging stage entirely; the EHR
risk-prediction tutorials are the first such cohort and have their own target,
`make e2e_smoke_ehr [FL_BACKEND=flower]`, which pins `--no-imaging` for you. The biomarker causal-discovery
tutorial is the second: `make e2e_smoke_causal [FL_BACKEND=flower]`, after the licence holder's converted ADNI
cohort has been loaded into the **local** dev trusts (`make -C trust load-adni-cohort TRUST_INDEX=<1|2>
OMOP_DB_PORT=<5434|5436>`); the FL images carry causal-learn through flip-utils' `full` extra.

### Running FL Tutorials Locally

```bash
make -C fl-tutorials list-tutorials
make -C fl-tutorials download-xray-data                  # xray dataset (HF); spleen: download-spleen-data
make -C fl-tutorials download-arkplus-finetuning-data    # Ark+ TRAIN splits (HF, ~6.3 GB): arkplus_fine_tuning
make -C fl-tutorials download-arkplus-eval-data          # Ark+ HOLD-OUT splits (HF, ~1.6 GB): the two arkplus evaluation tutorials
make -C fl-tutorials run-tutorial TUTORIAL=xray_classification
make -C fl-tutorials run-tutorial TUTORIAL=xray_classification FL_BACKEND=flower   # Flower's simulator (sim-tutorial is the same)
make -C fl-tutorials test                                # ruff + both CPU-only pytest suites (tutorial-app + per-dataset)
```

`make run` delegates to `make sim` (FLARE simulator, needs a GPU; per-tutorial `make export` builds
the job config without one). `run-tutorial` / `run-all-tutorials` run the simulator on both backends,
and `sim-tutorial` is an alias for `run-tutorial` on both — on Flower, a `flwr run` against a SuperLink
flwr starts itself. On both backends the FL images and the submit path are exercised by `make e2e_smoke`. Mock OMOP
data is generated in-tree per dataset under `fl-tutorials/datasets/`. Tutorial layout, the simulator
paths, the dataset regeneration chains and their verification gate:
[`fl-tutorials/AGENTS.md`](fl-tutorials/AGENTS.md). FL image building (`make build-fl`, the `:dev`
tag): [`fl-services/AGENTS.md`](fl-services/AGENTS.md).

### Linting & Type Checking

```bash
uv run ruff check . --fix  # Lint with auto-fix
uv run mypy .              # Static type checking
git ls-files -z -- '*.py' '*.pyi' | xargs -0 uvx ruff@0.14.7 check --force-exclude           # CI's lint_python.yml, from the repo root
git ls-files -z -- '*.py' '*.pyi' | xargs -0 uvx ruff@0.14.7 format --check --force-exclude  # ...and its format check (drop --check to apply)
make checkov-lint          # Static checkov security lint over deploy/aws (credential-free; FLIP#1052/#1058)
make tflint-lint           # Static tflint lint over deploy/aws (unused declarations, provider constraints, AWS values; credential-free)
make -C deploy/aws lint   # Three of validate_terraform.yml's checks over that tree (terraform fmt, TFLint, Checkov); no env file needed (FLIP#1440)
make mirror-images [CHECK=1]        # Copy the third-party images a trust node runs into ghcr.io/londonaicentre/mirror/ by digest, from trust/deploy/mirror-images.manifest (FLIP#1721); CHECK=1 only verifies
```

### Azure trust node (FLIP#1390)

```bash
make -C trust/deploy/terraform/azure help                                   # bootstrap, test, lint; the node is vm/, the cluster aks/ (FLIP#1787)
make -C trust/deploy/terraform/azure bootstrap AZ_SUBSCRIPTION="<name>" STATE_SA=<unique> ALERT_EMAIL=<you>
make -C trust/deploy/terraform/azure/vm init plan apply AZ_SUBSCRIPTION="<name>"
make -C trust/deploy/terraform/azure/vm selftest-kit AZ_SUBSCRIPTION="<name>" FL_BACKEND=nvflare  # pack the FL kit HERE, put it in the kit drop
make -C trust/deploy/terraform/azure/vm selftest report AZ_SUBSCRIPTION="<name>" FL_BACKEND=nvflare  # node fetches that kit and self-tests on it
make -C trust/deploy/terraform/azure/vm kit-upload AZ_SUBSCRIPTION="<name>" TARBALL=<flip-trust-kit-….tar.gz>
make -C trust/deploy/terraform/azure/vm join AZ_SUBSCRIPTION="<name>" NAME=<blob> KIT=<kit> HUB=<env>  # install a hub-registered kit + up-onprem-trust
make -C trust/deploy/terraform/azure/vm destroy AZ_SUBSCRIPTION="<name>"
make -C trust/deploy/terraform/azure/aks init plan apply AZ_SUBSCRIPTION="<name>"  # AKS instead of the VM (refused while the VM exists)
make -C trust/deploy/terraform/azure/aks start AZ_SUBSCRIPTION="<name>"     # start, then admit your current IP to the API server (allow-ip after an IP change; stop, destroy)
make -C trust/deploy/terraform/azure/aks join TARBALL=<kit tarball> KIT=<CODE> HUB=<env> [MOCK_PACS=1]  # kit file + values-secrets + kit Secret, then deploy (the chart with values-aks/-small-node, no vocab load); selftest, clear-jobs
make -C trust/deploy/terraform/azure test lint                              # credential-free checks: lint = fmt + tflint + checkov (CI: validate_terraform_azure.yml "Azure node checks")
make -C trust selftest-node FL_BACKEND=nvflare                        # on the node itself: hubless self-test + report
```

`AZ_SUBSCRIPTION` is mandatory and never defaults to the CLI's subscription; no target skips
Terraform's confirmation. The node receives kits only through the **kit drop** (`modules/kit_drop`: shared
keys off, firewall = node subnet + operator IP, one-day blob expiry), fetched with its managed identity — never
provisioned on the node and never in a Run Command parameter. Detail: [`trust/deploy/terraform/azure/README.md`](trust/deploy/terraform/azure/README.md).

### Debugging

```bash
make debug SERVICE=flip-api        # Start a service in debug mode
make debug SERVICE=trust-api       # Available: flip-api, trust-api, imaging-api, data-access-api, fl-api-net-1
make debug-off SERVICE=flip-api    # Stop debug mode (same service names as `debug`)
```

Debug ports (hub `API_DEBUG_PORT`, trust `TRUST/IMAGING/DATA_ACCESS_DEBUG_PORT`) publish on
`127.0.0.1` only, so the debugger must attach from the same host — for a remote dev box, tunnel the
port (SSH/SSM) rather than exposing it on the LAN.

### Test Data

```bash
make -C flip-api create_testing_projects   # Create test projects
make -C flip-api backfill_cohort_snapshots # Freeze the approved-cohort membership of approved projects that have none
                                           # (e.g. approved before FLIP#857); EXTRA_ARGS="--dry-run" previews
make -C flip-api delete_testing_projects   # Clean up test data
make seed-demo-projects                    # Curated radiology catalogue in honest lifecycle states
                                           # (EXTRA_ARGS="--cleanup" removes it again)
make capture-demo-project EXTRA_ARGS="--project-id <uuid> --slug <name>"  # Capture a project from the running hub as
                                           # public-demo fixtures under flip-ui/mocks/demo/projects/<name>/ (FLIP#1746)
make -C trust seed-trusts PROJECTS="cxr_project"   # Seed the RUNNING dev trusts with a published DICOM set (#1100)
make -C trust seed KIT=GSTT PROJECTS="…"   # one trust; seed-omop / seed-orthanc for one half
make -C trust remove-stray-studies KIT=BDMS PROJECTS=arkplus_project DRY_RUN=1  # before seeding Ark+ on a trust the pre-#2084 loader filled (AICP, BDMS)
make -C fl-tutorials seed-spleen KIT=GSTT      # spleen / brain_mri: DICOMs regenerate locally (#1221), so their
make -C fl-tutorials seed-brain-mri KIT=GSTT   # seeding runs from fl-tutorials (CANONICAL_DIR / DICOM_SOURCE / TABLES_DIR)
```

**Trust data has one path — seeding (FLIP#1101/#1187).** `make up` starts each trust's omop-db and
Orthanc on empty volumes and then seeds them from the published canonical tables at the version
pinned in `trust/.data_version` — the one pin for OMOP and Orthanc together, a data version being a
git tag on `aicentreflip/trust-data`. Only an empty store is seeded, so a pin bump is an explicit
re-seed (the release checklist names it). What seeds, and the publishing rule:
[`trust/AGENTS.md`](trust/AGENTS.md#trust-data-seeding-and-versioning).

### Demo Video Recorder

`make demo-video` records the full end-to-end walkthrough against the **live dev stack** and
assembles one mp4 (local dev tool, not run in CI; Playwright segments plus off-camera platform waits).
Prerequisites, the `DEMO_ARGS` flags and the demo users:
[`flip-api/AGENTS.md`](flip-api/AGENTS.md#demo-video-recorder).

`make -C trust/monailabel-demo demo-video KIT=<CODE> XNAT_EXPERIMENT=<session>` records the MONAI Label
walkthrough on a live trust (Playwright on the trust host: spleen CT segmented in the XNAT OHIF viewer,
exported, converted by `export_mask`); it fails unless the NIfTI appears. See
[`trust/monailabel-demo/README.md`](trust/monailabel-demo/README.md).

### Database migrations (flip-api)

flip-api's PostgreSQL schema is owned by **Alembic** (`flip-api/src/flip_api/db/migrations/`), not `SQLModel.metadata.create_all`. The flip-api entrypoint runs `alembic upgrade head` before seeding at boot (fail-fast). Any schema-affecting change to `flip-api/src/flip_api/db/models/*.py` **must** ship a revision in the same PR — the integration drift guard (`flip-api/tests/integration/test_migrations.py`) fails otherwise.

```bash
make -C flip-api migration MESSAGE="..."   # autogenerate a revision (flip-db must be up); then review it
make -C flip-api migrate                   # alembic upgrade head
make -C flip-api migration_current         # show current revision
```

### Docker Swarm Commands

```bash
docker swarm init                          # Initialize Swarm mode
docker network rm deploy_trust-network-1   # Remove trust network
docker network rm deploy_trust-network-2   # Remove trust network
make create-networks                       # Create all networks
docker compose --project-directory deploy -f deploy/compose/compose.development.yml exec <service> <command>
docker compose --project-directory deploy -f deploy/compose/compose.development.yml run --rm <service>
```

### Trust Registration & Key Setup

```bash
make new-trust TRUST_CODE=<CODE> TRUST_NAME="..."  # Scaffold trust/.env.<CODE>.<env>
make register-trusts                  # Register the shipped dev roster (trust/.env.*.development.example)
make register-trust KIT=<CODE>        # Register one trust + fill its kit (creds + hub-shared block)
make rotate-trust-keys KIT=<CODE>     # Reissue one trust's api + internal-service keys; staged (old key works until first use of the new one), REVOKE_OLD=1 cuts it off at once
make -C trust rotate-internal-service-key KIT=<CODE> HUB=<env>  # Compose site only: rotate TRUST_INTERNAL_SERVICE_KEY alone (the hub never checks it)
make sync-trust-kit KIT=<CODE> HUB=<env>   # Rotation only: refresh hub-shared values in trust/.env.<CODE>.<env>
make sync-trust-kits                  # Refresh every locally-present kit file
```

Per-trust lifecycle, run from `trust/` (KIT handling differs per target: `down-fl-clients` loops over every registered kit; `down-fl-clients-kit` and `down-trust-ec2` require `KIT=<CODE>`; the `debug-*` targets default to the first dev kit when KIT is omitted):

```bash
make -C trust prepare-artifacts        # Download the dev XNAT plugins from upstream, checksum-pinned in trust/xnat/artifacts.manifest (no AWS; ARTIFACTS_DIR=<dir> offline). `make up` only checks the cache (#1292)
make -C trust install-kit FILE=<downloaded kit> [HUB=stag] [KIT=<CODE>] [DELETE=1]  # Install a kit downloaded from the FLIP UI on a Compose trust host (FLIP#1852): prompts for the passphrase, creates or updates trust/.env.<CODE>.<hub> (HUB defaults to prod), stages the FL files in its FL_KIT_DIR. An update kit never touches the trust's keys, site-local lines or DOCKER_TAG/DOCKER_FL_TAG
make -C trust prepare-host-dirs KIT=<CODE> HUB=prod  # As ROOT, once, by whoever prepares an on-prem host: every bind-mount source with its container uid, and the unpacked FL kit to its client's uid, owner-only (#1964), deletes nothing; bring-up only checks ownership (#1723). A kit whose FLIP_UID/FLIP_GID are the operator's ids needs neither: its containers run as them (#1731)
make -C trust down-fl-clients          # Stop + remove FL client containers for every registered kit, rest of the stack stays up
make -C trust down-fl-clients-kit KIT=<CODE>  # Same, one kit
make -C trust down-trust-ec2 KIT=<CODE>       # Stop trust services + XNAT on an EC2-hosted trust
make -C trust debug-<SVC>          # Debug mode for one trust-internal service directly (SVC one of data-access-api, imaging-api, trust-api — what root `make debug` forwards to)
make -C trust debug-<SVC>-off      # Stop it
make -C trust check-governance KIT=<CODE>   # Validate the trust's governance document (FLIP#1259) — both halves, host Python, starts nothing
make -C trust omop-db-roles KIT=<CODE>      # Re-apply the OMOP read-only role's grants in a RUNNING omop-db from the script its image ships (upgrade-trust runs it; the chart's postStart hook is the Kubernetes equivalent)
make -C trust reload-governance KIT=<CODE>  # Apply an edited document to a LIVE trust: data-access-api (+ FLARE clients), checks the logged digest
make -C trust reconvert-nifti KIT=<CODE> [PROJECT="<id> ..."] [LAUNCH=1] [WAIT=<min>] [MAX_ATTEMPTS=<n>] [RELAUNCH_UNFINISHED=1]  # Convert archived scans with DICOM and no NIfTI by Container Service bulk launch; report only without LAUNCH (trust/deploy/helm/TROUBLESHOOTING.md §2.3e)
make -C trust/deploy/helm sync-project-studies [PROJECTS="<id> ..."] [FL_NET=net-1]  # Not needed since v0.16: NVFLARE job pods build each project's study entry at launch; writes only the operator's study file (FLIP#1678)
make -C trust/deploy/helm upgrade-agent-tick [DRY_RUN=1]  # Auto-upgrade trusts: one agent tick now, from the trust's own CronJob; DRY_RUN=1 prints the decision only (FLIP#2173)
```

### Release pipeline (FLIP#1608)

```bash
make release-prepare TAG=vX.Y.Z [DRY_RUN=1]          # version bumps + make lock + empty Release checks; refuses unlabelled merged PRs
make release-instance TAG=vX.Y.Z [PR=<n>] [PORT_OFFSET=10000] [FORCE=1]  # isolated rel<XYZ> instance, every image built here (release-gates runs it)
make release-verify TAG=vX.Y.Z                       # the instance runs this commit (tags, working dir, /health, AES key)
make release-gates TAG=vX.Y.Z [PR=<n>] [PORT_OFFSET=…] [GATES=a,b] [CONTINUE=1] [KEEP=1]  # GPU host: unit, integration, tutorials, instance, smokes, teardown -> release-gates/<TAG>/*.json
make release-record TAG=vX.Y.Z [PR=<n>] [APPLY=1]    # Release checks section of .github/RELEASE_NOTES_TEMPLATE.md from those results
make release-main-check TAG=vX.Y.Z [PR=<n>] [OWED=<file>]  # read-only: develop->main PR ready? + after-merge checklist (or the gh pr create command)
```

Scripts in `scripts/release/` (stdlib only, so the GPU host's plain `python3` runs them), tests in
`scripts/tests/test_release_scripts.py`. The agent procedure on top: `.agents/skills/release/SKILL.md` (`/release`).

### Site release upgrades (FLIP#1204)

```bash
make upgrade-onprem-trust KIT=<CODE> [TAG=vX.Y.Z] [FL_TAG=…] [FORCE=1] [YES=1] [ALLOW_CHECKOUT_DRIFT=1]  # operator: readiness checklist → data-safe upgrade; a release TAG is refused unless the checkout is at that tag (exit 6) — `git fetch --tags origin && git checkout vX.Y.Z` first
make -C trust upgrade-trust KIT=<CODE> HUB=<env> [TAG=…]                 # the verb itself (pull, recreate, XNAT in place)
make -C trust/deploy/terraform/aws/ec2 check-node KIT=<CODE> HUB=<env>   # the same check on an EC2 node, from the workstation over its docker context; that root's deploy and upgrade end with it
make check-onprem-trust KIT=<CODE>                                       # check the RUNNING Compose stack (FLIP#1449): the rows `make -C trust/deploy/helm selftest` reports, through docker; up-/upgrade-onprem-trust end with it and its result never changes theirs; starts no service, sends one sample study to XNAT unless TRUST_DATA_SEED=false; report under build/checks/
make -C trust/deploy/helm upgrade-trust-k8s KIT=<CODE> HUB=<env> TAG=… [KUBE_CONTEXT=…]  # Helm: sync-kit → global.image.tag
make -C trust/deploy/helm reseed KIT=<CODE> HUB=<env>   # sample-data trust after a .data_version bump: the seed hook fills only empty stores (FLIP#2111); Compose `make -C trust seed … CLEAR=1`, EC2 `make seed RESEED=1`
make -C trust/xnat xnat-db-remove-old-cluster KIT=<CODE> HUB=<env> [YES=1]  # after an xnat-db PostgreSQL major upgrade (FLIP#1812): list, then delete, the old cluster kept for a rollback (Helm: make -C trust/deploy/helm xnat-db-remove-old-cluster)
make -C trust/deploy/terraform/aws/ec2 upgrade KIT=<CODE> HUB=<env> TAG=… # EC2 node from that root (no re-seed)
make -C deploy/aws deploy-centralhub HUB=prod TAG=vX.Y.Z        # hub; the guard takes sha-<short7> or vX.Y.Z
```

A release (`v*.*.*` git tag from `release.yml`) rebuilds **every** image unfiltered and pushes `:vX.Y.Z`;
the four API images and both FL API images bake `FLIP_RELEASE` so `/health` names the build. `TAG` defaults to the release the
hub reports on `/api/health` — never "latest on GitHub" (a v0.6.0 site would pull an nvflare-2.9 client
against a 2.8 server). GitHub is only consulted to say a newer release exists: for a release target the
resolver reads GitHub's release list (5 s; unreachable is one line and changes nothing). A newer stable
`vX.Y.Z` is printed with both dates, but offered as a `[C/l]` choice only when the hub already runs it (its
tag or the `sha-` build of its commit); choosing it exits 4 with the `git checkout` to run. Otherwise it is a
warning. The resolver refuses (exit 5) a tag any site image was never built at — every
`sha-` build is path-filtered, so most `sha-` tags lack orthanc / omop-db / xnat-* / the FL client; the
opt-outs are `FL_TAG=` and the kit's `OMOP_DB_TAG` / `ORTHANC_TAG` / `XNAT_TAG` (on Helm:
`flClient|omopDb|orthanc|xnat.image.pin`, which beat `global.image.tag`). `up-trust` / `up-onprem-trust` / `restart-trust` / the EC2 root's `deploy` stay the
**first-install** verbs: they run `ensure-seeded` (seeds an empty OMOP or PACS) and `xnat-reset`, so never use them to move a live site.
The heartbeat reply carries `hub_version` + an AES-key fingerprint; trust-api's `/health` reports
`hub_version` / `hub_key_match` / `hub_key_fingerprint` (forgotten when a heartbeat fails), and the onboarding
checklist's *Hub-shared block current* row judges the KIT's key against that fingerprint — a refreshed kit on a
not-yet-recreated trust-api is a WARN the upgrade clears, not a FAIL that blocks it.
Runbook: `docs/source/sys-admin/admin-upgrading-sites.rst`.

## Workflow Requirements

### Always Use Make Commands

When a Makefile target exists, always use it instead of raw commands. Make targets encapsulate correct flags, environment setup, and command sequences:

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
| New service/component | `README.md`, `CONTRIBUTING.md`, `docs/source/components.rst` |
| New API endpoints | `docs/source/components/component-central-hub.rst` (the hub's REST endpoint table), service `README.md` |
| Changed env vars | `.env.development.example`, the `AGENTS.md` that documents the variable (see Key Environment Variables), the `docs/source/deploy-flip/` page of the deployment that sets it |
| New dependencies | `CONTRIBUTING.md`, service `README.md` |
| Changed deployment config | `deploy/README.md`, the matching page under `docs/source/deploy-flip/` |
| Central Hub AWS resources (`deploy/aws/*.tf`) | `deploy/aws/architecture/central_hub.py` — the drawn-node map; `tests/test_architecture_diagram.py` fails CI when a drawn resource disappears or a load-bearing one is added undrawn. Then `make aws-diagram` for the two README copies; `docs/source/deploy-flip/deploy-central-hub-aws-lza.rst` if the prose changes (the components page is deployment-agnostic) |
| Trust node Terraform (`trust/deploy/terraform/{aws/ec2,aws/eks,azure}/**/*.tf`) | That tree's `architecture/` script (`trust_ec2.py` / `trust_eks.py` / `trust_azure.py`): its `tests/test_architecture_diagram.py` fails when a drawn resource disappears or a load-bearing one is added undrawn. The docs build renders the figures on `deploy-flip-node-aws-ec2.rst` / `deploy-flip-node-aws-eks.rst` / `deploy-flip-node-azure.rst` + `deploy-flip-node-azure-aks.rst` |
| New Make targets | The `AGENTS.md` nearest the Makefile. This file only for a command used across the repo |
| User-facing workflow changes | `docs/source/user-guides.rst` |
| FL framework features | `docs/source/components/component-fl-nets.rst` |
| Trust service changes | `trust/README.md`, relevant `trust/*/README.md`, `docs/source/components/component-trust-apis.rst` |
| Auth/role changes | `docs/source/sys-admin/admin-user-roles.rst` |
| Agent instructions (this file, at any level) | Edit it directly. `AGENTS.md` is the cross-tool standard and is the only copy: there is no `CLAUDE.md` beside it at any level, neither as a file nor as a symlink — do not add one. Claude Code reads `AGENTS.md` only from version 2.1.277 onward and only where no CLAUDE-named file takes its place, so three situations hand a session **no project instructions at all**, silently and without an error: a CLI older than 2.1.277; the `instructionFiles` option set to `claude-md`, which is a user or managed setting that per-project settings cannot override; and, before 2.1.281, a session on Amazon Bedrock or with telemetry disabled (upgrading fixes it). That check is also a trap for contributors — a personal `CLAUDE.md`, `.claude/CLAUDE.md` or `CLAUDE.local.md` at or above the working directory is read instead of the root `AGENTS.md`, so personal instructions belong in `~/.claude/`, never in a checkout. `CONTRIBUTING.md` carries the same warning for humans; keep the two in step. |

## Code Style & Conventions

### Python

- Line length: 120. Linter: Ruff (`[tool.ruff.lint]`, `preview = true`: `select = ['I', 'F', 'E', 'W', 'PT', 'UP006', 'UP007', 'UP035', 'UP042', 'UP045']`; `UP042` enforces `StrEnum` over the legacy `(str, Enum)` pattern). Type checker: mypy.
- Docstrings: Google style, with `Args`/`Returns`/`Raises` sections where they say more than the signature does (always in `flip-utils`, whose reference is generated from them). Naming: snake_case. Imports: alphabetically sorted.
- Source layout: one package per service, named after it — under `src/` in flip-api and trust/omop-db (`src/flip_api/`, `src/omop_db_tools/`), at the service root in trust-api, imaging-api and data-access-api (`trust_api/`, …), and `flip/` in flip-utils. Tests: `tests/unit/` + `tests/integration/` in flip-api, `tests/unit/` in flip-utils; the trust APIs keep unit tests directly under `tests/` (by module) beside `tests/integration/`.
- Test placement: a test goes in `tests/integration/` if and only if it touches a real backing service (Postgres via `session` fixture, real AWS, a running sibling API, real Orthanc/XNAT/OMOP). If every external dependency is mocked, it's a unit test (in `tests/unit/` where the project has one). FastAPI `TestClient` alone does not make a test "integration". Tests for the tutorial tree live outside any service, in `fl-tutorials/tests/` — CPU-only, running in flip-utils' env (`flip-utils[nvflare,flower,full]`), with fixtures synthesised in-process; anything needing real training stays with the GPU simulator harness. See `CONTRIBUTING.md` ("Where does my test go?") for the canonical rule.
- Dependency injection: FastAPI `Depends()`. DB: sync SQLModel `Session` via `get_session()` — the `with Session(...)` block is load-bearing on error paths (FLIP#773). Prod authenticates through RDS Proxy with a per-connection IAM token (SQLAlchemy `do_connect` hook, passwordless engine URL).

### JavaScript/TypeScript (flip-ui)

- Line length: 120. Linter: ESLint + TypeScript + Vue plugins.
- Components: PascalCase in `src/partials/` (reusable) and `src/pages/`.
- State: Pinia stores in `src/store/`. Icons: Iconify sets through unplugin-icons (`ph`, `mdi`, `heroicons-outline`).

### General

- All files include Apache 2.0 copyright header.
- Commits must be signed off (DCO) as the configured git user, with no co-author or tool trailer: `git commit -s`
- Every issue carries its metadata from creation. The issue forms set some of it, but `gh issue create` uses none of
  them, so pass it yourself:
  - **Type** (`--type`, always): one of the org's types, `Bug`, `Feature`, `Task` or `Spike`. The type is what kind of
    work it is, so no `bug`/`enhancement` label on an issue. Those two labels are for PRs, which
    `.github/release.yml` sorts the release notes by.
  - **Area labels** (`--label`, at least one): `hub-api`, `ui`, `trust`, `imaging-xnat`, `omop-data`, `flip-utils`,
    `fl-nvflare`, `fl-flower`, `tutorials`, `map-apps`, `infra-aws`, `infra-k8s`, `infra-azure`, `infra-snowflake`,
    `onprem-compose`, `ci`, `testing`, `documentation`, `security`, plus `HDRS` for that award's work
    (`gh label list` has the descriptions).
  - **Project** (`--project FLIP`, always): board `londonaicentre/10`.
  - **Priority** (when known): the board's `Priority` field (`High` / `Medium` / `Low`), never a label. Set it on the
    project item after creating the issue, with `gh project item-edit`, looking up the field and option ids with
    `gh project field-list 10 --owner londonaicentre`.
  - **Milestone** (`--milestone`, only when scheduled): a milestone is a goal with a due date (`gh api
    repos/londonaicentre/FLIP/milestones`). Unscheduled work has none.
  - **Assignee** (`--assignee`) when someone is picking it up; **parent** (`--parent <epic>`) and `--blocked-by` /
    `--blocking` when it belongs to an epic or a dependency is known.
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
- A PR's assignee is whoever acts next: a review that leaves comments is a **Request changes** review, and each hand-over assigns the other person and unassigns yourself. Changes for someone else's PR go in a suggestion PR into their branch (`Suggestions for #<N>: …`). See `CONTRIBUTING.md` ("Reviewing pull requests").

## Environment Setup

1. `cp .env.development.example .env.development`
2. Per service: `cd <service-dir> && uv sync`
3. UI: `cd flip-ui && npm install`
4. AWS: `aws configure sso` (only for the optional OMOP vocabulary load, FL kit uploads and the AWS deploy targets — the dev hub and the example trusts need no AWS, FLIP#919/#1291/#1292)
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
**hub auth, email, kit download and model-file scanning** (`ENFORCE_MFA`, `EMAIL_BACKEND`, `FL_KITS_URI`, `MAX_MODEL_FILE_BYTES`, `MAX_RESULTS_FILE_BYTES`,
`PRE_SIGNED_URL_EXPIRATION_SECONDS`, the two model-file buckets, `ALLOWED_MODEL_FILE_EXTENSIONS`,
`PICKLESCAN_*`, `BANDIT_TIMEOUT_SECONDS`, `SCHEDULER_MALWARE_SCAN_RECONCILE_RATE`, DB auth) in
[`flip-api/AGENTS.md`](flip-api/AGENTS.md#hub-environment-variables).

- `HUB` — the hub a command targets: `prod`, `stag`, or unset for development (a `PROD=…` argument fails at parse time naming the `HUB=` equivalent). It selects the hub env file `.env.<hub>` and the kit file `trust/.env.<CODE>.<hub>`; `deploy/aws` targets refuse to run without it, and the on-prem trust verbs default to `HUB=prod`. Its meaning is derived **once**, in `deploy/env_mode.mk` (`ENV`, `ENV_FILE_NAME`, `__DCKR_SUFFIX`, `ENV_CLASS` = `prod|stag`, `IS_DEPLOYED`, and `kit_file`, which also finds a kit under its pre-#1479 name and prints the rename), included at the top of the root, `deploy/aws`, `trust`, `trust/xnat`, `trust/deploy/helm`, `fl-services/{nvflare,flower}` and `flip-ui` Makefiles; a misspelt `HUB` fails at parse time instead of falling through to the development shape (`deploy/aws/tests/test_env_mode.py` pins the table)
- `AES_KEY_BASE64` — the platform-wide key for the hub↔trust payload envelope: AES-256-GCM (base64 of `{"v":1,"kid":"shared","iv","ct"}`; version, kid and a caller-supplied *context* — `task:<task_type>`, `project_id`, `xnat_setup_path` — bound into the tag, so every `encrypt`/`decrypt` call site passes the same `context=` and a payload sealed for one purpose does not open for another). A site older than v0.7.0 still speaks the incompatible AES-CBC format and upgrades together with its hub, by the procedure in `docs/source/deploy-flip/deploy-central-hub.rst`. Must be byte-identical on the hub and every trust container that decrypts (trust-api, imaging-api, data-access-api) and decode to exactly 32 bytes — every `get_aes_key()` refuses a 16- or 24-byte key rather than silently running AES-128/192; a mismatch fails closed as `Invalid payload: failed authentication` on every task (imaging-api / data-access-api answer the FL client with a 400). The envelope is one `utils/encryption.py`, copied to each of the four services and held identical by `scripts/check_encryption_sync.sh`; only `utils/aes_key_source.py` (where the key is read from) differs per service. On stag/prod the hub's copy is what the CI Terraform apply wrote into Secrets Manager from the GitHub environment — reconcile the operator env file from deployed state (`deploy/aws/scripts/reconcile_ci_env.py`), never the other way round. Per-trust keys are the FLIP#845 follow-up.
- A remote trust operator only needs their kit file (`trust/.env.<KIT>`) — no hub `.env.<env>` needed on trust hosts.
  See `trust/README.md` for the standalone-operator quick-start.
- `TRUST_API_KEY` — single per-trust plaintext API key, lives only in that trust's kit file (`trust/.env.<CODE>.<env>`), never on the hub. Minted by `register_trust` on the command-line route, or by the first kit download from the UI (`POST /trust/{trust_id}/kit`, FLIP#1852) for a trust added with Add Trust, which has no keys (`api_key_hash` NULL) until then
- Job credential — not an env var: flip-api mints one per FL job at dispatch (`fl_service.start_training`), stores its SHA-256 on `fl_job.credential_hash` and sends the plaintext to the FL API with the app. The fl-server callback routes (`/model/{id}/status|logs|metrics` and the results upload, `/model/{id}/results-upload[/part|/complete|/abort]`) require it in `X-Job-Credential`, and accept it only for the model of that job, while the job is still reporting (`flip_api/auth/job_callback.py`). Delivery to the job is `JOB_CREDENTIAL_DIR` in [`fl-services/AGENTS.md`](fl-services/AGENTS.md#environment-variables).
- `FL_API_KEY` — the key flip-api presents to every FL API (`fl-api-net-N`), which requires it on every route but `/health` (`fl_api/utils/auth.py`, byte-identical in both backends — `scripts/check_fl_api_validation_sync.sh`); header name `FL_API_KEY_HEADER` (default `X-FL-API-Key`) on both sides. Dedicated to that hop: the FL API holds nothing that opens the hub. Dev: `make up` mints it into the env file (`make generate-fl-api-key`); ECS: the `fl_api_key` field of the `FLIP_API` secret, a `secrets` entry of the flip-api, fl-api and Flower key-registration tasks (`TF_VAR_FL_API_KEY`, GitHub environment secret `FL_API_KEY`). The fl-api security group admits flip-api's SG (and itself, for the one-shot) — not the VPC.
- `KEYCLOAK_ADMIN_PASSWORD` / `KEYCLOAK_ADMIN_CLIENT_SECRET` — dev only: the local Keycloak's admin-console password and the secret of its `flip-api-admin` client (shared by the realm import and flip-api). Neither has a default in the compose or in `DevSettings`; `make up` mints both into the env file (`make generate-keycloak-secrets`, `FORCE=1` rotates), and a dev hub without the secret fails at boot.
- `TRUST_INTERNAL_SERVICE_KEY_HEADER` — HTTP header name for trust-internal service auth, sent by every caller (trust-api, imaging-api, fl-client) on every call to imaging-api or data-access-api. Default `X-Trust-Internal-Service-Key`.
- `TRUST_INTERNAL_SERVICE_KEY` — per-trust plaintext key carried in the trust's kit file (`trust/.env.<CODE>.<env>`), minted with `TRUST_API_KEY` (by `register_trust`, or by the first kit download from the UI). Read by every trust-internal container; used by trust-api / imaging-api / data-access-api / fl-client to authenticate one another inside the trust. Each trust uses a distinct key — see the **Trust-internal Service Authentication** section below for the threat model. Per-trust scope: the hub mints it and returns it once, and never stores it.
- Trusts are NOT enumerated in the hub env file. The kit files (`trust/.env.<CODE>.<env>`) ARE the roster: `make new-trust TRUST_CODE=<CODE> TRUST_NAME="..."` scaffolds one, `make register-trust KIT=<CODE>` registers it. A site on a Compose host can instead take its kit from the UI (FLIP#1852): Add Trust, then its Trust Admin (`CAN_MANAGE_TRUST_KIT`) or a hub admin downloads it from the trust card and the host runs `make -C trust install-kit`; the hub stores no kit, passphrase or plaintext key. Helm, EC2 and Azure nodes keep the command-line route.
- `CENTRAL_HUB_API_URL` — public base URL of flip-api (with `/api`); read by flip-ui and trust-api. In prod this is the CloudFront URL.
- `FLIP_API_INTERNAL_URL` — Central-Hub-internal base URL of flip-api (with `/api`); read **only** by fl-server. Must resolve over the Docker network (e.g. `http://flip-api:8000/api`), never the CloudFront URL: the FL server's callbacks stay on the hub's own network, and on a platform-managed estate it has no route to the public edge.

## Deployment Architecture

- **Cloud-Only**: Central Hub (ECS Fargate) + Trust (EC2) on AWS
- **Hybrid**: Central Hub on AWS + Trust on local/on-prem host
- Trusts poll Central Hub over HTTPS (outbound only). No inbound ports on trust hosts.
- SSH access via AWS SSM Session Manager only (no port 22 open).

## CI/CD

GitHub Actions: `test_flip_api.yml`, `test_flip_ui.yml`, `test_trust_*.yml` (per trust-service CI —
`test_trust_data_access_api.yml`, `test_trust_imaging_api.yml`, `test_trust_trust_api.yml`,
`test_trust_omop_db.yml`, `test_trust_xnat.yml`, plus `test_trust_data_tools.yml` for the
orthanc/omop-db data-publishing scripts and `test_trust_kit_scripts.yml` for `scripts/**` +
the compose files' container-identity contract, plus the repo-level `tests/` (root Makefile) and
`.github/tests/` (workflows and actions) trees), `fl-tutorials-tests.yml`, `test_map_apps.yml`,
`docker_build_*.yml` (per-service GHCR publish; the application images and
`docker_build_omop_db.yml` are gated on that service's test workflow, the five
`docker_build_xnat_{db,dcm2niix,export_mask,nginx,web}.yml` on `test_trust_xnat.yml`, while
`docker_build_orthanc.yml` and `docker_build_monailabel.yml` publish straight from a push — see "Docker image builds" below), `validate_terraform.yml` for the hub tree and, each on its own paths so a change runs only its own tree's checks, `validate_terraform_azure.yml`, `validate_terraform_aws_node.yml` and `validate_terraform_snowflake.yml` for the trust roots (FLIP#2021) (fmt/validate for every root, including the Snowflake trust roots `trust/deploy/terraform/snowflake-identity`, `trust/deploy/terraform/snowflake-platform` and `trust/deploy/terraform/snowflake` with their own tflint/checkov/pytest job, FLIP#1581; a trust root is deliberately absent from the plan/apply/drift workflows, which drive the hub's state; plus a tflint lint (`make tflint-lint`) + a checkov security lint over `deploy/aws/**` — IAM policy content plus promoted posture checks; static, credential-free; local run `make checkov-lint` from the repo root, or all three static checks with `make -C deploy/aws lint` (the AWS Makefile's parse-time env guards stand aside when every goal is a static one, FLIP#1440), deliberate breadth/posture suppressed in-code with `# checkov:skip=<ID>:<rationale>` — FLIP#1052, FLIP#1058; plus an `AWS deploy tests` job running the credential-free pytest suite in `deploy/aws/tests/` over the stack's static artefacts — rendered templates, deploy scripts, and Terraform source itself, including the Cognito `callback_urls` = browser CORS allowlist invariants), `terraform_plan.yml`, `terraform_apply.yml`, `publish_ui.yml` (reusable; the flip-ui publish after an apply, FLIP#1186), `terraform_drift.yml`, `lint_python.yml` (`ruff check` + `ruff format --check` over every tracked Python file — the only lint that reaches the trees outside a service directory (`scripts/`, `deploy/aws/`, `trust/deploy/`, `.github/tests/`, `docs/`, `fl-apps/`) and the only format check covering the whole repo (flip-utils, `trust/orthanc` and the trust data tools also check their own); unfiltered, ruff pinned, files from `git ls-files` so a gitignored path cannot hide a tracked file, no auto-fix; flip-api's generated Alembic revisions are excluded from both, in `flip-api/pyproject.toml`; shape pinned by `.github/tests/workflows/test_lint_python.py` — FLIP#1326), `secret-scanning.yml`, `docs.yml`.

Further workflows, grouped: **unit tests** — `unit-tests.yml` (flip-utils + the FLARE
fl-api-base, on push) and `unit-tests-heavy.yml` (flip-utils, GPU-adjacent suite, push or
manual dispatch). **Per-backend FL API** — `fl-api-test-flower.yml` / `fl-api-test-nvflare.yml`
(unit tests for each backend's `fl_api/`, push+PR to main/develop). **FL Docker images** —
`fl-docker-build-flower.yml` / `fl-docker-build-nvflare.yml` (build+push each backend's
`fl-services/<backend>/**` images on push to main/develop, or manual dispatch; also triggered
by `flip-utils/**` since the fl-base image bakes it in). **FL app/tutorial consistency guards**
— `fl-apps-check-required-files.yml` (CI backstop for the `fl-apps-required-files` pre-commit
hook), `fl-apps-check-tutorial-sync.yml` (the byte-identical pairs in
`scripts/check_tutorial_sync.sh`: the two FLARE Ark+ evaluation apps, the EHR nvflare↔flower files and every twin
pair's `query.sql` / `query_novocab.sql`; Flower `fl-apps/`/`fl-tutorials/` parity is derived from the
tree by `fl-tutorials/tests/test_flower_platform_parity.py`, run by `fl-tutorials-tests.yml`),
`fl-api-validation-sync.yml` (the two backends'
`fl_api/utils/validation.py` guards and their byte-identical `fl_api/utils/refusals.py` researcher-refusal
contract stay in sync), `encryption-sync.yml` (the hub-trust payload envelope, `utils/encryption.py`, and its test
suite are the same file in flip-api and the three trust APIs apart from the package name:
`scripts/check_encryption_sync.sh`), `fl_round_metrics_tests.yml` (tests over
`scripts/fl_round_metrics/**`). **Deploy-target tests** — `test_helm_chart.yml`
(`trust/deploy/helm/**`), `test_local_trust_playbook.yml`
(`trust/deploy/ansible/**` Ansible). **UI/release/branch hygiene** —
`lighthouse_flip_ui.yml` (Lighthouse audit of the login page and, signed in through the AWS-free hub, the main pages; on `flip-ui/**` less what the build never reads — docs, the Cypress suites, unit specs, the dev image — push/PR/manual),
`check-version-bump.yml` (blocks a PR to `main` from `develop` that doesn't bump the
flip-utils version), `check-package-metadata.yml` (validates flip-utils package metadata on
PRs to develop/main), `validate_branch_origin.yml` (PRs targeting `main` must originate from
`develop`, or from a `hotfix/*` branch for a hotfix release), `release.yml` (creates a GitHub Release on push to `main`, and publishes the versioned trust Helm chart to `oci://ghcr.io/londonaicentre/charts/flip-trust` once the image builds are green, via `trust/deploy/helm/scripts/package_chart.py` — FLIP#1646), `release-pypi.yml`
(publishes flip-utils to PyPI on push to `main`), `pr-release-notes-preview.yml` (previews
release notes on a PR to `main`), `regenerate_docs_gifs.yml` (re-records the docs GIFs from
Cypress on push to `develop` touching `flip-ui/src/**` or the Cypress docs harness —
`flip-ui/test/cypress/docs/**`, `flip-ui/cypress.docs.config.ts`, `flip-ui/scripts/videos-to-gifs.sh` — or
manual dispatch; the GIFs are not in git (FLIP#1236): a secret-free `record` job hands them to
a `publish` job in the `flip` environment, gated to `develop` (the environment is the shared CI one
and adds no isolation — the ref gate is the control), that publishes the recording as one commit on
`main` of the HF dataset `aicentreflip/docs-gifs` and writes nothing back to git — docs builds fetch the
newest recording, and `release.yml`'s `docs-gifs` job tags the one each release ships as `vX.Y.Z`, FLIP#1547),
`test_docs_scripts.yml` (`make -C docs test`: the fetcher/publisher/release-tagger suites under
`docs/tests/`, the rst-figure ↔ demo-spec wiring guard, and static guards over the regenerate and
release workflows' token scope, the `develop` gate and version minting).

### PR concurrency: a new push cancels the PR's earlier runs

Every workflow with a `pull_request` trigger carries the same `concurrency` block (FLIP#2021): the group is the workflow plus the PR number, so a new push to a PR cancels that PR's in-flight run, and on any other event it is the run's own id, so a push to `develop` or `main`, a tag or a manual dispatch is never cancelled and never queued behind another. Do not key the group on `github.ref`: on a branch GitHub keeps one pending run per group, and a third merge would cancel the second one's run. `.github/tests/workflows/test_pr_concurrency.py` holds a new workflow to the block and lists the exempt ones.

### PR path gate: service suites run only for the paths they cover (PRs into develop)

The service test workflows in `GATED_WORKFLOWS` (`scripts/tests/test_pr_paths_changed.py`: `test_flip_ui.yml`, `test_flip_api.yml`, the four `test_trust_*_api.yml`/`test_trust_omop_db.yml`, `test_trust_data_tools.yml`, `test_snowflake_specs.yml`, and `local_auth_smoke.yml` — the AWS-free hub boot, Keycloak login and object-store round-trip smoke, FLIP#919/#1291) fire on every PR but run their jobs only when the PR touches the paths they cover; a PR into `main` always runs everything. A `paths:` filter on `pull_request` cannot express that (one list for every target branch), so each workflow's first job calls the reusable `.github/workflows/pr_paths_changed.yml`, which runs `scripts/pr_paths_changed.py` against the PR's file list (`gh api pulls/N/files`, hence `pull-requests: read` on that job; a renamed file counts under its old name too, and a listing at the API's 3000-file cap, or shorter than the PR's `changed_files`, runs every suite) and every test job `needs: changes` + `if: needs.changes.outputs.run == 'true'` — a skipped job reports *skipped*, never a missing check. The gate's list is the workflow's push `paths:` filter **verbatim** (GitHub's own pattern syntax, `*` stops at `/`, `**` does not); `scripts/tests/test_pr_paths_changed.py` fails when the two drift, when a job in a gated workflow lacks the `needs`/`if` pair, or when a `paths:` filter appears on `pull_request`. Touching the gate itself (script or reusable workflow) re-runs every suite. A workflow's list must name every input its suite consumes, including the ones outside its own tree — the root `.env.development.example` (copied to `.env.development`, which `flip_api`/`trust_api`/`data_access_api` `config.py` read as their `env_file`) and the `deploy/*.mk` fragments the Makefiles parse-time-include — or a PR confined to one of those reaches `develop` with no service suite having run. Adding a service test workflow with a push path filter means gating it the same way and listing it in the test's `GATED_WORKFLOWS`. `docs.yml` and the secret-scanning workflow stay unfiltered on purpose.

### Terraform runs in CI (FLIP#962)

`validate_terraform.yml` does the credential-free `fmt`/`validate` pass for the hub tree, and
`validate_terraform_azure.yml`, `validate_terraform_aws_node.yml` and `validate_terraform_snowflake.yml` do it
for the trust roots, each on its own paths (FLIP#2021). On top of that, these
OIDC-authenticated workflows drive real state — no long-lived AWS keys in GitHub: `terraform_plan.yml`
(plan staging on every PR touching `deploy/aws/**`), `terraform_apply.yml` (every push to
`develop` → stag, which starts staging first and stops it again after a hold; every push to `main` → **prod**),
`terraform_drift.yml` (nightly plan, one issue per environment; it stands down while staging is stopped), and
`staging_lifecycle.yml` (staging-only power on/off plus a 03:30 UTC nightly stop guard, FLIP#1596), and
`staging_candidate.yml` (dispatch only, from develop: tags develop's head `vX.Y.Z-dev.N`, builds the trust images at it and
publishes the trust chart, so staging trusts on the auto-upgrade `staging` channel follow develop, FLIP#2173). **Merging to `main` changes production infrastructure.** After a successful apply the
`ui` job calls the reusable `publish_ui.yml` (FLIP#1186): a credential-free build job, then a publish
job under the bootstrap module's bucket-only `AICentre-FLIPUiPublishRole` (`TF_UI_PUBLISH_ROLE_ARN`)
running `deploy/aws/scripts/publish-ui.sh`, the same script `make deploy-ui` runs. A held
apply holds the UI too.

Three guards make the unattended apply safe (`resolve-image-tags.sh` pins this commit's sha tag;
`check-fl-plan-impact.sh` classifies a plan that would kill an in-flight training run, which then waits for approval of the `fl-quiesce-<env>` environment; with `FL_QUIESCE_AUTO_<STAG|PROD>=true` the apply also quiesces FL itself first and staging skips the approval, FLIP#2209;
`check-sg-replacement.sh` refuses a security-group replacement that cannot work, FLIP#2093), and Terraform
inputs reach CI through `deploy/aws/scripts/compose-ci-env.sh` — so **adding an `export TF_VAR_…` line means
also updating that script's manifest, all three workflow `env:` blocks, and both GitHub
environments**. Which estate a run targets is the `TF_HUB` variable on the GitHub environment
(`stag` | `prod`, the `deploy/env_mode.mk` selector, which picks the env file and the AWS profile). It has no
fallback, so an unset one fails the run — and repointing an estate at another AWS account is a value change, never a workflow edit (FLIP#1199, "Repointing CI at the LZA
accounts"). Full detail: [`deploy/aws/AGENTS.md`](deploy/aws/AGENTS.md#terraform-ci-flip962).

### Docker image builds: gated on tests, manual trigger for branches

**The application `docker_build_*.yml` workflows (`flip_api`, `trust_trust_api`, `trust_imaging_api`,
`trust_data_access_api`, `omop_db`, and the five `xnat_*` images on `Trust - XNAT CI`) auto-publish to GHCR
only after their service's test workflow passes on `develop` or `main`** — they trigger via `workflow_run` and a job-level `if` gates on
success, so a red test suite never publishes, and on the suite's **push** run alone, so the run for the develop→main PR
does not build the commit a second time and replace its `sha-<short7>` tag (FLIP#2020). Path filtering is inherited from the test workflow, so a
build still only fires when that service changed; `test_trust_xnat.yml`'s push paths therefore cover every XNAT
image input, and any green push run of it rebuilds all five (FLIP#880). (`orthanc` and `monailabel` keep their direct push
trigger, having no separate test workflow; `orthanc` runs an in-job auth smoke test instead, and
`monailabel` an in-job import smoke after reclaiming runner disk — its image is ~10.4 GB against
ubuntu-latest's ~14 GB free. `flip-ui`
is a CI smoke test that never publishes an image — the UI is built by `publish_ui.yml` after each apply,
or by `make deploy-ui`, and never consumed from GHCR; the rest are.) Every publish also pushes an immutable **`sha-<short7>`** tag that
hub ECS deploys pin — see
[`deploy/aws/AGENTS.md`](deploy/aws/AGENTS.md#image-tags-deploys-and-the-fl-quiesce)
for deploys, rollback and the FL quiesce reminder.

A run of an image workflow on a `v*.*.*` tag ref builds **every** image at that commit and pushes
`:v<X.Y.Z>` (FLIP#1204) — release identity for the sites — and **only** that tag: the `sha-` tags belong to
the branch build of the same commit and stay immutable (a second push would swap the image under a
sha-pinned hub, with a different `FLIP_RELEASE` baked in). For a real release `release.yml`
**dispatches** every image build at the tag it created (`gh workflow run … --ref v<X.Y.Z>`): the tag is
pushed with `GITHUB_TOKEN`, and GitHub starts no workflow for an event created that way, so the
workflows' own `push.tags` trigger only ever fires for a hand-pushed tag (a release candidate), and MONAI Label's has none: it builds only at a real release (FLIP#2180).
`.github/tests/workflows/test_release.py` pins the dispatch roster to the publishing workflows. Every
image workflow runs `.github/actions/release-tag-guard` first: a **stable** `v<X.Y.Z>` whose commit is
not on `main` fails the build, pre-release `v<X.Y.Z>-rc.N` tags pass (the release-candidate path,
CONTRIBUTING "Testing a release candidate"). Who may create `v*` tags is left to write access by
decision (no tag ruleset — GitHub cannot exempt the built-in Actions app from one).

A branch ruleset restricting creation of `stag`, `prod`, `latest`, `dev`, `sha-*` and `v[0-9]*` is the control that stops a dispatched branch build publishing a tag a deploy resolves; `release-pypi.yml` publishes only when `github.ref` is `refs/heads/main`.

Branch pushes do NOT build images. If you pin a branch-named tag in a compose file for prod testing,
trigger the build manually (`workflow_dispatch` bypasses the test gate) and wait for green before
redeploying:

```bash
gh workflow run docker_build_flip_api.yml --ref <branch-name>
gh run list --workflow=docker_build_flip_api.yml --branch <branch>
```

> **Note:** a `workflow_run` trigger only takes effect once its workflow file is on the repo's
> **default branch**, so a newly added gated build workflow publishes nothing until it gets there.

## Pre-commit Hooks

TruffleHog, detect-secrets (also enforced repo-wide by the `Detect Secrets Scan` CI job against `.secrets.baseline` — allowlist a dummy value inline with `# pragma: allowlist secret`, see CONTRIBUTING.md "Secret scanning"), large file check (max 1000KB), merge conflict markers, YAML validation, end-of-file-fixer, private key detection, env var validation, fl-apps required-files generation (`fl-apps-required-files` — regenerates each `fl-apps/<backend>/required_files.json` from its per-template arrays via `fl-apps/check_required_files.sh`; rewrites-and-fails on drift like `prettier`, so re-stage and commit again — backstopped by the `fl-apps-check-required-files.yml` CI workflow. The aggregate is `linguist-generated` in `.gitattributes`; never hand-edit it — edit the per-template `required_files.json`), `xnat-dcm2niix-pin-sync` (checks the pinned `DCM2NIIX_VERSION` image tag stays in sync across the three hand-written sites that reference it; report-only, backstopped by the dcm2niix-pin-sync job in `test_trust_xnat.yml` — #980), `prettier` (scoped to `deploy/aws/**/*.{yml,yaml}`), uv lockfile sync (`uv-lock`, one entry per uv project). Install: `pre-commit install`.

## Security Rules

- Never commit secrets/credentials (pre-commit hooks enforce this).
- SSH-over-SSM mandatory (no port 22 exposed).
- Never bypass TLS (`curl -k` prohibited).
- No workflow runs on `pull_request_target` (FLIP#2257): it gives a run that any fork PR can start the repository's
  write token and secrets, and GitHub blocks it in public repositories by default since 2 December 2026. We removed
  our one use rather than allow it through an org policy; see CONTRIBUTING.md, "CI checks on forks".
  `.github/tests/workflows/test_no_pull_request_target.py` fails if one is added.
- Use `AES_KEY_BASE64` for trust communication encryption (AES-256-GCM envelope; see the env var entry above for the key-match and flag-day rules).
- AWS Cognito for hub auth in stag/prod, per-trust API keys for trust-to-hub auth. Hub user auth is provider-shaped (FLIP#919): `AUTH_BACKEND` selects the identity provider behind one generic OIDC verifier and one `IdentityProvider` interface (`flip-api/src/flip_api/auth/`), `keycloak` the only value `DevSettings` accepts (the `keycloak` service + `deploy/keycloak/flip-realm.json`, no AWS account needed to sign in) and `cognito` the only value `ProdSettings` accepts. Keep Cognito-specific claims and calls inside the Cognito rules/provider, never in a router; a new cloud's IdP is a new provider module plus a deliberate `ProdSettings` widening. Detail in [`flip-api/AGENTS.md`](flip-api/AGENTS.md#hub-environment-variables).
- Per-job credential for fl-server-to-hub auth (separate from trust keys): the callback routes require the calling job's own credential, bound to the model in the path (`flip_api/auth/job_callback.py`), and nothing hub-wide stands beside it. A new fl-server-facing route that names a model takes `authorise_job_callback`.
- Trust-internal service key for trust-api / imaging-api / fl-client → imaging-api / data-access-api auth (per-trust; minted by the hub at registration, never stored there). See **Trust-internal Service Authentication** below.
- FL clients intentionally have no Central Hub credentials.
- **FL apps never download at run time** (#1206). No `pretrained=True`, `weights=<torchvision enum>`, `torch.hub.load`, `from_pretrained("org/x")`, `load_state_dict_from_url` or MONAI bundle download in anything under `fl-tutorials/**/app*/` or `fl-apps/`, and no `PerceptualLoss`/`LPIPS` construction unless the module first stages a torch.hub dir: on a platform-managed estate the FL server has no internet route, nor does a trust host behind an NHS firewall (the server-side job process hangs; on FLARE the client dies with `cannot sync with server Runner`, on Flower the run never issues a round; the net stays BUSY), and a run-time fetch skips the upload path — the file a Trust can inspect is no longer the file that runs. That path checks file names and runs a denylist scan over pickle files, which is no guarantee: what makes loading a checkpoint safe is `weights_only=True` or `.safetensors` (below). Weights ship as uploaded files (`.safetensors` preferred); a tutorial that needs one stages it with its own `make weights` (shared, hash-checked download `make -C fl-tutorials download-weights ARCH=<arch>`, checkpoints listed in `fl-tutorials/datasets/weights/fetch_weights.py`). `fl-tutorials/tests/test_offline_apps.py` is the AST guard (import aliases and module constants resolved; a lint, not a sandbox); `fl-tutorials/datasets/` (host-side download tooling) is exempt by design. The same guard holds every `torch.load` in those app dirs to an explicit `weights_only=True` (#1245/#1249): leaving it off is only safe while torch's default says so, and a checkpoint that unpickles arbitrary objects is the same code-execution class. Raw upstream checkpoints that need full unpickling are converted host-side in the tutorials' `process_tools/`, outside the walked app dirs.
- **The fl-client is on its own network, not the trust network** (FLIP-SR-102): on Compose, `<trust project>_fl-clients`, which only imaging-api and data-access-api join beside the trust network (`scripts/tests/test_fl_client_network.py`); in development it also joins its hub `fl-net-<N>`. On Helm, pods that run training code (the fl-client and NVFLARE job pods) carry `flip/fl-workload: "true"`, the intra-namespace ingress rule excludes them, one rule gives them imaging-api and data-access-api, and with job pods a job pod reaches only its own net's parent on the `fl-parent` port (`tests/templates/test_fl_workload_network_render.py` evaluates the rendered policies); NetworkPolicy needs an enforcing CNI. Training code runs in the fl-client, and on the trust network it reached Orthanc's DICOM port, where calling itself `FLIP_XNAT` read the whole PACS mirror, and XNAT's receiver. A new trust service the fl-client must call joins `fl-clients` and is added to that test; anything else stays off it.
- Each fl-client mounts only its own net's slice of the images tree (`<BASE_IMAGES_DOWNLOAD_DIR>/net-N`, at the unchanged container path `/app/data/images/net-N`) so training code cannot read another net's cached studies; imaging-api keeps the whole-tree mount. The slice is what bounds the imaging-api download cache below: cached studies now survive across rounds (and, on Flower, across jobs — it has no `CleanupImages`), so a whole-tree mount would hand every client a durable copy of every other net's cohort rather than a within-job one. The `net-N` mount sources must be pre-created writable by imaging-api's uid and the client (which also writes: `flip.add_resource` staging, FLARE `CleanupImages`): trust `Makefile` `$(ensure_net_dirs)` (ownership-aware: a root bring-up sets the owner, a non-root one checks what `prepare-host-dirs` or the kit's `FLIP_UID` arranged), the `flip_trust_dirs` role (`aws-ec2.yml`, the on-prem `onprem.yml`, `azure.yml`), K8s `images-init`. A Docker/kubelet/sudo-created root-owned mount source breaks those writes (downloads 500 → `num_samples=0`). Ownership is **backend-aware**: FLARE's client shares imaging-api's uid so owner write suffices (`0755`), but Flower's is built on upstream `flwr/base` and runs as `app` (uid/gid 49999), so its `net-N` dirs are group-writable — group `49999` + `0775` on the prod/on-prem/K8s paths, the host GID + `0775` in dev (where the compose already `group_add`s it); with the kit's `FLIP_UID` set, both backends get `FLIP_UID:FLIP_GID` + `0755`, since the client then runs as imaging-api's user (FLIP#1731). All four pre-creation paths fail loudly rather than warn when they cannot apply this.
- **An NVFLARE job is submitted in its project's NVFLARE study** (FLIP#1678): the hub passes the project id as `?study=` to the FLARE fl-api, which registers the study with the job's sites and keeps one admin session per study (`fl_api/utils/study_sessions.py`), because NVFLARE lists, aborts and downloads a job only from a session in its study. A study is NVFLARE's own slot for what a site lets a job pod mount (`local/study_runtime.yaml`, re-read at every launch), and a Kubernetes job-pod trust uses it to narrow the net slice above to one project. The trust's launcher (`flip.nvflare.project_launcher.ProjectK8sJobLauncher`, which `k8s_job_mode` puts in the kit) builds a project's entry when its job starts, so nobody syncs anything after an approval or an upgrade and the entry always carries the kit's current job image and template; an entry in the operator's file (`make -C trust/deploy/helm sync-project-studies`, the ConfigMap `<release>-fl-studies-<net>`) is not used for a project. `flip.nvflare.project_studies.project_entry` builds it from the default study's, adding a **read-only** mount of `<net>/<project>` (`flClient.nvflare.jobPods.images: project`; with `stream` no job pod mounts images, FLIP#1049; with `archive` the mount is the project's own directory of XNAT's archive, read-only, readable through XNAT's group, and jobs read it in place through links laid out from imaging-api's `/layout` listing, FLIP#1857 — the mount bypasses the download routes' cohort refusal, so a patient who leaves the cohort stays readable there until imaging-api removes their XNAT session after `COHORT_REMOVAL_GRACE_HOURS`, and the chart refuses `archive` with that removal off). The job-pod template itself never mounts images, so only a project's own study reaches the cache: a job in the default study streams, and a researcher cannot pick a study (`meta.json` `study` is refused). The trust does not take the hub's word for a study either: a project's entry, and with it any mount, is built only once imaging-api names the XNAT project it created when this trust approved the project (`xnat_project_id`); any other project's job, or any job while imaging-api cannot answer, runs as the default study and streams (fail closed). Keep that mount read-only: imaging-api is the cache's only writer, so researcher code cannot alter or delete the studies it or a later job trains on, and `CleanupImages` wipes only where a job mounts the net's whole folder (`IMAGES_TRANSPORT=mount`, where the wipe is the isolation between consecutive jobs). On a project-mount trust the retention sweep (`IMAGE_CACHE_RETENTION_HOURS`) is therefore the only thing bounding the cache. Trusts that run jobs inside the fl-client's process ignore the study, and a job-pod trust upgrades before its hub: an older one cannot launch a project's study.
- Cohort-query validation is three-layer and **deliberately asymmetric — do not "sync" the layers**. Only the trust-side `data_access_api.services.cohort.validate_query` is authoritative (single parse-validate-emit; length, single-statement, SELECT-only, no `INSERT`/`UPDATE`/`DELETE`/`MERGE` anywhere in the tree — a writable CTE parses as a top-level `Select`, so the shape check alone misses it — `omop`-schema pin, literal `LIMIT`/`OFFSET`, every named type an ordinary scalar on `_ALLOWED_DATA_TYPES` — a cast to an object-identifier type such as `regclass` resolves a row value as a catalog name; and it **fails closed**: every node of the tree must be a sqlglot class the validator names (functions included — sqlglot has typed nodes that print a string argument as a function name or keyword), every table reference must sit where the scope walk reached it, only plain string literals are read, and the emitted text is parsed again and must be one statement that reads back as the validated tree, which on PostgreSQL is also put to PostgreSQL's own parser (pglast: one `SELECT`, every relation in `omop`); re-emits from the checked AST; backed by the read-only `data_analyst_reader` role — pass its return value to the engine, never the caller's raw string). The hub-side `flip_api.cohort_services.submit_cohort_query.validate_query` is a *fast-feedback validity pre-check only, not a security control*: it exists so a malformed query fails in-hand instead of after an async fan-out to every trust, and enforces only what every trust would reject anyway. The flip-ui cohort form validates required-field only. A trust must stay safe regardless of what the hub checked, so hub drift is safe by construction. **No layer uses a keyword denylist** — the removed one blocked legitimate `SUBSTRING()` while stopping nothing; the literal-`LIMIT` rule closes the `LIMIT`-expression form of blind extraction and the read-only role stops DDL/DML. See [`trust/data-access-api/README.md`](trust/data-access-api/README.md#cohort-query-validation).
- The statistics route (`POST /cohort` on data-access-api) runs a researcher's SQL **before any approval**, so what it returns is fixed: the record count (exact above the distinct-subject floor, suppressed whole below it) and the age, sex and modality distributions the trust computes with its own SQL, small buckets grouped. Nothing in the response is named after, or counted per, a column of the query's result — a column can be any expression under any alias — so never add a series built from the result frame. The hub keeps the same list (`COHORT_SERIES_NAMES` in `flip_api/domain/schemas/private.py`) and drops any other series on receipt, aggregation and read, which also covers a trust on an older release and stats stored by one. The count and the charts still depend on which rows and ids the query returns; validation, execution and rate limits on that route are separate work.
- **Cohort SQL runs as one read-only statement on a clean session.** psycopg2 sends a query with the simple protocol, in which the server runs every statement a string holds, so `get_records` re-checks every query string with PostgreSQL's own parser (`reject_statement`: exactly one `SELECT` over `omop`) before executing it, with `read_sql_query` and no parameter collection. Sessions are opened read-only (`_POSTGRES_SESSION_OPTIONS`) and reset with `DISCARD ALL` on every pool checkout, so a setting, temp table or lock from one request cannot reach the next. The database side lives in `trust/omop-db/files/create_readonly_users.sql` (read-only by default for the role; `TEMPORARY` and `EXECUTE` on `query_to_xml*`, `lo_*`, `set_config`, `pg_sleep*`, advisory locks, `pg_notify`, `pg_cancel_backend`/`pg_terminate_backend` revoked from `PUBLIC`, and `CONNECT` + `TEMPORARY` revoked from `PUBLIC` on every other database of the cluster so the reader logs in to the OMOP database only): applied at first install, at every omop-db pod start on Kubernetes, and by `upgrade-trust` / `make -C trust omop-db-roles` on Compose.
- **Database error text never leaves data-access-api**, in a response or a log line, because a driver message can quote row values: `get_records` answers a fixed category (`query_failed` / `internal_error`), names a missing table or column only when the query references that name as a table (or column), logs the error class and SQLSTATE alone, and raises `from None` so no later traceback prints the driver error. trust-api's `make_request` turns any upstream error into its status code plus one fixed detail (`UPSTREAM_ERROR_DETAIL`), neither forwarding nor logging the body, and the hub stores a category for a cohort result's error (`query_result.data`) and for a failed `cohort_query` / `persist_cohort` task (`trust_task.result`). Keep it that way at each hop: log `type(e).__name__`, not `str(e)`, on any path that handles cohort rows. The one text that does travel is the validator's reason for refusing a query: made from the submitted SQL alone before anything runs, marked by data-access-api with the `X-FLIP-Refusal: invalid_query` header, relayed by trust-api for that header only (never by matching wording), and stored and shown by the hub as `Invalid query: <reason>` (`error_detail` beside the `invalid_query` category).
- Row-level cohort egress is gated on `COHORT_QUERY_THRESHOLD` at **both** row-level routes — `/cohort/dataframe` (FL training data) and `/cohort/accession-ids` (the accession list that decides whose imaging is pulled into XNAT) — sharing one fixed refusal string so a below-threshold cohort is indistinguishable from an empty one. The threshold counts **distinct subjects, not rows**: the floor exists to stop a response revealing that ">=1 patient matched", and rows only stood in for patients while every cohort was one row per person — one row per imaging study (ten X-rays from one patient) and tabular projects (FLIP#1071) both broke that. `count_distinct_subjects` resolves subjects from `person_id` directly, else from `accession_id` through `omop.image_occurrence`; the count is taken at snapshot creation and again, uncached, on every row-level call over what that call would release (a tabular project's empty accession list is gated on the approval-time count); a cohort exposing neither is refused at creation as a 400 naming the column (query shape, not contents, so it is safe to be specific), so no uncountable cohort is ever approved. The threshold is the trust's own disclosure floor (default 10, set per trust in its kit file), enforced trust-side rather than relying on the hub's staging guard. Both gates evaluate the approved membership as it stands in OMOP now (next bullet, FLIP#857): the cohort can shrink below the floor after approval and then stops being served.
- Both row-level routes serve **only the approved cohort's frozen membership** (FLIP#857): at approval a `PERSIST_COHORT` TrustTask makes each trust run the query of record ONCE and persist its membership — the SQL of record plus the distinct `person_id` / `accession_id` values, no clinical values (`data_access_api/services/cohort_snapshot.py` — one `membership.json` per project UUID on the trust's `COHORT_SNAPSHOT_STORAGE_DIR` bind mount, atomic write-once rename (a frozen membership is never replaced), no TTL; the hub records aggregates in `cohort_snapshot_status` and warns on drift vs the approved count). The caller-supplied SQL on those routes is **ignored** — researcher FL code cannot choose the SQL run under a project id. `/cohort/dataframe` re-runs the query of record live (uncached), keeping a row only when every frozen id column it has a value in holds a member, and at least one does, so the cohort's membership **can shrink but never grow**: opt-outs and removals from OMOP drop out on the next fetch, and the threshold is re-counted on every fetch. It freezes **patients, not records** — an approved patient's rows are read live, so a record added after approval with no new study id (a new measurement or visit; a NULL-`accession_id` row) is served. That is intended: the national data opt-out is per patient, so it acts on membership, and freezing the records would copy patient data out of OMOP. `/cohort/accession-ids` never runs the cohort SQL — it serves the frozen accessions that still resolve through `omop.image_occurrence`, so the ~10s imaging status poll is two uncached lookups on `image_occurrence` (sequential scans: the OMOP DDL has no index on `accession_id`). A project with no membership is refused (fail-closed); one frozen without `accession_id` serves an empty accession list (tabular project — imaging no-ops); imaging-api keeps each project's imaging to that list (FLIP#1860): its download routes refuse an accession that is not on it, and it removes the cached copy and, after `COHORT_REMOVAL_GRACE_HOURS`, the XNAT session of one that left; imaging-api resolves the XNAT project's `secondary_ID` (the hub id) before asking. The snapshot **write** routes (`/cohort/snapshot`, `/cohort/snapshot/delete`) and the statistics route (`POST /cohort`, the one route that runs caller-supplied SQL) carry a second auth gate beyond the shared trust-internal key — proof of possessing `AES_KEY_BASE64` (trust-api sends it, data-access-api checks it; fl-client does not hold the key) — so researcher FL code, which holds the trust-internal key for its reads, cannot rewrite or delete a project's approved cohort, nor submit SQL of its own to a trust. See the "Cohort-admin gate" in [`trust/AGENTS.md`](trust/AGENTS.md#trust-internal-service-authentication).
- Do not hardcode env values in Dockerfiles or compose files.
- **A trust node pulls from one registry** (#1721): every image it runs is `ghcr.io/londonaicentre/*` — FLIP's own, plus byte-identical mirrors of the third-party ones (Grafana, Loki, Alloy, XNAT's socket proxy, the chart's uv and busybox helpers) under `ghcr.io/londonaicentre/mirror/`, listed with digests in `trust/deploy/mirror-images.manifest` and pinned `<name>:<tag>@<digest>` in the compose files, the Helm chart and the Ansible roles (`scripts/tests/test_mirror_images.py` guards it, and that the image of a tracked role task's `docker run` or `image:` is a variable its role's defaults define). A site's proxy allowlist is by host name and cannot be narrowed to FLIP's packages, so the digest is the control, and never a `docker.io` reference in anything a trust runs. `mirror_images.yml` copies on develop/main and checks on PRs; dispatch it on a bump branch before merging.
- 72-hour supply-chain cooldown on Python/npm package installs — enforced by uv `exclude-newer` (`[tool.uv]` in every locked uv project's `pyproject.toml`) and npm `min-release-age` (`flip-ui/.npmrc`, requires npm >= 11.10 which Node 24 LTS ships), backstopped by a `uv lock --check` CI gate in `secret-scanning.yml`. See CONTRIBUTING.md ("Dependency cooldown").

## Trust-internal Service Authentication

Every trust-internal call (trust-api, imaging-api, fl-client → imaging-api / data-access-api) carries
a shared-secret header: name from `TRUST_INTERNAL_SERVICE_KEY_HEADER`, value the per-trust
`TRUST_INTERNAL_SERVICE_KEY` from that trust's kit file, compared with `hmac.compare_digest`. Each
trust gets a distinct key, which the hub mints at registration and never stores. `/health` stays unauthenticated, as do FastAPI's `/docs`,
`/redoc` and `/openapi.json` outside `ENV=production` (the route map, no data). User-uploaded
training code never handles the header — it calls `flip.*` and the package forwards it.

Threat model, per-service code paths and key rotation:
[`trust/AGENTS.md`](trust/AGENTS.md#trust-internal-service-authentication).
