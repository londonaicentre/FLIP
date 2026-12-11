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

# Portability helpers for the trust Makefiles: a BSD/macOS dev host (FLIP#1609) and a host
# where the operator has Docker but no root (FLIP#1723).

# The throwaway container the trust Makefiles run where the host needs something they cannot do from
# here: a chown without root, a directory on a remote docker host, the XNAT database dump. A trust host
# reaches one registry (FLIP#1721), so it is GHCR's mirror of busybox at the digest
# trust/deploy/mirror-images.manifest records, never a docker.io image (FLIP#1784).
HOST_TOOLS_IMAGE := ghcr.io/londonaicentre/mirror/library/busybox:1.36@sha256:73aaf090f3d85aa34ee199857f03fa3a95c8ede2ffd4cc2cdb5b94e566b11662

# `stat` with a GNU format: `-c` on Linux, `-f` on a BSD/macOS dev host (whose octal mode is %Lp).
ifeq ($(shell stat -c %u / 2>/dev/null),)
stat_fmt = stat -f '$(subst %a,%Lp,$(1))'
else
stat_fmt = stat -c '$(1)'
endif

# The remedy every bind-mount ownership guard prints beside `sudo chown` (FLIP#1723). Setting a
# directory's owner to a container's uid needs root, so it belongs to whoever prepares the host, once;
# a non-root bring-up only checks it.
prepare_host_dirs_hint = echo "   or have the host owner run, as root: make -C trust prepare-host-dirs KIT=$(KIT)$(if $(HUB), HUB=$(HUB))"

# Who runs each container that writes a bind mount (FLIP#1731). A kit may set FLIP_UID and
# FLIP_GID to the operator's own ids: those containers then run as them, so directories the
# operator creates with mkdir are already right and nothing needs chown. Unset, each image keeps
# its own user. Their compose services carry the same defaults (`${FLIP_UID:-1000}` …), so Make and
# compose cannot disagree about who must own a directory. FLIP_GID follows FLIP_UID when the kit
# sets only FLIP_UID (the checklist's Container uid row applies the same default), and is exported
# because compose reads it from the environment. FLIP_UID is a first-install choice: a site's data
# dirs carry the ids its install gave them, and upgrade-trust refuses a kit that changes it.
FLIP_GID := $(or $(FLIP_GID),$(FLIP_UID))
export FLIP_GID
# imaging-api, data-access-api and the FLARE client share one uid (trust-api too, but it writes no mount).
API_UID := $(or $(FLIP_UID),1000)
API_GID := $(or $(FLIP_GID),1000)
ORTHANC_UID := $(or $(FLIP_UID),999)
ORTHANC_GID := $(or $(FLIP_GID),999)
XNAT_CONTAINER_UID := $(or $(FLIP_UID),1001)
XNAT_CONTAINER_GID := $(or $(FLIP_GID),1001)

# Delete directories without root, for a development reset (FLIP#2493). Each argument is one
# quoted path. The operator deletes what they can; a tree a container's uid owns (a kit without
# FLIP_UID leaves Orthanc's storage to uid 999, mode 700; the FL servers write the jobs directory
# as their image's uid 1000) goes from a throwaway container instead.
# /, the home directory and the checkout or any directory holding it are refused, and so is a path
# any container still mounts: the caller has removed its own stack's, so such a container is another
# stack's (a second FLIP_INSTANCE in this checkout shares the kits' data directories and jobs/).
define remove_trees
	@top="$$(git rev-parse --show-toplevel 2>/dev/null || pwd -P)"; \
	for d in $(1); do \
	  [ -e "$$d" ] || [ -L "$$d" ] || continue; \
	  name="$$(basename "$$d")"; parent="$$(cd "$$(dirname "$$d")" && pwd -P)"; \
	  case "$$name" in /|.|..) echo "❌ not deleting $$d" >&2; exit 1;; esac; \
	  d="$${parent%/}/$$name"; \
	  case "$$top/" in "$$d"/*) echo "❌ not deleting $$d: the checkout is in it" >&2; exit 1;; esac; \
	  [ "$$d" != "$$HOME" ] || { echo "❌ not deleting $$d: it is your home directory" >&2; exit 1; }; \
	  ids="$$(docker ps -aq 2>/dev/null)"; \
	  user="$$([ -z "$$ids" ] || docker inspect --format '{{$$n := .Name}}{{range .Mounts}}{{$$n}} {{println .Source}}{{end}}' \
	    $$ids 2>/dev/null | while read -r n m; do case "$$m/" in ("$$d"/*) echo "$$n"; break;; esac; done)"; \
	  [ -z "$$user" ] || { echo "❌ not deleting $$d: container $$user mounts it. Another stack uses this data;" >&2; \
	    echo "   stop it first, or reset from that stack." >&2; exit 1; }; \
	  rm -rf "$$d" 2>/dev/null || \
	    docker run --rm -v "$$parent":/parent $(HOST_TOOLS_IMAGE) rm -rf "/parent/$$name" || exit 1; \
	  echo "🗑️  Deleted $$d"; \
	done
endef
