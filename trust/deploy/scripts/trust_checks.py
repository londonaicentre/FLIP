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
"""One result type and one report for every check of a trust node (FLIP#2075, stdlib only).

The onboarding checklist and the self-tests each say what they found with a :class:`Check`, and
each writes the same JSON and markdown report with :func:`write_report`. What differs between
them is only how they reach the node.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path


class Status(Enum):
    PASS = "pass"
    FAIL = "fail"
    WARN = "warn"  # worth the operator's attention; never fails a run
    SKIPPED = "skipped"  # nothing to check here, and the detail says why
    PENDING = "pending"  # waits on an earlier check, typically the kit file
    ERROR = "error"  # the check could not run, so it says nothing about the node

    @property
    def glyph(self) -> str:
        return _GLYPHS[self]


_GLYPHS = {
    Status.PASS: "✅",
    Status.FAIL: "❌",
    Status.WARN: "⚠️",
    Status.SKIPPED: "⏭️",
    Status.PENDING: "⏳",
    Status.ERROR: "💥",
}
# A run is ready when nothing failed or is still pending (exit 1), and nothing could not run (exit 2).
_NOT_READY = (Status.FAIL, Status.PENDING)
_BLOCKING = (*_NOT_READY, Status.ERROR)


@dataclass(frozen=True)
class Check:
    """One row of a report."""

    name: str
    status: Status
    detail: str = ""
    hints: Sequence[str] = ()  # what the operator can do about it
    refs: Sequence[str] = ()  # the requirements the check tests, e.g. "SATRE 2.2.11"

    def __post_init__(self) -> None:
        # Callers pass lists; tuples keep two equal checks equal, and a check hashable.
        object.__setattr__(self, "hints", tuple(self.hints))
        object.__setattr__(self, "refs", tuple(self.refs))

    @property
    def ok(self) -> bool:
        """Whether this row lets a run be ready: a warning and a skip do, so read ``status`` for "passed"."""
        return self.status not in _BLOCKING


def passed(name: str, detail: str = "") -> Check:
    return Check(name, Status.PASS, detail)


def failed(name: str, detail: str = "") -> Check:
    return Check(name, Status.FAIL, detail)


def verdict(name: str, ok: bool, detail: str = "") -> Check:
    """Pass or fail on a condition, for a check whose detail reads the same either way."""
    return Check(name, Status.PASS if ok else Status.FAIL, detail)


def skipped(name: str, reason: str) -> Check:
    return Check(name, Status.SKIPPED, reason)


def run(name: str, check: Callable[[], Check]) -> Check:
    """Run one check; one that raises could not run, which is neither a pass nor a fail."""
    try:
        return check()
    except Exception as error:  # noqa: BLE001 — any failure of the check itself is the finding
        return could_not_run(name, error)


def could_not_run(name: str, error: Exception) -> Check:
    return Check(name, Status.ERROR, f"could not run: {type(error).__name__}: {error}")


def exit_code(checks: list[Check]) -> int:
    """0 ready; 1 a check failed or is pending, or none ran; 2 nothing failed but a check could not run."""
    statuses = {c.status for c in checks}
    if not checks or statuses & set(_NOT_READY):
        return 1
    return 2 if Status.ERROR in statuses else 0


def not_covered(checks: list[Check], limits: Mapping[str, Sequence[str]]) -> list[str]:
    """What this run's rows do not show: the stated limits of each row that ran, each said once.

    ``limits`` is keyed by row name. A row that was skipped, is pending or could not run adds nothing: it
    showed nothing a reader could take for more than it is.
    """
    ran = (Status.PASS, Status.WARN, Status.FAIL)
    lines = (line for check in checks if check.status in ran for line in limits.get(check.name, ()))
    return list(dict.fromkeys(lines))


def _cell(text: str) -> str:
    """Text safe inside one markdown table cell: pipes escaped, line breaks folded to spaces."""
    return " ".join(text.split()).replace("|", "\\|")


def _headline(checks: list[Check]) -> str:
    return {0: "PASSED", 1: "FAILED", 2: "COULD NOT RUN"}[exit_code(checks)]


def as_dict(check: Check) -> dict:
    row: dict = {"name": check.name, "ok": check.ok, "status": check.status.value, "detail": check.detail}
    if check.hints:
        row["hints"] = list(check.hints)
    if check.refs:
        row["refs"] = list(check.refs)
    return row


def checker_version() -> str:
    """The checkout these checks ran from, as `git describe` names it; "unknown" outside a git checkout."""
    command = ["git", "-C", str(Path(__file__).resolve().parent), "describe", "--tags", "--always", "--dirty"]
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"
    return result.stdout.strip() if result.returncode == 0 and result.stdout.strip() else "unknown"


def _identity_line(key: str, value: object) -> str:
    if isinstance(value, dict):
        value = ", ".join(f"{k} {v}" for k, v in value.items())
    return f"- {key.replace('_', ' ')}: {' '.join(str(value).split())}"


def write_report(
    checks: list[Check],
    out: Path,
    *,
    stem: str,
    latest: str,
    title: str,
    started: str,
    finished: str,
    not_covered: Sequence[str] = (),
    **meta: object,
) -> Path:
    """Write ``<stem>.json``, ``<stem>.md`` and ``<latest>.md`` under ``out``; return the markdown path.

    ``meta`` is what identifies the run: which node (``kit``, ``shape``, ``backend``) and what it runs. It goes
    first in the JSON and heads the markdown, with the version of the checks themselves, so a report can be read
    by someone who was not there. A value left empty is left out. ``not_covered`` says what a pass does not show.
    """
    identity = {**{k: v for k, v in meta.items() if v}, "checker": checker_version()}
    report = {
        **identity,
        "started": started,
        "finished": finished,
        "ok": exit_code(checks) == 0,
        "checks": [as_dict(c) for c in checks],
        **({"not_covered": list(not_covered)} if not_covered else {}),
    }
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{stem}.json").write_text(json.dumps(report, indent=2) + "\n")
    # The last column names what a row tests, and is left out of a report where no row says.
    cited = any(c.refs for c in checks)
    rows = "\n".join(
        f"| {c.status.glyph} | {_cell(c.name)} | {_cell(c.detail)} |"
        + (f" {_cell(', '.join(c.refs))} |" if cited else "")
        for c in checks
    )
    head = "| | Check | Detail | Tests |\n|---|---|---|---|" if cited else "| | Check | Detail |\n|---|---|---|"
    about = "\n".join(_identity_line(key, value) for key, value in identity.items())
    md = f"# {title}\n\n{_headline(checks)} · {started} → {finished}\n\n{about}\n\n{head}\n{rows}\n"
    if not_covered:
        md += "\n## Not covered\n\n" + "\n".join(f"- {' '.join(line.split())}" for line in not_covered) + "\n"
    path = out / f"{stem}.md"
    path.write_text(md)
    (out / f"{latest}.md").write_text(md)
    return path
