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
# Local-sim/export values passed to job.py; override per invocation (`make run NUM_ROUNDS=2`),
# via the harness (`make -C fl-tutorials run-tutorial TUTORIAL=brain_mri_ldm_stage2_diffusion
# NUM_ROUNDS=2`), or in .env.app. Local only: in production the FL API reads GLOBAL_ROUNDS from
# config.json at submit time and overrides whatever the recipe baked in.
NUM_ROUNDS ?= 2
N_CLIENTS ?= 2

# --- Where debug images land (local runs only) ---
# Output dir for sample images, beside the datasets under the gitignored fl-tutorials/data/. Also half
# of the simulator check: images are written only with SAVE_DEBUG_SAMPLES true in config.json AND
# LOCAL_DEV true AND this set (plot_utils.samples_enabled). Never set on a trust, which also runs
# with LOCAL_DEV=false, so production writes nothing whatever config.json says.
DEBUG_SAMPLES_DIR ?= $(FL_TUTORIALS)/data/debug_samples/brain_mri_ldm_stage2_diffusion

# --- Frozen autoencoder checkpoint ---
# Must match config.json's SERVER_CHECKPOINT and job.py's _CHECKPOINT_NAME. extract_autoencoder.py
# writes autoencoder_config.yaml beside it: the architecture clients build and the weights'
# fingerprint the trainer checks. The two files are one artifact; prepare them together.
PROCESSED_CHECKPOINT ?= app_files/pretrained_autoencoder.pt
# Point this at a finished `brain_mri_ldm_stage1_autoencoder` tutorial run's checkpoint (the downloaded FL global model,
# or the simulator's FL_global_model.pt) to build PROCESSED_CHECKPOINT from it.
RAW_CHECKPOINT ?=
# The config.json that run was trained with. Defaults to the autoencoder tutorial's own, so set it
# whenever the run's uploaded config.json changed the network.
RAW_CONFIG ?=
# The published autoencoder, fetched (sha256-pinned in fetch_weights.py) when no RAW_CHECKPOINT is given.
PUBLISHED_AUTOENCODER := $(FL_TUTORIALS)/data/weights/brain_mri_autoencoder_v3.1-84a3ece4.safetensors

.PHONY: run export sim prepare-checkpoint clean help

# --- Tutorial-harness entrypoint ---
# The shared harness (fl-tutorials/nvflare/Makefile) auto-discovers any dir with a .env.app
# and invokes `make run`, which delegates to `sim` (the recipe/simulator path via job.py).
run: prepare-checkpoint sim ## Prepare the autoencoder, then run in the simulator (what run-tutorial runs)

# --- Autoencoder checkpoint preparation ---
# This job trains only the diffusion model. The autoencoder arrives frozen: the checkpoint is loaded on
# the FL server and broadcast in round 0, and every client builds the bare network from the YAML.
ifneq ($(RAW_CHECKPOINT),)
prepare-checkpoint: ## The frozen autoencoder in app_files/, from RAW_CHECKPOINT=<stage-1 model> or the published one
	$(UV_RUN) python process_tools/extract_autoencoder.py --src "$(RAW_CHECKPOINT)" \
		--dst "$(PROCESSED_CHECKPOINT)" $(if $(RAW_CONFIG),--autoencoder-config "$(RAW_CONFIG)")
else
# Without a run, the published autoencoder. A checkpoint already in app_files/ is kept.
prepare-checkpoint: $(PROCESSED_CHECKPOINT)

$(PROCESSED_CHECKPOINT): | $(PUBLISHED_AUTOENCODER)
	$(UV_RUN) python process_tools/extract_autoencoder.py --src "$(PUBLISHED_AUTOENCODER)" --dst "$@"

$(PUBLISHED_AUTOENCODER):
	$(MAKE) --no-print-directory -C $(FL_TUTORIALS)/datasets download-weights ARCH=brain_mri_autoencoder
endif

# --- Export job config (no GPU needed) ---
# Builds a complete FLARE job under ./fl_job/flip_fedavg/ including meta.json,
# app/config/, and app/custom/ (bundled flip/ package + staged app_files/).
# FLIP-specific values (project_id, query) are injected via environment variables.
# Deliberately does NOT depend on prepare-checkpoint: exporting is for reviewing the job wiring and
# works without the checkpoint (it is staged only if present).
export: ## Write the FLARE job to ./fl_job without running it (no GPU needed)
	$(UV_RUN) python job.py \
		--export \
		--export-dir ./fl_job \
		--n_clients $(N_CLIENTS) \
		--num_rounds $(NUM_ROUNDS)

# --- SimEnv local simulation (requires GPU + data + checkpoint) ---
# Runs the job under the FLARE simulator. Requires a GPU and the reference
# dataset (run `make -C fl-tutorials download-brain-mri-data` first).
# FLIP-specific values are read from FLIP_PROJECT_ID and FLIP_QUERY env vars.
# DEV_IMAGES_DIR/DEV_DATAFRAME are resolved to absolute paths so the simulator's client workers
# (which run from the workspace dir, not here) find the LOCAL_DEV dataset.
# A local run does NUM_ROUNDS rounds; GLOBAL_ROUNDS in config.json is what the platform runs.
sim: ## Run the job in the FLARE simulator (needs a GPU, the dataset and the checkpoint)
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
