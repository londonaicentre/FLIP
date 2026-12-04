# Copyright (c) 2026 Flower Labs GmbH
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

.PHONY: local_lint local_mypy local_test

test_coverage_html_command = uv run --locked pytest --tb=short --disable-warnings --cov=fl_api/ --cov-report=html --cov-report=term-missing
lint_command = uv run --locked ruff check . --fix
mypy_command = uv run --locked mypy . --ignore-missing-imports

local_lint: ## Ruff, on this host
	$(lint_command)
local_mypy: ## Mypy, on this host
	$(mypy_command)
local_test: ## Ruff, mypy, then pytest with an HTML coverage report
	$(lint_command) && $(mypy_command) && $(test_coverage_html_command)

help: ## List this Makefile's described targets
	@grep -hE '^[a-zA-Z0-9_-]+:.*## ' $(firstword $(MAKEFILE_LIST)) | \
		awk 'BEGIN {FS = ":.*## "}; {printf "  make %-32s %s\n", $$1, $$2}'
