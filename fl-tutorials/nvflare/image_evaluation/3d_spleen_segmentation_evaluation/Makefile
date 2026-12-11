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
FLIP_UTILS := $(abspath $(APP_DIR)/../../../../flip-utils)
UV_RUN := uv run --project $(FLIP_UTILS) --extra nvflare --extra full

# --- Load app-specific env ---
ifneq ("$(wildcard .env.app)","")
include ./.env.app
export $(shell sed -n 's/^[[:space:]]*\([A-Za-z_][A-Za-z0-9_]*\)=.*/\1/p' ./.env.app)
endif

.PHONY: run export sim download-checkpoints clean help

# --- Checkpoint download ---
# The evaluation app needs the uploaded model checkpoint in app_files/ (the server loads it and
# broadcasts the weights to clients over the validate task).
download-checkpoints: ## Download the model checkpoint the evaluation scores into app_files/
	@set -e; \
	ckpt="$(notdir $(MODEL_CHECKPOINT_URL))"; \
	dst="$(APP_DIR)/app_files/$$ckpt"; \
	echo "Checking for: $$dst"; \
	if [ ! -f "$$dst" ]; then \
		echo "Downloading from $(MODEL_CHECKPOINT_URL) ..."; \
		curl -fL "$(MODEL_CHECKPOINT_URL)" -o "$$dst"; \
	else \
		echo "Checkpoint file $$ckpt already exists, skipping download."; \
	fi

# --- Tutorial-harness entrypoint ---
# The shared harness (fl-tutorials/nvflare/Makefile) auto-discovers any dir with a .env.app and
# invokes `make run`, which delegates to `sim` (the recipe/simulator path via job.py) after
# ensuring the checkpoint is present.
run: download-checkpoints sim ## Download the checkpoint, then run in the simulator (what run-tutorial runs)

# --- Export job config (no GPU needed) ---
# Builds a complete FLARE job under ./fl_job/flip_evaluation/ including meta.json, app/config/, and
# app/custom/ (bundled flip/ package + staged app_files/ incl. the model.safetensors checkpoint).
export: download-checkpoints ## Write the FLARE job to ./fl_job without running it (no GPU needed)
	$(UV_RUN) python job.py \
		--export \
		--export-dir ./fl_job \
		--n_clients 2

# --- SimEnv local simulation (requires GPU + data + checkpoint) ---
# Runs the job under the FLARE simulator. Requires a GPU and the reference dataset
# (run `make -C fl-tutorials download-spleen-data` first).
# FLIP-specific values are read from FLIP_PROJECT_ID and FLIP_QUERY env vars.
# DEV_IMAGES_DIR/DEV_DATAFRAME are resolved to absolute paths so the simulator's client workers
# (which run from the workspace dir, not here) find the LOCAL_DEV dataset.
sim: ## Run the job in the FLARE simulator (needs a GPU, the dataset and the checkpoint)
	DEV_IMAGES_DIR="$(abspath $(DEV_IMAGES_DIR))" \
	DEV_DATAFRAME="$(abspath $(DEV_DATAFRAME))" \
	$(UV_RUN) python job.py \
		--n_clients 2

clean: ## Remove ./fl_job
	rm -rf ./fl_job

help: ## List this tutorial's targets
	@grep -hE '^[a-zA-Z0-9_-]+:.*## ' $(firstword $(MAKEFILE_LIST)) | awk 'BEGIN {FS = ":.*## "}; {printf "  make %-24s %s\n", $$1, $$2}'
