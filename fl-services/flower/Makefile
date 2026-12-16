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
# Flower FL service targets — build, provision (TLS certs), and standalone run
# (insecure `up` / secure `up-secure` + `submit`). The root Makefile forwards
# build-fl here by FL_BACKEND; the run/provision/
# submit targets are invoked here directly (make -C fl-services/flower <target>), which
# is where Flower FL deployments are tested. The central-hub multi-net topology is the
# separate deploy/compose/compose.development.flower.yml (driven by the root `make up`).

REPO_ROOT := $(abspath $(dir $(lastword $(MAKEFILE_LIST)))/../..)

# Load the env file selected by HUB (dev by default), exactly as
# fl-services/nvflare/Makefile does — with HUB=stag|prod this brings in the upload
# vars (AICENTRE_BUCKET_NAME, FLOWER_KIT_DATE) used by upload-creds-to-s3.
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

# Run container processes under the host's group so bind-mounted files (owned by the
# host user) stay writable. compose reads ${DOCKER_GID} in each service's group_add.
export DOCKER_GID := $(shell id -g)

DEV_COMPOSE      := DOCKER_FL_TAG=$(FL_BUILD_TAG) docker compose -f $(REPO_ROOT)/fl-services/flower/compose.dev.yml
SECURE_COMPOSE   := DOCKER_FL_TAG=$(FL_BUILD_TAG) docker compose -f $(REPO_ROOT)/fl-services/flower/compose.secure.yml
PROVISION_SCRIPT := $(REPO_ROOT)/fl-services/flower/provision/scripts/generate-tls-certificates.sh
NET_NUMBER       ?= 1
APP              ?= xray_classification
# Host dir bind-mounted as /app/runs (Flower run state); gitignored.
export WORKING_DIR := $(REPO_ROOT)/fl-services/flower/runs

.PHONY: build provision provision-add-supernode upload-creds-to-s3 generate-tls-certificates-net-1 \
        up up-secure down submit check-env-readonly _ensure-dev-dirs

# Build the flower-* images, tagged $(FL_BUILD_TAG) (:dev unless DOCKER_FL_TAG is given). flwr-base builds first (own invocation) — a plain
# FROM flower-fl-base in the derived Dockerfiles is invisible to Compose's build graph.
build: ## Build the flower-* images at :dev (or DOCKER_FL_TAG)
	@echo "🛠️  Building flower-fl-base:$(FL_BUILD_TAG)..."
	$(DEV_COMPOSE) --profile build-only build flwr-base
	@echo "🛠️  Building flower-{fl-api,superlink,supernode,fleet-proxy}:$(FL_BUILD_TAG)..."
	$(DEV_COMPOSE) build fl-api superlink supernode-1
	$(SECURE_COMPOSE) build fleet-proxy

# Assert that the user apps run as cannot write the images' import path (FLIP#1573). CI runs the
# same script per image, after each build and before the push; this is the local equivalent over the
# images `build` just produced. Only the images that execute app code are checked: the fleet proxy
# ships no interpreter and the FL API image runs FLIP's own service code only.
check-env-readonly: ## Check the built images' import path is read-only to the app user (FLIP#1573)
	@bash $(REPO_ROOT)/fl-services/flower/scripts/check_image_env_readonly.sh \
		flower-fl-base:$(FL_BUILD_TAG) \
		flower-superlink:$(FL_BUILD_TAG) \
		flower-supernode:$(FL_BUILD_TAG)

# How many SuperNode credentials a provisioning run mints. Defaults to the size of
# FL_KIT_SLOT_NAMES, the dev slot pool, so a dev kit covers every slot the hub can hand
# out: a trust staged into slot N fetches keys/supernode_credentials_N, and the
# FLARE-side staging guard fails loudly when its slot's material is missing. A stag/prod
# env file names no pool (its keys are the pool), so pass NUM_SUPERNODES for a first kit.
# A re-run regenerates the CA and invalidates every node already holding credentials,
# so a deployed kit grows through provision-add-supernode below instead (on a stag/prod
# hub: `make -C deploy/aws add-fl-kits`). FL_KIT_SLOT_NAMES is a JSON
# list, so count its entries by turning the separators into word breaks; a dev env
# that names no pool falls back to generate_creds.py's own default of 2. Override
# explicitly with NUM_SUPERNODES=<n>.
COMMA := ,
SLOT_COUNT := $(words $(subst $(COMMA), ,$(FL_KIT_SLOT_NAMES)))
NUM_SUPERNODES ?= $(if $(filter 0,$(SLOT_COUNT)),2,$(SLOT_COUNT))

# Provision per-net TLS certs + SuperNode keys → fl-services/flower/provision/creds/net-<N>.
provision: ## TLS certificates and SuperNode keys for net NET_NUMBER, into provision/creds/net-<N>
	@FLOWER_NUM_SUPERNODES=$(NUM_SUPERNODES) bash $(PROVISION_SCRIPT) net-$(NET_NUMBER)

# Mint one more SuperNode key pair, supernode_credentials_<KEY_NUMBER>{,.pub}, into
# <OUT_DIR>/keys (FLIP#1942). A SuperNode key is not signed by the CA, so the CA, the
# server certificate and every key already handed out are untouched: nvflare's
# provision-add-client. deploy/aws/scripts/add_fl_kits_flower.sh drives it.
provision-add-supernode: ## One more SuperNode key pair: KEY_NUMBER=<n> OUT_DIR=<dir> (FLIP#1942)
	@[ -n "$(KEY_NUMBER)" ] && [ -n "$(OUT_DIR)" ] || { echo "❌ KEY_NUMBER=<n> and OUT_DIR=<dir> are required"; exit 1; }
	@mkdir -p "$(OUT_DIR)" && cd "$(OUT_DIR)" && \
		uv run --no-project --with cryptography $(dir $(PROVISION_SCRIPT))generate_creds.py --add-supernode $(KEY_NUMBER)

# Upload provisioned Flower creds for one net to S3, where the ECS EFS
# provisioning task syncs them onto the hub's EFS (deploy/aws/
# ecs_efs_provision.tf; FLIP#566). Mirrors nvflare's upload-kits-to-s3.
# For a hub deployment the server cert must carry the ECS hostnames — e.g.:
#   FLOWER_EXTRA_SERVER_SANS="fl-server-net-1.flip.local,fl.stag.flip.aicentre.co.uk" \
#     make provision NET_NUMBER=1
#   make upload-creds-to-s3 NET_NUMBER=1 HUB=stag DRY_RUN=0
# For a NEW kit date only: `--delete` removes every key add-fl-kits put under a live one.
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
upload-creds-to-s3: ## Upload net-NET_NUMBER's creds to the kit bucket (HUB=stag|prod; a dry run until DRY_RUN=0)
	@[ "$(origin DRYRUN)" = undefined ] || echo "ℹ️  DRYRUN is deprecated: DRY_RUN=0 uploads, DRY_RUN=1 previews."
	@[ -n "$(AICENTRE_BUCKET_NAME)" ] || { echo "❌ AICENTRE_BUCKET_NAME not set — run with HUB=stag|prod"; exit 1; }
	@[ -n "$(FLOWER_KIT_DATE)" ] || { echo "❌ FLOWER_KIT_DATE not set — add it to the env file (e.g. 20260811)"; exit 1; }
	@echo "⬆️  Uploading Flower creds (net-$(NET_NUMBER)) → s3://$(AICENTRE_BUCKET_NAME)/fl-flower-participant-kits/$(FLOWER_KIT_DATE)/net-$(NET_NUMBER) $(S3_DRYRUN)"
	$(if $(S3_DRYRUN),,$(REFUSE_S3_DELETE) ./provision/creds/net-$(NET_NUMBER) s3://$(AICENTRE_BUCKET_NAME)/fl-flower-participant-kits/$(FLOWER_KIT_DATE)/net-$(NET_NUMBER) --exclude "certificates/ca.key")
	aws s3 sync ./provision/creds/net-$(NET_NUMBER) s3://$(AICENTRE_BUCKET_NAME)/fl-flower-participant-kits/$(FLOWER_KIT_DATE)/net-$(NET_NUMBER) --delete --exclude "certificates/ca.key" $(S3_DRYRUN)
# Deprecated: the same as `make provision NET_NUMBER=1`, which it runs.
generate-tls-certificates-net-1: ## Deprecated: make provision NET_NUMBER=1
	@echo "ℹ️  generate-tls-certificates-net-1 is now: make provision NET_NUMBER=1" >&2
	@$(MAKE) --no-print-directory provision NET_NUMBER=1

# Ensure the runs dir + placeholder dev-data mounts exist so `up` doesn't fail on the
# bind mounts. Override DEV_IMAGES_DIR / DEV_DATAFRAME to run against real tutorial data.
_ensure-dev-dirs:
	@mkdir -p $(WORKING_DIR) /tmp/flwr-dev-images && chmod 777 $(WORKING_DIR) && touch /tmp/flwr-dev-dataframe.csv

# Standalone INSECURE FL stack (1 SuperLink + 2 SuperNodes + fl-api), no hub/trusts.
up: _ensure-dev-dirs ## Standalone INSECURE stack (SuperLink, 2 SuperNodes, fl-api); no hub or trusts
	$(DEV_COMPOSE) -p flwr up --remove-orphans

# Standalone SECURE (TLS + SuperNode auth) stack. Needs `make provision` first, and FL_API_KEY:
# an fl-api with no key answers every route but /health 401, `make submit` included.
up-secure: _ensure-dev-dirs ## Standalone SECURE stack (TLS + SuperNode auth); needs make provision and FL_API_KEY
	@if [ -z "$(FL_API_KEY)" ]; then \
		echo "❌ FL_API_KEY is not set: the fl-api would refuse every run. Pass FL_API_KEY=<any value>, or set it in $(MAIN_ENV_FILE)."; \
		exit 1; \
	fi
	@if [ ! -f "$(REPO_ROOT)/fl-services/flower/provision/creds/net-$(NET_NUMBER)/certificates/ca.crt" ]; then \
		echo "❌ Flower TLS certs (net-$(NET_NUMBER)) not found. Run 'make provision NET_NUMBER=$(NET_NUMBER)' first."; \
		exit 1; \
	fi
	$(SECURE_COMPOSE) -p flwr up --remove-orphans

down: ## Stop the standalone stack and DELETE its volumes (down -v)
	$(DEV_COMPOSE) -p flwr down -v --remove-orphans

# Submit a tutorial folder to the running stack (no published host port): exec into fl-api
# and POST to its loopback API (the image ships Python, not curl). Usage: make submit APP=<folder>.
# By name → /submit_tutorial, which runs the folder's pyproject.toml values, not its app/config.toml
# (FLIP#1432); /submit_run is UUID-only (flip-api's production model_id path).
submit: ## Submit a tutorial folder to the running standalone stack: APP=<folder>
	$(DEV_COMPOSE) -p flwr exec -T fl-api \
		python -c "import urllib.request as u; print(u.urlopen(u.Request('http://localhost:8000/submit_tutorial/$(APP)', method='POST', headers={'X-FL-API-Key': '$(FL_API_KEY)'})).read().decode())"

help: ## List this Makefile's described targets
	@grep -hE '^[a-zA-Z0-9_-]+:.*## ' $(firstword $(MAKEFILE_LIST)) | \
		awk 'BEGIN {FS = ":.*## "}; {printf "  make %-32s %s\n", $$1, $$2}'
