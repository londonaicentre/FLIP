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
each writes the same JSON, markdown and HTML report with :func:`write_report`. What differs between
them is only how they reach the node.
"""

from __future__ import annotations

import html
import json
import subprocess
from collections import Counter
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


# The report as one page that needs nothing else: no script, font or image is fetched, so it opens on a host
# with no internet access and prints as it reads. Light and dark follow the reader's setting.
_PAGE_STYLE = """
:root { --bg: #f6f7f9; --surface: #fff; --ink: #1c2330; --muted: #5b6577; --line: #d9dee7;
  --pass: #1a7f4b; --fail: #c0362c; --warn: #9a6400; --idle: #5b6577; color-scheme: light dark; }
@media (prefers-color-scheme: dark) { :root { --bg: #14171d; --surface: #1c2028; --ink: #e8ebf0; --muted: #9aa4b5;
  --line: #313846; --pass: #4cc38a; --fail: #f2766b; --warn: #e0a83a; --idle: #9aa4b5; } }
body { margin: 0; background: var(--bg); color: var(--ink); }
body { font: 15px/1.5 system-ui, -apple-system, "Segoe UI", sans-serif; }
main { max-width: 980px; margin: 0 auto; padding: 32px 16px 64px; display: flex; flex-direction: column; gap: 28px; }
header, section { display: flex; flex-direction: column; gap: 10px; }
h1 { font-size: 24px; margin: 0; text-wrap: balance; }
h2 { font-size: 13px; margin: 0; color: var(--muted); text-transform: uppercase; letter-spacing: 0.06em; }
p, ul, dl, dd { margin: 0; }
.verdict { display: flex; flex-wrap: wrap; align-items: baseline; gap: 12px; color: var(--muted); }
.verdict strong { font-size: 18px; padding: 2px 12px; border-radius: 6px; color: var(--surface); }
.card { background: var(--surface); border: 1px solid var(--line); border-radius: 8px; overflow-x: auto; }
dl { display: grid; grid-template-columns: max-content 1fr; gap: 6px 20px; padding: 14px 16px; }
dt { color: var(--muted); }
dd, td { overflow-wrap: anywhere; }
dd ul { list-style: none; padding: 0; }
table { border-collapse: collapse; width: 100%; }
th, td { text-align: left; vertical-align: top; padding: 10px 14px; border-bottom: 1px solid var(--line); }
th { font-size: 12px; color: var(--muted); font-weight: 600; }
tr:last-child td { border-bottom: 0; }
td:first-child { border-left: 4px solid var(--tone); white-space: nowrap; font-weight: 600; color: var(--tone); }
td:nth-child(2) { font-weight: 600; min-width: 11em; }
td ul { padding-left: 1.1em; color: var(--muted); }
.refs { color: var(--muted); font-size: 13px; }
.limits { padding: 14px 16px 14px 34px; display: flex; flex-direction: column; gap: 8px; }
.pass { --tone: var(--pass); } .fail, .error { --tone: var(--fail); } .warn, .pending { --tone: var(--warn); }
.skipped { --tone: var(--idle); }
.verdict strong { background: var(--tone); }
@media print { body { background: #fff; } main { padding: 0; } .card { border-color: #bbb; } }
"""
_STATUS_WORDS = {Status.ERROR: "could not run"}


def _page(
    title: str, checks: list[Check], started: str, finished: str, identity: Mapping[str, object], limits: Sequence[str]
) -> str:
    """The report as a self-contained HTML page. Everything a check wrote is escaped: details quote container output."""
    e = html.escape

    def word(status: Status) -> str:
        return _STATUS_WORDS.get(status, status.value)

    def items(lines: Sequence[str]) -> str:
        return "<ul>" + "".join(f"<li>{e(' '.join(line.split()))}</li>" for line in lines) + "</ul>"

    def value(v: object) -> str:
        return items([f"{k} {x}" for k, x in v.items()]) if isinstance(v, dict) else e(str(v))

    counts = Counter(c.status for c in checks)
    tally = ", ".join(f"{counts[s]} {word(s)}" for s in Status if counts[s])
    verdict = {0: "pass", 1: "fail", 2: "error"}[exit_code(checks)]
    about = "".join(f"<dt>{e(k.replace('_', ' '))}</dt><dd>{value(v)}</dd>" for k, v in identity.items())
    cited = any(c.refs for c in checks)
    rows = "".join(
        f'<tr class="{c.status.value}"><td>{e(word(c.status))}</td><td>{e(c.name)}</td>'
        f"<td>{e(c.detail)}{items(c.hints) if c.hints else ''}</td>"
        + (f'<td class="refs">{e(", ".join(c.refs))}</td>' if cited else "")
        + "</tr>"
        for c in checks
    )
    not_shown = (
        f'<section><h2>Not covered</h2><div class="card limits">{items(limits)}</div></section>' if limits else ""
    )
    return (
        f'<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">'
        f'<meta name="viewport" content="width=device-width, initial-scale=1"><title>{e(title)}</title>'
        f"<style>{_PAGE_STYLE}</style></head><body><main>\n"
        f'<header><h1>{e(title)}</h1><p class="verdict {verdict}"><strong>{_headline(checks)}</strong>'
        f"<span>{e(tally)}</span><span>{e(started)} to {e(finished)}</span></p></header>\n"
        f'<section><h2>What was checked</h2><dl class="card">{about}</dl></section>\n'
        f'<section><h2>Checks</h2><div class="card"><table><thead><tr><th>Result</th><th>Check</th><th>Detail</th>'
        f"{'<th>Tests</th>' if cited else ''}</tr></thead><tbody>{rows}</tbody></table></div></section>\n"
        f"{not_shown}\n</main></body></html>\n"
    )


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
    """Write ``<stem>`` as ``.json``, ``.md`` and ``.html``, and ``<latest>`` as ``.md`` and ``.html``, under ``out``.

    Returns the markdown path.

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
    page = _page(title, checks, started, finished, identity, not_covered)
    for name in (stem, latest):
        (out / f"{name}.html").write_text(page)
    return path
