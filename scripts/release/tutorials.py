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
"""Run the FLARE tutorials a few at a time for ``release-gates`` (FLIP#2298).

``python3 scripts/release/tutorials.py [--jobs 2] [--times <tutorials-nvflare.json>] [--log-dir <dir>]``

Each tutorial runs as ``run-all-tutorials`` runs it (``make -C <dir> run``, access-controlled data allowed to be
absent), with its own simulator workspace under ``/tmp/nvflare/<name>``: what a tutorial's Makefile sets with ``?=``
(``WORKSPACE``, ``RESULTS``) is taken out of the environment it inherits, so a value exported in the operator's shell
cannot point two of them at one workspace. One tutorial uses about a third of the
release host's GPU, so two at a time roughly halves the gate. They start longest first, by the times in an earlier
result, and a failure starts no more. Each one's output is printed in one block when it ends, between the lines the
gate's metrics read: ``🚀 Running FLARE tutorial <name>``, then ``❌ tutorial <name> failed`` if it did, then
``⏱️ tutorial <name> took <n> s``. With ``--log-dir``, each tutorial's output also goes to ``<dir>/<name>.log`` as it
runs, so a tutorial that hangs or a run that is stopped still leaves its output.

Flower's tutorials are not run this way: they share ``~/.flwr`` and one local SuperLink.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
TUTORIALS = REPO / "fl-tutorials" / "nvflare"


def tutorial_dirs(root: Path = TUTORIALS) -> list[Path]:
    """Every ``<category>/<name>/`` that carries a ``.env.app``, as ``fl-tutorials/nvflare/Makefile`` finds them."""
    return sorted(p.parent for p in root.glob("*/*/.env.app"))


def longest_first(dirs: list[Path], times: dict[str, float]) -> list[Path]:
    """Known times longest first, then the tutorials with no time yet in their usual order (they may be long)."""
    unknown = [d for d in dirs if d.name not in times]
    known = sorted((d for d in dirs if d.name in times), key=lambda d: -times[d.name])
    return unknown + known


def earlier_times(result: Path | None) -> dict[str, float]:
    """Seconds per tutorial from an earlier ``tutorials-nvflare.json``; nothing if there is none."""
    if not result or not result.exists():
        return {}
    runs = json.loads(result.read_text()).get("metrics", {}).get("tutorials", [])
    return {r["name"]: r["seconds"] for r in runs if "seconds" in r}


def own_settings(directory: Path) -> set[str]:
    """The variables a tutorial's Makefile defaults with ``?=``, which an inherited environment would override."""
    makefile = directory / "Makefile"
    return (
        set(re.findall(r"^([A-Za-z_][A-Za-z0-9_]*)\s*\?=", makefile.read_text(), re.M)) if makefile.exists() else set()
    )


def run_one(directory: Path, env: dict[str, str], log_dir: Path | None = None) -> tuple[int, str, int]:
    """Run one tutorial; its exit code, output and seconds. Its output goes to ``log_dir/<name>.log`` as it comes."""
    start = time.monotonic()
    env = {k: v for k, v in env.items() if k not in own_settings(directory)}
    lines = []
    log = (log_dir / f"{directory.name}.log").open("w") if log_dir else None
    try:
        with subprocess.Popen(
            ["make", "--no-print-directory", "-C", str(directory), "run"],
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        ) as proc:
            for line in proc.stdout:
                lines.append(line)
                if log:
                    log.write(line)
                    log.flush()
    finally:
        if log:
            log.close()
    return proc.returncode, "".join(lines), round(time.monotonic() - start)


def run_all(dirs: list[Path], jobs: int, env: dict[str, str], log_dir: Path | None = None) -> int:
    """Run the tutorials ``jobs`` at a time and print each block as it ends; 1 if any failed."""
    failed = False
    pending = list(dirs)
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        running: dict[Future, Path] = {}
        while pending or running:
            while pending and not failed and len(running) < jobs:
                d = pending.pop(0)
                running[pool.submit(run_one, d, env, log_dir)] = d
            if not running:
                break
            done, _ = wait(running, return_when=FIRST_COMPLETED)
            for future in done:
                d = running.pop(future)
                code, output, seconds = future.result()
                print(f"🚀 Running FLARE tutorial {d.name}")
                sys.stdout.write(output if output.endswith("\n") or not output else output + "\n")
                if code:
                    print(f"❌ tutorial {d.name} failed")
                print(f"⏱️ tutorial {d.name} took {seconds} s", flush=True)
                failed = failed or bool(code)
    for d in pending:
        print(f"⏭️ tutorial {d.name} not started: an earlier tutorial failed")
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--jobs", type=int, default=2)
    parser.add_argument("--times", type=Path, help="an earlier tutorials-nvflare.json, to start the longest first")
    parser.add_argument("--log-dir", type=Path, help="write each tutorial's output to <dir>/<name>.log as it runs")
    a = parser.parse_args(argv)
    if a.jobs < 1:
        print("❌ --jobs must be 1 or more", file=sys.stderr)
        return 2
    dirs = longest_first(tutorial_dirs(), earlier_times(a.times))
    env = {**os.environ, "TUTORIAL_SKIP_RESTRICTED_IF_ABSENT": "1"}
    if a.log_dir:
        a.log_dir.mkdir(parents=True, exist_ok=True)
    print(f"🧪 {len(dirs)} FLARE tutorials, {a.jobs} at a time", flush=True)
    return run_all(dirs, a.jobs, env, a.log_dir)


if __name__ == "__main__":
    sys.exit(main())
