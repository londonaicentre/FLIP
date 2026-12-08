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

service_name = data-access-api
lint_command = uv run ruff check . --fix
# Integration tests live under ./tests/integration and bring up a Docker Compose stack
# (omop-db + data-access-api) — they don't run as part of the default unit suite.
test_coverage_html_command = uv run pytest --ignore=./tests/integration --tb=short --disable-warnings --cov=data_access_api/ --cov-report=html:htmlcov-unit --cov-report=term-missing --cov-report=xml:coverage-unit.xml
test_coverage_html_command_integration = uv run pytest ./tests/integration --tb=short --disable-warnings --cov=data_access_api/ --cov-report=html:htmlcov-integration --cov-report=term-missing --cov-report=xml:coverage-integration.xml
docker_command = docker compose --project-directory .. -f ../deploy/compose/compose_trust.development.yml
run_clean = run --rm --remove-orphans
mypy_command = uv run mypy . --ignore-missing-imports

build: ## Build this service's image
	TRUST_NETWORK_NAME="deploy_trust-network-1" \
	$(docker_command) -p trust1 build $(service_name)
up: ## Start this service in Docker Compose
#   For testing, set network to trust 1
	TRUST_NETWORK_NAME="deploy_trust-network-1" \
	$(docker_command) up $(service_name)
down: ## Stop this service's container
	$(docker_command) down --remove-orphans $(service_name)
shell: ## A shell in a fresh container of this service
	$(docker_command) $(run_clean) $(service_name) /bin/bash
lint: ## Ruff, in the service container
	$(docker_command) $(run_clean) $(service_name) $(lint_command)
mypy: ## Mypy, in the service container
	$(docker_command) $(run_clean) $(service_name) $(mypy_command)
test: ## Ruff in the service container, then mypy and the tests on this host (HTML coverage)
	BASE_IMAGES_DOWNLOAD_DIR="/tmp/images" \
	TRUST_NETWORK_NAME="deploy_trust-network-1" \
	$(docker_command) $(run_clean) $(service_name) $(lint_command) && $(mypy_command) && $(test_coverage_html_command)
local_lint: ## Ruff, on this host
	$(lint_command)
local_mypy: ## Mypy, on this host
	$(mypy_command)
local_test: ## Ruff, mypy, then the unit tests, on this host
	BASE_IMAGES_DOWNLOAD_DIR="/tmp/images" \
	$(lint_command) && $(mypy_command) && $(test_coverage_html_command)
unit_test: local_test ## make local_test
integration_test: ## Ruff, mypy, then the integration tests
	@export BASE_IMAGES_DOWNLOAD_DIR="/tmp/images"; \
	$(lint_command) && $(mypy_command) && $(test_coverage_html_command_integration)

help: ## List this Makefile's described targets
	@grep -hE '^[a-zA-Z0-9_-]+:.*## ' $(firstword $(MAKEFILE_LIST)) | \
		awk 'BEGIN {FS = ":.*## "}; {printf "  make %-32s %s\n", $$1, $$2}'
