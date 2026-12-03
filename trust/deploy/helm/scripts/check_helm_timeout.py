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
#
"""Refuse a deploy whose ``HELM_TIMEOUT`` cannot outlast the pre-upgrade xnat-db dump hook (FLIP#2071).

Helm starts counting ``--timeout`` when it creates the hook's Job, and the hook then schedules, pulls two
images and takes the dump. The hook bounds itself — ``xnat.db.migrateDump.timeoutSeconds`` caps both of its
waits, and the Job's ``activeDeadlineSeconds`` adds ``JOB_ALLOWANCE_S`` on top — but Helm waiting less than
that stops waiting on a dump that is still running. The dump then finishes ``ok``, the scaler leaves
xnat-web at 0 because "the upgrade brings it back", and the upgrade has already failed: nothing does.

Reads the values files the Makefile passes to Helm, in the same order (later wins), and the one chart
default it needs. Standard library only, and no YAML parser: it follows plain indentation for the two keys
it reads, so it costs a deploy nothing to run and nothing to install.

Usage:
    check_helm_timeout.py --helm-timeout 45m --values values.yaml [--values k8s-trust-GSTT.yaml ...]

Exit codes: 0 Helm outlasts the hook (or the trust runs no such hook), 1 it does not.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

#: The Job's ``activeDeadlineSeconds`` is ``migrateDump.timeoutSeconds`` plus this (templates/xnat-db-migrate-job.yaml).
JOB_ALLOWANCE_S = 300
#: Scheduling and the hook's two image pulls happen before the scaler starts its own clock.
PULL_MARGIN_S = 180
#: The chart's own default, used when no values file names the key (trust/deploy/helm/values.yaml).
DEFAULT_TIMEOUT_S = 1800

_DURATION = re.compile(r"^(?:(\d+(?:\.\d+)?)h)?(?:(\d+(?:\.\d+)?)m)?(?:(\d+(?:\.\d+)?)s)?$")


def seconds(text: str) -> float | None:
    """A Helm duration (``30m``, ``1800s``, ``1h30m``) in seconds; None when it is not one."""
    text = text.strip()
    if not text:
        return None
    if text.replace(".", "", 1).isdigit():
        return float(text)
    match = _DURATION.match(text)
    if not match or not any(match.groups()):
        return None
    hours, minutes, secs = (float(group or 0) for group in match.groups())
    return hours * 3600 + minutes * 60 + secs


def read_values(files: list[str]) -> dict[str, str]:
    """The scalar values of the mappings this check reads, from ``files`` in order (later wins).

    Deliberately not a YAML parser: it tracks the indentation path and keeps the last scalar it saw for
    each path, which is all a values file needs for the two keys here.
    """
    found: dict[str, str] = {}
    for name in files:
        try:
            lines = Path(name).read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        stack: list[tuple[int, str]] = []
        for raw in lines:
            if raw.lstrip().startswith("#"):
                continue
            body = raw.split(" #", 1)[0].rstrip()
            if not body.strip() or ":" not in body:
                continue
            indent = len(body) - len(body.lstrip())
            key, _, value = body.strip().partition(":")
            key, value = key.strip().strip("\"'"), value.strip()
            while stack and stack[-1][0] >= indent:
                stack.pop()
            stack.append((indent, key))
            if value:
                found[".".join(part for _, part in stack)] = value.strip("\"'")
    return found


def hook_ceiling_s(values: dict[str, str]) -> int | None:
    """How long the dump hook can take, or None when these values render no such hook."""
    for key in ("xnat.enabled", "xnat.db.enabled", "xnat.db.persistence.enabled", "xnat.db.migrateDump.enabled"):
        if values.get(key, "true").lower() in {"false", "no", "off", "0"}:
            return None
    try:
        timeout = int(float(values.get("xnat.db.migrateDump.timeoutSeconds", DEFAULT_TIMEOUT_S)))
    except ValueError:
        timeout = DEFAULT_TIMEOUT_S
    return timeout + JOB_ALLOWANCE_S + PULL_MARGIN_S


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--helm-timeout", required=True, help="the HELM_TIMEOUT the deploy passes to helm, e.g. 45m")
    parser.add_argument("--values", action="append", default=[], help="a values file, in the order helm gets them")
    args = parser.parse_args(argv)

    helm_timeout = seconds(args.helm_timeout)
    if helm_timeout is None:
        print(
            f"❌ HELM_TIMEOUT='{args.helm_timeout}' is not a duration helm accepts (e.g. 45m, 2700s).", file=sys.stderr
        )
        return 1
    values = read_values(args.values)
    ceiling = hook_ceiling_s(values)
    if ceiling is None:
        print("✔ xnat.db.migrateDump is off: no dump hook to outlast.")
        return 0
    if helm_timeout >= ceiling:
        print(f"✔ HELM_TIMEOUT={args.helm_timeout} ({helm_timeout:.0f}s) outlasts the xnat-db dump hook ({ceiling}s).")
        return 0
    hook = values.get("xnat.db.migrateDump.timeoutSeconds", DEFAULT_TIMEOUT_S)
    print(
        f"❌ HELM_TIMEOUT={args.helm_timeout} ({helm_timeout:.0f}s) is shorter than the xnat-db dump hook can take "
        f"({ceiling}s = migrateDump.timeoutSeconds {hook}"
        f" + {JOB_ALLOWANCE_S}s for the Job's deadline + {PULL_MARGIN_S}s of pull margin).\n"
        "   Helm would stop waiting on a dump that is still running, leave xnat-web at 0, and fail the\n"
        "   upgrade with nothing to put the site back. Raise HELM_TIMEOUT (e.g. HELM_TIMEOUT=45m), or lower\n"
        "   xnat.db.migrateDump.timeoutSeconds if the database really does dump that fast.",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
