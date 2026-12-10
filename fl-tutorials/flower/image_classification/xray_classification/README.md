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

# Chest X-ray lesion classification

Flower port of the [FLARE chest-X-ray tutorial](../../../nvflare/image_classification/xray_classification/README.md).
It scores every X-ray against the lesions named in `app/config.json` (Effusion + Edema by default,
with "Lungs in normal arrangement" as a negative override) using a MONAI DenseNet121 trained with
multi-label BCE.

![Six chest radiographs, each with its reference finding and the model's scores for effusion and for edema](docs/radiographs_and_predictions.png)

*The task: say whether a chest radiograph shows effusion, edema or neither. Six test radiographs, each with
its reference finding and a trained model's score for both findings.*

The model trains from scratch (`pretrained=False`) because an FL app must never download at run
time (FLIP#1206). On a platform-managed estate the FL server has no internet route, nor does a
trust host behind an NHS firewall, and a run-time fetch bypasses the scanned upload path. The
FLARE tutorial's README records the measurement behind dropping the ImageNet initialisation
rather than shipping it. Apps that do need pretrained weights ship them as an uploaded file; the
FLARE autoencoder tutorial shows the pattern (`make weights`).

The cohort query (`query.sql`) is copied verbatim from the FLARE tutorial
and matches the chest-X-ray data seeded into the trust mock OMOP DB
(concept ids 4215818 / 4196943 / 40481136). `make e2e_smoke FL_BACKEND=flower`, run from the
repo root, uses this tutorial.

## At a glance

| Item | Value |
|---|---|
| What you upload | everything in `app/` |
| Job type | standard |
| Imaging | on, DICOM to NIfTI off |
| Cohort query | `query.sql` (`query_novocab.sql` for a trust without the OMOP vocabulary) |
| Dataset | `make -C fl-tutorials download-xray-data` |
| Simulator | `make -C fl-tutorials run-tutorial TUTORIAL=xray_classification FL_BACKEND=flower` (GPU) |

## Folder structure

```
xray_classification/
├── query.sql                  # Cohort SQL — verbatim from the FLARE tutorial
├── query_novocab.sql          # Same cohort for a trust without the OMOP vocabulary (picked automatically when HUB is unset)
├── pyproject.toml             # Dependency manifest + run config for local `flwr run`; ignored on upload (base bundle wins)
├── README.md
├── docs/                      # the figure above, and the script that draws it
├── Makefile                   # make prediction-figure: redraw the figure from a run's weights
└── app/
    ├── __init__.py
    ├── config.json            # Per-tutorial hyperparameters (LOCAL_ROUNDS, splits, LESIONS, ...)
    ├── config.toml            # Flower run-config for platform-submitted runs
    ├── client_app.py          # @app.train + @app.evaluate
    ├── task.py                # train_func / validate_func helpers
    ├── data_loading.py        # FLIP_BASE + lesion / row helpers
    ├── transforms.py          # MONAI X-ray transforms
    ├── models.py              # DenseNet121
    ├── loss_and_metrics.py    # BCE loss + per-lesion P/R/F1
    ├── server_app.py          # copy of fl-apps/flower/standard/app/server_app.py
    └── strategy.py            # copy of fl-apps/flower/standard/app/strategy.py
```

`server_app.py` and `strategy.py` are copies of the canonical `standard`
Flower base bundle at [`fl-apps/flower/standard/app/`](../../../../fl-apps/flower/standard/app).
They live here so that `flwr run` from this tutorial can resolve
`app.server_app` / `app.strategy` locally — FLIP's
`bundle_flower_application` overlays the same base files at deploy time, so
the upload flow is unaffected.

## Running this tutorial

> **Two paths.** The flwr simulator (first below) is what the release check runs, as for the FLARE
> tutorials. To run on the Flower containers by hand, use `fl-services/flower` (second below).
> Either way, use the make targets rather than invoking `flwr run` directly. The deployment wiring
> (the FL images, fl-api submit, SuperNode registration) is exercised end to end by
> `make e2e_smoke FL_BACKEND=flower` against the dev stack.

### Run on the flwr simulator (`make run-tutorial`)

First download the reference dataset (once; the FLARE tutorial reads the same copy), then run:

```bash
make -C fl-tutorials download-xray-data   # pulls aicentreflip/flip-fl-base-test-data into fl-tutorials/data/xrays_mini_300/
make -C fl-tutorials run-tutorial TUTORIAL=xray_classification FL_BACKEND=flower
```

Runs every ClientApp in-process — no SuperLink container, no SuperNodes, no fl-api, no Docker —
with the same `app/` code the Flower containers run: site identity comes from
`context.node_config`'s `partition-id`, which the simulator populates and a deployed SuperNode
accepts via `--node-config`.

Use the make target rather than a raw `flwr run`. Its script, `sim-tutorial.sh`, handles five sharp edges in this project:

1. A long-lived SuperLink caches its environment.
2. The ClientApp's working directory is a snapshot under `~/.flwr/apps/`.
3. `WORKING_DIR` defaults to a container path.
4. `flwr run . local` adopts whatever already listens on the local Control API port, so the script refuses to hand the run to a SuperLink another checkout left behind.
5. `flwr run --stream` returns 0 whatever became of the run, so the script's exit status is the run's own terminal status as the SuperLink reports it.

The script stops only its *own* stale simulator processes. A blanket `pkill -f flower-superlink` would also kill the FLIP dev stack's fl-server, whose processes are visible in the host PID namespace. Details: [3D spleen segmentation README](../../image_segmentation/3d_spleen_segmentation/README.md).

### On the Flower containers, by hand

From the Flower service directory:

```bash
cd fl-services/flower
make build                # build the fl-base / superlink / supernode images
make up                   # start fl-api, superlink, supernode-1, supernode-2
```

Then submit the run against the `fl-api` control plane:

```bash
make submit APP=xray_classification    # from fl-services/flower/
```

`fl-services/flower/compose.dev.yml` wires the containers:

- `DEV_DATAFRAME` and `DEV_IMAGES_DIR` come from your shell (Docker Compose's
  `${VAR}` substitutions in each SuperNode's `volumes:` block). Export them to this
  tutorial's data under `fl-tutorials/data/` before `make up`; unset, `make up` points
  them at empty placeholders (`/tmp/flwr-dev-images`, `/tmp/flwr-dev-dataframe.csv`).
  `WORKING_DIR` is fixed by the Makefile to `fl-services/flower/runs` (gitignored), the
  same directory `sim-tutorial.sh` uses.
- Inside the containers the mounts always land at stable locations (`/images`,
  `/dataframe_file`, `/app/runs`, and `fl-tutorials/flower` at `/app/src`, where
  the SuperLink reads a tutorial and its checkpoint), and the `environment:` blocks
  point the app at those paths, so relative paths in tutorial code resolve
  consistently regardless of your host layout.
- `make up` runs the stack `--insecure` (the SuperLink's mode is set by
  `command:`); `make up-secure` runs it with TLS and SuperNode auth after
  `make provision`.

The `DEV_DATAFRAME` CSV must expose chest-X-ray accession IDs with the same
column shape `query.sql` returns from the trust mock OMOP DB, except `person_id`.
`query.sql` projects `person_id` only so the trust can report per-subject age and
sex distributions. The app never reads it and nothing computes cohort statistics
on the local-sim path, so the recorded CSV omits it.

DICOMs land in `DEV_IMAGES_DIR` keyed by accession number. With `LOCAL_DEV=true`,
`flip.get_by_accession_number(..., resource_type=[ResourceType.DICOM])` reads them directly.

## Expected performance

The figure and the numbers here are from one 10-round run in the simulator on the reference dataset, two
sites (102 / 33 / 33 and 80 / 26 / 26 radiographs for training, validation and test):

```bash
bash fl-tutorials/flower/sim-tutorial.sh xray_classification --run-config 'num-server-rounds=10'
```

- The run's `test_f1-score` went 0.51, 0.68, 0.82, 0.91, 1.00 over the first five rounds and was 0.99 after
  round 10. The default is 3 rounds (`pyproject.toml`).
- Counted over the 59 test radiographs with a finding called present at a score of 0.5 or more, the
  best-round weights find all 16 effusion and all 19 edema cases and raise one false effusion: 58 of 59
  right. The run's own F1 is a mean over batches and sites, so the two need not agree.
- The run picks its best round by `test_f1-score` (`best-model-metric`), so these numbers are helped by the
  test radiographs.
- The six panels are the first two test radiographs with effusion, with edema and with neither, in
  accession order, not picked for their scores.
- On a development stack the same app does worse: every healthy study in the trusts' `cxr_project` tables
  is stored as "normal lungs: No" (FLIP#2425), so the model sees no clean negative example there.

To redraw the figure and print the counts, run in this folder:

```bash
make prediction-figure WEIGHTS=<path to a simulator run's best_FL_global_model.pt>
```

A simulator run leaves that file under `fl-services/flower/runs/`.

The radiographs are not patients' images. They are from `cxr_project`, which
[`fl-tutorials/datasets/README.md`](../../../datasets/README.md) records as the output of a generative model:
they were sampled from MONAI's chest X-ray latent diffusion bundle
([`cxr_image_synthesis_latent_diffusion_model`](https://github.com/Project-MONAI/GenerativeModels/tree/main/model-zoo/models/cxr_image_synthesis_latent_diffusion_model),
Apache 2.0), which was trained on [MIMIC-CXR](https://physionet.org/content/mimic-cxr-jpg/2.0.0/).

There is no reference training curve yet.

## Hyperparameters

`app/config.json` mirrors the FLARE chest-X-ray config:

| Key                  | Default | Meaning |
|----------------------|---------|---------|
| `LOCAL_ROUNDS`       | 3       | Local epochs per global round |
| `LR_START` / `LR_END`| 1e-3 / 1e-4 | ExponentialLR sweep across the local round, restarted every round (the FLARE twin decays once over the whole job) |
| `VAL_SPLIT`          | 0.2     | Validation fraction of the site's patients |
| `TEST_SPLIT`         | 0.2     | Test fraction of the site's patients (used by `@app.evaluate`) |
| `BATCH_SIZE`         | 8       | DataLoader batch size |
| `LESIONS`            | Effusion / Edema / "Lungs in normal arrangement" | Multi-label heads + the normal-override column |
| `value_to_numerical` | {0:"No",1:"Yes"} | Maps dataframe string values to binary labels |
| `VALIDATE_EVERY`     | 1       | Not read by the app: it validates after every epoch |

**A study that cannot be fetched moves no other case.** The loader is rebuilt on every round and
again for evaluation, so `flip.flower.identity.cohort_splits` decides each study's split from the
cohort alone, before any image is fetched:

- The split is by patient (`person_id`, or the accession where the cohort has none), so all of a
  patient's studies land in one split. `VAL_SPLIT` and `TEST_SPLIT` are fractions of patients.
- A study that cannot be used is dropped from its own split and logged with a count per split.

The split follows the cohort. If the cohort itself changes between two rounds (a patient opting
out drops out of the next fetch), one test case can move to validation and up to two validation
cases to training. Start a run once the image pull has finished, so that the studies a site can
use are the same on every round.

The loader reads the cohort row by row, because each row carries its own labels. A study the cohort
lists on several rows is therefore loaded once per row, each time with that row's labels: its images
are repeated in its split and counted that many times in the site's number of examples. Write the
cohort query so it returns one row per study.

## Best-model selection

This tutorial keeps the **best-scoring global model**, not just the last one. Two run-config keys drive it —
`app/config.toml` for platform-submitted runs, `[tool.flwr.app.config]` in `pyproject.toml` for local
`flwr run`:

```toml
best-model-metric = "test_f1-score"
best-model-metric-minimize = false
```

`test_f1-score` is the **macro F1 across lesions** that `app/client_app.py` reports from its evaluate pass
(`macro_mean` in `app/task.py`), matching the macro `VAL-F1-SCORE` the FLARE chest-X-ray tutorial selects
on. The server weight-averages it across trusts by `num-examples` and keeps the round that scores highest.

What changes when it is set:

- The evaluate phase runs **every round** instead of only the last, so each round's freshly aggregated model
  is actually measured. That is why `num-server-rounds` is 3 here (4 on the platform) — a one-round job's
  "best" model is by definition its final one.
- The results zip gains `best_FL_global_model.pt` next to `FL_global_model.pt`, in the same format, and
  `cross_val_results.json` gains `best_model` / `best_round` / `best_metric`. Nothing is fabricated: with no
  selection, or if the best-model write fails, the file and those keys are simply absent.

Two things worth knowing before you change the metric:

- **The key must be one the clients actually report.** Name a key nobody emits and the run completes with no
  best model at all, logging a warning per round rather than failing — check the ServerApp log if the
  artefact is missing.
- **On Flower the metric is measured on the test split**, because that is what the evaluate phase uses here.
  FLARE instead scores a pre-training pass over the *validation* split. Selecting on the test split is
  convenient for a tutorial but is a mild form of selection-on-test; point `best-model-metric` at a
  validation metric if you need the split kept clean.

## Differential privacy

Training updates are privatised **on the SuperNode**, before the reply leaves the trust. The
`flip_local_dp_mod` mod from
[`flip.flower.privacy`](../../../../flip-utils/flip/flower/privacy.py) clips the local update to a
fixed L2 norm and adds Gaussian noise scaled to the configured budget:

```
sigma = dp-sensitivity * sqrt(2 * ln(1.25 / dp-delta)) / dp-epsilon
```

It is wired in `app/client_app.py` as `@app.train(mods=[flip_local_dp_mod])`, so it covers training
rounds only — `@app.evaluate` is untouched. That mirrors the scope of the FLARE apps'
`PercentilePrivacy` result filter, though the mechanism is stronger: FLARE sparsifies by
percentile and adds no noise, while this is a real (epsilon, delta) mechanism: Flower's own
`LocalDpMod`, built from the run config each round, with FLIP's pre-clip norm report on top.

| Key                | Default | Meaning |
|--------------------|---------|---------|
| `dp-enabled`       | `true`  | Master switch. `false` makes the mod a pass-through, so DP-on / DP-off runs use an identical app |
| `dp-clipping-norm` | `200.0` | L2 norm the update is clipped to before noise; sized to this model's measured update norm (166-219) |
| `dp-sensitivity`   | `1e-4`  | How much one training example can move the update |
| `dp-epsilon`       | `10.0`  | Privacy budget — smaller means more privacy and more noise |
| `dp-delta`         | `1e-5`  | Probability the guarantee fails outright |

To override per run without editing the app, pass `--run-config` to `sim-tutorial.sh` (what
`make run-tutorial` runs); it forwards everything after the tutorial name to `flwr run`:

```bash
bash fl-tutorials/flower/sim-tutorial.sh xray_classification --run-config "dp-enabled=false"
bash fl-tutorials/flower/sim-tutorial.sh xray_classification --run-config "dp-epsilon=1.0 dp-clipping-norm=0.5"
```

> ⚠️ **The defaults are demonstration values, not a privacy budget.** `dp-clipping-norm` is sized
> to this model's update so clipping does not throttle training, but the noise comes from
> `dp-sensitivity` alone (sigma ≈ 4.8e-5), which is negligible beside an update of that norm. The
> configured `dp-epsilon` is therefore not the guarantee these runs get until the noise is
> calibrated to the clipping norm (FLIP#1760). A real budget calibrates `dp-sensitivity` to the local dataset — roughly
> `2 * dp-clipping-norm / |D|` for an average-of-examples update — and accounts for composition
> across rounds, which this mod does not do: every round spends the budget again. With only a
> handful of trusts the noise also does not average down the way central DP's does.

DenseNet121's integer BatchNorm counters (`num_batches_tracked`) are never sent: the apps exchange
the floating-point state only (`flip.flower.model_state`), so each site keeps its own counters.
A counter reveals how many steps a site trained, and clipping and noise cannot privatise it.

## Data assumptions

- `query.sql` resolves chest-X-ray accession IDs labeled with effusion / edema
  / normal lungs from the trust mock OMOP DB.
- DICOM payloads come back via `flip.get_by_accession_number(..., resource_type=[ResourceType.DICOM])`.
- The app reads DICOM only, so create its project with **DICOM to NIfTI** off: conversion would produce NIfTI nothing reads.
- Each `.dcm` becomes one training sample with the row's lesion labels.
