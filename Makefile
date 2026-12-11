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

.PHONY: build build-fl clean clean-object-store reset up down up-no-trust up-trusts central-hub \
		check-onprem-trust \
		restart restart-fl restart-no-trust tests create-networks remove-networks recreate-networks \
		check-aws-access generate-fl-api-key generate-flower-hub-secrets generate-keycloak-secrets generate-xnat-credentials _check-compose-project-owner \
		generate-dev-secrets _check-env-placeholders \
		register-trust register-trusts rotate-trust-keys new-trust _wait-for-hub _refuse-deployed-hub _check-revoke-old integration_test \
		sync-trust-kit sync-trust-kits lock checkov-lint tflint-lint mirror-images aws-diagram \
		deploy-trust-k8s undeploy-trust-k8s help \
		up-onprem-trust down-onprem-trust upgrade-onprem-trust onboard-onprem-trust \
		demo-video demo-users seed-demo-projects reset-keycloak \
		_release-tag release-prepare release-instance release-verify release-preflight release-gates release-record release-main-check

# What HUB means — ENV, __DCKR_SUFFIX and the env-file name — is derived once in
# deploy/env_mode.mk, shared with every other Makefile that reads HUB. The kit-file
# targets here (new-trust, sync-trust-kit[s]) name trust/.env.<CODE>.$(ENV), the same
# name the AWS Makefile and register-trusts.sh use; KIT= finds a kit under its
# pre-FLIP#1479 name too (env_mode.mk's kit_file). The hub env-file check runs for every
# goal but the on-prem trust verbs, which read only the trust's kit.
READS_HUB_ENV_FILE := $(if $(MAKECMDGOALS),$(filter-out help help-dev up-onprem-trust down-onprem-trust upgrade-onprem-trust onboard-onprem-trust check-onprem-trust deploy-trust-k8s undeploy-trust-k8s,$(MAKECMDGOALS)),yes)
include deploy/env_mode.mk
MAIN_ENV_FILE=$(ENV_FILE_NAME)

# Print which environment files are being used
# Exported so `make -C flip-api` / `-C trust` resolve the SAME env file rather than
# hardcoding .env.development. That is what lets a second hub run from ONE checkout:
#     make up MAIN_ENV_FILE=.env.b.development
export MAIN_ENV_FILE
$(if $(READS_HUB_ENV_FILE),$(info Using MAIN_ENV_FILE: $(MAIN_ENV_FILE)))

# Replace environment variables by the values from the .env files.
# The sed extracts ONLY real assignments (`^KEY=`): a plain `sed 's/=.*//'` also
# emits commented-out lines like `# DOCKER_FL_REGISTRY=`, and a bare
# `export DOCKER_FL_REGISTRY` DEFINES it as empty (origin=file) — which silently
# defeats `DOCKER_FL_REGISTRY ?= $(DOCKER_REGISTRY)` in deploy/fl_backend.mk and
# leaves the FL images unprefixed (`flare-fl-server:stag` -> pull access denied).
ifneq ("$(wildcard $(MAIN_ENV_FILE))","")
include $(MAIN_ENV_FILE)
export $(shell sed -n 's/^[[:space:]]*\([A-Za-z_][A-Za-z0-9_]*\)=.*/\1/p' $(MAIN_ENV_FILE))
# Staging is the LZA staging account, whose env file names its VPC (the AWS Makefile requires
# LZA_VPC_NAME too). One without it is the retired self-contained account's .env.stag, and its
# values must not reach a kit (FLIP#1479).
ifneq ($(and $(READS_HUB_ENV_FILE),$(filter stag,$(ENV))),)
$(if $(strip $(LZA_VPC_NAME)),,$(error $(MAIN_ENV_FILE) sets no LZA_VPC_NAME: it is not the LZA staging hub's env file. A .env.stag left from the retired self-contained staging account must be deleted))
endif
endif

# A first `make up` in development makes the env file from the example and generates its secrets (FLIP#2492).
# Including a missing file that a rule can make has make run the rule and start again, so this same run reads
# the values. Only the default file and the goals that start the hub: a second instance's file
# (MAIN_ENV_FILE=...) needs its own ports and FLIP_INSTANCE, which the example cannot know.
ifeq ($(IS_DEPLOYED)$(wildcard $(MAIN_ENV_FILE))$(filter-out .env.development,$(MAIN_ENV_FILE)),)
ifneq ($(filter up up-no-trust central-hub,$(MAKECMDGOALS)),)
-include $(MAIN_ENV_FILE)
$(MAIN_ENV_FILE):
	@echo "📝 First run: creating $@ from .env.development.example"
	@cp .env.development.example $@
	@$(MAKE) --no-print-directory generate-dev-secrets
endif
endif

include deploy/fl_backend.mk
include deploy/instance.mk
include deploy/portable.mk

# Host gid for group_add on FL containers reading host-provisioned 640 certs/keys (dev).
export DOCKER_GID := $(shell id -g)

# Host uid for the `user:` override on the dev FL containers. The env-file export above
# covers a .env that carries UID, but bash and zsh keep UID as a shell variable and never
# export it, so a .env predating that line leaves make with no UID at all: compose then
# takes the literal `${UID:-1000}` default and every developer whose uid is not 1000 runs
# those containers as someone else, reaching the provisioned keys through group_add only
# rather than as their owner (FLIP#1320). `?=` so an explicit .env value still wins.
# trust/Makefile exports UID for the same reason.
UID ?= $(shell id -u)
export UID

COMMON_COMPOSE_FILE := deploy/compose/compose.$(__DCKR_SUFFIX).yml
FL_BACKEND_COMPOSE_FILE := deploy/compose/compose.$(__DCKR_SUFFIX).$(FL_BACKEND).yml

# Resolve FL_PROVISIONED_DIR / FL_JOBS_DIR (assigned in deploy/fl_backend.mk, which overrides
# any .env value; only the command line outranks it) to absolute paths against the repo
# root — see abs_or_relative_to in deploy/fl_backend.mk.
MAKEFILE_DIR := $(dir $(abspath $(firstword $(MAKEFILE_LIST))))
# In development `make up` provisions a missing FL net (FLIP#2492), into the backend's own workspace, which is
# where its provision target writes. A directory given on the command line is the caller's to fill.
FL_PROVISION_MISSING := $(if $(IS_DEPLOYED)$(filter command line,$(origin FL_PROVISIONED_DIR)),,1)
override FL_PROVISIONED_DIR := $(call abs_or_relative_to,$(FL_PROVISIONED_DIR),$(MAKEFILE_DIR))
override FL_JOBS_DIR := $(call abs_or_relative_to,$(FL_JOBS_DIR),$(MAKEFILE_DIR))
# The dev object store's data directory (FLIP#1291), bind-mounted into the RustFS
# container: one sub-directory per bucket — that is how RustFS defines a bucket — created
# by _ensure-object-store-dir before the store starts, the jobs/ idiom. Per instance
# (`<instance>-object-store`): two RustFS processes must never share a data directory.
# Exported so the compose sees the absolute path.
OBJECT_STORE_DIR ?= $(INSTANCE_PREFIX)object-store
ifeq ($(strip $(OBJECT_STORE_DIR)),)
$(error OBJECT_STORE_DIR is empty: set it to a directory (default object-store) or leave it unset)
endif
override OBJECT_STORE_DIR := $(call abs_or_relative_to,$(OBJECT_STORE_DIR),$(MAKEFILE_DIR))
# `clean-object-store` removes this directory, so it must never resolve to the checkout or
# to anything the checkout lives in (an empty or `.` value would otherwise resolve to the
# repo root through abs_or_relative_to).
ifneq ($(filter $(OBJECT_STORE_DIR) $(OBJECT_STORE_DIR)/%,$(MAKEFILE_DIR)),)
$(error OBJECT_STORE_DIR=$(OBJECT_STORE_DIR) is the checkout or a directory containing it; it must be a directory of its own)
endif
ifeq ($(OBJECT_STORE_DIR),/)
$(error OBJECT_STORE_DIR=/ is not a directory of its own)
endif
export OBJECT_STORE_DIR

export COMPOSE_BAKE=true
# --project-directory deploy: the compose files' relative paths, their .env lookup and the working_dir label
# _check-compose-project-owner compares all stay at deploy/, where the files lived before deploy/compose/ (FLIP#1438).
DOCKER_COMMAND=docker compose -p $(COMPOSE_PROJECT) --project-directory deploy -f $(COMMON_COMPOSE_FILE) -f $(FL_BACKEND_COMPOSE_FILE)
# FL_API_KEY is exported at parse time, before `up`'s generator can rewrite it,
# so `up`/`up-no-trust` re-read it from KEY_ENV_FILE when compose runs (FLIP#1501).
# The dev Keycloak's two secrets ride along for the same reason.
KEY_ENV_FILE = $(abspath $(or $(ENV_FILE),$(MAIN_ENV_FILE)))
read_key_env = $$(sed -n 's/^$1=//p' '$(KEY_ENV_FILE)' | head -n 1 | tr -d '\r')
FRESH_FL_API_KEY = FL_API_KEY="$(call read_key_env,FL_API_KEY)" \
	$(if $(IS_DEPLOYED),,$(foreach name,KEYCLOAK_ADMIN_PASSWORD KEYCLOAK_ADMIN_CLIENT_SECRET,$(name)="$(call read_key_env,$(name))"))
# The Flower hub's two secrets are re-read the same way (generate-flower-hub-secrets).
FRESH_FLOWER_HUB_SECRETS = $(foreach name,FLOWER_SUPEREXEC_SECRET FLOWER_SUPERVISOR_KEY,$(name)="$(call read_key_env,$(name))")

# UP_PULL_FLAGS controls the pull/build behaviour of the `up` targets.
#
# Default: repo-built services (flip-api + trust APIs + orthanc + omop-db) carry
# `pull_policy: always` in the dev compose, so they always pull from GHCR on
# their own. This flag only adds the global `--pull always` that keeps FL images
# fresh — and it's dropped when DOCKER_FL_REGISTRY is empty (local `:dev` FL
# images, e.g. flare-fl-server:dev), because docker can't pull a manifest that
# isn't published and `--pull always` would error.
#
# BUILD=true: rebuild the repo-built services from source instead of pulling.
# `--build` forces the build; `--pull missing` overrides the per-service
# `pull_policy: always` for this run so the fresh build isn't immediately
# re-pulled away, while still fetching any absent FL/infra image.
# BUILD reaches trust/ and trust/xnat/ through MAKEFLAGS: omop-db builds with the
# trust compose, and up-xnat builds the XNAT images and deploys them at :dev
# (or a command-line XNAT_TAG).
ifeq ($(BUILD),true)
UP_PULL_FLAGS=--build --pull missing
else ifneq ($(strip $(DOCKER_FL_REGISTRY)),)
UP_PULL_FLAGS=--pull always
else
UP_PULL_FLAGS=
endif

# Build the Docker images
# generate-keycloak-secrets: compose refuses every command, build and down included, while a
# `${VAR:?}` in the dev compose is unset, so a new or pre-existing checkout mints them first.
build: generate-keycloak-secrets
	@echo "🛠️ Building Docker images..."
	@echo "UI_PORT = $(UI_PORT)"
	$(FRESH_FLOWER_HUB_SECRETS) $(FRESH_FL_API_KEY) ${DOCKER_COMMAND} build --no-cache
	$(MAKE) -C trust build
	$(MAKE) -C trust/xnat build
	@echo "✅ Docker images built successfully!"

# Build the FL service images locally, tagged :dev (or DOCKER_FL_TAG given on the command
# line — FLIP#1605: :dev is daemon-wide, so an isolated instance builds its own tag), for iterating on fl-services/
# or the flip-utils `flip` package before pushing. The deploy compose pulls FL images from
# GHCR (DOCKER_FL_TAG), so they are NOT built by `make build`; this uses the build defs in
# fl-services/<backend>/compose.dev.yml. fl-base must build first, in its own invocation: a plain
# `FROM flare-fl-base` in the server/client/api Dockerfiles is invisible to Compose's build
# graph, so a single `compose build` would build the derived images against a stale base.
# fl-base's build-only profile keeps it out of `up`; the derived images pull it via BASE_REF.
# Then run the stack on the freshly-built images with:
#   make up DOCKER_FL_REGISTRY= DOCKER_FL_TAG=dev
# build-fl forwards to the selected backend's Makefile (fl-services/<backend>/Makefile),
# mirroring the fl-tutorials/ forwarder. Standalone FL run/provision/submit targets are
# deliberately NOT mirrored here — run them in the backend dir, which is where FL
# deployments are tested: make -C fl-services/<backend> {build,provision,up,down,submit}.
build-fl:
	@$(MAKE) -C fl-services/$(FL_BACKEND) build LOCAL_DEV=$(LOCAL_DEV)
	@echo "✅ FL :$(FL_BUILD_TAG) images built. Run them with: make up DOCKER_FL_REGISTRY= DOCKER_FL_TAG=$(FL_BUILD_TAG)"

# The dev UI container runs as root with flip-ui/ bind-mounted (FLIP#2493). Docker would create
# the mount point of its node_modules volume there root-owned, and the predev hook's redirect
# into public/js/window.js would do the same. Docker mounts over a directory that exists and a
# redirect keeps the owner of a file that does, so making both first keeps them yours. Only what
# is missing is made: a running UI is using both.
ensure_ui_paths = $(if $(IS_DEPLOYED),,@mkdir -p flip-ui/node_modules flip-ui/public/js && { [ -e flip-ui/public/js/window.js ] || : > flip-ui/public/js/window.js; })

# Run all services
# Pull/build behaviour is governed by $(UP_PULL_FLAGS): pulls fresh FL images
# when DOCKER_FL_REGISTRY is set, builds from source on BUILD=true, no-op otherwise.
up: _check-compose-project-owner _check-env-placeholders generate-fl-api-key generate-flower-hub-secrets generate-keycloak-secrets create-networks _ensure-fl-jobs-dir _ensure-object-store-dir _check-fl-provisioned
	@echo "🚢 Starting all services..."
	@echo "🚢 Starting central hub API services..."
	@echo "🧠 FL_BACKEND=$(FL_BACKEND) ($(FL_BACKEND_COMPOSE_FILE))"
	$(ensure_ui_paths)
	$(FRESH_FLOWER_HUB_SECRETS) $(FRESH_FL_API_KEY) ${DOCKER_COMMAND} up --remove-orphans -d $(UP_PULL_FLAGS)
	@echo "🔑 Registering trusts and writing kit files..."
	$(MAKE) register-trusts
	@echo "🚢 Starting trust services (each trust brings up its own XNAT)..."
	$(MAKE) -C trust up
	@echo "✅ All services started successfully!"

# Ensure jobs/<net> dirs exist with writable perms before starting containers,
# so Docker doesn't create them root-owned and lock out the fl-api container
# (which runs as a non-root `app` user).
#
# Net IDs come from NET_ENDPOINTS (the per-env single source of truth — prod
# has only net-1; dev has net-1 + net-2). A new net is just an NET_ENDPOINTS
# entry plus a compose service block; this target picks it up automatically.
# Both backends use jobs/<net>: Flower stores uploaded app bundles there; FLARE
# stages de-bundled evaluation checkpoints there for the fl-server to load from disk.
_ensure-fl-jobs-dir:
	@if [ "$(FL_BACKEND)" = "flower" ] || [ "$(FL_BACKEND)" = "nvflare" ]; then \
		command -v jq >/dev/null 2>&1 || { echo "❌ _ensure-fl-jobs-dir: jq not found on PATH; required to parse NET_ENDPOINTS" >&2; exit 1; }; \
		nets=$$(printf '%s' '$(NET_ENDPOINTS)' | jq -r 'keys_unsorted | join(" ")' 2>/dev/null) || nets=""; \
		if [ -z "$$nets" ]; then \
			echo "❌ _ensure-fl-jobs-dir: NET_ENDPOINTS is empty or unparseable; cannot derive net IDs" >&2; \
			exit 1; \
		fi; \
		mkdir -p jobs; \
		chmod 777 jobs; \
		for net in $$nets; do \
			mkdir -p jobs/$$net; \
			chmod 777 jobs/$$net; \
		done; \
	fi

# Fail fast when the selected backend's per-net credentials are missing (FLARE startup kits,
# Flower TLS certs) — delegated to scripts/check-fl-provisioned.sh (see that script for the
# why/how). In development it first provisions a missing net (FL_PROVISION_MISSING). Net IDs come
# from NET_ENDPOINTS (same source as _ensure-fl-jobs-dir).
# In development it also checks that the FLARE FL API can read its
# admin key through the host group (FL_API_KEY_GID, FLIP#1384).
_check-fl-provisioned:
	@FL_BACKEND='$(FL_BACKEND)' NET_ENDPOINTS='$(NET_ENDPOINTS)' FL_PROVISIONED_DIR='$(FL_PROVISIONED_DIR)' \
		FL_PROVISION_MISSING='$(FL_PROVISION_MISSING)' FL_API_KEY_GID='$(if $(filter development,$(ENV)),$(DOCKER_GID))' scripts/check-fl-provisioned.sh

# Refuse to drive the hub compose project when another checkout created its containers
# (FLIP#1227). Compose project names are global to the Docker daemon and this one is
# $(COMPOSE_PROJECT), plain `deploy` unless FLIP_INSTANCE is set, so a second checkout on the
# same host lands on the first one's stack and `up` recreates it from the wrong env file.
# Compose stamps each container with the deploy/ directory it was created from (the
# working_dir label); both sides are compared with symlinks resolved, an unlabelled container
# counts as foreign, and `ps -a` because a stopped stack still owns the name. The first
# prerequisite of every target here that drives the project. ALLOW_FOREIGN_PROJECT=1 skips
# it: deliberately not FORCE, which `up` hands on to generate-fl-api-key, where it
# rotates the key.
_check-compose-project-owner:
	@mine=$$(cd deploy && pwd -P); \
	others=$$(docker ps -a --filter "label=com.docker.compose.project=$(COMPOSE_PROJECT)" \
		--format '{{.Label "com.docker.compose.project.working_dir"}}' 2>/dev/null | sort -u | \
		while IFS= read -r dir; do \
			[ -n "$$dir" ] && [ "$$(cd "$$dir" 2>/dev/null && pwd -P)" = "$$mine" ] || echo "      $${dir:-<no working_dir label>}"; \
		done); \
	if [ -n "$$others" ] && [ "$(ALLOW_FOREIGN_PROJECT)" != 1 ]; then \
		echo "❌ Compose project '$(COMPOSE_PROJECT)' has containers created from another checkout:"; \
		echo "$$others"; \
		echo "   Acting on it from here would recreate or remove that checkout's stack."; \
		echo "   To run a second stack beside it, set FLIP_INSTANCE=<name> (and give it its own ports)."; \
		echo "   To hand the stack over, run 'make down' in that checkout first."; \
		echo "   ALLOW_FOREIGN_PROJECT=1 skips this check."; \
		exit 1; \
	fi

# Refuse an env file that still holds one of the example's <placeholders> (FLIP#2492): flip-api starts on one
# and fails later, at first use (AES_KEY_BASE64 with `Incorrect padding` when a trust first calls). Each key's
# last assignment is the one checked, as make and compose use the last; an indented, quoted or commented one counts.
_check-env-placeholders:
	@keys=$$(awk '{ sub(/^[[:space:]]+/, "") } /^[A-Za-z_][A-Za-z0-9_]*=/ { i = index($$0, "="); x = substr($$0, i + 1); \
		sub(/[[:space:]]+#.*$$/, "", x); gsub(/^["\047]|["\047][[:space:]]*$$/, "", x); v[substr($$0, 1, i - 1)] = x } \
		END { for (k in v) if (v[k] ~ /^<.*>[[:space:]]*$$/) print k }' '$(KEY_ENV_FILE)' | sort | tr '\n' ' '); \
	[ -z "$$keys" ] || { \
		echo "❌ $(KEY_ENV_FILE) still has the example's placeholder for: $$keys"; \
		echo "   Set them. In development, make generate-dev-secrets fills POSTGRES_PASSWORD, AES_KEY_BASE64"; \
		echo "   and ADMIN_USER_PASSWORD; on a running stack, a new ADMIN_USER_PASSWORD needs make reset-keycloak."; \
		exit 1; }

# Minimal $(MAKE) up
up-no-trust: _check-compose-project-owner _check-env-placeholders generate-fl-api-key generate-flower-hub-secrets generate-keycloak-secrets create-networks _ensure-fl-jobs-dir _ensure-object-store-dir _check-fl-provisioned
	@echo "🚢 Starting central hub API services..."
	@echo "🧠 FL_BACKEND=$(FL_BACKEND) ($(FL_BACKEND_COMPOSE_FILE))"
	$(ensure_ui_paths)
	$(FRESH_FLOWER_HUB_SECRETS) $(FRESH_FL_API_KEY) ${DOCKER_COMMAND} up --remove-orphans -d $(UP_PULL_FLAGS)

up-trusts: create-networks
	@echo "🔑 Registering trusts and writing kit files (hub must already be up)..."
	$(MAKE) register-trusts
	@echo "🚢 Starting Trust services (each trust brings up its own XNAT)..."
	$(MAKE) -C trust up
	@echo "✅ Trust services started successfully!"

up-trust-ec2: create-networks
	@echo "🚢 Starting Trust services..."
	$(MAKE) -C trust up-trust-ec2 KIT=$(KIT) HUB=${HUB}
	@echo "✅ Trust services started successfully!"

central-hub: _check-compose-project-owner _check-env-placeholders generate-keycloak-secrets create-networks-centralhub _ensure-object-store-dir
	$(MAKE) -C flip-api up

# On-prem operator flow — start a trust on the local host pointing at a
# remote hub (typically the prod CloudFront one).
#
# Gated on the onboard-onprem-trust checklist (kit file present, swarm
# initialized, Hub-shared + Kit credentials filled in, FL_KIT_DIR exists +
# contains the expected files). On any failure the checklist prints what's
# missing and how to fix it; we exit so the operator doesn't hit a cryptic
# compose / pydantic failure deeper in the stack.
up-onprem-trust:
	@[ -n "$(KIT)" ] || (echo "❌ KIT=<CODE> is required: the name in trust/.env.<CODE>.prod (e.g. KIT=GSTT)"; exit 1)
	@$(MAKE) onboard-onprem-trust KIT=$(KIT) ONBOARD_ARGS=--gate
	$(MAKE) -C trust up-trust KIT=$(KIT) HUB=$(or $(HUB),prod)
	@$(MAKE) --no-print-directory check-onprem-trust KIT=$(KIT) HUB=$(HUB) || echo "$(CHECK_LATER)"

# Upgrade twin of up-onprem-trust (FLIP#1204): the same readiness-checklist gate, then
# trust/Makefile's data-safe upgrade-trust — pull the target release, recreate what
# changed, redeploy XNAT WITHOUT xnat-reset. Never up-trust: that is the first-install
# verb and wipes the XNAT archive. TAG defaults to the release the hub runs (read from
# the hub's /health), so a plain `make upgrade-onprem-trust KIT=<CODE>` is "catch up
# with the hub"; FL_TAG= pins the FL client apart (sha- moves only — a release builds every
# image at one tag); FORCE=1 allows a downgrade, YES=1 skips the confirmation. A release
# TAG is refused unless this checkout is at that tag — the compose files and this very verb
# come from the checkout, so `git fetch --tags origin && git checkout vX.Y.Z` comes first;
# ALLOW_CHECKOUT_DRIFT=1 overrides for a deliberate mismatch (testing a branch).
upgrade-onprem-trust:
	@[ -n "$(KIT)" ] || (echo "❌ KIT=<CODE> is required: the name in trust/.env.<CODE>.prod (e.g. KIT=GSTT)"; exit 1)
	@$(MAKE) onboard-onprem-trust KIT=$(KIT) ONBOARD_ARGS="--gate"
	$(MAKE) -C trust upgrade-trust KIT=$(KIT) HUB=$(or $(HUB),prod) TAG=$(TAG) FL_TAG=$(FL_TAG) FORCE=$(FORCE) YES=$(YES) ALLOW_CHECKOUT_DRIFT=$(ALLOW_CHECKOUT_DRIFT)
	@$(MAKE) --no-print-directory check-onprem-trust KIT=$(KIT) HUB=$(HUB) || echo "$(CHECK_LATER)"

# The checks of the running stack (FLIP#1449): onboard-onprem-trust checks the host before anything
# starts, this checks the stack after. The two verbs above end with it, and its result never changes
# theirs: the stack is up either way, and a service still starting is not a failed install.
CHECK_LATER = ⚠️  The node check did not pass (its rows above say why). To run it again: make check-onprem-trust KIT=$(KIT)$(if $(HUB), HUB=$(HUB))
check-onprem-trust:
	@[ -n "$(KIT)" ] || (echo "❌ KIT=<CODE> is required: the name in trust/.env.<CODE>.prod (e.g. KIT=GSTT)"; exit 1)
	@$(MAKE) --no-print-directory -C trust check-node KIT=$(KIT) HUB=$(or $(HUB),prod)

# Symmetric down for the on-prem flow. Wraps trust/Makefile's down-trust
# so an operator doesn't have to remember the -C trust path or HUB value.
down-onprem-trust:
	@[ -n "$(KIT)" ] || (echo "❌ KIT=<CODE> is required: the name in trust/.env.<CODE>.prod (e.g. KIT=GSTT)"; exit 1)
	$(MAKE) -C trust down-trust KIT=$(KIT) HUB=$(or $(HUB),prod)

# Readiness checklist for an on-prem trust. Prints the operator's public
# IP + a row per precondition (kit file, swarm, Hub-shared block, Kit
# credentials, FL_KIT_DIR and its contents) with ✅/❌ and a concrete fix
# under each failing row. Exits 0 when all checks pass (the operator can
# then run `make up-onprem-trust KIT=<CODE>`), 1 when a check failed or is
# pending, 2 when a check could not run.
#
# Invoked automatically as a precheck by up-onprem-trust; can also be run
# standalone (e.g. `make onboard-onprem-trust KIT=GSTT`).
#
# On-prem onboarding splits like this:
#   - Admin owns: opening the prod NLB to the operator's IP, UI-registering
#     the trust on the prod hub (Add-Trust modal mints the 5 Kit credentials,
#     admin pastes into trust/.env.<KIT>.prod), running `make sync-trust-kit`
#     to populate the Hub-shared block in it, running
#     `make -C deploy/aws package-onprem-trust-kit` to tarball the populated env file
#     plus the operator's slice of the FL participant kit S3 bucket.
#   - Operator owns: extracting the tarball, copying the .env.<KIT>.prod in,
#     setting FL_KIT_DIR + Host-local profile, running `make up-onprem-trust`.
# The operator never touches the prod UI directly — the admin uses it on
# the operator's behalf because Hub-shared values + FL kit S3 slice both
# need prod AWS creds the operator doesn't have.
onboard-onprem-trust:
	@[ -n "$(KIT)" ] || (echo "❌ KIT=<CODE> is required: the name in trust/.env.<CODE>.prod (e.g. KIT=GSTT)"; exit 1)
	@$(MAKE) -C trust onboard-onprem-trust KIT=$(KIT) HUB=$(or $(HUB),prod) ONBOARD_ARGS="$(ONBOARD_ARGS)"

# Stop all containers
down: _check-compose-project-owner generate-keycloak-secrets
	@echo "🛑 Stopping all services..."
	$(MAKE) -C trust down

	@# `down` leaves anonymous volumes behind, and these services' images declare their scratch
	@# paths as volumes (FLIP#1795): remove those with their containers first.
	$(FRESH_FLOWER_HUB_SECRETS) $(FRESH_FL_API_KEY) ${DOCKER_COMMAND} rm -fsv flip-api fl-api-net-1 fl-api-net-2 $(FL_SERVER_SERVICES)
	$(FRESH_FLOWER_HUB_SECRETS) $(FRESH_FL_API_KEY) ${DOCKER_COMMAND} down --remove-orphans
	@# A named instance gives its networks back: a host has room for about 30 bridge networks, and
	@# every `up` target creates the ones it needs. The default stack keeps its own.
	$(if $(FLIP_INSTANCE),@$(MAKE) --no-print-directory remove-networks)
	@echo "🛌 All services stopped successfully!"

# Pre-create the object store's bucket directories, host-owned, before RustFS starts
# (FLIP#1291): a top-level directory under its data dir IS a bucket, the container runs as
# the host uid (`user:` in the compose) so it can write what the host created, and docker
# would otherwise create the mount source root-owned. Idempotent; the three names are the
# *_BUCKET_NAME values the hub's s3:// settings are built from, each a single path segment.
# A directory that already exists but is not writable by this uid (created root-owned by a
# bare `docker compose up`, say) fails here with the remedy, not four layers later as a
# store that answers healthy and refuses every upload. Development only: the deployed
# environments run no store, so the target is a no-op there.
_ensure-object-store-dir:
	@if [ -n "$(IS_DEPLOYED)" ]; then exit 0; fi; \
	for var in FLIP_MODEL_FILES_UPLOADS_BUCKET_NAME FLIP_FL_RESULTS_BUCKET_NAME FLIP_APP_BUNDLES_BUCKET_NAME; do \
		eval "bucket=\$$$$var"; \
		[ -n "$$bucket" ] || { echo "❌ _ensure-object-store-dir: $$var is empty or unset in $(MAIN_ENV_FILE)" >&2; exit 1; }; \
		case "$$bucket" in */*|.|..|*'<'*|*'>'*) echo "❌ _ensure-object-store-dir: $$var='$$bucket' is not a bucket name (one path segment, no placeholders)" >&2; exit 1;; esac; \
		dir="$(OBJECT_STORE_DIR)/$$bucket"; \
		mkdir -p "$$dir" 2>/dev/null || { echo "❌ _ensure-object-store-dir: cannot create $$dir — if $(OBJECT_STORE_DIR) exists root-owned, run: sudo chown -R $$(id -u):$$(id -g) '$(OBJECT_STORE_DIR)'" >&2; exit 1; }; \
		[ -w "$$dir" ] || { echo "❌ _ensure-object-store-dir: $$dir is not writable by uid $$(id -u) — run: sudo chown -R $$(id -u):$$(id -g) '$(OBJECT_STORE_DIR)'" >&2; exit 1; }; \
	done

# Empty the dev object store (FLIP#1291): stop the RustFS service and remove its host
# directory. `make down` keeps the directory, like the jobs/ dir; this is the purge knob.
# The parse-time guard on OBJECT_STORE_DIR above is what keeps this `rm -rf` off the checkout.
clean-object-store: _check-compose-project-owner
	${DOCKER_COMMAND} rm -sf object-store
	rm -rf "$(OBJECT_STORE_DIR)"

# Clean Docker resources: this stack's containers and locally built images, then `docker system prune -f`,
# which removes every stopped container, unused network and dangling image on the HOST, FLIP's or not
# (volumes are left alone). Asks first; YES=1 skips the question.
clean: _check-compose-project-owner
	@[ -n "$(filter-out 0 false no,$(YES))" ] || { \
		echo "This removes the FLIP stack and its built images, then runs 'docker system prune -f',"; \
		echo "which prunes the WHOLE host: every stopped container, unused network and dangling image."; \
		printf "Type yes to continue: "; \
		read answer; [ "$$answer" = yes ] || { echo "Nothing removed."; exit 1; }; }
	${DOCKER_COMMAND} down --rmi local && \
	docker system prune -f

# Return the development stack to a fresh clone's data (FLIP#2493): stop the hub and the trusts
# and delete what they stored, so the next `make up` starts as a first one does. Deleted: the
# stack's containers and volumes, the object store, the FL jobs directory and each trust's OMOP,
# PACS, XNAT, image and cohort snapshot directories (trust reset-data). Kept: the configuration
# (the env file, the trust kits, the FL kits) and the downloaded caches. Unlike `clean` it prunes
# nothing outside this stack, and it needs no sudo. Asks first; YES=1 skips the question.
reset: _check-compose-project-owner generate-keycloak-secrets
	$(if $(or $(filter /,$(FL_JOBS_DIR)),$(filter $(FL_JOBS_DIR)/%,$(MAKEFILE_DIR))),$(error FL_JOBS_DIR=$(FL_JOBS_DIR) is the checkout or holds it; make reset deletes FL_JOBS_DIR))
	@[ -z "$(IS_DEPLOYED)" ] || { echo "❌ make reset deletes the development stack's data; HUB=$(HUB) is a deployed hub." >&2; exit 1; }
	@[ -n "$(filter-out 0 false no,$(YES))" ] || { \
		echo "This stops the FLIP stack and DELETES its data: the hub's object store and FL jobs, and"; \
		echo "every trust's OMOP, PACS, XNAT and image data. $(MAIN_ENV_FILE) and the kits stay."; \
		printf "Type yes to continue: "; \
		read answer; [ "$$answer" = yes ] || { echo "Nothing removed."; exit 1; }; }
	$(MAKE) -C trust reset-data
	$(FRESH_FLOWER_HUB_SECRETS) $(FRESH_FL_API_KEY) ${DOCKER_COMMAND} down --volumes --remove-orphans
	$(if $(FLIP_INSTANCE),@$(MAKE) --no-print-directory remove-networks)
	$(call remove_trees,"$(OBJECT_STORE_DIR)" "$(FL_JOBS_DIR)")
	@# An older UI container left these two root-owned: the empty mount point and the generated config.
	@rmdir flip-ui/node_modules 2>/dev/null; rm -f flip-ui/public/js/window.js
	@echo "✅ Stopped, and its data deleted: the next 'make up' starts afresh."

# Stop all services and remove the containers
restart: down up

# Restart only FL services (APIs, servers, and clients in trusts)
# NOTE: Uses $(UP_PULL_FLAGS) — pulls fresh FL images only when DOCKER_FL_REGISTRY is set
#       (same logic as `up`); an empty registry keeps locally built FL images.
# NOTE: flip-api is recreated first so its startup seeding re-applies FL_BACKEND onto the
#       FLNets rows — the seeded backend is canonical, so this is how a framework switch
#       (make restart-fl FL_BACKEND=...) takes effect. --no-deps leaves flip-db untouched.
# NOTE: _ensure-fl-jobs-dir is a prerequisite for the same reason `up` has it. The FL APIs
#       bind-mount jobs/<net> and create a per-model dir under it at submit time; if the
#       source path does not exist, the daemon creates it as root, and the container (uid
#       1000) then cannot mkdir inside it. The failure surfaces four layers away as a 500 on
#       /upload_app and an opaque model ERROR, with the PermissionError only in the FL API's
#       own log — so a tree that has never run `make up` fails every FL job until this runs.
# NOTE: _ensure-object-store-dir likewise (FLIP#1402): the Flower ServerApps upload to the object
#       store, and a missing ./object-store found after step 1 has removed every FL client leaves
#       the stack with none. As a prerequisite it fails before anything stops.
# NOTE: _check-fl-provisioned for the same reason: on a tree provisioned for the other backend
#       alone, the servers would start on bind sources that are not there.
# NOTE: On Flower the trusts dial `fl-server-net-<N>` on fl-net-<N>, which is the fleet proxy's
#       alias there (FLIP#1517), so the proxies restart with the servers, as do the ServerApp
#       containers and their runtime proxies (#2162). The SuperLink's supervisor registers the
#       SuperNode keys itself, so nothing registers them here. Step 3's
#       --remove-orphans drops the other backend's leftovers, as `up` and `down` do: on a switch
#       to NVFLARE a proxy still answering to that alias would take some of the NVFLARE
#       clients' connections. Orphans are scoped to this compose project, whose files define
#       every shared service (flip-db, object-store, keycloak), so nothing else is touched.
# NOTE: each service is removed with `rm -fsv` and then started, not recreated in place. The hub
#       images declare the paths they write as volumes (FLIP#1795), and a recreate hands the new
#       container its predecessor's: the FLARE server's job store, or on a backend switch the
#       other backend's /tmp. `rm -v` takes those anonymous volumes with the container.
FL_SERVER_SERVICES := fl-server-net-1 fl-server-net-2 \
	$(if $(filter flower,$(FL_BACKEND)),fl-fleet-proxy-net-1 fl-fleet-proxy-net-2 \
		fl-runtime-proxy-net-1 fl-runtime-proxy-net-2 fl-serverapp-net-1 fl-serverapp-net-2)
restart-fl: _check-compose-project-owner _ensure-fl-jobs-dir _ensure-object-store-dir _check-fl-provisioned
	@echo "🔄 Restarting FL services ($(FL_BACKEND))..."
	@echo "🔄 Step 1: Stopping and removing old FL clients..."
	$(MAKE) -C trust down-fl-clients
	@echo "🔄 Step 2: Recreating flip-api to re-seed FLNets.fl_backend=$(FL_BACKEND)..."
	${DOCKER_COMMAND} rm -fsv flip-api
	${DOCKER_COMMAND} up -d --no-deps $(UP_PULL_FLAGS) flip-api
	@echo "🔄 Step 3: Restarting FL APIs and servers..."
	${DOCKER_COMMAND} rm -fsv fl-api-net-1 fl-api-net-2 $(FL_SERVER_SERVICES)
	${DOCKER_COMMAND} up -d --no-deps --remove-orphans $(UP_PULL_FLAGS) fl-api-net-1 fl-api-net-2 $(FL_SERVER_SERVICES)
	@echo "🔄 Step 4: Starting new FL clients..."
	$(MAKE) -C trust up-fl-clients
	@echo "✅ FL services restarted successfully!"

# Recreate flip-api alone. Not `make -C flip-api restart`: it names this project with the
# common compose file only, so its --remove-orphans removes every FL overlay service, and it
# takes flip-db down too. --no-recreate leaves running dependencies as they are and starts a
# stopped one, waiting on its depends_on condition; a pulled dependency image is not applied.
restart-no-trust: _check-compose-project-owner _ensure-object-store-dir
	@echo "🔄 Recreating flip-api..."
	${DOCKER_COMMAND} rm -fsv flip-api
	${DOCKER_COMMAND} up -d --no-recreate $(UP_PULL_FLAGS) flip-api
# Runs the script directly; `make -C deploy/aws lint` runs it too, with
# terraform fmt and tflint. Both are credential-free and need no deploy env file.
checkov-lint:
	bash deploy/aws/scripts/checkov_lint.sh
# Static tflint lint over deploy/aws: unused declarations, missing provider
# version constraints, AWS argument values the API would reject. Credential-free;
# needs tflint at the version pinned in the script, and downloads the pinned AWS
# ruleset plugin on first run. Runs the script directly, like checkov-lint.
tflint-lint:
	bash deploy/aws/scripts/tflint_lint.sh
# Copy the third-party images a trust node runs (trust/deploy/mirror-images.manifest) into
# ghcr.io/londonaicentre/mirror/ by digest (FLIP#1721). CI does this on develop/main
# (.github/workflows/mirror_images.yml); locally it needs a GHCR login with write:packages.
# CHECK=1 pushes nothing and fails on a missing or drifted mirror.
mirror-images:
	bash scripts/mirror_images.sh $(if $(CHECK),--check)
# Re-render the two committed Central Hub AWS diagrams under deploy/aws/docs/
# (central-hub-aws-lza-{network,data}.png) from deploy/aws/architecture/central_hub.py (the ReadTheDocs copies are rendered at docs
# build time instead). Uses the local graphviz when `dot` is installed; the dev hosts have none,
# so it otherwise runs the identical render in a throwaway python:3.13-slim container. The two
# paths are not byte-identical: the committed copies are the container render (byte-stable across
# runs), and a host `dot` of another graphviz version produces a different file for an unchanged
# diagram, so don't commit a re-render that only differs by graphviz. Runs the script directly
# rather than via deploy/aws/Makefile, whose env guards need the gitignored deploy env
# file for any goal but its static lint ones.
aws-diagram:
ifneq ($(shell command -v dot 2>/dev/null),)
	cd deploy/aws && uv run --no-project --with diagrams python -m architecture.central_hub --out docs
else
	docker run --rm -v "$(CURDIR):/work" -w /work/deploy/aws python:3.13-slim sh -c \
	  "apt-get update -qq >/dev/null && apt-get install -y -qq graphviz >/dev/null && \
	   pip -q install --root-user-action=ignore diagrams >/dev/null && \
	   python -m architecture.central_hub --out docs && chown -R $(shell id -u):$(shell id -g) docs"
endif
ui: _check-compose-project-owner
ifeq ($(IS_DEPLOYED),)
	@echo "🚀 Starting UI..."
	$(ensure_ui_paths)
	$(DOCKER_COMMAND) up --remove-orphans -d flip-ui
else
	@echo "ℹ️  flip-ui is served from S3 + CloudFront when HUB=$(HUB); no container to start."
	@echo "    CI publishes it after each apply; to publish by hand, run \`make -C deploy/aws deploy-ui HUB=$(HUB)\`."
endif
ui-off: _check-compose-project-owner
ifeq ($(IS_DEPLOYED),)
	@echo "🛑 Stopping UI..."
	$(DOCKER_COMMAND) down --remove-orphans flip-ui
else
	@echo "ℹ️  No flip-ui container runs when HUB=$(HUB) (S3 + CloudFront)."
endif
tests:
	$(MAKE) -C flip-ui unit_test
	$(MAKE) -C flip-ui e2e_test
	$(MAKE) -C flip-api test

# Hub-shared network names all follow `$(INSTANCE_PREFIX)deploy_<name>`, where `deploy_` names
# the hub compose project that owns them — the same string compose would generate itself if it
# still created them, rather than looked them up `external:` (FLIP#957).
# Every external network the hub-only services join, so `make central-hub` needs no trust
# create-networks; the trust Makefile ensures trust-apis too, for a standalone trust (idempotent).
create-networks-centralhub:
	$(call ensure_bridge_network,$(INSTANCE_PREFIX)deploy_central-hub-network)
	$(call ensure_bridge_network,$(INSTANCE_PREFIX)deploy_central-hub-trust-apis-network)

create-networks: create-networks-centralhub
	$(MAKE) -C trust create-networks

remove-networks:
	@echo "🗑️  Removing all networks..."
	@docker network rm $(INSTANCE_PREFIX)deploy_central-hub-network 2>/dev/null || true
	$(MAKE) -C trust remove-networks
	@echo "✅ All networks removed!"

recreate-networks: remove-networks create-networks
	@echo "🔄 All networks recreated!"

.PHONY: print-docker-tag
print-docker-tag:  ## Print the current DOCKER_TAG value
	@echo "DOCKER_TAG=$(DOCKER_TAG)"

up-pgadmin: _check-compose-project-owner
	${DOCKER_COMMAND} up -d pgadmin

unit_test:
	$(MAKE) -C flip-api unit_test
	$(MAKE) -C flip-ui unit_test
	$(MAKE) -C trust/data-access-api unit_test
	$(MAKE) -C trust/imaging-api unit_test
	$(MAKE) -C trust/omop-db unit_test
	$(MAKE) -C trust/trust-api unit_test
	$(MAKE) -C trust/xnat unit_test

integration_test:
	$(MAKE) -C flip-api integration_test
	$(MAKE) -C trust integration_test

# Release pipeline (FLIP#1608, docs/developer/releasing.md). Each step is one script under
# scripts/release/; TAG=vX.Y.Z throughout, INSTANCE defaults to rel<XYZ>. PR=<n> pins the gates to the
# release PR's head.
#   release-prepare   bump versions, make lock, empty Release checks (DRY_RUN=1 previews)
#   release-instance  isolated instance from this checkout, every image built at :INSTANCE (PORT_OFFSET, FORCE=1,
#                     DATA_ROOT: the trusts' data go under DATA_ROOT/INSTANCE, default .release-data/)
#   release-preflight check the GPU host before the gates, in seconds (GATES, PORT_OFFSET, DATA_ROOT; FLIP#2301)
#   release-verify    prove the instance runs this commit (images, working dir, /health, AES key)
#   release-gates     preflight, unit, integration, tutorials, then the instance, smokes, teardown ->
#                     release-gates/<TAG>/*.json (RESUME=1 skips the gates that passed at this commit)
#   release-record    render Release checks from those results (APPLY=1 writes the notes template)
#   release-main-check  read-only: is the develop -> main PR ready; the after-merge checklist (OWED=<file>)
RELEASE_ARGS = --tag "$(TAG)" $(if $(INSTANCE),--instance "$(INSTANCE)") $(if $(PR),--pr "$(PR)")
RELEASE_HOST_ARGS = $(if $(PORT_OFFSET),--port-offset $(PORT_OFFSET)) $(if $(DATA_ROOT),--data-root "$(DATA_ROOT)")
_release-tag:
	@[ -n "$(TAG)" ] || { echo "❌ TAG=vX.Y.Z required"; exit 1; }
release-prepare: _release-tag
	@python3 scripts/release/prepare.py --tag "$(TAG)" $(if $(DRY_RUN),--dry-run)
release-instance: _release-tag
	@python3 scripts/release/instance.py $(RELEASE_ARGS) $(RELEASE_HOST_ARGS) $(if $(FORCE),--force)
release-verify: _release-tag
	@python3 scripts/release/verify.py $(RELEASE_ARGS)
release-preflight: _release-tag
	@python3 scripts/release/preflight.py --tag "$(TAG)" $(if $(INSTANCE),--instance "$(INSTANCE)") $(RELEASE_HOST_ARGS) \
		$(if $(GATES),--gates "$(GATES)")
release-gates: _release-tag
	@python3 scripts/release/gates.py $(RELEASE_ARGS) $(RELEASE_HOST_ARGS) $(if $(GATES),--gates "$(GATES)") \
		$(if $(CONTINUE),--continue-on-failure) $(if $(KEEP),--keep) $(if $(TUTORIAL_JOBS),--tutorial-jobs $(TUTORIAL_JOBS)) \
		$(if $(RESUME),--resume)
release-record: _release-tag
	@python3 scripts/release/record.py --tag "$(TAG)" $(if $(PR),--pr "$(PR)") $(if $(APPLY),--apply)
release-main-check: _release-tag
	@python3 scripts/release/main_check.py --tag "$(TAG)" $(if $(PR),--pr "$(PR)") $(if $(OWED),--owed "$(OWED)")

# Python projects managed by uv; each has its own pyproject.toml + uv.lock.
UV_PROJECTS := . flip-api docs trust/trust-api trust/imaging-api trust/data-access-api trust/omop-db trust/xnat/tests trust/xnat/export-mask trust/xnat/nifti-to-seg deploy/aws flip-utils fl-services/flower/fl-api-flower fl-services/nvflare/fl-api-base fl-tutorials/datasets/arkplus

# Regenerate every uv.lock so it matches its pyproject.toml. Run after changing
# dependencies in any service, or to refresh all lockfiles in one pass.
# Note: `uv lock` re-resolves all dependencies under each project's
# `exclude-newer` window, so transitive pin versions may shift even when no
# direct dependency changed.
lock:
	@./scripts/check-uv-version.sh
	@for dir in $(UV_PROJECTS); do \
		echo "Locking $$dir"; \
		( cd $$dir && uv lock ) || exit 1; \
	done
	@echo "All uv.lock files regenerated."

# Drives a fresh project end-to-end against a running `make up` stack:
# create → approve → upload model → wait for image pull → start training.
# Defaults pick the chest-xray tutorial that matches FL_BACKEND (flower or
# nvflare). The defaults target the in-tree tutorials under
# fl-tutorials/<backend>/ — override via MODEL_FILES_DIR= / QUERY_FILE=.
# Useful for sanity-checking PRs without manually clicking through the UI.
# See flip-api/Makefile for overrides (MODEL_FILES_DIR, QUERY_FILE, EXTRA_ARGS).
e2e_smoke:
	$(MAKE) -C flip-api e2e_smoke $(if $(FL_BACKEND),FL_BACKEND=$(FL_BACKEND)) $(if $(MODEL_FILES_DIR),MODEL_FILES_DIR="$(abspath $(MODEL_FILES_DIR))") $(if $(QUERY_FILE),QUERY_FILE="$(abspath $(QUERY_FILE))") $(if $(EXTRA_ARGS),EXTRA_ARGS="$(EXTRA_ARGS)")
# EHR risk-prediction tutorial (tabular-only, no imaging stage — FLIP#1071) on the FL_BACKEND stack.
e2e_smoke_ehr:
	$(MAKE) -C flip-api e2e_smoke_ehr $(if $(FL_BACKEND),FL_BACKEND=$(FL_BACKEND)) $(if $(EXTRA_ARGS),EXTRA_ARGS="$(EXTRA_ARGS)")

e2e_smoke_causal:
	$(MAKE) -C flip-api e2e_smoke_causal $(if $(FL_BACKEND),FL_BACKEND=$(FL_BACKEND)) $(if $(EXTRA_ARGS),EXTRA_ARGS="$(EXTRA_ARGS)")

# Record the end-to-end demo video against the running dev stack: six
# Playwright segments over the live UI (real sign-ins, trusts, uploads,
# FL training) with the slow waits handled off-camera between segments, then
# ffmpeg-assembled into one mp4. Local dev tool — not run in CI. Options via
# DEMO_ARGS (see flip-api/tests/demo_video.py), e.g. DEMO_ARGS="--skip-xnat".
demo-video:
	$(MAKE) -C flip-api demo_video $(if $(DEMO_ARGS),DEMO_ARGS="$(DEMO_ARGS)")

# Provision the demo Cognito users the recorder signs in as (passwords from
# DEMO_RESEARCHER_PASSWORD / DEMO_ADMIN_PASSWORD / DEMO_TRUST_ADMIN_PASSWORD env vars, never committed).
demo-users:
	$(MAKE) -C flip-api create_demo_users

# Capture a project from the running hub as public-demo fixtures (FLIP#1746):
#   make capture-demo-project EXTRA_ARGS="--project-id <uuid> --slug ehr-risk"
capture-demo-project:
	$(MAKE) -C flip-api capture_demo_project $(if $(EXTRA_ARGS),EXTRA_ARGS="$(EXTRA_ARGS)")

# Recreate the dev identity provider from deploy/keycloak/flip-realm.json. The
# keycloak service keeps no volume and `--import-realm` skips a realm that
# already exists, so an edit to the realm file only applies to a fresh
# container: this removes it and the next `make up`/`make central-hub` (or the
# `up -d keycloak` here) re-imports. Users registered from the Admin Area
# since the last import are lost with it — they live only in that container.
reset-keycloak: _check-compose-project-owner
	@echo "🔁 Recreating the keycloak service from deploy/keycloak/flip-realm.json..."
	$(DOCKER_COMMAND) rm -sf keycloak
	$(DOCKER_COMMAND) up -d keycloak

# Pre-populate the platform with a curated catalogue of radiology projects in
# honest lifecycle states (no fabricated metrics/results). Cleanup:
# make seed-demo-projects EXTRA_ARGS="--cleanup"
seed-demo-projects:
	$(MAKE) -C flip-api seed_demo_projects $(if $(EXTRA_ARGS),EXTRA_ARGS="$(EXTRA_ARGS)")

# The key flip-api presents to the FL APIs (every FL API route but /health requires it). It goes into
# the env file this stack runs from (MAIN_ENV_FILE, or an explicit ENV_FILE), made absolute here
# because the sub-make runs in flip-api/ (FLIP#1603).
generate-fl-api-key:
	$(MAKE) -C flip-api generate-fl-api-key ENV_FILE=$(KEY_ENV_FILE) $(if $(FORCE),FORCE=$(FORCE))

# The two secrets the Flower SuperLink / SuperExec / supervisor share (FLOWER_SUPEREXEC_SECRET,
# FLOWER_SUPERVISOR_KEY), into the same env file.
generate-flower-hub-secrets:
	$(MAKE) -C flip-api generate-flower-hub-secrets ENV_FILE=$(KEY_ENV_FILE) $(if $(FORCE),FORCE=$(FORCE))

# The dev Keycloak's admin-console password and its flip-api-admin client secret, which the dev
# compose has no default for. Into the same env file; a no-op for a deployed hub, which has no Keycloak.
generate-keycloak-secrets:
ifeq ($(IS_DEPLOYED),)
	$(MAKE) -C flip-api generate-keycloak-secrets ENV_FILE=$(KEY_ENV_FILE) $(if $(FORCE),FORCE=$(FORCE))
else
	@:
endif

# The development hub's POSTGRES_PASSWORD, AES_KEY_BASE64 and ADMIN_USER_PASSWORD, which the example leaves as
# placeholders: each is generated only while missing, empty or a placeholder. A first `make up` runs it.
generate-dev-secrets:
ifeq ($(IS_DEPLOYED),)
	$(MAKE) -C flip-api generate-dev-secrets ENV_FILE=$(KEY_ENV_FILE)
else
	@echo "❌ generate-dev-secrets is for the development hub; HUB=$(HUB) keeps its secrets elsewhere"; exit 1
endif

# Poll flip-api /api/health before registering. The entrypoint seeds the DB —
# including the FL kit-slot pool that register_trust claims from — *before* the
# API answers, so a healthy /api/health is a safe "seed complete" signal.
_wait-for-hub:
	@echo "⏳ Waiting for the hub (flip-api) to be ready on :$(API_PORT)..."
	@for i in $$(seq 1 90); do \
	  if curl -sf "http://localhost:$(API_PORT)/api/health" >/dev/null 2>&1; then \
	    echo "✅ Hub ready."; break; \
	  fi; \
	  if [ $$i -eq 90 ]; then echo "❌ flip-api not ready after 180s — is the hub up?"; exit 1; fi; \
	  sleep 2; \
	done

# A deployed hub runs on ECS, out of reach of the local flip-api these targets exec into: they
# would mint keys in the local database and write them into the real kit (FLIP#938).
_refuse-deployed-hub:
	@[ -z "$(IS_DEPLOYED)" ] || { echo "❌ HUB=$(HUB) is the ECS hub: run 'make -C deploy/aws $(AWS_TARGET) KIT=$(or $(KIT),<CODE>) HUB=$(HUB)$(if $(filter 1,$(REVOKE_OLD)), REVOKE_OLD=1)'"; exit 1; }

# REVOKE_OLD is the leaked-key switch (FLIP#1714). Anything other than empty, 0 or 1 (`true`, `yes`)
# is refused rather than read as "stage", which would leave a leaked key valid.
_check-revoke-old:
	@case '$(REVOKE_OLD)' in ''|0|1) ;; *) echo "❌ REVOKE_OLD must be empty, 0 or 1 (got '$(REVOKE_OLD)')."; exit 1 ;; esac

# Register one trust on the running hub from its kit file. KIT is the trust
# CODE (the kit-file handle). Seeds trust/.env.<CODE>.<env> from its .example on
# first run, reads TRUST_NAME/CODE/REGION from it, registers (idempotent — an
# already-registered name is skipped, credentials preserved), then writes the
# minted credentials + assigned FL kit slot + hub-shared block back into the
# kit. The hub keeps no trust list — the kit files ARE the list.
# A seeded kit runs its trust as the operator (FLIP_UID/FLIP_GID, FLIP#1731) unless they have
# passwordless sudo, the rule scripts/release/instance.py applies: every `make up` resets the dev
# XNAT, which otherwise needs root (FLIP#2487). `-k` ignores a password typed minutes ago.
register-trust: AWS_TARGET := register-trusts
register-trust: _check-compose-project-owner _refuse-deployed-hub _wait-for-hub
	@[ -n "$(KIT)" ] || { echo "❌ KIT=<CODE> required (e.g. KIT=GSTT)"; exit 1; }
	@kit='$(call kit_file,trust/,$(KIT))'; ex="trust/.env.$(KIT).$(ENV).example"; \
	  if [ ! -f "$$kit" ]; then \
	    [ -f "$$ex" ] || { echo "❌ Neither $$kit nor $$ex exists — run 'make new-trust TRUST_CODE=$(KIT) TRUST_NAME=...' first."; exit 1; }; \
	    cp "$$ex" "$$kit"; chmod 600 "$$kit"; echo "📋 Seeded $$kit from $$(basename "$$ex")"; \
	    if [ "$$(id -u)" != 0 ] && ! sudo -k -n true 2>/dev/null; then \
	      printf '\n# The trust runs as you, so make up needs no sudo (FLIP#2487)\nFLIP_UID=%s\nFLIP_GID=%s\n' "$$(id -u)" "$$(id -g)" >> "$$kit"; \
	      echo "   👤 Its containers run as you (uid $$(id -u)): no sudo password needed"; \
	    fi; \
	  fi; \
	  name="$$(sed -n 's/^TRUST_NAME=//p' "$$kit" | head -1)"; \
	  code="$$(sed -n 's/^TRUST_CODE=//p' "$$kit" | head -1)"; \
	  region="$$(sed -n 's/^TRUST_REGION=//p' "$$kit" | head -1)"; \
	  [ -n "$$name" ] || { echo "❌ TRUST_NAME not set in $$kit"; exit 1; }; \
	  [ -n "$$code" ] || { echo "❌ TRUST_CODE not set in $$kit — code is required to register a trust"; exit 1; }; \
	  echo "🔑 Registering trust '$$name' (KIT=$(KIT))..."; \
	  set -- --name "$$name" --code "$$code"; \
	  [ -n "$$region" ] && set -- "$$@" --region "$$region"; \
	  kitjson="$$($(DOCKER_COMMAND) exec -T flip-api uv run python -m flip_api.scripts.register_trust "$$@")" \
	    || { echo "❌ register_trust failed for KIT=$(KIT)"; exit 1; }; \
	  printf '%s\n' "$$kitjson" | uv run --no-config trust/deploy/scripts/distribute_trust_kits.py --target "$$kit"
	@$(MAKE) generate-xnat-credentials KIT=$(KIT)

# Reissue one trust's api and internal-service keys in place (FLIP#1569).
# KIT is the trust CODE, as for register-trust. The new key is STAGED (FLIP#1714): the hub
# accepts the old and the new key until the trust first calls it with the new one, which
# then becomes its only key. The site stays online while its new kit is delivered, and an
# unused new key is dropped after TRUST_KEY_ROTATION_GRACE_DAYS (the old one keeps working).
# REVOKE_OLD=1 is the immediate cutover, for a leaked key: the hub refuses the old key as
# soon as this commits, and the trust is offline until its containers are recreated.
# Only the two hub keys rotate here; XNAT credentials have their own caveat
# (Postgres applies XNAT_DATASOURCE_* only on first initdb, see
# generate-xnat-credentials).
rotate-trust-keys: AWS_TARGET := rotate-trust-keys
rotate-trust-keys: _check-compose-project-owner _check-revoke-old _refuse-deployed-hub _wait-for-hub
	@[ -n "$(KIT)" ] || { echo "❌ KIT=<CODE> required (e.g. KIT=GSTT)"; exit 1; }
	@kit='$(call kit_file,trust/,$(KIT))'; \
	  [ -f "$$kit" ] || { echo "❌ $$kit not found. Register the trust first."; exit 1; }; \
	  name="$$(sed -n 's/^TRUST_NAME=//p' "$$kit" | head -1)"; \
	  [ -n "$$name" ] || { echo "❌ TRUST_NAME not set in $$kit"; exit 1; }; \
	  echo "🔑 Rotating keys for trust '$$name' (KIT=$(KIT)$(if $(filter 1,$(REVOKE_OLD)), REVOKE_OLD=1))..."; \
	  kitjson="$$($(DOCKER_COMMAND) exec -T flip-api uv run python -m flip_api.scripts.register_trust --rotate $(if $(filter 1,$(REVOKE_OLD)),--revoke-old) --name "$$name")" \
	    || { echo "❌ key rotation failed for KIT=$(KIT)"; exit 1; }; \
	  printf '%s\n' "$$kitjson" | uv run --no-config trust/deploy/scripts/distribute_trust_kits.py --target "$$kit" \
	    || { echo "❌ The hub has already committed the new keys, but $$kit could not be written: it still holds the OLD keys."; \
	         echo "   Fix the write error and re-run 'make rotate-trust-keys KIT=$(KIT)' to mint another pair."; exit 1; }; \
	  staged_until="$$(printf '%s\n' "$$kitjson" | uv run --no-config python -c 'import json, sys; print(json.load(sys.stdin)[0].get("staged_until") or "")')"; \
	  if [ -n "$$staged_until" ]; then \
	    echo "✅ New key staged: both keys work until the trust restarts on $$kit (its first call with the new key retires the old one), or until $$staged_until."; \
	  else \
	    echo "⚠️  Old key refused from now on: recreate the trust containers from $$kit."; \
	  fi

# Register every dev trust: the shipped trust/.env.<CODE>.<env>.example kits ARE
# the roster (each is seeded to a live kit + registered). Used by `make up`.
register-trusts:
	@rc=0; found=0; for ex in trust/.env.*.$(ENV).example; do \
	  [ -e "$$ex" ] || continue; \
	  code="$${ex#trust/.env.}"; code="$${code%.$(ENV).example}"; \
	  found=1; $(MAKE) register-trust KIT="$$code" || rc=1; \
	done; \
	[ "$$found" = 1 ] || echo "ℹ️  No trust/.env.*.$(ENV).example kits found — nothing to register."; \
	[ "$$rc" = 0 ] || echo "❌ One or more trust registrations failed."; \
	exit $$rc

# Scaffold a new trust kit (trust/.env.<CODE>.<env>) from the base template.
# e.g. make new-trust TRUST_CODE=KCL TRUST_NAME="Kings College" HUB=prod
new-trust:
	@[ -n "$(TRUST_CODE)" ] || { echo "❌ TRUST_CODE=<code> required (e.g. TRUST_CODE=KCL)"; exit 1; }
	@[ -n "$(TRUST_NAME)" ] || { echo "❌ TRUST_NAME=<name> required (e.g. TRUST_NAME='Kings College')"; exit 1; }
	@old='$(call kit_file,trust/,$(TRUST_CODE))'; [ "$$old" = trust/.env.$(TRUST_CODE).$(ENV) ] || \
	  { echo "❌ $$old already exists under an old kit name — rename it to trust/.env.$(TRUST_CODE).$(ENV) instead."; exit 1; }
	@uv run --no-config trust/deploy/scripts/new_trust.py --code "$(TRUST_CODE)" --name "$(TRUST_NAME)" \
		$(if $(TRUST_REGION),--region "$(TRUST_REGION)") --env $(ENV)

# Refresh the Hub-shared block in trust/.env.<CODE>.<env> with current
# $(MAIN_ENV_FILE) values. Preserves credentials. Safe to run repeatedly. Use
# after rotating AES_KEY_BASE64 or bumping image tags on the hub side — does NOT
# redistribute the updated kit file to remote operators (still out-of-band).
# A deployed hub's `make -C deploy/aws register-trusts` runs this same refresh
# itself (FLIP#1476): its flip-api task env carries only some of the hub-shared vars.
#
# Works identically for dev/stag/prod: the Hub-shared values live in
# $(MAIN_ENV_FILE), which the root Makefile already `include`s + exports.
# No docker compose exec, no ECS round-trip, no per-trust TRUST_<n>_NAME
# lookup — just a file→file copy keyed on KIT.
sync-trust-kit:
	@[ -n "$(KIT)" ] || (echo "❌ KIT=<CODE> required (e.g. KIT=GSTT)"; exit 1)
	@:$(call kit_hint,$(call kit_file,trust/,$(KIT)))
	@MAIN_ENV_FILE=$(MAIN_ENV_FILE) uv run --no-config trust/deploy/scripts/sync_trust_kit.py --env-class $(ENV_CLASS) $(patsubst trust/.env.%,%,$(call kit_file,trust/,$(KIT)))

# Sync every locally-present kit for this env (current names only; the .example
# templates never match).
sync-trust-kits:
	@$(call old_kits_hint,trust/)[ -n "$(call kit_codes,trust/)" ] || echo "ℹ️  No trust/.env.*.$(ENV) kits found — nothing to sync."
	@rc=0; for code in $(call kit_codes,trust/); do $(MAKE) sync-trust-kit KIT="$$code" || rc=1; done; exit $$rc

# ---------------------------------------------------------------------------
# The everyday verbs only; each tree's own Makefile and AGENTS.md hold the rest.
.PHONY: help help-dev
help: ## Show the everyday commands
	@echo "FLIP: everyday commands (run from the repo root)"
	@echo ""
	@echo "Development stack (hub + two example trusts on this machine):"
	@echo "  make up [BUILD=true]            start everything (BUILD=true rebuilds from local source)"
	@echo "  make down                       stop everything"
	@echo "  make restart                    stop, then start"
	@echo "  make reset                      stop everything and delete its data, keeping your env file and kits"
	@echo "  make unit_test                  unit tests of the hub and trust services"
	@echo "  make e2e_smoke                  one project end to end against the running stack"
	@echo ""
	@echo "A trust on this host with Docker Compose (KIT=<CODE>, the <CODE> in trust/.env.<CODE>.prod; HUB=stag for staging):"
	@echo "  make -C trust install-kit FILE=<downloaded kit>   install a kit downloaded from the FLIP UI"
	@echo "  make onboard-onprem-trust KIT=<CODE>              readiness checklist; starts nothing"
	@echo "  make up-onprem-trust KIT=<CODE>                   FIRST install only: it starts XNAT empty"
	@echo "  make check-onprem-trust KIT=<CODE>                check the running node"
	@echo "  make upgrade-onprem-trust KIT=<CODE>              move to the hub's release, data kept"
	@echo "  make down-onprem-trust KIT=<CODE>                 stop the node, data kept"
	@echo ""
	@echo "A trust on Kubernetes:"
	@echo "  make deploy-trust-k8s KIT=<CODE> HUB=<env>        install or update the flip-trust chart"
	@echo ""
	@echo "Tutorials and their datasets, in the simulator (no stack needed):"
	@echo "  make -C fl-tutorials help                         list, download data for, and run the tutorials"
	@echo ""
	@echo "More: make help-dev (developers) | make -C trust help | make -C trust/deploy/helm help"
	@echo "      make -C deploy/aws help HUB=<env>"

# Every other root verb, for a platform developer: tests/test_makefile.py fails on a root target in neither help.
help-dev: ## Show every other root command, for platform developers
	@echo "FLIP: the developer's root commands (make help has the everyday ones)"
	@echo ""
	@echo "Development stack:"
	@echo "  make up-no-trust | up-trusts               start the hub only | the trusts only (hub already up)"
	@echo "  make central-hub                           flip-api and its database, no UI"
	@echo "  make restart-no-trust                      recreate flip-api alone"
	@echo "  make restart-fl                            recreate the FL clients, flip-api, FL APIs and servers"
	@echo "  make ui | ui-off                           start | stop the UI container"
	@echo "  make up-pgadmin                            start pgAdmin"
	@echo "  make reset-keycloak                        recreate the dev identity provider from flip-realm.json"
	@echo "  make build | build-fl                      build hub and trust images (--no-cache) | the FL images at :dev"
	@echo "  make create-networks | remove-networks | recreate-networks"
	@echo "                                             the Docker networks (create-networks-centralhub: the hub's)"
	@echo "  make print-docker-tag                      print the resolved DOCKER_TAG"
	@echo "  make clean-object-store                    empty the dev object store (./object-store/)"
	@echo "  make clean                                 remove the stack and its built images, then"
	@echo "                                             docker system prune -f, which prunes the WHOLE host"
	@echo "  make up-trust-ec2 KIT=<CODE> HUB=<env>     start one trust on an EC2 host"
	@echo ""
	@echo "Trusts and secrets on the local hub (KIT=<CODE>):"
	@echo "  make register-trusts | register-trust KIT= every dev trust (run by make up) | one, from its kit file"
	@echo "  make rotate-trust-keys KIT=                reissue one trust's api and internal-service keys"
	@echo "  make new-trust TRUST_CODE= TRUST_NAME= HUB= scaffold a new trust kit"
	@echo "  make sync-trust-kit KIT= | sync-trust-kits refresh the hub-shared block of one kit | every kit"
	@echo "  make generate-xnat-credentials KIT=        mint the XNAT passwords into a kit (FORCE=1 rotates the stack ones)"
	@echo "  make generate-fl-api-key | generate-flower-hub-secrets | generate-keycloak-secrets"
	@echo "                                             mint the hub's secrets into the env file (run by make up;"
	@echo "                                             FORCE=1 rotates)"
	@echo "  make generate-dev-secrets                  fill the dev env file's placeholder secrets (run by a first make up)"
	@echo "  make undeploy-trust-k8s                    remove the trust Helm release (helm uninstall)"
	@echo ""
	@echo "Tests and checks:"
	@echo "  make integration_test                      flip-api and trust integration tests"
	@echo "  make tests                                 flip-ui unit + e2e tests, then the flip-api suite"
	@echo "  make e2e_smoke_ehr | e2e_smoke_causal      the smoke on the EHR | causal-discovery tutorial"
	@echo "  make checkov-lint | tflint-lint            static lints of deploy/aws (credential-free)"
	@echo "  make lock                                  regenerate every uv.lock from its pyproject.toml"
	@echo "  make check-aws-access                      the AWS CLI is installed and credentials resolve"
	@echo ""
	@echo "Demo (docs/developer and flip-api/AGENTS.md):"
	@echo "  make demo-video | demo-users               record the demo video | provision its Cognito users"
	@echo "  make seed-demo-projects                    a catalogue of projects in honest lifecycle states"
	@echo "  make capture-demo-project EXTRA_ARGS=\"--project-id <uuid> --slug <name>\"   public-demo fixtures"
	@echo ""
	@echo "Release (TAG=vX.Y.Z; docs/developer/releasing.md):"
	@echo "  make release-prepare | release-instance | release-preflight | release-verify | release-gates"
	@echo "  make release-record | release-main-check"
	@echo ""
	@echo "Images and diagrams:"
	@echo "  make mirror-images                         copy a trust's third-party images into the GHCR mirror"
	@echo "  make aws-diagram                           re-render the Central Hub AWS diagrams"

# Kubernetes Helm chart targets
# ---------------------------------------------------------------------------
deploy-trust-k8s: ## Deploy trust services to Kubernetes via Helm
	$(MAKE) -C trust/deploy/helm deploy-trust-k8s

undeploy-trust-k8s: ## Remove trust services from Kubernetes
	$(MAKE) -C trust/deploy/helm undeploy

# Mint the XNAT stack passwords (XNAT_DATASOURCE_PASSWORD,
# XNAT_DATASOURCE_ADMIN_PASSWORD, XNAT_ACTIVEMQ_PASSWORD) into kit files —
# they are runtime-only secrets, never committed and never baked into the
# published XNAT image (FLIP-PT-056). Runs automatically inside
# `register-trust`; invoke directly to backfill every local kit, one kit
# (KIT=<CODE>), an explicit file (ENV_FILE=<path>), or rotate (FORCE=1).
# Existing non-placeholder values are preserved unless FORCE=1.
generate-xnat-credentials:
	@if [ -n "$(ENV_FILE)" ]; then \
	  $(MAKE) -C flip-api generate-xnat-credentials ENV_FILE=$(ENV_FILE) $(if $(FORCE),FORCE=$(FORCE)); \
	elif [ -n "$(KIT)" ]; then \
	  $(MAKE) -C flip-api generate-xnat-credentials ENV_FILE=$(CURDIR)/$(call kit_file,trust/,$(KIT)) $(if $(FORCE),FORCE=$(FORCE)); \
	else \
	  found=0; for kit in $(if $(ENV_FILE)$(KIT),,$(call old_kits_hint,trust/))$(sort $(wildcard trust/.env.*.$(ENV))); do \
	    found=1; $(MAKE) -C flip-api generate-xnat-credentials ENV_FILE=$(CURDIR)/$$kit $(if $(FORCE),FORCE=$(FORCE)) || exit 1; \
	  done; \
	  [ "$$found" = 1 ] || echo "ℹ️  No trust/.env.<CODE>.$(ENV) kit files found — run 'make register-trusts' (or 'make register-trust KIT=<CODE>') first."; \
	fi

check-aws-access:
	@echo "🔎 Checking AWS CLI access..."
	@if ! command -v aws >/dev/null 2>&1; then \
		echo "❌ ERROR: AWS CLI is not installed or not in PATH."; \
		exit 1; \
	fi
	@if ! aws sts get-caller-identity >/dev/null 2>&1; then \
		echo "❌ ERROR: AWS is not accessible. Check credentials, profile, and network access."; \
		echo "   (The dev stack itself needs no AWS: 'make up' no longer runs this check. Only the"; \
		echo "    AWS-backed targets need it — deploy/aws, FL kit uploads, the optional OMOP vocabulary load.)"; \
		exit 1; \
	fi
	@echo "✅ AWS access confirmed."
