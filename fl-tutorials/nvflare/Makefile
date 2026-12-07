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

# FLARE tutorial runner. Each tutorial under <category>/<name>/ carries a Makefile
# + .env.app whose `make run` delegates to `make sim` — the tutorial's job.py driving a
# FLIP recipe on the FLARE simulator (SimEnv), run in the flip-utils venv with the
# `nvflare` and `full` extras. Requires a GPU, and the tutorial's dataset downloaded first (see each
# tutorial's README); `make export` inside a tutorial needs neither.
#
#   make list-tutorials
#   make run-tutorial TUTORIAL=xray_classification
#   make run-all-tutorials      # runs every tutorial (heavy; stops on first failure)
#
# Dataset downloads live in fl-tutorials/datasets/ (shared with the Flower harness), and land
# under the shared gitignored fl-tutorials/data/ where each tutorial's .env.app points —
# `make -C fl-tutorials download-<dataset>-data` (see fl-tutorials/datasets/README.md).

# Discover tutorials: any <category>/<name>/ that carries a .env.app.
TUTORIAL_DIRS := $(sort $(patsubst %/,%,$(dir $(wildcard */*/.env.app))))

.PHONY: list-tutorials run-tutorial sim-tutorial run-all-tutorials help

list-tutorials:
	@echo "Available FLARE tutorials (pass the name to 'make run-tutorial TUTORIAL=…'):"
	@for d in $(TUTORIAL_DIRS); do echo "  - $$(basename $$d)  ($$d)"; done

run-tutorial:
	@dir="$(strip $(foreach d,$(TUTORIAL_DIRS),$(if $(filter $(TUTORIAL),$(notdir $(d))),$(d))))"; \
	if [ -z "$(TUTORIAL)" ] || [ -z "$$dir" ]; then \
		echo "Set TUTORIAL=<name>. Available:"; \
		for d in $(TUTORIAL_DIRS); do echo "  - $$(basename $$d)"; done; \
		exit 1; \
	fi; \
	echo "🚀 Running FLARE tutorial '$(TUTORIAL)' ($$dir)"; \
	$(MAKE) -C "$$dir" run

# The same command as run-tutorial, here and in fl-tutorials/flower/: FLARE tutorials only ever run
# on the simulator (each tutorial's `run` target is an alias for `sim`). The name says "no
# containers" on both backends, and the docs and the audit-tutorial command use it.
sim-tutorial: run-tutorial

# An access-controlled tutorial (biomarker_causal_discovery, ADNI) whose data is absent reports
# "⏭️ tutorial <name> skipped" and exits 0 under TUTORIAL_SKIP_RESTRICTED_IF_ABSENT, so the release
# loop goes on; run alone (run-tutorial), a missing dataset still fails.
run-all-tutorials:
	@export TUTORIAL_SKIP_RESTRICTED_IF_ABSENT=1; for d in $(TUTORIAL_DIRS); do \
		echo "🚀 Running FLARE tutorial $$(basename $$d)"; \
		$(MAKE) -C "$$d" run || { echo "❌ tutorial $$(basename $$d) failed"; exit 1; }; \
	done

# The tutorial commands are typed from the repo root, so their help lives there.
help:
	@$(MAKE) --no-print-directory -C .. help
