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
#

# Load environment variables. MAIN_ENV_FILE is exported by the root Makefile, so
# `make up MAIN_ENV_FILE=.env.b.development` reaches here too. Standalone, the env file follows
# HUB like every other Makefile that reads it (deploy/env_mode.mk): .env.development when HUB is
# unset, as before, and the hub's own file for `make -C flip-api <target> HUB=prod|stag` (a smoke
# against a remote hub, FLIP#2127), which otherwise ran with no hub settings at all.
READS_HUB_ENV_FILE := yes
include ../deploy/env_mode.mk
MAIN_ENV_FILE ?= $(ENV_FILE_NAME)
ifneq ("$(wildcard ../$(MAIN_ENV_FILE))","")
include ../$(MAIN_ENV_FILE)
export $(shell sed -n 's/^[[:space:]]*\([A-Za-z_][A-Za-z0-9_]*\)=.*/\1/p' ../$(MAIN_ENV_FILE))
endif
# Load GITHUB secrets if they exist
ifneq ("$(wildcard ../.env.github)","")
include ../.env.github
export $(shell sed -n 's/^[[:space:]]*\([A-Za-z_][A-Za-z0-9_]*\)=.*/\1/p' ../.env.github)
endif

# COMPOSE_PROJECT for the -p below. Must follow the .env includes above, which is where
# FLIP_INSTANCE comes from.
include ../deploy/instance.mk

service_name = flip-api
lint_command = uv run ruff check . --fix
test_args = --tb=short --disable-warnings --cov=src/ --cov-report=term-missing
test_coverage_html_command = uv run pytest $(test_args) --cov-report=html --cov-report=xml:coverage.xml
test_coverage_html_command_unit = uv run pytest ./tests/unit ./tests/step_functions_services $(test_args) --cov-report=html:htmlcov-unit --cov-report=xml:coverage-unit.xml
test_coverage_html_command_integration = uv run pytest ./tests/integration $(test_args) --cov-report=html:htmlcov-integration --cov-report=xml:coverage-integration.xml
# -p is explicit rather than inherited: compose would otherwise derive the project from the
# directory of the first -f file (always deploy/), pinning every instance to `deploy` and, on
# a second stack, running these targets — including the alembic ones that write into the
# bind-mounted source tree — against the default stack's containers (FLIP#957).
docker_command = DEBUG=$(DEBUG) docker compose -p $(COMPOSE_PROJECT) --project-directory ../deploy -f ../deploy/compose/compose.development.yml
run_clean = run --rm --remove-orphans
mypy_command = uv run mypy . --ignore-missing-imports

up: ## Start flip-db, then flip-api
# flip-api depends on the object store, whose data directory the root Makefile
# pre-creates host-owned (FLIP#1291) — the compose refuses to start it otherwise.
	@$(MAKE) -C .. _ensure-object-store-dir
# Note we need to start the db first
	@echo "🚀 Starting flip-db..."
	$(docker_command) up --remove-orphans -d flip-db
	@echo "🚀 Starting $(service_name)..."
	$(docker_command) up --remove-orphans $(service_name)
down: ## Stop flip-api and flip-db
# Also kill the db
	@echo "🛑 Stopping $(service_name) ..."
	$(docker_command) down --remove-orphans $(service_name)
	@echo "🛑 Stopping flip-db ..."
	$(docker_command) down --remove-orphans flip-db
shell: ## A shell in a fresh flip-api container
	$(docker_command) $(run_clean) $(service_name) /bin/bash
lint: ## Ruff, in the flip-api container
	$(docker_command) $(run_clean) $(service_name) $(lint_command)
mypy: ## Mypy, in the flip-api container
	$(docker_command) $(run_clean) $(service_name) $(mypy_command)
test: ## Ruff in the flip-api container, then mypy and every test on this host (HTML coverage)
	$(docker_command) $(run_clean) $(service_name) $(lint_command) && $(mypy_command) && $(test_coverage_html_command)
local_lint: ## Ruff, on this host
	$(lint_command)
local_mypy: ## Mypy, on this host
	$(mypy_command)
# The unit suite only: the integration suite needs Docker for Testcontainers.
local_test: ## Ruff, mypy, then the unit tests (integration needs Docker for Testcontainers)
	$(lint_command) && $(mypy_command) && $(test_coverage_html_command_unit)
unit_test: ## Ruff, mypy, then the unit tests
	$(lint_command) && $(mypy_command) && $(test_coverage_html_command_unit)
# Integration tests boot a throwaway Postgres via Testcontainers (see
# tests/integration/conftest.py).
integration_test: ## Ruff, mypy, then the integration tests (a throwaway Postgres via Testcontainers)
	$(lint_command) && $(mypy_command) && $(test_coverage_html_command_integration)
build: ## Build the flip-api image
	$(docker_command) build $(service_name)
restart: down up ## make down, then make up
# docker compose restart takes no --remove-orphans and applies no new env: the root target recreates the
# container with DEBUG=true.
debug: ## Restart flip-api in debug mode (port 5678): make debug SERVICE=flip-api from the root
	$(MAKE) -C .. debug SERVICE=$(service_name)
# --- Database migrations (Alembic) ---
# Run inside the flip-api service container (same pattern as lint/test). The
# entrypoint already runs `alembic upgrade head` at boot; these are for manual
# use. `migration` autogenerates a revision by diffing the models against the
# live flip-db and writes it to src/flip_api/db/migrations/versions/ via the
# bind mount, so flip-db must be up and at head first (run `make up`). Always
# review the autogenerated file (native enums + ARRAY column) before committing.
migrate: ## alembic upgrade head (the container also runs it at boot)
	$(docker_command) $(run_clean) $(service_name) uv run alembic upgrade head
migration: ## A new autogenerated Alembic revision: MESSAGE="<what changed>"
	$(docker_command) $(run_clean) $(service_name) uv run alembic revision --autogenerate -m "$(MESSAGE)"
migration_downgrade: ## alembic downgrade -1
	$(docker_command) $(run_clean) $(service_name) uv run alembic downgrade -1
migration_history: ## alembic history
	$(docker_command) $(run_clean) $(service_name) uv run alembic history
migration_current: ## alembic current
	$(docker_command) $(run_clean) $(service_name) uv run alembic current
create_testing_projects: ## Create the debugging projects in the local database
	@echo "🔢 Creating projects for debugging..."
	env DB_HOST=localhost uv run python -m tests.debug_prelaunch_task
delete_testing_projects: ## Remove the debugging projects
	@echo "🔢 Removing projects created for debugging..."
	env DB_HOST=localhost uv run python -m tests.debug_post_debug_task
# Curated radiology catalogue in honest lifecycle states so a fresh platform
# doesn't look empty. Cleanup: EXTRA_ARGS="--cleanup".
seed_demo_projects: ## Seed the demo radiology catalogue (EXTRA_ARGS="--cleanup" removes it)
	@echo "🌱 Seeding the demo radiology project catalogue..."
	env DB_HOST=localhost uv run python -m tests.seed_demo_projects $(EXTRA_ARGS)
# Queue the approval-time cohort freeze (FLIP#857) at every approved trust of every APPROVED
# project that has no snapshot record — projects approved before the feature are refused at
# the trusts until they have one. Runs in the already-running flip-api container (exec, never
# recreated). Preview with EXTRA_ARGS="--dry-run".
backfill_cohort_snapshots: ## Queue the missing cohort snapshots of approved projects (FLIP#857)
	@echo "🧊 Queuing missing cohort snapshots..."
	$(docker_command) exec $(service_name) python -m flip_api.scripts.backfill_cohort_snapshots $(EXTRA_ARGS)
# Provision the demo users for the demo-video recorder in the configured
# identity provider (AUTH_BACKEND: the local Keycloak realm or the Cognito pool).
# Runs inside the flip-api container so the provider is reached exactly as the
# app reaches it (KEYCLOAK_URL is a docker-network name; ~/.aws is mounted for
# Cognito). Passwords come from DEMO_RESEARCHER_PASSWORD / DEMO_ADMIN_PASSWORD
# in the env and are handed to the container per call — the service's explicit
# environment list does not carry them. The DEMO_*_EMAIL overrides ride along so
# the users created match the ones the host-side recorder signs in as. `exec`
# rather than `run`: no orphan
# removal, so a running FL stack is left alone.
create_demo_users: ## Provision the demo-video users in the identity provider
	$(docker_command) exec -e DEMO_RESEARCHER_PASSWORD -e DEMO_ADMIN_PASSWORD -e DEMO_TRUST_ADMIN_PASSWORD \
		-e DEMO_RESEARCHER_EMAIL -e DEMO_ADMIN_EMAIL -e DEMO_TRUST_ADMIN_EMAIL $(service_name) \
		python -m flip_api.scripts.create_demo_users
# Record the end-to-end demo video against the running dev stack (Playwright
# segments + off-camera waits + ffmpeg assembly). Args via DEMO_ARGS,
# e.g. DEMO_ARGS="--skip-xnat" or DEMO_ARGS="--project-id <uuid> --from-segment 4".
demo_video: ## Record the end-to-end demo video against the running stack (DEMO_ARGS=)
	@echo "🎬 Recording the end-to-end demo video..."
	env DB_HOST=localhost uv run python -m tests.demo_video $(DEMO_ARGS)
# End-to-end smoke against a running `make up` stack: creates a project, gets
# it approved, uploads model files, waits for image pull, kicks off training,
# waits for results, downloads them. Intended for PR sanity checks — replaces
# the manual UI clickthrough.
#
# Defaults pick the chest-xray tutorial matching FL_BACKEND (default nvflare, as deploy/fl_backend.mk);
# the query follows HUB (see XRAY_QUERY_NAME). Override either explicitly:
#     make e2e_smoke MODEL_FILES_DIR=/path/to/app_files
#     make e2e_smoke QUERY_FILE=/path/to/your_cohort.sql
# Anything else passed via EXTRA_ARGS goes straight to the script:
#     make e2e_smoke EXTRA_ARGS="--image-pull-threshold 0.5"
#
# ENRICHMENT_ARGS is separate from EXTRA_ARGS on purpose. A command-line variable beats a
# target-specific one, so folding the enrichment flags into EXTRA_ARGS meant
# `make e2e_smoke_spleen EXTRA_ARGS="--project-id <uuid>"` — the documented fast-iterate flow —
# silently dropped enrichment and died at the zero-pairs guard minutes later.
# TARGET_ARGS is the same idea for any other flag a variant target must pin (e.g. --no-imaging).
FL_BACKEND ?= nvflare
# A development stack (HUB unset) smokes the vocabulary-free copy of the cohort query: its trusts
# carry only the DICOM vocabulary unless the licensed core vocabulary was loaded by hand, as does a
# Helm trust deployed with NO_VOCAB_LOAD=1 (FLIP#1390), and query.sql looks every concept up in
# omop.concept, so its joins return nothing and staging refuses the project. Where the vocabulary is
# loaded the two return the same rows. A deployed hub (HUB set) smokes query.sql.
XRAY_QUERY_NAME := $(if $(strip $(HUB)),query.sql,query_novocab.sql)
ifeq ($(FL_BACKEND),flower)
MODEL_FILES_DIR ?= ../fl-tutorials/flower/image_classification/xray_classification/app
QUERY_FILE ?= ../fl-tutorials/flower/image_classification/xray_classification/$(XRAY_QUERY_NAME)
else
MODEL_FILES_DIR ?= ../fl-tutorials/nvflare/image_classification/xray_classification/app_files
QUERY_FILE ?= $(MODEL_FILES_DIR)/../$(XRAY_QUERY_NAME)
endif
e2e_smoke: ## The end-to-end smoke against a running stack (see AGENTS.md)
	@echo "🚀 Running e2e smoke (model files: $(MODEL_FILES_DIR), query: $(QUERY_FILE))..."
	env DB_HOST=localhost uv run python -m tests.e2e_smoke --model-files-dir "$(MODEL_FILES_DIR)" --query-file "$(QUERY_FILE)" $(ENRICHMENT_ARGS) $(TARGET_ARGS) $(EXTRA_ARGS)

# Capture one project's API responses as fixtures for the public demo (FLIP#1746):
#   make capture_demo_project EXTRA_ARGS="--project-id <uuid> --slug ehr-risk"
# Writes ../flip-ui/mocks/demo/projects/<slug>/data/*.json and prints the trusts to map in its register.
capture_demo_project: ## Capture a project as public-demo fixtures: EXTRA_ARGS="--project-id <uuid> --slug <name>"
	@echo "📸 Capturing demo fixtures ($(EXTRA_ARGS))..."
	env DB_HOST=localhost uv run python -m tests.capture_demo_project $(EXTRA_ARGS)

# Spleen-segmentation variant of e2e_smoke: same recipe, with the spleen tutorial
# defaults plus a data-enrichment step that uploads segmentation labels into every
# trust's XNAT between image pull and training. Target-specific vars override the
# e2e_smoke defaults; e2e_smoke runs as a prerequisite with this target's vars applied.
#
# Segmentation apps need this step: the trust PACS supplies CT images only, while the
# spleen apps pair each converted input_*.nii.gz with a sibling label_*.nii.gz. Skip it
# and training dies with "No image/label pairs found" after a full pull cycle.
#
# Every trust needs enriching, not just one: each trust's XNAT holds only its own studies, so a
# trust left without labels takes the whole run down at that guard. SPLEEN_XNAT_URLS is the roster
# the uploader visits in a single invocation — it defaults to the two dev trusts (GSTT :8105,
# KCH :8107 — the XNAT_WEB_PORT of each, not XNAT_PORT, which is the DICOM SCP receiver since the
# FLIP#993 port split; IPv4 literals because "localhost" can resolve to ::1, which the swarm-published
# XNAT ports do not answer on). Override it for any other roster, or blank it to fall back to a
# single XNAT_HOST.
#
# Prereqs: the MSD labels downloaded locally (`make -C fl-tutorials download-spleen-data
# NUM_CASES=41`) and XNAT credentials in the environment (XNAT_USER / XNAT_PASS, or XNAT_HOST too
# when not using SPLEEN_XNAT_URLS). The accession-to-case mapping is fetched at run time from the
# public aicentreflip/trust-data dataset, so no private repo is required (FLIP#776).
# Absolute paths: the command runs with cwd=SPLEEN_ENRICHMENT_CWD (the shared dataset-tooling
# dir, two levels below the repo root), so relative paths written from flip-api/ would not
# resolve there.
SPLEEN_ENRICHMENT_CWD := ../fl-tutorials/datasets/spleen
SPLEEN_XNAT_URLS ?= http://127.0.0.1:8105 http://127.0.0.1:8107
# The MSD build by default whichever backend's app is uploaded: enrichment is
# backend-agnostic, and only the MSD download can reach all 41 mapped cases.
SPLEEN_LABELS_DIR ?= $(abspath ../fl-tutorials/data/spleen/images)
SPLEEN_ENRICHMENT_CMD := uv run --no-project --with $(abspath ../flip-utils) python upload_spleen_labels_to_xnat.py --flip-project-id $$FLIP_PROJECT_ID --labels-dir $(SPLEEN_LABELS_DIR) $(foreach url,$(SPLEEN_XNAT_URLS),--xnat-url $(url))
SPLEEN_ENRICHMENT_ARGS := --data-enrichment-cwd $(SPLEEN_ENRICHMENT_CWD) --data-enrichment-cmd '$(SPLEEN_ENRICHMENT_CMD)'

# The tutorial matching FL_BACKEND, as for e2e_smoke_ehr. Both backends share one cohort query.
SPLEEN_FLOWER_DIR := ../fl-tutorials/flower/image_segmentation/3d_spleen_segmentation
SPLEEN_NVFLARE_DIR := ../fl-tutorials/nvflare/image_segmentation/3d_spleen_segmentation
SPLEEN_EVAL_FLOWER_DIR := ../fl-tutorials/flower/image_evaluation/3d_spleen_segmentation_evaluation
SPLEEN_EVAL_NVFLARE_DIR := ../fl-tutorials/nvflare/image_evaluation/3d_spleen_segmentation_evaluation
SPLEEN_QUERY_FILE := $(if $(filter flower,$(FL_BACKEND)),$(SPLEEN_FLOWER_DIR),$(SPLEEN_NVFLARE_DIR))/query.sql

e2e_smoke_spleen: MODEL_FILES_DIR := $(if $(filter flower,$(FL_BACKEND)),$(SPLEEN_FLOWER_DIR)/app,$(SPLEEN_NVFLARE_DIR)/app_files)
e2e_smoke_spleen: QUERY_FILE := $(SPLEEN_QUERY_FILE)
e2e_smoke_spleen: ENRICHMENT_ARGS := $(SPLEEN_ENRICHMENT_ARGS)
e2e_smoke_spleen: e2e_smoke ## The smoke on the spleen segmentation tutorial

# Spleen-segmentation evaluation variant of e2e_smoke_spleen: same cohort query
# and same data-enrichment step, but uploads the evaluation tutorial's app dir
# instead of the training one. That dir must hold the pre-trained model.pt
# (the tutorial's `make download-checkpoints`) -- the e2e smoke uploads it as
# part of the model files, and the evaluation server loads it at submit time.
e2e_smoke_spleen_evaluation: MODEL_FILES_DIR := $(if $(filter flower,$(FL_BACKEND)),$(SPLEEN_EVAL_FLOWER_DIR)/app,$(SPLEEN_EVAL_NVFLARE_DIR)/app_files)
e2e_smoke_spleen_evaluation: QUERY_FILE := $(SPLEEN_QUERY_FILE)
e2e_smoke_spleen_evaluation: ENRICHMENT_ARGS := $(SPLEEN_ENRICHMENT_ARGS)
e2e_smoke_spleen_evaluation: e2e_smoke ## The smoke on the spleen evaluation tutorial

# TotalSegmentator inference on the spleen cohort's CTs: the same cohort query, no labels to upload,
# and no checkpoint to stage (the model is in the FLARE client image). FLARE only: there is no Flower
# `inference` template.
#
# The enrichment hook holds the wait for XNAT's DICOM-to-NIfTI conversion instead. The image pull
# counts a study before XNAT has converted it, and the app skips a study with no NIfTI, so without the
# wait the job passes on whatever part of the cohort was converted when it started (4 of 41 studies in
# one run, FLIP#1945). The spleen smokes need no such wait: their label upload fails on an unconverted
# scan. Same roster and credentials as theirs (SPLEEN_XNAT_URLS, XNAT_USER / XNAT_PASS).
TOTALSEG_INFERENCE_NVFLARE_DIR := ../fl-tutorials/nvflare/image_inference/totalsegmentator_inference
TOTALSEG_CONVERSION_TIMEOUT ?= 1800
TOTALSEG_CONVERSION_WAIT_CMD := uv run --no-project --with $(abspath ../flip-utils) python -m flip.xnat wait-converted --flip-project-id $$FLIP_PROJECT_ID --timeout $(TOTALSEG_CONVERSION_TIMEOUT) $(foreach url,$(SPLEEN_XNAT_URLS),--xnat-url $(url))
e2e_smoke_totalsegmentator_inference: MODEL_FILES_DIR := $(TOTALSEG_INFERENCE_NVFLARE_DIR)/app_files
e2e_smoke_totalsegmentator_inference: QUERY_FILE := $(SPLEEN_NVFLARE_DIR)/query.sql
e2e_smoke_totalsegmentator_inference: ENRICHMENT_ARGS := --data-enrichment-cwd . --data-enrichment-cmd '$(TOTALSEG_CONVERSION_WAIT_CMD)'
e2e_smoke_totalsegmentator_inference: e2e_smoke

# EHR risk-prediction (tabular-only) variant of e2e_smoke: the tutorial matching FL_BACKEND,
# created with has_imaging=false so the hub skips the imaging stage and the smoke skips the
# image-pull wait (FLIP#1071). TARGET_ARGS rather than EXTRA_ARGS so a command-line EXTRA_ARGS
# (e.g. --project-id) cannot clobber the flag. Prereq: `make -C trust load-synthea-ehr` on every trust and,
# if the EHR query was already submitted before that load, a data-access-api restart (results are cached by query text).
EHR_FLOWER_DIR := ../fl-tutorials/flower/tabular_classification/ehr_risk_prediction
EHR_NVFLARE_DIR := ../fl-tutorials/nvflare/tabular_classification/ehr_risk_prediction
e2e_smoke_ehr: MODEL_FILES_DIR := $(if $(filter flower,$(FL_BACKEND)),$(EHR_FLOWER_DIR)/app,$(EHR_NVFLARE_DIR)/app_files)
e2e_smoke_ehr: QUERY_FILE := $(if $(filter flower,$(FL_BACKEND)),$(EHR_FLOWER_DIR)/query.sql,$(EHR_NVFLARE_DIR)/query.sql)
e2e_smoke_ehr: TARGET_ARGS := --no-imaging
e2e_smoke_ehr: e2e_smoke ## The smoke on the EHR risk-prediction tutorial

# Biomarker causal-discovery variant: the other tabular-only cohort. Its data is a licence
# holder's own ADNI cohort, loaded into the LOCAL dev trusts first with
# `make -C trust load-adni-cohort TRUST_INDEX=<1|2> OMOP_DB_PORT=<5434|5436>` (after
# `make -C fl-tutorials convert-adni-cohort`). The FL images carry causal-learn (flip-utils' `full` extra).
CAUSAL_FLOWER_DIR := ../fl-tutorials/flower/tabular_causal_discovery/biomarker_causal_discovery
CAUSAL_NVFLARE_DIR := ../fl-tutorials/nvflare/tabular_causal_discovery/biomarker_causal_discovery
e2e_smoke_causal: MODEL_FILES_DIR := $(if $(filter flower,$(FL_BACKEND)),$(CAUSAL_FLOWER_DIR)/app,$(CAUSAL_NVFLARE_DIR)/app_files)
e2e_smoke_causal: QUERY_FILE := $(if $(filter flower,$(FL_BACKEND)),$(CAUSAL_FLOWER_DIR)/query.sql,$(CAUSAL_NVFLARE_DIR)/query.sql)
e2e_smoke_causal: TARGET_ARGS := --no-imaging
e2e_smoke_causal: e2e_smoke ## The smoke on the causal-discovery tutorial

# Prostate variant: the PI-CAI cohort (prostate_project, seeded into the trusts by
# `make -C trust seed-trusts PROJECTS=prostate_project`), with both picai_labels masks uploaded into
# every trust's XNAT as the enrichment step, then the Flower 3d_prostate_segmentation app trained
# on the T2W series. Prereqs: `make -C fl-tutorials download-prostate-data FOLDS=0` (the labels +
# zonal labels; the images are only needed to build the dataset) and XNAT_USER / XNAT_PASS.
# Pair with FL_BACKEND=flower. EXTRA_ARGS="--stop-after-enrichment" verifies the data path alone.
# --require-full-coverage makes the enrichment step fail unless every scan in the project got its
# masks, so a partly labelled cohort stops here instead of training on the studies that were.
PROSTATE_ENRICHMENT_CWD := ../fl-tutorials/datasets/prostate
PROSTATE_XNAT_URLS ?= $(SPLEEN_XNAT_URLS)
PROSTATE_LABELS_DIR ?= $(abspath ../fl-tutorials/data/prostate/labels)
PROSTATE_ZONAL_LABELS_DIR ?= $(abspath ../fl-tutorials/data/prostate/zonal_labels)
PROSTATE_ENRICHMENT_CMD := uv run --no-project --with $(abspath ../flip-utils) python upload_prostate_labels_to_xnat.py --flip-project-id $$FLIP_PROJECT_ID --labels-dir $(PROSTATE_LABELS_DIR) --zonal-labels-dir $(PROSTATE_ZONAL_LABELS_DIR) $(foreach url,$(PROSTATE_XNAT_URLS),--xnat-url $(url)) --require-full-coverage
PROSTATE_ENRICHMENT_ARGS := --data-enrichment-cwd $(PROSTATE_ENRICHMENT_CWD) --data-enrichment-cmd '$(PROSTATE_ENRICHMENT_CMD)'

e2e_smoke_prostate: MODEL_FILES_DIR := ../fl-tutorials/flower/image_segmentation/3d_prostate_segmentation/app
e2e_smoke_prostate: QUERY_FILE := ../fl-tutorials/flower/image_segmentation/3d_prostate_segmentation/query.sql
e2e_smoke_prostate: ENRICHMENT_ARGS := $(PROSTATE_ENRICHMENT_ARGS)
e2e_smoke_prostate: _require_flower_backend e2e_smoke ## The smoke on the prostate segmentation tutorial (Flower only)

# The prostate app exists for Flower only: fail before the ~6 min image pull rather than after it,
# when a FLARE hub would reject the Flower bundle.
_require_flower_backend:
	@[ "$(FL_BACKEND)" = flower ] || { echo "❌ e2e_smoke_prostate uploads a Flower app — run it with FL_BACKEND=flower (got '$(FL_BACKEND)')"; exit 1; }

generate-fl-api-key: ## Mint FL_API_KEY into ENV_FILE (FORCE=1 rotates)
	uv run python -m flip_api.scripts.generate_fl_api_key $(if $(ENV_FILE),--env-file $(ENV_FILE)) $(if $(FORCE),--force)
generate-flower-hub-secrets: ## Mint the Flower hub secrets into ENV_FILE (FORCE=1 rotates)
	uv run python -m flip_api.scripts.generate_flower_hub_secrets $(if $(ENV_FILE),--env-file $(ENV_FILE)) $(if $(FORCE),--force)
generate-keycloak-secrets: ## Mint the dev Keycloak secrets into ENV_FILE (FORCE=1 rotates)
	uv run python -m flip_api.scripts.generate_keycloak_secrets $(if $(ENV_FILE),--env-file $(ENV_FILE)) $(if $(FORCE),--force)
generate-xnat-credentials: ## Mint the XNAT stack passwords into ENV_FILE (FORCE=1 rotates)
	uv run python -m flip_api.scripts.generate_xnat_credentials $(if $(ENV_FILE),--env-file $(ENV_FILE)) $(if $(FORCE),--force)

help: ## List this Makefile's described targets
	@grep -hE '^[a-zA-Z0-9_-]+:.*## ' $(firstword $(MAKEFILE_LIST)) | \
		awk 'BEGIN {FS = ":.*## "}; {printf "  make %-32s %s\n", $$1, $$2}'
