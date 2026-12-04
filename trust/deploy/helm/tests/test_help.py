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
"""`make help` lists every described target once, in a group, with its aliases on its line (FLIP#2321)."""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

CHART_DIR = Path(__file__).resolve().parent.parent

pytestmark = pytest.mark.skipif(shutil.which("make") is None, reason="make is required")

DESCRIBED = re.compile(r"^([a-zA-Z0-9_-]+):.*?## (.+)$", re.MULTILINE)
ROW = re.compile(r"^  (\S+)(?: \(([^)]*)\))? +(.+)$")


def _help() -> dict[str, tuple[list[str], str]]:
    """Each listed target, with the aliases named beside it and the description printed for it."""
    out = subprocess.run(["make", "-s", "-C", str(CHART_DIR), "help"], capture_output=True, text=True, check=True)
    rows: dict[str, tuple[list[str], str]] = {}
    for line in out.stdout.splitlines():
        match = ROW.match(line)
        if match:
            target, aliases, description = match.groups()
            assert target not in rows, f"{target} is listed twice"
            rows[target] = ([a.strip() for a in aliases.split(",")] if aliases else [], description)
    return rows


def _described() -> dict[str, str]:
    """Every `## `-described target help can print: this Makefile's and its includes' (help greps them all)."""
    makefiles = [CHART_DIR / "Makefile"] + [
        CHART_DIR.parents[2] / "deploy" / f for f in ("env_mode.mk", "data_root.mk")
    ]
    return {t: d for f in makefiles for t, d in DESCRIBED.findall(f.read_text())}


def test_every_described_target_is_listed_or_named_as_an_alias():
    described = _described()
    rows = _help()
    aliases = {alias: target for target, (names, _) in rows.items() for alias in names}
    missing = sorted(set(described) - set(rows) - set(aliases))
    assert not missing, f"described but in no help group (add to a HELP_* list): {missing}"
    for target, (_, description) in rows.items():
        assert target in described, f"{target} is in a help group but has no ## description"
        assert description == described[target], target


def test_an_alias_is_a_rule_on_its_target():
    makefile = (CHART_DIR / "Makefile").read_text()
    for target, (aliases, _) in _help().items():
        for alias in aliases:
            assert re.search(rf"^{re.escape(alias)}: {re.escape(target)}(?:\s|$)", makefile, re.MULTILINE), (
                alias,
                target,
            )
