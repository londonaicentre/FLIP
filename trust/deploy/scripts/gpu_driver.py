#!/usr/bin/env python3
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
"""Whether this host's NVIDIA driver can start a GPU container (FLIP#2309).

An update of the NVIDIA libraries that is not followed by a reboot leaves the loaded kernel module on the old
version. Containers already running keep their GPU, but every new one fails to start ("failed to initialize NVML:
Driver/library version mismatch"), so an upgrade that replaces the FL client takes it down. ``nvidia-smi`` fails the
same way, which is what this asks.

Run as a script, it is the upgrade verbs' guard: exit 1 with the reason and the fix when the driver cannot answer,
0 when it can or when this host has no NVIDIA driver at all.
"""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

MISMATCH = "Driver/library version mismatch"
KERNEL_MODULE = Path("/proc/driver/nvidia/version")


def kernel_module_version(path: Path = KERNEL_MODULE) -> str:
    """The loaded NVIDIA kernel module's version, or "" when it cannot be read."""
    try:
        words = path.read_text().split()
    except OSError:
        return ""
    return next((w for w in words if w[:1].isdigit() and "." in w), "")


def nvml(run: Callable[..., subprocess.CompletedProcess] = subprocess.run) -> tuple[bool | None, str]:
    """Ask ``nvidia-smi``: (None, why) with no driver here, (True, driver) when it answers, else (False, reason)."""
    try:
        done = run(
            ["nvidia-smi", "--query-gpu=driver_version", "--format=csv,noheader"],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except FileNotFoundError:
        return None, "no NVIDIA driver on this host (no nvidia-smi)"
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, f"nvidia-smi did not run: {e}"
    out = " ".join(f"{done.stdout} {done.stderr}".split())
    if done.returncode == 0:
        return True, f"driver {out.split(' ')[0]}" if out else "nvidia-smi answered"
    return False, out or f"nvidia-smi exited {done.returncode}"


def explain(reason: str, module: str | None = None) -> str:
    """The failure with its fix, naming the loaded kernel module when the libraries no longer match it."""
    if MISMATCH not in reason:
        return f"{reason}. No GPU container can start until the host's NVIDIA driver answers again"
    module = kernel_module_version() if module is None else module
    loaded = f" (the loaded kernel module is {module})" if module else ""
    return (
        f"{reason}{loaded}. The NVIDIA libraries were updated but the kernel module was not, so no new GPU "
        "container can start. Reboot the host to load the new module"
    )


def main() -> int:
    """Exit 1 with the reason and the fix when the driver cannot start a GPU container."""
    ok, detail = nvml()
    if ok is False:
        print(f"❌ This host's NVIDIA driver cannot start a GPU container: {explain(detail)}.", file=sys.stderr)
        print("   Nothing was changed; the running services keep their GPU until then.", file=sys.stderr)
        return 1
    if ok:
        print(f"✅ NVIDIA {detail}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
