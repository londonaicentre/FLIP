#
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
"""Staging's auto-upgrade target follows the staging candidates; production never does (FLIP#2173)."""

import importlib.util
import os
import re
import subprocess
from pathlib import Path

AWS_DIR = Path(__file__).resolve().parents[1]
SCRIPT = AWS_DIR / "scripts" / "compose-ci-env.sh"

_spec = importlib.util.spec_from_file_location(
    "latest_staging_candidate", AWS_DIR / "scripts" / "latest_staging_candidate.py"
)
candidate = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(candidate)


def test_the_newest_candidate_wins_numerically():
    tags = ["0.16.1", "0.16.2", "0.16.3-dev.99", "0.16.3-dev.1240", "0.16.3-dev.300", "0.16.3-rc.1"]
    assert candidate.newest(tags) == "v0.16.3-dev.1240"
    assert candidate.newest(["0.16.3-dev.1240", "0.17.1-dev.5"]) == "v0.17.1-dev.5"


def test_no_candidate_is_no_target():
    assert candidate.newest(["0.16.1", "0.16.2"]) is None
    assert candidate.newest([]) is None


def test_production_refuses_latest_candidate(tmp_path):
    env = {k: v for k, v in os.environ.items() if k not in {"GITHUB_ACTIONS", "EXPECTED_ENV_CLASS", "PROD"}}
    env.update(HUB="prod", AUTO_UPGRADE_TARGET_RELEASE="latest-candidate")
    result = subprocess.run([str(SCRIPT), str(tmp_path / "env")], env=env, text=True, capture_output=True)
    assert result.returncode != 0
    assert "staging only" in result.stderr


def test_terraform_allows_a_candidate_on_staging_only():
    """The variable's own validation is the plan-time lock; keep its two patterns in step with the hub's."""
    block = re.search(r'variable "AUTO_UPGRADE_TARGET_RELEASE" \{.*?\n\}', (AWS_DIR / "variables.tf").read_text(), re.S)
    assert block, "AUTO_UPGRADE_TARGET_RELEASE variable not found"
    condition = block.group(0)
    assert 'var.environment == "stag" && can(regex("^v[0-9]+\\\\.[0-9]+\\\\.[0-9]+-dev\\\\.[0-9]+$"' in condition
