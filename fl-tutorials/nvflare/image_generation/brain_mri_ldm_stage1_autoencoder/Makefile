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

APP_DIR := $(CURDIR)

# Run job.py in the flip-utils environment with the `nvflare` and `full` extras — the same package set the
# flare-fl-base FL image installs (`uv sync --extra nvflare --extra full`), so a local SimEnv run matches the deployed
# image. A bare `uv run` would resolve to the repo-root venv, which has no torch/nvflare/monai.
REPO_ROOT := $(abspath $(APP_DIR)/../../../..)
FLIP_UTILS := $(REPO_ROOT)/flip-utils
FL_TUTORIALS := $(REPO_ROOT)/fl-tutorials
# `diffusion` adds matplotlib for ../dev/plot_utils.py; no FL image has it.
UV_RUN := uv run --project $(FLIP_UTILS) --extra nvflare --extra full --group diffusion

# --- Load app-specific env ---
# Export only the names the file assigns: any other line's words would be exported as empty variables.
ifneq ("$(wildcard .env.app)","")
include ./.env.app
export $(shell sed -n 's/^[[:space:]]*\([A-Za-z_][A-Za-z0-9_]*\)=.*/\1/p' ./.env.app)
endif

# --- Local-run knobs ---
# Local-sim/export values passed to job.py; override per invocation (`make run NUM_ROUNDS=10`),
# via the harness (`make -C fl-tutorials run-tutorial TUTORIAL=brain_mri_ldm_stage1_autoencoder
# NUM_ROUNDS=10`), or in .env.app. Local only: in production the FL API reads GLOBAL_ROUNDS from
# config.json at submit time and overrides whatever the recipe baked in.
NUM_ROUNDS ?= 2
N_CLIENTS ?= 2

# --- Where debug images land (local runs only) ---
# Output dir for sample images, beside the datasets under the gitignored fl-tutorials/data/. Also half
# of the simulator check: images are written only with SAVE_DEBUG_SAMPLES true in config.json AND
# LOCAL_DEV true AND this set (plot_utils.samples_enabled). Never set on a trust, which also runs
# with LOCAL_DEV=false, so production writes nothing whatever config.json says.
DEBUG_SAMPLES_DIR ?= $(FL_TUTORIALS)/data/debug_samples/brain_mri_ldm_stage1_autoencoder

# --- Shipped weights (FLIP#1206) ---
# The perceptual loss's MedicalNet ResNet-50 backbone. FL apps never download at run time, so the
# tutorial ships it: the download is shared (`make -C fl-tutorials download-weights
# ARCH=medicalnet_resnet50`, sha256-pinned) and `weights` converts it into app_files/$(PERCEPTUAL_CHECKPOINT),
# keyed for the model's `perceptual` submodule. config.json names that file SERVER_CHECKPOINT: it is
# uploaded with the code but stays on the FL server, which loads it into the round-0 global model
# (185 MB in the job bundle fails FLARE's deploy). Gitignored. The names must be MEDICALNET_CHECKPOINT
# and PERCEPTUAL_CHECKPOINT in app_files/medicalnet_perceptual.py.
# This tutorial owns it because this is where the perceptual loss is: the diffusion tutorials
# score in latent/noise space and construct no PerceptualLoss at all.
HUB_CHECKPOINT := medicalnet_resnet50_23datasets-ff48a622.pth
SHARED_CHECKPOINT := $(FL_TUTORIALS)/data/weights/$(HUB_CHECKPOINT)
PERCEPTUAL_CHECKPOINT := medicalnet_perceptual.pt

.PHONY: run export sim clean weights help

weights: app_files/$(PERCEPTUAL_CHECKPOINT) ## Convert the MedicalNet backbone into app_files/; downloads it if missing

app_files/$(PERCEPTUAL_CHECKPOINT): | $(SHARED_CHECKPOINT)
	$(UV_RUN) python process_tools/convert_medicalnet.py --src "$(SHARED_CHECKPOINT)" --dst "$@"

$(SHARED_CHECKPOINT):
	$(MAKE) --no-print-directory -C $(FL_TUTORIALS)/datasets download-weights ARCH=medicalnet_resnet50

# --- Tutorial-harness entrypoint ---
# The shared harness (fl-tutorials/nvflare/Makefile) auto-discovers any dir with a .env.app
# and invokes `make run`, which delegates to `sim` (the recipe/simulator path via job.py).
run: sim ## Run the tutorial in the simulator: what make -C fl-tutorials run-tutorial runs

# --- Export job config (no GPU needed) ---
# Builds a complete FLARE job under ./fl_job/flip_fedavg/ including meta.json,
# app/config/, and app/custom/ (bundled flip/ package + staged app_files/).
# FLIP-specific values (project_id, query) are injected via environment variables. Both bundling
# paths (this and sim) need the shipped backbone in app_files/ first — hence `weights`.
export: weights ## Write the FLARE job to ./fl_job without running it (no GPU needed)
	$(UV_RUN) python job.py \
		--export \
		--export-dir ./fl_job \
		--n_clients $(N_CLIENTS) \
		--num_rounds $(NUM_ROUNDS)

# --- SimEnv local simulation (requires GPU + data) ---
# Runs the job under the FLARE simulator. Requires a GPU and the reference
# dataset (run `make -C fl-tutorials download-brain-mri-data` first).
# FLIP-specific values are read from FLIP_PROJECT_ID and FLIP_QUERY env vars.
# DEV_IMAGES_DIR/DEV_DATAFRAME are resolved to absolute paths so the simulator's client workers
# (which run from the workspace dir, not here) find the LOCAL_DEV dataset.
sim: weights ## Run the job in the FLARE simulator (needs a GPU and the tutorial's dataset)
	@echo "Running tutorial with: n_clients=$(N_CLIENTS), num_rounds=$(NUM_ROUNDS)"
	DEV_IMAGES_DIR="$(abspath $(DEV_IMAGES_DIR))" \
	DEV_DATAFRAME="$(abspath $(DEV_DATAFRAME))" \
	DEBUG_SAMPLES_DIR="$(abspath $(DEBUG_SAMPLES_DIR))" \
	$(UV_RUN) python job.py \
		--n_clients $(N_CLIENTS) \
		--num_rounds $(NUM_ROUNDS)

clean: ## Remove ./fl_job
	rm -rf ./fl_job

help: ## List this tutorial's targets
	@grep -hE '^[a-zA-Z0-9_-]+:.*## ' $(firstword $(MAKEFILE_LIST)) | awk 'BEGIN {FS = ":.*## "}; {printf "  make %-24s %s\n", $$1, $$2}'
