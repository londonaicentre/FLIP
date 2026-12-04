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
REPO_ROOT := $(abspath $(APP_DIR)/../../../..)
FLIP_UTILS := $(REPO_ROOT)/flip-utils
UV_RUN := uv run --project $(FLIP_UTILS) --extra nvflare --extra full
FL_TUTORIALS := $(REPO_ROOT)/fl-tutorials

# --- Load app-specific env ---
# Export only the names the file assigns: any other line's words would be exported as empty variables.
ifneq ("$(wildcard .env.app)","")
include ./.env.app
export $(shell sed -n 's/^[[:space:]]*\([A-Za-z_][A-Za-z0-9_]*\)=.*/\1/p' ./.env.app)
endif

# --- Local-run knobs ---
# Local-sim/export values passed to job.py; override per invocation (`make run NUM_ROUNDS=10`),
# via the harness (`make -C fl-tutorials run-tutorial TUTORIAL=arkplus_fine_tuning NUM_ROUNDS=10`),
# or in .env.app. Local only: in production the FL API reads GLOBAL_ROUNDS from config.json at
# submit time and overrides whatever the recipe baked in.
NUM_ROUNDS ?= 3
N_CLIENTS ?= 2

# Simulator-only cap on the dataframe rows each simulated site reads (a deterministic, class-balanced
# subset; see cap_dataframe in app_files/data_utils.py). The default makes a plain `make sim` a quick
# smoke test of the whole round-trip; `make sim MAX_SAMPLES=0` (or empty) trains on the full ~1,900
# studies per site. Only the LOCAL_DEV dataframe path reads it — a deployed job's cohort comes from
# the trust and is never capped, and nothing here reaches the exported job config.
MAX_SAMPLES ?= 128

# Simulator workspace + metrics output. WORKSPACE matches job.py's default and is deliberately
# per-tutorial: `make round-metrics` auto-discovers the log with the most round events under the
# workspace tree, so a dir shared with other tutorials would risk picking up a stale log of theirs.
WORKSPACE ?= /tmp/nvflare/arkplus_finetuning
METRICS_OUT ?= $(APP_DIR)/round_metrics

# Round count for the one-shot `make reproduce-overhead` replica — matches the deployed run's
# GLOBAL_ROUNDS (config.json), unlike the quick-smoke NUM_ROUNDS default of 3.
OVERHEAD_ROUNDS ?= 50

# The backbone checkpoint the server loads (config.json SERVER_CHECKPOINT). Staged into app_files/ so
# stage_app_files() bundles it into the server custom dir; clients receive the backbone at round 0.
PROCESSED_CHECKPOINT := $(APP_DIR)/app_files/pretrained_weights.pt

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
override DATA_ROOT        := $(call abspath_app,$(DATA_ROOT))

.PHONY: run export sim round-metrics reproduce-overhead package-overhead-bundle download-raw-checkpoint prepare-checkpoint dataset-figure clean help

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
# The finetuning app needs the foundation-model checkpoint as a clean backbone-only `.pt` at
# app_files/pretrained_weights.pt. InitialCheckpointPTModelPersistor loads it (strict=False) into the
# round-0 global model and broadcasts it. `prepare-checkpoint` is a no-op if it already exists.
prepare-checkpoint: ## Make app_files/pretrained_weights.pt, the backbone the server loads (no-op if present)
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

# --- Documentation figure ---
# Regenerates docs/dataset_examples.png (embedded in README.md) from the local dataset. Runs in the
# tutorial-local env with the `docs` extra (matplotlib + pydicom). DATA_ROOT is the directory holding
# the dataset split folders.
dataset-figure: ## Redraw docs/dataset_examples.png from the local dataset (DATA_ROOT=<split folders>)
	@if [ -z "$(DATA_ROOT)" ]; then \
		echo "❌ DATA_ROOT is not set."; \
		echo "   Point it at the directory holding the dataset split folders, e.g."; \
		echo "   make dataset-figure DATA_ROOT=/path/to/balanced_synthetic_split"; \
		exit 1; \
	fi
	@uv run --extra docs python "$(APP_DIR)/docs/make_dataset_figure.py" --data-root "$(DATA_ROOT)"

# --- Export job config (no GPU needed) ---
# Builds a complete FLARE job under ./fl_job/flip_fedavg/ including meta.json, app/config/, and
# app/custom/ (bundled flip/ package + staged app_files/; the checkpoint is staged to the server only).
export: prepare-checkpoint ## Write the FLARE job to ./fl_job without running it (no GPU needed)
	$(UV_RUN) python job.py \
		--export \
		--export-dir ./fl_job \
		--n_clients $(N_CLIENTS) \
		--num_rounds $(NUM_ROUNDS)

# --- SimEnv local simulation (requires GPU + data + checkpoint) ---
# Runs the job under the FLARE simulator. site-1/site-2 train on distinct data: the trainer reads
# SITE{1,2}_* by flare.get_site_name() (see app_files/data_utils.py). DEV_*/SITE{1,2}_* are already
# resolved to absolute paths above so the simulator's client workers (which run from the workspace dir,
# not here) find the LOCAL_DEV dataset. FLIP-specific values come from FLIP_PROJECT_ID / FLIP_QUERY.
sim: ## Run the job in the FLARE simulator (needs a GPU, the dataset and the checkpoint)
	@echo "Running tutorial with: n_clients=$(N_CLIENTS), num_rounds=$(NUM_ROUNDS), max_samples=$(or $(MAX_SAMPLES),0) (0 = full dataset)"
	MAX_SAMPLES="$(MAX_SAMPLES)" \
	DEV_IMAGES_DIR="$(DEV_IMAGES_DIR)" DEV_DATAFRAME="$(DEV_DATAFRAME)" \
	SITE1_IMAGES_DIR="$(SITE1_IMAGES_DIR)" SITE1_DATAFRAME="$(SITE1_DATAFRAME)" \
	SITE2_IMAGES_DIR="$(SITE2_IMAGES_DIR)" SITE2_DATAFRAME="$(SITE2_DATAFRAME)" \
	$(UV_RUN) python job.py \
		--n_clients $(N_CLIENTS) \
		--num_rounds $(NUM_ROUNDS) \
		--workspace $(WORKSPACE)

# --- Extract round metrics from the simulator logs (run after `make sim`/`make run`) ---
# Parses the FLIP ScatterAndGather controller events in the simulator server log and writes the same
# rounds.tsv / summary.md / boxplot artefacts as scripts/fl_round_metrics/extract_platform_round_timings.sh produces for a
# platform run, so the two are directly comparable. Optional:
# COMPARE=/path/to/platform/rounds.tsv adds a side-by-side steady-state overhead table.
round-metrics: ## Round timings from the last simulator run (COMPARE=<platform rounds.tsv> sets them side by side)
	bash "$(REPO_ROOT)/scripts/fl_round_metrics/extract_simulator_round_timings.sh" "$(WORKSPACE)" \
		-o "$(METRICS_OUT)" $(if $(COMPARE),--compare "$(COMPARE)") $(if $(RUN_NAME),--run-name "$(RUN_NAME)")

# --- One-shot cross-site overhead reproduction (no hub / AWS access needed) ---
# Everything a collaborating site needs to reproduce the simulator baseline and send the results
# back: fetch the HF tutorial data (~6.3 GB) and the Ark+ checkpoint when missing, run the
# full-length, full-dataset simulator replica (OVERHEAD_ROUNDS, default 50; MAX_SAMPLES=0), then extract the round metrics
# and pack metrics + simulator logs + host/provenance info into a single archive in this
# directory. Requires Linux, uv, and an NVIDIA GPU (pick one with CUDA_VISIBLE_DEVICES).
reproduce-overhead: ## The full-length simulator replica, its metrics and logs, packed in one archive (Linux, GPU)
	@# Directory existence alone doesn't mean the download finished (an interrupted `snapshot_download`
	@# or Ctrl+C mid-copy leaves the directories present but partial) — check for the
	@# .download-complete marker download-arkplus-finetuning-data writes only on success.
	@if [ -f "$(dir $(SITE1_IMAGES_DIR)).download-complete" ] && [ -f "$(dir $(SITE2_IMAGES_DIR)).download-complete" ]; then \
		echo "✅ Ark+ tutorial data present."; \
	else \
		$(MAKE) --no-print-directory -C "$(REPO_ROOT)/fl-tutorials" download-arkplus-finetuning-data; \
	fi
	@if [ ! -f "$(PROCESSED_CHECKPOINT)" ] && [ ! -f "$(RAW_CHECKPOINT)" ]; then \
		$(MAKE) --no-print-directory download-raw-checkpoint; \
	fi
	@$(MAKE) --no-print-directory prepare-checkpoint
	@$(MAKE) --no-print-directory sim NUM_ROUNDS="$(OVERHEAD_ROUNDS)" MAX_SAMPLES=0
	@$(MAKE) --no-print-directory package-overhead-bundle

# Extract metrics from the last simulator run and bundle them with the workspace logs (model
# files excluded), config.json, .env.app, and host info (GPU, OS, git commit) into
# arkplus_sim_experiment_<host>_<stamp>.zip (.tar.gz when zip is not installed). Split out from
# `reproduce-overhead` so a finished run can be re-packaged without re-simulating.
package-overhead-bundle: ## Pack the last run's metrics and logs into that archive again, without re-running
	@set -e; \
	stamp="$$(date +%Y%m%dT%H%M%S)"; host="$$(hostname -s)"; \
	run_name="simulator-arkplus-$${host}-$${stamp}"; \
	$(MAKE) --no-print-directory round-metrics RUN_NAME="$$run_name"; \
	out="$(METRICS_OUT)/$$run_name"; \
	observed_rounds="$$(tail -n +2 "$$out/rounds.tsv" 2>/dev/null | wc -l | tr -d ' ')"; \
	mkdir -p "$$out/logs" "$$out/provenance"; \
	( cd "$(WORKSPACE)" && find . -type f \
		\( -name 'log*.txt' -o -name '*.log' -o -name 'log.json' -o -name 'error_log.txt' \) \
		-print0 | while IFS= read -r -d '' f; do \
			sz=$$(stat -c%s "$$f" 2>/dev/null || stat -f%z "$$f" 2>/dev/null || echo 0); \
			if [ "$$sz" -ge 67108864 ]; then \
				echo "⚠️  Excluding $$f from bundle logs/ (size $${sz} bytes, >= 64 MiB cap) — the fl-server log is the most important file here, so check this isn't it"; \
			else \
				cp --parents "$$f" "$$out/logs/" || { echo "❌ Failed to copy $$f into bundle logs/" >&2; exit 1; }; \
			fi; \
		done ); \
	cp "$(APP_DIR)/app_files/config.json" "$$out/provenance/config.json"; \
	cp "$(APP_DIR)/.env.app" "$$out/provenance/env.app.txt" 2>/dev/null || true; \
	{ echo "generated: $$(date -Is)"; \
	  echo "host: $$(hostname)"; \
	  echo "git_commit: $$(git -C "$(REPO_ROOT)" rev-parse HEAD 2>/dev/null || echo unknown)"; \
	  echo "git_branch: $$(git -C "$(REPO_ROOT)" rev-parse --abbrev-ref HEAD 2>/dev/null || echo unknown)"; \
	  echo "overhead_rounds: $${observed_rounds:-$(OVERHEAD_ROUNDS)} (observed in rounds.tsv; requested OVERHEAD_ROUNDS=$(OVERHEAD_ROUNDS))"; \
	  echo "workspace: $(WORKSPACE)"; \
	  echo; uname -a; \
	  echo; nvidia-smi 2>/dev/null || echo "nvidia-smi unavailable"; \
	} > "$$out/provenance/host_info.txt"; \
	if command -v zip >/dev/null 2>&1; then \
		archive="$(APP_DIR)/arkplus_sim_experiment_$${host}_$${stamp}.zip"; \
		( cd "$(METRICS_OUT)" && zip -qr "$$archive" "$$run_name" ); \
	else \
		archive="$(APP_DIR)/arkplus_sim_experiment_$${host}_$${stamp}.tar.gz"; \
		tar -czf "$$archive" -C "$(METRICS_OUT)" "$$run_name"; \
	fi; \
	echo ""; echo "📦 Experiment bundle ready to send back: $$archive"

# --- Tutorial-harness entrypoint ---
# The shared harness (fl-tutorials/nvflare/Makefile) auto-discovers any dir with a .env.app and invokes
# `make run`, which prepares the checkpoint and delegates to `sim` (the recipe/simulator path
# via job.py).
run: prepare-checkpoint sim ## Prepare the checkpoint, then run in the simulator (what run-tutorial runs)

clean: ## Remove ./fl_job
	rm -rf ./fl_job

help: ## List this tutorial's targets
	@grep -hE '^[a-zA-Z0-9_-]+:.*## ' $(firstword $(MAKEFILE_LIST)) | awk 'BEGIN {FS = ":.*## "}; {printf "  make %-24s %s\n", $$1, $$2}'
