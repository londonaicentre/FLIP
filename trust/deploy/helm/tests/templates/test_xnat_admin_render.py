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

"""XNAT's administrator and credentials on the rendered chart (FLIP#1569).

xnat-init configures XNAT as FLIP's own administrator, ``xnat.web.adminUser``, and disables XNAT's
built-in ``admin``; a new database's ``admin`` is seeded by xnat-web from ``xnat-admin-password``. The
pods that read the XNAT credentials once, at start, roll when one changes.
"""

import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

CHART_DIR = Path(__file__).resolve().parents[2]

pytestmark = pytest.mark.skipif(shutil.which("helm") is None, reason="helm is not installed")


def _helm_template(*sets: str, show: str | None = None) -> subprocess.CompletedProcess[str]:
    args = ["--set", "flClient.kitHostPath=/opt/flip/fl-kit"]
    if show:
        args += ["--show-only", f"templates/{show}"]
    for item in sets:
        args += ["--set", item]
    return subprocess.run(
        ["helm", "template", "trust-release", str(CHART_DIR), *args], capture_output=True, text=True, timeout=120
    )


def _render(template: str, *sets: str) -> list[dict]:
    rendered = _helm_template(*sets, show=template)
    assert rendered.returncode == 0, rendered.stderr
    return [doc for doc in yaml.safe_load_all(rendered.stdout) if doc]


def _workload(template: str, kind: str, *sets: str) -> dict:
    (doc,) = [d for d in _render(template, *sets) if d["kind"] == kind]
    return doc


def _container(template: str, kind: str, field: str, name: str) -> dict:
    return next(c for c in _workload(template, kind)["spec"]["template"]["spec"][field] if c["name"] == name)


CONTAINERS = {
    "xnat-init": ("xnat-init-job.yaml", "Job", "initContainers", "configure-xnat-web"),
    "xnat-web": ("xnat-web.yaml", "Deployment", "containers", "tomcat"),
}


@pytest.mark.parametrize("where", CONTAINERS)
def test_the_admin_password_is_the_one_xnat_credential_from_the_secret(where: str) -> None:
    env = {e["name"]: e for e in _container(*CONTAINERS[where]).get("env", [])}

    ref = env["XNAT_ADMIN_PASSWORD"]["valueFrom"]["secretKeyRef"]
    assert (ref["key"], ref.get("optional", False)) == ("xnat-admin-password", False)
    assert "XNAT_ADMIN_INITIAL_PASSWORD" not in env


def test_flips_administrator_is_not_the_builtin_admin() -> None:
    (config,) = [d for d in _render("xnat-web.yaml") if d["kind"] == "ConfigMap"]
    assert config["data"]["XNAT_ADMIN_USER"] == "flipAdmin"

    refused = _helm_template("xnat.web.adminUser=admin", show="xnat-web.yaml")
    assert refused.returncode != 0
    assert "xnat.web.adminUser is admin" in refused.stderr


ROLLED = [("imaging-api.yaml", "Deployment"), ("xnat-web.yaml", "Deployment")]


def _checksum(template: str, kind: str, *sets: str) -> str:
    return _workload(template, kind, *sets)["spec"]["template"]["metadata"]["annotations"]["checksum/xnat-credentials"]


@pytest.mark.parametrize(("template", "kind"), ROLLED)
@pytest.mark.parametrize("key", ["xnat-admin-password", "xnat-service-user", "xnat-service-password"])
def test_a_changed_xnat_credential_rolls_the_pods_that_read_it(template: str, kind: str, key: str) -> None:
    """xnat-init sets the service password from the Secret; a pod on the old one would 401 until restarted."""
    one = _checksum(template, kind, "secrets.create=true", f"secrets.data.{key}=one")
    assert one != _checksum(template, kind, "secrets.create=true", f"secrets.data.{key}=two")


@pytest.mark.parametrize(("template", "kind"), ROLLED)
def test_an_unrelated_secret_change_does_not_roll_xnat(template: str, kind: str) -> None:
    one = _checksum(template, kind, "secrets.create=true", "secrets.data.grafana-admin-password=one")
    assert one == _checksum(template, kind, "secrets.create=true", "secrets.data.grafana-admin-password=two")


@pytest.mark.parametrize(("template", "kind"), ROLLED)
def test_a_secret_outside_the_release_rolls_on_the_hash_the_deploy_passes(template: str, kind: str) -> None:
    """AUTO_UPGRADE: the agent may not read the Secret, so the deploy hashes values-secrets.yaml itself."""
    assert _checksum(template, kind, "secrets.xnatCredentialsChecksum=abc123") == "abc123"
