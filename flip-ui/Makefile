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

# Repo-root-relative FILENAME, never a path — the root Makefile exports it that way and each
# sub-Makefile prepends its own `../`. Baking `../` in here instead would silently lose the file
# whenever the value is overridden (`make up MAIN_ENV_FILE=.env.b.development` for a second
# stack), because the include below is guarded by a wildcard and just skips a missing file.
READS_HUB_ENV_FILE := yes
include ../deploy/env_mode.mk
MAIN_ENV_FILE ?= $(ENV_FILE_NAME)

$(info Using MAIN_ENV_FILE: $(MAIN_ENV_FILE))

# replace environment variables by the values from the .env files
ifneq ("$(wildcard ../$(MAIN_ENV_FILE))","")
include ../$(MAIN_ENV_FILE)
export $(shell sed -n 's/^[[:space:]]*\([A-Za-z_][A-Za-z0-9_]*\)=.*/\1/p' ../$(MAIN_ENV_FILE))
endif

include ../deploy/instance.mk

# -p is explicit rather than inherited: compose would otherwise derive the project from the
# directory of the first -f file (always deploy/), pinning every instance to `deploy` and, on
# a second stack, running these one-shots against the default stack's project (FLIP#957).
docker_command = docker compose -p $(COMPOSE_PROJECT) --project-directory ../deploy -f ../deploy/compose/compose.development.yml

# The container runs as root on a bind mount of this directory, so what it writes here is made first, as you:
# the node_modules mount point, the generated window.js and the coverage report (FLIP#2493).
_ui-paths:
	@mkdir -p node_modules public/js coverage && { [ -e public/js/window.js ] || : > public/js/window.js; }

# --build: the image holds node_modules, so a changed package-lock.json must reach it before the tests run.
unit_test: _ui-paths ## The Vitest unit tests, in the flip-ui container; rewrites changed snapshots (test:unit:update)
	$(docker_command) run --build --rm --remove-orphans --name $(INSTANCE_PREFIX)flip-ui-test flip-ui npm run test:unit:update
shell: _ui-paths ## A shell in a fresh flip-ui container
	$(docker_command) run --rm --remove-orphans --name $(INSTANCE_PREFIX)flip-ui-shell flip-ui sh
npm-install: _ui-paths ## npm install inside the flip-ui container (the host's node_modules are separate)
	$(docker_command) run --rm --remove-orphans --name $(INSTANCE_PREFIX)flip-ui-npm-install flip-ui npm install

# Cypress runs on the host (matching CI), not inside the dev container — Chrome
# needs to be available locally. Requires Node >=20.19 and `npm install` to have
# been run on the host.
e2e_test: ## Cypress end-to-end tests on this host (needs .env.e2e, Node >=20.19 and Chrome)
	@test -f .env.e2e || { \
		echo "ERROR: flip-ui/.env.e2e is missing." >&2; \
		echo "It holds the variables this target exports for Vite and the window.js generator. See flip-ui/README.md → Testing → End-to-end tests for the dummy values to use locally." >&2; \
		exit 1; \
	}
	@# `pretest:start` runs scripts/generate-window-js.sh, which reads its
	@# variables from the shell env (NOT the .env file). Source the file to export them.
	set -a && . ./.env.e2e && set +a && npm run test:ci:docker

help: ## List this Makefile's described targets
	@grep -hE '^[a-zA-Z0-9_-]+:.*## ' $(firstword $(MAKEFILE_LIST)) | \
		awk 'BEGIN {FS = ":.*## "}; {printf "  make %-32s %s\n", $$1, $$2}'
