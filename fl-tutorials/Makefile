# Copyright (c) 2026 Guy's and St Thomas' NHS Foundation Trust & King's College London
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#     http://www.apache.org/licenses/LICENSE-2.0
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

# Backend-aware entrypoint for the FL tutorial runners. The runner + harness live per-backend
# under fl-tutorials/<backend>/ (fl-tutorials/nvflare/ and fl-tutorials/flower/); the shared
# dataset tooling lives in fl-tutorials/datasets/ (outputs in the gitignored fl-tutorials/data/,
# one download serving both backends). This thin Makefile forwards each target to the right
# sub-make so the documented entrypoint
#   make -C fl-tutorials <target> [TUTORIAL=... NUM_CASES=...]
# keeps working and selects the backend via FL_BACKEND (default nvflare). Command-line
# variables are forwarded to the sub-make automatically.
FL_BACKEND ?= nvflare

TUTORIAL_TARGETS := list-tutorials run-tutorial run-all-tutorials sim-tutorial
# Dataset targets are backend-agnostic: one download per dataset under the shared data root,
# read by both harnesses (single copy in datasets/), so FL_BACKEND plays no part in them.
DATASET_TARGETS := download-xray-data download-weights \
	download-spleen-data download-spleen-checkpoint download-spleen-msd-data \
	download-synthea-data convert-adni-cohort upload-spleen-labels download-arkplus-finetuning-data \
	download-arkplus-eval-data \
	fetch-spleen-metadata-table download-spleen-msd-raw convert-spleen-to-dicom \
	create-spleen-metadata-table build-spleen-omop-tables verify-spleen-omop-tables \
	reproduce-spleen-omop build-spleen-canonical verify-spleen-dicom seed-spleen \
	fetch-cxr-metadata-table build-cxr-omop-tables verify-cxr-omop-tables reproduce-cxr-omop \
	download-brain-mri-msd-raw download-brain-mri-data convert-brain-mri-to-dicom \
	create-brain-mri-metadata-table fetch-brain-mri-metadata-table build-brain-mri-omop-tables \
	verify-brain-mri-omop-tables reproduce-brain-mri-omop build-brain-mri-canonical \
	verify-brain-mri-dicom seed-brain-mri \
	download-prostate-data convert-prostate-to-dicom convert-prostate-to-nifti partition-prostate-data \
	prepare-prostate-local-data upload-prostate-labels \
	create-prostate-metadata-table fetch-prostate-metadata-table build-prostate-omop-tables \
	verify-prostate-omop-tables reproduce-prostate-omop build-prostate-canonical package-prostate-dicom \
	create-arkplus-metadata-table fetch-arkplus-metadata-table build-arkplus-omop-tables \
	verify-arkplus-omop-tables reproduce-arkplus-omop build-arkplus-canonical prepare-arkplus-dicom \
	package-arkplus-dicom seed-arkplus

.PHONY: $(TUTORIAL_TARGETS) $(DATASET_TARGETS)
$(TUTORIAL_TARGETS):
	@$(MAKE) --no-print-directory -C $(FL_BACKEND) $@

$(DATASET_TARGETS):
	@$(MAKE) --no-print-directory -C datasets $@

# ---------------------------------------------------------------------------
# What a researcher types (help) and what a trust-data maintainer types (help-data). Every name in
# TUTORIAL_TARGETS and DATASET_TARGETS appears in one of the two: tests/test_fl_tutorials_make_targets.py
# fails on one that does not, so a new dataset target is described where its users will look.
.PHONY: help help-data
help:
	@echo "FLIP tutorials in the simulator, on this machine (from the repo root; no FLIP stack needed)"
	@echo "FL_BACKEND=nvflare by default, or FL_BACKEND=flower."
	@echo ""
	@echo "Run a tutorial (download its dataset first; the imaging ones need a GPU, the tabular ones run on a CPU):"
	@echo "  make -C fl-tutorials list-tutorials [FL_BACKEND=flower]          the tutorials of one backend"
	@echo "  make -C fl-tutorials run-tutorial TUTORIAL=<name> [FL_BACKEND=]  run one (sim-tutorial: the same)"
	@echo "  make -C fl-tutorials run-all-tutorials [FL_BACKEND=]             run every one; stops at a failure"
	@echo ""
	@echo "Download a dataset (make -C fl-tutorials <verb>; once, into fl-tutorials/data/, for both backends):"
	@echo "  download-xray-data                        300 chest X-rays: xray_classification;"
	@echo "                                            xray_diffusion with DATASET=mini"
	@echo "  download-spleen-data [NUM_CASES=10]       spleen CT (1-41 cases) and the evaluation"
	@echo "                                            checkpoint: the spleen tutorials"
	@echo "  download-spleen-checkpoint                the evaluation checkpoint alone"
	@echo "  download-synthea-data                     synthetic health records: ehr_risk_prediction"
	@echo "  download-brain-mri-data [NUM_CASES=10]    brain MRI (a 7.6 GB download, once):"
	@echo "                                            both brain_mri_ldm tutorials"
	@echo "  download-arkplus-finetuning-data          chest X-rays, about 6.3 GB:"
	@echo "                                            arkplus_fine_tuning and xray_diffusion"
	@echo "  download-arkplus-eval-data                hold-out chest X-rays, about 1.6 GB:"
	@echo "                                            both arkplus evaluation tutorials"
	@echo "  prepare-prostate-local-data [NUM_CASES=10] PI-CAI prostate MRI, fold 0 (NUM_CASES= for all, ~5 GB):"
	@echo "                                            3d_prostate_segmentation (Flower)"
	@echo "  convert-adni-cohort ADNI_DIR=<dir>        the cohort from your own ADNI download:"
	@echo "                                            biomarker_causal_discovery"
	@echo "  download-weights ARCH=<name>              a pretrained network a tutorial ships:"
	@echo "                                            ARCH=medicalnet_resnet50 (for brain_mri_ldm_stage1_autoencoder)"
	@echo ""
	@echo "Label a real FLIP project's scans on every trust's XNAT (data enrichment):"
	@echo "  upload-spleen-labels FLIP_PROJECT_ID=<uuid> [XNAT_URLS=\"<url> ...\"] [DRY_RUN=1]"
	@echo "  upload-prostate-labels FLIP_PROJECT_ID=<uuid> [XNAT_URLS=\"<url> ...\"] [DRY_RUN=1]"
	@echo ""
	@echo "In one NVFLARE tutorial's folder, fl-tutorials/nvflare/<category>/<name> (make help there lists all):"
	@echo "  make run      what run-tutorial runs: the tutorial in the simulator"
	@echo "  make export   write the FLARE job to ./fl_job without running it (no GPU; some fetch a checkpoint)"
	@echo "  make clean    remove ./fl_job"
	@echo ""
	@echo "Check a change (CPU only, no data):"
	@echo "  make -C fl-tutorials test             ruff, then both pytest suites (unit_test: the same)"
	@echo "  make -C fl-tutorials lint | pytest | pytest-datasets   one part of test"
	@echo "  make -C fl-tutorials format           reformat the tutorial sources; then copy fl-apps/flower/'s"
	@echo "                                        templates back over their tutorial copies (check_tutorial_sync.sh)"
	@echo ""
	@echo "Publishing trust data (maintainers): make -C fl-tutorials help-data"

help-data:
	@echo "Trust-data publishing (make -C fl-tutorials <verb>): each project's OMOP tables and DICOM set, as"
	@echo "published to londonaicentre/trust-data at the version trust/.data_version pins."
	@echo ""
	@echo "Check the published tables still come out of the converters (no image download). reproduce-<d>-omop"
	@echo "runs fetch-<d>-metadata-table, build-<d>-omop-tables, verify-<d>-omop-tables in turn; each runs alone too:"
	@echo "  reproduce-spleen-omop       fetch-spleen-metadata-table       build-spleen-omop-tables"
	@echo "                                                                verify-spleen-omop-tables"
	@echo "  reproduce-cxr-omop          fetch-cxr-metadata-table          build-cxr-omop-tables"
	@echo "                                                                verify-cxr-omop-tables"
	@echo "  reproduce-brain-mri-omop    fetch-brain-mri-metadata-table    build-brain-mri-omop-tables"
	@echo "                                                                verify-brain-mri-omop-tables"
	@echo "  reproduce-prostate-omop     fetch-prostate-metadata-table     build-prostate-omop-tables"
	@echo "                                                                verify-prostate-omop-tables"
	@echo "  reproduce-arkplus-omop      fetch-arkplus-metadata-table      build-arkplus-omop-tables"
	@echo "                                                                verify-arkplus-omop-tables"
	@echo ""
	@echo "Regenerate a project from its source images, step by step:"
	@echo "  spleen     download-spleen-msd-raw, convert-spleen-to-dicom, create-spleen-metadata-table,"
	@echo "             build-spleen-omop-tables, build-spleen-canonical, verify-spleen-dicom"
	@echo "  brain MRI  download-brain-mri-msd-raw, convert-brain-mri-to-dicom, create-brain-mri-metadata-table,"
	@echo "             build-brain-mri-omop-tables, build-brain-mri-canonical, verify-brain-mri-dicom"
	@echo "  prostate   download-prostate-data [FOLDS=\"0 1\"], convert-prostate-to-dicom,"
	@echo "             create-prostate-metadata-table, build-prostate-omop-tables, build-prostate-canonical,"
	@echo "             package-prostate-dicom"
	@echo "  Ark+       download-arkplus-finetuning-data and download-arkplus-eval-data,"
	@echo "             create-arkplus-metadata-table, build-arkplus-omop-tables, build-arkplus-canonical,"
	@echo "             prepare-arkplus-dicom, package-arkplus-dicom"
	@echo "  cxr        none: its images come from a private generator, so reproduce-cxr-omop is the whole chain"
	@echo "  then       make -C trust publish-trust-data VERSION=<YYYYMMDD> OMOP_CSV=<dir> DICOM=<tarball>"
	@echo "  The *-msd-raw downloads are the raw archives the DICOM conversion reads; the tutorials read the"
	@echo "  download-spleen-data / download-brain-mri-data layout instead."
	@echo ""
	@echo "Seed a running dev trust from the local tree, before a version is tagged (KIT=<CODE> [DRY_RUN=1] [CLEAR=1]):"
	@echo "  seed-spleen | seed-brain-mri | seed-arkplus"
	@echo ""
	@echo "Other steps:"
	@echo "  download-spleen-msd-data      the spleen CT alone (download-spleen-data without the checkpoint)"
	@echo "  convert-prostate-to-nifti     DICOM to NIfTI with the platform's dcm2niix image (needs Docker)"
	@echo "  partition-prostate-data       the NIfTI scans split by centre, for 3d_prostate_segmentation's make plan"

# ---------------------------------------------------------------------------
# Lint / autoformat the tutorial sources. Runs ruff over the whole tree; ruff
# auto-excludes the per-tutorial .venv/ trees and resolves config per-file
# (FLARE tutorials inherit the repo-root rule set, Flower tutorials use their
# own pyproject [tool.ruff]). Uses uvx so no synced venv is required.
#
# NOTE: `format` reformats every tutorial, including the Flower server_app.py /
# strategy.py / evaluation pyproject.toml files that scripts/check_tutorial_sync.sh
# requires to stay byte-identical to their fl-apps/flower/ templates. If `format`
# touches one, re-sync by copying the fl-apps/flower/ template over the tutorial
# file (see scripts/check_tutorial_sync.sh).
RUFF ?= uvx ruff@0.14.7

.PHONY: lint format
lint:
	$(RUFF) check .

format:
	$(RUFF) format .
	$(RUFF) check --fix .

# ---------------------------------------------------------------------------
# CPU-only pytest over fl-tutorials/tests/, split across two environments because the two
# halves of that tree need different dependencies.
#
# Tutorial-app tests (everything under tests/ except tests/datasets/) run in flip-utils'
# environment (`flip-utils[nvflare,flower,full]`: both FL backends, monai, pydicom, torch) rather
# than in a per-tutorial venv. It is a superset of either FL image, each of which installs only its
# own backend, so it does not catch an app importing the other backend (flip-utils'
# tests/unit/test_backend_extras.py checks that for flip itself) —
# arkplus_fine_tuning/pyproject.toml does not even declare monai, so that env cannot import its
# own data_utils.py. See tests/README.md.
PYTEST ?= uv run --project ../flip-utils --extra nvflare --extra flower --extra full --group dev --group diffusion pytest

# Dataset-tooling tests (tests/datasets/) exercise datasets/**, which is workstation tooling,
# not FL-runtime code — flip-utils has no use for pandera/sqlglot — so each dataset's tests run
# against that dataset's own uv project, which declares what it needs. See tests/README.md.
#
# The per-project split is what checks each dataset's pyproject declares what its code actually
# imports: a dataset's converter tests import the converter, which imports the shared contract, so
# an undeclared transitive dependency fails that dataset's own run. Verified by deleting `requests`
# from datasets/cxr/pyproject.toml against a clean venv -- all 13 cxr tests error.
#
# tests/datasets/utils/ is the shared contract and runs ONCE, in the first listed project's
# environment. Any dataset environment can host it; re-running it per project would just repeat the
# same assertions, and is not what catches the dependency drift above.
DATASET_TEST_PROJECTS ?= spleen cxr synthea brain_mri prostate ad_biomarkers arkplus
DATASET_UTILS_PROJECT ?= $(firstword $(DATASET_TEST_PROJECTS))

.PHONY: pytest pytest-datasets test unit_test
pytest:
	$(PYTEST) tests --ignore=tests/datasets

pytest-datasets:
	@echo "==> tests/datasets/utils (env: datasets/$(DATASET_UTILS_PROJECT))"
	@uv run --project datasets/$(DATASET_UTILS_PROJECT) --group dev pytest tests/datasets/utils
	@for project in $(DATASET_TEST_PROJECTS); do \
		echo "==> tests/datasets/$$project (env: datasets/$$project)"; \
		uv run --project datasets/$$project --group dev pytest tests/datasets/$$project || exit 1; \
	done

test: lint pytest pytest-datasets

unit_test: test
