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

"""The upgrade agent's deadline, measured against the xnat-db dump hook (FLIP#2071).

Helm counts its ``--timeout`` from the moment it creates the hook's Job, and the hook can run for
``xnat.db.migrateDump.timeoutSeconds`` plus the Job's own 300 s allowance before its two image pulls are
even counted. A tick whose deadline cannot cover that would let helm stop waiting on a dump that is still
running: the dump finishes ``ok``, the scaler leaves ``xnat-web`` at zero because the upgrade is meant to
bring it back, and the upgrade has already failed — with nobody at the cluster on the agent path. So the
chart refuses a budget that cannot cover the hook and still leave the agent its verification time.

Skipped without helm.
"""

import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

CHART_DIR = Path(__file__).resolve().parents[2]
KIT = "flClient.kitHostPath=/opt/flip/fl-kit"
#: `autoUpgrade.enabled` needs the trust Secret outside the release (the chart refuses the combination).
AUTO_UPGRADE = (
    "autoUpgrade.enabled=true",
    "secrets.create=false",
    "secrets.existingName=trust-release-flip-trust-secrets",
)

pytestmark = pytest.mark.skipif(shutil.which("helm") is None, reason="helm is not installed")


def _render(*sets: str) -> subprocess.CompletedProcess:
    args = ["helm", "template", "trust-release", str(CHART_DIR), "--namespace", "flip-trust", "--set", KIT]
    for item in (*AUTO_UPGRADE, *sets):
        args += ["--set", item]
    return subprocess.run(args, capture_output=True, text=True, timeout=120)


def _docs(*sets: str) -> list[dict]:
    result = _render(*sets)
    assert result.returncode == 0, result.stderr
    return [doc for doc in yaml.safe_load_all(result.stdout) if doc]


def test_a_budget_that_cannot_cover_the_dump_hook_is_refused():
    """migrateDump's 1800 s + 480 s of allowance, plus the agent's 1620 s, is 3900 s."""
    result = _render("autoUpgrade.activeDeadlineSeconds=3899")
    assert result.returncode != 0
    assert "cannot cover the xnat-db dump hook" in result.stderr
    assert "at least 3900" in result.stderr


def test_the_raised_budget_renders():
    assert _docs("autoUpgrade.activeDeadlineSeconds=3900")


def test_a_larger_hook_budget_raises_what_the_tick_needs():
    """An operator whose database dumps slowly raises timeoutSeconds: the tick's floor moves with it."""
    result = _render("autoUpgrade.activeDeadlineSeconds=3900", "xnat.db.migrateDump.timeoutSeconds=3600")
    assert result.returncode != 0
    assert "at least 5700" in result.stderr


def test_a_trust_without_xnat_has_no_hook_to_cover():
    assert _docs("xnat.enabled=false", "autoUpgrade.activeDeadlineSeconds=1000")


def test_the_hook_switched_off_leaves_the_budget_alone():
    assert _docs("xnat.db.migrateDump.enabled=false", "autoUpgrade.activeDeadlineSeconds=1000")


def test_the_agent_is_off_by_default_so_the_guard_never_bites_a_deploy():
    args = ["helm", "template", "trust-release", str(CHART_DIR), "--namespace", "flip-trust", "--set", KIT]
    result = subprocess.run(args, capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr
