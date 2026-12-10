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

# Prostate MRI zonal segmentation

This tutorial trains a 3D U-Net, planned with nnU-Net and built with MONAI, to outline the
**prostate gland and its two zones** (peripheral zone, PZ, and transition zone, TZ) on T2-weighted MRI from the public
[PI-CAI](https://pi-cai.grand-challenge.org/) dataset, across several FLIP trusts. It differs from
the [spleen tutorial](../3d_spleen_segmentation/README.md) in two ways worth learning from:

- **The network is planned, not hand-picked.** nnU-Net's *experiment planner* measures the cohort
  (voxel spacing, image shape, foreground intensities) and derives the U-Net topology, patch size
  and normalisation from it. The plan it writes is committed with the app and both the server and
  every client build the same network from it (`app/models.py`). Because the three PI-CAI centres
  scan at different resolutions, **planning per site yields different architectures** whose
  weights cannot be averaged — so the plan is generated once, pooled over every site, and shipped
  to all of them. See [nnU-Net plans](#nnu-net-plans).
- **A study is three scans and the app must pick one.** Each accession pulls a T2W, an ADC and a
  high-b DWI series, all with the same masks beside them after enrichment. `app/data_loading.py`
  selects the requested series from the XNAT export layout rather than assuming one image per
  study. See [Data on the platform](#data-on-the-platform).

The training recipe is nnU-Net's (deep-supervised Dice + binary cross-entropy, SGD with polynomial decay,
patch-based training with nnU-Net's augmentations), ported from the standalone trainer this tutorial
grew out of — see [Reference (standalone) trainer](#reference-standalone-trainer).

## At a glance

| Item | Value |
|---|---|
| What you upload | everything in `app/`, the committed plan included |
| Job type | standard |
| Imaging | on, DICOM to NIfTI on; masks uploaded as data enrichment |
| Cohort query | `query.sql` |
| Dataset | `make -C fl-tutorials prepare-prostate-local-data NUM_CASES=12` (simulator); `make -C fl-tutorials download-prostate-data FOLDS=0` (platform) |
| Simulator | `make -C fl-tutorials sim-tutorial TUTORIAL=3d_prostate_segmentation FL_BACKEND=flower` (GPU; Flower only) |

## Folder structure

```text
3d_prostate_segmentation
├── app/                                    # FLAT: everything here is uploaded to the platform
│   ├── client_app.py                       # Flower ClientApp: cohort -> pull -> train_seg -> reply
│   ├── server_app.py                       # byte-copy of fl-apps/flower/standard (FedAvg + FLIP status)
│   ├── strategy.py                         # byte-copy of fl-apps/flower/standard (per-client metrics)
│   ├── models.py                           # the plan JSON -> MONAI DynUNet; get_model()
│   ├── task.py                             # plan geometry, DS loss, optimiser/scheduler, per-volume eval
│   ├── data_loading.py                     # FLIP_BASE + select_series() + build_dataset()
│   ├── dataset.py                          # affine-matched image/mask loading (build_loader, PicaiDataset)
│   ├── preprocess.py                       # pad/crop/normalise, augmentations, the patch iterator
│   ├── train_helpers.py                    # train_seg — the training epoch, as ported
│   ├── nnUNetPlans_segmentation.json       # the pooled nnU-Net plan (make plan); COMMITTED
│   ├── config.json                         # job_type + MODALITY + TRAIN (train_seg's conf)
│   └── config.toml                         # platform run-config overrides (rounds, lr, best-model)
├── calculate_dataset_fingerprint_segmentation.py   # nnU-Net fingerprint + planner (host-side, needs nnunetv2)
├── nnunet_train.py, nnunet_infer.py, network.py    # REFERENCE ONLY: the standalone trainer the app was ported from
├── Makefile                                # make plan (FINGERPRINT=<model> plans from the federated fingerprint job)
├── pyproject.toml                          # flwr app config for the simulator (+ `planning` dependency group)
├── query.sql                               # the cohort: every PI-CAI MRI series, with ISUP / csPCa / PI-RADS
└── README.md
```

`app/` has no sub-folders on purpose: the platform's upload is non-recursive, and `.md` files are
not uploadable, which is why the plan's provenance is recorded here rather than beside the JSON.

## Running this tutorial

### Fast local iteration: the flwr simulator (`make sim-tutorial`)

No containers; `flwr run` in flip-utils' environment, two simulated sites slicing one dev cohort.
When the host has a GPU each site gets an equal share of it (`SIM_NUM_GPUS=<fraction>` overrides,
`SIM_NUM_GPUS=0` keeps the CPU — about ten times slower for this network).

```bash
# 1. PI-CAI fold 0 (5 GB) -> the simulator layout for the first NUM_CASES studies (~1 min per 10)
make -C fl-tutorials prepare-prostate-local-data NUM_CASES=12
# 2. two rounds of one epoch (pyproject.toml's defaults)
make -C fl-tutorials sim-tutorial TUTORIAL=3d_prostate_segmentation FL_BACKEND=flower
```

Keep `NUM_CASES` at 10 or more: each simulated site gets roughly half the studies and the 20 % / 20 %
validation and test splits must each land at least one study per site. Results (final and best
global model, `cross_val_results.json`) go under `fl-services/flower/runs/<model-id>/training_outputs/`.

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

### On the platform

The cohort is `prostate_project`, published on `aicentreflip/trust-data` and seeded into the dev
trusts with `make -C trust seed-trusts PROJECTS=prostate_project` (one PI-CAI centre per trust:
ZGT → trust 1, PCNN → trust 2). The masks are **not** in OMOP — a segmentation has nowhere to live in a
cohort query — so they reach the project as **data enrichment**: after the image pull,
`upload-prostate-labels` writes the whole-gland mask (`label_*`) and the zonal mask (`zonal_*`)
into every scan's `NIFTI` resource on every trust's XNAT. The end-to-end smoke test (`e2e_smoke_prostate`) does all of it:

```bash
make -C fl-tutorials download-prostate-data FOLDS=0         # the labels + zonal labels (+ images)
make -C flip-api e2e_smoke_prostate FL_BACKEND=flower        # cohort -> pull -> enrichment -> training -> download
```

Standalone enrichment, outside the smoke (both dev trusts; `DRY_RUN=1` to check first):

```bash
make -C fl-tutorials upload-prostate-labels FLIP_PROJECT_ID=<uuid> \
  XNAT_URLS="http://127.0.0.1:8105 http://127.0.0.1:8107" DRY_RUN=1
```

Or upload `app/` by hand in the UI (`query.sql` is the cohort), run the enrichment, confirm it, and
train. `app/config.toml` carries the platform's round budget. The UI steps are in the user guide's
[Data Enrichment](../../../../docs/source/user-guides/user-data-enrichment.rst) page.

## Data on the platform

`query.sql` selects every PI-CAI MRI series in OMOP — **one row per series, three per study**, all
sharing an `accession_id` — together with the marksheet's ISUP grade group, clinically significant
cancer flag and highest lesion PI-RADS, so a cohort can be narrowed on them. The app pulls each study
**once** and then has to pick the T2W series out of the three files it gets back. `select_series` in
`app/data_loading.py` tries, in order:

1. the scan folder: XNAT exports `…/scans/<scan id>-<description>/resources/NIFTI/files/`, and the
   scan id is the DICOM SeriesNumber the dataset stamps (1 = T2W, 2 = ADC, 3 = high-b DWI);
2. a `_t2w` token in the file name (the naming of the simulator's own data);
3. a single candidate, whatever it is called;

and raises, listing the files, when none of these singles one out — a broken pull must not become a
coin toss. The masks are then the `label_` / `zonal_` siblings of the chosen image. Image and masks
are paired **by affine, not by array index** (`app/dataset.py`): XNAT's dcm2niix stores volumes with
the row axis reversed relative to the `.mha`-derived masks, and reading both through `Orientationd`
puts them on one grid (`fl-tutorials/tests/test_prostate_dataset_orientation.py` pins it).

The simulator reads the same shape from disk: `prepare-prostate-local-data` writes
`data/prostate/images/<accession>/scans/<n>-<Description>/{input,label,zonal}_<accession>_<mod>.nii.gz`
straight from the PI-CAI download and a `dataframe.csv` with `query.sql`'s columns, so the series
selection and mask pairing exercised locally are the ones that run on a trust.

## nnU-Net plans

Training is configured by a **dataset fingerprint** (per-case spacing, cropped shape and foreground
intensity statistics) and the **experiment plan** derived from it (target spacing, patch and batch
size, normalisation, U-Net topology). `calculate_dataset_fingerprint_segmentation.py` — nnU-Net v2's
extractor and planner, adapted — produces both from the partitioned site folders.

**Prerequisite:** `make plan` needs the dcm2niix-converted site tree
(`download-prostate-data` → `convert-prostate-to-dicom` → `convert-prostate-to-nifti` →
`partition-prostate-data`; the NIfTI step runs the platform's own dcm2niix image in Docker). Without
Docker, `make -C fl-tutorials prepare-prostate-local-data PROSTATE_SITE_TREE=data/prostate/local_sites`
lays a SimpleITK-converted tree out in the same shape under `fl-tutorials/data/` (a relative path is
taken from `fl-tutorials/`), and `make plan PLAN_SITES='../../../data/prostate/local_sites/*'`, run here,
gives the same plan: the fingerprint reads only zooms, cropped shapes and intensities, none of which depend
on the storage order.

Then, from this tutorial's directory:

```bash
uv sync --group planning          # nnunetv2 and its dependencies, for the planner only
make plan                         # pooled over data/prostate/sites/{ZGT,PCNN,RUMC}; copies the plan into app/
make plan PLAN_SITES=../../../data/prostate/sites/RUMC   # one site, for comparison
```

**Make one plan from all sites together and give every site the same file.** Here is what you get
when each site is planned on its own, on PI-CAI fold 0 (`t2w`, `--gpu-memory-GB 24`, the Makefile
default):

| site | studies | median spacing (d, h, w) | median shape | patch size | stages |
| ---- | ------- | ------------------------ | ------------ | ---------- | ------ |
| ZGT  | 76  | `[3.0, 0.5, 0.5]`   | `[21, 383, 383]`  | `[24, 384, 384]` | 7 |
| RUMC | 155 | `[3.0, 0.5, 0.5]`   | `[19, 383, 383]`  | `[24, 384, 384]` | 7 |
| PCNN | 69  | `[3.0, 0.34, 0.34]` | `[27, 1024, 672]` | `[16, 640, 448]` | 7 |
| all three pooled | 300 | `[3.0, 0.5, 0.5]` | `[21, 383, 383]` | `[24, 384, 384]` | 7 |

ZGT and RUMC get the same network as the pooled plan. PCNN, which has the finest in-plane
resolution, gets a different one (`[1, 3, 3]` kernels at stage 3 where the others have `[3, 3, 3]`,
and different strides). Its weights have different shapes, so they can't be averaged with the other
sites'. Pooling only combines shape and intensity statistics at planning time; no images leave a
site during training.

We plan with a 24 GB budget so the patch covers the whole 384 × 384 crop. Each training step uses
all the patches of one study (`batch-size = 1`), so a study is 1 patch, or 2 if it has more than 24
slices. A step then needs about 12 GiB in bf16. A smaller budget gives a smaller patch, which needs
a 2 × 2 grid to cover the crop and actually uses more memory (8–12 patches of `[16, 320, 320]` at
8 GB, which no longer fits on a 24 GB GPU for the deepest studies).

### When no host can read every site

`make plan` above reads every site's images in one place, which only public data allows. For a real
federation, run the [fingerprint job](../3d_prostate_nnunet_fingerprint/README.md) first: each site
sends histograms of its own cases, the server's weighted average pools them, and

```bash
make plan FINGERPRINT=<that job's FL_global_model.pt> PLAN_GPU_MEMORY_GB=<the smallest GPU in the federation>
```

runs the same planner on the pooled result. On PI-CAI fold 0 it gives the network committed here
(that tutorial's "Agreement with the pooled plan").

**Provenance of the committed plan** (`app/nnUNetPlans_segmentation.json`). Record the route, cohort,
budget and date here whenever the plan is regenerated.

- **Regenerated:** 2026-10-05
- **Cohort:** PI-CAI fold 0, pooled over `sites/{ZGT,PCNN,RUMC}` = 76 + 69 + 155 = 300 studies
- **Route (canonical dcm2niix):** `download-prostate-data FOLDS=0` → `convert-prostate-to-dicom` (t2w/adc/hbv) →
  `convert-prostate-to-nifti` (`ghcr.io/londonaicentre/xnat-dcm2niix:v1.0.20260724`) → `partition-prostate-data` → `make plan`
- **Planner flags:** `--modality t2w`, `--gpu-memory-GB 24`
- **Result** (the pooled row of the table above): median spacing `[3.0, 0.5, 0.5]`, median shape `[21, 383, 383]`,
  patch `[24, 384, 384]`; seven stages `[32, 64, 128, 256, 320, 320, 320]`; kernels `[1,3,3] [1,3,3] [3,3,3] ×5`;
  strides `[1,1,1] [1,2,2] [1,2,2] [2,2,2] [2,2,2] [1,2,2] [1,2,2]`; foreground mean/std 214.5 / 116.1
- **As an `NnUNetDynUNet`:** 44.6 M parameters with five auxiliary outputs

### From the plan to a MONAI network

The platform's FL images carry MONAI but not `nnunetv2`, and an app must not install packages at run
time, so `app/models.py` builds the network with MONAI instead: `NnUNetDynUNet`, a subclass of
MONAI's `DynUNet`, built from the plan's `arch_kwargs`:

| plan (`arch_kwargs`) | `DynUNet` argument |
| --- | --- |
| `kernel_sizes` | `kernel_size` |
| `strides` | `strides` |
| `strides[1:]` | `upsample_kernel_size` |
| `features_per_stage` | `filters` |
| `conv_bias` | `conv_bias` |
| `n_stages - 2` | `deep_supr_num` (nnU-Net supervises every decoder resolution but the lowest) |

Instance norm and leaky ReLU are used as planned. A plan that DynUNet cannot build faithfully (a residual
encoder, or a stage with other than two convolutions) raises an error rather than being approximated.

## Metrics and best-model selection

Reported per client and round:

- **Training:** `train_loss`, `val_loss`, `val_dice_mean` and the per-zone `val_dice_wg`, `val_dice_pz`,
  `val_dice_tz` (whole gland, PZ, TZ). Each is also reported as a per-epoch series (`<name>@epoch.x_<N>`).
- **Evaluate phase:** `test_loss`, `test_dice_mean`, `test_dice_wg/pz/tz`, scored **per volume** on the test
  split with sliding-window inference.

The training and validation Dice that `train_seg` reports are per-**patch** averages, so they are not
directly comparable with the per-volume test Dice.

The aggregated `test_dice_mean` selects the best global model (`best_FL_global_model.pt`, saved alongside
the final one). The selecting metric is `best-model-metric` in `config.toml`.

## Differential privacy

Same mechanism as the [spleen tutorial](../3d_spleen_segmentation/README.md) (background: [Privacy controls on model updates](../../../../docs/source/components/component-fl-privacy.rst)): `flip.flower.privacy.flip_local_dp_mod` clips each client's
update to `dp-clipping-norm` and adds Gaussian noise calibrated to (`dp-epsilon`, `dp-delta`) before
the reply leaves the SuperNode; `dp-enabled = false` switches it off. DynUNet with affine instance
norm has only floating-point tensors, so every array is privatised.

## Reference (standalone) trainer

`nnunet_train.py`, `nnunet_infer.py` and `network.py` stay at the tutorial root as the standalone
(non-federated) trainer this app was ported from. They are not runnable on the platform — they need
`nnunetv2` and read site folders rather than a FLIP cohort.

| standalone | federated app |
| --- | --- |
| `nnunet_train.py` plan reading (`PlansManager`, `possible_patch_size`) | `task.plan_geometry` |
| `network.build_network_architecture` (nnU-Net `PlainConvUNet`) | `models.build_dynunet_from_plan` (`NnUNetDynUNet`, the same network on MONAI's `DynUNet`) |
| `nnunetv2` `DeepSupervisionWrapper` | `task.DeepSupervisionLoss` |
| `build_augmentations`, `PatchIterd(..., mode="wrap")` | `preprocess.build_augmentations`, `preprocess.build_patch_iter` |
| SGD + `PolynomialLR` over `epochs` | `task.build_optimizer`, `task.build_scheduler` (decay spans `rounds × local-epochs`) |
| `train_helpers.train_seg` | unchanged, minus the GPU-only assumptions |
| `EarlyStopping` | none — best-model selection on the server takes its place |
| `nnunet_infer.py` / `inference_func` | `task.evaluate_func` (sliding window, per-volume Dice) |
