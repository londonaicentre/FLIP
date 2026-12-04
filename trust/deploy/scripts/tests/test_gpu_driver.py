#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# ///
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
"""The GPU driver check: the upgrade verbs' guard and the node check's row (FLIP#2309).

Usage:
    uv run --no-config trust/deploy/scripts/tests/test_gpu_driver.py
"""

from __future__ import annotations

import contextlib
import io
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import check_node  # noqa: E402
import gpu_driver  # noqa: E402
import node_checks  # noqa: E402
import trust_checks  # noqa: E402

PASS = 0
FAIL = 0
# What nvidia-smi prints on lihe055 after unattended-upgrades moved the libraries and not the module.
MISMATCH_OUT = "Failed to initialize NVML: Driver/library version mismatch\nNVML library version: 580.196\n"


def _assert(condition: bool, label: str, detail: str = "") -> None:
    global PASS, FAIL
    if condition:
        print(f"  ✅ {label}")
        PASS += 1
    else:
        print(f"  ❌ {label}")
        if detail:
            print(f"    {detail}")
        FAIL += 1


def _smi(returncode: int = 0, stdout: str = "", stderr: str = "", raises: Exception | None = None):
    def run(cmd, **_kwargs):
        if raises:
            raise raises
        return subprocess.CompletedProcess(cmd, returncode, stdout, stderr)

    return run


def test_nvml_reads_each_answer() -> None:
    print("nvml() tells a working driver, a broken one and no driver apart")
    _assert(gpu_driver.nvml(_smi(stdout="580.196.07\n")) == (True, "driver 580.196.07"), "a working driver")
    ok, detail = gpu_driver.nvml(_smi(returncode=18, stdout=MISMATCH_OUT))
    _assert(ok is False and gpu_driver.MISMATCH in detail and "580.196" in detail, "a mismatch, with its text", detail)
    ok, detail = gpu_driver.nvml(_smi(raises=FileNotFoundError()))
    _assert(ok is None and "no nvidia-smi" in detail, "no driver on the host", detail)
    _assert(gpu_driver.nvml(_smi(stdout="\n")) == (True, "no driver version printed"), "an answer without a version")
    ok, detail = gpu_driver.nvml(_smi(raises=subprocess.TimeoutExpired("nvidia-smi", 30)))
    _assert(ok is False and "did not run" in detail, "a hung nvidia-smi is a failure, not an absent driver", detail)


def test_explain_names_the_fix() -> None:
    print("explain() names the reboot for a mismatch, and the loaded module when it can read it")
    text = gpu_driver.explain("Failed to initialize NVML: Driver/library version mismatch", module="580.178.04")
    _assert("Reboot the host" in text and "580.178.04" in text, "a mismatch says reboot and names the module", text)
    other = gpu_driver.explain("No devices were found", module="")
    _assert("Reboot" not in other and "No devices were found" in other, "another failure is not called a mismatch")


def test_kernel_module_version_reads_proc() -> None:
    print("kernel_module_version() reads /proc/driver/nvidia/version")
    with tempfile.TemporaryDirectory() as d:
        proc = Path(d) / "version"
        proc.write_text("NVRM version: NVIDIA UNIX Open Kernel Module for x86_64  580.178.04  Release Build  (dvs)\n")
        _assert(gpu_driver.kernel_module_version(proc) == "580.178.04", "the module's version")
        _assert(gpu_driver.kernel_module_version(Path(d) / "absent") == "", "nothing when it cannot be read")


def test_node_check_row() -> None:
    print("the node check's gpu driver row: pass, fail with the fix, warn without nvidia-smi")
    row = node_checks.check_gpu_driver(lambda: (True, "driver 580.196.07"))
    _assert(row.status is trust_checks.Status.PASS, "a working driver passes", row.detail)
    _assert(row.detail == "nvidia-smi answers: driver 580.196.07", "and names it", row.detail)
    row = node_checks.check_gpu_driver(lambda: (False, "Failed to initialize NVML: Driver/library version mismatch"))
    _assert(row.status is trust_checks.Status.FAIL and "Reboot" in row.detail, "a mismatch fails, naming the fix")
    row = node_checks.check_gpu_driver(lambda: (None, "no nvidia-smi on this host"))
    _assert(row.status is trust_checks.Status.WARN, "a node asking for a GPU, with no nvidia-smi, warns", row.detail)
    _assert("gpu driver" in node_checks.ROWS, "every platform reports the row")
    _assert(
        node_checks.ROWS.index("gpu driver") == node_checks.ROWS.index("fl client running") - 1,
        "it comes just before the FL client row it explains",
    )


def _guard(
    argv: list[str], *, answer, docker="unix:///var/run/docker.sock", kube="https://127.0.0.1:6443", values=None
):
    """Run main() with this machine's driver, Docker and Kubernetes endpoints and the release's values stubbed.

    Returns the exit code, whether the driver was asked, and what kube_endpoint and helm_values were asked for."""
    saved = (gpu_driver.nvml, gpu_driver.docker_endpoint, gpu_driver.kube_endpoint, gpu_driver.helm_values)
    asked, seen = [], {}

    def ask():
        asked.append(True)
        return answer

    def kube_endpoint(context):
        seen["kube"] = context
        return kube

    def helm_values(*args, **kwargs):
        seen["helm"] = (args, kwargs)
        return values

    gpu_driver.nvml = ask
    gpu_driver.docker_endpoint = lambda: docker
    gpu_driver.kube_endpoint = kube_endpoint
    gpu_driver.helm_values = helm_values
    try:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return gpu_driver.main(argv), bool(asked), seen
    finally:
        gpu_driver.nvml, gpu_driver.docker_endpoint, gpu_driver.kube_endpoint, gpu_driver.helm_values = saved


def test_guard_stops_only_a_trust_here_that_wants_a_gpu() -> None:
    print("the upgrade guard stops only when the trust runs here, wants a GPU and the driver is broken")
    broken = (False, "Failed to initialize NVML: Driver/library version mismatch")
    gpu = {"flClient": {"gpu": {"enabled": True}}}
    for argv, kw, code, was_asked, label in (
        (["--docker"], {"answer": broken}, 1, True, "Compose, local Docker, a mismatch: stops"),
        (["--docker"], {"answer": (True, "driver 580.196.07")}, 0, True, "a working driver lets it go on"),
        (["--docker"], {"answer": (None, "no nvidia-smi")}, 0, True, "no nvidia-smi here lets it go on, warning"),
        (["--docker", "--skip"], {"answer": broken}, 0, False, "SKIP_GPU_CHECK skips it"),
        (["--docker"], {"answer": broken, "docker": "ssh://ops@gpu-node"}, 0, False, "remote Docker: not asked"),
        (["--docker"], {"answer": broken, "docker": None}, 0, False, "Docker's endpoint unreadable: not asked"),
        (["--kube"], {"answer": broken, "values": gpu}, 1, True, "k3s on this node, GPU release: stops"),
        (
            ["--kube"],
            {"answer": broken, "values": {"flClient": {"gpu": {"enabled": False}}}},
            0,
            False,
            "a release that asks for no GPU: not asked",
        ),
        (
            ["--kube"],
            {"answer": broken, "values": {"monailabel": {"enabled": True, "gpu": {"enabled": True}}}},
            1,
            True,
            "MONAI Label on the GPU: stops",
        ),
        (
            ["--kube"],
            {"answer": broken, "values": gpu, "kube": "https://abc.hcp.uksouth.azmk8s.io:443"},
            0,
            False,
            "a remote cluster (AKS): not asked",
        ),
        (["--kube"], {"answer": broken, "values": gpu, "kube": None}, 0, False, "kubectl cannot say: not asked"),
        (["--kube"], {"answer": broken, "values": None}, 1, True, "release values unreadable: asks, to be safe"),
    ):
        code_seen, asked, _ = _guard(argv, **kw)
        _assert(code_seen == code and asked == was_asked, label, f"exit {code_seen}, asked {asked}")

    argv = ["--kube", "--kube-context", "k3s", "--namespace", "ns", "--release", "rel", "--helm", "/opt/helm"]
    _, _, seen = _guard(argv, answer=(True, "driver 580.196.07"), values=gpu)
    _assert(seen["kube"] == "k3s", "the context reaches kubectl", str(seen))
    _assert(seen["helm"] == (("k3s", "ns", "rel"), {"helm": "/opt/helm"}), "and the release reaches helm", str(seen))


def test_where_the_trust_runs() -> None:
    print("is_local / not_here / docker_endpoint / kube_endpoint / helm_values / helm_wants_gpu")
    for endpoint, local in (
        ("unix:///var/run/docker.sock", True),
        ("tcp://127.0.0.1:2375", True),
        ("127.0.0.1:6443", True),
        ("https://127.0.0.1:6443", True),
        ("https://[::1]:6443", True),
        ("https://localhost:6443", True),
        ("", False),
        ("ssh://ops@10.0.0.5", False),
        ("tcp://10.0.0.5:2376", False),
        ("https://abc.hcp.uksouth.azmk8s.io:443", False),
    ):
        _assert(gpu_driver.is_local(endpoint) is local, f"{endpoint or '(none)'} is {'local' if local else 'remote'}")
    _assert(gpu_driver.not_here("unix:///var/run/docker.sock") == "", "a local endpoint is here")
    _assert("could not say" in gpu_driver.not_here(None), "an unknown endpoint is not taken for this machine")
    _assert("not a local socket" in gpu_driver.not_here("ssh://ops@ec2"), "a remote one says what was looked at")

    def inspect(cmd, **_kw):
        return subprocess.CompletedProcess(cmd, 0, f"ctx:{cmd[3] if len(cmd) > 5 else 'current'}\n", "")

    _assert(gpu_driver.docker_endpoint(inspect, {"DOCKER_HOST": "ssh://x"}) == "ssh://x", "DOCKER_HOST first")
    _assert(gpu_driver.docker_endpoint(inspect, {"DOCKER_CONTEXT": "ec2"}) == "ctx:ec2", "then DOCKER_CONTEXT's")
    _assert(gpu_driver.docker_endpoint(inspect, {}) == "ctx:current", "then the current context")
    _assert(gpu_driver.docker_endpoint(_smi(returncode=1), {"DOCKER_CONTEXT": "gone"}) is None, "a missing context")
    _assert(gpu_driver.docker_endpoint(_smi(raises=FileNotFoundError()), {}) is None, "no docker")

    seen = []

    def kubectl(cmd, **_kw):
        seen.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "https://127.0.0.1:6443\n", "")

    _assert(gpu_driver.kube_endpoint("k3s", kubectl) == "https://127.0.0.1:6443", "that context's API server")
    _assert(seen[0][1:3] == ["--context", "k3s"], "asked of that context", str(seen))
    _assert(gpu_driver.kube_endpoint("nope", _smi(returncode=1)) is None, "an unknown context: None")
    _assert(gpu_driver.kube_endpoint(None, _smi(stdout="")) is None, "no cluster in the kubeconfig: None")

    seen.clear()

    def helm(cmd, **_kw):
        seen.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, '{"flClient": {}}', "")

    _assert(gpu_driver.helm_values("k3s", "ns", "rel", helm, "/opt/helm") == {"flClient": {}}, "the release's values")
    _assert(seen[0][:3] == ["/opt/helm", "--kube-context", "k3s"], "of that context, with that binary", str(seen))
    _assert("--all" in seen[0], "chart defaults included (maxGpus lives there)", str(seen))
    _assert(gpu_driver.helm_values(None, "ns", "rel", _smi(stdout="not json")) is None, "unparseable: unreadable")
    _assert(gpu_driver.helm_values(None, "ns", "rel", _smi(returncode=1)) is None, "a failed helm: unreadable")

    _assert(gpu_driver.helm_wants_gpu({"flClient": {"gpu": {"enabled": True}}}), "flClient.gpu.enabled wants one")
    _assert(
        gpu_driver.helm_wants_gpu({"flClient": {"nvflare": {"jobPods": {"enabled": True, "maxGpus": 1}}}}),
        "job pods with maxGpus want one",
    )
    for values, label in (
        ({"flClient": {"nvflare": {"jobPods": {"enabled": True, "maxGpus": 0}}}}, "job pods on CPU (maxGpus 0)"),
        ({"flClient": {"nvflare": {"jobPods": {"enabled": True, "maxGpus": "0"}}}}, "maxGpus given as a string"),
        ({"flClient": {"nvflare": {"jobPods": {"enabled": False, "maxGpus": 1}}}}, "the chart's defaults"),
        ({"monailabel": {"enabled": False, "gpu": {"enabled": True}}}, "MONAI Label off"),
        ({"flClient": None, "monailabel": None}, "null subtrees"),
        ({}, "no values"),
    ):
        _assert(not gpu_driver.helm_wants_gpu(values), f"{label} want none")
    _assert(
        gpu_driver.helm_wants_gpu({"monailabel": {"enabled": True, "gpu": {"enabled": True}}}),
        "MONAI Label on the GPU wants one",
    )


def test_compose_node_check_asks_only_for_a_local_gpu_kit() -> None:
    print("check_node.gpu_not_checked: the Compose row runs for a GPU kit on a local Docker only")
    local = lambda: "unix:///var/run/docker.sock"  # noqa: E731
    _assert("NUM_AVAILABLE_GPUS=unset" in check_node.gpu_not_checked({}, local), "a kit without a GPU count")
    _assert("NUM_AVAILABLE_GPUS=0" in check_node.gpu_not_checked({"NUM_AVAILABLE_GPUS": "0"}, local), "a CPU kit")
    _assert(check_node.gpu_not_checked({"NUM_AVAILABLE_GPUS": "1"}, local) == "", "a GPU kit on this machine")
    commented = check_node.gpu_not_checked({"NUM_AVAILABLE_GPUS": "0   # CPU host"}, local)
    _assert("NUM_AVAILABLE_GPUS=0" in commented, "a trailing comment is dropped, as make does", commented)
    remote = check_node.gpu_not_checked({"NUM_AVAILABLE_GPUS": "1"}, lambda: "ssh://ops@ec2")
    _assert("not a local socket" in remote, "a GPU kit driven over SSH", remote)


def test_the_upgrade_verbs_run_the_guard() -> None:
    print("both upgrade verbs run the guard before anything is replaced")
    repo = Path(__file__).resolve().parents[4]
    compose = (repo / "trust" / "Makefile").read_text()
    verb = compose.split("\nupgrade-trust:", 1)[1].split("\n\n", 1)[0]
    _assert("$(refuse_gpu_driver_mismatch)" in verb, "Compose upgrade-trust", verb)
    guard = compose.split("define refuse_gpu_driver_mismatch", 1)[1].split("endef", 1)[0]
    _assert("$(filter 1 true,$(SKIP_GPU_CHECK))" in guard, "SKIP_GPU_CHECK=0 does not skip", guard)
    _assert(verb.index("refuse_gpu_driver_mismatch") < verb.index("site_upgrade.py"), "before the kit is pinned")
    helm = (repo / "trust" / "deploy" / "helm" / "Makefile").read_text()
    verb = helm.split("\nupgrade-trust-k8s:", 1)[1].split("\n\n", 1)[0]
    _assert("gpu_driver.py --kube" in verb, "Helm upgrade-trust-k8s", verb)
    for arg in (
        "--kube-context $(KUBE_CONTEXT)",
        "--namespace $(NAMESPACE)",
        "--release $(RELEASE_NAME)",
        "--helm $(HELM_BIN)",
        "$(filter 1 true,$(SKIP_GPU_CHECK))",
    ):
        _assert(arg in verb, f"passes {arg}", verb)
    _assert(verb.index("gpu_driver.py") < verb.index("site_upgrade.py"), "before the kit is pinned")


def main() -> None:
    test_nvml_reads_each_answer()
    test_explain_names_the_fix()
    test_kernel_module_version_reads_proc()
    test_node_check_row()
    test_guard_stops_only_a_trust_here_that_wants_a_gpu()
    test_where_the_trust_runs()
    test_compose_node_check_asks_only_for_a_local_gpu_kit()
    test_the_upgrade_verbs_run_the_guard()
    print("—")
    print(f"PASS={PASS}  FAIL={FAIL}")
    sys.exit(0 if FAIL == 0 else 1)


if __name__ == "__main__":
    main()
