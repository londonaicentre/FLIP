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
"""Unit tests for trust/deploy/scripts/trust_checks.py — the one result type and report.

Usage:
    uv run --no-config trust/deploy/scripts/tests/test_trust_checks.py
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import trust_checks as tc  # noqa: E402
from trust_checks import Check, Status  # noqa: E402

PASS = 0
FAIL = 0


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


def _report(checks: list[Check]) -> tuple[dict, str, str]:
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "reports"
        path = tc.write_report(
            checks,
            out,
            stem="selftest-nvflare-20261125T100000Z",
            latest="latest-nvflare",
            title="Node self-test: nvflare",
            started="2026-11-25T10:00:00Z",
            finished="2026-11-25T10:05:00Z",
            backend="nvflare",
        )
        return (
            json.loads(path.with_suffix(".json").read_text()),
            path.read_text(),
            (out / "latest-nvflare.md").read_text(),
        )


def test_warnings_and_skips_do_not_fail_a_run() -> None:
    checks = [Check("a", Status.PASS), Check("b", Status.WARN, "open"), Check("c", Status.SKIPPED, "no data")]
    _assert(tc.exit_code(checks) == 0, "pass + warn + skipped exits 0")
    _assert(all(c.ok for c in checks), "each of them is ok")


def test_a_failure_or_a_pending_check_exits_1() -> None:
    _assert(tc.exit_code([Check("a", Status.PASS), Check("b", Status.FAIL)]) == 1, "a failure exits 1")
    _assert(tc.exit_code([Check("a", Status.PENDING)]) == 1, "a pending check exits 1")
    _assert(tc.exit_code([]) == 1, "a run with no checks is not a pass")


def test_a_check_that_could_not_run_is_neither_pass_nor_fail() -> None:
    def broken() -> Check:
        raise TimeoutError("kubectl did not answer")

    check = tc.run("release ready", broken)
    _assert(check.status is Status.ERROR and not check.ok, "a check that raises is ERROR")
    _assert("TimeoutError: kubectl did not answer" in check.detail, "its detail names what went wrong", check.detail)
    _assert(tc.exit_code([Check("a", Status.PASS), check]) == 2, "with nothing failed, it exits 2")
    _assert(tc.exit_code([Check("a", Status.FAIL), check]) == 1, "a real failure still exits 1")
    _assert(
        tc.run("x", lambda: Check("x", Status.PASS)).status is Status.PASS, "a check that returns is passed through"
    )


def test_equal_checks_are_equal_whatever_sequence_the_caller_passed() -> None:
    listed = Check("a", Status.WARN, "d", hints=["ask IT"], refs=["SATRE 2.2.11"])
    tupled = Check("a", Status.WARN, "d", hints=("ask IT",), refs=("SATRE 2.2.11",))
    _assert(listed == tupled, "a check built with lists equals one built with tuples")
    _assert(len({listed, tupled}) == 1, "and both hash")


def test_report_json_shape_is_pinned() -> None:
    checks = [
        Check("hub reachable", Status.PASS, "200"),
        Check(
            "undeclared destinations blocked", Status.WARN, "example.com:443 answered", ("ask IT",), ("SATRE 2.2.11",)
        ),
    ]
    report, _, _ = _report(checks)
    _assert(
        list(report) == ["backend", "checker", "started", "finished", "ok", "checks"],
        "top-level keys",
        str(list(report)),
    )
    _assert(report["ok"] is True, "a run with only a warning is ok")
    _assert(
        report["checks"][0] == {"name": "hub reachable", "ok": True, "status": "pass", "detail": "200"},
        "a plain row keeps name, ok and detail, and gains status",
        str(report["checks"][0]),
    )
    _assert(
        report["checks"][1]["hints"] == ["ask IT"] and report["checks"][1]["refs"] == ["SATRE 2.2.11"],
        "hints and refs appear only on rows that have them",
    )


def test_markdown_shows_each_status_and_the_headline() -> None:
    _, md, latest = _report(
        [Check("a | b", Status.PASS, "line one\nline two"), Check("c", Status.ERROR, "could not run")]
    )
    _assert("COULD NOT RUN · 2026-11-25T10:00:00Z → 2026-11-25T10:05:00Z" in md, "headline says the run could not run")
    _assert("| ✅ | a \\| b | line one line two |\n" in md, "a cell escapes pipes and folds line breaks", md)
    _assert("| 💥 | c | could not run |\n" in md, "the could-not-run row has its own glyph")
    _assert(latest == md, "latest-<name>.md is the same report")
    _, cited, _ = _report([Check("a", Status.PASS), Check("b", Status.WARN, "open", refs=("SATRE 2.2.11",))])
    _assert("| | Check | Detail | Tests |" in cited, "a report with a cited row gains the Tests column")
    _assert("| ✅ | a |  |  |" in cited and "| ⚠️ | b | open | SATRE 2.2.11 |" in cited, "every row fills it", cited)
    _, failed, _ = _report([Check("a", Status.FAIL)])
    _assert("FAILED ·" in failed, "a failure is headlined FAILED")


def test_the_report_says_what_was_checked_and_what_a_pass_does_not_show() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        path = tc.write_report(
            [Check("a", Status.PASS)],
            Path(tmp),
            stem="node",
            latest="latest",
            title="Trust node check",
            started="2026-12-03T10:00:00Z",
            finished="2026-12-03T10:05:00Z",
            not_covered=["two hosts were tried:\na sample"],
            kit="Trust_9",
            release="",
            images={"trust-api": "ghcr.io/x/trust-api:v1"},
        )
        report, md = json.loads(path.with_suffix(".json").read_text()), path.read_text()
    _assert(
        list(report) == ["kit", "images", "checker", "started", "finished", "ok", "checks", "not_covered"],
        "identity first, an empty value left out, the limits last",
        str(list(report)),
    )
    _assert(bool(report["checker"]), "the report names the version of the checks that wrote it")
    _assert("- kit: Trust_9\n- images: trust-api ghcr.io/x/trust-api:v1\n- checker: " in md, "the markdown too", md)
    _assert(md.endswith("## Not covered\n\n- two hosts were tried: a sample\n"), "the limits close the markdown", md)
    _, plain, _ = _report([Check("a", Status.PASS)])
    _assert("Not covered" not in plain, "a report with no stated limit has no such section")
    _assert(tc.checker_version() == tc.checker_version() != "", "the version is stable within a run")


def test_the_report_is_also_one_html_page_that_fetches_nothing_and_escapes_what_checks_wrote() -> None:
    checks = [
        Check("health", Status.PASS, "ok"),
        Check(
            "log <b>", Status.FAIL, 'said <script>alert("x")</script> & left', hints=["restart <it>"], refs=("SR-1",)
        ),
        Check("probe", Status.ERROR, "could not run: boom"),
    ]
    with tempfile.TemporaryDirectory() as tmp:
        path = tc.write_report(
            checks,
            Path(tmp),
            stem="node",
            latest="latest",
            title="Trust node check: <X>",
            started="2026-12-03T10:00:00Z",
            finished="2026-12-03T10:05:00Z",
            not_covered=["two hosts\nwere tried"],
            kit="Trust_9",
            images={"trust-api": "ghcr.io/x/trust-api:v1"},
        )
        page = path.with_suffix(".html").read_text()
        _assert((Path(tmp) / "latest.html").read_text() == page, "latest-<name>.html is the same page")
    _assert("<script" not in page and "&lt;script&gt;" in page, "a detail is text, never markup")
    _assert(
        "log &lt;b&gt;" in page and "restart &lt;it&gt;" in page and "&lt;X&gt;" in page,
        "names, hints and the title too",
    )
    _assert("http://" not in page and "https://" not in page and "src=" not in page, "the page fetches nothing")
    _assert("COULD NOT RUN" not in page and ">FAILED<" in page, "a failure heads the page over a check that broke")
    _assert("1 pass, 1 fail, 1 could not run" in page, "the tally names each status that occurred", page[:900])
    _assert("<dt>kit</dt><dd>Trust_9</dd>" in page and "trust-api ghcr.io/x/trust-api:v1" in page, "identity heads it")
    _assert("<li>two hosts were tried</li>" in page and "SR-1" in page, "limits and requirement references are there")
    _, plain, _ = _report([Check("a", Status.PASS)])
    _assert("Not covered" not in plain, "no limits, no section")


def test_only_a_row_that_ran_states_its_limits_and_each_limit_once() -> None:
    limits = {"a": ("shared", "only a"), "b": ("shared",), "c": ("only c",), "d": ("only d",)}
    checks = [
        Check("a", Status.PASS),
        Check("b", Status.WARN),
        Check("c", Status.PENDING),
        Check("d", Status.SKIPPED),
        Check("unlisted", Status.FAIL),
    ]
    said = tc.not_covered(checks, limits)
    _assert(said == ["shared", "only a"], "rows that ran, in row order, a shared limit once", str(said))
    _assert(tc.not_covered([Check("c", Status.ERROR)], limits) == [], "a row that could not run states none")


def main() -> None:
    test_warnings_and_skips_do_not_fail_a_run()
    test_a_failure_or_a_pending_check_exits_1()
    test_a_check_that_could_not_run_is_neither_pass_nor_fail()
    test_equal_checks_are_equal_whatever_sequence_the_caller_passed()
    test_report_json_shape_is_pinned()
    test_markdown_shows_each_status_and_the_headline()
    test_the_report_says_what_was_checked_and_what_a_pass_does_not_show()
    test_only_a_row_that_ran_states_its_limits_and_each_limit_once()
    test_the_report_is_also_one_html_page_that_fetches_nothing_and_escapes_what_checks_wrote()
    print("—")
    print(f"PASS={PASS}  FAIL={FAIL}")
    sys.exit(0 if FAIL == 0 else 1)


if __name__ == "__main__":
    main()
