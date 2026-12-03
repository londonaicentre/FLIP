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

"""FL enrolment on a Kubernetes trust, rendered (FLIP#1851).

With ``flClient.enrolment.enabled`` the FL credential is made by trust-api and kept in one Secret: trust-api
may read and write that Secret and no other, and the fl-client mounts it instead of taking a key from its
kit. Off, which is the default, the chart renders what it rendered before. Skipped without helm.
"""

import functools
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

CHART_DIR = Path(__file__).resolve().parents[2]
SECRET = "trust-release-flip-trust-fl-enrolment"  # pragma: allowlist secret
ON = "flClient.enrolment.enabled=true"
KIT_SOURCES = {
    "hostPath": "flClient.kitHostPath=/opt/flip/fl-kit",
    "secret": "flClient.kit.source=secret",  # pragma: allowlist secret
}
# Every shape of the fl-client: backend x kit source, and NVFLARE's job pods.
SHAPES = [
    pytest.param(("flBackend=nvflare", KIT_SOURCES["hostPath"]), id="nvflare-hostPath"),
    pytest.param(("flBackend=nvflare", KIT_SOURCES["secret"]), id="nvflare-secret"),
    pytest.param(("flBackend=flower", KIT_SOURCES["hostPath"]), id="flower-hostPath"),
    pytest.param(("flBackend=flower", KIT_SOURCES["secret"]), id="flower-secret"),
    pytest.param(
        ("flBackend=nvflare", KIT_SOURCES["hostPath"], "flClient.nvflare.jobPods.enabled=true"), id="nvflare-job-pods"
    ),
]

pytestmark = pytest.mark.skipif(shutil.which("helm") is None, reason="helm is not installed")


@functools.cache  # one render per distinct --set list; callers only read it
def _render_text(*sets: str) -> str:
    args = ["helm", "template", "trust-release", str(CHART_DIR), "--namespace", "flip-trust"]
    for item in sets:
        args += ["--set", item]
    return subprocess.run(args, capture_output=True, text=True, check=True, timeout=120).stdout


def _docs(*sets: str) -> list[dict]:
    return [doc for doc in yaml.safe_load_all(_render_text(*sets)) if doc]


def _one(docs: list[dict], kind: str, suffix: str) -> dict:
    (doc,) = [d for d in docs if d["kind"] == kind and d["metadata"]["name"].endswith(suffix)]
    return doc


def _fl_pod(*sets: str) -> dict:
    return _one(_docs(*sets), "Deployment", "fl-client-net-1")["spec"]["template"]["spec"]


def _client(pod: dict) -> dict:
    return next(c for c in pod["containers"] if c["name"] == "fl-client")


def _mounts(container: dict) -> dict[str, dict]:
    return {m["mountPath"]: m for m in container["volumeMounts"]}


def _env(container: dict) -> dict[str, str]:
    return {e["name"]: e.get("value") for e in container.get("env", [])}


# ── off ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("shape", SHAPES)
def test_off_renders_nothing_of_enrolment(shape):
    """The default: every existing trust keeps the kit's credential, and its render does not change."""
    default = _render_text(*shape)
    assert default == _render_text(*shape, "flClient.enrolment.enabled=false")
    # The Secret's own template still prints its licence header, as every template does.
    body = "\n".join(line for line in default.splitlines() if "fl-enrolment-secret.yaml" not in line)
    assert "enrol" not in body.lower()


def test_enrolment_needs_trust_api():
    result = subprocess.run(
        ["helm", "template", "trust-release", str(CHART_DIR), "--set", KIT_SOURCES["hostPath"], "--set", ON]
        + ["--set", "trustApi.enabled=false"],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode != 0
    assert "flClient.enrolment.enabled needs trustApi.enabled" in result.stderr


# ── the Secret ──────────────────────────────────────────────────────────────────────


def test_the_secret_is_created_empty_and_kept():
    secret = _one(_docs(KIT_SOURCES["hostPath"], ON), "Secret", "-fl-enrolment")
    assert secret["metadata"]["name"] == SECRET
    assert secret["metadata"]["annotations"]["helm.sh/resource-policy"] == "keep"
    assert "data" not in secret
    assert "stringData" not in secret


def test_the_secret_is_rendered_only_while_it_does_not_exist():
    """An upgrade must never apply over the key: the template renders nothing once the Secret is there."""
    template = (CHART_DIR / "templates" / "fl-enrolment-secret.yaml").read_text()
    assert 'if not (lookup "v1" "Secret"' in template


def test_the_secret_is_outside_the_release_beside_the_upgrade_agent():
    """The agent has no `secrets` verbs, so it could neither look the Secret up nor create it."""
    docs = _docs(KIT_SOURCES["hostPath"], ON, "autoUpgrade.enabled=true")
    assert not [d for d in docs if d["kind"] == "Secret"]
    # trust-api and the fl-client still name it: `make deploy AUTO_UPGRADE=1` creates it.
    config = _one(docs, "ConfigMap", "-trust-api")["data"]
    assert config["FL_ENROLMENT_SECRET_NAME"] == SECRET


# ── trust-api ───────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("backend", ["nvflare", "flower"])
def test_trust_api_is_told_to_enrol_into_the_secret(backend):
    config = _one(_docs(KIT_SOURCES["hostPath"], ON, f"flBackend={backend}"), "ConfigMap", "-trust-api")["data"]
    assert config["FL_ENROLMENT"] == "true"
    assert config["FL_BACKEND"] == backend
    assert config["FL_ENROLMENT_STORE"] == "k8s-secret"
    assert config["FL_ENROLMENT_SECRET_NAME"] == SECRET


def test_trust_api_may_read_and_write_that_one_secret_and_nothing_else():
    docs = _docs(KIT_SOURCES["hostPath"], ON)
    role = _one(docs, "Role", "-trust-api-fl-enrolment")
    assert role["rules"] == [
        {"apiGroups": [""], "resources": ["secrets"], "resourceNames": [SECRET], "verbs": ["get", "patch"]}
    ]
    binding = _one(docs, "RoleBinding", "-trust-api-fl-enrolment")
    assert binding["roleRef"]["name"] == role["metadata"]["name"]
    account = _one(docs, "ServiceAccount", "-trust-api")["metadata"]["name"]
    assert binding["subjects"] == [{"kind": "ServiceAccount", "name": account, "namespace": "flip-trust"}]
    pod = _one(docs, "Deployment", "-trust-api")["spec"]["template"]["spec"]
    assert pod["serviceAccountName"] == account
    # trust-api reads its token, namespace and the cluster CA from the mounted ServiceAccount.
    assert pod.get("automountServiceAccountToken", True) is True


def test_trust_api_alone_reaches_the_api_server():
    docs = _docs(KIT_SOURCES["hostPath"], ON)
    policy = _one(docs, "NetworkPolicy", "-trust-api-apiserver")["spec"]
    assert policy["podSelector"]["matchLabels"]["app.kubernetes.io/component"] == "trust-api"
    assert policy["policyTypes"] == ["Egress"]
    (rule,) = policy["egress"]
    assert rule["to"] == [{"ipBlock": {"cidr": "0.0.0.0/0", "except": ["169.254.169.254/32"]}}]
    assert rule["ports"] == [{"port": 443, "protocol": "TCP"}, {"port": 6443, "protocol": "TCP"}]


def test_no_api_server_rule_without_network_policies():
    docs = _docs(KIT_SOURCES["hostPath"], ON, "networkPolicies.enabled=false")
    assert not [d for d in docs if d["kind"] == "NetworkPolicy"]


# ── fl-client ───────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("shape", SHAPES)
def test_the_client_mounts_the_whole_secret_read_only(shape):
    pod = _fl_pod(*shape, ON)
    volume = next(v for v in pod["volumes"] if v["name"] == "fl-enrolment")["secret"]
    assert volume["secretName"] == SECRET
    assert volume["optional"] is True, "the pod must start before trust-api has enrolled"
    mount = _mounts(_client(pod))["/fl-enrolment"]
    assert mount["name"] == "fl-enrolment"
    assert mount["readOnly"] is True
    assert "subPath" not in mount, "a subPath mount is never refreshed by the kubelet"


@pytest.mark.parametrize("shape", SHAPES)
def test_the_clients_own_user_can_read_the_secret(shape):
    """A Secret's files are root's; the pod sets no fsGroup (it would re-own the shared images volume)."""
    pod = _fl_pod(*shape, ON)
    assert "fsGroup" not in pod.get("securityContext", {})
    mode = next(v for v in pod["volumes"] if v["name"] == "fl-enrolment")["secret"]["defaultMode"]
    assert mode & 0o004, f"uid 1000 (Flower: 49999) cannot read the credential (mode {mode:o})"
    assert not mode & 0o222
    # Nothing but the client container sees it.
    others = [c for c in pod["containers"] + pod.get("initContainers", []) if c["name"] != "fl-client"]
    assert not [c["name"] for c in others if any(m["name"] == "fl-enrolment" for m in c.get("volumeMounts", []))]


@pytest.mark.parametrize("source", KIT_SOURCES.values(), ids=KIT_SOURCES)
def test_flower_signs_in_with_the_enrolled_key_and_needs_none_from_the_kit(source):
    pod = _fl_pod("flBackend=flower", source, ON)
    args = _client(pod)["args"]
    assert args[args.index("--auth-supernode-private-key") + 1] == "/fl-enrolment/supernode_key"
    mounts = _mounts(_client(pod))
    assert "/keys" not in mounts
    assert mounts["/certs"]["subPath"] == "certificates"


def test_staging_a_keyless_flower_kit_from_its_secret_touches_no_keys():
    pod = _fl_pod("flBackend=flower", KIT_SOURCES["secret"], ON)
    script = next(c for c in pod["initContainers"] if c["name"] == "stage-fl-kit")["command"][-1]
    assert "/kit/keys" not in script
    assert "chmod 0644 /kit/certificates/*" in script


@pytest.mark.parametrize(
    ("extra", "workspace"),
    [((), "/app"), (("flClient.nvflare.jobPods.enabled=true",), "/var/tmp/nvflare/workspace")],
    ids=["process", "job-pods"],
)
@pytest.mark.parametrize("source", KIT_SOURCES.values(), ids=KIT_SOURCES)
def test_nvflare_starts_from_a_scratch_startup_filled_by_the_images_script(source, extra, workspace):
    if extra and source == KIT_SOURCES["secret"]:
        pytest.skip("job pods are covered on the hostPath kit")
    pod = _fl_pod("flBackend=nvflare", source, ON, *extra)
    client = _client(pod)
    mounts = _mounts(client)
    # The kit's startup/, read-only, where the script reads it.
    assert mounts["/app/kit-startup"] == {
        "name": "fl-client-kit",
        "mountPath": "/app/kit-startup",
        "subPath": "startup",
        "readOnly": True,
    }
    # The startup/ the client runs from, and with job pods the one NVFLARE builds each job's Secret from.
    assert mounts[f"{workspace}/startup"] == {"name": "fl-startup", "mountPath": f"{workspace}/startup"}
    scratch = next(v for v in pod["volumes"] if v["name"] == "fl-startup")
    assert scratch["emptyDir"]["medium"] == "Memory", "it holds the private key"
    env = _env(client)
    assert env["FL_ENROLMENT"] == "true"
    assert env["FL_NET"] == "net-1"
    assert env["FL_STARTUP_DIR"] == f"{workspace}/startup"
    command = client["command"][-1]
    # The image's step, then a shell that outlives it: the step's watcher ends the container by SIGTERM.
    steps = [line.strip() for line in command.splitlines() if line.strip() and not line.strip().startswith("#")]
    assert steps[-5:] == [
        "/opt/flip/fl-enrolment-startup.sh || exit 1",
        "trap 'exit 1' TERM",
        f"cd {workspace}/startup",
        "./sub_start.sh &",
        "wait",
    ]
    # The checks on what fl-client-init rendered still run first.
    assert command.index("--assert-rendered") < command.index("fl-enrolment-startup.sh")


@pytest.mark.parametrize("extra", [(), ("flClient.nvflare.jobPods.enabled=true",)], ids=["process", "job-pods"])
def test_the_nvflare_init_steps_still_work_on_the_kits_own_folders(extra):
    """fl-client-init writes the server port into the kit's startup/fed_client.json, enrolling or not."""
    on = _fl_pod("flBackend=nvflare", KIT_SOURCES["hostPath"], ON, *extra)
    off = _fl_pod("flBackend=nvflare", KIT_SOURCES["hostPath"], *extra)
    assert on["initContainers"] == off["initContainers"]
    init = next(c for c in on["initContainers"] if c["name"] == "fl-client-init")
    assert {m.get("subPath") for m in init["volumeMounts"] if m["name"] == "fl-client-kit"} == {"local", "startup"}


@pytest.mark.parametrize("probe", ["livenessProbe", "readinessProbe"])
def test_an_nvflare_client_waiting_for_approval_is_not_restarted(probe):
    """Approval is a person's step on the hub: until then there is no client process, and nothing to restart."""
    command = _client(_fl_pod("flBackend=nvflare", KIT_SOURCES["hostPath"], ON))[probe]["exec"]["command"][-1]
    assert command == (
        "pgrep -f nvflare.private.fed.app.client.client_train > /dev/null || [ ! -e /app/startup/client.crt ]"
    )


@pytest.mark.parametrize("overlay", ["values-aks.yaml", "values-eks.yaml", "values-small-node.yaml"])
def test_the_platform_overlays_need_no_change(overlay):
    args = ["helm", "template", "trust-release", str(CHART_DIR), "-f", str(CHART_DIR / overlay)]
    args += ["--set", KIT_SOURCES["hostPath"], "--set", ON]
    rendered = subprocess.run(args, capture_output=True, text=True, check=True, timeout=120).stdout
    pod = _one([d for d in yaml.safe_load_all(rendered) if d], "Deployment", "fl-client-net-1")
    assert "/fl-enrolment" in _mounts(_client(pod["spec"]["template"]["spec"]))
