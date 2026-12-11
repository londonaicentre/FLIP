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

# Build-pipeline config (gitignored; cp .env.build.example .env.build). Included
# after the kit example so build values win inside the build pipeline.
BUILD_ENV_FILE=.env.build
ifneq ("$(wildcard $(BUILD_ENV_FILE))","")
include $(BUILD_ENV_FILE)
export $(shell sed -n 's/^[[:space:]]*\([A-Za-z_][A-Za-z0-9_]*\)=.*/\1/p' $(BUILD_ENV_FILE))
endif

network1 = deploy_trust-network-1

service_name = omop-db
docker_command = docker compose --project-directory .. -f ../deploy/compose/compose_trust.development.yml

lint_command = uv run ruff check . --fix
mypy_command = uv run mypy src/ tests/ --ignore-missing-imports
test_coverage_command = uv run pytest tests/unit --tb=short --disable-warnings --cov=src/omop_db_tools --cov-report=html:htmlcov-unit --cov-report=term-missing --cov-report=xml:coverage-unit.xml

# ─────────────────────────────────────────────────────────────────────────────
# Runtime-stack helpers (the omop-db service inside a trust stack)
# ─────────────────────────────────────────────────────────────────────────────

up-test-omop-trust1: ## Start a test OMOP database for trust 1 (pulls the image)
# 	This will just be used for testing
	BASE_IMAGES_DOWNLOAD_DIR=${BASE_IMAGES_DOWNLOAD_DIR} \
	OMOP_DB_PORT=${OMOP_DB_PORT} \
	TRUST_NETWORK_NAME=${network1} \
	TRUST_NAME=Trust_1 \
	$(docker_command) up $(service_name) --pull always

down-test-omop-trust1: ## Stop the test OMOP database and DELETE its volumes (down -v)
# 	This will just be used for testing
	BASE_IMAGES_DOWNLOAD_DIR=${BASE_IMAGES_DOWNLOAD_DIR} \
	OMOP_DB_PORT=${OMOP_DB_PORT} \
	TRUST_NETWORK_NAME=${network1} \
	TRUST_NAME=Trust_1 \
	$(docker_command) down --remove-orphans $(service_name) -v

shell: ## A shell in the running omop-db container
	docker exec -it $$(docker ps -qf "name=$(service_name)") /bin/bash

# Load the licensed core vocabulary into a RUNNING trust omop-db and apply the
# FK constraints. A trust starts vocab-free (the image carries no licensed
# vocabulary and the seed pipeline loads none), so this runs once per trust after
# `up-trust` — the one credentialed seeding step (see README "The core
# vocabulary bundle"). Idempotent: already-loaded tables are skipped and the
# constraints guard themselves. Seeded project rows may already be present; the
# constraints validate them, which is fine because every concept they reference
# is either in the core bundle or in the DICOM vocabulary seed-omop loads first.
# Port defaults to the GSTT kit's OMOP_DB_PORT; override for other trusts,
# e.g. `make load-omop-vocab OMOP_DB_PORT=5436` (KCH).
load-omop-vocab: ## Load the licensed core vocabulary into a running trust omop-db, then the constraints
load-omop-vocab: fetch-vocab-core
	OMOP_DB_PORT=$(OMOP_DB_PORT) ./files/load_core_vocab.sh \
		data/$(VOCAB_CORE_BUNDLE) files/OMOPCDM_postgresql_5.4_constraints.sql

# Load the (Apache-licensed, anonymously fetched) DICOM vocabulary into a RUNNING
# trust omop-db. Skips itself when the vocabulary is already there — the loader's
# concept_relationship rows carry no unique key, so a blind re-run would duplicate
# them (FORCE_DICOM_VOCAB=1 re-runs anyway, for a partial load).
load-dicom-vocab: fetch-vocab-dicom ## Load the DICOM vocabulary into a running trust omop-db (skips if loaded)
	OMOP_DB_PORT=$(OMOP_DB_PORT) uv run python -m omop_db_tools.load_dicom_vocab \
		--vocab-dir data/$(VOCAB_DICOM_BUNDLE) $(if $(filter 1,$(FORCE_DICOM_VOCAB)),--force,--skip-if-loaded)

# Load the Synthea EHR cohort (persons, conditions, visits, observations, measurements, deaths) into a RUNNING trust
# omop-db — the populate side of the EHR risk-prediction tutorial
# (fl-tutorials/{nvflare,flower}/tabular_classification/ehr_risk_prediction). The shipped mock OMOP
# carries no condition rows, so that tutorial's query.sql returns nothing until this runs. Downloads
# ~120 MB from londonaicentre/trust-data at the pinned data version (anonymous HTTPS, cached under
# data/synthea-ehr/, never committed; every table is checked against the manifest's sha256, which
# refuses a cache left by an older data version) and appends a per-trust person_id-modulo slice (ids shifted clear of the imaging
# cohorts' person_id range at insert time). Idempotent: reloads delete by provenance
# (person_source_value, never by id range — see synthea_ehr.py's clean_reserved_band), so an imaging
# cohort person is never at risk regardless of where its id falls. Run once per trust, giving that
# trust's index + published port (same shape as load-omop-vocab):
#   make load-synthea-ehr TRUST_INDEX=1 OMOP_DB_PORT=5434   # GSTT
#   make load-synthea-ehr TRUST_INDEX=2 OMOP_DB_PORT=5436   # KCH
# Unset: the dataset at the pinned version, each file checked against trust/.data_manifest.json.
# Set: tables at another URL, loaded unchecked.
SYNTHEA_EHR_BASE_URL ?=
SYNTHEA_EHR_CACHE_DIR ?= data/synthea-ehr
TRUST_INDEX ?= 1

load-synthea-ehr: ## Load this trust's share of the Synthea health records: TRUST_INDEX= NUM_TRUSTS=
	OMOP_DB_PORT=$(OMOP_DB_PORT) uv run python -m omop_db_tools.synthea_ehr \
		--trust-index $(TRUST_INDEX) --num-trusts $(NUM_TRUSTS) \
		--revision $(HF_TRUST_DATA_REVISION) $(if $(SYNTHEA_EHR_BASE_URL),--base-url $(SYNTHEA_EHR_BASE_URL)) \
		--cache-dir $(SYNTHEA_EHR_CACHE_DIR)

# Load a licence holder's converted ADNI biomarker cohort into a RUNNING trust omop-db — the populate
# side of the biomarker causal-discovery tutorial on a LOCAL dev stack. Downloads nothing: ADNI_COHORT
# is the dataframe.csv that `make -C fl-tutorials convert-adni-cohort` built from the user's own IDA
# download (gitignored, never committed). Appends this trust's person_id-modulo slice (ids shifted
# clear of the imaging and Synthea bands) as person + measurement + observation rows; idempotent by
# provenance (person_source_value 'adni-cohort-…'). Local dev trusts only (the tutorial README's
# "Data" section has what the ADNI agreement allows); the loader refuses a remote host or HUB.
#   make load-adni-cohort TRUST_INDEX=1 OMOP_DB_PORT=5434   # GSTT
#   make load-adni-cohort TRUST_INDEX=2 OMOP_DB_PORT=5436   # KCH
ADNI_COHORT ?= ../../fl-tutorials/data/ad_biomarkers/dataframe.csv
load-adni-cohort: ## Load this trust's share of an ADNI cohort: ADNI_COHORT=<file> TRUST_INDEX= NUM_TRUSTS=
	OMOP_DB_PORT=$(OMOP_DB_PORT) uv run python -m omop_db_tools.adni_cohort \
		--cohort "$(ADNI_COHORT)" --trust-index $(TRUST_INDEX) --num-trusts $(NUM_TRUSTS)

# Seed a RUNNING trust omop-db with the listed projects' rows for this trust
# (FLIP#1100). Idempotent to re-run; `make -C trust ensure-seeded` runs it at a
# first bring-up, on an empty database. Scoped, not destructive — only the
# listed projects' own rows are replaced (by their person_ids), so Synthea EHR
# rows and other projects stay. Loads by `source_trust`, the same column the
# per-project DICOM sets are keyed on, so this trust's OMOP rows and the studies
# seed-orthanc puts in its PACS agree by construction. Works against a fresh,
# unconstrained database and against the constrained, vocab-loaded one a trust
# becomes after load-omop-vocab (CANONICAL_TABLES is FK-ordered; one transaction
# per project); the DICOM vocabulary is loaded first so imaging concepts resolve
# either way. Normally reached via `make -C trust seed-omop KIT=<CODE>`, which
# supplies TRUST_INDEX, SOURCE_TRUST, the port and the credentials from the kit;
# direct use:
#   make seed-omop TRUST_INDEX=2 OMOP_DB_PORT=5436 PROJECTS="spleen_project cxr_project"
# TRUST_INDEX names the TRUST — its FL kit slot.
# SOURCE_TRUST names the OMOP PARTITION to load into it. They are two axes that
# coincide by convention on the shipped GSTT/KCH roster, not by construction:
# kit slots are claimed from a pool in registration order, so a re-registered or
# third trust can hold slot 2 while its data is partition 1. Separating them
# leaves an override for that case.
TRUST_INDEX ?= 1
SOURCE_TRUST ?= $(TRUST_INDEX)
PROJECTS ?= cxr_project spleen_project

# CANONICAL_DIR=<dir> loads from a local canonical tree (<dir>/<project>/<table>.csv, what
# `omop_db_tools.dataset build` writes) instead of fetching the published tag — how a project
# is proven on a running trust BEFORE its data version is tagged (FLIP#1221).
CANONICAL_DIR ?=
SEED_DATA_SOURCE = $(or $(CANONICAL_DIR),data/canonical)
SEED_PROVENANCE = $(if $(CANONICAL_DIR),source=$(CANONICAL_DIR),version=$(HF_TRUST_DATA_REVISION))
# CLEAN=projects (default) removes only these projects' rows, by their own person_ids, before
# loading; CLEAN=all wipes every project first — needed once to move a trust off a re-cut project
# whose person_ids all changed (spleen at the FLIP#1221 cut), since the old rows carry ids the new
# person.csv no longer names and `projects` would leave them behind beside the new ones.
CLEAN ?= projects
# load-dicom-vocab is unconditional: it fetches the free DICOM vocabulary, not the trust-data
# tag, so a CANONICAL_DIR seed needs it just as much (#1187).
seed-omop: ## Load the listed projects into a running trust omop-db: PROJECTS="..."
seed-omop: $(if $(CANONICAL_DIR),,fetch-dataset) load-dicom-vocab
	OMOP_DB_PORT=$(OMOP_DB_PORT) uv run python -m omop_db_tools.import_tables \
		--trust-index $(SOURCE_TRUST) --num-trusts $(NUM_TRUSTS) --partition $(PARTITION) \
		--clean $(CLEAN) --projects $(PROJECTS) --data-dir $(SEED_DATA_SOURCE)
	@echo "✅ Seeded trust $(TRUST_INDEX) on port $(OMOP_DB_PORT) with: $(PROJECTS) (source_trust $(SOURCE_TRUST); $(SEED_PROVENANCE))"

# Unseed: take the listed projects' rows OUT of a running trust, as the tables at
# HF_TRUST_DATA_REVISION describe them (or CANONICAL_DIR=), and load nothing. The move off a
# re-cut project whose person ids all changed — e.g. `make unseed-omop PROJECTS=spleen_project
# HF_TRUST_DATA_REVISION=20260911` removes the pre-FLIP#1221 spleen cut, then `seed-omop` loads
# the new one — without `CLEAN=all`'s wipe of every other project.
unseed-omop: ## DELETE the listed projects' rows from a running trust omop-db: PROJECTS="..."
unseed-omop: $(if $(CANONICAL_DIR),,fetch-dataset)
	OMOP_DB_PORT=$(OMOP_DB_PORT) uv run python -m omop_db_tools.import_tables \
		--trust-index $(SOURCE_TRUST) --remove-only --projects $(PROJECTS) --data-dir $(SEED_DATA_SOURCE)
	@echo "✅ Unseeded $(PROJECTS) from trust $(TRUST_INDEX) on port $(OMOP_DB_PORT) ($(SEED_PROVENANCE))"

# Remove strays: the persons holding the listed projects' studies (by accession_id) under person
# ids the project's tables do not give — rows another loader wrote, such as the pre-FLIP#2084 Ark+
# loader on AICP and BDMS, which the seed's clean (by the project's person ids) never finds.
# Loads nothing; DRY_RUN=1 only counts. Mock-data trusts only.
#   make remove-stray-studies PROJECTS=arkplus_project DRY_RUN=1
remove-stray-studies: ## DELETE the rows an older loader left for the listed projects (DRY_RUN=1 counts)
remove-stray-studies: $(if $(CANONICAL_DIR),,fetch-dataset)
	OMOP_DB_PORT=$(OMOP_DB_PORT) uv run python -m omop_db_tools.import_tables \
		--trust-index $(SOURCE_TRUST) --remove-strays --projects $(PROJECTS) --data-dir $(SEED_DATA_SOURCE) \
		$(if $(filter 1 true,$(DRY_RUN)),--dry-run,)

# ─────────────────────────────────────────────────────────────────────────────
# Snowflake-hosted OMOP (FLIP#1580)
# ─────────────────────────────────────────────────────────────────────────────
# The Snowflake twin of seed-omop/unseed-omop above: same canonical source, same
# source_trust selection, a different load mechanism
# (internal stage + COPY INTO instead of INSERT). It lives here rather than in
# trust/deploy/snowflake/ so that the dataset fetch and the partition split have
# exactly one implementation; the node shape's Makefile (FLIP#1582) forwards to
# these targets rather than reimplementing them.
#
# Nothing here needs a Snowflake account: DRY_RUN=1 prints the SQL and runs
# nothing, which is how the seed is reviewed and how its unit tests exercise it.
#
#   make seed-omop-snowflake KIT=GSTT SNOW_CONNECTION=<name> SOURCE_TRUST=1 PROJECTS="cxr_project"
#   make seed-omop-snowflake KIT=GSTT SNOW_CONNECTION=<name> DRY_RUN=1
#   make unseed-omop-snowflake KIT=GSTT SNOW_CONNECTION=<name> PROJECTS=spleen_project HF_TRUST_DATA_REVISION=20260911
#
# KIT is the trust code from the kit file, upper-cased into the FLIP_<CODE>_*
# object names. SNOW_CONNECTION (required) names a `snow connection add` entry:
# a connection name, never a credential, and no default, so a forgotten one
# fails instead of seeding whichever account a default points at.
KIT ?=
SNOW_CONNECTION ?=
SNOW ?= snow
DRY_RUN ?=
SNOWFLAKE_SEED_ARGS = --code $(KIT) --connection $(SNOW_CONNECTION) --snow $(SNOW) \
	--projects $(PROJECTS) --source-trust $(SOURCE_TRUST) --num-trusts $(NUM_TRUSTS) \
	--partition $(PARTITION) --data-dir $(SEED_DATA_SOURCE) \
	$(if $(filter 1 true,$(DRY_RUN)),--dry-run,)

check-kit:
	@if [ -z "$(KIT)" ]; then \
		echo "❌ KIT is required: the trust code the FLIP_<CODE>_* Snowflake objects are named after,"; \
		echo "   e.g. make seed-omop-snowflake KIT=GSTT"; \
		exit 1; \
	fi
	@if [ -z "$(SNOW_CONNECTION)" ]; then \
		echo "❌ SNOW_CONNECTION is required: the name of your \`snow connection add\` entry"; \
		exit 1; \
	fi

# fetch-vocab-dicom is unconditional for the same reason as on Postgres (#1187):
# the DICOM vocabulary is free and is fetched whether or not the trust-data tag
# is being used. The seeder skips the load when the vocabulary is already in the
# trust's OMOP, so the fetched bundle is simply unused in that case.
seed-omop-snowflake: ## Seed a Snowflake-hosted OMOP: KIT=<CODE> SNOW_CONNECTION=<name> (DRY_RUN=1 prints)
seed-omop-snowflake: check-kit $(if $(CANONICAL_DIR),,fetch-dataset) fetch-vocab-dicom
	uv run python -m omop_db_tools.snowflake_seed $(SNOWFLAKE_SEED_ARGS) \
		--vocab-dir data/$(VOCAB_DICOM_BUNDLE)

# The ensure-seeded equivalent (FLIP#2111): asks the trust's OMOP first, so a seeded one fetches
# nothing, and seeds only one that holds no imaging row yet. A probe that cannot ask (a bad
# connection) stops here rather than read as empty. After a .data_version bump, re-seed with
# seed-omop-snowflake, which always seeds. DRY_RUN=1 asks nothing and prints the whole seed.
ensure-seeded-snowflake: check-kit ## Seed a Snowflake-hosted OMOP only if it holds no imaging row (FLIP#2111)
	@if [ -n "$(filter 1 true,$(DRY_RUN))" ]; then $(MAKE) seed-omop-snowflake KIT=$(KIT); exit; fi; \
	held=$$(uv run python -m omop_db_tools.snowflake_seed --code $(KIT) --connection $(SNOW_CONNECTION) \
	  --snow $(SNOW) --holds-data) || exit 1; \
	if [ "$$held" = yes ]; then \
	  echo "✅ OMOP (FLIP_TRUST_$(KIT)) already holds data, left as it is (re-seed: make seed-omop-snowflake KIT=$(KIT))"; \
	else \
	  $(MAKE) seed-omop-snowflake KIT=$(KIT); \
	fi

unseed-omop-snowflake: ## DELETE the listed projects' rows from a Snowflake-hosted OMOP
unseed-omop-snowflake: check-kit $(if $(CANONICAL_DIR),,fetch-dataset)
	uv run python -m omop_db_tools.snowflake_seed $(SNOWFLAKE_SEED_ARGS) --remove-only

# ─────────────────────────────────────────────────────────────────────────────
# Image build + populate pipeline (standalone; see README "Building the image")
# ─────────────────────────────────────────────────────────────────────────────

build_compose = docker compose -f compose.yml
GHCR_IMAGE = ghcr.io/londonaicentre/omop-db
OMOP_DB_TAG ?= latest
# S3 bucket holding the vocab bundle zips under vocab/. The default is the AI
# Centre staging bucket, readable by the `dev` profile (FLIPDeveloperAccess,
# FLIP#1623). The bundle is licensed: contributors without that access
# self-serve from OHDSI Athena — see README "The core vocabulary bundle".
VOCAB_S3_BUCKET ?= flip-lza-stag-aicentre

# Fetched inputs (all gitignored under data/). The core vocab bundle contains
# licensed OMOP vocabularies (SNOMED CT, LOINC, Read, ...) and must never be
# committed; the DICOM bundle and the canonical CSV dataset are public.
# NOTE when bumping VOCAB_CORE_BUNDLE, update the same bundle name pinned in
# the Ansible vocab-load role (trust/deploy/ansible/roles/flip_omop_vocab) and the Helm
# chart Makefile's VOCAB_BUNDLE (download-vocab) — the Dockerfile needs no change (the
# image is vocab-free).
VOCAB_CORE_BUNDLE = vocab_aicentre_core_20240916
VOCAB_DICOM_BUNDLE = vocab_dicom_paulnagy_20260109
# The trust dataset is ONE copy at unversioned paths on londonaicentre/trust-data; a data version
# is a git tag there, pinned by trust/.data_version. The tables are fetched at the commit
# trust/.data_manifest.json names for that tag, the DICOM vocabulary at the tag, and each is checked
# against the manifest's sha256 before it is used. HF_TRUST_DATA_REVISION overrides it (e.g. main, to build against content
# that is not tagged yet).
DATA_VERSION = $(shell tr -d ' \n\r\t' < ../.data_version)
HF_TRUST_DATA_REVISION ?= $(DATA_VERSION)
# Overridden, it may name a revision trust/.data_manifest.json does not pin: omop_db_tools fetches one
# only with TRUST_DATA_UNPINNED=1, and then checks nothing.
ifneq ($(origin HF_TRUST_DATA_REVISION),file)
export TRUST_DATA_UNPINNED = 1
endif
HF_TRUST_DATA_BASE = https://huggingface.co/datasets/londonaicentre/trust-data/resolve/$(HF_TRUST_DATA_REVISION)

# The shipped build stack is two-trust: compose.yml defines omop-db-trust1/2 and
# .env.build carries their ports. For NUM_TRUSTS>2, add an omop-db-trust<N>
# service and an OMOP_DB_PORT_TRUST_<N> — populate-trust-<N> fails fast otherwise.
NUM_TRUSTS = 2
# The dataset's own partition column. `modulo` only for a dataset that carries
# no such column.
PARTITION = source_trust
# CORE_VOCAB=0 skips the licensed core-vocabulary load during populate — for
# when the licensed bundle is not available (constraints must then also be
# skipped: they reference the vocab tables).
CORE_VOCAB = 1

check-build-env:
	@if [ ! -f "$(BUILD_ENV_FILE)" ]; then \
		echo "❌ $(BUILD_ENV_FILE) not found — run: cp .env.build.example .env.build"; \
		exit 1; \
	fi

# The image is vocab-free — building needs no data/ inputs at all.
build: ## Build the omop-db image (vocab-free; needs no data)
	$(build_compose) build

# Docker creates a missing bind-mount source itself — as root — so a build stack
# started before anything else touched volumes/ leaves volumes/ and
# volumes/Trust_<N>/ root-owned, which the invoking user can then neither reuse nor
# remove. Create the sources as the invoking user first; postgres
# still chowns db_data itself to uid 999 at init, only the parents need to be
# ours. A parent we cannot write to fails loudly here rather than one target
# later, with the fix spelled out.
ensure-build-volumes: check-num-trusts
	@for d in volumes $(addprefix volumes/Trust_,$(shell seq 1 $(NUM_TRUSTS))); do \
		if [ -e "$$d" ] && [ ! -w "$$d" ]; then \
			echo "❌ $$d exists but is not writable by $$(id -un) — created by Docker as root?"; \
			echo "   Fix: docker run --rm -v \"$$(pwd)/volumes:/v\" alpine sh -c 'chown $$(id -u):$$(id -g) /v /v/Trust_*'"; \
			exit 1; \
		fi; \
	done
	@mkdir -p $(addsuffix /db_data,$(addprefix volumes/Trust_,$(shell seq 1 $(NUM_TRUSTS))))

up-build: check-build-env build ensure-build-volumes ## Start the build stack's databases (.env.build)
	$(build_compose) up -d omop-db-trust1 omop-db-trust2

down-build: ## Stop the build stack
	$(build_compose) down --remove-orphans

# Primary source for the core vocab: the org S3 bucket (same bundle the private
# repo used; see README "The core vocabulary bundle" for its contents). All
# stages land in temp paths and rename on success, so a failed/interrupted
# download or extraction is never mistaken for a present bundle on the next run.
fetch-vocab-core: ## Fetch the core vocabulary bundle into data/ (skips if present)
	@if [ -d "data/$(VOCAB_CORE_BUNDLE)" ]; then \
		echo "data/$(VOCAB_CORE_BUNDLE) already present — skipping."; \
	else \
		if [ -z "$(VOCAB_S3_BUCKET)" ]; then \
			echo "❌ VOCAB_S3_BUCKET is not set — name the bucket holding vocab/$(VOCAB_CORE_BUNDLE).zip."; \
			echo "   Without bucket access, self-serve the bundle from OHDSI Athena — see README."; \
			exit 1; \
		fi; \
		if ! command -v aws > /dev/null 2>&1 || ! aws sts get-caller-identity > /dev/null 2>&1; then \
			echo "❌ AWS CLI access unavailable (needed for s3://$(VOCAB_S3_BUCKET)/vocab/)."; \
			echo "   Without bucket access, self-serve the bundle from OHDSI Athena — see README."; \
			exit 1; \
		fi; \
		mkdir -p data; \
		echo "⬇️  Downloading s3://$(VOCAB_S3_BUCKET)/vocab/$(VOCAB_CORE_BUNDLE).zip ..."; \
		if ! aws s3 cp "s3://$(VOCAB_S3_BUCKET)/vocab/$(VOCAB_CORE_BUNDLE).zip" "data/$(VOCAB_CORE_BUNDLE).zip.tmp"; then \
			rm -f "data/$(VOCAB_CORE_BUNDLE).zip.tmp"; \
			echo "❌ download failed — no core vocab bundle fetched"; \
			exit 1; \
		fi; \
		mv "data/$(VOCAB_CORE_BUNDLE).zip.tmp" "data/$(VOCAB_CORE_BUNDLE).zip"; \
		rm -rf "data/.$(VOCAB_CORE_BUNDLE).tmp"; \
		if ! unzip -q "data/$(VOCAB_CORE_BUNDLE).zip" -d "data/.$(VOCAB_CORE_BUNDLE).tmp"; then \
			rm -rf "data/.$(VOCAB_CORE_BUNDLE).tmp"; \
			echo "❌ unzip failed — delete data/$(VOCAB_CORE_BUNDLE).zip and re-run"; \
			exit 1; \
		fi; \
		mv "data/.$(VOCAB_CORE_BUNDLE).tmp" "data/$(VOCAB_CORE_BUNDLE)"; \
	fi

# The DICOM vocab (NEMA PS3, via DICOM2OMOP — Apache 2.0) is freely
# redistributable and fetched anonymously from the public HF dataset.
# Downloaded to a temp file and renamed on success, so a partial download is
# never mistaken for a present bundle on the next run. A zip already present is
# checked against the manifest; an extracted directory cannot be, and is used as it is.
fetch-vocab-dicom: ## Fetch the DICOM vocabulary into data/ (skips if present)
	@if [ -d "data/$(VOCAB_DICOM_BUNDLE)" ]; then \
		echo "data/$(VOCAB_DICOM_BUNDLE) already present — skipping."; \
	elif [ -f "data/$(VOCAB_DICOM_BUNDLE).zip" ]; then \
		uv run python -m omop_db_tools.dataset verify --revision $(HF_TRUST_DATA_REVISION) \
			--path-in-repo omop-vocab/$(VOCAB_DICOM_BUNDLE).zip "data/$(VOCAB_DICOM_BUNDLE).zip"; \
	else \
		mkdir -p data; \
		if ! curl -fSL -o "data/$(VOCAB_DICOM_BUNDLE).zip.tmp" "$(HF_TRUST_DATA_BASE)/omop-vocab/$(VOCAB_DICOM_BUNDLE).zip"; then \
			rm -f "data/$(VOCAB_DICOM_BUNDLE).zip.tmp"; \
			echo "❌ download failed — no DICOM vocab bundle fetched"; \
			exit 1; \
		fi; \
		if ! uv run python -m omop_db_tools.dataset verify --revision $(HF_TRUST_DATA_REVISION) \
			--path-in-repo omop-vocab/$(VOCAB_DICOM_BUNDLE).zip "data/$(VOCAB_DICOM_BUNDLE).zip.tmp"; then \
			rm -f "data/$(VOCAB_DICOM_BUNDLE).zip.tmp"; \
			exit 1; \
		fi; \
		mv "data/$(VOCAB_DICOM_BUNDLE).zip.tmp" "data/$(VOCAB_DICOM_BUNDLE).zip"; \
	fi

# --projects $(PROJECTS): fetch what seed-omop is about to load, not the default pair — a
# non-default project (brain_mri_project, prostate_project) otherwise fails validate_data_dir
# on a table that was never fetched.
fetch-dataset: ## Fetch the trust-data tables at HF_TRUST_DATA_REVISION into data/canonical
	uv run python -m omop_db_tools.dataset fetch --revision $(HF_TRUST_DATA_REVISION) --dest data/canonical --projects $(PROJECTS)

# Every fan-out below is `$(addprefix …,$(shell seq 1 $(NUM_TRUSTS)))`. `$(shell)`
# is expanded at parse time and make never fails on its exit status, so a
# NUM_TRUSTS of 0 — or a typo like `two` — yields ZERO prerequisites and the
# target "succeeds" having done nothing at all. That is indistinguishable from a
# real run to any wrapper script checking the exit code, and `make populate`
# would go on to fetch multi-GB bundles and load none of them. Guard first.
check-num-trusts:
	@case "$(NUM_TRUSTS)" in \
		''|*[!0-9]*) \
			echo "❌ NUM_TRUSTS must be a positive integer (got '$(NUM_TRUSTS)')"; \
			exit 1 ;; \
	esac; \
	if [ "$(NUM_TRUSTS)" -le 0 ]; then \
		echo "❌ NUM_TRUSTS must be a positive integer (got '$(NUM_TRUSTS)')"; \
		exit 1; \
	fi

# Populate every build database with its slice of the canonical dataset, then
# `make apply-constraints`. Constraints are deliberately NOT part of image init:
# loading data after applying them fails.
populate: ## Load every build database with its slice of the dataset, then apply the constraints
populate: check-num-trusts fetch-vocab-dicom fetch-dataset $(addprefix populate-trust-,$(shell seq 1 $(NUM_TRUSTS)))

populate-trust-%: check-build-env
	@if [ -z "$(OMOP_DB_PORT_TRUST_$*)" ]; then \
		echo "❌ OMOP_DB_PORT_TRUST_$* is not set — add it to $(BUILD_ENV_FILE) (and an omop-db-trust$* service to compose.yml)"; \
		exit 1; \
	fi
	./wait-for-postgres.sh $(OMOP_DB_PORT_TRUST_$*)
	@if [ "$(CORE_VOCAB)" = "1" ]; then \
		$(MAKE) fetch-vocab-core && \
		OMOP_DB_PORT=$(OMOP_DB_PORT_TRUST_$*) ./files/load_core_vocab.sh data/$(VOCAB_CORE_BUNDLE); \
	else \
		echo "⏭️  CORE_VOCAB=0 — skipping licensed core-vocabulary load (vocab-free)."; \
	fi
	OMOP_DB_PORT=$(OMOP_DB_PORT_TRUST_$*) uv run python -m omop_db_tools.load_dicom_vocab \
		--vocab-dir data/$(VOCAB_DICOM_BUNDLE)
	OMOP_DB_PORT=$(OMOP_DB_PORT_TRUST_$*) uv run python -m omop_db_tools.import_tables \
		--trust-index $* --num-trusts $(NUM_TRUSTS) --partition $(PARTITION) --data-dir data/canonical \
		--clean all

apply-constraints: ## Apply the OMOP foreign-key constraints to every build database
apply-constraints: check-num-trusts check-build-env $(addprefix apply-constraints-trust-,$(shell seq 1 $(NUM_TRUSTS)))

apply-constraints-trust-%:
	@echo "🔗 Applying OMOP CDM constraints (trust $*)..."
	$(build_compose) exec -T omop-db-trust$* psql -v ON_ERROR_STOP=1 -U $(OMOP_POSTGRES_USER) -d $(OMOP_POSTGRES_DB) -f /flip/omop/constraints.sql

# Push the already-built image to GHCR. Do `docker login ghcr.io` first if
# needed. Interactive confirmation: OMOP_DB_TAG defaults to :latest here, which
# CI otherwise publishes only from main (alongside :prod), so an unqualified
# push silently repoints the "newest release" pointer at a local build. No
# deployment path resolves :latest any more — the trust composes follow
# DOCKER_TAG, the Helm chart and the Ansible vocab-load play default to stag.
push: ## Push the built image to GHCR (asks first)
	@printf "About to push %s — continue? [y/N] " "$(GHCR_IMAGE):$(OMOP_DB_TAG)"; \
	read ans; \
	if [ "$$ans" != "y" ] && [ "$$ans" != "Y" ]; then echo "aborted"; exit 1; fi
	docker push $(GHCR_IMAGE):$(OMOP_DB_TAG)

# ─────────────────────────────────────────────────────────────────────────────
# Lint & tests (the populate tooling has no service container — all local uv)
# ─────────────────────────────────────────────────────────────────────────────

lint: local_lint ## make local_lint
mypy: local_mypy ## make local_mypy
local_lint: ## Ruff, on this host
	$(lint_command)
local_mypy: ## Mypy, on this host
	$(mypy_command)
# tests/test_load_core_vocab.sh is bash, not pytest: it drives files/load_core_vocab.sh
# with a stubbed psql, so it needs no Postgres and stays a unit test. It runs here
# rather than under pytest because pytest only collects tests/unit/.
local_test: ## Ruff, mypy, pytest with coverage, then the vocabulary loader's bash test
	$(lint_command) && $(mypy_command) && $(test_coverage_command) && bash tests/test_load_core_vocab.sh
unit_test: local_test ## make local_test
test: local_test ## make local_test

help: ## List this Makefile's described targets
	@grep -hE '^[a-zA-Z0-9_-]+:.*## ' $(firstword $(MAKEFILE_LIST)) | \
		awk 'BEGIN {FS = ":.*## "}; {printf "  make %-32s %s\n", $$1, $$2}'
