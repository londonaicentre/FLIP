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

.PHONY: build up down up-xnat down-xnat upgrade-xnat web-tls xnat-backup xnat-backup-writable xnat-shell xnat-stack-down reset-data-xnat clean \
	xnat-upgrade-prepare xnat-db-migrate-dump xnat-db-drop-unused-dump xnat-db-remove-old-cluster \
	xnat-war-download xnat-plugins-download xnat-plugins-check xnat-reset xnat-first-install-guard xnat-configure \
	xnat-configure-export-mask xnat-configure-nifti-to-seg xnat-prepare-dirs xnat-web-dirs xnat-check-ports \
	create-xnat-network test unit_test local_test

# Mirrors trust/Makefile: no hub `.env.*` include. Runtime config (DOCKER_TAG,
# XNAT_PORT, XNAT_ADMIN_*, XNAT_SERVICE_*) and the
# XNAT stack passwords (XNAT_DATASOURCE_PASSWORD, XNAT_DATASOURCE_ADMIN_PASSWORD,
# XNAT_ACTIVEMQ_PASSWORD — minted by `make register-trust`) are pulled from the
# kit file via `-include $(KIT_FILE)` below; non-secret XNAT-internal config
# (XNAT_VERSION, datasource driver/URL/usernames, XNAT_SMTP_*, heap, paths) comes
# from trust/xnat/.env. Passwords are runtime env only — never build args. The WAR and plugins come
# from the public upstream URLs pinned with their checksums in artifacts.manifest (FLIP#1292).

# Load XNAT-specific .env file
ifneq ("$(wildcard .env)","")
include .env
export $(shell sed -n 's/^[[:space:]]*\([A-Za-z_][A-Za-z0-9_]*\)=.*/\1/p' .env)
endif

# Default DOCKER_TAG to 'stag' when running standalone (not via root Makefile which exports its own)
DOCKER_TAG ?= stag
export DOCKER_TAG

# XNAT images often lag the rest of the stack — branch builds for trust-api /
# imaging-api / data-access-api / orthanc are cheap (small images, fast builds)
# but the XNAT images are large and slow to rebuild for ad-hoc branches.
# XNAT_TAG lets a deploy pin the XNAT layer at a known-good tag (e.g. stag)
# while the rest of the stack runs a feature-branch tag via DOCKER_TAG.
# Defaults to DOCKER_TAG so existing single-tag deploys are unchanged.
XNAT_TAG ?= ${DOCKER_TAG}
export XNAT_TAG

# XNAT_DATA_DIR is set AFTER the kit-file include below so the kit's value
# wins over the make-side default.

# ── Per-trust XNAT stack ──────────────────────────────────────────────────
# KIT selects the trust — now the trust CODE; the kit file is
# trust/.env.<CODE>.<env> (ENV derived from HUB, mirroring trust/Makefile), or an
# old name resolved by env_mode.mk's kit_file. That kit file carries this
# trust's XNAT_PORT / PACS_UI_PORT (unsuffixed) and its hub-assigned
# FL_KIT_SLOT_NUMBER — the same host-local profile trust/Makefile reads. KIT
# has no default so non-KIT targets (build, test) don't spuriously -include a
# file. The XNAT Compose project and the trust network are named in
# deploy/instance.mk, from the assigned slot NUMBER (not the CODE) in
# development, so XNAT co-resides on the same network as the trust's services.
# ENV (the kit suffix) and IS_DEPLOYED (non-empty whenever HUB is set) come from
# the shared table in ../../deploy/env_mode.mk.
include ../../deploy/env_mode.mk
ifeq ($(origin KIT_FILE),undefined)
KIT_FILE := $(call kit_file,../,$(KIT))
endif
-include $(KIT_FILE)
include ../../deploy/data_root.mk
FLIP_DATA_ROOT := $(or $(FLIP_DATA_ROOT),$(dev_data_root))
# Kit-file values must reach the shell env, not just Make vars: docker compose
# substitutes ${XNAT_ADMIN_USER}, ${PACS_UI_PORT}, ${DOCKER_REGISTRY}, etc. in
# the compose YAML from the calling shell env (and trust/xnat/.env, not the kit).
# Without this export, XNAT came up with empty admin creds and configure-xnat.sh would 401/403
# on every auth call, leaving "Site has not yet been configured" forever.
# Pattern mirrors the trust/xnat/.env export above. The sed extracts ONLY real
# assignments: a plain `sed 's/=.*//'` also emits commented-out lines such as
# `# FOO=`, and a bare `export FOO` DEFINES FOO as empty (origin=file), which
# silently defeats any later `FOO ?= default`.
ifneq ("$(wildcard $(KIT_FILE))","")
export $(shell sed -n 's/^[[:space:]]*\([A-Za-z_][A-Za-z0-9_]*\)=.*/\1/p' $(KIT_FILE))
endif

# BUILD=true (propagated from `make up BUILD=true`): up-xnat builds the XNAT images from this
# checkout and deploys them, at an unpublished tag rather than DOCKER_TAG, so a local `stag` build is
# never mistaken for the registry's `stag`, built from another commit. The tag is `dev`, or
# XNAT_TAG when given on the command line (a command-line value beats this assignment): tags are
# daemon-wide, so a second stack on the host (FLIP_INSTANCE, a release check) passes its own, e.g.
# `make up BUILD=true XNAT_TAG=rel0130`. An XNAT_TAG from the kit or the environment is a pull
# pin, not a build tag, and is ignored here — this is set after the kit include for that reason.
ifeq ($(BUILD),true)
XNAT_TAG := dev
endif

# INSTANCE_PREFIX for the per-instance trust network. FLIP_INSTANCE arrives already exported
# by ../../deploy/instance.mk when trust/Makefile drives this sub-make; on the standalone
# `make -C trust/xnat ...` path it must come from the environment, which
# check_network_matches_trust below verifies rather than trusts — an unprefixed XNAT beside a
# prefixed trust deploys healthily and simply cannot reach imaging-api.
include ../../deploy/instance.mk
# Whether this trust runs MONAI Label. Read from the kit file by the -include above, or
# passed on the command line (which Make forwards to this sub-make automatically). Gates
# export_mask registration in xnat-configure — see xnat-configure-export-mask. Mirrors the
# same default in trust/Makefile. (The OHIF viewer plugin MONAI Label registers through ships
# by default in every mode since #1243, so this no longer gates the plugin download.)
MONAI_LABEL ?= false
# Registers XNAT's nifti_to_seg command (FL job masks -> DICOM-SEG for the OHIF viewer); see
# xnat-configure-nifti-to-seg. Set in the kit file.
NIFTI_TO_SEG ?= false
# Slot NUMBER the hub assigned this trust, read from the kit file — NOT a substring of the CODE.
# trust/Makefile derives TRUST_NUM from FL_KIT_SLOT_NUMBER identically, and both name the trust's
# Compose project (TRUST_PROJECT), its network and this XNAT's project (XNAT_STACK) through
# deploy/instance.mk, so XNAT and the trust's services land on the same network.
TRUST_NUM := $(FL_KIT_SLOT_NUMBER)
# XNAT_PORT is the DICOM SCP receiver port: the port XNAT binds, registers on its dicomscp
# receiver, advertises as the C-MOVE destination, and, for a real PACS only, publishes on the host
# so the PACS can complete the C-STORE return leg of a DQR retrieval (FLIP#993, FLIP#1142; see
# STACK_FILES below). XNAT_WEB_PORT is the host-published web UI port. Every kit must give them
# distinct values, so a kit can move to a real PACS without reallocating ports (the guard in
# xnat-check-ports refuses a collision); the shipped dev allocation is 8104/8105 (GSTT) and
# 8106/8107 (KCH). The web port deliberately defaults to XNAT_PORT rather than to its own literal:
# the two were one variable until the FLIP#993 split, so a kit that predates it sets only XNAT_PORT
# — deriving the web port from it routes that kit into the collision guard, a loud instruction to
# allocate a second port, instead of silently moving its web UI to a number nothing else expects.
# XNAT_PORT defaults to the Trust_1 allocation, so a single-trust host (EC2 / on-prem)
# need not set it. XNAT_WEB_PORT has no such default — it derives from XNAT_PORT, which
# collides — so every kit must set it explicitly, single-trust hosts included.
XNAT_PORT_EFFECTIVE := $(or $(XNAT_PORT),8104)
XNAT_WEB_PORT_EFFECTIVE := $(or $(XNAT_WEB_PORT),$(XNAT_PORT_EFFECTIVE))
# XNAT_WEB_PORT is web-proxy's, over TLS (FLIP#2524). xnat-web keeps a plain-HTTP port on the host's
# loopback only, for the Container Service's jobs, which run on the host's network and reach it at
# XNAT's processingUrl. The web port plus 10000 unless the kit sets one, so the two dev trusts on one
# host get two (18105, 18107); xnat-check-ports refuses one past 65535.
XNAT_LOOPBACK_PORT_EFFECTIVE := $(or $(XNAT_LOOPBACK_PORT),$(shell expr $(XNAT_WEB_PORT_EFFECTIVE) + 10000 2>/dev/null))
# XNAT's AE title, applied to the SCP receiver, dqrCallingAe and the C-MOVE destination.
# $(if $(filter undefined,...)) rather than $(or): $(or) treats an empty value as false and
# would substitute the default, cancelling configure-xnat.sh's guard on an empty kit value.
XNAT_AETITLE_EFFECTIVE := $(if $(filter undefined,$(origin XNAT_AETITLE)),FLIP_XNAT,$(XNAT_AETITLE))
PACS_UI_PORT_EFFECTIVE := $(or $(PACS_UI_PORT),8042)

# Host path that backs this trust's XNAT bind mounts (parent of xnat-data/
# and xnat-db-data/). Sourced from the kit file's Host-local profile, else
# xnat/ under the kit's FLIP_DATA_ROOT (FLIP#2113), which in development
# defaults to trust/data/<CODE>. A deployed kit that sets neither falls back to
# /opt/flip/xnat-trust$(TRUST_NUM): a per-slot dir, which isolates xnat1 / xnat2
# when multiple trusts share one EC2 host.
# Override per-host (e.g. on a box where /opt is small and the XNAT archive
# lives on a larger /data volume) by setting XNAT_DATA_DIR in
# trust/.env.<KIT>.<env> or exporting it before invoking make. Resolved to an
# absolute path so docker-compose-stack.{development,prod}.yml can
# bind-mount it directly without a separate `${XNAT_PATH}/` prefix. Both
# this recipe and the compose stacks read the same exported var so the
# dirs Make creates and the dirs compose mounts stay in lockstep.
XNAT_DATA_DIR ?= $(call data_root_or,xnat,/opt/flip/xnat-trust$(TRUST_NUM))
XNAT_DATA_DIR := $(abspath $(XNAT_DATA_DIR))
export XNAT_DATA_DIR

include ../../deploy/portable.mk

# Who XNAT's Container Service runs its jobs (dcm2niix, export-mask) as. Under FLIP_UID the
# archive xnat-web writes is 640 to that uid, so the jobs must be the same uid or they can read
# nothing; empty keeps each job image's own user (1001, xnat-web's default). Read by
# docker-compose-stack.yml and written into the Docker backend by configure-dcm2niix.sh (FLIP#1731).
export XNAT_CS_CONTAINER_USER := $(if $(FLIP_UID),$(FLIP_UID):$(FLIP_GID))

# uid/gid every XNAT bind-mount source must be owned by (XNAT_CONTAINER_UID/GID, from
# deploy/portable.mk): the kit's FLIP_UID:FLIP_GID when set — xnat-web then runs as them
# (FLIP#1731) — else the in-image `xnat` user, created with a fixed id in
# trust/xnat/xnat/Dockerfile (`useradd --system --uid 1001 --gid xnat`). That default is a
# property of the image, not of the host, so it can neither be derived from $(USER) nor
# assumed to be the conventional 1000 that the FLIP-built Python services use.
#
# XNAT ingests DICOM into prearchive/ and archive/, stages it through build/ and
# cache/, and rotates its logs into tomcat_logs/. If any of those is not writable it accepts
# the inbound association, fails the write, and aborts it — so the PACS reports a
# *network* fault ("Peer aborted Association"), pointing at ports and AE titles
# rather than at permissions. The same failure stops XNAT writing the application
# logs that would name the real cause, so the evidence goes with it (FLIP#1095).
#
# xnat-db is unaffected, but not merely because it runs as root: trust/xnat/postgres/
# Dockerfile sets no USER and the compose pins none, so the container starts as root
# and the stock postgres entrypoint re-chowns PGDATA and drops to `postgres` itself.
# That is what makes a 1001-owned xnat-db-data harmless, and it is what would go away
# if someone pinned a `user:` on xnat-db. It keeps starting as root under FLIP_UID too: every
# existing site's database is uid 70's (the image's postgres user), so a `user:` would first need
# that data re-owned. Its dir is included on stag/prod only, so the whole tree carries
# one owner when root or the operator wipes it; prepare-host-dirs leaves it root-created and
# Postgres's first boot makes it uid 70's, which is why xnat-prepare-dirs never re-owns it and the
# check-only reset branch, like upgrade-xnat, judges XNAT_WEB_DATA_DIRS alone.
#
# trust/deploy/ansible/aws-ec2-host.yml and onprem.yml
# provision XNAT's bind mounts with this same id: the uid is the invariant all three
# paths share, and the one to keep in step. The directories deliberately are not —
# both playbooks provision /opt/flip/xnat, while stag/prod resolves XNAT_DATA_DIR to
# the per-slot /opt/flip/xnat-trust$(TRUST_NUM) above so two trusts sharing an EC2
# host stay isolated. Compose and xnat-reset read that same variable, so this recipe
# provisions the tree XNAT actually writes to and the playbooks' one is not it — an
# ownership change made there would look right and reach nothing.
XNAT_DIR_OWNER := $(XNAT_CONTAINER_UID):$(XNAT_CONTAINER_GID)

# The bind-mount sources xnat-web itself writes — what upgrade-xnat checks on a LIVE site — and tls/,
# web-proxy's certificate and key, which it runs as the same uid to read (FLIP#2524). xnat-db-data
# is excluded there: Postgres's entrypoint re-owns it to its own uid on first boot, so on
# a running site it is legitimately not 1001 and the reset-time check does not apply.
XNAT_WEB_DATA_DIRS := $(addprefix $(XNAT_DATA_DIR)/xnat-data/,tomcat_logs archive build cache prearchive tls)
# The bind-mount sources xnat-reset provisions: those, plus xnat-db-data. That one is stag/prod-only:
# the development stack gives xnat-db no persistent bind mount.
XNAT_DATA_DIRS := $(XNAT_WEB_DATA_DIRS) $(if $(IS_DEPLOYED),$(XNAT_DATA_DIR)/xnat-db-data)

# Verify every bind-mount source is owned by the container uid, and fail naming
# the exact remedy when it is not. Fatal rather than a warning because the
# symptom surfaces layers away from the cause (see above) and a warning is easy
# to lose in long bring-up output — the same reasoning, and the same shape, as
# $(ensure_net_dirs) in trust/Makefile. Checked after the chown rather than
# instead of it as defence in depth, not because the chown itself might be
# refused: every branch chowns under sudo or as the owner itself, and `set -e`
# aborts on one that fails outright before the guard is reached — except the non-root
# local branch, which chowns nothing and relies on this guard alone (FLIP#1723). What is left for the guard is a
# chown that did not cover what it was meant to — it applies recursively to
# $(XNAT_DATA_DIR) while the guard stats each entry of $(XNAT_DATA_DIRS), so those
# two drifting apart, or a later edit narrowing or dropping the chown on one
# branch, surfaces here rather than at the first DICOM write.
# Counting matches (rather than testing the chown's exit status) also catches a
# dir that is missing entirely, since stat then prints nothing for it.
#
# $(1) is a command printing "<uid>:<gid>" per source, one line each — run
# locally, or over ssh when the Docker host is remote. $(2) is the prefix that
# makes the printed remedy runnable where the directories actually are: empty on
# the local branches, `ssh <ctx>` on the remote-Docker one, where the paths live
# on the trust host and an operator pasting a bare `sudo chown` would either get
# "no such file or directory" or chown a same-named path on their own machine.
# $(3), optional, is how many sources $(1) stats — every entry of $(XNAT_DATA_DIRS) by
# default; upgrade-xnat passes the count of $(XNAT_WEB_DATA_DIRS), the subset it checks.
#
# stat's stderr is deliberately not discarded. A stat that fails for a reason
# other than a missing directory — an unreadable parent, or a non-GNU stat that
# rejects `-c` — otherwise counts zero and is reported as wrong ownership, which
# sends the reader after the wrong fault. A missing directory still counts zero
# and still fires the guard, now with stat naming the path it could not read.

define check_xnat_dir_owner
	owned="$$($(1) | grep -cx '$(XNAT_DIR_OWNER)' || true)"; \
	if [ "$$owned" != "$(or $(3),$(words $(XNAT_DATA_DIRS)))" ]; then \
		echo "❌  XNAT bind-mount sources under $(XNAT_DATA_DIR) are not all owned by $(XNAT_DIR_OWNER)."; \
		echo "    xnat-web runs as uid $(XNAT_CONTAINER_UID) and cannot write them, so DICOM"; \
		echo "    retrieval fails with the PACS reporting 'Peer aborted Association' and XNAT"; \
		echo "    writes no logs to explain it (FLIP#1095)."; \
		echo "    Fix: $(if $(2),$(2) ,)sudo chown -R $(XNAT_DIR_OWNER) $(XNAT_DATA_DIR)"; \
		$(prepare_host_dirs_hint); \
		exit 1; \
	fi
endef

# True when the invoking user IS xnat-web's uid, holds its gid and owns every directory under
# $(XNAT_DATA_DIR) (an absent tree qualifies): xnat-reset's wipe, mkdir and chown then all succeed
# unprivileged. Development is there whenever the developer is uid 1001; a deployed kit gets there
# by setting FLIP_UID/FLIP_GID to the operator (FLIP#1731).
define operator_owns_xnat_tree
	[ "$$(id -u)" = "$(XNAT_CONTAINER_UID)" ] \
		&& case " $$(id -G) " in *" $(XNAT_CONTAINER_GID) "*) true;; *) false;; esac \
		&& [ -z "$$(find $(XNAT_DATA_DIR) -type d ! -user $(XNAT_CONTAINER_UID) 2>/dev/null | head -n 1)" ]
endef

# Path to the dev XNAT folder on the Docker host (bind mounts resolve there, not locally).
export XNAT_PATH=$(realpath .)

# XNAT_PLUGINS_FROM_HOST tracks STACK_FILES deliberately: only the development stack bind-mounts
# xnat/plugins over the image, so only development needs the host-side plugin cache. Production
# bakes plugins into the image, so a trust host has no reason to hold or check one.
ifneq ($(IS_DEPLOYED),)
STACK_FILES = -f docker-compose-stack.yml -f docker-compose-stack.prod.yml
XNAT_PLUGINS_FROM_HOST =
# A deployed trust pulls XNAT from GHCR like every other image, whatever an older kit or the
# caller's hub env says: an LZA hub's registry is an ECR cache no site can log in to (FLIP#1480).
export DOCKER_REGISTRY := ghcr.io/londonaicentre/
else
# In development, mount plugins and config from the host for hot-reload
STACK_FILES = -f docker-compose-stack.yml -f docker-compose-stack.development.yml
XNAT_PLUGINS_FROM_HOST = 1
# The development overlay caps xnat-web at 8G, which .env's 8192m heap would fill: keep the heap to
# three quarters of it, leaving the rest for the JVM's own memory (FLIP#1880).
XNAT_MAX_HEAP = 6144m
endif

# Publish the DICOM receiver on the host only when the kit names a real PACS (FLIP#1142): a PACS
# outside the host needs it for the C-STORE return leg of a retrieval, while the mocked Orthanc
# reaches XNAT over the container network, so publishing it there only opens an unauthenticated
# receiver to the trust's network. The Helm chart exposes its DICOM Service on the same test. An
# unset PACS_HOST is the mock, as in configure-xnat.sh; an empty one publishes nothing either, and
# configure-xnat.sh refuses it.
REAL_PACS := $(filter-out orthanc,$(PACS_HOST))
ifneq ($(REAL_PACS),)
STACK_FILES += -f docker-compose-stack.real-pacs.yml
endif
# MONAI Label's browser port is web-proxy's (FLIP#2549), on the kit switch that adds the service itself
# to the trust project (trust/Makefile's MONAILABEL_OVERRIDE).
ifeq ($(strip $(MONAI_LABEL)),true)
STACK_FILES += -f docker-compose-stack.monailabel.yml
endif

# The web UIs' certificate keys were XNAT_TLS_* until web-proxy fronted Orthanc and MONAI Label too
# (FLIP#2549). Refused rather than ignored: dropping XNAT_TLS_HOSTNAMES would change the certificate's
# names, and with them the CA clinicians installed.
$(foreach key,XNAT_TLS_CERT_FILE XNAT_TLS_KEY_FILE XNAT_TLS_HOSTNAMES,$(if $(strip $($(key))),$(error $(key) is now $(subst XNAT_,WEB_,$(key)) (FLIP#2549): rename it in $(or $(KIT_FILE),the kit file))))

# Guard: a KIT-selected target needs KIT set.
define require_kit
	@if [ -z "$(KIT)" ]; then \
	    echo "❌ KIT is required. Usage: make $@ KIT=<CODE>  (the <CODE> in trust/.env.<CODE>.<env>, e.g. KIT=GSTT)"; exit 1; \
	fi
endef

# Deploy-time guard: every XNAT password the compose stacks substitute is a
# bare ${VAR} with no default (docker-compose-stack.yml), so an empty value
# silently brings up a broken/insecure XNAT — admin auth 401s ("Site has not
# yet been configured" forever, see the export note above) and Postgres comes
# up with a blank superuser password — instead of failing. Refuse to deploy if
# any are empty. All of these come from the kit file, minted by `make register-trust` /
# `make generate-xnat-credentials` (or `make new-trust`). Checks the exported process env (the
# same values `docker compose` substitutes), not just Make vars.
# Beyond emptiness: refuse the committed kit-template placeholder and the historical weak
# defaults for every one of them. That includes the admin and service passwords (FLIP#1413): the
# templates used to ship them as `admin` and `flip`, and a login anyone can read in this public
# repo would be XNAT's administrator. A skipped mint would
# otherwise reach the stock Postgres entrypoint as POSTGRES_PASSWORD — applied
# silently at first initdb, leaving the superuser password set to a literal
# committed across this public repo. xnat-web re-checks
# XNAT_DATASOURCE_PASSWORD at container start (wait-for-postgres.sh) and the
# xnat-db image guards both DB passwords itself (guard-xnat-db-passwords.sh,
# covering non-make deploys such as the K8s chart); this check just fails
# earliest, before a half-configured stack is deployed.
XNAT_REQUIRED_PASSWORDS := XNAT_ADMIN_PASSWORD \
	XNAT_SERVICE_PASSWORD XNAT_DATASOURCE_PASSWORD XNAT_DATASOURCE_ADMIN_PASSWORD
XNAT_CREDENTIAL_PLACEHOLDER := <run-make-generate-xnat-credentials>
define require_xnat_passwords
	@if [ "$$(printenv XNAT_ADMIN_USER 2>/dev/null)" = admin ]; then \
		echo "❌ Refusing to deploy XNAT for KIT=$(KIT): XNAT_ADMIN_USER is admin, XNAT's built-in"; \
		echo "   account, which FLIP disables (FLIP#1569). Set XNAT_ADMIN_USER=flipAdmin in $(KIT_FILE);"; \
		echo "   the next deploy creates it with XNAT_ADMIN_PASSWORD."; \
		exit 1; \
	fi; \
	missing=""; weak=""; \
	for v in $(XNAT_REQUIRED_PASSWORDS); do \
		val="$$(printenv $$v 2>/dev/null)"; \
		if [ -z "$$val" ]; then missing="$$missing $$v"; \
		elif [ "$$val" = "$(XNAT_CREDENTIAL_PLACEHOLDER)" ]; then weak="$$weak $$v"; fi; \
		case "$$(printenv $$v 2>/dev/null)" in \
			xnat|password|admin|postgres|flip) weak="$$weak $$v";; \
		esac; \
	done; \
	if [ -n "$$missing$$weak" ]; then \
		echo "❌ Refusing to deploy XNAT for KIT=$(KIT):"; \
		if [ -n "$$missing" ]; then echo "   empty password(s):$$missing"; fi; \
		if [ -n "$$weak" ]; then echo "   placeholder/weak password(s):$$weak"; fi; \
		echo "   These are substituted into the compose stack with no default, so an empty or"; \
		echo "   placeholder value yields a broken/insecure XNAT (Postgres applies its passwords"; \
		echo "   silently at first initdb). Mint them into the kit file ($(KIT_FILE)) from the"; \
		echo "   repo root with 'make generate-xnat-credentials KIT=$(KIT)$(if $(HUB), HUB=$(HUB))'."; \
		exit 1; \
	fi
endef

# Build XNAT Docker images locally (mirrors CI workflow). Downloads the WAR and plugins from
# upstream on first use (or copies them from ARTIFACTS_DIR=<dir>), verifying the pinned checksums.
# xnat-web builds with --pull: its Tomcat base tag moves, and a stale local copy would differ from CI's.
# XNAT_BUILD_PULL= builds on the local copy instead (a host with no registry route).
XNAT_BUILD_PULL ?= --pull
build:
	@echo "🔧 Building XNAT Docker images..."
	$(MAKE) xnat-war-download
	$(MAKE) xnat-plugins-download
	@echo "🐳 Building xnat-web image..."
	docker build $(XNAT_BUILD_PULL) \
		--build-arg XNAT_VERSION=${XNAT_VERSION} \
		--build-arg TOMCAT_XNAT_FOLDER=${TOMCAT_XNAT_FOLDER} \
		--build-arg XNAT_ROOT=${XNAT_ROOT} \
		--build-arg XNAT_HOME=${XNAT_HOME} \
		-t ${DOCKER_REGISTRY}xnat-web:${XNAT_TAG} \
		xnat/
	@echo "🐳 Building xnat-db image..."
	docker build \
		--build-arg PG_VERSION=${PG_VERSION} \
		-t ${DOCKER_REGISTRY}xnat-db:${XNAT_TAG} \
		postgres/
	@echo "🐳 Building web-proxy image..."
	docker build \
		--build-arg NGINX_VERSION=${NGINX_VERSION} \
		-t ${DOCKER_REGISTRY}web-proxy:${XNAT_TAG} \
		nginx/
	@echo "✅ XNAT Docker images built successfully!"

# Bring up every registered dev XNAT stack — the trust/.env.*.$(ENV) kits ARE
# the list (mirrors trust/Makefile's `up`). Each is a separate sub-make so its
# `-include ../.env.<CODE>.<env>` loads only that trust's kit file. `up-xnat`
# first blocks on `down-xnat` (via `xnat-stack-down`) before `xnat-reset` —
# otherwise a still-running xnat-web container holds the bind-mounted data
# dir's inode and the `sudo rm -rf` in `xnat-reset` silently leaves archive
# writes broken ("Source ... does not exist") so DICOM import fails on the
# next boot.
up:
	@$(call old_kits_hint,../)[ -n "$(call kit_codes,../)" ] || echo "ℹ️  No trust/.env.*.$(ENV) kits found — run 'make register-trusts' (from repo root) first."
	@for kit in $(call kit_codes,../); do \
	  $(MAKE) up-xnat KIT=$$kit || { echo "❌ Failed to start XNAT for trust $$kit"; exit 1; }; \
	done

# Starts or updates XNAT's Compose project, for up-xnat and upgrade-xnat.
XNAT_COMPOSE_UP = XNAT_PATH=${XNAT_PATH} XNAT_TAG=$(XNAT_TAG) \
	XNAT_PORT=$(XNAT_PORT_EFFECTIVE) XNAT_WEB_PORT=$(XNAT_WEB_PORT_EFFECTIVE) \
	XNAT_LOOPBACK_PORT=$(XNAT_LOOPBACK_PORT_EFFECTIVE) \
	XNAT_AETITLE=$(XNAT_AETITLE_EFFECTIVE) PACS_UI_PORT=$(PACS_UI_PORT_EFFECTIVE) \
	TRUST_NETWORK_NAME=$(TRUST_NETWORK) docker compose -p $(XNAT_STACK) ${STACK_FILES} up -d --remove-orphans

# Bring up XNAT for one trust (KIT=Trust_1 / Trust_2): a Compose project of its own, on the
# trust's network. Only the Container Service's jobs run on the host's single-node swarm (FLIP#2356).
# trust/Makefile's up-trust calls this so a trust comes up complete.
#
# In development, check the gitignored plugin cache against artifacts.manifest before tearing down
# a working XNAT. The check never downloads: a cold or stale cache fails here, naming the prep step
# (`make -C trust prepare-artifacts`), and leaves the running stack untouched. Skipped outside
# development, where plugins come baked into the image (see XNAT_PLUGINS_FROM_HOST above).
up-xnat: xnat-first-install-guard create-xnat-network
	$(require_kit)
	$(require_xnat_passwords)
ifeq ($(BUILD),true)
	$(MAKE) build
endif
ifdef XNAT_PLUGINS_FROM_HOST
	$(MAKE) xnat-plugins-check
endif
	$(MAKE) down-xnat KIT=$(KIT)
	$(MAKE) xnat-reset KIT=$(KIT)
	$(MAKE) web-tls KIT=$(KIT)
	$(XNAT_COMPOSE_UP)
	$(MAKE) xnat-configure XNAT_PROJECT=$(XNAT_STACK)


down:
	@$(call old_kits_hint,../)rc=0; for kit in $(call kit_codes,../); do $(MAKE) down-xnat KIT=$$kit || rc=1; done; exit $$rc

down-xnat:
	$(require_kit)
	$(MAKE) xnat-stack-down STACK=$(XNAT_STACK)

# The running xnat-web container of ONE XNAT, found by the labels Compose stamps on every
# container — or, for an XNAT still deployed as a swarm stack (before FLIP#2356, until its
# upgrade moves it), the labels swarm stamps — never by `docker ps --filter name=`. That filter
# is a regular-expression *search*, so on a host that also runs a FLIP_INSTANCE-prefixed stack (`lzastag-xnat1` beside `xnat1`)
# the unprefixed lookup matched both, and `docker exec $$CONTAINER …` became
# `docker exec <id1> <id2> …`, failing with `exec: "<id2>": executable file not found` after
# the stack had deployed — so it was never configured (FLIP#1210). The unprefixed stack is the
# one that loses: its name is a suffix of the prefixed one. `xnat-stack-down` already matched
# on the namespace label; these two complete the set.
# $(1) is the stack name, $(2) the service (xnat-web, xnat-db). Prints the container id(s), one
# per line, like `docker ps -q`.
define xnat_service_container_ids
{ docker ps -q --filter "label=com.docker.compose.project=$(1)" --filter "label=com.docker.compose.service=$(2)"; \
  docker ps -q --filter "label=com.docker.stack.namespace=$(1)" --filter "label=com.docker.swarm.service.name=$(1)_$(2)"; }
endef
define xnat_web_container_ids
$(call xnat_service_container_ids,$(1),xnat-web)
endef

# Refuse to `docker exec` into more than one container. Two ids can only be two tasks of the
# same service — a rolling update still tearing the old one down — and no `docker ps` ordering
# picks between them safely, so name both and stop rather than guess. Reads $$CONTAINER;
# $(1) is the stack name, for the message.
define require_one_xnat_web_container
	case "$$CONTAINER" in *[[:space:]]*) \
		echo "❌ ERROR: more than one $(1)_xnat-web container is running:" $$CONTAINER; \
		echo "   A rolling update may still be tearing the old task down — retry once it has gone."; \
		exit 1;; \
	esac
endef

# The web UI is host-published, and so is the DICOM receiver whenever the kit names a real PACS, so
# their ports must differ. Refused for a mocked-PACS kit too, so it can move to a real PACS without
# reallocating ports. A kit written before the FLIP#993 split sets only XNAT_PORT (then the web UI's
# port), so the web port derives from it and the stack would publish one port twice: xnat-web never
# starts. Checked before
# the first install wipes anything and before an upgrade changes anything (trust/Makefile upgrade-trust).
# The ports come from the kit, and `-include` skips one it cannot find: without this refusal both
# fall back to 8104 and the message would blame ports that are fine. For a real PACS it also checks
# that nothing else holds XNAT_PORT on the node (FLIP#1143). The checks: scripts/xnat_check_ports.sh.
xnat-check-ports:
	$(require_kit)
	@KIT='$(subst ','"'"',$(KIT))' KIT_FILE='$(subst ','"'"',$(KIT_FILE))' XNAT_STACK='$(XNAT_STACK)' \
	  XNAT_PORT='$(subst ','"'"',$(XNAT_PORT_EFFECTIVE))' XNAT_WEB_PORT='$(subst ','"'"',$(XNAT_WEB_PORT_EFFECTIVE))' \
	  XNAT_LOOPBACK_PORT='$(subst ','"'"',$(XNAT_LOOPBACK_PORT_EFFECTIVE))' \
	  REAL_PACS='$(subst ','"'"',$(REAL_PACS))' bash scripts/xnat_check_ports.sh

# ── Release upgrade (FLIP#1204) ───────────────────────────────────────────
# Move a LIVE XNAT to the kit's XNAT_TAG with its data in place: back up the database
# (xnat-upgrade-prepare), recreate the services on the new images (the bind-mounted archive and
# xnat-db-data stay put; XNAT migrates its schema on boot), then re-run the configure pass, which
# converges an already-initialised instance (receiver, DQR, PACS, Container Service, dcm2niix).
# Everything up-xnat does EXCEPT xnat-reset — that rm -rf is why up-xnat can never be the upgrade verb.
#
# upgrade-trust runs xnat-upgrade-prepare itself, before it touches the trust's network, and
# passes XNAT_PREPARED=1: an XNAT still deployed as a swarm stack (before FLIP#2356) is dumped
# while it runs, then removed with the overlay network it needed (trust-network-to-bridge).
# XNAT_TAG ?= DOCKER_TAG, so the tag comes from the kit that upgrade-trust just rewrote.
upgrade-xnat: xnat-check-ports create-xnat-network
	$(require_kit)
	$(require_xnat_passwords)
	@echo "⬆️  Upgrading XNAT $(XNAT_STACK) to $(XNAT_TAG) (data dir $(XNAT_DATA_DIR) kept)..."
	$(if $(XNAT_PREPARED),,$(MAKE) xnat-upgrade-prepare KIT=$(KIT))
	$(MAKE) web-tls KIT=$(KIT)
	$(XNAT_COMPOSE_UP) \
	  || { $(xnat_db_drop_unused_dump); exit 1; }
	$(MAKE) xnat-db-drop-unused-dump KIT=$(KIT)
	$(MAKE) xnat-configure XNAT_PROJECT=$(XNAT_STACK)

# What an upgrade does to a live XNAT before replacing it: make the data dirs a newer release
# mounts, check xnat-web's uid owns them, dump the database, and dump it again for a PostgreSQL
# major change. The ownership check is what turns a pre-1.10 site's upgrade into a loud, one-line
# fix rather than a boot loop: xnat-web is non-root (uid 1001) since the hardening, and an archive
# written by an older root-running xnat-web is unreadable to it.
xnat-upgrade-prepare:
	$(require_kit)
	$(MAKE) xnat-web-dirs KIT=$(KIT)
	@# Check the directories where they are: on the trust host over ssh when Docker is remote
	@# (an EC2 node's upgrade runs this from the admin workstation), locally otherwise — the same
	@# split the first-install reset target makes.
	@xnat_ctx="$$(docker context show)"; \
	xnat_endpoint="$$(docker context inspect "$$xnat_ctx" --format '{{.Endpoints.docker.Host}}' 2>/dev/null)"; \
	case "$$xnat_endpoint" in \
		ssh://*) $(call check_xnat_dir_owner,ssh "$$xnat_ctx" "stat -c '%u:%g' $(XNAT_WEB_DATA_DIRS)",ssh $$xnat_ctx,$(words $(XNAT_WEB_DATA_DIRS))) ;; \
		*) $(call check_xnat_dir_owner,$(call stat_fmt,%u:%g) $(XNAT_WEB_DATA_DIRS),,$(words $(XNAT_WEB_DATA_DIRS))) ;; \
	esac
	$(MAKE) xnat-backup KIT=$(KIT)
	$(MAKE) xnat-db-migrate-dump KIT=$(KIT)

# pg_dumpall of the running xnat-db into $(XNAT_DATA_DIR)/backups/ — the rollback path for an
# XNAT upgrade, whose schema migrations are forward-only, so no running xnat-db is a refusal, not
# a skip. The dump is compressed inside the db container under pipefail, and the host pipeline
# runs under bash + pipefail too, so pg_dumpall's own failure fails the recipe instead of leaving
# gzip a valid stream. One throwaway container writes it into the data dir without sudo and keeps
# it only when it decompresses to pg_dumpall's completion trailer. The db is found by its
# labels, like xnat-web (FLIP#1210). The container runs as xnat-web's uid, the owner of the rest of
# the tree, so the backups stay deletable by the operator under FLIP_UID and a later xnat-reset
# still finds a tree it owns (FLIP#1731); xnat-backup-writable checks it can, before anything is dumped.
# The dump holds every XNAT password hash and token secret, so backups/ and the dump are the owner's
# alone (umask 077, and chmod for a backups/ an earlier upgrade left open).
xnat-backup: SHELL := /bin/bash
xnat-backup: xnat-backup-writable
	$(require_kit)
	@set -o pipefail; \
	db=$$($(call xnat_service_container_ids,$(XNAT_STACK),xnat-db) | head -1); \
	if [ -z "$$db" ]; then \
	  echo "❌ No running $(XNAT_STACK)_xnat-db to back up — refusing to upgrade XNAT without a dump."; \
	  echo "   Check it: docker compose -p $(XNAT_STACK) ps"; \
	  exit 1; \
	fi; \
	dump="backups/xnat-db-$$(date +%Y%m%d-%H%M%S).sql.gz"; \
	echo "💾 Backing up the XNAT database to $(XNAT_DATA_DIR)/$$dump ..."; \
	if docker exec "$$db" sh -c 'set -o pipefail; pg_dumpall -U postgres | gzip -c' \
	     | docker run --rm -i --user $(XNAT_DIR_OWNER) -v "$(XNAT_DATA_DIR):/x" $(HOST_TOOLS_IMAGE) sh -c "set -o pipefail; umask 077; \
	         mkdir -p /x/backups && chmod 700 /x/backups && cat > /x/$$dump \
	         && gzip -dc /x/$$dump | tail -n 5 | grep -q 'PostgreSQL database cluster dump complete' \
	         && ls -l /x/$$dump"; then \
	  exit 0; \
	fi; \
	docker run --rm --user $(XNAT_DIR_OWNER) -v "$(XNAT_DATA_DIR):/x" $(HOST_TOOLS_IMAGE) rm -f "/x/$$dump"; \
	echo "❌ The XNAT database dump failed or is incomplete — no backup was kept, and nothing was upgraded."; \
	exit 1

# The PostgreSQL major the xnat-db image runs (16 from PG_VERSION=16-alpine).
XNAT_DB_PG_MAJOR := $(firstword $(subst ., ,$(subst -, ,$(PG_VERSION))))

# Refuse when either major is not a number: the comparison below would read that as "already moved".
xnat_db_majors_comparable = case "$(1):$(XNAT_DB_PG_MAJOR)" in *[!0-9:]*|:*|*:) \
	echo "❌ Cannot compare xnat-db's PostgreSQL major ('$(1)') with the image's ('$(XNAT_DB_PG_MAJOR)', from PG_VERSION in trust/xnat/.env). Nothing was changed."; exit 1 ;; esac

# Before an upgrade that moves xnat-db to a newer PostgreSQL major (FLIP#1812): stop xnat-web,
# then dump the xnat database beside the running cluster, where the new image restores it on first
# start (trust/xnat/postgres/restore-xnat-dump.sh). The old cluster stays for a rollback until
# xnat-db-remove-old-cluster. A no-op once the running cluster is on that major, as every Compose
# XNAT is (FLIP#2356): a site's last move of major ran while it was still a swarm stack, whose
# xnat-web is scaled here.
xnat-db-migrate-dump:
	$(require_kit)
	@set -e; \
	db=$$($(call xnat_service_container_ids,$(XNAT_STACK),xnat-db) | head -1); \
	[ -n "$$db" ] || { echo "❌ No running $(XNAT_STACK)_xnat-db to dump."; exit 1; }; \
	current=$$(docker exec "$$db" sh -c 'cat "$$PGDATA/PG_VERSION"'); \
	$(call xnat_db_majors_comparable,$$current); \
	[ "$$current" -lt $(XNAT_DB_PG_MAJOR) ] || exit 0; \
	echo "⬆️  xnat-db moves from PostgreSQL $$current to $(XNAT_DB_PG_MAJOR): stopping xnat-web and dumping the xnat database for the new server to restore."; \
	docker service scale --detach=false $(XNAT_STACK)_xnat-web=0; \
	docker exec -i "$$db" sh -s $(XNAT_DB_PG_MAJOR) < scripts/xnat_db_migrate_dump.sh || { \
	  echo "❌ The dump failed, so nothing was upgraded. Starting xnat-web again on PostgreSQL $$current."; \
	  docker service scale --detach $(XNAT_STACK)_xnat-web=1; exit 1; }

# After the deploy: a dump still inside the live data dir means xnat-db stayed on the old major (the
# kit's XNAT_TAG pins an older release). The database goes on changing, so the dump must not wait
# there for a later start of the new image to restore. upgrade-xnat runs it after a deploy that
# failed too, which can leave the old server running.
xnat_db_drop_unused_dump = db=$$($(call xnat_service_container_ids,$(XNAT_STACK),xnat-db) | head -1); \
	[ -z "$$db" ] || docker exec -i "$$db" sh -s < scripts/xnat_db_drop_unused_dump.sh
xnat-db-drop-unused-dump:
	$(require_kit)
	@$(xnat_db_drop_unused_dump)

# Once XNAT is confirmed on the new major: list the older cluster an upgrade kept for a rollback,
# and delete it with YES=1.
xnat-db-remove-old-cluster:
	$(require_kit)
	@db=$$($(call xnat_service_container_ids,$(XNAT_STACK),xnat-db) | head -1); \
	[ -n "$$db" ] || { echo "❌ No running $(XNAT_STACK)_xnat-db."; exit 1; }; \
	docker exec -i "$$db" sh -s -- $(if $(YES),--delete) < scripts/xnat_db_remove_old_cluster.sh

# Can xnat-backup's uid write $(XNAT_DATA_DIR)/backups (or create it)? Upgrades before FLIP#1731
# wrote backups/ as root. A refusal names the one-time fix for the case it found. upgrade-trust
# runs this before it pulls anything, so a refused upgrade leaves the whole site on its release.
xnat-backup-writable:
	$(require_kit)
	@rc=0; docker run --rm --user $(XNAT_DIR_OWNER) -v "$(XNAT_DATA_DIR):/x" $(HOST_TOOLS_IMAGE) \
	  sh -c 'if [ -e /x/backups ]; then [ -w /x/backups ] || exit 3; else [ -w /x/. ] || exit 4; fi' || rc=$$?; \
	case $$rc in \
	  0) ;; \
	  3) echo "❌ $(XNAT_DATA_DIR)/backups is not writable by uid $(XNAT_DIR_OWNER), which writes the XNAT backup (an"; \
	     echo "   upgrade before FLIP#1731 made it as root). Nothing was dumped or upgraded. As root on the host, once:"; \
	     echo "   chown -R $(XNAT_DIR_OWNER) $(XNAT_DATA_DIR)/backups"; exit 1 ;; \
	  4) echo "❌ $(XNAT_DATA_DIR) is not writable by uid $(XNAT_DIR_OWNER), which creates backups/ in it for the XNAT"; \
	     echo "   backup. Nothing was dumped or upgraded. As root on the host, once:"; \
	     echo "   mkdir $(XNAT_DATA_DIR)/backups && chown $(XNAT_DIR_OWNER) $(XNAT_DATA_DIR)/backups"; exit 1 ;; \
	  *) echo "❌ Could not check that uid $(XNAT_DIR_OWNER) can write $(XNAT_DATA_DIR)/backups (docker run failed)."; exit 1 ;; \
	esac

# Create the xnat-web bind-mount sources a live site lacks, as xnat-web's uid: Docker would create a
# missing mount source as root, which xnat-web cannot write. prearchive/ is the one sites installed before FLIP#1818
# lack. A throwaway container, like xnat-backup's, needs no sudo and reaches a remote Docker host too.
# upgrade-trust runs this before it pulls anything, like xnat-backup-writable.
# A tree with no archive/ is not a live site's (every install makes it): refused, or the dirs made
# here would pass upgrade-xnat's ownership check and XNAT would be redeployed onto an empty tree.
xnat-web-dirs:
	$(require_kit)
	@rc=0; docker run --rm --user $(XNAT_DIR_OWNER) -v "$(XNAT_DATA_DIR):/x" $(HOST_TOOLS_IMAGE) \
	  sh -c '[ -d /x/xnat-data/archive ] || exit 3; \
	         mkdir -p $(patsubst $(XNAT_DATA_DIR)/%,/x/%,$(XNAT_WEB_DATA_DIRS)) || exit 4' || rc=$$?; \
	case $$rc in \
	  0) ;; \
	  3) echo "❌ $(XNAT_DATA_DIR)/xnat-data/archive does not exist: the kit's XNAT_DATA_DIR is not this site's XNAT"; \
	     echo "   tree. Nothing was upgraded. Point XNAT_DATA_DIR at the tree the site was installed with."; exit 1 ;; \
	  4) echo "❌ uid $(XNAT_DIR_OWNER) could not create the XNAT data dirs under $(XNAT_DATA_DIR)/xnat-data."; \
	     echo "   Nothing was upgraded. As root on the host, once:"; \
	     echo "   chown -R $(XNAT_DIR_OWNER) $(XNAT_DATA_DIR)/xnat-data"; exit 1 ;; \
	  *) echo "❌ Could not create the XNAT data dirs under $(XNAT_DATA_DIR)/xnat-data (docker run failed)."; exit 1 ;; \
	esac

# The web UIs' certificate (FLIP#2524, #2549). A kit that sets WEB_TLS_CERT_FILE and WEB_TLS_KEY_FILE
# (paths on this machine; the certificate file holds the chain, leaf first) has them copied into the XNAT
# tree's tls/, as tls.crt and tls.key, owned by web-proxy's uid. They are streamed through a throwaway
# container, like xnat-web-dirs's, so a key only the operator can read still gets there, and a remote
# Docker host too. With neither, nothing is copied: nginx/30-web-tls.sh makes a self-signed one on
# web-proxy's first start and keeps it. Run before every start of the stack, so an upgrade brings a
# renewed certificate, and by hand to bring one sooner: web-proxy reloads within a few minutes of the files
# changing, without a restart (nginx/50-web-tls-reload.sh).
web-tls:
	$(require_kit)
	@cert='$(subst ','"'"',$(WEB_TLS_CERT_FILE))'; key='$(subst ','"'"',$(WEB_TLS_KEY_FILE))'; \
	if [ -z "$$cert$$key" ]; then \
	  echo "🔐 No WEB_TLS_CERT_FILE in the kit: web-proxy keeps the certificate in $(XNAT_DATA_DIR)/xnat-data/tls,"; \
	  echo "   or makes a self-signed one there (its CA: ca.crt)."; \
	  exit 0; \
	fi; \
	if [ -z "$$cert" ] || [ -z "$$key" ]; then \
	  echo "❌ The kit sets one of WEB_TLS_CERT_FILE and WEB_TLS_KEY_FILE: set both, or neither for a self-signed certificate."; exit 1; \
	fi; \
	for f in "$$cert" "$$key"; do \
	  [ -r "$$f" ] || { echo "❌ $$f (from the kit's WEB_TLS_*_FILE) is not a readable file on this machine."; exit 1; }; \
	done; \
	tls=/x/xnat-data/tls; \
	run() { docker run --rm -i --user $(XNAT_DIR_OWNER) -v "$(XNAT_DATA_DIR):/x" $(HOST_TOOLS_IMAGE) sh -c "umask 077; $$1"; }; \
	run "mkdir -p $$tls && cat > $$tls/tls.crt.new" < "$$cert" \
	  && run "cat > $$tls/tls.key.new && chmod 644 $$tls/tls.crt.new && mv $$tls/tls.crt.new $$tls/tls.crt \
	          && mv $$tls/tls.key.new $$tls/tls.key && rm -f $$tls/self-signed.names" < "$$key" \
	  || { echo "❌ Could not copy the site's certificate into $(XNAT_DATA_DIR)/xnat-data/tls as uid $(XNAT_DIR_OWNER)."; exit 1; }; \
	echo "🔐 The site's certificate ($$cert) is in $(XNAT_DATA_DIR)/xnat-data/tls."

# Get a shell in the running xnat-web container for the selected trust.
xnat-shell:
	$(require_kit)
	CONTAINER=$$($(call xnat_web_container_ids,$(XNAT_STACK))); \
	$(call require_one_xnat_web_container,$(XNAT_STACK)); \
	docker exec -it $$CONTAINER bash

# Remove one XNAT and BLOCK until all its containers are gone: its Compose project, and the
# swarm stack of the same name it was deployed as before FLIP#2356. `docker stack rm` is
# asynchronous; callers that then delete the bind-mounted host directories (see `xnat-reset`)
# must wait for the containers to release those mounts first. VOLUMES=1 removes the project's
# volumes too (reset-data-xnat).
# Usage: $(MAKE) xnat-stack-down STACK=<project-name> [VOLUMES=1]
xnat-stack-down:
	@[ -n "$(STACK)" ] || (echo "❌ STACK is required"; exit 1)
	@echo "🧹 Removing XNAT $(STACK) if present..."
	@docker compose -p $(STACK) down$(if $(VOLUMES), --volumes) 2>/dev/null || true
	@if docker stack ls --format '{{.Name}}' 2>/dev/null | grep -qx '$(STACK)'; then docker stack rm $(STACK); fi
	@elapsed=0; \
	while [ -n "$$(docker ps -aq --filter label=com.docker.stack.namespace=$(STACK) 2>/dev/null)$$(docker ps -aq --filter label=com.docker.compose.project=$(STACK) 2>/dev/null)" ]; do \
		if [ $$elapsed -ge 120 ]; then \
			echo "❌ ERROR: $(STACK) containers still running after 120s"; exit 1; \
		fi; \
		echo "⏳ Waiting for $(STACK) containers to stop ($${elapsed}s)..."; \
		sleep 2; elapsed=$$((elapsed + 2)); \
	done
	@echo "✅ $(STACK) fully removed."

# The XNAT half of `make -C trust reset-data` (FLIP#2493): remove this kit's XNAT with its
# volumes, then delete its data directory. Development only; the next `up` re-creates it.
reset-data-xnat:
	$(require_kit)
	@[ -z "$(IS_DEPLOYED)" ] || { echo "❌ reset-data-xnat deletes XNAT's data and is for development trusts only." >&2; exit 1; }
	$(MAKE) xnat-stack-down STACK=$(XNAT_STACK) VOLUMES=1
	$(call remove_trees,"$(XNAT_DATA_DIR)")

# Stop every kit's XNAT stack, then `docker system prune -f`, which removes every stopped container,
# unused network and dangling image on the HOST, FLIP's or not (volumes are left alone). Asks first, before
# anything stops; YES=1 skips the question.
clean:
	@[ -n "$(filter-out 0 false no,$(YES))" ] || { \
		echo "This stops every XNAT stack, then runs 'docker system prune -f' on the WHOLE host."; \
		printf "Type yes to continue: "; \
		read answer; [ "$$answer" = yes ] || { echo "Nothing removed."; exit 1; }; }
	$(MAKE) down
	docker system prune -f

# The third-party artifact caches (FLIP#1292). scripts/xnat_artifacts.sh reads artifacts.manifest:
# `fetch` keeps every file whose SHA-256 already matches and downloads the rest from the pinned
# upstream URL (or copies it from ARTIFACTS_DIR=<dir> on a host with no internet route); `check`
# only verifies and never downloads. No AWS access or bucket is involved: the files are public
# upstream downloads that FLIP does not redistribute.
#
# The WAR goes into the xnat-web Docker build context, the plugins into the dev bind-mount cache.
xnat-war-download:
	@./scripts/xnat_artifacts.sh fetch war xnat/build-artifacts

xnat-plugins-download:
	@./scripts/xnat_artifacts.sh fetch plugin xnat/plugins

xnat-plugins-check:
	@./scripts/xnat_artifacts.sh check plugin xnat/plugins

# Refuses, before anything is stopped, to run a first-install verb over an XNAT that holds data (FLIP#2286).
# up-xnat, and so up-trust and restart-trust, delete the archive and the database below; on a deployed trust that
# was one mistyped verb away. Development (HUB unset) resets as before. RESET_XNAT=1 is the deliberate wipe, and
# what automation that re-installs a node passes. Like xnat-reset it fails closed: an unresolvable Docker context,
# an ssh or sudo that fails, or a directory find cannot read counts as data. `find -H` follows an XNAT_DATA_DIR
# that is itself a symlink to the real volume.
xnat-first-install-guard:
	$(require_kit)
	@[ -n "$(IS_DEPLOYED)" ] && [ "$(RESET_XNAT)" != 1 ] || exit 0; \
	held=""; \
	if ! xnat_ctx="$$(docker context show)" || \
		! xnat_endpoint="$$(docker context inspect "$$xnat_ctx" --format '{{.Endpoints.docker.Host}}')"; then \
		held="(could not be checked: the Docker context did not resolve)"; \
	else case "$$xnat_endpoint" in \
		ssh://*) held=$$(ssh "$$xnat_ctx" "sudo test ! -e $(XNAT_DATA_DIR) || sudo find -H $(XNAT_DATA_DIR) -mindepth 1 ! -type d -print -quit") \
			|| held="(could not be checked over ssh on '$$xnat_ctx')";; \
		*) held=$$([ ! -e $(XNAT_DATA_DIR) ] || find -H $(XNAT_DATA_DIR) -mindepth 1 ! -type d -print 2>&1 | head -n 1);; \
	esac; fi; \
	[ -z "$$held" ] || { \
		case "$$held" in \
			"(could not"*) echo "❌ $(XNAT_DATA_DIR) $$held, and this first-install command deletes XNAT's archive and database.";; \
			*) echo "❌ $(XNAT_DATA_DIR) holds XNAT data, and this is a first-install command: it deletes XNAT's archive and database.";; \
		esac; \
		echo "   Nothing has been stopped or deleted."; \
		echo "   To move this trust to a release, or apply a changed kit:  make -C trust upgrade-trust KIT=$(KIT) HUB=$(HUB)"; \
		echo "   To start XNAT again from empty, losing what it holds:      add RESET_XNAT=1"; \
		exit 1; }

# Creates the data-volume directory structure for one trust's XNAT stack and
# wipes any previous data where it may (the branches below). The directories are made before XNAT
# starts, as xnat-web's uid (Docker would make a missing one as root); the wipe avoids stale bind mounts from a prior run
# (the second xnat-web otherwise crash-loops on a locked SQLite index).
# Data dir defaults vary by HUB — see the XNAT_DATA_DIR comment above
# for the resolution rule and how to override per-host.
#
# The remote deployed branch provisions over ssh under sudo, on a host FLIP administers. The
# local one does it directly as root, or unprivileged when the operator is the container uid and
# owns the tree (the kit's FLIP_UID, FLIP#1731); any other non-root operator deletes nothing and
# only checks the empty tree `make -C trust prepare-host-dirs` made as root, refusing one that
# holds files (FLIP#1723). The development branch provisions under sudo,
# unless the invoking user IS the container uid, holds its gid and already owns
# every directory under the tree — then the wipe, mkdir and chown all succeed
# unprivileged (unlink needs write on the parent directory, so files a root-running
# container left behind need no sudo either) and a password prompt would buy
# nothing. The fallback matters: an unprivileged `mkdir -p` creates the tree owned
# by the invoking user, and the chown to 1001 that follows then fails with EPERM on
# every host whose developer is not themselves uid 1001 — so the ownership the
# guard requires could never be reached, and `make up` would abort here. A
# root-created directory (a mount source Docker made before the tree existed) also
# takes the sudo path, since only root can empty it.
#
# `set -e` also makes the two `docker context` probes fatal, which is deliberate.
# Letting them fall through to the local branch (the pre-FLIP#1095 behaviour) means
# a mistyped or unreachable DOCKER_CONTEXT silently runs `sudo rm -rf
# $(XNAT_DATA_DIR)` against the *operator's own machine* while they believe they
# are resetting a remote trust host. Aborting on an unresolvable context is the
# safer failure.
xnat-reset: xnat-check-ports
	$(require_kit)
	@case "$$(pwd)" in */trust/xnat) ;; *) \
		echo "ERROR: xnat-reset must be run from the trust/xnat/ directory (pwd: $$(pwd))"; exit 1;; \
	esac
	@set -e; \
	echo "Deleting previous XNAT data and creating new directories for $(KIT) ..."; \
	if [ -n "$(IS_DEPLOYED)" ]; then \
		echo "  📍 Using prod data dir: $(XNAT_DATA_DIR)/"; \
		xnat_ctx="$$(docker context show)"; \
		xnat_endpoint="$$(docker context inspect "$$xnat_ctx" --format '{{.Endpoints.docker.Host}}' 2>/dev/null)"; \
		case "$$xnat_endpoint" in \
			ssh://*) \
				echo "  🛰️  remote Docker host (context '$$xnat_ctx') — resetting XNAT dirs on the trust host via ssh"; \
				ssh "$$xnat_ctx" "sudo rm -rf $(XNAT_DATA_DIR) && sudo mkdir -p $(XNAT_DATA_DIRS) && sudo chown -R $(XNAT_DIR_OWNER) $(XNAT_DATA_DIR)"; \
				$(call check_xnat_dir_owner,ssh "$$xnat_ctx" "stat -c '%u:%g' $(XNAT_DATA_DIRS)",ssh $$xnat_ctx); \
				;; \
			*) \
				echo "  💻 local docker context '$$xnat_ctx' ($$xnat_endpoint) — resetting XNAT dirs on this host"; \
				if [ "$$(id -u)" = 0 ]; then \
					rm -rf $(XNAT_DATA_DIR) && mkdir -p $(XNAT_DATA_DIRS) && chown -R $(XNAT_DIR_OWNER) $(XNAT_DATA_DIR) \
					  || { echo "❌  could not wipe and re-create $(XNAT_DATA_DIR) (a mount still in use?)"; exit 1; }; \
				elif $(operator_owns_xnat_tree); then \
					echo "  🔓 Operator is uid $(XNAT_CONTAINER_UID) and owns the tree — resetting it without root (FLIP#1731)"; \
					rm -rf $(XNAT_DATA_DIR) && mkdir -p $(XNAT_DATA_DIRS) && chown -R $(XNAT_DIR_OWNER) $(XNAT_DATA_DIR) \
					  || { echo "❌  uid $$(id -u) could not wipe and re-create $(XNAT_DATA_DIR): its parent must be writable by you, or exist already."; \
					       $(prepare_host_dirs_hint); exit 1; }; \
				else \
					echo "  👤 not root — deleting nothing, checking the tree prepare-host-dirs made (FLIP#1723)"; \
					if [ -d $(XNAT_DATA_DIR) ] && [ -n "$$(find $(XNAT_DATA_DIR) -mindepth 1 ! -type d -print 2>&1 | head -n 1)" ]; then \
						others=$$(find $(XNAT_DATA_DIR) ! -user $$(id -u) -print0 2>/dev/null | xargs -0 $(call stat_fmt,%u) 2>/dev/null | sort -un | paste -sd, -); \
						echo "❌  $(XNAT_DATA_DIR) holds files, or directories uid $$(id -u) cannot read, from an earlier install. This first install"; \
						echo "    starts XNAT fresh, and uid $$(id -u) cannot wipe and re-create the tree for uid $(XNAT_CONTAINER_UID)$${others:+ (files owned by uid $$others are in the way)}. As root on this host:"; \
						if [ "$$(id -u)" = "$(XNAT_CONTAINER_UID)" ]; then \
							echo "    rm -rf $(XNAT_DATA_DIR)    # then re-run this as yourself: an absent tree you re-create unprivileged"; \
						else \
							echo "    rm -rf $(XNAT_DATA_DIR) && make -C trust prepare-host-dirs KIT=$(KIT)$(if $(HUB), HUB=$(HUB))"; \
						fi; \
						exit 1; \
					fi; \
				fi; \
				$(call check_xnat_dir_owner,$(call stat_fmt,%u:%g) $(XNAT_WEB_DATA_DIRS),,$(words $(XNAT_WEB_DATA_DIRS))); \
				;; \
		esac; \
	else \
		echo "  📍 Using dev data dir: $(XNAT_DATA_DIR)/"; \
		if $(operator_owns_xnat_tree); then \
			echo "  🔓 Operator is uid $(XNAT_CONTAINER_UID) and owns every directory in the tree — no sudo needed"; \
			priv=""; \
		else \
			priv="sudo"; \
		fi; \
		$$priv rm -rf $(XNAT_DATA_DIR); \
		$$priv mkdir -p $(XNAT_DATA_DIRS); \
		$$priv chown -R $(XNAT_DIR_OWNER) $(XNAT_DATA_DIR); \
		$(call check_xnat_dir_owner,$(call stat_fmt,%u:%g) $(XNAT_DATA_DIRS)); \
	fi

# The XNAT half of `make -C trust prepare-host-dirs` (FLIP#1723): the bind-mount sources, owned by
# xnat-web's uid. Run as root; it deletes nothing (xnat-reset is the destructive first-install step).
# xnat-db-data is created but never re-owned: Postgres's entrypoint takes it on first boot, and
# re-owning it beside a running xnat-db would lock Postgres out of its own data (upgrade-xnat's
# ownership guard points here from a live site).
xnat-prepare-dirs:
	$(require_kit)
	mkdir -p $(XNAT_DATA_DIRS)
	chown $(XNAT_DIR_OWNER) $(XNAT_DATA_DIR) $(XNAT_DATA_DIR)/xnat-data $(XNAT_WEB_DATA_DIRS)
	@$(call check_xnat_dir_owner,$(call stat_fmt,%u:%g) $(XNAT_WEB_DATA_DIRS),,$(words $(XNAT_WEB_DATA_DIRS)))

# Configure an XNAT instance with initial settings and run dcm2niix setup.
# Usage: make xnat-configure XNAT_PROJECT=<stack-name>
# The configure logs are written by the HOST side of the pipe, into the bind-mounted config dir
# the developer owns. Writing them from inside the container is what used to fail: xnat-web runs
# as uid 1001, and on a host where the developer's uid differs the mounted dir is not writable by
# it, so `tee` reported "Permission denied" and, under pipefail, turned a completed configuration
# into an aborted bring-up (the dcm2niix step never ran). pipefail is kept — on the host, via
# bash — so a failing configure script still fails the target. The log path is anchored on
# $(XNAT_PATH) (this directory), not the caller's cwd: the test harness runs the recipe from elsewhere.
# The `rm -f` first: a log left by a pre-hardening deploy (root-running xnat-web) is root-owned, and
# `tee` cannot truncate it — it still streams but exits non-zero, which under pipefail would report a
# completed configure as a failed bring-up. The developer owns the dir, so unlinking it is allowed.
# XNAT_CONFIGURE_LOG_DIR is where they land (the tests point it at a temp dir so the shimmed recipe
# does not leave fixture logs in the checkout); it is quoted everywhere it is used.
# XNAT_PLUGIN_READINESS_ROSTER=1: configuration runs inside xnat-web, where the plugin jars are the
# ones XNAT loaded, so the readiness wait can check XNAT loaded every one (wait-for-xnat-plugins.sh).
XNAT_CONFIGURE_LOG_DIR ?= $(XNAT_PATH)/xnat/config
xnat-configure:
	@[ -n "$(XNAT_PROJECT)" ] || (echo "❌ XNAT_PROJECT is required"; exit 1)
	@echo "⏳ Waiting for $(XNAT_PROJECT)_xnat-web container to be ready..."
	@elapsed=0; while [ "$$($(call xnat_web_container_ids,$(XNAT_PROJECT)))" = "" ]; do \
		if [ $$elapsed -ge 120 ]; then echo "❌ ERROR: $(XNAT_PROJECT)_xnat-web container never started"; exit 1; fi; \
		echo "  Waiting for container..."; sleep 5; elapsed=$$((elapsed + 5)); \
	done
	CONTAINER=$$($(call xnat_web_container_ids,$(XNAT_PROJECT))); \
	[ -n "$$CONTAINER" ] || { echo "❌ ERROR: $(XNAT_PROJECT)_xnat-web container not found at configure time"; exit 1; }; \
	$(call require_one_xnat_web_container,$(XNAT_PROJECT)); \
	rm -f "$(XNAT_CONFIGURE_LOG_DIR)/configure-xnat-$(XNAT_PROJECT).log" "$(XNAT_CONFIGURE_LOG_DIR)/configure-dcm2niix-$(XNAT_PROJECT).log"; \
	bash -o pipefail -c "docker exec -e XNAT_PLUGIN_READINESS_ROSTER=1 $$CONTAINER bash -c 'cd /data/xnat/config && bash configure-xnat.sh' 2>&1 | tee '$(XNAT_CONFIGURE_LOG_DIR)/configure-xnat-$(XNAT_PROJECT).log'" && \
	bash -o pipefail -c "docker exec $$CONTAINER bash -c 'cd /data/xnat/config && bash configure-dcm2niix.sh' 2>&1 | tee '$(XNAT_CONFIGURE_LOG_DIR)/configure-dcm2niix-$(XNAT_PROJECT).log'"
	$(MAKE) xnat-configure-export-mask XNAT_PROJECT=$(XNAT_PROJECT)
	$(MAKE) xnat-configure-nifti-to-seg XNAT_PROJECT=$(XNAT_PROJECT)

# export_mask (DICOM-SEG -> NIfTI) is registered ONLY when this trust runs MONAI Label.
#
# It is deliberately NOT part of the unconditional chain above. The command it registers
# launches a converter container, and its subscription is site-wide (a DICOM-SEG can be
# created in any project by anyone using the OHIF viewer, so there is no per-project opt-in
# like dcm2niix's dicom_to_nifti flag). A trust that never enables MONAI Label has no OHIF
# viewer plugin installed, so it can never produce the assessors this reacts to — registering
# it there would add a converter image and a site-wide event subscription that trust never
# asked for. Gating also keeps the unconditional bring-up path free of a new failure point:
# in stag/prod the config dir comes from the image (xnat/Dockerfile `ADD config`) — only the
# development stack bind-mounts it from the host (docker-compose-stack.development.yml) — so
# against an xnat-web image predating this feature the script simply does not exist there.
#
# Consequence of gating (documented in trust/README.md): a trust that turns MONAI Label on
# later must re-run `make -C trust/xnat xnat-configure KIT=<CODE>` (or bring XNAT up again)
# to register the command and subscription.
xnat-configure-export-mask:
ifeq ($(strip $(MONAI_LABEL)),true)
	@[ -n "$(XNAT_PROJECT)" ] || (echo "❌ XNAT_PROJECT is required"; exit 1)
	@echo "🧠 MONAI_LABEL=true — registering the export_mask (DICOM-SEG → NIfTI) command..."
	CONTAINER=$$($(call xnat_web_container_ids,$(XNAT_PROJECT))); \
	[ -n "$$CONTAINER" ] || { echo "❌ ERROR: $(XNAT_PROJECT)_xnat-web container not found"; exit 1; }; \
	$(call require_one_xnat_web_container,$(XNAT_PROJECT)); \
	docker exec $$CONTAINER bash -c 'test -f /data/xnat/config/configure-export-mask.sh' || { \
		echo "❌ ERROR: configure-export-mask.sh is not in this xnat-web image."; \
		echo "   The XNAT config dir is baked into the image, so MONAI_LABEL=true needs an"; \
		echo "   xnat-web image that carries it — rebuild, or bump XNAT_TAG to a newer tag."; \
		exit 1; }; \
	rm -f "$(XNAT_CONFIGURE_LOG_DIR)/configure-export-mask-$(XNAT_PROJECT).log"; \
	bash -o pipefail -c "docker exec $$CONTAINER bash -c 'cd /data/xnat/config && bash configure-export-mask.sh' 2>&1 | tee '$(XNAT_CONFIGURE_LOG_DIR)/configure-export-mask-$(XNAT_PROJECT).log'"
else
	@echo "⏭️  MONAI_LABEL is not true — skipping export_mask registration."
endif

# nifti_to_seg (an FL job's NIfTI masks -> a DICOM-SEG the OHIF viewer draws, FLIP#1945) is registered
# only when the kit sets NIFTI_TO_SEG=true, as export_mask is gated on MONAI_LABEL: it adds a converter
# image and a site-wide subscription (on resources labelled NIFTI_SEG, which flip.add_mask writes) that a
# trust running no such job never needs, and every bring-up and upgrade re-runs xnat-configure.
# Against an xnat-web image that predates it the script is absent; that skips, rather than failing.
xnat-configure-nifti-to-seg:
ifeq ($(strip $(NIFTI_TO_SEG)),true)
	@[ -n "$(XNAT_PROJECT)" ] || (echo "❌ XNAT_PROJECT is required"; exit 1)
	CONTAINER=$$($(call xnat_web_container_ids,$(XNAT_PROJECT))); \
	[ -n "$$CONTAINER" ] || { echo "❌ ERROR: $(XNAT_PROJECT)_xnat-web container not found"; exit 1; }; \
	$(call require_one_xnat_web_container,$(XNAT_PROJECT)); \
	if ! docker exec $$CONTAINER bash -c 'test -f /data/xnat/config/configure-nifti-to-seg.sh'; then \
		echo "⏭️  configure-nifti-to-seg.sh is not in this xnat-web image — skipping nifti_to_seg registration."; \
		exit 0; fi; \
	rm -f "$(XNAT_CONFIGURE_LOG_DIR)/configure-nifti-to-seg-$(XNAT_PROJECT).log"; \
	bash -o pipefail -c "docker exec $$CONTAINER bash -c 'cd /data/xnat/config && bash configure-nifti-to-seg.sh' 2>&1 | tee '$(XNAT_CONFIGURE_LOG_DIR)/configure-nifti-to-seg-$(XNAT_PROJECT).log'"
else
	@echo "⏭️  NIFTI_TO_SEG is not true — skipping nifti_to_seg registration."
endif

# Guard: XNAT and the trust core services must share one network. up-trust brings the trust
# compose up before invoking us, so the trust's real attachment is observable — compare it
# rather than assume both sides derived the same FLIP_INSTANCE. A mismatch (most likely the
# standalone path with FLIP_INSTANCE unset) otherwise deploys a healthy-looking XNAT that
# imaging-api cannot reach, surfacing much later as an opaque image-pull failure.
# Judged on imaging-api, the trust service that calls XNAT: not on any container of the project, since the
# fl-client is deliberately on no trust network (FLIP-SR-102) and would read as a mismatch.
define check_network_matches_trust
	@actual=$$(docker ps --filter "label=com.docker.compose.project=$(TRUST_PROJECT)" \
		--filter "label=com.docker.compose.service=imaging-api" -q 2>/dev/null | head -1); \
	if [ -n "$$actual" ]; then \
	  nets=$$(docker inspect "$$actual" --format '{{range $$k, $$v := .NetworkSettings.Networks}}{{$$k}} {{end}}' 2>/dev/null); \
	  case " $$nets " in \
	    *" $(TRUST_NETWORK) "*) ;; \
	    *) echo "❌ XNAT would use $(TRUST_NETWORK), but $(TRUST_PROJECT) is on: $$nets"; \
	       echo "   They must share a trust network or imaging-api cannot reach XNAT."; \
	       echo "   Re-run with FLIP_INSTANCE set to the instance that owns $(TRUST_PROJECT)"; \
	       echo "   (or unset it, if that trust belongs to the default instance)."; \
	       exit 1;; \
	  esac; \
	fi
endef

create-xnat-network:
	$(require_kit)
	$(check_network_matches_trust)
	@echo "🔧 Ensuring the trust's bridge network $(TRUST_NETWORK) exists..."
	$(call ensure_trust_network,$(TRUST_NETWORK),$(TRUST_NETWORK_SUBNET))

# Anonymization-script tests (pure Python; no XNAT or Docker required). They read no kit: once this Makefile has
# read one (KIT= here or in the shell), every key in it is exported to them and changes the recipes they render.
test unit_test local_test:
	$(if $(wildcard $(KIT_FILE)),$(error The XNAT tests read no kit, but $(KIT_FILE) was read: \
		run them without KIT or KIT_FILE))
	$(MAKE) -C tests $@
