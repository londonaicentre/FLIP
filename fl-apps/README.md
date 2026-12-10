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

# FL app templates

This tree holds the **base FL application templates** — the FLIP-owned server/orchestration code
that every uploaded model is bundled with — one subtree per FL backend:

```
fl-apps/
├── nvflare/
│   ├── standard/          # JOB_TYPE=standard        — FedAvg (Client API)
│   ├── evaluation/        # JOB_TYPE=evaluation       — cross-site model evaluation
│   ├── fed_opt/           # JOB_TYPE=fed_opt          — Adaptive Federated Optimization
│   ├── inference/         # JOB_TYPE=inference        — a model run at each trust, no training or labels
│   └── required_files.json
├── flower/
│   ├── standard/          # job_type=standard         — FedAvg
│   ├── evaluation/        # job_type=evaluation       — federated evaluation
│   ├── fingerprint/       # job_type=fingerprint      — pooled nnU-Net dataset fingerprint (FLIP-owned client)
│   └── required_files.json
└── check_required_files.sh
```

Each `<backend>/<template>/` directory is a **job type**: the server-side orchestration code, plus
a declaration of which files the researcher must upload alongside it. See each template's own
README for what it does and what its `required_files.json` requires:
[`nvflare/standard`](nvflare/standard/README.md), [`nvflare/evaluation`](nvflare/evaluation/README.md),
[`nvflare/fed_opt`](nvflare/fed_opt/README.md), [`nvflare/inference`](nvflare/inference/README.md),
[`flower/standard`](flower/standard/README.md), [`flower/evaluation`](flower/evaluation/README.md),
[`flower/fingerprint`](flower/fingerprint/README.md).

All FLARE templates are **Client API** apps (`ClientAPIExecutor`, in-process mode); the legacy
Executor-based templates are retired. Models created under the old `*_client_api` job-type names
(for example `standard_client_api`) still work: flip-api resolves those names as aliases
(`flip_api/fl_services/services/fl_service.py`).

## `required_files.json`: per-template source, per-backend generated manifest

Each template directory carries its own `required_files.json` — a flat JSON array of the filenames
a researcher must upload for that job type (e.g. `["trainer.py", "config.json", "models.py"]`).
**Never hand-edit `fl-apps/<backend>/required_files.json`** (the aggregate, one directory up): it is
generated from the per-template files by [`check_required_files.sh`](check_required_files.sh),
keyed by template name, with sorted keys for a byte-stable diff. Edit a template's own
`required_files.json` instead and regenerate:

```bash
bash fl-apps/check_required_files.sh
```

Two checks enforce this:

- The `fl-apps-required-files` pre-commit hook runs the script and fails the commit if it changed
  anything — re-stage and commit again, no need to remember to run it by hand.
- The `fl-apps-check-required-files.yml` CI workflow re-runs the same script and fails if
  `git diff --exit-code` shows the committed manifests changed. It catches commits made without
  pre-commit installed.

There is deliberately **no cross-backend combined file** — each backend owns its own job-type
keyspace, so template names never collide across `nvflare/` and `flower/`.

## How flip-api bundles a template

flip-api reads templates straight from `FL_APP_BASE_DIR` (default `/app/fl-apps`, this tree baked
into the image) — no S3 involvement (FLIP#724). Bundling a template is a **positive allowlist, not
a mirror** (FLIP#1008, `flip_api/fl_services/services/fl_service.py::list_local_base_files`): only
two things ever ship —

- The app folder(s): `app/` on both backends, plus FLARE's per-site `app_*/` variants (named in
  `meta.json`'s `deploy_map`). Inside an app folder, dot-prefixed entries, `__pycache__`,
  `*.pyc`/`*.pyo`, `uv.lock`, and symlinks are dropped too.
- The backend's single root file: **`meta.json`** for FLARE (the job definition FLARE deploys),
  **`pyproject.toml`** for Flower (the FAB definition `[tool.flwr.app.components]` resolves against).

Everything else in the template directory — `recipe.py`, `README.md`, the per-template
`required_files.json`, dev tool caches — is excluded and logged at debug level, never shipped to a
trust. The allowlist fails **closed**: for an operator-provided template tree (mounted or baked at `/app/fl-apps`; no
compose file or ECS task passes `FL_APP_BASE_DIR`), an unrecognised
file is omitted (logged only at debug level) rather than shipped, so a hotfix to a base template ships by rebuilding
(and, in prod, redeploying) the flip-api image, not by editing files in place at a trust.

## The tutorial-sync guards

Some tutorial files are kept as byte-identical copies of another file, and two guards police them
— one derived from the tree, one hand-listed:

- **Flower tutorials vs. the `fl-apps/flower/` templates.** Every `fl-tutorials/flower/*/*/app` ships
  its own copy of the platform-owned `app/*.py` (`server_app.py`, `strategy.py`) from the template
  its `config.json` job type selects. They must be real copies, not symlinks, because `flwr build`
  leaves symlinks out of a FAB. They must also match the template, because the bundler replaces an
  uploaded copy with the base file (see above), so the tutorial must carry what the platform
  actually runs.
  [`fl-tutorials/tests/test_flower_platform_parity.py`](../fl-tutorials/tests/test_flower_platform_parity.py)
  **derives** the pairs from the tree — every tutorial app against its template's `app/*.py` — and
  fails if a copy differs. The exception is a module that is inert in both trees, such as a
  docstring-only `__init__.py`, which may differ. It runs under `make -C fl-tutorials test` and the `fl-tutorials-tests.yml`
  CI workflow (paths include `fl-apps/**`, `fl-tutorials/**`), so a new Flower tutorial is covered
  the moment it exists — there is no list and no path filter to extend. Resync by copying the
  template file over the drifted copy.
- **Tutorial-to-tutorial pairs, hand-listed.** These families are listed in
  [`scripts/check_tutorial_sync.sh`](../scripts/check_tutorial_sync.sh) (`PAIRS`), run by the
  `fl-apps-check-tutorial-sync.yml` CI workflow on any push to, or PR into, `develop` touching the paths
  on either side:
  - **The Ark+ FLARE pair.** The two Ark+ evaluation tutorials share `data_utils.py` and
    `arkplus_flat_models.py` with each other; nothing in the tree says so, so the pairing is
    hand-listed. Watched paths include `fl-tutorials/nvflare/image_evaluation/**`. Resync by
    copying the baseline app's file over the multimodel copy.
  - **The EHR risk-prediction cross-backend pair.** The EHR risk-prediction tutorial exists on
    both backends and shares its `feature_engineering.py`, `models.py` and `query.sql` as
    byte-identical copies (same preprocessing/architecture must train on either backend). The
    FLARE copy is the reference; resync by copying it over the Flower copy. Watched paths
    include `fl-tutorials/nvflare/tabular_classification/**` and
    `fl-tutorials/flower/tabular_classification/ehr_risk_prediction/**`.
  - **The twin pairs' cohort queries.** The x-ray and spleen twin pairs share `query.sql`, and the
    x-ray pair also shares `query_novocab.sql`. The FLARE copy is the reference.
  - **The biomarker causal-discovery cross-backend pair.** It shares `federated_fci.py`,
    `models.py`, `config.json`, `query.sql` and `summarise_results.py`. The FLARE copy is the
    reference; its tree is `fl-tutorials/nvflare/tabular_causal_discovery/**`.

  When you add a hand-listed pair, also extend `fl-apps-check-tutorial-sync.yml`'s path filters,
  or drift on the new path goes uncaught.

`pyproject.toml` files are deliberately **not** paired. The template's `[tool.uv]` tables pin
`flip-utils` to the in-image `/opt/flip-utils` source and torch to the cu132 index; neither applies
to a tutorial's workstation venv.

## Where to look next

- [`fl-tutorials/`](../fl-tutorials/) — runnable tutorials built on these templates (per-backend,
  with datasets and Makefile targets).
- [`docs/source/working-with-flip-apps.rst`](../docs/source/working-with-flip-apps.rst) — the guides
  for adapting or building an app to upload to FLIP.
- [`fl-services/AGENTS.md`](../fl-services/AGENTS.md#environment-variables) (`FL_APP_BASE_DIR`) and
  [`flip-api/AGENTS.md`](../flip-api/AGENTS.md) — how flip-api discovers, validates and bundles these
  templates at runtime.
