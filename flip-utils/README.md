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

# flip-utils — the `flip` Python package

[![PyPI version](https://img.shields.io/pypi/v/flip-utils)](https://pypi.org/project/flip-utils/)
[![Python 3.13+](https://img.shields.io/badge/python-3.13+-blue.svg)](https://www.python.org/downloads/)
[![Documentation Status](https://readthedocs.org/projects/londonaicentreflip/badge/?version=latest)](https://londonaicentreflip.readthedocs.io/en/latest/)
[![License](https://img.shields.io/badge/license-Apache--2.0-green.svg)](../LICENSE.md)

This directory is a sub-tree of the [FLIP](https://github.com/londonaicentre/FLIP) mono-repo. It hosts the
pip-installable `flip` Python package (published as `flip-utils` on PyPI) that ships inside every FL server / client
image and is imported as `from flip import ...` by user-uploaded training code. The package source is in [`flip/`](./flip/): platform logic, FLARE components, Flower helpers and utilities.

Sibling FL trees in the same mono-repo:

- **[`../fl-apps/`](../fl-apps/)** — FL job-type implementations / app templates per backend (`nvflare/{standard,evaluation,fed_opt,inference}`, `flower/{standard,evaluation}`)
- **[`../fl-tutorials/`](../fl-tutorials/)** — runnable end-to-end tutorial examples per backend (`nvflare/`, `flower/`)
- **[`../fl-services/`](../fl-services/)** — Docker images and network provisioning for FL networks per backend (`nvflare/`, `flower/`); each backend's `Makefile` owns build / provision / up / down / submit

Commands written `make -C <dir> …` run from the repo root. Plain `make …` commands run from `flip-utils/` unless the section names another directory.

## Table of Contents

- [flip Python Package](#flip-python-package)
  - [Installation](#installation)
  - [Package Structure](#package-structure)
  - [User Application Requirements](#user-application-requirements)
  - [Job Types](#job-types)
  - [Development Mode](#development-mode)
  - [Unit Tests](#unit-tests)
- [Tutorials](#tutorials)
  - [App / Tutorial Compatibility](#app--tutorial-compatibility)
- [FL Services API](#fl-services-api)
  - [Prerequisites](#prerequisites)
  - [Provisioning the 2 Networks](#provisioning-the-2-networks)
  - [Provisioning Networks for Staging/Production](#provisioning-networks-for-stagingproduction)
  - [Creating a New Network](#creating-a-new-network)
  - [Running a Network](#running-a-network)
  - [CI/CD](#cicd)
  - [Makefile Reference](#makefile-reference)
- [Security](#security)
- [Contributing](#contributing)

---

## flip Python Package

The [`flip`](./flip/) package is the core pip-installable library for the FLIP federated learning platform. It provides
all platform logic core to training and evaluating FL applications.

### Installation

```bash
uv sync                                   # dev group: both FL backends, for tests and mypy
# or
pip install ".[nvflare,full]"             # or ".[flower,full]"
```

Each FL backend is an extra, so an install carries only the one it runs (FLIP#1047):

| Extra | Brings | Needed by |
|-------|--------|-----------|
| `nvflare` | NVFLARE, and the `kubernetes` client its K8s job launcher imports | `flip.nvflare` |
| `flower` | flwr | `flip.flower` |
| `full` | The ML stack (torch, MONAI, …); no FL backend | FL training and evaluation code, `flip.export` |
| `segmentation` | TotalSegmentator, with nnU-Net and SimpleITK; install it with `full` | Jobs that run TotalSegmentator at a trust; in the FLARE client image |

`import flip` and every module outside `flip.nvflare` / `flip.flower` need neither backend; importing a
backend package without its extra fails with an `ImportError` naming the extra. A plain `flip-utils`
install no longer brings NVFLARE: add `[nvflare]` where it used to be relied on.

To build a distributable package:

```bash
uv build
```

### Package Structure

```text
flip/
├── core/         # FLIPBase, FLIPStandardProd/Dev implementations, FLIP() factory
├── constants/    # FlipConstants (pydantic-settings), enums, PTConstants
├── utils/        # General utilities: Utils, model weight helpers
├── schemas.py    # Shared Pydantic schemas
├── exceptions.py # Package-level exception types
├── training.py   # Shared guards for masked batches and non-finite losses (requires the full extra)
├── xnat/         # XNAT protocol client and enrichment helpers (also exposed as the `flip-xnat` CLI)
├── export/       # Model-export bundling (`python -m flip.export`; see map-apps/README.md)
├── monai/        # MONAI bundle on-ramp (inbound): `monai-flip.yaml` overlay schema + skeleton
│                 # generator (`python -m flip.monai.skeleton <bundle_dir>`), cohort → datalist
│                 # builder (`build_datalist`); no torch/MONAI import
├── nvflare/           # FLARE-specific logic and components
│   ├── controllers/   # FLIP workflows (ScatterAndGather, BroadcastTask, …)
│   ├── components/    # Event handlers, persistors, privacy filters, locators, …
│   ├── recipes/       # High-level FLARE job recipes
│   ├── runtime.py     # Runtime helpers for FLARE apps
│   ├── k8s_job_mode.py # Kubernetes job-pod mode for the FLARE client
│   ├── site_policy.py # Client-side entrypoint (`python -m flip.nvflare.site_policy`):
│   │                  # renders `local/privacy.json` from FL_SITE_PRIVACY_* env vars or the governance
│   │                  # document's `[fl_privacy.nvflare]` section, in the fl-client's init step
│   ├── server_site_config.py # Server-side entrypoint (`python -m flip.nvflare.server_site_config`):
│   │                  # registers FLIP's server site components in `local/flip__p_resources.json`
│   ├── site_config.py # Both kits' entrypoint (`python -m flip.nvflare.site_config`): renders each
│   │                  # `local/<name>.json.default` (kept) to `local/<name>.json` with this deployment's
│   │                  # log level and GPUs, and sets the server port in `startup/fed_client.json`
│   └── metrics.py     # Metrics collection and reporting
└── flower/       # Flower helpers (mix of server-side and client-side modules)
    ├── identity.py   # Client-side: partition-id + SUPERNODE_NAME site identity; dev-cohort partitions and
    │                 # cohort_splits, the train/val/test split by patient made before any study is fetched
    ├── metrics.py    # Server-side: handle_client_metrics / handle_client_exception (hub only)
    ├── model_state.py # Both sides: exchange_arrays / load_exchange_arrays (float state only; integer buffers stay local)
    ├── privacy.py    # Client-side: flip_local_dp_mod (Flower's LocalDpMod, configured from run_config)
    ├── progress.py   # Server-side: RoundTelemetry + typed round events
    ├── selection.py  # Server-side: BestModelSelector + best-model run-config parsing
    └── strategy.py   # Server-side: FlipFedAvg (hub telemetry + best-model wiring; needs flwr)
```

The `FLIP()` factory selects `FLIPStandardDev` (local CSV/filesystem) or `FLIPStandardProd` (FLIP platform APIs) based
on the `LOCAL_DEV` environment variable.

Most of `flip.flower` is server-side only: the `metrics`, `progress`, `selection` and `strategy` modules forward
per-client metrics and crashed-reply exceptions — extracted from Flower reply Messages in `Strategy.aggregate_train` /
`aggregate_evaluate` — to the Central Hub, and fl-client containers must never import those and are never given a job's
hub credential. Two modules are legitimately client-side and imported by fl-client Flower apps
(not every app — some pull only one, and the `fl-apps/flower/` templates pull neither):
`flip.flower.identity` (partition-id / `SUPERNODE_NAME` site-identity resolver and cohort splits) and
`flip.flower.privacy` (`flip_local_dp_mod`, the local-DP mod attached to each client). `flip.flower.model_state` is
used on both sides: the ServerApp and each ClientApp send and load the model's floating-point state with it. For the
FLARE equivalents of the hub-side helpers, see `flip.nvflare.metrics`.

`FlipFedAvg` also owns opt-in **best-global-model selection**: constructed with `best_model_metric` (and
`best_model_metric_minimize` for loss-like metrics), it scores each round's freshly aggregated model on the
aggregated evaluation metrics (`flip.flower.selection.BestModelSelector`) and retains the best-scoring arrays.
The `fl-apps/flower/standard` template maps the `best-model-metric` / `best-model-metric-minimize` run-config
keys onto it and saves `best_FL_global_model.pt` alongside `FL_global_model.pt` when a selection actually
happened — unset, evaluation stays final-round-only and no best artefact is produced. FLARE reaches the same
contract with the stock `IntimeModelSelector` (see `FlipFedAvgRecipe`).

**The two backends aggregate the selection metric differently, deliberately.** On Flower the value the
selector sees is whatever stock `FedAvg` produced — a **weighted average keyed on `num-examples`**, so a
trust with more test samples pulls the score further. FLARE's `IntimeModelSelector` defaults to
`weigh_by_local_iter=False` with no `aggregation_weights`, i.e. a plain **unweighted mean** across clients.
Neither lets a single site dictate selection, but the same metric can pick a different round on each backend
when trust cohort sizes are uneven; expect that rather than treating it as a bug.

### User Application Requirements

These are the files a **FLARE** app provides (Flower apps follow
[`fl-apps/flower/standard/README.md`](../fl-apps/flower/standard/README.md)). The job components dynamically
import them from the job's `custom/` directory. On the platform that directory is assembled by the FL API, which merges the
uploaded app files onto the matching `fl-apps/nvflare/<JOB_TYPE>/app` template; in local
SimEnv runs the tutorial's `job.py` stages its `app_files/` into the job's `custom/`
directly.

| File | Description |
| ------ | ------------- |
| `trainer.py` | Training logic — a plain `nvflare.client` script (`flare.init`/`receive`/`send`) |
| `models.py` | Model definitions — must export `get_model()` function |
| `config.json` | Job configuration — only `job_type` is required; platform keys such as `LOCAL_ROUNDS` are defaulted when absent, and app settings such as `LEARNING_RATE` are passed through untouched; optional `BEST_MODEL_METRIC` / `BEST_MODEL_METRIC_MINIMIZE` enable best-model selection (see below) |
| `transforms.py` | Data transforms (optional) |

### Best-Model Selection (optional)

By default only the final aggregated model is saved. Setting `BEST_MODEL_METRIC` (and, for
loss-like metrics, `BEST_MODEL_METRIC_MINIMIZE: true`) wires FLARE's stock
`IntimeModelSelector` into the job so the best global model is saved too:

- Each round, clients evaluate the **received global model** on their local validation split
  *before* training and report the metrics via `FLModel(metrics={...})` — so the selection metric
  measures exactly the checkpoint being considered.
- The selector averages the chosen metric across clients and, on improvement, has the persistor
  save `best_FL_global_model.pt` next to `FL_global_model.pt` — same file format as the final
  model. Round 0 is skipped (no aggregated model exists yet), so selection needs
  `GLOBAL_ROUNDS >= 2` — a single-round job can never save a best model.
- The **final model itself is never a selection candidate**: metrics are evaluated on received
  global models before training, and the last round's aggregate is never re-broadcast, so there
  is no post-last-round evaluation. "Best" therefore means best among the intermediate global
  models — the final model may in fact outperform the saved best, in which case the two files
  differ even though the final is the better checkpoint.
- The results zip contains the best model only when selection ran and saved one; no best file is
  fabricated from the final model otherwise.

The metric label must be one the trainer reports. For example, the client-API x-ray tutorial reports
`VAL_LOSS`, per-lesion `VAL-<METRIC>-<lesion>` and macro `VAL-<METRIC>` labels.

Selection works on both supported paths:

- **Recipe:** the `standard` recipe, `FlipFedAvgRecipe(best_model_metric=...)`.
- **Platform-submitted jobs:** fl-api-base's job-assembly step (`prepare_config.validate_config` /
  `configure_server`) reads `BEST_MODEL_METRIC` / `BEST_MODEL_METRIC_MINIMIZE` from the uploaded
  `config.json` and injects the same selector. A `config.json` that sets `BEST_MODEL_METRIC` without an
  explicit `GLOBAL_ROUNDS >= 2` is rejected at upload, because the platform defaults to a single round,
  where selection could never fire.

### Job Types

Pass the job type to the `FLIP()` factory (`FLIP(job_type=...)`). The `JobType` enum
(`flip.constants.job_types`) defines the values recognised by `FLIP()`:

| Type | Description |
| ------ | ------------- |
| `standard` | Federated training with FedAvg aggregation (default) |
| `evaluation` | Distributed model evaluation without training |
| `fed_opt` | Adaptive federated optimisation (FedOpt) |
| `inference` | Running a model at each trust with no training and no labels (FLARE only) |

The FLARE templates under `fl-apps/nvflare/` (`standard`, `evaluation`, `fed_opt`, `inference`) are all
Client-API apps with recipe-generated configs. The corresponding configs live
in `fl-apps/nvflare/<template>/app/config/`.

### Development Mode

DEV mode lets you run an FL application locally on the FLARE simulator before
deploying. The runnable tutorials live in [`../fl-tutorials/`](../fl-tutorials/); each
carries a `.env.app` (`JOB_TYPE`; most also `DEV_IMAGES_DIR` / `DEV_DATAFRAME`) and a `job.py` that
drives a FLIP recipe on the FLARE simulator (SimEnv) from the flip-utils venv.

1. Get the tutorial's dataset with its `make -C fl-tutorials download-*-data` target, listed in
   [Running tutorials](#running-tutorials-from-the-repo-root) below and in the tutorial's own README.
   How each dataset is built and published is in
   [`fl-tutorials/datasets/README.md`](../fl-tutorials/datasets/README.md).

2. Adapt the tutorial's `app_files/` as needed; on the platform they are merged onto the
   matching `fl-apps/nvflare/<JOB_TYPE>/app` template at submit time.

3. Run a tutorial on the simulator (requires a GPU):

   ```bash
   make -C fl-tutorials download-xray-data                       # xray dataset (one-off)
   make -C fl-tutorials list-tutorials
   make -C fl-tutorials run-tutorial TUTORIAL=xray_classification
   make -C fl-tutorials run-all-tutorials   # every tutorial (heavy; stops on first failure)
   ```

### Unit Tests

```bash
make unit-test        # ruff --fix, ruff format --check, then mypy, then pytest with coverage
make mypy             # type check only
make format           # apply ruff format (make format-check only checks)
# or
uv run pytest -s -vv
```

---

## Tutorials

The [`../fl-tutorials/`](../fl-tutorials/) directory contains ready-to-use example applications that can be uploaded to the FLIP platform UI. Each tutorial is designed to work with a specific app template from `../fl-apps/<backend>/`, and runs on the local FL simulator via `make -C fl-tutorials run-tutorial TUTORIAL=<name>` (defaults to `FL_BACKEND=nvflare`; pass `FL_BACKEND=flower` for Flower).

![FL app structure](./assets/fl_app_structure.png)

### App / Tutorial Compatibility

Paths below are relative to `../fl-tutorials/` (per-backend subdirectories):

| Backend | App | Tutorial |
|---------|-----|----------|
| nvflare | `standard` | `nvflare/image_classification/xray_classification` |
| nvflare | `standard` | `nvflare/image_classification/arkplus_fine_tuning` |
| nvflare | `standard` | `nvflare/image_segmentation/3d_spleen_segmentation` |
| nvflare | `standard` | `nvflare/tabular_classification/ehr_risk_prediction` |
| nvflare | `standard` | `nvflare/tabular_causal_discovery/biomarker_causal_discovery` |
| nvflare | `evaluation` | `nvflare/image_evaluation/3d_spleen_segmentation_evaluation` |
| nvflare | `evaluation` | `nvflare/image_evaluation/arkplus_baseline_classification_evaluation` |
| nvflare | `evaluation` | `nvflare/image_evaluation/arkplus_multimodel_classification_evaluation` |
| nvflare | `inference` | `nvflare/image_inference/totalsegmentator_inference` |
| nvflare | `standard` | `nvflare/image_generation/brain_mri_ldm_stage1_autoencoder` |
| nvflare | `standard` | `nvflare/image_generation/xray_diffusion` (pixel-space) |
| nvflare | `standard` | `nvflare/image_generation/brain_mri_ldm_stage2_diffusion` |
| flower | `standard` | `flower/image_classification/xray_classification` |
| flower | `standard` | `flower/image_segmentation/3d_spleen_segmentation` |
| flower | `standard` | `flower/image_segmentation/3d_prostate_segmentation` |
| flower | `standard` | `flower/tabular_classification/ehr_risk_prediction` |
| flower | `standard` | `flower/tabular_causal_discovery/biomarker_causal_discovery` |
| flower | `evaluation` | `flower/image_evaluation/3d_spleen_segmentation_evaluation` |

Apps written against the old Executor syntax (`FLIP_TRAINER`-style classes) no longer run; every
job type uses the Client-API templates.

A latent diffusion model is trained as two `standard` jobs: a `brain_mri_ldm_stage1_autoencoder` run, then a
separate `brain_mri_ldm_stage2_diffusion` run that takes the resulting autoencoder as a frozen `SERVER_CHECKPOINT`.

---

## FL Services API

The [`../fl-services/nvflare/`](../fl-services/nvflare/README.md) directory contains Docker-based FLARE services. See the [FL services README](../fl-services/nvflare/README.md) and the [FL API README](../fl-services/nvflare/fl-api-base/README.md) for full details on provisioning and the API endpoints.

### Prerequisites

- Docker and Docker Compose
- [uv](https://github.com/astral-sh/uv) (Python package manager)
- AWS CLI configured (for provisioning kit uploads to S3)

### Provisioning the 2 Networks

A development `make up` provisions any of the 2 FL networks that is missing. To generate the certificates, keys,
and configuration for both yourself:

```bash
make -C fl-services/nvflare provision-2-nets
```

This uses the network-specific provisioning project files (`fl-services/nvflare/provision/net-1_project_dev.yml` and `net-2_project_dev.yml`) and provisions the network files in `fl-services/nvflare/provision/workspace-dev/net-1` and `fl-services/nvflare/provision/workspace-dev/net-2` (gitignored) using the [fl-services/nvflare/provision/scripts/provision-network.sh](../fl-services/nvflare/provision/scripts/provision-network.sh) script.

> ⚠️ **Warning**: Provisioned files contain cryptographic signatures. Any modification will cause errors. Always re-run provisioning if changes are needed.

### Provisioning Networks for Staging/Production

Note the provisioning project file `net-1_project_stag.yml` changes the name of the FL server to the full domain name i.e. `fl.stag.flip.aicentre.co.uk` instead of `fl-server-net-1`, since the FL
clients won't be on the same Docker network as the FL server (as they are in development) and won't be able to resolve internal Docker hostnames.

Run:

```bash
make -C fl-services/nvflare provision-stag
```

### Creating a New Network

Create a provisioning project file under `fl-services/nvflare/provision/` (e.g. `net-3_project_dev.yml`) based on the template (`net-1_project_dev.yml`) (you'll likely need to change `fed_learn_port`) and run:

```bash
make -C fl-services/nvflare provision NET_NUMBER=3
```

### Running a Network

From ``fl-services/nvflare/`` (the per-backend Makefile that owns these targets — the
``flip-utils/`` directory itself only ships ``lint``, ``format``, ``format-check``, ``mypy``, ``unit-test``
(alias ``unit_test``) and ``help``):

```bash
make build                # Build the :dev FL images (flare-fl-{base,server,client,api})
make up NET_NUMBER=1      # Start the network (server, 2 clients, API)
make down NET_NUMBER=1    # Stop the network — must match the NET_NUMBER used for `up`
                          # (compose embeds it in container names + mount paths)
```

### CI/CD

GitHub Actions workflows use OIDC to authenticate to AWS (no long-lived keys).

The FL app templates in [`../fl-apps/`](../fl-apps/) are baked into the flip-api image at build time and
read from a local directory (`FL_APP_BASE_DIR`, default `/app/fl-apps`). flip-api validates job types and
bundles applications straight from that tree. Two CI checks run on a PR into `develop` that touches their paths:

- `fl-apps-check-required-files.yml` — regenerates each backend's `required_files.json` from the
  per-template arrays and fails if the committed manifest is stale.
- `fl-apps-check-tutorial-sync.yml` — checks the byte-identical tutorial-to-tutorial file pairs listed in
  `scripts/check_tutorial_sync.sh`. Flower tutorials are checked against their `fl-apps/flower/` template by
  `fl-tutorials/tests/test_flower_platform_parity.py`.

To exercise a PR's templates on a running FLIP stack **before merge**, rebuild the flip-api image
from the PR branch (the templates ride along in the image) — for local dev the `../fl-apps` bind-mount
means edits take effect immediately without a rebuild. A new job type needs no S3 sync: adding it to
`fl-apps/<backend>/` and its `required_files.json` is enough, because flip-api reads both locally.

### Makefile Reference

#### Network Management

| Command | Run from | Description |
| --------- | --------- | ------------- |
| `make -C fl-services/nvflare provision NET_NUMBER=X` | repo root | Provision FL network X |
| `make -C fl-services/nvflare provision-2-nets` | repo root | Provision both dev FL networks |
| `make build` | `fl-services/nvflare/` | Build the :dev FL images |
| `make up NET_NUMBER=X` | `fl-services/nvflare/` | Start FL network X |
| `make down NET_NUMBER=X` | `fl-services/nvflare/` | Stop FL network X (must match the `NET_NUMBER` used at `up`) |

#### Running tutorials (from the repo root)

`fl-tutorials/Makefile` forwards tutorial targets to the per-backend Makefile selected by `FL_BACKEND`
(default `nvflare`) and dataset targets to `fl-tutorials/datasets/Makefile`. Common entry points:

| Command | Description |
| --------- | ------------- |
| `make -C fl-tutorials list-tutorials` | List the runnable tutorials for the current `FL_BACKEND` |
| `make -C fl-tutorials run-tutorial TUTORIAL=<name> [FL_BACKEND=flower]` | Run one tutorial on the local simulator, either backend (`sim-tutorial` is an alias) |
| `make -C fl-tutorials run-all-tutorials` | Run every tutorial (heavy; stops on first failure) |
| `make -C fl-tutorials download-xray-data` | Fetch the xray_classification dataset from Hugging Face |
| `make -C fl-tutorials download-spleen-data` | Fetch the spleen segmentation dataset |
| `make -C fl-tutorials download-synthea-data` | Fetch the Synthea EHR dataset (EHR risk-prediction tutorials) |
| `make -C fl-tutorials download-arkplus-finetuning-data` | Fetch the Ark+ TRAIN splits |
| `make -C fl-tutorials download-arkplus-eval-data` | Fetch the Ark+ HOLD-OUT splits |
| `make -C fl-tutorials download-brain-mri-data` | Fetch the brain MRI dataset (the autoencoder and latent-diffusion tutorials; trust seeding) |
| `make -C fl-tutorials upload-spleen-labels FLIP_PROJECT_ID=<uuid> …` | Enrich XNAT with spleen labels |
| `make -C fl-tutorials reproduce-<dataset>-omop` | Rebuild + verify the dataset's OMOP tables against the published copy |
| `make -C fl-tutorials seed-spleen KIT=<CODE>` / `seed-brain-mri KIT=<CODE>` | Seed a running dev trust from the local tree (cxr uses `make -C trust seed PROJECTS=cxr_project`) |
| `make -C fl-tutorials test` | ruff + both CPU-only pytest suites (tutorial-app + per-dataset) |

The full dataset-tooling reference lives in
[`../fl-tutorials/datasets/README.md`](../fl-tutorials/datasets/README.md).

---

## Security

Please report security vulnerabilities responsibly. For details on how to report a vulnerability, see [SECURITY.md](../SECURITY.md).

**⚠️ Do not open a public GitHub issue for security bugs; instead, use the private GitHub Security Advisory feature.**

---

## Contributing

For general contribution guidelines (coding style, testing, pull requests), see the
[root CONTRIBUTING.md](../CONTRIBUTING.md).

For anything specific to this package — versioning, the `develop` → `main` PR gates, how it is published to PyPI, and
how the release notes are assembled — see [`CONTRIBUTING.md`](CONTRIBUTING.md) in this directory.
