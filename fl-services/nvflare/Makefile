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
# FLARE FL service + network-provisioning targets — build, provision (startup
# kits), standalone run, and the S3 kit upload (FL services only, no central hub /
# trusts). Everything FLARE lives in this tree: the project YAMLs
# (net-*_project_*.yml), the provisioning scripts/, and the gitignored
# workspace-{dev,stag,prod}/ output all sit beside this Makefile. The root Makefile
# forwards build-fl here by FL_BACKEND; every other target is invoked directly
# (make -C fl-services/nvflare <target>). Flower's equivalent is fl-services/flower/Makefile.

REPO_ROOT := $(abspath $(dir $(lastword $(MAKEFILE_LIST)))/../..)

# Load the env file selected by HUB (dev by default), exactly as the root Makefile
# does, so compose + the provisioning targets see the dev vars (FL_API_PORT,
# LOG_LEVEL, NET_ENDPOINTS, FL_PORT, …) and, with HUB=stag|prod, the upload vars
# (AICENTRE_BUCKET_NAME, FLARE_KIT_DATE) used by upload-kits-to-s3.
READS_HUB_ENV_FILE := yes
include $(REPO_ROOT)/deploy/env_mode.mk
# MAIN_ENV_FILE is a bare filename in the repo root, as everywhere else; a second instance passes its own.
MAIN_ENV_FILE ?= $(ENV_FILE_NAME)
MAIN_ENV_PATH := $(REPO_ROOT)/$(MAIN_ENV_FILE)
ifneq ("$(wildcard $(MAIN_ENV_PATH))","")
include $(MAIN_ENV_PATH)
export $(shell sed -n 's/^[[:space:]]*\([A-Za-z_][A-Za-z0-9_]*\)=.*/\1/p' $(MAIN_ENV_PATH))
endif
include $(REPO_ROOT)/deploy/fl_backend.mk

DEV_COMPOSE := DOCKER_FL_TAG=$(FL_BUILD_TAG) docker compose -f $(REPO_ROOT)/fl-services/nvflare/compose.dev.yml
LOCAL_DEV ?= false
NET_NUMBER ?= 1

# Network provisioning lives under provision/ beside this Makefile, so recipes use
# paths relative to fl-services/nvflare/ (no repo-root cd): the scripts read the
# provision/net-*_project_*.yml definitions and write the gitignored
# provision/workspace-{dev,stag,prod}/ output, and provision-network.sh invokes
# `uv run --project fl-api-base` (the colocated uv project that declares nvflare).
PROVISION          := provision
SCRIPTS            := $(PROVISION)/scripts
DEV_WORKSPACE_DIR  ?= $(PROVISION)/workspace-dev
STAG_WORKSPACE_DIR ?= $(PROVISION)/workspace-stag
PROD_WORKSPACE_DIR ?= $(PROVISION)/workspace-prod
STAG_NUM_CLIENTS   ?= 50
PROD_NUM_CLIENTS   ?= 500

.PHONY: build provision provision-2-nets provision-add-client provision-add-client-stag provision-add-client-prod provision-stag provision-prod apply-kit-defaults upload-kits-to-s3 up down submit

# Build the FLARE images, tagged $(FL_BUILD_TAG) (:dev unless DOCKER_FL_TAG is given). fl-base must build first, in its own invocation:
# a plain `FROM flare-fl-base` in the derived Dockerfiles is invisible to Compose's
# build graph, so a single `compose build` would build them against a stale base.
build: ## Build the FLARE images at :dev (or DOCKER_FL_TAG)
	@echo "🛠️  Building flare-fl-base:$(FL_BUILD_TAG) (LOCAL_DEV=$(LOCAL_DEV))..."
	LOCAL_DEV=$(LOCAL_DEV) $(DEV_COMPOSE) --profile build-only build fl-base
	@echo "🛠️  Building flare-fl-{server,api,client}:$(FL_BUILD_TAG)..."
	LOCAL_DEV=$(LOCAL_DEV) $(DEV_COMPOSE) build fl-server flip-fl-api fl-client-1

# Dev: provision net-<NET_NUMBER> startup kits into DEV_WORKSPACE_DIR (gitignored),
# where the dev compose mounts expect them.
# FLARE writes every private key 0600. The FL server and clients run as the host uid in
# dev and read theirs as owner, but the FL API runs as the image's user, so its admin key
# is opened to the provisioning user's group and the container joins that group (group_add
# in deploy/compose/compose.development.nvflare.yml) — the 640 + group_add Flower's dev SuperNodes
# use (FLIP#1384). The root `make up` checks the key still matches.
FL_API_ADMIN_KEY = $(DEV_WORKSPACE_DIR)/net-$(NET_NUMBER)/services/flip-fl-api-net-$(NET_NUMBER)/startup/client.key
provision: ## Provision net NET_NUMBER's dev kits and FL API admin key
	$(SCRIPTS)/provision-network.sh $(PROVISION)/net-$(NET_NUMBER)_project_dev.yml $(NET_NUMBER) $(DEV_WORKSPACE_DIR)
	@test -f $(FL_API_ADMIN_KEY) || { echo "❌ Provisioning produced no FL API admin key at $(FL_API_ADMIN_KEY)" \
		"(check the admin participant in $(PROVISION)/net-$(NET_NUMBER)_project_dev.yml)" >&2; exit 1; }
	chgrp $$(id -g) $(FL_API_ADMIN_KEY)
	chmod 640 $(FL_API_ADMIN_KEY)

provision-2-nets: ## make provision for net 1, then net 2
	$(MAKE) provision NET_NUMBER=1
	$(MAKE) provision NET_NUMBER=2

# Stag/prod: over-provision spare client kit slots (FLIP#626). The committed
# net-<NET_NUMBER>_project_<env>.yml holds a single client template, which
# generate-project-yaml.sh clones into Trust_1 .. Trust_<N> before provisioning into
# the gitignored {STAG,PROD}_WORKSPACE_DIR. N defaults to 50 (stag) / 500 (prod);
# override e.g. `make -C fl-services/nvflare provision-prod PROD_NUM_CLIENTS=512`.
provision-stag: ## Provision net NET_NUMBER for staging, STAG_NUM_CLIENTS spare slots (FLIP#626)
	$(SCRIPTS)/generate-project-yaml.sh $(PROVISION)/net-$(NET_NUMBER)_project_stag.yml $(STAG_NUM_CLIENTS) $(STAG_WORKSPACE_DIR)/net-$(NET_NUMBER)_project.generated.yml
	$(SCRIPTS)/provision-network.sh $(STAG_WORKSPACE_DIR)/net-$(NET_NUMBER)_project.generated.yml $(NET_NUMBER) $(STAG_WORKSPACE_DIR)

provision-prod: ## Provision net NET_NUMBER for production, PROD_NUM_CLIENTS spare slots
	$(SCRIPTS)/generate-project-yaml.sh $(PROVISION)/net-$(NET_NUMBER)_project_prod.yml $(PROD_NUM_CLIENTS) $(PROD_WORKSPACE_DIR)/net-$(NET_NUMBER)_project.generated.yml
	$(SCRIPTS)/provision-network.sh $(PROD_WORKSPACE_DIR)/net-$(NET_NUMBER)_project.generated.yml $(NET_NUMBER) $(PROD_WORKSPACE_DIR)

# Add ONE client to an already-provisioned net via the official `nvflare provision
# --add_client` flag. It signs the new kit with the network's existing root CA (read
# from the preserved state/) and leaves every already-onboarded participant's files
# untouched — no workspace wipe, no CA rotation, no fleet-wide redeploy (contrast the
# `provision*` targets, which re-mint the whole net). Over-provisioning (FLIP#626)
# stays the default; reach for this when the spare slot pool runs dry, or for ad-hoc
# dev adds. CLIENT_NAME is the new slot, e.g. Trust_3. The -stag/-prod variants target
# the matching base project YAML + workspace, mirroring provision / provision-{stag,prod}.
CLIENT_NAME ?=
provision-add-client: ## Add one dev client to an existing net: CLIENT_NAME=<Trust_N>
	@[ -n "$(CLIENT_NAME)" ] || { echo "❌ CLIENT_NAME required (e.g. CLIENT_NAME=Trust_3)"; exit 1; }
	$(SCRIPTS)/add-client.sh $(NET_NUMBER) $(CLIENT_NAME) $(PROVISION)/net-$(NET_NUMBER)_project_dev.yml $(DEV_WORKSPACE_DIR)

provision-add-client-stag: ## Add one staging client to an existing net: CLIENT_NAME=<Trust_N>
	@[ -n "$(CLIENT_NAME)" ] || { echo "❌ CLIENT_NAME required (e.g. CLIENT_NAME=Trust_51)"; exit 1; }
	$(SCRIPTS)/add-client.sh $(NET_NUMBER) $(CLIENT_NAME) $(PROVISION)/net-$(NET_NUMBER)_project_stag.yml $(STAG_WORKSPACE_DIR)

provision-add-client-prod: ## Add one production client to an existing net: CLIENT_NAME=<Trust_N>
	@[ -n "$(CLIENT_NAME)" ] || { echo "❌ CLIENT_NAME required (e.g. CLIENT_NAME=Trust_501)"; exit 1; }
	$(SCRIPTS)/add-client.sh $(NET_NUMBER) $(CLIENT_NAME) $(PROVISION)/net-$(NET_NUMBER)_project_prod.yml $(PROD_WORKSPACE_DIR)

# Upload the provisioned FLARE participant kits to S3 under the FLARE_KIT_DATE prefix
# the deploy flow pulls from (deploy/aws Makefile `provision-local-trust`,
# which reads s3://$(AICENTRE_BUCKET_NAME)/fl-flare-participant-kits/$(FLARE_KIT_DATE)/
# net-N/services/<slot>/). Run with HUB=stag|prod so AICENTRE_BUCKET_NAME + FLARE_KIT_DATE
# load from the matching .env. A dry run until DRY_RUN=0. The
# workspace follows ENV_CLASS whatever the network mode (same FQDN + CA by design, FLIP#749).
# state/ holds the root CA's private key, so it goes to its own prefix, which no ECS task
# role can read, never among the kits.
FL_KIT_WORKSPACE := $(if $(filter prod,$(ENV_CLASS)),$(PROD_WORKSPACE_DIR),$(STAG_WORKSPACE_DIR))
FL_KIT_S3 = s3://$(AICENTRE_BUCKET_NAME)/fl-flare-participant-kits/$(FLARE_KIT_DATE)/net-$(NET_NUMBER)
FL_CA_STATE_S3 = s3://$(AICENTRE_BUCKET_NAME)/fl-flare-ca-state/$(FLARE_KIT_DATE)/net-$(NET_NUMBER)
# A dry run unless asked to upload, and whenever anything asks for a preview. DRY_RUN=0 (false, no) uploads when
# given on the command line: one left exported in a shell, as staging-power.sh's DRY_RUN=false would be, does not
# start a sync --delete. DRYRUN= (empty), the older spelling, still uploads, with a notice; DRYRUN=--dryrun previews.
_CLI_DRY_RUN = $(if $(filter command line,$(origin DRY_RUN)),$(DRY_RUN))
_EMPTY_DRYRUN = $(if $(filter undefined,$(origin DRYRUN)),,$(if $(DRYRUN),,yes))
_UPLOAD_ASKED = $(or $(filter 0 false no,$(_CLI_DRY_RUN)),$(_EMPTY_DRYRUN))
_PREVIEW_ASKED = $(or $(filter-out 0 false no,$(_CLI_DRY_RUN)),$(filter --dryrun,$(DRYRUN)))
S3_DRYRUN = $(if $(_UPLOAD_ASKED),$(if $(_PREVIEW_ASKED),--dryrun),--dryrun)
# A real upload refuses to delete anything in S3 unless ALLOW_S3_DELETE=1 (FLIP#2565): it is for a net's first upload.
REFUSE_S3_DELETE = $(REPO_ROOT)/deploy/aws/scripts/refuse-s3-sync-delete.sh
upload-kits-to-s3: ## Upload net-NET_NUMBER's kits and CA state to S3 (HUB=stag|prod; a dry run until DRY_RUN=0)
	@[ "$(origin DRYRUN)" = undefined ] || echo "ℹ️  DRYRUN is deprecated: DRY_RUN=0 uploads, DRY_RUN=1 previews."
	@[ -n "$(AICENTRE_BUCKET_NAME)" ] || { echo "❌ AICENTRE_BUCKET_NAME not set — run with HUB=stag|prod"; exit 1; }
	@[ -n "$(FLARE_KIT_DATE)" ] || { echo "❌ FLARE_KIT_DATE not set — run with HUB=stag|prod"; exit 1; }
	@echo "⬆️  Uploading FLARE kits (net-$(NET_NUMBER), $(FL_KIT_WORKSPACE)) → $(FL_KIT_S3), CA state → $(FL_CA_STATE_S3) $(S3_DRYRUN)"
	$(if $(S3_DRYRUN),,$(REFUSE_S3_DELETE) ./$(FL_KIT_WORKSPACE)/net-$(NET_NUMBER) $(FL_KIT_S3) --exclude "state/*")
	aws s3 sync ./$(FL_KIT_WORKSPACE)/net-$(NET_NUMBER) $(FL_KIT_S3) --delete --exclude "state/*" $(S3_DRYRUN)
	$(if $(S3_DRYRUN),,$(REFUSE_S3_DELETE) ./$(FL_KIT_WORKSPACE)/net-$(NET_NUMBER)/state $(FL_CA_STATE_S3))
	aws s3 sync ./$(FL_KIT_WORKSPACE)/net-$(NET_NUMBER)/state $(FL_CA_STATE_S3) --delete $(S3_DRYRUN)

# Set FLIP's kit defaults (provision/flip_kit_builder.py: the site authorization policy, the foreground
# start.sh) in the kits a net ALREADY has, for a network provisioned before a default changed.
# Certificates and keys are not touched, so no trust is re-enrolled. Development workspace unless
# HUB=stag|prod. A deployed net then needs the kits uploaded (upload-kits-to-s3) and re-staged at each
# site: see README.md, "Site authorization policy".
apply-kit-defaults: ## Apply FLIP's current kit defaults to a net's existing kits; certificates untouched
	PYTHONPATH=$(PROVISION) uv run --project fl-api-base python -m flip_kit_builder \
		$(if $(IS_DEPLOYED),$(FL_KIT_WORKSPACE),$(DEV_WORKSPACE_DIR))/net-$(NET_NUMBER)/services

# Standalone FL services for one net (fl-server + fl-api + 2 clients), no hub/trusts.
# Needs `make provision` first; runs on the local :$(FL_BUILD_TAG) images.
up: ## Standalone FL services for one net (fl-server, fl-api, 2 clients); needs make provision
	NET_NUMBER=$(NET_NUMBER) $(DEV_COMPOSE) up --remove-orphans

down: ## Stop the standalone FL services
	$(DEV_COMPOSE) down --remove-orphans

# FLARE standalone job submission is intentionally NOT wired: it goes through the
# FLARE admin API (provisioned admin kit), not a simple HTTP POST like Flower's
# submit. Use the simulator harness for standalone FLARE jobs rather than faking
# a success here.
submit: ## Not wired for FLARE: says to run the job in the simulator instead
	@echo "⚠️  FLARE standalone 'submit' is not wired (admin-API based, unlike Flower's HTTP submit)."
	@echo "    Run FLARE jobs standalone via the simulator: make -C fl-tutorials run-tutorial TUTORIAL=<name>"
	@exit 1

help: ## List this Makefile's described targets
	@grep -hE '^[a-zA-Z0-9_-]+:.*## ' $(firstword $(MAKEFILE_LIST)) | \
		awk 'BEGIN {FS = ":.*## "}; {printf "  make %-32s %s\n", $$1, $$2}'
