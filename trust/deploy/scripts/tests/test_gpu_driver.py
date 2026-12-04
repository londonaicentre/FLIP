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

import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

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
    print("the node check's gpu driver row: pass, fail with the fix, skip without a driver")
    row = node_checks.check_gpu_driver(lambda: (True, "driver 580.196.07"))
    _assert(row.status is trust_checks.Status.PASS, "a working driver passes", row.detail)
    row = node_checks.check_gpu_driver(lambda: (False, "Failed to initialize NVML: Driver/library version mismatch"))
    _assert(row.status is trust_checks.Status.FAIL and "Reboot" in row.detail, "a mismatch fails, naming the fix")
    row = node_checks.check_gpu_driver(lambda: (None, "no NVIDIA driver on this host (no nvidia-smi)"))
    _assert(row.status is trust_checks.Status.SKIPPED, "a host without a driver is skipped", row.detail)
    _assert("gpu driver" in node_checks.ROWS, "every platform reports the row")
    _assert(
        node_checks.ROWS.index("gpu driver") == node_checks.ROWS.index("fl client running") - 1,
        "it comes just before the FL client row it explains",
    )


def test_guard_exits_on_a_mismatch_only() -> None:
    print("the upgrade guard (main) stops only a host whose driver is there and broken")
    original = gpu_driver.nvml
    try:
        for answer, code, label in (
            ((False, "Failed to initialize NVML: Driver/library version mismatch"), 1, "a mismatch stops the upgrade"),
            ((True, "driver 580.196.07"), 0, "a working driver lets it go on"),
            ((None, "no NVIDIA driver on this host (no nvidia-smi)"), 0, "no driver here lets it go on"),
        ):
            gpu_driver.nvml = lambda answer=answer: answer
            _assert(gpu_driver.main() == code, label)
    finally:
        gpu_driver.nvml = original


def test_the_upgrade_verbs_run_the_guard() -> None:
    print("both upgrade verbs run the guard before anything is replaced")
    repo = Path(__file__).resolve().parents[4]
    compose = (repo / "trust" / "Makefile").read_text()
    verb = compose.split("\nupgrade-trust:", 1)[1].split("\n\n", 1)[0]
    _assert("$(refuse_gpu_driver_mismatch)" in verb, "Compose upgrade-trust", verb)
    _assert(verb.index("refuse_gpu_driver_mismatch") < verb.index("site_upgrade.py"), "before the kit is pinned")
    helm = (repo / "trust" / "deploy" / "helm" / "Makefile").read_text()
    verb = helm.split("\nupgrade-trust-k8s:", 1)[1].split("\n\n", 1)[0]
    _assert("gpu_driver.py" in verb, "Helm upgrade-trust-k8s", verb)
    _assert(verb.index("gpu_driver.py") < verb.index("site_upgrade.py"), "before the kit is pinned")


def main() -> None:
    test_nvml_reads_each_answer()
    test_explain_names_the_fix()
    test_kernel_module_version_reads_proc()
    test_node_check_row()
    test_guard_exits_on_a_mismatch_only()
    test_the_upgrade_verbs_run_the_guard()
    print("—")
    print(f"PASS={PASS}  FAIL={FAIL}")
    sys.exit(0 if FAIL == 0 else 1)


if __name__ == "__main__":
    main()
