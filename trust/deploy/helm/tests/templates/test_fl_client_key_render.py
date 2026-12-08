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


"""The fl-client runs researcher code, so it must get the derived key, never the trust-internal one.

Needs helm, so the chart workflow's helm-template job runs it; the pytest job skips it.
"""

import base64
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

CHART_DIR = Path(__file__).resolve().parents[2]
INTERNAL_KEY = "abc-123_x"
# fl_client_key("abc-123_x") in imaging-api / data-access-api, pinned there too.
FL_CLIENT_KEY = "a388d819a22203daba57bef3eaa6fbd4abb10a6a720f7630a91756672adce472"  # pragma: allowlist secret

pytestmark = pytest.mark.skipif(shutil.which("helm") is None, reason="helm is not installed")


def _render(template: str, *extra: str) -> list[dict]:
    args = [
        "helm", "template", "trust-release", str(CHART_DIR),
        "--set", "flClient.kitHostPath=/opt/flip/fl-kit",
        "--set", "secrets.create=true",
        "--set", f"secrets.data.trust-internal-service-key={INTERNAL_KEY}",
        "--show-only", template, *extra,
    ]  # fmt: skip
    rendered = subprocess.run(args, capture_output=True, text=True, check=True).stdout
    return [doc for doc in yaml.safe_load_all(rendered) if doc]


def test_secret_carries_the_derived_key():
    (secret,) = _render("templates/secrets.yaml")
    assert base64.b64decode(secret["data"]["trust-fl-client-key"]).decode() == FL_CLIENT_KEY


def test_fl_client_gets_only_the_derived_key():
    (deployment,) = [d for d in _render("templates/fl-client.yaml") if d["kind"] in ("Deployment", "StatefulSet")]
    for container in deployment["spec"]["template"]["spec"]["containers"]:
        refs = [e["valueFrom"]["secretKeyRef"]["key"] for e in container.get("env", []) if "valueFrom" in e]
        assert "trust-internal-service-key" not in refs, container["name"]
        if container["name"] == "fl-client":
            env = {e["name"]: e for e in container["env"]}
            assert env["TRUST_INTERNAL_SERVICE_KEY"]["valueFrom"]["secretKeyRef"]["key"] == "trust-fl-client-key"


def test_under_job_pods_the_parent_and_the_job_pods_get_the_derived_key():
    """The parent is one hop from researcher code, and its launcher's lookup is a route the derived key opens."""
    job_pods = ("--set", "flBackend=nvflare", "--set", "flClient.nvflare.jobPods.enabled=true")
    (deployment,) = [d for d in _render("templates/fl-client.yaml", *job_pods) if d["kind"] == "Deployment"]
    (parent,) = [c for c in deployment["spec"]["template"]["spec"]["containers"] if c["name"] == "fl-client"]
    env = {e["name"]: e for e in parent["env"]}
    assert env["TRUST_INTERNAL_SERVICE_KEY"]["valueFrom"]["secretKeyRef"]["key"] == "trust-fl-client-key"
    refs = [e["valueFrom"]["secretKeyRef"]["key"] for e in parent["env"] if "valueFrom" in e]
    assert "trust-internal-service-key" not in refs
    template = yaml.safe_dump(_render("templates/fl-client-job-pods.yaml", *job_pods))
    assert "key: trust-fl-client-key" in template
    assert "key: trust-internal-service-key\n" not in template


HOOK = "templates/fl-client-key-check-job.yaml"


def test_a_secret_outside_the_release_is_checked_before_anything_is_applied():
    """The chart cannot write that Secret, so it refuses the upgrade that would strand the fl-client."""
    outside = ("--set", "secrets.create=false", "--set", "secrets.existingName=site-secret")
    docs = {d["kind"]: d for d in _render(HOOK, *outside)}
    assert set(docs) == {"ConfigMap", "Job"}
    for doc in docs.values():
        assert doc["metadata"]["annotations"]["helm.sh/hook"] == "pre-install,pre-upgrade"
    # Before the xnat-db dump hook (-10 / -5), which stops xnat-web.
    assert int(docs["ConfigMap"]["metadata"]["annotations"]["helm.sh/hook-weight"]) < -10
    assert int(docs["Job"]["metadata"]["annotations"]["helm.sh/hook-weight"]) < -10
    pod = docs["Job"]["spec"]["template"]["spec"]
    assert pod["automountServiceAccountToken"] is False
    (secret,) = [v["secret"] for v in pod["volumes"] if "secret" in v]
    assert secret["secretName"] == "site-secret"  # pragma: allowlist secret
    # Optional, so a missing entry is a missing file the script reports, not a pod that never starts.
    assert secret["optional"] is True
    assert [i["key"] for i in secret["items"]] == ["trust-internal-service-key", "trust-fl-client-key"]
    assert "fl_client_key_check.py" in docs["ConfigMap"]["data"]


def test_a_secret_the_chart_renders_needs_no_check():
    """With secrets.create the entry comes from this release, after the pre-upgrade hooks have run."""
    assert _render(HOOK) == []
