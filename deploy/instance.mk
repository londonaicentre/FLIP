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

# Single source of truth for parallel dev stacks (FLIP#957). Included from the root
# Makefile and trust/Makefile after their .env* / kit include blocks, so FLIP_INSTANCE
# is already resolved when the prefix is derived.
#
# FLIP_INSTANCE names a hub instance so a second dev stack can run alongside the default
# one. Unset (the norm) every derived name is byte-identical to what it was before this
# knob existed, so existing deployments are untouched.
#
# The compose files derive the same prefix themselves, from ${FLIP_INSTANCE} rather than
# from INSTANCE_PREFIX: they are also invoked directly, without make (`docker compose -f
# deploy/compose/compose.development.yml ...` — see CONTRIBUTING.md and the per-service
# Makefiles), where only the environment exists and a make variable would render empty —
# silently de-prefixing a secondary stack onto the default stack's networks. FLIP_INSTANCE
# is therefore the single user-facing knob and is exported here, which is what makes the
# make-side and compose-side spellings agree on every invocation path, `make -C trust`
# included.
export FLIP_INSTANCE
INSTANCE_PREFIX := $(if $(FLIP_INSTANCE),$(FLIP_INSTANCE)-,)

# COMPOSE_PROJECT matters as much as the names themselves: compose derives the project
# from the directory of the first -f file, which is always `deploy/`, so without this BOTH
# stacks would land in one project (`deploy`) regardless of which checkout they were
# launched from, and `up` on one would reconcile — and tear down — the other's containers.
# `-p deploy` is exactly the implicit value used today, so pinning it changes nothing for
# the default stack. Deliberately `:=`, not `?=`: a stray COMPOSE_PROJECT inherited from
# the environment silently repointing `-p` is the very failure this exists to prevent.
COMPOSE_PROJECT := $(INSTANCE_PREFIX)deploy

# What both network macros below say when `docker network create` fails ($(1): the network).
NETWORK_CREATE_FAILED = { echo "❌ Could not create Docker network $(1) — see the daemon error above."; echo "   \"all predefined address pools have been fully subnetted\" means this host has no room for another network:"; echo "   list them (docker network ls) and remove those of stacks that are gone (make remove-networks FLIP_INSTANCE=<name>)."; echo "   \"Pool overlaps\" means another network already holds the range asked for (a kit's TRUST_NETWORK_SUBNET)."; exit 1; }

# Idempotent create for one hub-shared bridge network, whose name carries the prefix above.
# Inspect first so an existing network is a quiet no-op; inspect again after a failed create
# so losing the race with a concurrent `create-networks` still counts as success. Docker's built-in
# address pools hold about 30 bridge networks per host, so the failure says how to make room. Called as
# $(call ensure_bridge_network,<name>) from the create-networks targets in both Makefiles.
define ensure_bridge_network
	@{ docker network inspect $(1) >/dev/null 2>&1 || docker network create --driver bridge $(1) >/dev/null || docker network inspect $(1) >/dev/null 2>&1 || $(call NETWORK_CREATE_FAILED,$(1)); }
endef

# Idempotent create for one trust's own network ($(1)), a bridge (FLIP#2356). Docker restarts the
# containers of a bridge network as soon as it starts; those of a swarm overlay, which this was
# while XNAT ran as a swarm stack, wait for the swarm, and one also attached to another network was
# not restarted at all. $(2) is the kit's TRUST_NETWORK_SUBNET, for a site whose firewall passes
# only a range it names; empty lets Docker pick one. An overlay from an older release is refused
# rather than replaced, since its containers must go first (upgrade-trust's trust-network-to-bridge).
define ensure_trust_network
	@net='$(strip $(1))'; want='$(strip $(2))'; \
	case "$$(docker network inspect -f '{{.Driver}}' "$$net" 2>/dev/null)" in \
	  bridge) have="$$(docker network inspect -f '{{range .IPAM.Config}} {{.Subnet}}{{end}}' "$$net") "; \
	    case "$$want:$$have" in :*|*" $$want "*) ;; *) \
	      echo "❌ $$net is on$$have but the kit's TRUST_NETWORK_SUBNET is $$want. Stop the trust, remove the"; \
	      echo "   network (docker network rm $$net) and start the trust again to recreate it on $$want."; exit 1 ;; \
	    esac ;; \
	  overlay) echo "❌ $$net is a swarm overlay network, from before FLIP#2356: the trust now runs on a bridge."; \
	    echo "   A deployed trust moves to it on its next upgrade: make -C trust upgrade-trust KIT=<CODE> HUB=<env>."; \
	    echo "   In development: make down, make recreate-networks, then make up."; exit 1 ;; \
	  "") docker network create --driver bridge $${want:+--subnet "$$want"} "$$net" >/dev/null \
	    || docker network inspect "$$net" >/dev/null 2>&1 \
	    || $(call NETWORK_CREATE_FAILED,$(strip $(1))) ;; \
	  *) echo "❌ $$net is not a bridge network; the trust needs one. Remove it (docker network rm $$net) and retry."; exit 1 ;; \
	esac
endef

# The names of a Compose trust on this Docker host (FLIP#2356), for trust/Makefile and
# trust/xnat/Makefile. Recursively expanded, so TRUST_NUM (the kit's FL_KIT_SLOT_NUMBER, which those
# Makefiles set after including this file) is read where the names are used:
#   TRUST_PROJECT  the trust's Compose project
#   TRUST_NETWORK  its bridge network, which its XNAT joins too
#   XNAT_STACK     its XNAT's Compose project
# A deployed host (HUB=stag|prod) runs one trust, so the names are fixed there and carry no slot the
# hub happened to assign; a second trust on the same host takes its own FLIP_INSTANCE. Development
# runs two trusts side by side and keeps the slot-numbered names.
#
# Every name is instance-scoped: Compose projects and networks are global to the daemon, and FL kit
# slots are handed out per hub, so a second hub's trusts would otherwise land in the first one's.

# The names every trust had before FLIP#2356, which a deployed trust still runs under until its
# upgrade moves it (migrate-trust-layout in trust/Makefile).
LEGACY_TRUST_PROJECT = $(INSTANCE_PREFIX)trust$(TRUST_NUM)
# The slot-numbered trust network: a development trust's, and a deployed trust's before FLIP#2356.
# $(call slot_trust_network,<N>).
slot_trust_network = $(INSTANCE_PREFIX)deploy_trust-network-$(1)
LEGACY_TRUST_NETWORK = $(call slot_trust_network,$(TRUST_NUM))
LEGACY_XNAT_STACK = $(INSTANCE_PREFIX)xnat$(TRUST_NUM)

TRUST_PROJECT = $(if $(IS_DEPLOYED),$(INSTANCE_PREFIX)flip-trust,$(LEGACY_TRUST_PROJECT))
TRUST_NETWORK = $(if $(IS_DEPLOYED),$(INSTANCE_PREFIX)flip-trust-network,$(LEGACY_TRUST_NETWORK))
XNAT_STACK = $(if $(IS_DEPLOYED),$(INSTANCE_PREFIX)flip-xnat,$(LEGACY_XNAT_STACK))
