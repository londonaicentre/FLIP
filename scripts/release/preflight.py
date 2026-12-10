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
"""Check the GPU host before a release's gates, in seconds rather than half an hour in (FLIP#2301).

``make release-preflight TAG=v0.13.0 [INSTANCE=rel0130] [PORT_OFFSET=10000] [GATES=a,b]``

``release-gates`` runs the same checks first and stops on a failure. Each check runs only when a selected gate
needs it: Docker can still create a network; the instance's ports are free and nothing is left from an earlier run
of it; every tutorial's data is present (an absent access-controlled dataset is a warning: that tutorial is
skipped); Docker's disk has room; and it says whether another process holds the GPU, and whether the instance's
trusts will run as the operator (no passwordless sudo, so ``FLIP_UID``).
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import socket
import subprocess
import sys
from collections.abc import Iterable
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import instance as instance_mod  # noqa: E402
from release_lib import REPO, ReleaseError, default_instance, documented_value  # noqa: E402

DATA = REPO / "fl-tutorials" / "data"
SIM_SCRIPT = REPO / "fl-tutorials" / "flower" / "sim-tutorial.sh"
# One mapping per tutorial in the Flower simulator's `case "$TUTORIAL"`: its names, then its body.
SIM_CASE = re.compile(r"^\s*([a-z0-9_|]+)\)\n(.*?);;", re.M | re.S)
# Docker's disk: the instance builds and pulls about 40 GB of images, and XNAT, OMOP and the FL jobs write more.
MIN_FREE_GB = 60
TUTORIAL_GATES = {"tutorials-nvflare", "tutorials-flower"}
DOCKER_GATES = {"unit", "integration", "instance"}
# .env.app keys a tutorial writes to: the folder is created by the first run, so a fresh host lacks it.
OUTPUT_KEYS = {"DEV_MASKS_DIR"}


def tutorial_inputs(repo: Path = REPO) -> dict[str, set[Path]]:
    """Each tutorial's input files, by tutorial: from the FLARE ``.env.app`` files and Flower's data mapping."""
    inputs: dict[str, set[Path]] = {}
    for env_app in sorted((repo / "fl-tutorials" / "nvflare").glob("*/*/.env.app")):
        for key, rel in re.findall(r"^([A-Z0-9_]+)=(\S*/data/\S+)", env_app.read_text(), re.M):
            if key in OUTPUT_KEYS:
                continue
            # normpath, not resolve: fl-tutorials/data is often a link to a bigger disk.
            inputs.setdefault(env_app.parent.name, set()).add(Path(os.path.normpath(env_app.parent / rel)))
    for case, body in SIM_CASE.findall((repo / SIM_SCRIPT.relative_to(REPO)).read_text()):
        for rel in re.findall(r'"\$DATA_ROOT/([^"]+)"', body):
            for name in case.split("|"):
                inputs.setdefault(name, set()).add(repo / "fl-tutorials" / "data" / rel)
    return inputs


def access_controlled(repo: Path = REPO) -> set[str]:
    """Datasets no release host may be assumed to hold: those the Flower simulator marks ``ACCESS_CONTROLLED=1``.

    A tutorial on one is skipped when it is absent, on both backends.
    """
    found = set()
    for _case, body in SIM_CASE.findall((repo / SIM_SCRIPT.relative_to(REPO)).read_text()):
        if re.search(r"^\s*ACCESS_CONTROLLED=1", body, re.M):
            found |= {rel.split("/")[0] for rel in re.findall(r'"\$DATA_ROOT/([^"]+)"', body)}
    return found


def dataset_of(path: Path, data: Path = DATA) -> str:
    """The dataset folder a tutorial input lives in (``data/<dataset>/...``)."""
    return path.relative_to(data).parts[0]


def check_data(inputs: dict[str, set[Path]], restricted: set[str], data: Path = DATA) -> tuple[list[str], list[str]]:
    """Missing tutorial inputs: failures, and warnings for the access-controlled ones."""
    failures, warnings = [], []
    for tutorial, paths in sorted(inputs.items()):
        missing = sorted({dataset_of(p, data) for p in paths if not p.exists()})
        for dataset in missing:
            if dataset in restricted:
                warnings.append(f"{tutorial} will be skipped: access-controlled dataset {dataset} absent")
            else:
                failures.append(f"{tutorial}: dataset {dataset} missing under fl-tutorials/data (see its README)")
    return failures, warnings


def dataset_fingerprints(
    inputs: dict[str, set[Path]] | None = None, restricted: set[str] | None = None, data: Path = DATA
) -> dict[str, str]:
    """A short fingerprint of each dataset the tutorials read: its file names and sizes, not their contents.

    Hashing the contents of several GB would take minutes; a re-download or re-derivation that changes a dataset
    changes its file list or sizes. An access-controlled dataset is recorded only as present or absent, so nothing
    derived from it reaches a result file or the release notes.
    """
    names = sorted({dataset_of(p, data) for paths in (inputs or tutorial_inputs()).values() for p in paths})
    restricted = access_controlled() if restricted is None else restricted
    prints = {}
    for name in names:
        top = data / name
        if not top.exists():
            prints[name] = "absent"
        elif name in restricted:
            prints[name] = "present"
        else:
            digest = hashlib.sha256()
            for dirpath, dirnames, filenames in os.walk(top):
                dirnames.sort()
                for f in sorted(filenames):
                    path = Path(dirpath, f)
                    digest.update(f"{path.relative_to(top)}\0{path.stat().st_size}\n".encode())
            prints[name] = digest.hexdigest()[:12]
    return prints


def network_probe(instance: str) -> list[str]:
    """Create and remove a network: the gates' first step fails, much later, when Docker has no subnet left."""
    name = f"{instance}-preflight-{os.getpid()}"
    made = subprocess.run(["docker", "network", "create", name], capture_output=True, text=True)
    if made.returncode:
        return [
            f"Docker cannot create a network ({made.stderr.strip()}). Remove the networks of stacks that are gone: "
            "docker network ls, then docker network rm <name> for those no container uses"
        ]
    subprocess.run(["docker", "network", "rm", name], capture_output=True)
    return []


def busy_ports(ports: Iterable[int]) -> list[int]:
    """The ports something on this host already answers on, over loopback.

    A connection, not a bind: Docker publishes on 0.0.0.0 or 127.0.0.1, and either answers on 127.0.0.1.
    """
    taken = []
    for port in ports:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.5)
            if s.connect_ex(("127.0.0.1", port)) == 0:
                taken.append(port)
    return taken


def instance_ports(offset: int, repo: Path = REPO) -> list[int]:
    """Every host port the instance publishes: the hub's and each dev trust kit's, moved by ``offset``."""
    texts = [((repo / ".env.development.example").read_text(), instance_mod.HUB_HOST_PORTS)]
    texts += [
        (example.read_text(), instance_mod.TRUST_HOST_PORTS) for example in instance_mod.kit_examples(repo).values()
    ]
    ports = set()
    for text, keys in texts:
        for key in keys:
            value = documented_value(text, key)
            if value and value.isdigit():
                ports.add(int(value) + offset)
    return sorted(ports)


def leftovers(instance: str, data_root: Path) -> list[str]:
    """What an earlier run of this instance left: its containers, and its data (which would not be re-seeded)."""
    names = subprocess.run(
        ["docker", "ps", "-a", "--format", "{{.Names}}", "--filter", f"name=^{instance}-"],
        capture_output=True,
        text=True,
    ).stdout.split()
    found = [f"{len(names)} container(s) of {instance} remain ({', '.join(names[:3])}…)"] if names else []
    if data_root.exists() and any(data_root.iterdir()):
        found.append(f"{data_root} holds an earlier run's data; the stores would not be seeded again")
    if found:
        found[-1] += " — clear them with make release-gates TAG=… GATES=teardown"
    return found


def docker_free_gb() -> float:
    """Free space on Docker's data root."""
    root = subprocess.run(["docker", "info", "-f", "{{.DockerRootDir}}"], capture_output=True, text=True)
    path = root.stdout.strip() or "/var/lib/docker"
    try:
        return shutil.disk_usage(path).free / 1e9
    except OSError:
        return float("inf")  # not readable as this user: nothing to judge by


# The same words as trust/deploy/scripts/gpu_driver.py's MISMATCH (copied: scripts/release imports nothing outside
# it): nvidia-smi's error for NVIDIA libraries updated without a reboot (FLIP#2309).
MISMATCH = "Driver/library version mismatch"
REBOOT_HINT = ". The NVIDIA libraries were updated but the loaded kernel module was not: reboot the host"


def gpu_driver_error() -> str | None:
    """Why nvidia-smi cannot answer ("" when it answers, None when there is none): a driver update without a reboot
    starts no GPU container, so no tutorial or FL client would run (FLIP#2309)."""
    try:
        done = subprocess.run(["nvidia-smi", "-L"], capture_output=True, text=True, timeout=30)
    except FileNotFoundError:
        return None
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"nvidia-smi did not run: {e}"
    return "" if done.returncode == 0 else " ".join(f"{done.stdout} {done.stderr}".split())


def gpu_processes() -> list[str]:
    """Processes holding the GPU now (another tenant's, on a shared host)."""
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-compute-apps=pid,process_name,used_memory", "--format=csv,noheader"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        return []
    return [line.strip() for line in out.splitlines() if line.strip()]


def run(selected: list[str], instance: str, offset: int, data_root: Path) -> tuple[list[str], list[str], list[str]]:
    """The checks the selected gates need: failures, warnings and notes."""
    failures, warnings, notes = [], [], []
    wanted = set(selected)
    if wanted & DOCKER_GATES:
        failures += network_probe(instance)
    if "instance" in wanted:
        failures += leftovers(instance, data_root)
        taken = busy_ports(instance_ports(offset))
        if taken:
            failures.append(f"ports in use at PORT_OFFSET={offset}: {', '.join(map(str, taken))}; pick another offset")
        free = docker_free_gb()
        if free < MIN_FREE_GB:
            failures.append(f"{free:.0f} GB free on Docker's disk, under the {MIN_FREE_GB} GB the instance needs")
        own = instance_mod.own_ids()
        notes.append(
            f"the trusts will run as uid {own[0]} (FLIP_UID): no passwordless sudo for the dev XNAT reset"
            if own
            else "the trusts will run as their images' own users"
        )
        notes.append(f"the instance's data goes under {data_root}")
    if wanted & TUTORIAL_GATES:
        missing, absent = check_data(tutorial_inputs(), access_controlled())
        failures += missing
        warnings += absent
    if wanted & (TUTORIAL_GATES | {"instance"}):
        broken = gpu_driver_error()
        if broken is None:
            warnings.append("no nvidia-smi on this host, and the selected gates need an NVIDIA GPU")
        elif broken:
            failures.append(f"the GPU cannot be used: {broken}" + (REBOOT_HINT if MISMATCH in broken else ""))
        held = gpu_processes()
        if held:
            warnings.append(f"{len(held)} process(es) already on the GPU: {'; '.join(held[:3])}")
    return failures, warnings, notes


def report(failures: list[str], warnings: list[str], notes: list[str]) -> int:
    """Print the checks; 1 if any failed."""
    for line in notes:
        print(f"ℹ️  {line}")
    for line in warnings:
        print(f"⚠️  {line}")
    for line in failures:
        print(f"❌ {line}")
    print("❌ preflight failed" if failures else "✅ preflight passed", flush=True)
    return 1 if failures else 0


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--tag", required=True)
    parser.add_argument("--instance", default="")
    parser.add_argument("--port-offset", type=int, default=10000)
    parser.add_argument("--data-root", type=Path)
    parser.add_argument("--gates", default="")
    a = parser.parse_args(argv)
    try:
        instance = a.instance or default_instance(a.tag)
    except ReleaseError as e:
        print(f"❌ {e}", file=sys.stderr)
        return 1
    selected = [g.strip() for g in a.gates.split(",") if g.strip()] or sorted(DOCKER_GATES | TUTORIAL_GATES)
    data_root = instance_mod.data_root(instance, a.data_root)
    return report(*run(selected, instance, a.port_offset, data_root))


if __name__ == "__main__":
    sys.exit(main())
