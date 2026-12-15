<!--
    Copyright (c) 2026 Flower Labs GmbH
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

# Spleen segmentation on CT

Flower port of the [NVFLARE spleen segmentation tutorial](../../../nvflare/image_segmentation/3d_spleen_segmentation),
adapted from Flower's MONAI quickstart. It trains the same MONAI 3D UNet on CT volumes from the
[Medical Segmentation Decathlon](http://medicaldecathlon.com/); [Data Location](#data-location) says where
the local data lives, and [data enrichment](#running-on-a-real-flip-project-data-enrichment) covers a real FLIP project.

![One CT slice, the same slice with its reference spleen mask, and with the mask the trained model predicts](docs/ct_reference_and_prediction.png)

*The task: outline the spleen on a CT scan. One slice, its reference mask, and the mask a trained model predicts.*

## At a glance

| Item | Value |
|---|---|
| What you upload | everything in `app/` |
| Job type | standard |
| Imaging | on, DICOM to NIfTI on; labels uploaded as [data enrichment](#running-on-a-real-flip-project-data-enrichment) |
| Cohort query | `query.sql` |
| Dataset | `make -C fl-tutorials download-spleen-data` |
| Simulator | `make -C fl-tutorials run-tutorial TUTORIAL=3d_spleen_segmentation FL_BACKEND=flower` (GPU) |

## Folder structure

```shell
3d_spleen_segmentation
├── app
│   ├── __init__.py
│   ├── client_app.py   # @app.train + @app.evaluate
│   ├── task.py         # train / validate / test loops
│   ├── data_loading.py # FLIP_BASE: cohort dataframe + NIfTI pairs, local or via flip
│   ├── transforms.py   # MONAI transforms + the sliding-window inferer
│   ├── models.py       # get_model(): the MONAI UNet
│   ├── config.json     # job_type + per-tutorial hyperparameters
│   ├── config.toml     # run-config overrides fl-api applies on a platform submit
│   ├── server_app.py   # copy of fl-apps/flower/standard/app/server_app.py
│   └── strategy.py     # copy of fl-apps/flower/standard/app/strategy.py
├── docs                # the figure above, and the script that draws it
├── Makefile            # make prediction-figure: redraw the figure from a run's weights
├── pyproject.toml      # flwr app definition + run-config defaults (local simulator only)
├── query.sql           # Cohort SQL — verbatim from the FLARE tutorial
└── README.md
```

## Running this tutorial

There are two ways to run this tutorial locally:

- **The flwr simulator** (`make -C fl-tutorials run-tutorial TUTORIAL=3d_spleen_segmentation FL_BACKEND=flower`,
  alias `sim-tutorial`) runs with no containers at all, as FLARE's tutorials do.
  It is what the release check runs.
- **The Flower containers** (`fl-services/flower`) run the SuperLink and SuperNodes by hand.

The app code is identical in both, and both give each site a disjoint slice of the cohort. The
deployment wiring (the FL images, fl-api submit, SuperNode registration) is exercised by
`make -C flip-api e2e_smoke_spleen FL_BACKEND=flower` against the dev stack.

### Run on the flwr simulator (`make run-tutorial`)

```bash
make -C fl-tutorials run-tutorial TUTORIAL=3d_spleen_segmentation FL_BACKEND=flower
```

Runs every ClientApp in-process — **no SuperLink container, no SuperNodes, no fl-api, no
Docker**.

**The app code is identical either way.** Site identity comes from `context.node_config`'s
`partition-id`, which the simulator populates and a deployed SuperNode accepts via
`--node-config`; `flip.flower.identity.client_identity` reads that, or `SUPERNODE_NAME` when a
container sets it. Nothing in `app/` knows which runtime it is in.

`flwr run` has five sharp edges, which is why this path is a make target rather than a raw
command — `sim-tutorial.sh` handles all five:

1. **A long-lived SuperLink caches its environment.** Ray workers inherit the SuperLink's env,
   not what you exported on the command line, so a SuperLink left over from an earlier run
   silently ignores your `DEV_DATAFRAME` / `WORKING_DIR` and the run dies with
   `PermissionError: '/app'` at the results-writing step. The script stops stale simulator
   processes first — but **only its own**: a blanket `pkill -f flower-superlink` on a host running
   the FLIP dev stack would also kill `deploy-fl-server-net-*`'s superlink, because container
   processes are visible in the host PID namespace. The script skips anything in a container and
   anything outside this checkout.
2. **The ClientApp's working directory is not your project directory.** `flwr run` installs a
   snapshot under `~/.flwr/apps/...` and runs from there, so relative data paths break. The
   script exports absolute `DEV_IMAGES_DIR` / `DEV_DATAFRAME`.
3. **`WORKING_DIR` defaults to `/app/runs`** — a path inside a SuperNode container that does not
   exist on the host. The script points it at the same host directory the compose path uses.
4. **`flwr run . local` connects to whatever already listens on the local Control API port**
   (`127.0.0.1:${FLWR_LOCAL_SUPERLINK_HTTP_API_PORT:-39091}`) and never checks who started it. A
   SuperLink another checkout left running captures the run, and the app then executes in *that*
   checkout's environment — its `flip` package, its Python, its numpy — with nothing in the output
   saying so but the venv paths in a traceback. Because the stale-process cleanup in point 1
   deliberately spares other checkouts' processes, the script refuses to start when the port is
   still taken after its own cleanup, naming the pid and command line where `ss` can see them.
5. **`flwr run --stream` returns 0 once the log stream closes, whatever became of the run.** A
   simulation that dies mid-round still hands back success. The script reads the run id off the
   stream, asks the SuperLink for the run's terminal status (`flwr ls`) and exits non-zero unless
   it is `finished:completed` — so a shell loop over `make run-tutorial` really does stop at the
   first failure.

FLIP's `DevSettings` singleton reads the data paths and `WORKING_DIR` once, at import time. The script sets them for you; you cannot change them during a run.

**Each site gets a disjoint slice.** `flip.flower.identity.partition_cohort` splits the fetched
dataframe by this client's `partition-id`, so the split is the same under the simulator and under
the compose stack — both of which otherwise hand every client the same `DEV_DATAFRAME`. It applies
only under `LOCAL_DEV`: deployed, each trust's data-access-api already serves that trust its own
cohort. See that function's docstring for how the buckets are chosen.

**A study that cannot be fetched moves no other case.** The loader is rebuilt on every round and
again for evaluation, so `flip.flower.identity.cohort_splits` decides each study's split from the
cohort alone, before any image is fetched:

- The split is by patient (`person_id`, or the accession where the cohort has none), so all of a
  patient's studies land in one split. `val-split` and `test-split` are fractions of patients.
- A study that cannot be used is dropped from its own split and logged with a count per split.

The split follows the cohort. If the cohort itself changes between two rounds (a patient opting
out drops out of the next fetch), one test case can move to validation and up to two validation
cases to training. Start a run once the image pull has finished, so that the studies a site can
use are the same on every round.

The first run is slow: `flwr run` builds a per-run environment under `~/.flwr/runtime-envs/` and
installs the app's dependencies (MONAI, torch) into it. The environment is deleted when the run
ends, but uv's cache keeps the downloaded wheels, so later runs start faster.

### On the Flower containers, by hand

Before `make up`, point the SuperNodes at this tutorial's data. If these are unset, `make up` mounts empty placeholders and the clients train on nothing:

```bash
export DEV_DATAFRAME="$(git rev-parse --show-toplevel)/fl-tutorials/data/spleen/dataframe.csv"
export DEV_IMAGES_DIR="$(git rev-parse --show-toplevel)/fl-tutorials/data/spleen/images"
```

Then, from the repository root:

```bash
cd fl-services/flower
make build                # build the fl-base / superlink / supernode images
make up                   # start fl-api, superlink, supernode-1, supernode-2
```

Then submit the run against the `fl-api` control plane:

```bash
make submit APP=3d_spleen_segmentation    # from fl-services/flower/
```

The default stack publishes no host ports; `make submit` execs into the fl-api
container. To POST from the host instead, publish the fl-api port by editing
the compose file and re-running `make up`.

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

## Expected performance

The figure and the numbers here are from one run on a two-trust development stack with the settings in
`app/config.toml`: 30 rounds of 5 local epochs, 8 training scans at each trust, 11 labelled scans kept back
as the two test splits. On one 24 GB GPU shared by both trusts it took between one hour and an hour and a
half.

- Validation Dice, as the weighted mean of the two trusts, went from 0.03 after round 1 to 0.78 after
  round 30 and was still rising; it had not plateaued.
- After three rounds it was 0.07. The simulator's default of 3 rounds of 1 epoch (`pyproject.toml`) shows
  the loop working, not a trained model.
- The final-round model scores a mean Dice of 0.75 on the 11 test scans, which is the `test_dice` the run
  reports. The best-round weights (`best_FL_global_model.pt`) score 0.64 to 0.90, median 0.83, mean 0.81.
  The run picks its best round by `test_dice`, so the second set of numbers is helped by the test scans.
- The figure shows the test scan with the median Dice, not the best one.

To redraw the figure and print the Dice of each test scan, download all 41 cases
(`make -C fl-tutorials download-spleen-data NUM_CASES=41`) and run, in this folder:

```bash
make prediction-figure WEIGHTS=<path to that run's best_FL_global_model.pt>
```

The Makefile names the scans of that run's test split. Weights from another run need that run's own test
scans (`TEST_ACCESSIONS`, `FIGURE_ACCESSION`): a scan one run tested on, another trained on. CT and reference
masks are from the Medical Segmentation Decathlon (CC BY-SA 4.0).

There is no reference training curve yet.

## Best-model selection

This tutorial keeps the **best-scoring global model**, not just the last one — a 30-round run has plenty of
room to peak early and drift afterwards. Two run-config keys drive it, in `app/config.toml` for
platform-submitted runs and `[tool.flwr.app.config]` in `pyproject.toml` for local `flwr run`:

```toml
best-model-metric = "test_dice"
best-model-metric-minimize = false
```

`test_dice` is the aggregated test Dice that `app/client_app.py` already reports from its evaluate pass; the
server weight-averages it across trusts by `num-examples` and keeps the round that scores highest.

What changes when it is set:

- The evaluate phase runs **every round** instead of only the last, so each round's freshly aggregated model
  is actually measured — 30 test-split inference passes per client rather than 1. That is the cost of
  selection here; drop the metric to `""` to go back to final-round-only evaluation.
- The results zip gains `best_FL_global_model.pt` next to `FL_global_model.pt`, in the same format, and
  `cross_val_results.json` gains `best_model` / `best_round` / `best_metric`. Nothing is fabricated: with no
  selection, or if the best-model write fails, the file and those keys are simply absent.
- The key must be one the clients actually report. Name a key nobody emits and the run completes with no
  best model at all, logging a warning per round rather than failing — check the ServerApp log if the
  artefact is missing.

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
| `dp-clipping-norm` | `20.0`  | L2 norm the update is clipped to before noise; sized to this model's measured update norm (21-22) |
| `dp-sensitivity`   | `1e-4`  | How much one training example can move the update |
| `dp-epsilon`       | `10.0`  | Privacy budget — smaller means more privacy and more noise |
| `dp-delta`         | `1e-5`  | Probability the guarantee fails outright |

To override per run without editing the app, pass `--run-config` to `sim-tutorial.sh` (what
`make run-tutorial` runs); it forwards everything after the tutorial name to `flwr run`:

```bash
bash fl-tutorials/flower/sim-tutorial.sh 3d_spleen_segmentation --run-config "dp-enabled=false"
bash fl-tutorials/flower/sim-tutorial.sh 3d_spleen_segmentation --run-config "dp-epsilon=1.0 dp-clipping-norm=0.5"
```

> ⚠️ **The defaults are demonstration values, not a privacy budget.** `dp-clipping-norm` is sized
> to this model's update so clipping does not throttle training, but the noise comes from
> `dp-sensitivity` alone (sigma ≈ 4.8e-5), which is negligible beside an update of that norm. The
> configured `dp-epsilon` is therefore not the guarantee these runs get until the noise is
> calibrated to the clipping norm (FLIP#1760). A real budget calibrates `dp-sensitivity` to the local dataset — roughly
> `2 * dp-clipping-norm / |D|` for an average-of-examples update — and accounts for composition
> across rounds, which this mod does not do: every round spends the budget again. With only a
> handful of trusts the noise also does not average down the way central DP's does.

The UNet's integer BatchNorm counters (`num_batches_tracked`) are never sent: the apps exchange
the floating-point state only (`flip.flower.model_state`), so each site keeps its own counters.
A counter reveals how many steps a site trained, and clipping and noise cannot privatise it.

## Running on a real FLIP project: data enrichment

Everything above runs against **local** data. On a real FLIP project the images come from each Trust's
PACS — and PACS supply images only. A segmentation mask is a 3D volume with nowhere to live in OMOP, so
the labels must be uploaded into each Trust's XNAT before training. That is the platform's **data
enrichment** stage.

(Contrast the [chest X-ray classification tutorial](../../image_classification/xray_classification/README.md), whose labels *are* in OMOP: its cohort query projects
them as dataframe columns and it needs no enrichment. See the [Data Enrichment user guide](../../../../docs/source/user-guides/user-data-enrichment.rst).)

Each label must land in the **same scan's `NIFTI` resource** as its image, named to match — the app
pairs them by filename, substituting `/input_` with `/label_`. Run the upload **after the image pull and
after DICOM-to-NIfTI conversion**.

> **Download the whole cohort before enriching.** `download-spleen-data` defaults to
> `NUM_CASES=10` while the accession mapping spans 41. Enriching from a partial download succeeds
> but leaves most of the cohort unlabelled, and the command says so; use
> `make -C fl-tutorials download-spleen-data NUM_CASES=41` for full coverage.

```bash
make -C fl-tutorials download-spleen-data FL_BACKEND=flower

export XNAT_HOST=https://xnat.trust.example
export XNAT_USER=your-username
export XNAT_PASS=your-password

make -C fl-tutorials upload-spleen-labels FL_BACKEND=flower FLIP_PROJECT_ID=<project-uuid> \
  XNAT_URLS="http://127.0.0.1:18105 http://127.0.0.1:18107" DRY_RUN=1
```

`DRY_RUN=1` reports what would happen without changing anything — do that first, then drop it to upload.

One invocation covers every Trust in `XNAT_URLS`, with `XNAT_USER` / `XNAT_PASS` as the credentials;
`XNAT_HOST` is the single-server fallback when no `XNAT_URLS` is given. List every Trust in the project: each Trust's XNAT holds only its own studies, and a Trust left without labels fails training.

In the example, `XNAT_URLS` is the dev roster: GSTT on 18105 and KCH on 18107. These are xnat-web's plain-HTTP ports on the host's loopback, each web port + 10000 (the web ports, 8105 and 8107, are HTTPS). Ports 8104 and 8106 are the DICOM receivers and will not answer a REST call.

Enrichment is **backend-agnostic**: the labels live in XNAT, so a project enriched once can be trained by
either backend. The upload script is a single copy in
[`fl-tutorials/datasets/spleen/`](../../../datasets/spleen), pointed at the one spleen tree both backends
read — see the
[FLARE spleen tutorial's README](../../../nvflare/image_segmentation/3d_spleen_segmentation/README.md) for
the full walkthrough and options.

## Data Location

Locally, the app reads from the shared gitignored `fl-tutorials/data/` root:

- `data/spleen/dataframe.csv`
- `data/spleen/images`

These files are the same MSD download the FLARE tutorial reads, so both backends train on the same cases (`NUM_CASES`, default 10 — see [`fl-tutorials/datasets/README.md`](../../../datasets/README.md)). On a FLIP project the images come from each Trust's PACS instead; see [data enrichment](#running-on-a-real-flip-project-data-enrichment).
