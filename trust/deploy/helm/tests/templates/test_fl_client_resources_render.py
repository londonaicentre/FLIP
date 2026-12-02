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

"""The NVFLARE client tells its scheduler the GPUs this pod has (FLIP#1509), from a kit it cannot write (FLIP#1570).

The kit's ``resources.json.default`` holds whatever provisioning wrote, so a job that declares a GPU could not
schedule on a Kubernetes trust that started on it. The fl-client-init init container (``/opt/flip/fl-client-init.sh``,
shared with Compose) writes ``resources.json`` with the pod's own count, and the client mounts ``local/`` read-only.
These tests render the chart to pin that wiring, and run the init script against a scratch kit with ``python``
stubbed out: what it writes is ``flip.nvflare.site_config``'s, tested in flip-utils. Skipped without helm; the chart
workflow's helm-template job runs it.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

CHART_DIR = Path(__file__).resolve().parents[2]
INIT_SCRIPT = CHART_DIR.parents[2] / "fl-services" / "nvflare" / "fl-client" / "fl-client" / "init.sh"
KIT_HOST_PATH = "/opt/flip/fl-kit"
pytestmark = pytest.mark.skipif(shutil.which("helm") is None, reason="helm is not installed")


def _helm(*extra: str) -> subprocess.CompletedProcess:
    args = ["helm", "template", "trust-release", str(CHART_DIR), "--set", f"flClient.kitHostPath={KIT_HOST_PATH}"]
    return subprocess.run([*args, *extra], capture_output=True, text=True, timeout=120)


def _render(*extra: str) -> str:
    result = _helm(*extra)
    assert result.returncode == 0, f"helm template failed: {result.stderr}"
    return result.stdout


def _pod(rendered: str) -> dict:
    for doc in yaml.safe_load_all(rendered):
        if (
            doc
            and doc.get("kind") == "Deployment"
            and doc["metadata"]["labels"].get("app.kubernetes.io/component") == "fl-client"
        ):
            return doc["spec"]["template"]["spec"]
    raise AssertionError("no fl-client Deployment in the render")


def _client(rendered: str) -> dict:
    return next(c for c in _pod(rendered)["containers"] if c["name"] == "fl-client")


def _init(rendered: str) -> dict:
    return next(c for c in _pod(rendered)["initContainers"] if c["name"] == "fl-client-init")


def _client_command(rendered: str) -> str:
    container = _client(rendered)
    return "\n".join(container.get("command", []) + container.get("args", []))


def _configmap(rendered: str) -> dict:
    return next(
        doc
        for doc in yaml.safe_load_all(rendered)
        if doc and doc.get("kind") == "ConfigMap" and doc["metadata"]["name"].endswith("-fl-client")
    )


def _run_init(tmp_path: Path, **env: str) -> subprocess.CompletedProcess:
    """Run the init script over a kit at tmp_path/kit, with python stubbed to record its calls and succeed."""
    stub = tmp_path / "bin"
    stub.mkdir(exist_ok=True)
    (stub / "python").write_text(f'#!/bin/sh\necho "$*" >> {tmp_path}/python-calls\nexit ${{PYTHON_EXIT:-0}}\n')
    (stub / "python").chmod(0o755)
    base = {"PATH": f"{stub}:{os.environ['PATH']}", "NUM_AVAILABLE_GPUS": "1", "MEMORY_PER_GPU_IN_GIB": "7"}
    return subprocess.run(
        ["bash", str(INIT_SCRIPT), str(tmp_path / "kit")],
        capture_output=True,
        text=True,
        env={**base, **env},
        timeout=30,
    )


@pytest.fixture
def local(tmp_path) -> Path:
    for sub in ("local", "startup"):
        (tmp_path / "kit" / sub).mkdir(parents=True)
    return tmp_path / "kit" / "local"


def test_the_init_container_renders_the_kit_before_the_client_starts():
    rendered = _render("--set", "logLevel=DEBUG")
    init = _init(rendered)

    assert init["image"] == _client(rendered)["image"], "the render must come from the image the client runs"
    assert "/opt/flip/fl-client-init.sh /app" in init["command"][-1]
    assert init["envFrom"] == _client(rendered)["envFrom"], "the GPU count and memory come from the fl-client ConfigMap"
    assert {"name": "LOG_LEVEL", "value": "DEBUG"} in init["env"]
    assert {"name": "LOG_LEVEL", "value": "DEBUG"} in _client(rendered)["env"], "the running client keeps LOG_LEVEL"
    assert init["securityContext"]["runAsNonRoot"] is True, "the init writes the kit, so non-root must be enforced"
    assert init["securityContext"]["runAsUser"] == 1000, "the client's user, so the client can read what it wrote"
    dockerfile = (INIT_SCRIPT.parents[1] / "Dockerfile").read_text()
    assert "fl-client/init.sh /opt/flip/fl-client-init.sh" in dockerfile, "the image no longer ships the script"


@pytest.mark.parametrize("job_pods", [False, True])
@pytest.mark.parametrize("source", ["hostPath", "secret"])
def test_the_client_mounts_its_kit_read_only_and_writes_nothing_into_it(source, job_pods):
    rendered = _render(
        "--set", f"flClient.kit.source={source}", "--set", f"flClient.nvflare.jobPods.enabled={str(job_pods).lower()}"
    )
    ws = "/var/tmp/nvflare/workspace" if job_pods else "/app"
    client = _client(rendered)
    mounts = {m["mountPath"]: m for m in client["volumeMounts"]}
    init_mounts = {m["mountPath"]: m for m in _init(rendered)["volumeMounts"]}

    for sub in ("local", "startup"):
        assert mounts[f"{ws}/{sub}"].get("readOnly") is True, f"the client can write its kit's {sub}/"
        assert init_mounts[f"{ws}/{sub}"]["subPath"] == sub
        assert not init_mounts[f"{ws}/{sub}"].get("readOnly"), f"fl-client-init must be able to write {sub}/"
    assert not mounts[f"{ws}/transfer"].get("readOnly"), "NVFLARE stages job payloads through transfer/"
    command = _client_command(rendered)
    for write in ("site_config", "chmod", f"> {ws}/local", "cp ", "k8s_job_mode"):
        assert write not in command, f"the client still writes its kit ({write!r})"
    assert f"python -m flip.nvflare.site_policy --assert-rendered {ws}/local/privacy.json" in command
    init_names = [c["name"] for c in _pod(rendered)["initContainers"]]
    assert init_names[-1] == "fl-client-init", "fl-client-init must run after the kit is staged and the extract written"


def test_the_init_step_renders_the_kit_then_its_privacy_policy(tmp_path, local):
    assert _run_init(tmp_path).returncode == 0

    kit = tmp_path / "kit"
    assert (tmp_path / "python-calls").read_text().splitlines() == [
        f"-m flip.nvflare.site_config {kit}",
        f"-m flip.nvflare.site_policy {kit}/local/privacy.json",
    ]


def test_a_failed_render_stops_the_step(tmp_path, local):
    assert _run_init(tmp_path, PYTHON_EXIT="1").returncode != 0
    assert len((tmp_path / "python-calls").read_text().splitlines()) == 1, "nothing may run after a failed render"


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write to a read-only directory")
def test_an_unwritable_local_dir_stops_the_client(tmp_path, local):
    local.chmod(0o555)
    try:
        result = _run_init(tmp_path)
    finally:
        local.chmod(0o755)
    assert result.returncode != 0
    # The message the upgrade runbook names (admin-upgrading-sites.rst).
    assert f"cannot write {local}" in result.stderr
    assert not (tmp_path / "python-calls").exists()


def test_the_flower_client_command_is_unchanged_by_this():
    rendered = _render("--set", "flBackend=flower")

    assert "site_config" not in _client_command(rendered)
    assert "fl-client-init" not in [c["name"] for c in _pod(rendered)["initContainers"]]


def test_the_server_port_reaches_the_init_step_only_when_set():
    # fl-client-init writes it into the kit's fed_client.json (FLIP#2051); unset keeps the kit's port.
    env = {e["name"]: e.get("value") for e in _init(_render("--set", "flClient.nvflare.serverPort=443"))["env"]}
    assert env["FL_EDGE_PORT"] == "443"
    assert "FL_EDGE_PORT" not in {e["name"] for e in _init(_render())["env"]}


def test_the_pods_gpu_count_reaches_the_client():
    rendered = _render("--set", "flClient.gpu.enabled=true", "--set", "flClient.gpu.count=1")

    assert _configmap(rendered)["data"]["NUM_AVAILABLE_GPUS"] == "1"


def test_a_pod_without_a_gpu_offers_none():
    # Turning the GPU off while leaving a count set must not make NVFLARE probe for one.
    rendered = _render("--set", "flClient.gpu.enabled=false", "--set", "flClient.gpu.count=1")

    assert _configmap(rendered)["data"]["NUM_AVAILABLE_GPUS"] == "0"


@pytest.mark.parametrize("count", [-1, 0, 2])
def test_enabled_gpu_requires_one_gpu_at_render(count):
    # Zero silently offers no GPU; counts above one exceed the pod's GPU 0 visibility.
    result = _helm("--set", "flClient.gpu.enabled=true", "--set", f"flClient.gpu.count={count}")

    assert result.returncode != 0
    assert "flClient.gpu.count" in result.stderr


@pytest.mark.parametrize("memory", [7, 24])
def test_gpu_memory_reaches_the_client(memory):
    rendered = _render("--set", f"flClient.gpu.memoryPerGpuInGiB={memory}")
    assert _configmap(rendered)["data"]["MEMORY_PER_GPU_IN_GIB"] == str(memory)


def test_enabling_gpu_without_setting_count_is_refused():
    result = _helm("--set", "flClient.gpu.enabled=true")
    assert result.returncode != 0
    assert "flClient.gpu.count must be 1" in result.stderr


@pytest.mark.parametrize("count", [0, 2])
def test_nvflare_count_guard_does_not_restrict_flower(count):
    _render("--set", "flBackend=flower", "--set", "flClient.gpu.enabled=true", "--set", f"flClient.gpu.count={count}")
