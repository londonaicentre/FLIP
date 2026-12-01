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

"""The XNAT password rotation's Secret keys, asserted on the render (FLIP#1569).

Two properties only a render shows:

- ``xnat-admin-previous-password`` is *optional*. It exists only while a rotation is pending, and a
  `secretKeyRef` without ``optional: true`` leaves xnat-web and the xnat-init Job in
  ``CreateContainerConfigError`` on every trust that has no rotation pending — which is nearly all of
  them, on every upgrade.
- the xnat-init Job's ``backoffLimit`` is bounded only while a previous password is set, because a
  run that has one spends three failed logins and Kubernetes' default of 6 retries would allow 21 per
  deploy against XNAT's ~20-login lockout (FLIP#1384).

These need helm, so they live under ``tests/templates/`` with the other rendered checks.
"""

import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

CHART_DIR = Path(__file__).resolve().parents[2]
KIT_HOST_PATH = "/opt/flip/fl-kit"
PREVIOUS = "xnat-admin-previous-password"
PREVIOUS_VALUE = "rotating-pass"  # pragma: allowlist secret

pytestmark = pytest.mark.skipif(shutil.which("helm") is None, reason="helm is not installed")


def _docs(*extra: str) -> list[dict]:
    result = subprocess.run(
        ["helm", "template", "trust-release", str(CHART_DIR), "--set", f"flClient.kitHostPath={KIT_HOST_PATH}", *extra],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, f"helm template failed: {result.stderr}"
    return [d for d in yaml.safe_load_all(result.stdout) if d]


def _rotating(*extra: str) -> list[dict]:
    return _docs("--set", f"secrets.data.{PREVIOUS}={PREVIOUS_VALUE}", *extra)


def _one(docs: list[dict], kind: str, name_suffix: str) -> dict:
    matches = [d for d in docs if d["kind"] == kind and d["metadata"]["name"].endswith(name_suffix)]
    names = [m["metadata"]["name"] for m in matches]
    assert len(matches) == 1, f"expected one {kind} named *{name_suffix}, found {names}"
    return matches[0]


def _containers(document: dict) -> list[dict]:
    spec = document["spec"]["template"]["spec"]
    return [*(spec.get("initContainers") or []), *(spec.get("containers") or [])]


def _refs(document: dict) -> dict[str, dict]:
    """Every `secretKeyRef` in the document, by Secret key."""
    refs: dict[str, dict] = {}
    for container in _containers(document):
        for entry in container.get("env", []):
            ref = (entry.get("valueFrom") or {}).get("secretKeyRef")
            if ref:
                refs[ref["key"]] = ref
    return refs


@pytest.mark.parametrize("suffix", ["-xnat-web", "-xnat-init"], ids=["xnat-web", "xnat-init-job"])
def test_the_previous_admin_password_is_an_optional_secret_key(suffix):
    """A trust with no rotation pending has no such key, and a required ref would wedge its pods."""
    document = _one(_docs(), "Deployment" if suffix == "-xnat-web" else "Job", suffix)

    ref = _refs(document)[PREVIOUS]
    assert ref.get("optional") is True


def test_the_init_job_bounds_its_retries_while_a_previous_password_is_set():
    """3 failed logins per run, so 4 retries (5 runs, 15 logins) stays inside the lockout budget."""
    job = _one(_rotating(), "Job", "-xnat-init")

    assert job["spec"]["backoffLimit"] == 4


def test_the_init_job_keeps_its_default_retries_without_a_rotation():
    """No previous password means one login per run, so there is nothing to bound."""
    job = _one(_docs(), "Job", "-xnat-init")

    assert "backoffLimit" not in job["spec"]
