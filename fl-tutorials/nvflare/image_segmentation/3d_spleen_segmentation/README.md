# Spleen segmentation on CT

This tutorial trains a 3D UNet spleen segmentation model on CT scans from the
[Medical Segmentation Decathlon (MSD)](http://medicaldecathlon.com/) using the **FLARE Client API**
(`nvflare.client`). The job is defined entirely in Python via `FlipFedAvgRecipe` — no hand-written
JSON configs required.

The training code is adapted from the MONAI spleen example:
<https://github.com/Project-MONAI/tutorials/blob/main/3d_segmentation/spleen_segmentation_3d.ipynb>

![One CT slice, the same slice with its reference spleen mask, and with the mask the trained model predicts](../../../flower/image_segmentation/3d_spleen_segmentation/docs/ct_reference_and_prediction.png)

*The task: outline the spleen on a CT scan. One slice, its reference mask, and the mask a trained model predicts.
The picture is from a run of the [Flower version](../../../flower/image_segmentation/3d_spleen_segmentation/README.md#expected-performance)
of this tutorial, which trains the same network on the same data; its README says how it was made. The figure and
its script live there, and `make prediction-figure WEIGHTS=<best_FL_global_model.pt>` here redraws it.*

## At a glance

| Item | Value |
|---|---|
| What you upload | everything in `app_files/` |
| Job type | standard |
| Imaging | on, DICOM to NIfTI on; labels uploaded as [data enrichment](#running-on-a-real-flip-project-data-enrichment) |
| Cohort query | `query.sql` |
| Dataset | `make -C fl-tutorials download-spleen-data` |
| Simulator | `make -C fl-tutorials run-tutorial TUTORIAL=3d_spleen_segmentation` (GPU) |
| MAP packaging | `export/metadata.json` and `export/inference.json` (not uploaded) |

## Data requirements

Each converted `input_*.nii.gz` CT volume must have a sibling `label_*.nii.gz` segmentation mask in
the same folder. The trainer skips non-3D images and image/label pairs whose shapes differ, and **fails
loudly when no pair is found**. On the platform that almost always means the data-enrichment (label
upload) step was skipped: the trust PACS supplies CT images only. See
[Running on a real FLIP project](#running-on-a-real-flip-project-data-enrichment) and the
[Data Enrichment user guide](../../../../docs/source/user-guides/user-data-enrichment.rst).

### Dataset setup (local runs)

The shared MSD spleen download tooling used by every spleen tutorial lives in
[`fl-tutorials/datasets/spleen/`](../../../datasets/spleen) (with its own `uv` project in
`pyproject.toml`). From the repo root:

```bash
make -C fl-tutorials download-spleen-data          # NUM_CASES=<1-41> to control size (default 10)
```

which runs `download_spleen_dataset.py` (downloads MSD spleen data and reorganises it so each
subject folder holds both the image and its label) followed by `create_spleen_accession_csv.py`
(builds the `accession_id` dataframe the trainer reads in LOCAL_DEV). Data lands under the shared
`fl-tutorials/data/spleen/` (gitignored):

```text
data/spleen/
├── images/
│   ├── subject_2/
│   │   └── scans/
│   │       ├── input_spleen_2.nii.gz
│   │       └── label_spleen_2.nii.gz
│   └── ...
└── dataframe.csv
```

The downloader refuses to write into an existing output folder — delete or rename the target
directory before re-running.

## The network

A MONAI UNet, with `spatial_dims` read from `net_config` in `config.json`. The architecture is identical
to the [spleen evaluation tutorial](../../image_evaluation/3d_spleen_segmentation_evaluation/)'s, so its
checkpoints load there directly.

## The training logic

DiceCE loss (`lambda_ce=0.2`, `lambda_dice=0.8`), Adam, gradient clipping at `max_norm=1.0`.
Validation runs at the end of each local epoch (`VALIDATE_EVERY` in `config.json`) with
sliding-window inference, reporting mean Dice. Global model evaluation is handled by the server
workflow — no `validator.py` needed.

### Best-model selection

`BEST_MODEL_METRIC` in `config.json` enables saving the best global model alongside the final one
(default `VAL_DICE`; set `BEST_MODEL_METRIC_MINIMIZE: true` for loss-like metrics). Each round the
trainer evaluates the *received* global model on its validation split before training and reports
`VAL_LOSS` / `VAL_DICE` on the returned `FLModel`; the server's stock `IntimeModelSelector`
averages the chosen metric across clients and saves `best_FL_global_model.pt` whenever it improves.
Round 0 is never selected (no aggregated model exists yet), so `BEST_MODEL_METRIC` requires
`GLOBAL_ROUNDS >= 2` in `config.json` — platform uploads reject the combination otherwise. Remove
both keys to skip selection (and the extra per-round validation pass).

### On a CPU-only trust

The trainer falls back to CPU when no GPU is visible, so the app runs on a trust with
`NUM_AVAILABLE_GPUS=0`, but its defaults need more than 3.5 GB of memory for one training step: each step
takes `NUM_CROPS` random 96³ crops of a volume (default 4), and every crop holds its activations through
the network. On a CPU host with little memory, set in `config.json`:

```json
"NUM_CROPS": 1,
"BATCH_SIZE": 1,
"DATALOADER_WORKERS": 0
```

and request no GPUs for the run (`--gpus 0` with the e2e smoke). On a 4-CPU, 8 GB trust with 12 studies,
a local epoch then took under a minute and the FL client peaked at 1.8 GB.

## FLIP-specific values

`job.py` reads `FLIP_PROJECT_ID` and `FLIP_QUERY` from environment variables (stubs in `.env.app`)
and writes them into the exported job's `config_fed_client.json`. The query is not passed as a CLI
flag, because FLARE splits task arguments on whitespace and SQL contains spaces: the trainer reads it
from `config_fed_client.json` at run time via `load_query()`. `.env.app` ships `FLIP_PROJECT_ID=dev`:
a local run (`LOCAL_DEV`) ignores the value, but the `--project_id {project_id}` task argument needs a
non-empty token to substitute.

## How to run

### Export (primary — no GPU needed)

Produces a complete FLARE job directory under `./fl_job/flip_fedavg/` including:
- `meta.json` with `custom_props.model_id` (dev UUID for local use)
- `app/config/config_fed_server.json` and `config_fed_client.json`
- `app/custom/` with the bundled `flip/` package and all user app files staged alongside it

```bash
make export
```

or equivalently — the Makefile runs `job.py` in the **flip-utils** environment with the `nvflare` and `full`
extras (the same package set the `flare-fl-base` FL image installs via `uv sync --extra nvflare --extra full`), so a
local run matches the deployed image and a bare `uv run` (repo-root venv, no torch/nvflare/monai) is
avoided:

```bash
uv run --project ../../../../flip-utils --extra nvflare --extra full python job.py --export --export-dir ./fl_job --n_clients 2 --num_rounds 2
```

> **Note:** `make run`, which `run-tutorial`/`run-all-tutorials` call, is the same as `make sim` (GPU + data).

### SimEnv (requires GPU + data)

Runs the job under the FLARE simulator with a local GPU, after the [dataset setup](#dataset-setup-local-runs) above:

```bash
make sim
```

### Overriding rounds and clients

`NUM_ROUNDS` (default `2`) and `N_CLIENTS` (default `2`) parameterise both `make export` and
`make sim`/`make run`, and propagate through the tutorial harness:

```bash
make sim NUM_ROUNDS=10                                                        # 10-round local simulation
make export NUM_ROUNDS=10 N_CLIENTS=3
make -C fl-tutorials run-tutorial TUTORIAL=3d_spleen_segmentation NUM_ROUNDS=10
```

> **Local knob only.** `--num_rounds` governs local simulation and export. In production the FL API
> reads `GLOBAL_ROUNDS` from `config.json` at submit time and overrides whatever `job.py` baked into
> the exported config — deployed round counts come from `config.json`, never from these flags.

### Running against the FLIP stack

The standalone FLARE submit path (`make -C fl-services/nvflare submit`) is **not wired** (it is
admin-API based, unlike Flower's HTTP submit), so run locally via the simulator instead. To exercise
the full platform path, upload the app files through the FLIP UI and submit [`query.sql`](query.sql)
as the cohort query. The FL API bundles the template and applies `config.json`'s `GLOBAL_ROUNDS` at
submit time. `make -C flip-api e2e_smoke_spleen` runs this app on that path (FL_BACKEND=nvflare, the
default), the label upload below included. Training fails with "No image/label pairs
found" until the labels are uploaded next to the pulled images in XNAT: see
[data enrichment](#running-on-a-real-flip-project-data-enrichment).

## Running on a real FLIP project: data enrichment

The `export` and `sim` runs above use **local** data. On a real FLIP project the images come from
each Trust's PACS — and PACS supply images only. A segmentation mask is a 3D volume
with nowhere to live in OMOP, so the labels have to be uploaded into each Trust's XNAT before training.
That upload is the platform's **data enrichment** stage.

(Contrast the [chest X-ray classification tutorial](../../image_classification/xray_classification/), whose
labels *are* in OMOP: its `query.sql` returns them as dataframe columns, so it needs no enrichment. See the
[Data Enrichment user guide](../../../../docs/source/user-guides/user-data-enrichment.rst).)

Each label must land in the **same scan's `NIFTI` resource** as its image, named to match — the training
code pairs them by filename, substituting `/input_` with `/label_`:

```text
NIFTI resource of one scan
├── input_spleen_2.nii.gz   # pulled from PACS, converted by FLIP
└── label_spleen_2.nii.gz   # uploaded by you
```

Run the upload **after the image pull and after DICOM-to-NIfTI conversion** — the target filename is
derived from the converted image, so running earlier silently skips every scan.

### Uploading the MSD labels

First download all 41 cases (the default of 10 covers only part of the cohort):

```bash
make -C fl-tutorials download-spleen-data NUM_CASES=41
```

Then, with network access to each Trust's XNAT and credentials in the environment (the `XNAT_URLS`
below are the two local dev Trusts' XNAT web ports; replace them with your Trusts' XNAT web URLs):

```bash
export XNAT_USER=your-username
export XNAT_PASS=your-password

make -C fl-tutorials upload-spleen-labels FLIP_PROJECT_ID=<project-uuid> \
  XNAT_URLS="http://127.0.0.1:18105 http://127.0.0.1:18107" DRY_RUN=1
```

`DRY_RUN=1` reports what would happen without changing anything — do that first, then drop it to
upload.

**Enrich every Trust.** Each Trust's XNAT holds only its own studies, so the project is enriched
only once all of them are; a Trust left without labels fails training at the zero-pairs guard. The
`XNAT_URLS` list above is the dev roster — GSTT on 18105, KCH on 18107, xnat-web's plain-HTTP ports on
the host's loopback (each web port + 10000; the web ports 8105 and 8107 are HTTPS); 8104 and 8106 are the
DICOM receivers and will not answer a REST call — and one invocation covers both. Where the Trusts need different logins, set `XNAT_CREDENTIALS_FILES` to one credentials file per
Trust (space-separated) instead. With neither, the upload goes to the single server in `XNAT_HOST`. Sending the
whole mapping to every Trust is safe: an accession exists at exactly one site, and the others report
it as "no matching scan".

The accession-to-case mapping is fetched at run time from the public `londonaicentre/trust-data` dataset
(the same mock data the Trusts are seeded from), so nothing needs to be checked in. It is cached beside
the labels directory, so a re-run needs no network. It is read at the data-version tag pinned in
`trust/.data_version`; set `HF_TRUST_DATA_REVISION=<sha|main>` to read another revision.

`TRUST=N` filters the manifest to one site using that dataset's `source_trust` column (`1` is GSTT,
`2` is KCH), and is rarely needed now that one run covers the roster. It is the **OMOP data
partition**, not the FL kit slot of the same `Trust_N` name that the hub assigns at registration —
the two numberings are unrelated, and confusing them uploads a site's labels to the wrong XNAT,
where every accession reports the benign-looking "no matching scan".

Options: `OVERWRITE=1` to replace labels already in place, `XNAT_CREDENTIALS_FILE=<path>` to read
credentials from a JSON file instead of the environment.

This step is **backend-agnostic** — the labels live in XNAT, so a project enriched once can be trained
by either the FLARE or the Flower spleen tutorial. The Flower tutorial uses the same `upload-spleen-labels` target.
