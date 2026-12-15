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

# Prostate MRI dataset (PI-CAI)

Downloads the [PI-CAI](https://pi-cai.grand-challenge.org/) bpMRI dataset
([Zenodo record 6624726](https://zenodo.org/records/6624726)) and its
whole-gland + zonal (PZ/TZ) segmentation labels
([picai_labels](https://github.com/DIAGNijmegen/picai_labels)), converts the `.mha` scans to
DICOM (so they can be pulled into a trust's PACS the same way any other study would be) and to
NIfTI, and partitions the converted data by acquiring center for the `3d_prostate_segmentation`
tutorial (Flower). Download + preprocessing only — the `PicaiDataset` class that reads this
partitioned data lives with the tutorial itself, at
[`../../flower/image_segmentation/3d_prostate_segmentation/app/dataset.py`](../../flower/image_segmentation/3d_prostate_segmentation/app/dataset.py),
as does the nnU-Net planning step described [below](#nnu-net-plans).

This directory is its own uv project (`pyproject.toml`: SimpleITK, tqdm; `uv.lock` is gitignored), following the same pattern as [`../spleen/`](../spleen/).

## Folder structure

```text
prostate
├── pyproject.toml          # This directory's uv project (SimpleITK, tqdm)
├── download_data.py        # Downloads PI-CAI images + whole-gland/zonal labels + clinical marksheet
├── prepare_prostate_local_data.py  # .mha download -> XNAT-shaped tree + dataframe.csv for the simulator
├── convert_mha_to_dicom.py # Converts .mha scans to a DICOM series per study
├── convert_dicom_to_nifti.py # Converts the DICOM series to .nii.gz with the platform's pinned dcm2niix
├── partition_by_center.py  # Splits nifti/labels by acquiring center (RUMC/PCNN/ZGT)
├── synthetic_identity.py   # Deterministic synthetic patient identity for the DICOM writer
├── create_prostate_metadata_table.py  # DICOM tree -> source/dicom_metadata.csv (+ marksheet); decides source_trust
├── omop_convert_prostate.py           # source/ -> the prostate_project OMOP tables (the seed pipeline's input)
├── upload_prostate_labels_to_xnat.py  # Data enrichment: both masks into every trust's XNAT
├── prepare_prostate_local_data.py     # The simulator layout (what the tutorial reads under LOCAL_DEV)
├── synthetic_identity.py              # A synthetic patient identity per PI-CAI study, stable across runs
├── pyproject.toml
└── README.md
```

## Invoking

Via the fl-tutorials root Makefile (see [`../README.md`](../README.md)):

```bash
make -C fl-tutorials download-prostate-data          # FOLDS="0 1 2 3 4" by default, ~5GB/fold
make -C fl-tutorials convert-prostate-to-dicom
make -C fl-tutorials convert-prostate-to-nifti
make -C fl-tutorials partition-prostate-data
make -C fl-tutorials prepare-prostate-local-data NUM_CASES=12   # the simulator layout, from the .mha download
```

`FOLDS` narrows the download for a tutorial-sized cohort, e.g. `FOLDS="0"`. Data lands under `fl-tutorials/data/prostate/`:

- `images/`: one `<patient_id>/<patient_id>_<study_id>_<modality>.mha` per scan, modalities `t2w`/`adc`/`hbv`.
- `labels/`: `<patient_id>_<study_id>.nii.gz` whole-gland masks, AI-generated ([Guerbet23](https://github.com/DIAGNijmegen/picai_labels/tree/ce4a4723d7c46d882a6cbaacb40ed6c4be86282f/anatomical_delineations/whole_gland/AI/Guerbet23), by Debs, Routier et al., 2022, [method](https://rumc-gcorg-p-public.s3.amazonaws.com/evaluation-supplementary/642/aa305b9a-be03-40bf-84e0-a7b51e2e408d/PICAI_abstract_2022.pdf)).
- `zonal_labels/`: `<patient_id>_<study_id>.nii.gz` peripheral/transition zone masks (`1`=PZ, `2`=TZ), AI-generated ([Yuan23](https://github.com/DIAGNijmegen/picai_labels/tree/ce4a4723d7c46d882a6cbaacb40ed6c4be86282f/anatomical_delineations/zonal_pz_tz/AI/Yuan23), by Yuan et al., 2022, [method](https://rumc-gcorg-p-public.s3.amazonaws.com/evaluation-supplementary/642/56ee09f3-ef48-435f-b6dd-42f2a3f83d40/PI-CAI_arXiv_Yuan_Yuan.pdf)). picai_labels has no human-expert zonal delineations for this cohort.
- `clinical_information/marksheet.csv`: per-study clinical fields (PSA, PI-RADS, ISUP, csPCa) plus the acquiring `center`: `RUMC`, `PCNN`, or `ZGT`.

Labels and marksheet all come from the same `picai_labels` archive, so one download covers all three. The archive is pinned to commit `ce4a4723d7c46d882a6cbaacb40ed6c4be86282f` (main on 2026-07-13, `PICAI_LABELS_SHA` in `download_data.py`) so everyone gets the same labels. This matters: picai_labels has several AI label sets for each structure, and a different set gives different Dice scores.

Re-running and resuming the download:

- Folds, labels, zonal labels and clinical info already downloaded are skipped. Each is marked by a `.done` file dropped in `images/`, `labels/`, `zonal_labels/` or `clinical_information/` after a successful extract.
- Folds are fetched three at a time (`DOWNLOAD_WORKERS=N` to change it). Zenodo caps each connection at 5–8 MB/s, so parallel connections add up.
- An interrupted fold resumes from its `.part` file rather than restarting.
- A connection that goes quiet for two minutes is abandoned and retried.
- A zip is only accepted once its size matches what Zenodo announced.

## How the conversion works

`convert_mha_to_dicom.py` is adapted from [picai_prep](https://github.com/DIAGNijmegen/picai_prep),
which converts DICOM to `.mha` via SimpleITK; it runs that conversion in reverse, writing one
`.dcm` file per slice with correct `PatientID`, `StudyInstanceUID`, `SeriesInstanceUID`,
`ImagePositionPatient`, `ImageOrientationPatient`, `PixelSpacing`, and `SliceThickness` tags so
the series reconstructs correctly in a PACS viewer. It runs one worker process per CPU by default.

What PI-CAI anonymised away is **synthesised**, as the spleen and cxr sets do: a `PatientName`, a
`PatientBirthDate` on which the patient was exactly the recorded `PatientAge` on the study date, a
`ReferringPhysicianName`, and a `StudyDescription` matching the LOINC procedure the OMOP export records
(`synthetic_identity.py`). A study without those tags is not what a hospital PACS hands over, and the
trusts' imaging-api does not import one. Unlike spleen's generators every value is a pure function of
the PI-CAI ids — the same name, birthday and referrer on every run, on any machine — so the published
DICOM set stays reproducible, as its UIDs already were. PI-CAI's own `PatientID`, `AccessionNumber`,
sex, age and acquisition metadata are untouched. The synthesised values belong to no real person and are
not in the open dataset; the OMOP `person` table carries the same synthetic birth date (below).

`convert_dicom_to_nifti.py` then produces the simulator's
`<patient_id>/<patient_id>_<study_id>_<modality>.nii.gz` **from those DICOM series**, not from the
`.mha` files — with the platform's own pinned dcm2niix image, read from the same
`trust/xnat/xnat/config/dcm2niix_command.json` the trusts' XNAT registers, so there is no second
pin to drift. Two things follow. The scanner metadata below is written exactly once (into the
DICOM) and read back by dcm2niix into a BIDS `<patient>_<study>_<modality>.json` sidecar, instead
of two parallel converters each carrying a copy of the tag list. And what the simulator trains on
is byte-for-byte what an fl-client receives after image pull — the same dcm2niix, the same flags
(`-z y`; the sidecar's `-b y -ba n` adds a file, not bytes) — including its orientation handling,
which a direct SimpleITK conversion does not reproduce. It needs Docker, runs one container per
series (8 in parallel by default), and skips series whose output already exists.

That orientation handling is a real difference, not a detail. dcm2niix stores every volume with the
DICOM row axis reversed (its `isFlipY` default, which the XNAT registration does not override) and
corrects the affine to match, so its voxel array is the `picai_labels` array mirrored along one axis
while both files describe the same physical volume. Pairing image and label by array index therefore
lands the mask flipped against the image (whole-gland Dice 0.52 against its true position on
`10000_1000000`). A direct SimpleITK conversion from the `.mha` would hide this, because SimpleITK writes in the
labels' order. `PicaiDataset` in the tutorial loads the image and both masks through MONAI's
`LoadImaged` + `Orientationd` and resamples the masks onto the image grid by affine, which makes the
platform's files and the simulator's interchangeable —
[`../../tests/test_prostate_dataset_orientation.py`](../../tests/test_prostate_dataset_orientation.py)
pins both storage orders.

The DICOM writer carries through the acquisition metadata PI-CAI leaves in the `.mha` headers —
`Manufacturer`, `ManufacturersModelName`, the real acquisition date, `PatientSex`, `PatientAge` and
`PatientIdentityRemoved`. This is the dataset's **only** per-study record of which scanner acquired a
scan (`marksheet.csv` has no scanner columns), so it is worth keeping: it is what lets you partition
finer than the three `center` values, and without it every converted study is stamped with the date it
happened to be converted. NIfTI has nowhere to put them, which is what the sidecar is for.

`convert_mha_to_dicom.py` additionally writes the acquiring `center` into `ClinicalTrialSiteID`
(0012,0030), read from `clinical_information/marksheet.csv` via `--marksheet`. The center is the one
piece of provenance PI-CAI keeps in the marksheet rather than the `.mha` headers, and it is what a
per-site partition keys on — putting it in the DICOM means the contributing center travels with the
study into PACS and XNAT, so downstream steps read it off the image instead of re-joining the
marksheet. A missing marksheet leaves the tag unset and logs a warning rather than failing the
conversion.

**Not `InstitutionName` (0008,0080).** That tag is defined as the institution where the equipment
producing the images is located, and `center` is a contributing cohort rather than a hospital: per
the challenge's [dataset documentation](https://pi-cai.grand-challenge.org/DATA/), the 1500 public
cases come from **11 sites** across these three centers. PCNN is a regional network (Prostaat Centrum
Noord-Nederland) whose studies here span six scanner models and both vendors, and ZGT is a hospital
group. Only RUMC is a single institution, so `InstitutionName` would be a false claim for two values
out of three. `ClinicalTrialSiteID` belongs to the 0012 research/de-identification group the `.mha` headers
already use (`0012|0062`, Patient Identity Removed) and carries the right meaning: the site that
contributed the case. The values are short codes (`RUMC`, `PCNN`, `ZGT`) used as a partition key, so
the ID form fits better than `ClinicalTrialSiteName` (0012,0031).

## Partitioning by center

`partition_by_center.py` splits the converted NIfTI scans and whole-gland + zonal labels into
one folder per acquiring center, using the `center` column of
`clinical_information/marksheet.csv`:

```shell
sites/<RUMC|PCNN|ZGT>/
├── manifest.csv    # patient_id, study_id for this center
├── nifti/          # symlinks into ../../nifti
├── labels/         # symlinks into ../../labels (whole-gland)
└── zonal_labels/   # symlinks into ../../zonal_labels (PZ/TZ)
```

Each site folder is symlinked back to the shared `nifti/`/`labels/`/`zonal_labels/` files
rather than copied. A study is skipped (and counted) if its scans or either label aren't
present locally yet, e.g. a partial download via `FOLDS`. The site folders are only used by
`make plan` and by the standalone reference trainer (`nnunet_train.py` / `nnunet_infer.py`, via
`PicaiDataset` in
[`../../flower/image_segmentation/3d_prostate_segmentation/app/dataset.py`](../../flower/image_segmentation/3d_prostate_segmentation/app/dataset.py)).
The Flower app doesn't use them, in the simulator or on the platform.

## The `prostate_project` seed dataset (platform path)

The simulator reads `data/prostate/images/` and `dataframe.csv`, which `prepare-prostate-local-data` writes in the same layout as an XNAT export.

The **platform** gets the same studies from each trust's OMOP database and PACS. The seed pipeline (`make -C trust seed`, FLIP#1100) loads them from the public `londonaicentre/trust-data` dataset. The scripts here produce `prostate_project`'s share of that dataset. From a fold download, the chain is:

```bash
make -C fl-tutorials download-prostate-data FOLDS="0"        # 300 studies, 5 GB
make -C fl-tutorials convert-prostate-to-dicom               # t2w/adc/hbv only (PROSTATE_MODALITIES)
make -C fl-tutorials create-prostate-metadata-table          # data/prostate/source/{dicom_metadata,marksheet}.csv
make -C fl-tutorials build-prostate-omop-tables              # data/prostate/omop/{prostate_project,trust_1,trust_2,trust_3}/
make -C fl-tutorials build-prostate-canonical                # data/prostate/canonical/prostate_project/ (+ source/)
make -C fl-tutorials package-prostate-dicom                  # verified both ways -> dist/dicom/prostate_project.tar.gz
make -C trust publish-trust-data VERSION=<tag> OMOP_CSV=... DICOM=... CARD=...   # one commit + one tag
```

**`source_trust` is one contributing center per trust**, decided in `create_prostate_metadata_table.py` from the `ClinicalTrialSiteID` the DICOM carries. A federation is one institution per site, so centers are never merged:

| Center | `source_trust` | Fold 0 studies | Notes |
|--------|----------------|----------------|-------|
| ZGT | 1 | 76 | all-Siemens |
| PCNN | 2 | 69 | mostly Philips |
| RUMC | 3 | 155 | not loaded by a two-trust stack; its rows and DICOMs wait for a third trust |

The two dev trusts get the two centers closest in size, so the vendor shift between them comes for free. Every series of a study and every study of a patient lands on one trust, and an unknown center is an error, never a silent extra trust.

**What goes into OMOP** (`omop_convert_prostate.py`, on the shared contract in
[`../utils/`](../utils/)): one `person` per patient (male; born on the synthetic `PatientBirthDate` its
DICOM carries, from the same StudyDate and PatientAge, so OMOP and PACS agree; PI-CAI itself records
only the age at the MRI), one `visit_occurrence` and `procedure_occurrence` (LOINC *MR Prostate WO
contrast*) per study, one `image_occurrence` **per series** (three per study, sharing the study's
accession `<patient>_<study>`), the DICOM-attribute `image_feature`/`measurement` rows spleen
publishes too, and the marksheet as rows a cohort query can select on — PSA, PSA density and
prostate volume as `measurement`; ISUP grade group, clinically significant cancer (yes/no) and
the highest lesion PI-RADS as `observation`
(`../../flower/image_segmentation/3d_prostate_segmentation/query.sql` joins them). `person_id` is PI-CAI's numeric
`patient_id`, clear of every other cohort's ids; surrogate keys use `prostate_project`'s reserved
3,000,000 block. The masks are **not** in OMOP — a segmentation has nowhere to live in a cohort
query — which is what the uploader below is for.

**The published set is fold 0 only** (300 of PI-CAI's 1,500 studies: ZGT 76, PCNN 69, RUMC 155),
deliberately, for the size of the dev seed and the XNAT pull. The chain does not care which folds it
is given: `FOLDS="0 1 2 3 4"` (25 GB download, ~13 GB DICOM set, 350 / 350 / 800 studies) followed
by the same steps and a `publish-trust-data` under a new tag would replace `prostate_project` with
the full cohort in place. The full cohort has deliberately not been published.

The reproducible path, as for spleen and cxr, needs neither the download nor the conversion:
`make -C fl-tutorials reproduce-prostate-omop` fetches the two published `source/` tables at the
pinned data-version tag, rebuilds the OMOP tables and diffs them against the published ones
(`verify-prostate-omop-tables`, the shared gate). The run that backed tag `20261214` passed on all
seven tables; its output is in the pull request that published the tag, not in a committed log.

**Seeding.** `prostate_project` is published from data-version tag `20260902` on (`20260903` re-cut the DICOM with the synthetic identities, the tables unchanged; `20261214` gave each `person` that synthetic birth date and copied every float exactly, FLIP#2575). Every later pin in `trust/.data_version` therefore carries it, and `make -C trust seed-trusts PROJECTS="prostate_project"` loads each dev trust's slice (OMOP rows and DICOMs alike, by `source_trust`) with no override.

**Enrichment.** A project's cohort query then pulls the studies into XNAT, and the labels follow as data enrichment. `upload_prostate_labels_to_xnat.py` puts the whole-gland mask (`label_<image>.nii.gz`) and the zonal mask (`zonal_<image>.nii.gz`) into every scan's NIFTI resource. The mapping is the identity, since the DICOM accession *is* the `picai_labels` file stem.

**End-to-end check.** `make -C flip-api e2e_smoke_prostate` drives cohort → approval → pull → enrichment against a running stack, then trains the Flower app on the T2W series (`FL_BACKEND=flower`; `EXTRA_ARGS="--stop-after-enrichment"` to check the data path alone).

## nnU-Net plans

Training is configured by a pair of JSON files: a **dataset fingerprint** (per-case voxel
spacing, shape after cropping to the non-zero region, and foreground intensity statistics) and
an **experiment plan** derived from it (target spacing, patch and batch size, normalization
scheme, and the U-Net topology). Both come out of
[`calculate_dataset_fingerprint_segmentation.py`](../../flower/image_segmentation/3d_prostate_segmentation/calculate_dataset_fingerprint_segmentation.py),
which lives with the tutorial because it reads the partitioned data through `PicaiDataset`. The
tutorial's `make plan` runs it pooled over every site and copies the plan into
`app/nnUNetPlans_segmentation.json`, the file the federated app builds its network from.

The [tutorial's README](../../flower/image_segmentation/3d_prostate_segmentation/README.md#nnu-net-plans) explains why the plan must be pooled, gives the measured per-center figures, and shows how to generate a plan without Docker.

```bash
cd fl-tutorials/flower/image_segmentation/3d_prostate_segmentation
uv sync --group planning
make plan                                                 # pooled over sites/{ZGT,PCNN,RUMC}
make plan PLAN_SITES=../../../data/prostate/sites/RUMC    # one site, for comparison
```
