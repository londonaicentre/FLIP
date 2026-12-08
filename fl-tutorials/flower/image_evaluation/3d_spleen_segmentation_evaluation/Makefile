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

# Download the checkpoint into the app/ folder, alongside config.toml and the
# app sources -- where the evaluation ServerApp reads it via flip-job-dir.
APP_DIR := $(CURDIR)/app

# --- Load app-specific env ---
ifneq ("$(wildcard .env.app)","")
include ./.env.app
export $(shell sed -n 's/^[[:space:]]*\([A-Za-z_][A-Za-z0-9_]*\)=.*/\1/p' ./.env.app)
endif

.PHONY: download-checkpoints help
download-checkpoints: ## Download the evaluation checkpoint into app/, where the ServerApp reads it
	@mkdir -p "$(APP_DIR)"
	@set -e; \
	ckpt="$(notdir $(MODEL_CHECKPOINT_URL))"; \
	dst="$(APP_DIR)/$$ckpt"; \
	echo "Checking for: $$dst"; \
	if [ ! -f "$$dst" ]; then \
		echo "Downloading from $(MODEL_CHECKPOINT_URL) ..."; \
		curl -fL "$(MODEL_CHECKPOINT_URL)" -o "$$dst"; \
	else \
		echo "Checkpoint file $$ckpt already exists, skipping download."; \
	fi

help: ## List this tutorial's targets
	@grep -hE '^[a-zA-Z0-9_-]+:.*## ' $(firstword $(MAKEFILE_LIST)) | awk 'BEGIN {FS = ":.*## "}; {printf "  make %-24s %s\n", $$1, $$2}'
