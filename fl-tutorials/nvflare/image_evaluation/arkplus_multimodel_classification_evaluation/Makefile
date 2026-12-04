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
# image. A bare `uv run` would resolve to the repo-root venv, which has no torch/nvflare/monai. The
# checkpoint-preprocessing target instead uses the tutorial-local `uv run` (this dir's pyproject.toml:
# torch + timm, no FLARE), matching the legacy tutorial.
FLIP_UTILS := $(abspath $(APP_DIR)/../../../../flip-utils)
UV_RUN := uv run --project $(FLIP_UTILS) --extra nvflare --extra full
FL_TUTORIALS := $(abspath $(APP_DIR)/../../..)

# --- Load app-specific env ---
ifneq ("$(wildcard .env.app)","")
include ./.env.app
export $(shell sed -n 's/^[[:space:]]*\([A-Za-z_][A-Za-z0-9_]*\)=.*/\1/p' ./.env.app)
endif

PROCESSED_CHECKPOINT := $(APP_DIR)/app_files/arkplus_pretrained_weights.pt
# Multimodel-only: a second, fine-tuned model is evaluated alongside the foundation model.
FINETUNED_DEST := $(APP_DIR)/app_files/arkplus_finetuned_weights.pt
DEFAULT_FINETUNED_URL := https://huggingface.co/aicentreflip/tutorials-arkplus-cxr-finetuned/resolve/main/model.pt

# Resolve a (possibly empty) path against this app folder: absolute paths are kept, relative paths are
# taken relative to the app directory, and empty stays empty. This lets .env.app (or a `make VAR=...`
# override) use app-relative paths such as RAW_CHECKPOINT=../../../data/weights/Ark6_swinLarge768_ep50-8b06c9c9.pth,
# regardless of the directory make is invoked from. `override` makes the resolution apply to
# command-line values too.
abspath_app = $(if $(strip $(1)),$(abspath $(if $(filter /%,$(strip $(1))),$(strip $(1)),$(APP_DIR)/$(strip $(1)))))

override RAW_CHECKPOINT   := $(call abspath_app,$(RAW_CHECKPOINT))
override DEV_IMAGES_DIR   := $(call abspath_app,$(DEV_IMAGES_DIR))
override DEV_DATAFRAME    := $(call abspath_app,$(DEV_DATAFRAME))
override SITE1_IMAGES_DIR := $(call abspath_app,$(SITE1_IMAGES_DIR))
override SITE1_DATAFRAME  := $(call abspath_app,$(SITE1_DATAFRAME))
override SITE2_IMAGES_DIR := $(call abspath_app,$(SITE2_IMAGES_DIR))
override SITE2_DATAFRAME  := $(call abspath_app,$(SITE2_DATAFRAME))
# NOTE: FINETUNED_CHECKPOINT is intentionally NOT resolved with abspath_app — it may be a
# URL (the default is downloaded from HuggingFace). Pass an absolute path if using a local file.

# --- Local-run knobs ---
# Simulator-only cap on the hold-out rows each simulated site scores (a deterministic, class-balanced
# subset; see cap_dataframe in app_files/data_utils.py). The default makes a plain `make sim` a quick
# smoke test; `make sim MAX_SAMPLES=0` (or empty) scores the full ~470 studies per site. Only the
# LOCAL_DEV dataframe path reads it — a deployed job's cohort comes from the trust and is never capped.
MAX_SAMPLES ?= 128

# Simulator workspace root, matching job.py's default.
WORKSPACE ?= /tmp/nvflare/arkplus_multimodel_eval

.PHONY: run export sim download-raw-checkpoint prepare-checkpoint clean help

# --- Raw checkpoint download ---
# The raw Ark+ checkpoint is listed with its full sha256 in fl-tutorials/datasets/weights/fetch_weights.py,
# which downloads it once for all three Ark+ tutorials (to the default RAW_CHECKPOINT in .env.app, under
# fl-tutorials/data/weights/) and refuses a file that does not match. prepare-checkpoint checks whatever
# RAW_CHECKPOINT points at against the same digest before loading it.
ARKPLUS_ARCH := arkplus_ark6_swinlarge768
FETCH_WEIGHTS := $(FL_TUTORIALS)/datasets/weights/fetch_weights.py

download-raw-checkpoint: ## Download the raw Ark+ checkpoint, sha256-checked, into fl-tutorials/data/weights/
	@$(MAKE) --no-print-directory -C "$(FL_TUTORIALS)/datasets" download-weights ARCH=$(ARKPLUS_ARCH)

# --- Checkpoint preprocessing ---
# The evaluation app needs two clean `.pt` checkpoints in app_files/: the foundation model
# (arkplus_pretrained_weights.pt) and the fine-tuned model (arkplus_finetuned_weights.pt). Only the
# server-side locator reads them — it broadcasts each as a named validate task; clients score the
# broadcast weights and never open the files. Each step is a no-op if its checkpoint already exists.
prepare-checkpoint: ## Make both checkpoints in app_files/, foundation and fine-tuned (each a no-op if present)
	@# --- Foundation model (identical flow to the baseline tutorial) ---
	@if [ -f "$(PROCESSED_CHECKPOINT)" ]; then \
		echo "✅ Processed Ark+ checkpoint found."; \
	elif [ -z "$(RAW_CHECKPOINT)" ]; then \
		echo "❌ RAW_CHECKPOINT is not set, and no processed checkpoint exists yet."; \
		echo ""; \
		echo "Point RAW_CHECKPOINT at the Ark+ foundation model checkpoint"; \
		echo "(Ark6_swinLarge768_ep50.pth.tar). An app-relative path is fine, e.g."; \
		echo "set RAW_CHECKPOINT=../../../data/weights/Ark6_swinLarge768_ep50-8b06c9c9.pth in .env.app."; \
		echo ""; \
		echo "Don't have the file? Fetch it with: make download-raw-checkpoint"; \
		echo "Or request access: https://forms.gle/qkoDGXNiKRPTDdCe8"; \
		exit 1; \
	elif [ ! -f "$(RAW_CHECKPOINT)" ]; then \
		echo "❌ Raw Ark+ checkpoint not found at: $(RAW_CHECKPOINT)"; \
		echo ""; \
		echo "Fetch it automatically with: make download-raw-checkpoint, which stages it at"; \
		echo "fl-tutorials/data/weights/Ark6_swinLarge768_ep50-8b06c9c9.pth (the default RAW_CHECKPOINT in .env.app),"; \
		echo "then drop the RAW_CHECKPOINT override or point it there."; \
		echo "Or request access to Ark6_swinLarge768_ep50.pth.tar: https://forms.gle/qkoDGXNiKRPTDdCe8"; \
		exit 1; \
	else \
		$(UV_RUN) python "$(FETCH_WEIGHTS)" $(ARKPLUS_ARCH) --check "$(RAW_CHECKPOINT)" || exit 1; \
		echo "Processing raw checkpoint..."; \
		uv run python "$(APP_DIR)/process_tools/preprocess_checkpoints.py" \
			--entry "$(RAW_CHECKPOINT)" "$(PROCESSED_CHECKPOINT)" arkplus_pretrained; \
	fi
	@# --- Fine-tuned model (multimodel-only) ---
	@if [ -f "$(FINETUNED_DEST)" ]; then \
		echo "✅ Finetuned checkpoint found."; \
	elif [ -n "$(FINETUNED_CHECKPOINT)" ]; then \
		case "$(FINETUNED_CHECKPOINT)" in \
			http*) \
				echo "Downloading finetuned checkpoint..."; \
				curl -fL "$(FINETUNED_CHECKPOINT)" -o "$(FINETUNED_DEST)";; \
			*) \
				echo "Copying finetuned checkpoint from $(FINETUNED_CHECKPOINT)..."; \
				cp "$(FINETUNED_CHECKPOINT)" "$(FINETUNED_DEST)";; \
		esac; \
	else \
		echo "Downloading default finetuned checkpoint..."; \
		curl -fL "$(DEFAULT_FINETUNED_URL)" -o "$(FINETUNED_DEST)"; \
	fi

# --- Export job config (no GPU needed) ---
# Builds a complete FLARE job under ./fl_job/flip_evaluation/ including meta.json, app/config/, and
# app/custom/ (bundled flip/ package + staged app_files/ incl. the checkpoints the server-side
# locator loads and broadcasts).
export: prepare-checkpoint ## Write the FLARE job to ./fl_job without running it (no GPU needed)
	$(UV_RUN) python job.py \
		--export \
		--export-dir ./fl_job \
		--n_clients 2

# --- SimEnv local simulation (requires GPU + data + checkpoints) ---
# Runs the job under the FLARE simulator. site-1/site-2 score distinct hold-out sets: the evaluator
# reads SITE{1,2}_* by flare.get_site_name() (see app_files/data_utils.py). DEV_*/SITE{1,2}_* are already
# resolved to absolute paths above so the simulator's client workers (which run from the workspace dir,
# not here) find the LOCAL_DEV dataset. FLIP-specific values come from FLIP_PROJECT_ID / FLIP_QUERY.
sim: ## Run the job in the FLARE simulator (needs a GPU, the dataset and the checkpoint)
	@echo "Running evaluation with: max_samples=$(or $(MAX_SAMPLES),0) (0 = full dataset)"
	MAX_SAMPLES="$(MAX_SAMPLES)" \
	DEV_IMAGES_DIR="$(DEV_IMAGES_DIR)" DEV_DATAFRAME="$(DEV_DATAFRAME)" \
	SITE1_IMAGES_DIR="$(SITE1_IMAGES_DIR)" SITE1_DATAFRAME="$(SITE1_DATAFRAME)" \
	SITE2_IMAGES_DIR="$(SITE2_IMAGES_DIR)" SITE2_DATAFRAME="$(SITE2_DATAFRAME)" \
	$(UV_RUN) python job.py \
		--n_clients 2 \
		--workspace $(WORKSPACE)

# --- Tutorial-harness entrypoint ---
# The shared harness (fl-tutorials/nvflare/Makefile) auto-discovers any dir with a .env.app and invokes
# `make run`, which prepares both checkpoints and delegates to `sim` (the recipe/simulator path
# via job.py).
run: prepare-checkpoint sim ## Prepare the checkpoint, then run in the simulator (what run-tutorial runs)

clean: ## Remove ./fl_job
	rm -rf ./fl_job

help: ## List this tutorial's targets
	@grep -hE '^[a-zA-Z0-9_-]+:.*## ' $(firstword $(MAKEFILE_LIST)) | awk 'BEGIN {FS = ":.*## "}; {printf "  make %-24s %s\n", $$1, $$2}'
