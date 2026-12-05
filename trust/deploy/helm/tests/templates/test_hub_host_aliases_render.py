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

"""``trustApi.hostAliases`` reaches both pods that call the hub's API (FLIP#2216).

A trust on a site-to-site VPN pins the hub's name to the tunnel's address. trust-api and the upgrade
agent share ``CENTRAL_HUB_API_URL``, so an alias on one alone would leave the other on the internet.

Skipped without helm.
"""

import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

CHART_DIR = Path(__file__).resolve().parents[2]
#: `autoUpgrade.enabled` needs the trust Secret outside the release (the chart refuses the combination).
SETS = (
    "flClient.kitHostPath=/opt/flip/fl-kit",
    "autoUpgrade.enabled=true",
    "secrets.create=false",
    "secrets.existingName=trust-release-flip-trust-secrets",
)
ALIAS = [{"ip": "203.0.113.10", "hostnames": ["hub.example.org"]}]
ALIAS_SETS = ("trustApi.hostAliases[0].ip=203.0.113.10", "trustApi.hostAliases[0].hostnames[0]=hub.example.org")

pytestmark = pytest.mark.skipif(shutil.which("helm") is None, reason="helm is not installed")


def _pod_specs(*sets: str) -> dict[str, dict]:
    """The pod spec of trust-api and of the upgrade agent, rendered with ``--set`` ``sets``."""
    args = ["helm", "template", "trust-release", str(CHART_DIR), "--namespace", "flip-trust"]
    for item in (*SETS, *sets):
        args += ["--set", item]
    result = subprocess.run(args, capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr
    docs = {(d["kind"], d["metadata"]["name"]): d for d in yaml.safe_load_all(result.stdout) if d}
    return {
        "trust-api": docs["Deployment", "trust-release-flip-trust-trust-api"]["spec"]["template"]["spec"],
        "upgrade-agent": docs["CronJob", "trust-release-flip-trust-upgrade-agent"]["spec"]["jobTemplate"]["spec"][
            "template"
        ]["spec"],
    }


def test_no_host_aliases_by_default():
    for name, spec in _pod_specs().items():
        assert "hostAliases" not in spec, name


def test_the_hub_alias_reaches_trust_api_and_the_upgrade_agent():
    for name, spec in _pod_specs(*ALIAS_SETS).items():
        assert spec["hostAliases"] == ALIAS, name


def test_the_hub_alias_does_not_reach_the_fl_client():
    """The FL client dials a different name; its entries are flClient.hostAliases."""
    args = ["helm", "template", "trust-release", str(CHART_DIR), "--namespace", "flip-trust"]
    for item in (*SETS, *ALIAS_SETS):
        args += ["--set", item]
    result = subprocess.run(args, capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr
    with_alias = [
        d["metadata"]["name"]
        for d in yaml.safe_load_all(result.stdout)
        if d and d["kind"] in ("Deployment", "StatefulSet") and "hostAliases" in d["spec"]["template"]["spec"]
    ]
    assert with_alias == ["trust-release-flip-trust-trust-api"]
