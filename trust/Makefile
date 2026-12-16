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

.PHONY: build up _dev-host-ready down prepare-artifacts up-trust down-trust create-trust-network selftest-node check-node _declared-hashes restart-trust reset-data reset-data-kit xnat-first-install-guard upgrade-trust _upgrade-trust-apply up-trust-ec2 down-trust-ec2 \
	up-fl-clients up-fl-clients-kit down-fl-clients down-fl-clients-kit onboard-onprem-trust \
	create-networks remove-networks recreate-networks migrate-trust-layout tests \
	seed-omop seed-orthanc seed seed-trusts remove-stray-studies ensure-seeded prepare-omop check-omop wait-omop-db omop-db-roles wait-pacs load-synthea-ehr load-adni-cohort \
	publish-trust-data test-trust-data-tools integration_test require-xnat-aetitle check-governance reload-governance prepare-host-dirs \
	reconvert-nifti install-kit rotate-internal-service-key require-kit-file help
# HUB selects the compose-file suffix (__DCKR_SUFFIX: every deployed environment
# runs the prod compose) and the kit-file env token (ENV: .env.<CODE>.stag / .prod,
# the files the AWS-side register-trusts writes), both from ../deploy/env_mode.mk.
include ../deploy/env_mode.mk

# The trust stack runs against the per-trust kit file (trust/.env.<KIT>.<env>) as the
# single source of truth — no hub `.env.*` include. A remote trust operator
# only ever has their kit file, and we want a hub-admin dev box to fail loud
# on a stale kit rather than silently fall back to hub env values. The kit
# file's "Hub-shared (managed)" section, populated by `make register-trusts`
# / `make sync-trust-kits`, carries the values that used to flow from hub env
# (AES_KEY_BASE64, CENTRAL_HUB_API_URL, DOCKER_*, FL_BACKEND, NLB_SUBDOMAIN,
# etc.) — see HUB_SHARED_ENV_KEYS in flip-api/src/flip_api/scripts/register_trust.py.
# Kit includes must come BEFORE fl_backend.mk so its $(FL_BACKEND)-derived
# vars resolve against the kit's value, not fl_backend.mk's fallback default.
# Kit file is named by the trust CODE + env: trust/.env.<CODE>.<env>, or an old name
# resolved by env_mode.mk's kit_file (which prints the rename once, via kit_hint). A KIT_FILE
# given outright is not looked up at all.
ifeq ($(origin KIT_FILE),undefined)
KIT_FILE := $(call kit_file,,$(KIT))
endif
-include $(KIT_FILE)
# Orthanc's plain HTTP, on the host's loopback only: PACS_UI_PORT is web-proxy's HTTPS listener for its UI,
# which is not up before the XNAT stack (FLIP#2549). PACS_UI_PORT + 10000 unless the kit sets it, as
# XNAT_LOOPBACK_PORT is for xnat-web. Exported for the compose files, which read it.
export PACS_LOOPBACK_PORT := $(or $(PACS_LOOPBACK_PORT),$(if $(PACS_UI_PORT),$(shell expr $(PACS_UI_PORT) + 10000 2>/dev/null)))
ifneq ($(strip $(PACS_UI_PORT)$(PACS_LOOPBACK_PORT)),)
ifeq ($(shell [ "$(PACS_LOOPBACK_PORT)" -ge 1 ] 2>/dev/null && [ "$(PACS_LOOPBACK_PORT)" -le 65535 ] && echo ok),)
$(error PACS_LOOPBACK_PORT is '$(PACS_LOOPBACK_PORT)' (PACS_UI_PORT is '$(PACS_UI_PORT)'), not a port: set PACS_UI_PORT to a port below 55536, or PACS_LOOPBACK_PORT to a free one, in $(or $(KIT_FILE),the kit file))
endif
endif
# MONAI_LABEL_PORT is web-proxy's HTTPS listener, and the https viewer blocks an http MONAI Label as
# mixed content, so a kit's old http address is refused rather than left to fail in the browser (FLIP#2549).
ifeq ($(strip $(MONAI_LABEL)),true)
ifneq ($(filter http://%,$(strip $(MONAI_LABEL_PUBLIC_URL))),)
$(error MONAI_LABEL_PUBLIC_URL is $(strip $(MONAI_LABEL_PUBLIC_URL)), but web-proxy serves MONAI Label over https: set it to $(patsubst http://%,https://%,$(strip $(MONAI_LABEL_PUBLIC_URL))) in $(or $(KIT_FILE),the kit file))
endif
endif
include ../deploy/data_root.mk
FLIP_DATA_ROOT := $(or $(FLIP_DATA_ROOT),$(dev_data_root))

# The fl-client runs researcher code, so it never holds the trust-internal key: it gets this
# one-way derivative, which opens only its job's data routes. Must match fl_client_key() in
# imaging-api and data-access-api (utils/internal_auth.py) and the Helm chart's secrets.yaml.
# Hashed from the key as compose reads the kit line, which is what the two services get: make keeps a line's
# quotes, trailing blanks and CR, compose drops them.
# The value is quoted for the shell, so a key holding a quote is hashed, not run.
FL_CLIENT_KEY_SOURCE := $(shell printf '%s' '$(subst ','"'"',$(TRUST_INTERNAL_SERVICE_KEY))' | tr -d '\r' | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$$//' -e 's/^"\(.*\)"$$/\1/' -e "s/^'\(.*\)'$$/\1/")
export TRUST_FL_CLIENT_KEY := $(if $(FL_CLIENT_KEY_SOURCE),$(shell printf '%s' 'flip-fl-client:$(subst ','"'"',$(FL_CLIENT_KEY_SOURCE))' | (sha256sum 2>/dev/null || shasum -a 256) | cut -d' ' -f1))
KIT_FILE_LABEL = $(if $(filter /%,$(KIT_FILE)),$(KIT_FILE),trust/$(KIT_FILE))
# A KIT_FILE given on the command line reaches every sub-make as typed, and trust/xnat would resolve
# a relative one against its own directory, find no kit and fall back to defaults: hand it the full path.
XNAT_KIT_FILE_ARG = $(if $(filter command line,$(origin KIT_FILE)),KIT_FILE='$(subst ','"'"',$(abspath $(KIT_FILE)))')
$(if $(KIT),$(call kit_hint,$(KIT_FILE_LABEL)))

# Dev only: the kit's Hub-shared block is commented out (inert) — those values
# are inherited from the hub's .env.development (the single source) to avoid a
# drifting copy. Include + export them here so they resolve both via `make up`
# (the root Makefile already exports .env.development) AND a direct
# `make -C trust up-trust …`. Must precede fl_backend.mk so FL_BACKEND is set.
# Prod kits carry Hub-shared live, so prod stays kit-only (no hub .env include —
# a remote operator never has the hub env).
MAIN_ENV_FILE ?= .env.development
ifeq ($(ENV),development)
-include ../$(MAIN_ENV_FILE)
# DOCKER_FL_REGISTRY is deliberately absent: ../deploy/fl_backend.mk defaults it with `?=
# $(DOCKER_REGISTRY)` and exports it. Exported here first while unset, it is defined as empty, the
# default never applies and the FL images lose their registry (FLIP#1384). FL_BACKEND has the same
# trap (`FL_BACKEND ?= nvflare` there never fires on a defined-but-empty variable, and the backend
# guard then rejects ''), so it is exported after that include instead, once the default has applied.
export AES_KEY_BASE64 CENTRAL_HUB_API_URL TRUST_API_KEY_HEADER \
       FLOWER_KIT_DATE FLARE_KIT_DATE DOCKER_TAG DOCKER_REGISTRY \
       DOCKER_FL_TAG NLB_SUBDOMAIN FL_SERVER_PORT FL_EDGE_PORT
# UID/GID/UNAME come from the same hub .env and must be exported too:
# the dev compose runs imaging-api, data-access-api and trust-api as `user: "${UID}:${GID}"`
# so they can write host-owned bind mounts (notably BASE_IMAGES_DOWNLOAD_DIR, which this
# Makefile mkdir's as the host user). Unexported they interpolate to "", compose renders
# `user: ":"`, the containers fall back to image root — and since they also run CapDrop=ALL
# (no CAP_DAC_OVERRIDE) that root cannot write a host-user-owned dir. The visible symptom is
# every FL image download failing 500 and training dying with num_samples=0.
export UID GID UNAME
else
# A deployed trust pulls from GHCR (the prod compose files hardcode it) and its kit carries no
# registry (FLIP#1480). Set so DOCKER_FL_REGISTRY's default, and UP_PULL_FLAGS' --pull always, still hold.
DOCKER_REGISTRY := ghcr.io/londonaicentre/
endif

include ../deploy/fl_backend.mk
export FL_BACKEND
# INSTANCE_PREFIX + the export of FLIP_INSTANCE that the trust compose files interpolate.
# Must follow the kit / ../.env.development includes above, which is where FLIP_INSTANCE
# comes from on the standalone `make -C trust ...` path.
include ../deploy/instance.mk

# Host gid for group_add on FL containers reading host-provisioned 640 certs/keys (dev).
export DOCKER_GID := $(shell id -g)

# The logging config (Loki, Alloy, Grafana) the deployed compose mounts. A kit that names the
# directory wins; else the copy the playbook left on the host (flip_observability_config), and on a
# host no playbook prepared the checkout's own tree, which is what that role copies (FLIP#2246).
# Without this default Docker created the missing /opt path as root-owned empty directories, which is
# why the test is for a file: a host that failed that way has a directory named config.alloy.
# The playbook's copy is used only while its Alloy and Loki configs are the checkout's: what Alloy
# collects and what Loki accepts are set there, and an upgrade does not re-run the playbook.
OBSERVABILITY_PLAYBOOK_DIR ?= /opt/flip/config/observability
OBSERVABILITY_CHECKOUT_DIR ?= $(CURDIR)/observability
observability_copy_is_current = $(shell [ -f '$(OBSERVABILITY_PLAYBOOK_DIR)/alloy/config.alloy' ] \
	&& cmp -s '$(OBSERVABILITY_PLAYBOOK_DIR)/alloy/config.alloy' '$(OBSERVABILITY_CHECKOUT_DIR)/alloy/config.alloy' \
	&& cmp -s '$(OBSERVABILITY_PLAYBOOK_DIR)/loki/loki-config.yml' '$(OBSERVABILITY_CHECKOUT_DIR)/loki/loki-config.yml' && echo y)
ifeq ($(strip $(OBSERVABILITY_CONFIG_DIR)),)
OBSERVABILITY_CONFIG_DIR := $(if $(observability_copy_is_current),$(OBSERVABILITY_PLAYBOOK_DIR),$(OBSERVABILITY_CHECKOUT_DIR))
endif
export OBSERVABILITY_CONFIG_DIR

COMMON_COMPOSE_FILE := deploy/compose/compose_trust.$(__DCKR_SUFFIX).yml
FL_BACKEND_COMPOSE_FILE := deploy/compose/compose_trust.$(__DCKR_SUFFIX).$(FL_BACKEND).yml

# Resolve FL_PROVISIONED_DIR (from .env) to an absolute path against the repo root — see
# abs_or_relative_to in ../deploy/fl_backend.mk. Already-absolute values pass through
# unchanged, which is the normal case here: the parent Makefile resolves it before
# invoking this sub-make.
MAKEFILE_DIR := $(dir $(abspath $(firstword $(MAKEFILE_LIST))))
override FL_PROVISIONED_DIR := $(call abs_or_relative_to,$(FL_PROVISIONED_DIR),$(MAKEFILE_DIR)/..)

OMOP_DB_CMD=make -C ./omop-db
ORTHANC_CMD=make -C ./orthanc

# Images bind-source base for this kit: the kit's BASE_IMAGES_DOWNLOAD_DIR, else images/ under
# FLIP_DATA_ROOT, else the prod composes' default, /opt/flip/data/trust-<slot> (compose_trust.prod.yml).
# Must mirror what compose mounts exactly (TRUST_VARS hands it this path when FLIP_DATA_ROOT is
# set): pre-creating any other path leaves the real mount source for Docker to root-create.
IMAGES_BASE = $(or $(BASE_IMAGES_DOWNLOAD_DIR),$(call data_root_or,images,/opt/flip/data/trust-$(TRUST_NUM)))

include ../deploy/portable.mk

# Pre-create the per-net images bind sources (keep in lockstep with the fl-client-net-*
# compose services) owned like their base dir. A plain `mkdir -p` is not enough: a root
# bring-up (the playbook host) or Docker root-creates any missing source dir, and a
# root-owned net-N means imaging-api (uid 1000, CapDrop ALL) cannot write inside it, every
# download 500s, and training dies much later with a misleading num_samples=0. With
# FLIP_UID unset the base dir's owner UID is authoritative (set by the provisioning
# playbooks or prepare-host-dirs in prod, by this mkdir as the host user in dev) and
# imaging-api runs as it on every path, so it always owns net-N.
#
# The GROUP and MODE are backend-aware, because the fl-client writes inside net-N too
# (flip.add_resource stages under net-N/upload/, FLARE CleanupImages deletes net-N's
# children) and on Flower it does not share imaging-api's UID: the Flower client is built
# on the upstream flwr/base image, which runs as `app` (uid/gid 49999). Mirrors the K8s
# chart's images-init (trust/deploy/helm/templates/fl-client.yaml):
#   * FLIP_UID set, prod/stag — FLIP_UID:FLIP_GID, 0755: imaging-api and the client are then the
#     same user, whichever backend (FLIP#1731). Development ignores FLIP_UID here: its composes
#     run imaging-api and the clients as the host user (or Flower's 49999 + host group) either way.
#   * FLARE, any env      — the base dir's own owner:group, 0755. Its client shares
#     imaging-api's UID, so owner write covers both writers.
#   * Flower, prod/stag     — <base-uid>:49999, 0775. The prod compose adds no
#     supplementary group, so 49999 has to be the dir's own group. Setting it needs root:
#     a root bring-up does it here, otherwise `prepare-host-dirs` must have (FLIP#1723).
#   * Flower, development   — <base-uid>:$(DOCKER_GID), 0775. The development compose
#     already hands the client the explicit host GID through group_add (for
#     the 640 TLS keys), so group write is all that is missing — and an unprivileged dev
#     bring-up could not chown to 49999 anyway.
#
# A failed chown/chmod is fatal: continuing lands in exactly the Permission-denied →
# num_samples=0 failure this recipe exists to prevent, and a warning is easy to miss in
# long bring-up output. It is fatal only after re-checking the dirs, though — chown/chmod
# by a non-root non-owner returns EPERM even when the metadata already matches the
# target, and that must not abort an already-correct host.
define ensure_net_dirs
	@base="$(IMAGES_BASE)"; \
	mkdir -p "$$base/net-1" "$$base/net-2"; \
	if [ -n "$(if $(IS_DEPLOYED),$(FLIP_UID))" ]; then \
	  owner="$(API_UID):$(API_GID)"; mode=755; \
	elif [ "$(FL_BACKEND)" = "flower" ]; then \
	  owner="$$($(call stat_fmt,%u) "$$base"):$(if $(IS_DEPLOYED),49999,$(DOCKER_GID))"; mode=775; \
	else \
	  owner="$$($(call stat_fmt,%u:%g) "$$base")"; mode=755; \
	fi; \
	if ! chown "$$owner" "$$base/net-1" "$$base/net-2" 2>/dev/null || \
	   ! chmod "$$mode" "$$base/net-1" "$$base/net-2" 2>/dev/null; then \
	  for d in "$$base/net-1" "$$base/net-2"; do \
	    got="$$($(call stat_fmt,%u:%g %a) "$$d")"; \
	    case "$$got" in "$$owner "*"$$mode") continue;; esac; \
	    echo "❌  $$d is $$got but must be $$owner $$mode — imaging-api and the $(FL_BACKEND)"; \
	    echo "    fl-client both write there, so every image download would 500 and training"; \
	    echo "    would later fail with a misleading num_samples=0."; \
	    echo "    Fix: sudo chown $$owner $$base/net-1 $$base/net-2 && sudo chmod $$mode $$base/net-1 $$base/net-2"; \
	    $(prepare_host_dirs_hint); \
	    exit 1; \
	  done; \
	fi
endef

# Give the FL kit to the uid its client runs as, readable by it alone (FLIP#1964): the FLARE slot
# directory to 1000 (the client also writes local/ and transfer/), Flower's net-1/ to 49999, or
# either to the kit's FLIP_UID:FLIP_GID, as the prod compose files run them. The packager's tarball
# is already owner-only, so this is the chown its printed steps ask for; go-rwx also closes a kit
# unpacked from an older, world-readable tarball. A kit not unpacked yet is left for a re-run.
define ensure_fl_kit_owner
	@kit="$(abspath $(FL_KIT_DIR))/net-1$(if $(filter nvflare,$(FL_BACKEND)),/services/$(FL_KIT_SLOT))"; \
	owner="$(if $(filter flower,$(FL_BACKEND)),$(or $(FLIP_UID),49999):$(or $(FLIP_GID),49999),$(API_UID):$(API_GID))"; \
	if [ -z "$(FL_KIT_DIR)" ]; then \
	  echo "⚠️  FL_KIT_DIR is not set: the FL kit is left as it is."; \
	elif [ ! -d "$$kit" ]; then \
	  echo "⚠️  No FL kit at $$kit yet: unpack it, then run prepare-host-dirs again to give it to $$owner."; \
	else \
	  chown -R "$$owner" "$$kit" && chmod -R go-rwx "$$kit" && echo "🔑 $$kit is $$owner's alone, the FL client's."; \
	fi
endef
# --project-directory . keeps relative paths inside the compose files (./trust-api,
# ./observability/, ./xnat/, …) resolving from trust/ even though the compose
# files now live in trust/deploy/. Avoids having to rewrite every ./X to ../X.
# --env-file <kit> hands compose the kit file so ${POLL_INTERVAL_SECONDS},
# ${OMOP_POSTGRES_*}, etc. (all the kit's Trust-local creds +
# tunables that aren't in TRUST_VARS) resolve at YAML-substitution time.
# Without it compose silently uses empty strings → trust-api boot fails
# with pydantic int-parse errors on POLL_INTERVAL_SECONDS. Build/test
# targets that don't set KIT leave the flag empty
# (compose tolerates absence of --env-file just fine).
__ENV_FILE_FLAG := $(if $(wildcard $(KIT_FILE)),--env-file $(KIT_FILE),)
DOCKER_COMPOSE_CMD=docker compose $(__ENV_FILE_FLAG) --project-directory . -f $(COMMON_COMPOSE_FILE) -f $(FL_BACKEND_COMPOSE_FILE) $(SITE_CA_OVERRIDE) $(OMOP_OVERRIDE)

# UP_PULL_FLAGS controls the pull/build behaviour of the up-trust targets.
#
# Default: repo-built services (trust-api, imaging-api, data-access-api, orthanc,
# omop-db) carry `pull_policy: always` in compose_trust.development.yml, so they
# always pull from GHCR on their own. This flag only adds the global `--pull always`
# that keeps FL images fresh — dropped when DOCKER_FL_REGISTRY is empty (local
# `:dev` FL images, e.g. flare-fl-client:dev), since docker can't pull an
# unpublished manifest and `--pull always` would error.
#
# BUILD=true: rebuild the repo-built services from source instead of pulling.
# `--build` forces the build; `--pull missing` overrides the per-service
# `pull_policy: always` for this run so the fresh build isn't re-pulled away.
# Propagated automatically from `make up BUILD=true` at the repo root.
# up-trust's XNAT step builds and deploys the XNAT images too (trust/xnat/Makefile).
ifeq ($(BUILD),true)
UP_PULL_FLAGS=--build --pull missing
else ifneq ($(strip $(DOCKER_FL_REGISTRY)),)
UP_PULL_FLAGS=--pull always
else
UP_PULL_FLAGS=
endif

# ── Per-trust deployment ──────────────────────────────────────────────────
# A trust stack is selected by KIT — the trust CODE in its kit file,
# trust/.env.<KIT>.<env>, which carries that trust's host-local profile (ports,
# bind dirs), trust-local credentials, hub-shared block, and kit credentials.
# `make register-trusts` writes the hub-managed blocks; trust/.env.example is the
# template the operator copies first.
# KIT has no default, so non-KIT targets (build, test) load no kit file; with KIT set it is
# -included at the top (before fl_backend.mk). TRUST_VARS carries values derived from $(KIT) at
# make time, and the resolved store paths, which override the kit's lines; every other kit-file key
# reaches compose through --env-file (DOCKER_COMPOSE_CMD).
# The kit file is authoritative: operators customise ports/paths there, not via make overrides.

# Numeric suffix of the ASSIGNED FL kit slot (Trust_1 -> 1), read from the included kit file.
# Decoupled from the kit FILENAME (now the trust CODE) so the slot the hub assigned governs the
# runtime topology, not the handle. deploy/instance.mk turns it into the trust's Compose project
# (TRUST_PROJECT), its network (TRUST_NETWORK) and its XNAT's project (XNAT_STACK): fixed names on a
# deployed host, slot-numbered ones in development, where two trusts share a host.
TRUST_NUM := $(FL_KIT_SLOT_NUMBER)
# The approved-cohort membership store (FLIP#857): ONE resolved host path, handed to compose in
# TRUST_VARS so the directory $(ensure_snapshot_dir) prepares is the one compose mounts. The
# deployed default is absolute, like the OMOP and Orthanc dirs, so it names the same place on a
# remote DOCKER_CONTEXT (EC2), and per slot like the images dir, so trusts sharing a host never
# share a store (records are keyed by project alone). data-access-api runs as uid 1000 in the
# production image (or the kit's FLIP_UID, FLIP#1731) and as the host user under the dev compose,
# so that is who must own it.
COHORT_SNAPSHOT_DIR_HOST := $(or $(COHORT_SNAPSHOT_STORAGE_DIR),$(call data_root_or,cohort-snapshots,/opt/flip/cohort-snapshots/trust-$(TRUST_NUM)))
COHORT_SNAPSHOT_OWNER := $(if $(filter prod,$(__DCKR_SUFFIX)),$(API_UID):$(API_GID),$(shell id -u):$(shell id -g))
# Dev only: expose this trust's APIs on the host. The override binds a single
# fixed host-port set, so only the trust assigned slot Trust_1 claims it. A deployed
# trust publishes them from compose_trust.prod.yml, whatever its slot.
TRUST_OVERRIDE := $(if $(IS_DEPLOYED),,$(if $(filter Trust_1,$(FL_KIT_SLOT)),-f deploy/compose/compose_trust-1_override.yml,))

# A site whose proxy re-signs HTTPS with its own CA names the host's CA bundle in the kit, and
# the overlay mounts it into trust-api. Part of DOCKER_COMPOSE_CMD (a recursive assignment, so
# defining it below is safe): every verb and the node check's drift render get it. Compose reads
# the path from the kit itself.
SITE_CA_OVERRIDE := $(if $(strip $(SITE_CA_BUNDLE)),-f deploy/compose/compose_trust.site-ca.yml,)

# Where the kit says this trust's OMOP lives: unset or postgres is the trust's own omop-db, or the PostgreSQL that
# OMOP_EXTERNAL_HOST names; snowflake is the site's Snowflake account. For the last two an overlay gives
# data-access-api the connection, tells trust-api which health probe to use and starts no omop-db. Part of
# DOCKER_COMPOSE_CMD, as the site CA overlay is.
# LOCAL_OMOP is empty on such a trust: the targets that work on omop-db refuse or skip by it, naming OMOP_PLACE.
OMOP_BACKEND_EFFECTIVE := $(or $(strip $(subst ",,$(subst ',,$(OMOP_BACKEND)))),postgres)
ifneq ($(filter-out postgres snowflake,$(OMOP_BACKEND_EFFECTIVE)),)
$(error ❌ OMOP_BACKEND must be postgres or snowflake, not '$(OMOP_BACKEND_EFFECTIVE)' ($(KIT_FILE)))
endif
OMOP_SNOWFLAKE := $(filter snowflake,$(OMOP_BACKEND_EFFECTIVE))
EXTERNAL_OMOP := $(strip $(subst ",,$(subst ',,$(OMOP_EXTERNAL_HOST))))
ifneq ($(and $(OMOP_SNOWFLAKE),$(EXTERNAL_OMOP)),)
$(error ❌ set OMOP_BACKEND=snowflake or OMOP_EXTERNAL_HOST, not both ($(KIT_FILE)))
endif
LOCAL_OMOP := $(if $(OMOP_SNOWFLAKE)$(EXTERNAL_OMOP),,true)
OMOP_OVERRIDE := $(if $(LOCAL_OMOP),,-f deploy/compose/compose_trust.$(if $(EXTERNAL_OMOP),external,snowflake)-omop.yml)
OMOP_PLACE := $(if $(EXTERNAL_OMOP),an external PostgreSQL (OMOP_EXTERNAL_HOST=$(EXTERNAL_OMOP)),the site's Snowflake (OMOP_BACKEND=snowflake))
ifneq ($(and $(OMOP_SNOWFLAKE),$(strip $(SNOWFLAKE_PRIVATE_KEY_FILE)),$(strip $(SNOWFLAKE_PAT_FILE))),)
$(error ❌ set SNOWFLAKE_PRIVATE_KEY_FILE or SNOWFLAKE_PAT_FILE, not both ($(KIT_FILE)))
endif

# Guard for a target that works on the trust's own omop-db.
define require_local_omop
	@[ -n "$(LOCAL_OMOP)" ] || { \
	  echo "❌ $(KIT) reads OMOP from $(OMOP_PLACE): it has no omop-db for $@ to work on."; \
	  exit 1; }
endef

# GPU passthrough: apply the device-reservation overlay (compose_trust.<env>.gpu.yml)
# only when the kit declares NUM_AVAILABLE_GPUS > 0. A GPU-less host (the AWS EC2
# t3.xlarge test trust, or a CPU-only dev/CI box) leaves it 0/unset, so the overlay
# is skipped and the fl-client comes up CPU-only instead of failing with "could not
# select device driver". The same value feeds the fl-client app's own GPU hint, so
# Docker exposure and the app stay in lockstep. Mirrors the TRUST_OVERRIDE pattern.
GPU_OVERRIDE := $(if $(filter-out 0,$(strip $(NUM_AVAILABLE_GPUS))),-f deploy/compose/compose_trust.$(__DCKR_SUFFIX).gpu.yml,)
GPU_STATUS_MSG := $(if $(GPU_OVERRIDE),🖥️  GPU passthrough on — fl-client will reserve $(NUM_AVAILABLE_GPUS) NVIDIA GPU(s),⚠️  fl-client starting CPU-only — NUM_AVAILABLE_GPUS=$(or $(strip $(NUM_AVAILABLE_GPUS)),unset). Set it >0 on a GPU host to enable passthrough.)

# MONAI Label: AI-assisted annotation for the XNAT OHIF viewer. Off unless the kit (or the
# command line) sets MONAI_LABEL=true, because it needs an NVIDIA GPU and pulls a large
# image — a trust that does not want it must be unaffected. Same overlay mechanism as
# GPU_OVERRIDE above.
MONAI_LABEL ?= false
MONAILABEL_OVERRIDE := $(if $(filter true,$(strip $(MONAI_LABEL))),-f deploy/compose/compose_trust.$(__DCKR_SUFFIX).monailabel.yml,)

# The overlay bind-mounts this trust's XNAT archive read-only so MONAI Label reads DICOM
# off disk instead of pulling every scan over HTTP. XNAT_DATA_DIR comes from the kit but is
# written relative to trust/xnat/ (that Makefile abspath's it from there), so anchor a
# relative value at xnat/ — abspath'ing it from trust/ would silently resolve one level
# too high and mount a non-existent directory. Keeps the default in step with
# trust/xnat/Makefile's XNAT_DATA_DIR.
__MONAI_LABEL_XNAT_DIR := $(or $(strip $(XNAT_DATA_DIR)),$(call data_root_or,xnat,/opt/flip/xnat-trust$(TRUST_NUM)))
MONAI_LABEL_XNAT_ARCHIVE_DIR := $(abspath $(if $(filter /%,$(__MONAI_LABEL_XNAT_DIR)),$(__MONAI_LABEL_XNAT_DIR),xnat/$(__MONAI_LABEL_XNAT_DIR)))/xnat-data/archive
export MONAI_LABEL_XNAT_ARCHIVE_DIR

# A GPU-less host cannot run MONAI Label at all, so that stays a hard refusal. Under HUB=stag|prod
# it runs from the published ghcr.io/londonaicentre/monailabel image
# (docker_build_monailabel.yml). The XNAT OHIF viewer plugin it registers through ships by
# default in every deployment mode (#1243), so there is no plugin trade-off to warn about.
define require_monailabel_supported
	@if [ "$(strip $(MONAI_LABEL))" = "true" ] && [ -z "$(GPU_OVERRIDE)" ]; then \
		echo "❌ MONAI_LABEL=true needs a GPU, but NUM_AVAILABLE_GPUS=$(or $(strip $(NUM_AVAILABLE_GPUS)),unset)"; \
		echo "   for KIT=$(KIT). Set NUM_AVAILABLE_GPUS>0 in trust/$(KIT_FILE) on a GPU host."; \
		exit 1; \
	fi
endef

# up-trust starts monailabel before up-xnat, whose xnat-reset deletes and recreates the XNAT
# data dir; the container's bind mount still holds the deleted archive, so it would never see
# a study. Once XNAT is up, check the archive exists where the overlay mounts it from (a local
# daemon only: a remote one resolves the path on its own host), then recreate monailabel onto it.
define rebind_monailabel_archive
	@host="$${DOCKER_HOST:-}"; \
	if [ -z "$$host" ]; then \
	  host=$$(docker context inspect $${DOCKER_CONTEXT:+"$$DOCKER_CONTEXT"} --format '{{.Endpoints.docker.Host}}' 2>/dev/null || true); \
	fi; \
	case "$$host" in tcp://localhost[:/]*|tcp://localhost|tcp://127.0.0.1*|tcp://\[::1\]*) host="";; esac; \
	case "$$host" in ssh://*|tcp://*) ;; *) \
	  if [ ! -d "$(MONAI_LABEL_XNAT_ARCHIVE_DIR)" ]; then \
	    echo "❌ MONAI Label mounts the XNAT archive from $(MONAI_LABEL_XNAT_ARCHIVE_DIR),"; \
	    echo "   which does not exist after up-xnat. Check XNAT_DATA_DIR in $(KIT_FILE_LABEL)."; \
	    exit 1; \
	  fi;; \
	esac
	$(TRUST_VARS) ${DOCKER_COMPOSE_CMD} $(GPU_OVERRIDE) $(MONAILABEL_OVERRIDE) $(TRUST_OVERRIDE) -p $(TRUST_PROJECT) up -d --force-recreate --no-deps monailabel
endef

MONAI_LABEL_STATUS_MSG :=$(if $(MONAILABEL_OVERRIDE),🧠 MONAI Label on — serving $(or $(strip $(MONAI_LABEL_MODELS)),deepedit) at $(or $(strip $(MONAI_LABEL_PUBLIC_URL)),https://localhost:$(or $(strip $(MONAI_LABEL_PORT)),8030)),)

# TRUST_NAME (passed to trust-api for display/logging) prefers the kit's
# registered name, falling back to the assigned slot then the CODE so a
# not-yet-migrated kit (no TRUST_NAME) still resolves. nvflare's FL-material
# path and flower's SUPERNODE_NAME key on ${FL_KIT_SLOT} (the slot), not this.
# Double-quoted because a registered name may contain spaces AND apostrophes
# (e.g. "Guy's and St Thomas' Trust") — unquoted it splits in the recipe's
# `VAR=val cmd` shell prefix ("EC2: not found"); single-quoted it breaks on the
# apostrophe. Double quotes handle both (trust names never contain $/backtick/").
# Compose is handed the OMOP and Orthanc dirs only when the kit leaves the line unset (the
# resolved default). A line the kit sets reaches compose through --env-file alone: the shell
# environment beats --env-file, and make reads a kit line differently from compose (it keeps
# quotes and does not expand ~), so passing make's reading could move a live site's mount.
# Under FLIP_DATA_ROOT the stores' paths exist only here (the composes fall back to the defaults the kits
# had before), so compose is handed each one, resolved like the dirs the recipes prepare (FLIP#2113).
# A target with no kit (build) is handed none.
TRUST_DATA_DIR_VARS = $(if $(KIT),$(if $(FLIP_DATA_ROOT),\
	OMOP_DATA_DIR="$(OMOP_DATA_ABS)" ORTHANC_STORAGE_DIR="$(ORTHANC_STORAGE_ABS)" \
	BASE_IMAGES_DOWNLOAD_DIR="$(abspath $(IMAGES_BASE))",\
	$(if $(OMOP_DATA_DIR),,OMOP_DATA_DIR="$(OMOP_DATA_ABS)") \
	$(if $(ORTHANC_STORAGE_DIR),,ORTHANC_STORAGE_DIR="$(ORTHANC_STORAGE_ABS)")))

TRUST_VARS = \
	TRUST_NETWORK_NAME=$(TRUST_NETWORK) \
	TRUST_NUMBER=$(TRUST_NUM) \
	XNAT_PROJECT_NAME=$(XNAT_STACK) \
	COHORT_SNAPSHOT_STORAGE_DIR="$(COHORT_SNAPSHOT_DIR_HOST)" \
	$(TRUST_DATA_DIR_VARS) \
	TRUST_NAME="$(or $(TRUST_NAME),$(FL_KIT_SLOT),$(KIT))"

# Non-KIT targets such as `make build` do not load a trust kit, but Docker
# Compose still validates bind mounts while building images.
TRUST_BUILD_VARS = \
	BASE_IMAGES_DOWNLOAD_DIR=$(or $(BASE_IMAGES_DOWNLOAD_DIR),./data/trust/images) \
	ORTHANC_STORAGE_DIR=$(or $(ORTHANC_STORAGE_DIR),./data/trust/orthanc) \
	COHORT_SNAPSHOT_STORAGE_DIR=$(or $(COHORT_SNAPSHOT_STORAGE_DIR),./data/trust/cohort-snapshots) \
	FL_KIT_SLOT=$(or $(FL_KIT_SLOT),Trust_1) \
	FL_KIT_SLOT_NUMBER=$(or $(FL_KIT_SLOT_NUMBER),1)

# Pre-create the two data bind sources a trust seeds into (FLIP#1187). Docker would
# otherwise root-create them on first start, and the containers cannot write there:
# - omop-db's data dir only has to EXIST. The postgres entrypoint runs as root with
#   CHOWN/FOWNER, so it takes ownership itself and initdb + the image's init scripts
#   (schema, primary keys, indices, the data_analyst_reader role) run on the empty dir.
#   The one thing it needs from us is DATA_ACCESS_POSTGRES_PASSWORD in its environment
#   (compose passes it) — without it the role script aborts the init. Under a kit's FLIP_UID
#   omop-db runs as that uid instead (FLIP#1731), so the dir must be its.
# - Orthanc runs as uid 999 (or the kit's FLIP_UID) with CHOWN only (no DAC_OVERRIDE), so its
#   storage dir must be owned by that uid before the first start or it exits at once. A plain chown works when
#   this runs as root; a non-root operator needs it done beforehand by `prepare-host-dirs`,
#   run as root by the host owner (FLIP#1723). Only development falls back to a throwaway
#   container, on the developer's own machine. Only the top-level dir is touched.
# Pass the two resolved paths (what the compose file will mount) as $1 (OMOP) and $2 (PACS).
define ensure_data_dirs
	@omop="$(1)"; pacs="$(2)"; \
	mkdir -p "$$omop" "$$pacs" || { echo "❌ cannot create $$omop or $$pacs"; $(prepare_host_dirs_hint); exit 1; }; \
	if [ "$$($(call stat_fmt,%u) "$$pacs")" != "$(ORTHANC_UID)" ]; then \
	  chown $(ORTHANC_UID):$(ORTHANC_GID) "$$pacs" 2>/dev/null || \
	  $(if $(IS_DEPLOYED),,docker run --rm -v "$$(cd "$$pacs" && pwd)":/d $(HOST_TOOLS_IMAGE) chown $(ORTHANC_UID):$(ORTHANC_GID) /d ||) { \
	    echo "❌ $$pacs must be owned by uid $(ORTHANC_UID) (Orthanc) and is $$($(call stat_fmt,%u:%g) "$$pacs")"; \
	    echo "   Fix: sudo chown $(ORTHANC_UID):$(ORTHANC_GID) $$pacs"; $(prepare_host_dirs_hint); exit 1; }; \
	fi; \
	if [ -n "$(FLIP_UID)" ] && [ "$$($(call stat_fmt,%u) "$$omop")" != "$(FLIP_UID)" ]; then \
	  chown $(FLIP_UID):$(FLIP_GID) "$$omop" 2>/dev/null || { \
	    echo "❌ $$omop must be owned by uid $(FLIP_UID) (FLIP_UID: omop-db runs as it) and is $$($(call stat_fmt,%u:%g) "$$omop")"; \
	    echo "   Fix: sudo chown $(FLIP_UID):$(FLIP_GID) $$omop"; $(prepare_host_dirs_hint); exit 1; }; \
	fi
endef

# Prepare the membership store before compose would create it root-owned (the non-root
# data-access-api then fails every freeze and refuses every row-level request). Over a remote
# DOCKER_CONTEXT (an EC2 trust driven from the operator's machine) an absolute path lives on the
# docker host, where a local mkdir would touch the wrong machine, so a throwaway container there
# prepares it. Locally it is created and owned here when this runs as root; a non-root operator
# needs it done beforehand by `prepare-host-dirs` (FLIP#1723). Development falls back to a
# throwaway container, on the developer's own machine.
define ensure_snapshot_dir
	@dir="$(COHORT_SNAPSHOT_DIR_HOST)"; owner="$(COHORT_SNAPSHOT_OWNER)"; \
	if [ -n "$$DOCKER_CONTEXT" ] && [ "$${dir#/}" != "$$dir" ]; then \
	  name="$$(basename "$$dir")"; \
	  docker run --rm -v "$$(dirname "$$dir")":/parent $(HOST_TOOLS_IMAGE) \
	    sh -c "mkdir -p /parent/$$name && chown $$owner /parent/$$name && chmod 0750 /parent/$$name" || { \
	    echo "❌ could not prepare the cohort membership store $$dir (owner $$owner) on the docker host"; exit 1; }; \
	  exit 0; \
	fi; \
	mkdir -p "$$dir" || { echo "❌ cannot create $$dir"; $(prepare_host_dirs_hint); exit 1; }; \
	if [ "$$($(call stat_fmt,%u:%g) "$$dir")" != "$$owner" ]; then \
	  { chown "$$owner" "$$dir" && chmod 0750 "$$dir"; } 2>/dev/null || \
	  $(if $(IS_DEPLOYED),,docker run --rm -v "$$(cd "$$dir" && pwd)":/d $(HOST_TOOLS_IMAGE) chown "$$owner" /d ||) { \
	    echo "❌ $$dir must be owned by $$owner (data-access-api) and is $$($(call stat_fmt,%u:%g) "$$dir")"; \
	    echo "   Fix: sudo chown $$owner $$dir"; $(prepare_host_dirs_hint); exit 1; }; \
	fi
endef

# Guard: any KIT-selected target needs KIT set (it derives the project name,
# network and kit-file path).
define require_kit
	@if [ -z "$(KIT)" ]; then \
	    echo "❌ KIT is required. Usage: make $@ KIT=<CODE>  (the <CODE> in trust/.env.<CODE>.<env>, e.g. KIT=GSTT)"; exit 1; \
	fi
endef

# The kit's TRUST_DATA_SEED (FLIP#1687), read as every other reader reads it (deploy/env_mode.mk).
TRUST_DATA_SEED_EFFECTIVE = $(call trust_data_seed,$(TRUST_DATA_SEED))

# Guard: any other value is refused before a container starts, rather than read as true.
define require_trust_data_seed
	@case "$(TRUST_DATA_SEED_EFFECTIVE)" in true|false) ;; *) \
	    echo "❌ TRUST_DATA_SEED must be true or false in $(KIT_FILE_LABEL), not '$(TRUST_DATA_SEED_EFFECTIVE)'."; exit 1;; \
	esac
endef

# A dry run for any DRY_RUN but 0, false or no; the (un)seed verbs hand it down as DRY_RUN=1, the one value
# every sub-make reads.
IS_DRY_RUN := $(filter-out 0 false no,$(DRY_RUN))

# Guard: the explicit (un)seed verbs refuse a trust whose kit turns the sample data off, unless FORCE_SEED=1:
# its own name, as a plain FORCE=1 given to an outer make (upgrade-onprem-trust, release-instance) reaches every
# sub-make. A DRY_RUN=1 of the ones that honour it (seed-orthanc, unseed-orthanc, remove-stray-studies) writes
# nothing, so it passes.
# They need the kit file to tell, not a complete one: without it, or with a mistyped value, the setting would
# read as true.
define refuse_seed_when_off
	$(require_kit)
	@[ -f "$(KIT_FILE)" ] || { echo "❌ Kit file $(KIT_FILE_LABEL) not found: $@ reads TRUST_DATA_SEED from it."; exit 1; }
	$(require_trust_data_seed)
	@if [ "$(TRUST_DATA_SEED_EFFECTIVE)" = false ] && [ "$(FORCE_SEED)" != 1 ] && \
	    [ -z "$(if $(filter seed-orthanc unseed-orthanc remove-stray-studies,$@),$(IS_DRY_RUN))" ]; then \
	    echo "❌ $(KIT) has TRUST_DATA_SEED=false: its OMOP and PACS hold its own data, which $@ would change. FORCE_SEED=1 runs it anyway."; \
	    exit 1; \
	fi
endef

# Guard: bringing a trust UP additionally needs its kit file (ports + credentials).
# Teardown (down-trust) only needs the project name, so it uses require_kit instead.
# Placeholder check: refuse to start a stack with `<run-make-…>` placeholders still
# in the kit file. Without this, an unfilled value like FL_KIT_SLOT=<run-make-register-trusts>
# would flow into the docker compose command line as TRUST_NAME=<…> and the shell
# would parse `<` as a stdin redirect (cryptic "No such file or directory" crash).
# hub:name of every kit name HUB=prod or HUB=stag reads (env_mode.mk's kit_names), for the hint below.
SITE_KIT_NAMES = $(foreach n,prod production lza-prod,prod:.env.$(KIT).$(n)) prod:.env.$(KIT) \
	$(foreach n,stag lza-stag,stag:.env.$(KIT).$(n))
define require_kit_file
	@if [ -z "$(KIT)" ]; then \
	    echo "❌ KIT is required. Usage: make $(or $(firstword $(MAKECMDGOALS)),$@) KIT=<CODE>  (the <CODE> in trust/.env.<CODE>.<env>, e.g. KIT=GSTT)"; exit 1; \
	fi; \
	if [ ! -f "$(KIT_FILE)" ]; then \
	    echo "❌ Kit file $(KIT_FILE_LABEL) not found."; \
	    $(if $(IS_DEPLOYED),\
	      echo "   A kit downloaded from the FLIP UI: make -C trust install-kit FILE=<downloaded kit> HUB=$(HUB)"; \
	      echo "   A kit sent to you as a file: copy it to $(KIT_FILE_LABEL)."; \
	    ,\
	      site=; $(if $(filter command line,$(origin KIT_FILE)),,for pair in $(SITE_KIT_NAMES); do \
	        [ -f "$${pair#*:}" ] || continue; \
	        [ -n "$$site" ] || echo "   Without HUB this reads the development kit."; site=1; \
	        echo "   For the kit at trust/$${pair#*:} add HUB=$${pair%%:*}."; \
	      done;) \
	      if [ -z "$$site" ]; then \
	        echo "   Copy $(KIT_FILE_LABEL).example to $(KIT_FILE_LABEL), then run"; \
	        echo "   'make register-trusts' (from the repo root) to fill in the credentials."; \
	      fi; \
	    ) \
	    exit 1; \
	fi; \
	if grep -qE '^[A-Z0-9_]+=<run-make-' $(KIT_FILE); then \
	    n=$$(grep -cE '^[A-Z0-9_]+=<run-make-' $(KIT_FILE)); \
	    echo "❌ Kit file $(KIT_FILE_LABEL) still has $$n unfilled <run-make-…> placeholder(s)."; \
	    echo "   Local hub: run 'make register-trusts' (from the repo root)."; \
	    echo "   On-prem trust against a remote hub:"; \
	    echo "     run 'make onboard-onprem-trust KIT=$(KIT)' (from the repo root)"; \
	    echo "     for the onboarding steps; if only <run-make-sync-trust-kit> values remain,"; \
	    echo "     ask the hub admin to re-send the kit (it's been resynced)."; \
	    exit 1; \
	fi
endef

# A site operator's verbs only. HUB= names the hub the kit belongs to (prod or stag); the repo root's
# *-onprem-trust verbs default it to prod and add the readiness gate, so they are the ones to type.
help: ## Show a trust operator's commands
	@echo "FLIP trust node on Docker Compose (KIT=<CODE> HUB=<prod|stag>; the kit file is trust/.env.<CODE>.<hub>)"
	@echo ""
	@echo "Install and run (from the repo root):"
	@echo "  make -C trust install-kit FILE=<downloaded kit> [HUB=stag]   install a kit downloaded from the FLIP UI"
	@echo "  make -C trust prepare-host-dirs KIT= HUB=                    as root, once: the data directories (not needed with FLIP_UID in the kit)"
	@echo "  make onboard-onprem-trust KIT=                               readiness checklist; starts nothing"
	@echo "  make up-onprem-trust KIT=                                    FIRST install only: it starts XNAT empty"
	@echo "  make check-onprem-trust KIT=                                 check the running node"
	@echo "  make upgrade-onprem-trust KIT=                               move to the hub's release, data kept"
	@echo "  make down-onprem-trust KIT=                                  stop the node, data kept"
	@echo ""
	@echo "Data (make -C trust <verb> KIT= HUB=):"
	@echo "  seed PROJECTS=\"...\" [CLEAR=1]                                load the published sample data"
	@echo "  load-synthea-ehr [TRUST_INDEX=<i> NUM_TRUSTS=<n>]            load this site's share of the Synthea health records"
	@echo "  unseed PROJECTS=\"...\"                                        REMOVES those projects' rows and studies"
	@echo "                                                               (DRY_RUN=1: counts the PACS half, skips OMOP)"
	@echo "  remove-stray-studies PROJECTS=\"...\" [DRY_RUN=1]              REMOVES the rows an older loader left"
	@echo "                                                               (DRY_RUN=1 only counts)"
	@echo "  reconvert-nifti [PROJECT=<id>] [LAUNCH=1]                    list scans with DICOM but no NIfTI;"
	@echo "                                                               LAUNCH=1 converts them"
	@echo ""
	@echo "XNAT (make -C trust/xnat <verb> KIT= HUB=; upgrade-onprem-trust runs the upgrade steps itself):"
	@echo "  xnat-backup                                                  dump the XNAT database to its data directory"
	@echo "  upgrade-xnat                                                 redeploy XNAT at the kit's release, data kept"
	@echo "  xnat-db-remove-old-cluster [YES=1]                           list the database an upgrade kept for a"
	@echo "                                                               rollback; YES=1 DELETES it"
	@echo ""
	@echo "Governance and keys (make -C trust <verb> KIT= HUB=):"
	@echo "  check-governance | reload-governance                         validate, then apply, the trust's governance document"
	@echo "  rotate-internal-service-key                                  new trust-internal service key"
	@echo ""
	@echo "Not for a running site: up-trust and restart-trust are first-install verbs that start XNAT empty."

# require_kit_file as a prerequisite, for a verb whose other prerequisites create things: a wrong KIT stops here.
require-kit-file:
	$(require_kit_file)

# Guard: refuse an explicitly-empty XNAT_AETITLE before either stack sees it. The value has two
# kinds of consumer with opposite empty-value behaviour, and the kit file is the one place an
# operator sets it:
#   - the XNAT stack (xnat/Makefile → configure-xnat.sh) passes an empty value through on purpose
#     (XNAT_AETITLE_EFFECTIVE) so the script's own ${VAR-default} guard is what reports it;
#   - the trust compose (Orthanc's DICOM_MODALITIES entry, imaging-api's XNAT_AETITLE) uses
#     ${XNAT_AETITLE:-FLIP_XNAT}, because those consumers default the value in code and have no
#     empty-value check of their own — a bare-dash pass-through would register an empty AE title
#     rather than fail (see the note above imaging-api's environment in deploy/compose/compose_trust.*.yml).
# So the explicit empty is refused here, once, before compose or the stack runs, and both sides
# keep agreeing on the AE title DQR matches the C-MOVE destination against. An undefined
# XNAT_AETITLE (line absent or commented out in the kit) still takes the FLIP_XNAT default in both
# places. $(origin) rather than $(if $(XNAT_AETITLE),…): the latter cannot tell unset from empty,
# which is exactly the distinction that matters. Evaluated in the recipe, not at parse time, so
# down-trust / build / help still work against a kit that carries the bad value.
XNAT_AETITLE_SET_EMPTY := $(if $(filter undefined,$(origin XNAT_AETITLE)),,$(if $(strip $(XNAT_AETITLE)),,yes))
XNAT_AETITLE_SOURCE := $(if $(filter file,$(origin XNAT_AETITLE)),$(KIT_FILE_LABEL),the $(origin XNAT_AETITLE))
require-xnat-aetitle:
	@$(if $(XNAT_AETITLE_SET_EMPTY),$(error XNAT_AETITLE is set but empty in $(XNAT_AETITLE_SOURCE). It is XNAT's own AE title (SCP receiver, DQR calling AE and C-MOVE destination): set it, or drop the line to take the default 'FLIP_XNAT'),:)

# Guard: refuse to act on the compose project this kit resolves to when it is already held
# by a DIFFERENT trust. TRUST_PROJECT is trust$(FL_KIT_SLOT_NUMBER), and slots are handed
# out by the hub from its own database — so a second hub (FLIP_INSTANCE, FLIP#957)
# starts again at 1 and its first trust lands on a slot the default stack is already
# using. Without this, compose treats the running containers as part of the project it
# was asked to bring up and recreates them, destroying a live trust.
#
# Called from EVERY target that drives `-p $(TRUST_PROJECT)` with a kit, not just up-trust:
# `down --remove-orphans` under the wrong kit destroys the other instance's trust just as
# thoroughly as `up` does, and restart-trust reaches down-trust first — so guarding only
# the up path left the whole restart route unprotected.
#
# The owning kit is read off compose's own environment_file label, compared by file
# name so re-running for the SAME kit (the normal restart/update path) still works,
# including from another checkout and across the FLIP#1479 kit rename: any name KIT=
# answers to (env_mode.mk's kit_names) is this trust. That label is populated whenever
# compose was given --env-file, which DOCKER_COMPOSE_CMD always passes (see __ENV_FILE_FLAG above);
# verified live on Docker Compose v5.1.3, where the hub's own --env-file-less project
# carries it empty and every trust project carries the kit path.
#
# Probed with `docker ps -a`, not `docker ps`: a stopped-but-not-removed stack still owns
# the project name, and `up` would recreate those very containers under the wrong kit —
# invisible to a running-only probe. Same-kit comparison still lets a legitimate restart
# through. If the project has containers but no environment_file label to compare (an
# older compose, or a stack brought up without --env-file), the owner cannot be
# identified, so refuse rather than let the protection lapse silently.
define check_slot_not_taken
	@kit_file='$(subst ','"'"',$(KIT_FILE))'; kit_label='$(subst ','"'"',$(KIT_FILE_LABEL))'; \
	ids=$$(docker ps -a --filter "label=com.docker.compose.project=$(TRUST_PROJECT)" -q 2>/dev/null); \
	occupied=$$(docker ps -a --filter "label=com.docker.compose.project=$(TRUST_PROJECT)" \
		--format '{{.Label "com.docker.compose.project.environment_file"}}' 2>/dev/null | grep -v '^$$' | head -1); \
	if [ -n "$$ids" ] && [ -z "$$occupied" ]; then \
		owner=$$(docker ps -a --filter "label=com.docker.compose.project=$(TRUST_PROJECT)" \
			--format '{{.Label "com.docker.compose.project.working_dir"}}' 2>/dev/null | grep -v '^$$' | head -1); \
		echo "❌ Compose project '$(TRUST_PROJECT)' (FL kit slot $(TRUST_NUM)) already has containers,"; \
		echo "   but they carry no com.docker.compose.project.environment_file label, so the kit that"; \
		echo "   owns them cannot be identified. Refusing rather than risk recreating another"; \
		echo "   trust's stack under $$kit_file."; \
		echo "   Owning project directory: $${owner:-<unknown>}"; \
		echo "   List them with:"; \
		echo "       docker ps -a --filter label=com.docker.compose.project=$(TRUST_PROJECT)"; \
		echo "   then remove them ('docker compose -p $(TRUST_PROJECT) down') if they are stale, or"; \
		echo "   set FL_KIT_SLOT_NUMBER=<free> in $$kit_label to move this trust to a free slot."; \
		exit 1; \
	fi; \
	owner=$$(basename "$$occupied"); same=; \
	for name in "$$(basename "$$kit_file")" $(call kit_names,$(KIT)); do [ "$$owner" = "$$name" ] && same=1; done; \
	if [ -n "$$occupied" ] && [ -z "$$same" ]; then \
		echo "❌ $(if $(IS_DEPLOYED),This host already runs a trust,FL kit slot $(TRUST_NUM) is already in use on this host)."; \
		echo "   Compose project '$(TRUST_PROJECT)' is held by trust $$owner,"; \
		echo "   but you asked to operate on $$kit_file. Acting on this project would hand those"; \
		echo "   containers to the wrong kit — recreating or tearing down another trust's stack."; \
		echo ""; \
		echo "   If $$owner is this trust's own kit under another name, do not move slots: that"; \
		echo "   starts a second stack for the same trust. Re-run with KIT_FILE=<that kit> instead."; \
		if [ -n "$(IS_DEPLOYED)" ]; then \
		  echo "   Otherwise give the trust in $$kit_label its own FLIP_INSTANCE, which prefixes its names."; \
		else \
		  echo "   Otherwise: slots are assigned per-hub, so a second stack (FLIP_INSTANCE) restarts"; \
		  echo "   at 1 and collides with the default stack. Pick a free slot:"; \
		  echo "       docker ps -a --format '{{.Label \"com.docker.compose.project\"}}' | sort -u"; \
		  echo "   then set FL_KIT_SLOT_NUMBER=<free> in $$kit_label and re-run."; \
		fi; \
		exit 1; \
	fi
endef

build:
	$(TRUST_VARS) $(TRUST_BUILD_VARS) ${DOCKER_COMPOSE_CMD} $(MONAILABEL_OVERRIDE) -p $(or $(TRUST_PROJECT),trust) build

# The checks every trust shape runs, against this kit's RUNNING stack (FLIP#1449): services up, the
# three APIs healthy, OMOP and Orthanc hold data, Orthanc refuses anonymous requests, a C-STORE
# reaches XNAT and converts, the FL client stays up, the hub heartbeat. It starts no service. It sends
# one sample study to XNAT (left in the prearchive) and converts one in a throwaway project, unless the
# kit has TRUST_DATA_SEED=false: then the node holds the site's own data and no study is sent.
# Report under CHECKS_OUT.
# Its drift row compares the running containers with what the compose files and this kit render to now
# (`docker compose config --hash`, with the files and variables up-trust uses), so run it from the checkout
# the stack was started from.
DECLARED_HASHES = $(TRUST_VARS) ${DOCKER_COMPOSE_CMD} $(GPU_OVERRIDE) $(MONAILABEL_OVERRIDE) \
	$(TRUST_OVERRIDE) -p $(TRUST_PROJECT) config --hash '*'
check-node:
	$(require_kit_file)
	@$(DECLARED_HASHES) \
	| python3 deploy/scripts/check_node.py --site --project $(TRUST_PROJECT) \
	  --xnat-stack $(XNAT_STACK) --backend $(FL_BACKEND) --title 'Trust node check: $(KIT)' \
	  --kit-file '$(subst ','"'"',$(if $(filter /%,$(KIT_FILE)),$(KIT_FILE),$(CURDIR)/$(KIT_FILE)))' \
	  --out '$(subst ','"'"',$(CHECKS_OUT))' --declared-hashes /dev/stdin

# The same render on its own, for selftest_node.sh's drift row on the stack it has just started.
_declared-hashes:
	$(require_kit_file)
	@$(DECLARED_HASHES)

# The root on-prem verbs delegate here so readiness checks exactly the kit that
# up-trust / upgrade-trust will read, including env suffixes and KIT_FILE overrides.
# It also writes the checklist as a report (JSON, markdown and HTML) under CHECKS_OUT, as the self-tests do.
CHECKS_OUT ?= $(abspath $(CURDIR)/../build/checks)
onboard-onprem-trust:
	@HUB="$(HUB)" uv run --no-config deploy/scripts/onboard_onprem_trust.py $(KIT) --out '$(subst ','"'"',$(CHECKS_OUT))' --kit-file '$(subst ','"'"',$(if $(filter /%,$(KIT_FILE)),$(KIT_FILE),$(CURDIR)/$(KIT_FILE)))' $(ONBOARD_ARGS)

# Install a kit downloaded from the FLIP UI (FLIP#1852): decrypt it, create or update
# trust/.env.<CODE>.<hub> and stage the FL files in its FL_KIT_DIR. The trust CODE comes from the
# kit, so this needs no KIT and no kit file; HUB defaults to prod, as the root on-prem verbs do.
# The passphrase is prompted for (or read from stdin), never a variable here: `ps` would show it.
#   make -C trust install-kit FILE=<path> [HUB=stag] [KIT=<CODE>] [DELETE=1]
# FL_KIT_OUT=<dir> is for a trust whose FL client does not run on this host (FLIP#2300): the FL
# files go there as yours, for that platform's staging step. `make -C trust/deploy/helm install-kit`
# and the cloud roots' `join FILE=` pass it; on a Compose host leave it out.
install-kit:
	@[ -n "$(FILE)" ] || { echo "❌ FILE=<downloaded kit> is required. Usage: make -C trust install-kit FILE=<path> [HUB=stag]"; exit 1; }
	@uv run --no-config deploy/scripts/install_kit.py '$(subst ','"'"',$(FILE))' --env $(if $(IS_DEPLOYED),$(ENV),prod) $(if $(KIT),--kit $(KIT)) $(if $(DELETE),--delete-file) \
		$(if $(FL_KIT_OUT),--fl-kit-out '$(subst ','"'"',$(FL_KIT_OUT))') $(if $(NO_NEXT_STEP),--no-next-step) $(if $(NO_DATA_ROOT),--no-data-root)

# Prepare the third-party artifacts a development trust needs before `make up` (FLIP#1292): the
# XNAT plugins its dev stack bind-mounts. They are public upstream downloads, pinned with their
# checksums in xnat/artifacts.manifest, so no AWS access is involved. `make up` runs it (`_dev-host-ready`),
# keeping every file that already matches. ARTIFACTS_DIR=<dir> copies the files from a local directory
# instead, for a host with no internet route.
prepare-artifacts:
	$(MAKE) -C xnat xnat-plugins-download

# Create every bind-mount source this trust's containers write, each owned by its container's uid
# (FLIP#1723). Setting another uid's ownership needs root, so this is the one step of an on-prem
# bring-up that does: whoever prepares the host runs it once, as root, on the host itself; a
# non-root bring-up then only checks. It deletes nothing and never touches xnat-db's data dir,
# so it is safe to re-run beside a live site. It also gives the FL kit to its client's uid
# (ensure_fl_kit_owner). The on-prem Ansible playbook does the same for
# /opt/flip. The images base hands its owner to the net dirs, so whoever created it (root, or
# the operator before the first refusal) it goes to imaging-api's uid first. A kit whose
# FLIP_UID/FLIP_GID are the operator's own ids needs none of this: its containers run as them (FLIP#1731).
prepare-host-dirs:
	$(require_kit_file)
	@[ "$$(id -u)" = 0 ] || { \
	  echo "❌ prepare-host-dirs sets directory owners to the containers' uids, which needs root."; \
	  echo "   Run it as root on the trust host (sudo -E make -C trust prepare-host-dirs KIT=$(KIT)$(if $(HUB), HUB=$(HUB))),"; \
	  echo "   or ask the host owner to."; exit 1; }
	@base="$(IMAGES_BASE)"; mkdir -p "$$base"; \
	[ "$$($(call stat_fmt,%u) "$$base")" = "$(API_UID)" ] || chown $(API_UID):$(API_GID) "$$base"
	$(call ensure_data_dirs,$(OMOP_DATA_ABS),$(ORTHANC_STORAGE_ABS))
	$(ensure_net_dirs)
	$(ensure_snapshot_dir)
	$(MAKE) --no-print-directory -C xnat xnat-prepare-dirs KIT=$(KIT) HUB=$(HUB) $(XNAT_KIT_FILE_ARG)
	$(ensure_fl_kit_owner)
	@echo "✅ Host directories for $(KIT) are ready; the bring-up needs only Docker access from here."

# Bring up the trust stack selected by KIT (e.g. KIT=GSTT) from trust/.env.<KIT>.<env>.
# Containers start on empty, pre-created volumes; ensure-seeded then loads PROJECTS at the
# pinned data version (FLIP#1101/#1187), and later `up`s just mount the persisted volumes.
# Pull/build behaviour: see UP_PULL_FLAGS above. require-kit-file and require-xnat-aetitle go
# first so a missing or bad kit is refused before anything is created or fetched. That relies
# on make's left-to-right order, which holds for the serial make these verbs are run with.
#
# FIRST-INSTALL VERB. Its ensure-seeded step seeds an empty OMOP or PACS (never with
# TRUST_DATA_SEED=false), and its up-xnat step runs xnat-reset, which wipes the XNAT archive and database — never run
# it, or restart-trust, to move a live site to a release; that is upgrade-trust (FLIP#1204).
up-trust: require-kit-file require-xnat-aetitle create-networks create-trust-network
	$(xnat_reset_guard)
	$(require_trust_data_seed)
	@echo "🚢 Starting Trust services (KIT=$(KIT))..."
	@echo "⚙️ Using kit file $(KIT_FILE_LABEL)"
	@echo "🧠 FL_BACKEND=$(FL_BACKEND) ($(FL_BACKEND_COMPOSE_FILE))"
	$(require_monailabel_supported)
	$(check_slot_not_taken)
	$(refuse_remote_governance)
	$(call ensure_data_dirs,$(OMOP_DATA_ABS),$(ORTHANC_STORAGE_ABS))
	$(ensure_net_dirs)
	$(ensure_snapshot_dir)
	@echo "$(GPU_STATUS_MSG)"
	@$(if $(MONAILABEL_OVERRIDE),echo "$(MONAI_LABEL_STATUS_MSG)",:)
	$(TRUST_VARS) ${DOCKER_COMPOSE_CMD} $(GPU_OVERRIDE) $(MONAILABEL_OVERRIDE) $(TRUST_OVERRIDE) -p $(TRUST_PROJECT) up -d $(UP_PULL_FLAGS)
	$(if $(EXTERNAL_OMOP),$(MAKE) check-omop KIT=$(KIT) HUB=$(HUB))
	$(MAKE) ensure-seeded KIT=$(KIT) HUB=$(HUB)
	@echo "🩻 Starting XNAT for $(KIT)..."
	$(MAKE) -C xnat up-xnat KIT=$(KIT) HUB=$(HUB) $(XNAT_KIT_FILE_ARG)
	$(if $(MONAILABEL_OVERRIDE),$(rebind_monailabel_archive))

# Validate the trust's governance document (FLIP#1259) WITHOUT starting anything.
# The services fail closed on an invalid policy, so an operator editing rules wants the
# error here rather than from a container that refuses to come back up. Runs the real
# loaders — the same code the services run at startup — so this cannot drift from what
# is actually enforced.
#
# Both halves: [disclosure]/[access] through data-access-api's loader, and the fl-client's
# [fl_privacy.nvflare] through flip.nvflare.site_policy, which also fails a filter this
# trust's FL_BACKEND would not enforce (Flower enforces none yet) and a filter set in both
# the document and FL_SITE_PRIVACY_*. Every FL_SITE_PRIVACY_* name is forwarded, not only
# the three the renderer knows, so a misspelt one is caught here.
#
# The interpreter is the host's own Python >= 3.11 (tomllib) with no project sync: `uv run`
# inside a service directory would first install that project's whole dependency set onto
# the trust host — nvflare, pandas and boto3 for flip-utils; fastapi, sqlalchemy and
# psycopg2 for data-access-api — to run modules that import only the standard library, and
# on a firewalled host it fails instead. Both checkers are stdlib-only and run as files, as
# `onboard-onprem-trust` runs the renderer.
GOVERNANCE_PYTHON = uv run --no-config --no-project --python '>=3.11' python
SITE_PRIVACY_KIT_ENV = $(foreach v,$(sort $(filter FL_SITE_PRIVACY_%,$(.VARIABLES))),$(v)="$($(v))")
# FLARE's fl-clients read their section through the one-shot fl-governance-init service
# (compose_trust.*.nvflare.yml). Flower has no such service and nothing that reads the file.
GOVERNANCE_INIT = $(if $(filter nvflare,$(FL_BACKEND)),fl-governance-init)
# Then fl-client-init does every write into their kits, which they mount read-only (FLIP#1570).
FL_CLIENT_INIT = $(if $(filter nvflare,$(FL_BACKEND)),fl-client-init)
# What an fl-client image needs for that: the init script and the client's write-free check.
FL_CLIENT_INIT_PROBE = $(if $(FL_CLIENT_INIT),test -x /opt/flip/fl-client-init.sh && python -m flip.nvflare.site_policy --help)

# Hubless self-test of this host's trust stack (FLIP#1390): a kit that needs no hub, the
# production stack as slot 1, health/seed/auth/C-STORE/FL-client checks, a report under
# /opt/flip/selftest, then teardown (SELFTEST_KEEP_UP=1 keeps it up). Run as root on an
# Azure node by `flip-node selftest <backend>`; needs no AWS and no hub.
selftest-node:
	@bash deploy/scripts/selftest_node.sh "$(FL_BACKEND)"

# Rotate this trust's TRUST_INTERNAL_SERVICE_KEY in its kit, on the site alone (FLIP#1714). The hub never
# checks this key, so no hub call is made and TRUST_API_KEY is untouched. It takes effect only when every
# trust container is recreated from the kit together: a container left on the old value refuses its
# siblings' calls. Recreate with the site's upgrade verb (`make upgrade-onprem-trust KIT=<CODE>` from the
# repo root on compose), not `up-trust`, which is a first-install command.
rotate-internal-service-key:
	$(require_kit_file)
	@python3 deploy/scripts/rotate_internal_service_key.py --kit-file "$(KIT_FILE)"
	@echo "   Next: recreate every trust container from $(KIT_FILE_LABEL), e.g. 'make upgrade-onprem-trust KIT=$(KIT)$(if $(HUB), HUB=$(HUB))' from the repo root."

check-governance:
	$(require_kit_file)
ifeq ($(strip $(ACCESS_POLICY_FILE)),)
	@echo "ℹ️  No ACCESS_POLICY_FILE set in $(KIT_FILE_LABEL) — no governance document to check."
	@echo "   Platform defaults apply: COHORT_QUERY_THRESHOLD=$(or $(COHORT_QUERY_THRESHOLD),10) and FL_SITE_PRIVACY_* only."
	@echo "   To adopt one, copy trust/governance.example.toml and point ACCESS_POLICY_FILE at it."
	@echo "🔍 Validating FL_SITE_PRIVACY_* with the fl-client's own loader (FL_BACKEND=$(FL_BACKEND))..."
	@tmp=$$(mktemp -d) && trap 'rmdir "$$tmp"' EXIT && \
	    $(SITE_PRIVACY_KIT_ENV) \
	    $(GOVERNANCE_PYTHON) ../flip-utils/flip/nvflare/site_policy.py --check --fl-backend $(FL_BACKEND) "$$tmp/privacy.json"
else
	@echo "🔍 Validating the [disclosure]/[access] half (KIT=$(KIT), floor COHORT_QUERY_THRESHOLD=$(or $(COHORT_QUERY_THRESHOLD),10))..."
	@ACCESS_POLICY_FILE="$(abspath $(ACCESS_POLICY_FILE))" \
	    COHORT_QUERY_THRESHOLD="$(or $(COHORT_QUERY_THRESHOLD),10)" \
	    PYTHONPATH=data-access-api $(GOVERNANCE_PYTHON) data-access-api/data_access_api/scripts/check_governance.py
	@echo "🔍 Validating the [fl_privacy] half with the fl-client's own loader (FL_BACKEND=$(FL_BACKEND))..."
	@tmp=$$(mktemp -d) && trap 'rmdir "$$tmp"' EXIT && \
	    ACCESS_POLICY_FILE="$(abspath $(ACCESS_POLICY_FILE))" $(SITE_PRIVACY_KIT_ENV) \
	    $(GOVERNANCE_PYTHON) ../flip-utils/flip/nvflare/site_policy.py --check --fl-backend $(FL_BACKEND) "$$tmp/privacy.json"
endif

# A governance document cannot reach a trust driven over a remote Docker endpoint (FLIP#1259).
# Compose resolves ACCESS_POLICY_FILE on the machine running it — the operator's workstation —
# and the daemon on the trust host then bind-mounts that path from its OWN filesystem, where it
# does not exist, so data-access-api and the fl-client would fail closed on every start. An EC2 node
# driven from the admin workstation (trust/deploy/terraform/aws/ec2 deploy / upgrade, a
# DOCKER_CONTEXT over ssh) does not support one; a real site runs compose on its own host. The endpoint
# is DOCKER_HOST, else the context DOCKER_CONTEXT names, else the current one (`docker context
# use`); a tcp:// daemon on this machine's loopback is local.
define refuse_remote_governance
	@if [ -n "$(strip $(ACCESS_POLICY_FILE))" ]; then \
	  host="$${DOCKER_HOST:-}"; \
	  if [ -z "$$host" ]; then \
	    host=$$(docker context inspect $${DOCKER_CONTEXT:+"$$DOCKER_CONTEXT"} --format '{{.Endpoints.docker.Host}}' 2>/dev/null || true); \
	  fi; \
	  case "$$host" in tcp://localhost[:/]*|tcp://localhost|tcp://127.0.0.1*|tcp://\[::1\]*) host="";; esac; \
	  case "$$host" in ssh://*|tcp://*) \
	    echo "❌ ACCESS_POLICY_FILE is set in $(KIT_FILE_LABEL), but Docker points at a remote daemon ($$host)."; \
	    echo "   Compose would resolve the document on this machine, and the trust host would mount a path"; \
	    echo "   it does not have. A governance document is not supported on a remotely driven trust (EC2):"; \
	    echo "   run compose on the trust host itself, or unset ACCESS_POLICY_FILE."; \
	    exit 1;; \
	  esac; \
	fi
endef

# Re-apply a changed governance document to a LIVE trust (FLIP#1259), touching no data.
#
# Deliberately NOT up-trust, and not restart-trust: up-trust is the first-install verb,
# whose up-xnat step runs xnat-reset (wiping the XNAT archive and database) and whose
# ensure-seeded step seeds an empty OMOP or PACS. A policy edit has no business going
# anywhere near either. Nor does it pull images or pre-create data dirs: --pull never keeps
# a dev compose's pull_policy: always from swapping the image under the edit, and the net
# dirs of a live trust already exist (as in _upgrade-trust-apply).
#
# Only the services that read the document are recreated: data-access-api, plus on FLARE
# fl-governance-init, fl-client-init and the fl-clients they write for. On Flower nothing else reads it, so
# its clients — and their running jobs — are left alone. Each reads it at container start.
#
# --force-recreate, not a plain `up -d`: compose decides whether to recreate from the
# service *config*, and an edited document changes the contents of a mounted file, not the
# config. A plain `up -d` answers "up to date" and leaves the previous policy in memory.
#
# Validated first (check-governance is a prerequisite), so a document the services would
# refuse never reaches them. Then it waits for data-access-api's `[governance]` startup line
# and compares its digest with the document's: an image that predates governance support
# prints no such line, and a mismatch means the service is not reading this file — either is
# a failure, not a ✅. On FLARE this interrupts any job the fl-clients are running: apply
# between runs. The image probes, the recreate and the wait: deploy/scripts/reload_governance.sh.
reload-governance: check-governance
	$(require_kit_file)
	$(check_slot_not_taken)
	$(refuse_remote_governance)
	@echo "♻️  Re-applying the governance document to $(KIT)'s enforcing services (no data is touched)..."
	@services="data-access-api"; \
	  if [ -n "$(GOVERNANCE_INIT)" ]; then \
	    $(resolve_fl_clients); \
	    services="$$services $(GOVERNANCE_INIT) $(FL_CLIENT_INIT) $$clients"; \
	  fi; \
	  $(TRUST_VARS) SERVICES="$$services" \
	  COMPOSE="${DOCKER_COMPOSE_CMD} -p $(TRUST_PROJECT)" \
	  COMPOSE_UP="${DOCKER_COMPOSE_CMD} $(GPU_OVERRIDE) $(TRUST_OVERRIDE) -p $(TRUST_PROJECT)" \
	  TRUST_PROJECT=$(TRUST_PROJECT) \
	  POLICY_DOC='$(subst ','"'"',$(if $(strip $(ACCESS_POLICY_FILE)),$(abspath $(ACCESS_POLICY_FILE))))' \
	  GOVERNANCE_INIT=$(GOVERNANCE_INIT) FL_CLIENT_INIT=$(FL_CLIENT_INIT) \
	  FL_CLIENT_INIT_PROBE='$(FL_CLIENT_INIT_PROBE)' API_IMAGE_TAG=$(DOCKER_TAG) FL_IMAGE_TAG=$(DOCKER_FL_TAG) \
	  bash deploy/scripts/reload_governance.sh

# Convert the archived scans that have DICOM but no NIfTI (a trigger fires on new scans only), through
# Container Service's bulk launch. Report only without LAUNCH=1. PROJECT, not PROJECTS (the datasets to
# seed). See trust/deploy/helm/TROUBLESHOOTING.md §2.3e.
reconvert-nifti:
	$(require_kit_file)
	@c=$(call trust_container,imaging-api); \
	if [ -z "$$c" ]; then echo "❌ imaging-api for $(KIT) (compose project $(TRUST_PROJECT)) is not running."; exit 1; fi; \
	docker exec "$$c" python -m imaging_api.scripts.reconvert_nifti \
	  $(foreach id,$(PROJECT),--project $(id)) $(if $(LAUNCH),--launch) $(if $(WAIT),--wait $(WAIT)) \
	  $(if $(MAX_ATTEMPTS),--max-attempts $(MAX_ATTEMPTS)) $(if $(RELAUNCH_UNFINISHED),--relaunch-unfinished)

# A kit still holding register-trust's placeholder slot was never registered, so up-trust (which refuses
# placeholders) never started it and there is nothing to stop; the placeholder in the compose project name
# would otherwise reach the shell as a `<` redirect (FLIP#2297).
down-trust:
	$(require_kit)
ifneq ($(filter <%,$(TRUST_NUM)),)
	@echo "ℹ️  $(KIT) has no FL kit slot yet (never registered), so nothing of it is running."
else
	$(check_slot_not_taken)
	@echo "🛑 Stopping Trust services (KIT=$(KIT))..."
	$(TRUST_VARS) ${DOCKER_COMPOSE_CMD} $(MONAILABEL_OVERRIDE) $(TRUST_OVERRIDE) -p $(TRUST_PROJECT) down --remove-orphans
	@echo "🩻 Stopping XNAT for $(KIT)..."
	$(MAKE) -C xnat down-xnat KIT=$(KIT) HUB=$(HUB) $(XNAT_KIT_FILE_ARG)
endif

# Delete what the development trusts stored (FLIP#2493), for `make reset`: each kit's containers
# and volumes, then its OMOP, PACS, XNAT, image and cohort snapshot directories, so its next `up`
# seeds it afresh. The kit files stay, and nothing needs sudo (remove_trees). Development only.
reset-data:
	@[ -z "$(IS_DEPLOYED)" ] || { echo "❌ reset-data deletes trust data and is for development trusts only." >&2; exit 1; }
	@$(call old_kits_hint,)rc=0; for kit in $(call kit_codes,); do $(MAKE) reset-data-kit KIT=$$kit || rc=1; done; exit $$rc

reset-data-kit:
	$(require_kit)
ifneq ($(filter <%,$(TRUST_NUM)),)
	@echo "ℹ️  $(KIT) has no FL kit slot yet (never registered), so it holds no data."
else
	$(check_slot_not_taken)
	$(TRUST_VARS) ${DOCKER_COMPOSE_CMD} $(MONAILABEL_OVERRIDE) $(TRUST_OVERRIDE) -p $(TRUST_PROJECT) down --volumes --remove-orphans
	$(MAKE) -C xnat reset-data-xnat KIT=$(KIT) HUB=$(HUB) $(XNAT_KIT_FILE_ARG)
	$(call remove_trees,"$(OMOP_DATA_ABS)" "$(ORTHANC_STORAGE_ABS)" "$(abspath $(IMAGES_BASE))" "$(abspath $(COHORT_SNAPSHOT_DIR_HOST))")
endif

# The guard runs first here: down-trust would otherwise stop a live trust before up-trust refused to reset it.
# Steps in the recipe, not prerequisites, so `make -j` cannot start down-trust beside the guard.
restart-trust:
	$(require_kit_file)
	$(xnat_reset_guard)
	$(MAKE) down-trust KIT=$(KIT) HUB=$(HUB)
	$(MAKE) up-trust KIT=$(KIT) HUB=$(HUB)

# First-install verbs delete XNAT's data; trust/xnat's guard refuses that on a deployed trust that holds any.
xnat_reset_guard = @$(MAKE) --no-print-directory -C xnat xnat-first-install-guard KIT=$(KIT) HUB=$(HUB) $(XNAT_KIT_FILE_ARG)
xnat-first-install-guard:
	$(require_kit_file)
	$(xnat_reset_guard)

# ── Release upgrade (FLIP#1204) ───────────────────────────────────────────
# Move a LIVE trust to a release, data intact: "pull the target tag, recreate what
# changed, touch no data". Deliberately not a prerequisite chain through up-trust —
# that is the first-install verb, and its data steps belong to a first install:
# ensure-seeded loads the sample data into an empty OMOP or PACS, and up-xnat runs
# xnat-reset (`sudo rm -rf $XNAT_DATA_DIR`, archive AND database).
# restart-trust inherits all of that. A deliberate re-seed stays an explicit
# `make -C trust seed`, never a side effect of an upgrade. Use this for every redeploy of
# an existing site; use up-trust only to install one.
#
# Two phases, because the kit is -include'd at parse time: phase 1 lets the resolver
# (trust/deploy/scripts/site_upgrade.py) pick the target — TAG=, else the release the hub runs —
# confirm it — refusing a release target unless THIS checkout is at that tag, since the
# compose files below come from the checkout, not the images (ALLOW_CHECKOUT_DRIFT=1
# overrides) — and rewrite DOCKER_TAG/DOCKER_FL_TAG in the kit; phase 2 is a sub-make
# that re-reads the kit so every $(DOCKER_TAG) below is the new one. `docker compose`
# itself reads the kit through --env-file, so the images it pulls are the new ones too.
#   make -C trust upgrade-trust KIT=<CODE> HUB=<env> [TAG=vX.Y.Z] [FL_TAG=vX.Y.Z] [FORCE=1] [YES=1]
# The XNAT running now: a trust that migrate-trust-layout has not moved yet still runs it as its
# slot-numbered swarm stack, which the port check and the backup before the move must look at.
LIVE_XNAT_STACK = $(if $(shell docker service ls -q --filter label=com.docker.stack.namespace=$(LEGACY_XNAT_STACK) 2>/dev/null),$(LEGACY_XNAT_STACK),$(XNAT_STACK))

upgrade-trust: require-xnat-aetitle
	$(require_kit_file)
	$(check_slot_not_taken)
	$(refuse_remote_governance)
	$(refuse_gpu_driver_mismatch)
	@$(MAKE) --no-print-directory -C xnat xnat-check-ports KIT=$(KIT) HUB=$(HUB) XNAT_STACK=$(LIVE_XNAT_STACK) $(XNAT_KIT_FILE_ARG)
	uv run --no-config deploy/scripts/site_upgrade.py plan --kit-file $(KIT_FILE) $(if $(TAG),--tag $(TAG)) $(if $(FL_TAG),--fl-tag $(FL_TAG)) $(if $(FORCE),--force) $(if $(YES),--yes) $(if $(ALLOW_CHECKOUT_DRIFT),--allow-checkout-drift)
	$(MAKE) _upgrade-trust-apply KIT=$(KIT) HUB=$(HUB)

# A GPU kit (GPU_OVERRIDE) refuses to upgrade while this host's nvidia-smi fails, typically NVIDIA libraries updated
# without a reboot (FLIP#2309): checked before the kit is pinned, so the running FL client is left as it is.
# gpu_driver.py skips when Docker drives another machine; SKIP_GPU_CHECK=1 skips it.
define refuse_gpu_driver_mismatch
	@[ -z "$(GPU_OVERRIDE)" ] || uv run --no-config deploy/scripts/gpu_driver.py --docker $(if $(filter 1 true,$(SKIP_GPU_CHECK)),--skip)
endef

# FLIP_UID is a first-install choice (FLIP#1731): a site's data dirs carry the ids its install
# gave them, and a kit that turns FLIP_UID on, changes it or clears it afterwards recreates
# Orthanc and the APIs as a uid that owns none of their files, so they crash-loop while the first
# visible refusal is XNAT's. Refuse before anything is pulled, naming the directory that disagrees;
# re-owning data is the operator's deliberate step, never this verb's. The Orthanc dir always
# belongs to $(ORTHANC_UID) (FLIP_UID, else 999: every bring-up chowns it so), which catches all
# three; the OMOP and net-1 dirs only have a fixed owner under FLIP_UID (without it, Postgres's
# and the Ansible flip_owner's). Over a remote DOCKER_CONTEXT the dirs are on another host.
define refuse_flip_uid_change
	@[ -z "$$DOCKER_CONTEXT" ] || exit 0; \
	for d in $(if $(FLIP_UID),"$(OMOP_DATA_ABS)") "$(ORTHANC_STORAGE_ABS)" $(if $(FLIP_UID),"$(IMAGES_BASE)/net-1"); do \
	  [ -d "$$d" ] || continue; \
	  owner="$$($(call stat_fmt,%u) "$$d")"; \
	  [ "$$owner" = "$(ORTHANC_UID)" ] || { \
	    echo "❌ The kit $(if $(FLIP_UID),sets FLIP_UID=$(FLIP_UID),leaves FLIP_UID unset (the image uids)), but $$d is owned by uid $$owner:"; \
	    echo "   this site was installed under other ids. FLIP_UID is a first-install choice: put back the FLIP_UID the"; \
	    echo "   site was installed with$(if $(FLIP_UID), (or unset it),), or, to move a live site, stop it and re-own its data dirs as"; \
	    echo "   root first (chown -R, which this verb never does: they hold data)."; exit 1; }; \
	done
endef

# Phase 2 of upgrade-trust — never call directly (the tag it applies is whatever the
# kit says, which is only right after phase 1 wrote it). No ensure_net_dirs: the net
# dirs of a running site already exist with the ownership its first install gave them,
# and creating net-2 under /opt/flip needs root the operator's upgrade session may not have.
_upgrade-trust-apply:
	$(require_kit_file)
	$(check_slot_not_taken)
	$(refuse_flip_uid_change)
	$(MAKE) --no-print-directory -C xnat xnat-backup-writable KIT=$(KIT) HUB=$(HUB) $(XNAT_KIT_FILE_ARG)
	$(MAKE) --no-print-directory -C xnat xnat-web-dirs KIT=$(KIT) HUB=$(HUB) $(XNAT_KIT_FILE_ARG)
	@echo "⬆️  Upgrading trust services (KIT=$(KIT)) to $(DOCKER_TAG) (FL client $(DOCKER_FL_TAG))..."
	@echo "$(GPU_STATUS_MSG)"
	# A site upgrading from before the membership store (FLIP#857) has no directory for it yet.
	$(ensure_snapshot_dir)
	$(TRUST_VARS) ${DOCKER_COMPOSE_CMD} $(GPU_OVERRIDE) $(MONAILABEL_OVERRIDE) $(TRUST_OVERRIDE) -p $(TRUST_PROJECT) pull
	# Back XNAT up while it runs, before anything below can stop it. XNAT_PREPARED=1 resumes an upgrade
	# whose layout move stopped after this backup, with XNAT already down (migrate-trust-layout says so).
	$(if $(XNAT_PREPARED),@echo "⏭️  XNAT was backed up by the upgrade this resumes (XNAT_PREPARED=1).",$(MAKE) --no-print-directory -C xnat xnat-upgrade-prepare KIT=$(KIT) HUB=$(HUB) XNAT_STACK=$(LIVE_XNAT_STACK) $(XNAT_KIT_FILE_ARG))
	$(MAKE) --no-print-directory migrate-trust-layout KIT=$(KIT) HUB=$(HUB)
	$(TRUST_VARS) ${DOCKER_COMPOSE_CMD} $(GPU_OVERRIDE) $(MONAILABEL_OVERRIDE) $(TRUST_OVERRIDE) -p $(TRUST_PROJECT) up -d
	# The database outlives the upgrade, and its read-only role was provisioned by the image the site
	# was installed with: re-apply the grants from the image just pulled. Reported, not fatal, if it
	# fails — the services are already on the new release and the operator can run it again.
	@$(if $(LOCAL_OMOP),$(MAKE) --no-print-directory omop-db-roles KIT=$(KIT) HUB=$(HUB) || \
	  echo "⚠️  The read-only role's grants were not re-applied. Run: make -C trust omop-db-roles KIT=$(KIT) HUB=$(HUB)",:)
	@echo "🩻 Upgrading XNAT for $(KIT) in place (no reset)..."
	$(MAKE) -C xnat upgrade-xnat KIT=$(KIT) HUB=$(HUB) XNAT_PREPARED=1 $(XNAT_KIT_FILE_ARG)
	@echo "⬆️  $(KIT): kit pinned to $(DOCKER_TAG), images pulled, containers recreated and XNAT upgraded. The trust containers were not checked."
	@echo "   Verify: every container is up (docker compose -p $(TRUST_PROJECT) ps) and trust-api /health reports the new version and hub_key_match=true."

# A trust installed before FLIP#2356 runs on a swarm overlay network, which its XNAT needed as a
# swarm stack, and a deployed one under slot-numbered names (deploy/instance.mk). After a Docker
# restart (a reboot, a containerd update) Docker restarts an overlay's containers only once the swarm
# is up, and one also attached to another network not at all, so a trust could stay offline after a
# routine reboot. Run by _upgrade-trust-apply after xnat-upgrade-prepare has backed XNAT up: it
# removes the XNAT swarm stack and the trust's containers, which come back with the rest of the
# upgrade, replaces the overlay with a bridge, and copies the trust's named volumes (Loki's logs,
# Grafana's state) to the new project's. The old volumes stay, for a rollback. A no-op once moved.
# It refuses before stopping anything while a container from outside the trust is on the overlay. A
# failure after the stop leaves XNAT down but already backed up, so each one names the resume: the
# same upgrade with XNAT_PREPARED=1, which skips the backup it can no longer take. `docker network rm`
# returns before a swarm overlay has left the node's own list, so the step waits for it: the bridge
# of the same name cannot be created while the overlay is still listed.
TRUST_NAMED_VOLUMES := trust-local-loki-data trust-local-grafana-data
# The sub-make below is named through XNAT_MAKE, not $(MAKE): make runs a recipe line naming $(MAKE) even
# under `make -n`, and this line stops the trust.
XNAT_MAKE = $(MAKE) --no-print-directory -C xnat
MIGRATE_RESUME = echo "   XNAT, if stopped, was backed up first. Once fixed, run the same upgrade-trust again with XNAT_PREPARED=1."
migrate-trust-layout:
	$(require_kit)
	@driver="$$(docker network inspect -f '{{.Driver}}' $(LEGACY_TRUST_NETWORK) 2>/dev/null)"; \
	[ "$$driver" = overlay ] || { [ -n "$$driver" ] && [ "$(LEGACY_TRUST_NETWORK)" != "$(TRUST_NETWORK)" ]; } || exit 0; \
	others="$$(docker ps -a --filter network=$(LEGACY_TRUST_NETWORK) \
	  --format '{{.Names}} {{.Label "com.docker.compose.project"}}{{.Label "com.docker.stack.namespace"}}' \
	  | awk '$$2 != "$(LEGACY_TRUST_PROJECT)" && $$2 != "$(LEGACY_XNAT_STACK)" { printf "%s ", $$1 }')"; \
	if [ -n "$$others" ]; then \
	  echo "❌ Containers outside the trust are on $(LEGACY_TRUST_NETWORK): $$others"; \
	  echo "   Disconnect them (docker network disconnect $(LEGACY_TRUST_NETWORK) <name>), then run upgrade-trust again."; \
	  echo "   Nothing was stopped."; exit 1; \
	fi; \
	echo "🔀 Moving $(KIT) off $(LEGACY_TRUST_NETWORK) to $(TRUST_NETWORK), a bridge, with XNAT as Compose project $(XNAT_STACK) (FLIP#2356)..."; \
	$(XNAT_MAKE) xnat-stack-down STACK=$(LEGACY_XNAT_STACK) && \
	$(TRUST_VARS) TRUST_NETWORK_NAME=$(LEGACY_TRUST_NETWORK) \
	  ${DOCKER_COMPOSE_CMD} $(GPU_OVERRIDE) $(MONAILABEL_OVERRIDE) $(TRUST_OVERRIDE) -p $(LEGACY_TRUST_PROJECT) down && \
	docker network rm $(LEGACY_TRUST_NETWORK) >/dev/null || { $(MIGRATE_RESUME); exit 1; }; \
	i=0; while docker network inspect $(LEGACY_TRUST_NETWORK) >/dev/null 2>&1; do \
	  [ $$i -lt 60 ] || { echo "❌ $(LEGACY_TRUST_NETWORK) is still there 60s after its removal."; $(MIGRATE_RESUME); exit 1; }; \
	  sleep 1; i=$$((i + 1)); \
	done
	@[ "$(LEGACY_TRUST_PROJECT)" != "$(TRUST_PROJECT)" ] || exit 0; \
	for v in $(TRUST_NAMED_VOLUMES); do \
	  docker volume inspect $(LEGACY_TRUST_PROJECT)_$$v >/dev/null 2>&1 || continue; \
	  ! docker volume inspect $(TRUST_PROJECT)_$$v >/dev/null 2>&1 || continue; \
	  docker volume create --label com.docker.compose.project=$(TRUST_PROJECT) --label com.docker.compose.volume=$$v \
	    $(TRUST_PROJECT)_$$v >/dev/null && \
	  docker run --rm --user 0 --entrypoint cp -v $(LEGACY_TRUST_PROJECT)_$$v:/from:ro -v $(TRUST_PROJECT)_$$v:/to \
	    $(HOST_TOOLS_IMAGE) -a /from/. /to/ || { \
	    echo "❌ Could not copy volume $(LEGACY_TRUST_PROJECT)_$$v to $(TRUST_PROJECT)_$$v."; $(MIGRATE_RESUME); \
	    docker volume rm $(TRUST_PROJECT)_$$v >/dev/null 2>&1; exit 1; }; \
	  echo "   Copied volume $(LEGACY_TRUST_PROJECT)_$$v to $(TRUST_PROJECT)_$$v (the old one stays until you remove it)."; \
	done
	@$(MAKE) --no-print-directory create-trust-network KIT=$(KIT) HUB=$(HUB) || { $(MIGRATE_RESUME); exit 1; }

# EC2 variant — no host-port override, --pull always. Networks and the trust's
# data are provisioned on the instance by trust/deploy/ansible/aws-ec2.yml, so the
# create-networks prerequisite and the ensure-seeded step are intentionally omitted.
# The EC2 t3.xlarge is GPU-less, so the fl-client is pinned to CPU regardless of
# the kit's NUM_AVAILABLE_GPUS. Two mechanisms must BOTH be neutralised:
#   1. GPU_OVERRIDE (the docker GPU-passthrough overlay) is omitted — otherwise
#      `up` fails with "could not select device driver".
#   2. NUM_AVAILABLE_GPUS is forced to 0 in the env prefix (shell env beats the
#      kit's --env-file) — otherwise the fl-client's generated nvflare
#      resources.json keeps num_of_gpus=1 and the client dies at startup with
#      "num_of_gpus specified (1) exceeds available GPUs: 0". Omitting the
#      overlay alone (mechanism 1) does NOT cover this.
# Together these defend the deploy against a kit seeded NUM_AVAILABLE_GPUS=1 (the
# template default). A GPU-equipped EC2 instance would drop the override and add
# $(GPU_OVERRIDE) back.
# Deliberately no $(ensure_net_dirs) here: this recipe runs on the operator's
# workstation against a remote docker context, so a local mkdir cannot touch the
# EC2 host — the per-net images dirs there are pre-created (ubuntu-owned) by the
# AWS provisioning playbook (trust/deploy/ansible/aws-ec2.yml). The networks, unlike
# those dirs, do reach the host (docker goes through the context); they are made after
# the guards, not as prerequisites, so a missing kit or a refused slot changes nothing there.
up-trust-ec2: require-xnat-aetitle
	$(require_kit_file)
	$(check_slot_not_taken)
	$(refuse_remote_governance)
	$(xnat_reset_guard)
	@echo "🚢 Starting Trust services on EC2 (KIT=$(KIT))..."
	@echo "⚙️ Using kit file $(KIT_FILE_LABEL)"
	@echo "🧠 FL_BACKEND=$(FL_BACKEND) ($(FL_BACKEND_COMPOSE_FILE))"
	@echo "🖥️  EC2 trust runs CPU-only by design — GPU overlay omitted + NUM_AVAILABLE_GPUS forced to 0 (t3.xlarge has no GPU)."
	@# Refuse rather than silently drop the overlay. require_monailabel_supported is not
	@# enough here: it keys off GPU_OVERRIDE, which a kit seeded with the template default
	@# NUM_AVAILABLE_GPUS=1 leaves non-empty even though the t3.xlarge has no GPU. Without
	@# this the kit says MONAI Label is on, the deploy says nothing, and no server ever runs.
	@if [ "$(strip $(MONAI_LABEL))" = "true" ]; then \
		echo "❌ MONAI_LABEL=true is not supported on the EC2 trust path — this instance type"; \
		echo "   has no GPU (that is why the GPU overlay is omitted above). Set MONAI_LABEL=false"; \
		echo "   in trust/$(KIT_FILE), or deploy this trust on a GPU host with up-trust."; \
		exit 1; \
	fi
	$(ensure_snapshot_dir)
	$(MAKE) create-networks create-trust-network KIT=$(KIT) HUB=$(HUB)
	$(TRUST_VARS) NUM_AVAILABLE_GPUS=0 ${DOCKER_COMPOSE_CMD} -p $(TRUST_PROJECT) up -d --pull always
	$(if $(EXTERNAL_OMOP),$(MAKE) check-omop KIT=$(KIT) HUB=$(HUB))
	@echo "🩻 Starting XNAT for $(KIT)..."
	$(MAKE) -C xnat up-xnat KIT=$(KIT) HUB=$(HUB) $(XNAT_KIT_FILE_ARG)

down-trust-ec2:
	$(require_kit)
	$(check_slot_not_taken)
	@echo "🛑 Stopping Trust services on EC2 (KIT=$(KIT))..."
	$(TRUST_VARS) ${DOCKER_COMPOSE_CMD} -p $(TRUST_PROJECT) down --remove-orphans
	@echo "🩻 Stopping XNAT for $(KIT)..."
	$(MAKE) -C xnat down-xnat KIT=$(KIT) HUB=$(HUB) $(XNAT_KIT_FILE_ARG)

# What a development host needs before its trusts' XNATs start (FLIP#2492): the plugin cache, fetched once
# (a no-op while it matches xnat/artifacts.manifest), and Docker in Swarm mode, where XNAT's Container Service
# runs its jobs. The swarm listens on loopback only: --advertise-addr alone leaves 2377 open on every interface.
# A deployed trust's host is prepared by its installer instead.
_dev-host-ready:
ifeq ($(IS_DEPLOYED),)
	@$(MAKE) --no-print-directory prepare-artifacts
	@[ "$$(docker info --format '{{.Swarm.LocalNodeState}}' 2>/dev/null)" = active ] || { \
		echo "🐝 Enabling Docker Swarm mode on this host, for XNAT's Container Service jobs"; \
		docker swarm init --advertise-addr 127.0.0.1 --listen-addr 127.0.0.1:2377 >/dev/null; }
endif

# Dev convenience: bring up every registered dev trust. The kit files
# (trust/.env.<CODE>.$(ENV), written by `make register-trusts`) ARE the list —
# each is a separate sub-make so its `-include` loads only that trust's kit.
up: create-networks _dev-host-ready
	@$(call old_kits_hint,)[ -n "$(call kit_codes,)" ] || echo "ℹ️  No trust/.env.*.$(ENV) kits found — run 'make register-trusts' (from repo root) first."
	@for kit in $(call kit_codes,); do \
	  $(MAKE) up-trust KIT=$$kit || { echo "❌ Failed to start trust $$kit"; exit 1; }; \
	done

down:
	@$(call old_kits_hint,)rc=0; for kit in $(call kit_codes,); do $(MAKE) down-trust KIT=$$kit || rc=1; done; exit $$rc

# Sets the shell variable `clients` to the fl-client-net-N services the composed stack
# defines: one per FL net in development, net-1 only in production (FLIP#1677). Same files
# and overlays as the compose call it feeds; an empty list fails rather than act on every service.
define resolve_fl_clients
clients=$$($(TRUST_VARS) ${DOCKER_COMPOSE_CMD} $(GPU_OVERRIDE) $(TRUST_OVERRIDE) -p $(TRUST_PROJECT) \
	  config --services | grep -x 'fl-client-net-[0-9]*' | tr '\n' ' '); \
	if [ -z "$$clients" ]; then \
	  echo "❌ No fl-client-net-N service in the composed config. Check it renders:"; \
	  echo "   TRUST_FL_CLIENT_KEY=x docker compose --env-file $(KIT_FILE) --project-directory . \\"; \
	  echo "       -f $(COMMON_COMPOSE_FILE) -f $(FL_BACKEND_COMPOSE_FILE) config --services"; \
	  exit 1; \
	fi
endef

# Start / stop only the FL client containers, leaving the rest of each trust stack up.
# Each dev trust project (trust1, trust2) runs a client per FL net, a deployed trust net-1
# only, hence resolve_fl_clients. Per-trust delegation uses the same KIT machinery as up-trust:
# the sub-make's `-include ../.env.<KIT>` re-resolves TRUST_VARS / TRUST_PROJECT /
# TRUST_OVERRIDE for that kit alone, so Trust_1 picks up its host-port override
# and Trust_2 stays on the network ports from its kit file.
up-fl-clients:
	@echo "🚢 Starting FL clients..."
	@$(call old_kits_hint,)rc=0; for kit in $(call kit_codes,); do $(MAKE) up-fl-clients-kit KIT=$$kit || rc=1; done; exit $$rc

up-fl-clients-kit:
	$(require_kit_file)
	$(check_slot_not_taken)
	@echo "$(GPU_STATUS_MSG)"
	$(ensure_net_dirs)
	@$(resolve_fl_clients); \
	  $(TRUST_VARS) ${DOCKER_COMPOSE_CMD} $(GPU_OVERRIDE) $(TRUST_OVERRIDE) -p $(TRUST_PROJECT) \
	    up -d --no-deps $(UP_PULL_FLAGS) $(GOVERNANCE_INIT) $(FL_CLIENT_INIT) $$clients

down-fl-clients:
	@echo "🛑 Stopping and removing FL clients..."
	@$(call old_kits_hint,)rc=0; for kit in $(call kit_codes,); do $(MAKE) down-fl-clients-kit KIT=$$kit || rc=1; done; exit $$rc

down-fl-clients-kit:
	$(require_kit)
	$(check_slot_not_taken)
	@$(resolve_fl_clients); \
	  $(TRUST_VARS) ${DOCKER_COMPOSE_CMD} $(TRUST_OVERRIDE) -p $(TRUST_PROJECT) rm -fs $$clients

# The two data bind sources, resolved to what the compose file mounts, as absolute paths:
# the sub-makes in omop-db/ and orthanc/ run from their own directories, so a relative
# kit value (./my-omop/db_data) would resolve one level too deep there.
# ONE default each, handed to compose in TRUST_VARS when the kit leaves the line unset, so the
# directory prepared and owned here is the one compose mounts (FLIP#2047). The deployed defaults are the prod
# compose's own fallbacks, which a site that never set the line already mounts: never move them.
# They are not per slot, so two trusts on one host must each set the line (the onboarding
# checklist fails a kit that leaves it unset) or FLIP_DATA_ROOT.
OMOP_DATA_ABS = $(abspath $(or $(OMOP_DATA_DIR),$(call data_root_or,omop,/opt/flip/omop/db_data)))
ORTHANC_STORAGE_ABS = $(abspath $(or $(ORTHANC_STORAGE_DIR),$(call data_root_or,orthanc,/opt/flip/orthanc/orthanc-storage)))

# The containers are found by their compose labels rather than by name, so this works
# on a second FLIP_INSTANCE too (container names are never set, see AGENTS.md).
trust_container = $$(docker ps -q -f label=com.docker.compose.project=$(TRUST_PROJECT) -f label=com.docker.compose.service=$(1) | head -1)

# omop-db is ready once its FINAL server answers over TCP: during a first-start init the
# entrypoint runs a temporary server on the unix socket only, so a TCP pg_isready stays
# negative until the schema and role scripts have finished — exactly the moment seeding
# may begin. Initdb on an empty volume takes a few seconds; the budget covers a slow disk.
wait-omop-db:
	$(require_kit)
	$(require_local_omop)
	@echo "⏳ Waiting for omop-db ($(KIT)) to accept connections..."
	@for i in $$(seq 1 120); do \
	  c=$(call trust_container,omop-db); \
	  if [ -n "$$c" ] && docker exec "$$c" pg_isready -h localhost -U "$(OMOP_POSTGRES_USER)" -d "$(OMOP_POSTGRES_DB)" >/dev/null 2>&1; then exit 0; fi; \
	  sleep 2; \
	done; echo "❌ omop-db ($(KIT)) not ready after 240s — docker logs $(call trust_container,omop-db)"; exit 1

# Re-apply the read-only role's grants and settings in a RUNNING omop-db, from the script its
# image ships (trust/omop-db/files/create_readonly_users.sql). The postgres entrypoint runs that
# script at first initdb only, so a site that keeps its database across an upgrade would
# otherwise keep the grants its first image gave it. upgrade-trust runs this; the Kubernetes
# chart does the same from its omop-db postStart hook. Safe to repeat, changes no data and
# never touches the role's password.
#   make -C trust omop-db-roles KIT=<CODE> [HUB=<env>]
omop-db-roles: wait-omop-db
	@echo "🔐 Re-applying the read-only role's grants in omop-db ($(KIT))..."
	@docker exec "$(call trust_container,omop-db)" /docker-entrypoint-initdb.d/50_create_readonly_users.sh

# A trust whose OMOP is in a PostgreSQL the site runs (OMOP_EXTERNAL_HOST, FLIP#2604) connects to a database that is
# already there. A test trust has none, so prepare-omop sets one up before the bring-up: in the empty database the
# kit names, it creates the OMOP schema and the read-only login, then loads the sample data. It is refused with
# TRUST_DATA_SEED=false, the mark of a trust with its own data. It signs in as the database's admin, whose name and
# password are in a file of their own and never in the kit: OMOP_ADMIN_ENV_FILE holds OMOP_POSTGRES_USER=<admin>
# and OMOP_POSTGRES_PASSWORD=<password>, unquoted. Run it where the database answers: on the node, or with
# DOCKER_CONTEXT set to it, since nothing is mounted from this checkout. Safe to repeat; RESEED=true loads the
# sample data again, after a trust/.data_version bump.
#   make -C trust prepare-omop KIT=<CODE> HUB=<env> OMOP_ADMIN_ENV_FILE=/root/omop-admin.env
OMOP_SSLMODE = $(or $(strip $(subst ",,$(subst ',,$(OMOP_EXTERNAL_SSLMODE)))),verify-full)
OMOP_DB_IMAGE = ghcr.io/londonaicentre/omop-db:$(or $(OMOP_DB_TAG),$(DOCKER_TAG))
# uv's image, the one the Helm chart and the EC2 play run seed_trust.sh in; scripts/tests/test_mirror_images.py pins it.
SEED_IMAGE := ghcr.io/londonaicentre/mirror/astral-sh/uv:python3.13-bookworm-slim@sha256:531f855bda2c73cd6ef67d56b733b357cea384185b3022bd09f05e002cd144ca
OMOP_PREPARE_VOLUME = $(TRUST_PROJECT)-omop-prepare
OMOP_PREPARE_OPTIONS = --rm -v $(OMOP_PREPARE_VOLUME):/work -e WORK_DIR=/work --env-file "$(OMOP_ADMIN_ENV_FILE)" \
	-e OMOP_DB_HOST=$(EXTERNAL_OMOP) -e OMOP_DB_PORT=$(or $(OMOP_EXTERNAL_PORT),5432) -e OMOP_POSTGRES_DB=$(OMOP_POSTGRES_DB) \
	-e PGSSLMODE=$(OMOP_SSLMODE)
prepare-omop: export DATA_ACCESS_POSTGRES_PASSWORD := $(DATA_ACCESS_POSTGRES_PASSWORD)
prepare-omop:
	$(require_kit_file)
	$(require_trust_data_seed)
	@[ -n "$(EXTERNAL_OMOP)" ] || { echo "❌ $(KIT_FILE_LABEL) sets no OMOP_EXTERNAL_HOST: this trust runs its own omop-db, which prepares itself."; exit 1; }
	@[ "$(TRUST_DATA_SEED_EFFECTIVE)" = true ] || { echo "❌ $(KIT_FILE_LABEL) has TRUST_DATA_SEED=false: prepare-omop sets up a test database, and this trust connects to its own."; exit 1; }
	@[ -f "$(OMOP_ADMIN_ENV_FILE)" ] || { echo "❌ OMOP_ADMIN_ENV_FILE=<file with OMOP_POSTGRES_USER= and OMOP_POSTGRES_PASSWORD= of the database's admin> is required."; exit 1; }
	@trap 'docker volume rm -f $(OMOP_PREPARE_VOLUME) >/dev/null' EXIT; set -e; \
	docker run $(OMOP_PREPARE_OPTIONS) -e DATA_ACCESS_POSTGRES_PASSWORD $(OMOP_DB_IMAGE) /flip/omop/prepare_database.sh; \
	COPYFILE_DISABLE=1 tar -cf - seed_trust.sh .data_manifest.json omop-db/pyproject.toml omop-db/README.md omop-db/src \
	  | docker run --rm -i -v $(OMOP_PREPARE_VOLUME):/work $(OMOP_DB_IMAGE) tar -xf - --no-same-owner -C /work; \
	docker run $(OMOP_PREPARE_OPTIONS) $(if $(filter verify-%,$(OMOP_SSLMODE)),-e PGSSLROOTCERT=/work/ca-bundle.pem) -e TOOLS_SPEC="omop-db-tools @ /work/omop-db" -e SEEDER=none \
	  -e TRUST_DATA_MANIFEST=/work/.data_manifest.json -e TRUST_DATA_VERSION=$(shell tr -d ' \n\r\t' < .data_version) \
	  -e PROJECTS="$(PROJECTS)" -e SOURCE_TRUST=$(SOURCE_TRUST) -e NUM_TRUSTS=$(NUM_TRUSTS) -e RESEED=$(or $(RESEED),false) -e FORCE_DICOM_VOCAB=$(FORCE_DICOM_VOCAB) \
	  $(SEED_IMAGE) bash /work/seed_trust.sh
	@echo "✅ The test OMOP for $(KIT) is ready. Next, start the trust; remove $(OMOP_ADMIN_ENV_FILE) if nothing else needs it."

# Whether data-access-api can read that database, with the driver's own message when it cannot. Run by the bring-up
# verbs, so a database nobody prepared stops them with its name rather than answering every cohort query with an error.
check-omop:
	$(require_kit)
	@docker exec "$(call trust_container,data-access-api)" python -m data_access_api.scripts.check_omop

wait-pacs:
	$(require_kit)
	@echo "⏳ Waiting for Orthanc ($(KIT)) on 127.0.0.1:$(PACS_LOOPBACK_PORT)..."
	@for i in $$(seq 1 60); do \
	  curl -fs -u "$(ORTHANC_USERNAME):$(ORTHANC_PASSWORD)" "http://127.0.0.1:$(PACS_LOOPBACK_PORT)/system" >/dev/null 2>&1 && exit 0; \
	  sleep 2; \
	done; echo "❌ Orthanc ($(KIT)) not ready after 120s — docker logs $(call trust_container,orthanc)"; exit 1

# Load the sample data into each store that is still empty: OMOP with no image_occurrence row
# (persons alone may be Synthea's, which load-synthea-ehr adds), Orthanc with no study. A store
# that holds anything is left alone, so a later `up` fetches and uploads nothing — asked of the
# stores themselves, with no record kept beside them (FLIP#2111). Neither a trust/.data_version
# bump nor a changed PROJECTS reaches a seeded trust from here: re-seed it explicitly with
# `make -C trust seed KIT=<CODE> PROJECTS="…" CLEAR=1` (the release checklist says so whenever
# the pin moved). A seed that failed part-way leaves a store that is not empty: re-run the seed.
# The node self-test (deploy/scripts/selftest_node.sh) makes the same two probes.
# Run by up-trust; safe to call on its own:
#   make -C trust ensure-seeded KIT=GSTT PROJECTS="cxr_project prostate_project"
# A real trust, whose OMOP and PACS hold its own data, sets TRUST_DATA_SEED=false in its kit:
# nothing is then asked, fetched or loaded. Any value but true or false is refused rather than
# read as true, which would seed a real trust.
ensure-seeded: $(if $(filter true,$(TRUST_DATA_SEED_EFFECTIVE)),$(if $(LOCAL_OMOP),wait-omop-db) wait-pacs)
	$(require_kit)
	$(require_trust_data_seed)
ifeq ($(TRUST_DATA_SEED_EFFECTIVE),false)
	@echo "⏭️  Sample data is off for $(KIT) (TRUST_DATA_SEED=false): nothing loaded into OMOP or the PACS."
else
	@if [ -z "$(LOCAL_OMOP)" ]; then \
	  echo "⏭️  OMOP ($(KIT)) is in $(OMOP_PLACE): no sample rows are loaded here, only the PACS is looked at."; \
	elif docker exec $(call trust_container,omop-db) psql -U '$(OMOP_POSTGRES_USER)' -d '$(OMOP_POSTGRES_DB)' \
	    -tAc 'SELECT 1 FROM omop.image_occurrence LIMIT 1' 2>/dev/null | grep -qx 1; then \
	  echo "✅ OMOP ($(KIT)) already holds data, left as it is (re-seed: make -C trust seed-omop KIT=$(KIT))"; \
	else \
	  $(MAKE) seed-omop KIT=$(KIT) HUB=$(HUB) PROJECTS="$(PROJECTS)" SOURCE_TRUST=$(SOURCE_TRUST) SOURCE_TRUST_IS_DEFAULT=$(SOURCE_TRUST_IS_DEFAULT) || exit 1; \
	fi; \
	if curl -fs --max-time 30 -u "$(ORTHANC_USERNAME):$(ORTHANC_PASSWORD)" "http://127.0.0.1:$(PACS_LOOPBACK_PORT)/statistics" 2>/dev/null \
	    | grep -Eq '"CountStudies"[[:space:]]*:[[:space:]]*[1-9]'; then \
	  echo "✅ PACS ($(KIT)) already holds studies, left as they are (re-seed: make -C trust seed-orthanc KIT=$(KIT) CLEAR=1)"; \
	else \
	  $(MAKE) seed-orthanc KIT=$(KIT) HUB=$(HUB) PROJECTS="$(PROJECTS)" SOURCE_TRUST=$(SOURCE_TRUST) SOURCE_TRUST_IS_DEFAULT=$(SOURCE_TRUST_IS_DEFAULT) || exit 1; \
	fi
endif

# Load the synthetic Synthea EHR cohort into a running trust omop-db — the populate step for
# the EHR risk-prediction tutorial (fl-tutorials/.../ehr_risk_prediction; the shipped mock OMOP has
# no condition rows). On any trust, from its kit: the kit's OMOP port and credentials, and its
# SOURCE_TRUST (the slot, wrapped round the NUM_TRUSTS halves, unless given) as the Synthea half.
# Slots 1 and 3 then load the same people, so a pilot names both: TRUST_INDEX=<i> NUM_TRUSTS=<n>.
# Refused where the kit turns the sample data off, as the seed verbs are (FLIP#2107):
#   make -C trust load-synthea-ehr KIT=GSTT            # the dev stack (and KIT=KCH)
#   make -C trust load-synthea-ehr KIT=BDMS HUB=prod
# Without KIT it takes TRUST_INDEX= and OMOP_DB_PORT= for an omop-db that has no kit.
load-synthea-ehr:
	$(if $(KIT),$(require_local_omop))
	$(if $(KIT),$(refuse_seed_when_off))
	$(if $(and $(KIT),$(if $(TRUST_INDEX),,1)),$(note_shared_partition))
	$(OMOP_DB_CMD) load-synthea-ehr TRUST_INDEX=$(or $(TRUST_INDEX),$(SOURCE_TRUST),1) OMOP_DB_PORT=$(OMOP_DB_PORT) NUM_TRUSTS=$(NUM_TRUSTS) \
	  $(if $(KIT),OMOP_POSTGRES_USER=$(OMOP_POSTGRES_USER) OMOP_POSTGRES_PASSWORD='$(OMOP_POSTGRES_PASSWORD)' \
	  OMOP_POSTGRES_DB=$(OMOP_POSTGRES_DB))

# Load a licence holder's converted ADNI biomarker cohort into a running trust omop-db — the populate
# step for the biomarker causal-discovery tutorial on a LOCAL dev stack (nothing ADNI-derived may be
# published). ADNI_COHORT defaults to fl-tutorials/data/ad_biomarkers/dataframe.csv, what
# `make -C fl-tutorials convert-adni-cohort` writes. Run once per trust:
#   make -C trust load-adni-cohort TRUST_INDEX=1 OMOP_DB_PORT=5434   # GSTT
#   make -C trust load-adni-cohort TRUST_INDEX=2 OMOP_DB_PORT=5436   # KCH
# A relative ADNI_COHORT is read from trust/ (make -C changes directory first); the loader names
# the absolute path when it is missing.
load-adni-cohort:
	$(OMOP_DB_CMD) load-adni-cohort TRUST_INDEX=$(TRUST_INDEX) OMOP_DB_PORT=$(OMOP_DB_PORT) \
		$(if $(ADNI_COHORT),ADNI_COHORT="$(abspath $(ADNI_COHORT))")

# Seed a running trust with the listed projects (FLIP#1100) — OMOP rows into its
# omop-db, keyed by `source_trust`, the same column the per-project DICOM sets
# are keyed on. Everything the sub-make needs comes from the kit: the slot
# number, the published port, the credentials.
# Idempotent and scoped to the listed projects (Synthea rows and other projects
# untouched); the DICOM vocabulary is loaded first when absent, so the rows'
# imaging concepts resolve whether or not the licensed core vocabulary
# (`load-omop-vocab`, a separate credentialed step) has been loaded yet.
# Persists in the bind-mounted volume; after a .data_version bump, re-run it
# (with seed-orthanc CLEAR=1, or `seed` for both) to move the trust to the new data.
# The default is every project whose OMOP tables AND DICOM set are both published, because
# ensure-seeded loads both halves from the pinned tag and a project missing either one fails
# the bring-up. Since FLIP#1221 that is cxr_project alone: spleen and brain_mri publish their
# tables but regenerate their DICOMs locally (MSD is open data), so they are seeded from the
# local tree with `make -C fl-tutorials seed-spleen|seed-brain-mri KIT=<CODE>` after
# `convert-<dataset>-to-dicom`, not from here.
#   make -C trust seed-omop KIT=GSTT PROJECTS="spleen_project cxr_project"
PROJECTS ?= cxr_project
# Which OMOP partition this trust gets. The FL kit slot is the default and is
# right for the shipped GSTT/KCH roster, but the two are different axes: slots
# are claimed from a pool in registration order, so a re-registered or third
# trust can hold slot 2 with partition 1. Seeded the wrong way round the result
# is silently self-consistent — the rows and the studies still agree with each
# other, they just belong to another institution — so the assumption gets a name
# and an override rather than living inside `TRUST_INDEX=$(TRUST_NUM)`.
#   make -C trust seed KIT=GSTT SOURCE_TRUST=2
# The dataset has NUM_TRUSTS partitions (the loaders' own name for it, passed on to them) and the
# slot pool is larger, so the default wraps round them: slots 1 and 2 keep partitions 1 and 2,
# slot 3 gets 1, slot 4 gets 2 (FLIP#2234). Trusts a whole number of rounds apart then hold the
# same patients; name SOURCE_TRUST to choose. prostate_project has three: a third trust takes
# RUMC with SOURCE_TRUST=3 NUM_TRUSTS=3.
NUM_TRUSTS ?= 2
# 1 when nobody named the partition (command line, kit file or environment). ensure-seeded hands
# it to its sub-makes, where SOURCE_TRUST always arrives on the command line.
ifeq ($(origin SOURCE_TRUST_IS_DEFAULT),undefined)
SOURCE_TRUST_IS_DEFAULT := $(if $(filter undefined,$(origin SOURCE_TRUST)),1)
endif
SOURCE_TRUST_DEFAULT := $(shell n='$(TRUST_NUM)'; if [ "$$n" -gt 0 ] 2>/dev/null; then \
	echo $$(( (n - 1) % $(NUM_TRUSTS) + 1 )); else echo "$$n"; fi)
SOURCE_TRUST ?= $(SOURCE_TRUST_DEFAULT)
# A slot past the partitions that took the default says which one, on every seed verb: a trust
# first seeded with another partition would otherwise change partition with no word.
define note_shared_partition
	@case "$(SOURCE_TRUST_IS_DEFAULT):$(TRUST_NUM)" in 1:|1:*[!0-9]*) ;; 1:*) if [ "$(TRUST_NUM)" -gt "$(NUM_TRUSTS)" ]; then \
	    echo "ℹ️  $(KIT) is on FL slot $(TRUST_NUM) and the sample data has $(NUM_TRUSTS) partitions: using partition $(SOURCE_TRUST) by default, which another trust may hold too. If this trust was seeded with another, pass SOURCE_TRUST=<n> again or set it in the kit file."; \
	fi;; esac
endef
# CANONICAL_DIR=<dir> loads a project's tables from a local canonical tree
# (<dir>/<project>/<table>.csv) instead of the published tag — how a project is
# proven on a running trust BEFORE its data version is tagged (FLIP#1221):
#   make -C trust seed-omop KIT=GSTT PROJECTS=brain_mri_project CANONICAL_DIR=/abs/path/canonical
# CLEAN=all wipes every project's rows first (default: only the listed projects',
# by their own person_ids) — the one-time move off a re-cut project whose ids all
# changed, e.g. spleen at the FLIP#1221 cut:
#   make -C trust seed-omop KIT=GSTT PROJECTS="cxr_project spleen_project" CLEAN=all CANONICAL_DIR=…
seed-omop:
	$(require_local_omop)
	$(refuse_seed_when_off)
	$(note_shared_partition)
	$(OMOP_DB_CMD) seed-omop TRUST_INDEX=$(TRUST_NUM) SOURCE_TRUST=$(SOURCE_TRUST) NUM_TRUSTS=$(NUM_TRUSTS) \
	  OMOP_DB_PORT=$(OMOP_DB_PORT) \
	  OMOP_POSTGRES_USER=$(OMOP_POSTGRES_USER) OMOP_POSTGRES_PASSWORD='$(OMOP_POSTGRES_PASSWORD)' \
	  OMOP_POSTGRES_DB=$(OMOP_POSTGRES_DB) PROJECTS="$(PROJECTS)" \
	  $(if $(CANONICAL_DIR),CANONICAL_DIR=$(CANONICAL_DIR)) $(if $(CLEAN),CLEAN=$(CLEAN))

# The PACS half: this trust's slice of each project's DICOMs into its running
# Orthanc, selected by the same source_trust column, so OMOP and PACS agree by
# construction. CLEAR=1 removes these projects' existing studies first (Orthanc
# never overwrites an AlreadyStored instance); DRY_RUN=1 resolves and counts.
# A project whose DICOMs are not on the dataset is seeded from a local tree with
# DICOM_SOURCE=<dir> TABLES_DIR=<canonical dir>, both or neither (FLIP#1221).
#   make -C trust seed-orthanc KIT=GSTT PROJECTS="cxr_project prostate_project"
#   make -C trust seed-orthanc KIT=GSTT PROJECTS=brain_mri_project DICOM_SOURCE=/abs/dicom TABLES_DIR=/abs/canonical
seed-orthanc:
	$(refuse_seed_when_off)
	$(note_shared_partition)
	$(ORTHANC_CMD) seed-orthanc TRUST_INDEX=$(TRUST_NUM) SOURCE_TRUST=$(SOURCE_TRUST) \
	  PACS_LOOPBACK_PORT=$(PACS_LOOPBACK_PORT) \
	  ORTHANC_USERNAME=$(ORTHANC_USERNAME) ORTHANC_PASSWORD='$(ORTHANC_PASSWORD)' \
	  PROJECTS="$(PROJECTS)" \
	  $(if $(DICOM_SOURCE),DICOM_SOURCE=$(DICOM_SOURCE)) $(if $(TABLES_DIR),TABLES_DIR=$(TABLES_DIR)) \
	  $(if $(CLEAR),CLEAR=$(CLEAR)) $(if $(IS_DRY_RUN),DRY_RUN=1)

# Both halves for one trust, then for the shipped dev roster — unconditionally, unlike
# ensure-seeded (use these to add projects to a running trust, or to re-seed one after a
# .data_version bump, with CLEAR=1 so Orthanc replaces the studies it already holds).
#   make -C trust seed KIT=GSTT PROJECTS="cxr_project prostate_project"
#   make -C trust seed-trusts PROJECTS="cxr_project prostate_project"
seed: seed-omop seed-orthanc

seed-trusts:
	$(MAKE) seed KIT=GSTT PROJECTS="$(PROJECTS)"
	$(MAKE) seed KIT=KCH PROJECTS="$(PROJECTS)"

# Unseed: take the listed projects OUT of a running trust — OMOP rows by the
# person ids and PACS studies by the accessions the tables at
# HF_TRUST_DATA_REVISION (or CANONICAL_DIR= / TABLES_DIR=) name — loading
# nothing. The move off a re-cut project whose ids all changed (spleen at the
# FLIP#1221 cut), leaving every other project in place:
#   make -C trust unseed KIT=GSTT PROJECTS=spleen_project HF_TRUST_DATA_REVISION=20260911
#   make -C fl-tutorials seed-spleen KIT=GSTT
# The OMOP half has no dry run (import_tables --remove-only deletes), so DRY_RUN is refused here
# rather than ignored. `unseed DRY_RUN=1` counts the PACS half in unseed-orthanc and skips this one.
unseed-omop:
	$(require_local_omop)
	$(refuse_seed_when_off)
	@[ -z "$(IS_DRY_RUN)" ] || { echo "❌ unseed-omop has no dry run: it deletes the rows."; \
	  echo "   unseed-orthanc DRY_RUN=1 counts the PACS half;"; \
	  echo "   run unseed-omop without DRY_RUN to remove the rows."; exit 1; }
	$(note_shared_partition)
	$(OMOP_DB_CMD) unseed-omop TRUST_INDEX=$(TRUST_NUM) SOURCE_TRUST=$(SOURCE_TRUST) NUM_TRUSTS=$(NUM_TRUSTS) \
	  OMOP_DB_PORT=$(OMOP_DB_PORT) \
	  OMOP_POSTGRES_USER=$(OMOP_POSTGRES_USER) OMOP_POSTGRES_PASSWORD='$(OMOP_POSTGRES_PASSWORD)' \
	  OMOP_POSTGRES_DB=$(OMOP_POSTGRES_DB) PROJECTS="$(PROJECTS)" \
	  $(if $(CANONICAL_DIR),CANONICAL_DIR=$(CANONICAL_DIR))

unseed-orthanc:
	$(refuse_seed_when_off)
	$(note_shared_partition)
	$(ORTHANC_CMD) unseed-orthanc TRUST_INDEX=$(TRUST_NUM) SOURCE_TRUST=$(SOURCE_TRUST) \
	  PACS_LOOPBACK_PORT=$(PACS_LOOPBACK_PORT) \
	  ORTHANC_USERNAME=$(ORTHANC_USERNAME) ORTHANC_PASSWORD='$(ORTHANC_PASSWORD)' \
	  PROJECTS="$(PROJECTS)" \
	  $(if $(TABLES_DIR),TABLES_DIR=$(TABLES_DIR)) $(if $(IS_DRY_RUN),DRY_RUN=1)

# The OMOP half runs after the PACS half, never beside it under make -j, and not at all on a dry run.
unseed: unseed-orthanc
ifneq ($(IS_DRY_RUN),)
	@echo "ℹ️  DRY_RUN: unseed-omop skipped (it has no dry run: it deletes the rows)"
else
	@$(MAKE) --no-print-directory unseed-omop
endif

# Before seeding arkplus_project on a trust the pre-FLIP#2084 loader filled (AICP, BDMS): remove
# those rows, which carry other person ids, or every Ark+ study is in OMOP twice. PACS needs
# nothing: the published DICOMs are the same instances. DRY_RUN=1 first; it only counts.
#   make -C trust remove-stray-studies KIT=BDMS PROJECTS=arkplus_project DRY_RUN=1
remove-stray-studies:
	$(require_local_omop)
	$(refuse_seed_when_off)
	$(note_shared_partition)
	$(OMOP_DB_CMD) remove-stray-studies TRUST_INDEX=$(TRUST_NUM) SOURCE_TRUST=$(SOURCE_TRUST) NUM_TRUSTS=$(NUM_TRUSTS) \
	  OMOP_DB_PORT=$(OMOP_DB_PORT) \
	  OMOP_POSTGRES_USER=$(OMOP_POSTGRES_USER) OMOP_POSTGRES_PASSWORD='$(OMOP_POSTGRES_PASSWORD)' \
	  OMOP_POSTGRES_DB=$(OMOP_POSTGRES_DB) PROJECTS="$(PROJECTS)" \
	  $(if $(CANONICAL_DIR),CANONICAL_DIR=$(CANONICAL_DIR)) $(if $(IS_DRY_RUN),DRY_RUN=1)

# Publish a new data version to londonaicentre/trust-data (FLIP#1100): ONE commit on
# main that replaces exactly the artefacts passed, then ONE tag = VERSION. The
# dataset holds one copy of everything at unversioned paths — the version is the
# tag, which trust/.data_version pins (bump it afterwards). The artefacts are the
# canonical per-project tables and DICOM sets only: the volume snapshots the
# script used to take (--pgdata / --orthanc) are retired (FLIP#1187). Needs
# `hf auth login` with write access. DRY_RUN=1 lists the operations and stops;
# ALLOW_ANY_TAG=1 lets VERSION be something other than a YYYYMMDD date.
#   make publish-trust-data VERSION=20261001 \
#     OMOP_CSV=omop-db/data/canonical DICOM=orthanc/dist/dicom/prostate_project.tar.gz
publish-trust-data:
	@[ -n "$(VERSION)" ] || (echo "❌ VERSION=<new data-version tag> is required"; exit 1)
	uv run publish_trust_data.py --version $(VERSION) \
	  $(if $(OMOP_CSV),--omop-csv $(OMOP_CSV)) $(if $(DICOM),--dicom $(DICOM)) \
	  $(if $(CARD),--card $(CARD)) $(if $(DELETE),--delete $(DELETE)) \
	  $(if $(filter 1,$(DRY_RUN)),--dry-run) $(if $(filter 1,$(ALLOW_ANY_TAG)),--allow-any-tag)

# Unit tests + lint for the trust-level data tooling: publish_trust_data.py, seed_trust.sh
# (the one seeding procedure the Kubernetes hook and the EC2 play both execute, so it runs
# where no service suite would see it — shellcheck is the only automated signal it has). The
# seeders' own suites are `make -C orthanc test` and `make -C omop-db local_test`.
test-trust-data-tools:
	uv run --no-project --with pytest --with 'huggingface_hub>=1.6' pytest tests -q
	uvx ruff@0.14.7 check publish_trust_data.py tests && uvx ruff@0.14.7 format --check publish_trust_data.py tests
	uvx --from shellcheck-py==0.11.0.1 shellcheck seed_trust.sh

tests:
	cd data-access-api && make test && \
	cd ../imaging-api && make test && \
	cd ../trust-api && make test

# Hub-shared network names all follow `$(INSTANCE_PREFIX)deploy_<name>`, where `deploy_` names
# the hub compose project that owns them — the same string compose would generate itself if it
# still created them, rather than looked them up `external:` (FLIP#957).
create-networks-core:
	@echo "🔧 Ensuring external Docker networks exist..."
	$(call ensure_bridge_network,$(INSTANCE_PREFIX)deploy_central-hub-trust-apis-network)
	$(call ensure_bridge_network,$(INSTANCE_PREFIX)deploy_fl-net-1)
	$(call ensure_bridge_network,$(INSTANCE_PREFIX)deploy_fl-net-2)

# The dev trusts' networks: bridges, shared by each trust's services and its XNAT (FLIP#2356).
# Prefixed like every other per-instance network — a trust number alone does not isolate them,
# since a second hub hands out slot 1 again. The loaded kit's TRUST_NETWORK_SUBNET applies to its
# own slot's network only.
create-networks-trust-%:
	$(call ensure_trust_network,$(call slot_trust_network,$*),$(if $(filter $*,$(TRUST_NUM)),$(TRUST_NETWORK_SUBNET)))

# A deployed host runs one trust, on its own fixed-name network (create-trust-network), so it gets
# no development trust networks.
create-networks: create-networks-core $(if $(IS_DEPLOYED),,create-networks-trust-1 create-networks-trust-2)

# The loaded kit's own network, whatever slot the hub assigned. create-networks makes
# only the two dev trusts' (1 and 2); a trust on Trust_3 or above (an on-prem or Azure node,
# FLIP#1390) otherwise created every container and then failed "network
# deploy_trust-network-3 not found".
create-trust-network:
	@[ -n "$(TRUST_NUM)" ] || { echo "❌ KIT=<CODE> with FL_KIT_SLOT_NUMBER set is required"; exit 1; }
	$(call ensure_trust_network,$(TRUST_NETWORK),$(TRUST_NETWORK_SUBNET))

# Every network here carries the instance prefix, so an instance owns all of them and
# removing them is unconditional. (Before the trust networks were prefixed they were
# shared across instances, and this target had to refuse to delete them — that guard
# would now leak one network per instance instead of protecting anything.)
remove-networks:
	@echo "🗑️  Removing all trust networks..."
	@docker network rm $(INSTANCE_PREFIX)deploy_central-hub-trust-apis-network $(INSTANCE_PREFIX)deploy_fl-net-1 $(INSTANCE_PREFIX)deploy_fl-net-2 2>/dev/null || true
	@docker network rm $(call slot_trust_network,1) $(call slot_trust_network,2) $(if $(TRUST_NUM),$(TRUST_NETWORK)) 2>/dev/null || true
	@echo "✅ Trust networks removed!"

# With a KIT on slot 3 or above, or on a deployed host, its own network comes back too (create-trust-network).
recreate-networks: remove-networks create-networks $(if $(or $(IS_DEPLOYED),$(filter-out 1 2,$(TRUST_NUM))),create-trust-network)
	@echo "✅ All trust networks recreated!"

# Trust-side integration tests (issue #369, B3). Each delegated target brings up
# the shared trust/deploy/compose/compose.test.yml stack via Testcontainers — run them serially
# so the per-suite session fixtures don't fight over Docker resources.
integration_test:
	$(MAKE) -C data-access-api integration_test
	$(MAKE) -C trust-api integration_test
