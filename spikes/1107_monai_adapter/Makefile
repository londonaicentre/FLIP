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

# FLIP#1107 adapter spike. Runs in flip-utils' env with the same extras as the FL images.
SPIKE_DIR := $(CURDIR)
REPO_ROOT := $(abspath $(SPIKE_DIR)/../..)
# Added ad hoc, not locked by flip-utils (see the ADR): pytorch-ignite for MONAI's engines and MonaiAlgo,
# tensorboard for the bundle's own TensorBoardStatsHandler.
# Python 3.13 as in the fl-base image, in the spike's own venv. On 3.14 the default start method is forkserver, and
# DataLoader workers rebuild the transforms at new addresses, which breaks Invertd (it matches transforms by id()).
UV_RUN := UV_PROJECT_ENVIRONMENT=$(SPIKE_DIR)/.venv uv run --python 3.13 --project $(REPO_ROOT)/flip-utils \
	--extra nvflare --extra full --with pytorch-ignite --with tensorboard

# Data lives in the shared, gitignored fl-tutorials/data/. A worktree can point DATA_DIR at the main checkout's.
DATA_DIR ?= $(REPO_ROOT)/fl-tutorials/data
BUNDLE_ROOT ?= $(DATA_DIR)/monai_bundles/spleen_ct_segmentation
SPLEEN_DIR ?= $(DATA_DIR)/Task09_Spleen
RUN_DIR ?= $(SPIKE_DIR)/runs
NUM_ROUNDS ?= 2
N_CLIENTS ?= 2

JOB = $(UV_RUN) python job.py --bundle_root $(BUNDLE_ROOT) --datalist_dir $(RUN_DIR)/datalists \
	--run_dir $(RUN_DIR) --n_clients $(N_CLIENTS) --num_rounds $(NUM_ROUNDS)

.PHONY: help fetch-bundle datalists run-a run-b check probe-negative measure clean

help: ## List the spike's targets
	@grep -hE '^[a-zA-Z0-9_-]+:.*## ' $(firstword $(MAKEFILE_LIST)) | awk 'BEGIN {FS = ":.*## "}; {printf "  make %-16s %s\n", $$1, $$2}'

fetch-bundle: ## Download the Model Zoo spleen_ct_segmentation bundle once and confirm it has no .py
	$(UV_RUN) python -c "from monai.bundle import download; download(name='spleen_ct_segmentation', bundle_dir='$(dir $(BUNDLE_ROOT))')"
	@test -z "$$(find $(BUNDLE_ROOT) -name '*.py' -not -path '*/.cache/*')" || { echo "bundle ships Python: ADR-0003 rejects it"; exit 1; }

datalists: ## Split Task09_Spleen into disjoint per-site datalists
	$(UV_RUN) python make_datalists.py $(SPLEEN_DIR) $(RUN_DIR)/datalists --sites $(N_CLIENTS)

run-a: datalists ## Arm A (FLIP-owned loop over ConfigWorkflow) in SimEnv
	rm -rf $(RUN_DIR)/arm_a
	$(JOB) --arm a

run-b: datalists ## Arm B (Client API + MonaiAlgo) in SimEnv
	rm -rf $(RUN_DIR)/arm_b
	$(JOB) --arm b

check: ## Check both arms' probe reports
	$(UV_RUN) python check_reports.py $(RUN_DIR) --num_rounds $(NUM_ROUNDS) --n_clients $(N_CLIENTS)

probe-negative: ## Fail-closed checks: a poisoned bundle is refused before anything runs (no GPU, no data)
	$(UV_RUN) python negative_probe.py $(BUNDLE_ROOT)

measure: ## Adapter lines of code and the MONAI API each arm touches
	$(UV_RUN) python measure.py app/arm_a_client.py app/arm_b_client.py

clean: ## Remove runs/
	rm -rf $(RUN_DIR)
