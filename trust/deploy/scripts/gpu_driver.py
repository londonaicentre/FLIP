#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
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
"""Whether this host's NVIDIA driver answers, which every new GPU container needs (FLIP#2309).

An update of the NVIDIA libraries that is not followed by a reboot leaves the loaded kernel module on the old
version. Containers already running keep their GPU, but every new one fails to start ("failed to initialize NVML:
Driver/library version mismatch"), so an upgrade that replaces the FL client takes it down. ``nvidia-smi`` fails with
the same error, so that is what this runs.

The answer is about this machine, so it says something about a trust only when the trust runs here and asks for a GPU.
:func:`not_here` and :func:`helm_wants_gpu` say when it does not; on Compose the caller decides from
``NUM_AVAILABLE_GPUS`` (trust/Makefile's ``GPU_OVERRIDE``, ``check_node.gpu_not_checked``).

Run as a script, it is the upgrade verbs' guard: exit 1 with the reason and the fix when the trust runs here, asks for
a GPU and ``nvidia-smi`` fails; 0 otherwise, saying why nothing was checked.

    gpu_driver.py --docker                       # Compose (the caller knows the kit asks for a GPU)
    gpu_driver.py --kube [--kube-context C] --namespace N --release R [--helm BIN]   # Helm: reads the live release
    ... --skip                                   # skip the check (SKIP_GPU_CHECK=1)
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import subprocess
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from urllib.parse import urlparse

MISMATCH = "Driver/library version mismatch"
KERNEL_MODULE = Path("/proc/driver/nvidia/version")

Run = Callable[..., subprocess.CompletedProcess]


def kernel_module_version(path: Path = KERNEL_MODULE) -> str:
    """The loaded NVIDIA kernel module's version, or "" when it cannot be read."""
    try:
        words = path.read_text().split()
    except OSError:
        return ""
    return next((w for w in words if w[:1].isdigit() and "." in w), "")


def nvml(run: Run = subprocess.run) -> tuple[bool | None, str]:
    """Ask ``nvidia-smi``: (None, why) with no driver here, (True, driver) when it answers, else (False, reason)."""
    try:
        done = run(
            ["nvidia-smi", "--query-gpu=driver_version", "--format=csv,noheader"],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except FileNotFoundError:
        return None, "no nvidia-smi on this host"
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, f"nvidia-smi did not run: {e}"
    out = " ".join(f"{done.stdout} {done.stderr}".split())
    if done.returncode == 0:
        return True, f"driver {out.split(' ')[0]}" if out else "no driver version printed"
    return False, out or f"nvidia-smi exited {done.returncode}"


def explain(reason: str, module: str | None = None) -> str:
    """The failure with its fix: a reboot only for a library/module mismatch, naming the loaded module."""
    if MISMATCH not in reason:
        return f"{reason}. A new GPU container needs nvidia-smi to answer: run it on the host to see why it does not"
    module = kernel_module_version() if module is None else module
    loaded = f" (the loaded kernel module is {module})" if module else ""
    return (
        f"{reason}{loaded}. The NVIDIA libraries were updated but the kernel module was not, so no new GPU "
        "container can start. Reboot the host to load the new module"
    )


def is_local(endpoint: str) -> bool:
    """Whether a Docker or Kubernetes API endpoint is a unix socket or a loopback address."""
    if endpoint.startswith(("unix://", "npipe://")):
        return True
    host = urlparse(endpoint if "://" in endpoint else f"tcp://{endpoint}").hostname or ""
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _out(run: Run, cmd: list[str]) -> str | None:
    """The command's stdout, or None when it fails or prints nothing."""
    try:
        done = run(cmd, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return (done.stdout.strip() or None) if done.returncode == 0 else None


def docker_endpoint(run: Run = subprocess.run, env: Mapping[str, str] | None = None) -> str | None:
    """The daemon Compose talks to, resolved as Docker does: DOCKER_HOST, else DOCKER_CONTEXT's, else the current.

    None when ``docker context inspect`` cannot say (no docker, or a context that does not exist)."""
    env = os.environ if env is None else env
    if env.get("DOCKER_HOST"):
        return env["DOCKER_HOST"]
    context = [env["DOCKER_CONTEXT"]] if env.get("DOCKER_CONTEXT") else []
    return _out(run, ["docker", "context", "inspect", *context, "--format", "{{.Endpoints.docker.Host}}"])


def kube_endpoint(context: str | None, run: Run = subprocess.run) -> str | None:
    """The API server the kubeconfig (or the named context) points at; None when kubectl cannot say."""
    ctx = ["--context", context] if context else []
    return _out(run, ["kubectl", *ctx, "config", "view", "--minify", "-o", "jsonpath={.clusters[0].cluster.server}"])


def not_here(endpoint: str | None) -> str:
    """Why this machine's driver says nothing about the trust ("" when the trust's endpoint is local)."""
    if endpoint is None:
        return "docker or kubectl could not say where the trust runs, so this machine's NVIDIA driver was not asked"
    if is_local(endpoint):
        return ""
    return (
        f"the trust is reached at {endpoint}, not a local socket or loopback address, so this machine's NVIDIA "
        "driver was not asked"
    )


def helm_wants_gpu(values: dict) -> bool:
    """Whether a release's FL client, the NVFLARE job pods it launches, or MONAI Label asks for a GPU."""
    fl = values.get("flClient") or {}
    job_pods = (fl.get("nvflare") or {}).get("jobPods") or {}
    monailabel = values.get("monailabel") or {}
    return (
        bool((fl.get("gpu") or {}).get("enabled"))
        or bool(job_pods.get("enabled") and str(job_pods.get("maxGpus") or 0) != "0")
        or bool(monailabel.get("enabled") and (monailabel.get("gpu") or {}).get("enabled"))
    )


def helm_values(
    context: str | None, namespace: str, release: str, run: Run = subprocess.run, helm: str = "helm"
) -> dict | None:
    """The live release's computed values (chart defaults included), or None when they cannot be read."""
    ctx = ["--kube-context", context] if context else []
    text = _out(run, [helm, *ctx, "-n", namespace, "get", "values", release, "--all", "-o", "json"])
    try:
        return json.loads(text) if text else None
    except ValueError:
        return None


def main(argv: list[str] | None = None) -> int:
    """Exit 1 when the trust runs here, asks for a GPU, and nvidia-smi fails."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    where = parser.add_mutually_exclusive_group(required=True)
    where.add_argument("--docker", action="store_true", help="the trust is the Compose stack Docker points at")
    where.add_argument("--kube", action="store_true", help="the trust is a Helm release")
    parser.add_argument("--kube-context")
    parser.add_argument("--namespace", default="flip-trust")
    parser.add_argument("--release", default="trust-release")
    parser.add_argument("--helm", default="helm", help="the helm binary (the Makefile's HELM_BIN)")
    parser.add_argument("--skip", action="store_true", help="skip the check")
    args = parser.parse_args(argv)

    if args.skip:
        print("⏭️  NVIDIA driver not checked: SKIP_GPU_CHECK is set")
        return 0
    away = not_here(docker_endpoint() if args.docker else kube_endpoint(args.kube_context))
    if away:
        print(f"⏭️  NVIDIA driver not checked: {away}")
        return 0
    if args.kube:
        values = helm_values(args.kube_context, args.namespace, args.release, helm=args.helm)
        if values is None:
            print(f"⚠️  {args.release}'s values in {args.namespace} could not be read; checking the driver anyway")
        elif not helm_wants_gpu(values):
            print(f"⏭️  NVIDIA driver not checked: {args.release} asks for no GPU")
            return 0
    ok, detail = nvml()
    if ok is None:
        print(f"⚠️  NVIDIA driver not checked: {detail}, though the trust asks for a GPU")
        return 0
    if ok:
        print(f"✅ nvidia-smi answers: {detail}")
        return 0
    for line in (
        f"❌ The trust asks for a GPU and this host's NVIDIA driver does not answer: {explain(detail)}.",
        "   Nothing was changed: the running services were left as they are.",
        "   To upgrade anyway, set SKIP_GPU_CHECK=1 (the new GPU containers will likely not start).",
    ):
        print(line, file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
