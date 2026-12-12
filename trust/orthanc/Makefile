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

# Pull defaults from the per-trust kit example (the only tracked env source —
# the real kit file is gitignored and may not exist on a dev box).
KIT_ENV_FILE=../.env.GSTT.development.example
ifneq ("$(wildcard $(KIT_ENV_FILE))","")
include $(KIT_ENV_FILE)
export $(shell sed -n 's/^[[:space:]]*\([A-Za-z_][A-Za-z0-9_]*\)=.*/\1/p' $(KIT_ENV_FILE))
endif

service_name = orthanc
docker_command = docker compose --project-directory .. -f ../deploy/compose/compose_trust.development.yml
run_clean = run --rm --remove-orphans

network1 = deploy_trust-network-1

# Orthanc's plain HTTP on the host's loopback, as trust/Makefile derives it (FLIP#2549): PACS_UI_PORT is
# web-proxy's HTTPS listener for the UI.
PACS_LOOPBACK_PORT ?= $(if $(PACS_UI_PORT),$(shell expr $(PACS_UI_PORT) + 10000 2>/dev/null))

TRUST_1_VARS = \
	PACS_LOOPBACK_PORT=${PACS_LOOPBACK_PORT} \
	ORTHANC_STORAGE_DIR=${ORTHANC_STORAGE_DIR} \
	ORTHANC_USERNAME=${ORTHANC_USERNAME} \
	ORTHANC_PASSWORD=${ORTHANC_PASSWORD} \
	XNAT_PORT=${XNAT_PORT} \
	TRUST_NETWORK_NAME=${network1}

build: ## Build the Orthanc image
	$(docker_command) build $(service_name)
up-trust-1: ## Start trust 1's Orthanc
	$(TRUST_1_VARS) $(docker_command) up $(service_name)
down: ## Stop trust 1's Orthanc
	$(TRUST_1_VARS) $(docker_command) down --remove-orphans $(service_name)
shell: ## A shell in a fresh Orthanc container
	$(TRUST_1_VARS) $(docker_command) $(run_clean) $(service_name) /bin/bash

# Seed a RUNNING trust Orthanc with this trust's slice of each listed project's
# DICOMs (FLIP#1100) — the PACS twin of `make -C omop-db seed-omop`. Both select
# the trust's studies by the same `source_trust` column of the published OMOP
# tables, so the studies landing here are exactly the ones the trust's
# image_occurrence rows point at. Streams dicom/<project>.tar.gz at the pinned
# data version (a tag on the HF dataset; HF_TRUST_DATA_REVISION overrides, and is then fetched
# unchecked) into volumes/dicom/<revision>/ once (cached), then POSTs /instances; Orthanc dedupes on
# SOPInstanceUID, so a re-run is a no-op. CLEAR=1 deletes these projects'
# existing studies first (e.g. to replace unpatched instances — Orthanc never
# overwrites an AlreadyStored one). Normally via `make -C trust seed-orthanc
# KIT=<CODE>`, which supplies the slot, port and credentials from the kit:
#   make seed-orthanc TRUST_INDEX=2 PACS_LOOPBACK_PORT=18044 PROJECTS="spleen_project"
# TRUST_INDEX names the TRUST (its FL kit slot, hence its port);
# SOURCE_TRUST names the OMOP partition whose accessions are uploaded into it.
# Coupled by default, separable for a trust whose slot and partition differ —
# see the omop-db Makefile's seed-omop for why they are two axes.
TRUST_INDEX ?= 1
SOURCE_TRUST ?= $(TRUST_INDEX)
# Only projects whose DICOM set is published can be seeded from the pinned tag; spleen and
# brain_mri regenerate theirs locally since FLIP#1221 and arrive via DICOM_SOURCE below.
PROJECTS ?= cxr_project
# A project whose DICOMs are NOT on the dataset (spleen, brain_mri — FLIP#1221) is seeded from a
# local tree: DICOM_SOURCE=<dir of <accession>/*.dcm> TABLES_DIR=<canonical tables,
# <dir>/<project>/*.csv>, the same two inputs publish_dicom.py verifies. Both or neither.
DICOM_SOURCE ?=
TABLES_DIR ?=
# An overridden HF_TRUST_DATA_REVISION may name a revision trust/.data_manifest.json does not pin:
# seed_orthanc.py fetches one only with TRUST_DATA_UNPINNED=1.
ifdef HF_TRUST_DATA_REVISION
export TRUST_DATA_UNPINNED = 1
endif
seed-orthanc: ## Upload the listed projects' studies to a running Orthanc: PROJECTS="..."
	PACS_LOOPBACK_PORT=$(PACS_LOOPBACK_PORT) ORTHANC_USERNAME=$(ORTHANC_USERNAME) ORTHANC_PASSWORD='$(ORTHANC_PASSWORD)' \
	  uv run seed_orthanc.py --trust-index $(SOURCE_TRUST) --projects $(PROJECTS) \
	  $(if $(DICOM_SOURCE),--source $(DICOM_SOURCE)) $(if $(TABLES_DIR),--tables-dir $(TABLES_DIR)) \
	  $(if $(filter 1,$(CLEAR)),--clear-projects) $(if $(filter 1,$(DRY_RUN)),--dry-run)

# Unseed: delete this trust's studies for the listed projects, as the tables at
# HF_TRUST_DATA_REVISION (or TABLES_DIR=) name them, and upload nothing — the PACS half
# of moving off a re-cut project.
unseed-orthanc: ## DELETE the listed projects' studies from a running Orthanc: PROJECTS="..."
	PACS_LOOPBACK_PORT=$(PACS_LOOPBACK_PORT) ORTHANC_USERNAME=$(ORTHANC_USERNAME) ORTHANC_PASSWORD='$(ORTHANC_PASSWORD)' \
	  uv run seed_orthanc.py --trust-index $(SOURCE_TRUST) --projects $(PROJECTS) --remove-only \
	  $(if $(TABLES_DIR),--source $(or $(DICOM_SOURCE),.) --tables-dir $(TABLES_DIR)) \
	  $(if $(filter 1,$(DRY_RUN)),--dry-run)

# seed_orthanc.py's unit tests (pure selection/guard logic + the upload contract
# against a scripted session) and publish_dicom.py's (the both-ways verification).
# PEP 723 scripts, no project: pytest via uv.
test: ## The seeder's and publisher's unit tests, then ruff
	uv run --no-project --with pytest --with 'requests>=2.32.5' --with 'pydicom>=3.0.1' pytest tests -q
	uvx ruff@0.14.7 check . && uvx ruff@0.14.7 format --check .

help: ## List this Makefile's described targets
	@grep -hE '^[a-zA-Z0-9_-]+:.*## ' $(firstword $(MAKEFILE_LIST)) | \
		awk 'BEGIN {FS = ":.*## "}; {printf "  make %-32s %s\n", $$1, $$2}'
