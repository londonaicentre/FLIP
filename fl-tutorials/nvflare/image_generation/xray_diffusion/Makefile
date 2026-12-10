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
# via the harness (`make -C fl-tutorials run-tutorial TUTORIAL=xray_diffusion
# NUM_ROUNDS=10`), or in .env.app. Local only: in production the FL API reads GLOBAL_ROUNDS from
# config.json at submit time and overrides whatever the recipe baked in.
NUM_ROUNDS ?= 2
N_CLIENTS ?= 2

# --- Where debug images land (local runs only) ---
# Output dir for sample images, beside the datasets under the gitignored fl-tutorials/data/. Also half
# of the simulator check: images are written only with SAVE_DEBUG_SAMPLES true in config.json AND
# LOCAL_DEV true AND this set (plot_utils.samples_enabled). Never set on a trust, which also runs
# with LOCAL_DEV=false, so production writes nothing whatever config.json says.
DEBUG_SAMPLES_DIR ?= $(FL_TUTORIALS)/data/debug_samples/xray_diffusion

# --- Which dataset a local run trains on ---
# arkplus (default): the Ark+ training splits, ~1.9k X-rays per site, each site on its own folder.
# mini: xrays_mini_300, halved between the sites. For testing code only; too small to train on.
DATASET ?= arkplus
ifeq ($(DATASET),mini)
override SITE1_IMAGES_DIR :=
override SITE1_DATAFRAME :=
override SITE2_IMAGES_DIR :=
override SITE2_DATAFRAME :=
else ifneq ($(DATASET),arkplus)
$(error DATASET must be arkplus or mini, got '$(DATASET)')
endif
site_path = $(if $(1),$(abspath $(1)))

.PHONY: run export sim clean help

# --- Tutorial-harness entrypoint ---
# The shared harness (fl-tutorials/nvflare/Makefile) auto-discovers any dir with a .env.app
# and invokes `make run`, which delegates to `sim` (the recipe/simulator path via job.py).
run: sim ## Run the tutorial in the simulator: what make -C fl-tutorials run-tutorial runs

# --- Export job config (no GPU needed) ---
# Builds a complete FLARE job under ./fl_job/flip_fedavg/ including meta.json,
# app/config/, and app/custom/ (bundled flip/ package + staged app_files/).
# FLIP-specific values (project_id, query) are injected via environment variables.
export: ## Write the FLARE job to ./fl_job without running it (no GPU needed)
	$(UV_RUN) python job.py \
		--export \
		--export-dir ./fl_job \
		--n_clients $(N_CLIENTS) \
		--num_rounds $(NUM_ROUNDS)

# --- SimEnv local simulation (requires GPU + data) ---
# Runs the job under the FLARE simulator. Requires a GPU and the dataset DATASET names (see above).
# FLIP-specific values are read from FLIP_PROJECT_ID and FLIP_QUERY env vars.
# SITE{1,2}_* and DEV_* paths are resolved to absolute paths so the simulator's client workers
# (which run from the workspace dir, not here) find the LOCAL_DEV dataset.
# A local run does NUM_ROUNDS rounds; GLOBAL_ROUNDS in config.json is what the platform runs.
sim: ## Run the job in the FLARE simulator (needs a GPU; DATASET=arkplus by default, or mini)
	@echo "Running tutorial with: n_clients=$(N_CLIENTS), num_rounds=$(NUM_ROUNDS)"
	@if [ "$(DATASET)" = arkplus ] && [ ! -f "$(SITE1_DATAFRAME)" ]; then \
		echo "Ark+ data not found at $(SITE1_DATAFRAME)."; \
		echo "Run: make -C $(FL_TUTORIALS) download-arkplus-finetuning-data"; \
		echo "Or, to test code only: make run DATASET=mini"; \
		exit 1; \
	fi
	SITE1_IMAGES_DIR="$(call site_path,$(SITE1_IMAGES_DIR))" \
	SITE1_DATAFRAME="$(call site_path,$(SITE1_DATAFRAME))" \
	SITE2_IMAGES_DIR="$(call site_path,$(SITE2_IMAGES_DIR))" \
	SITE2_DATAFRAME="$(call site_path,$(SITE2_DATAFRAME))" \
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
