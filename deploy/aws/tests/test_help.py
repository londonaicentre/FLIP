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
"""`make help` lists every described target once, in a group, and marks the ones that change the hub (FLIP#2322)."""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

AWS_DIR = Path(__file__).resolve().parent.parent

pytestmark = pytest.mark.skipif(shutil.which("make") is None, reason="make is required")

DESCRIBED = re.compile(r"^([a-zA-Z0-9_-]+):.*?## *(.+)$", re.MULTILINE)
ROW = re.compile(r"^([! ]) (\S+) +(.+)$")


def _rows() -> dict[str, tuple[bool, str]]:
    """Each listed target: whether it is marked as changing the hub, and its printed description."""
    out = subprocess.run(["make", "-s", "-C", str(AWS_DIR), "help"], capture_output=True, text=True, check=True)
    rows: dict[str, tuple[bool, str]] = {}
    for line in out.stdout.splitlines():
        match = ROW.match(line)
        if match:
            mark, target, description = match.groups()
            assert target not in rows, f"{target} is listed twice"
            rows[target] = (mark == "!", description)
    return rows


def test_every_described_target_is_listed_with_its_own_description():
    described = dict(DESCRIBED.findall((AWS_DIR / "Makefile").read_text()))
    rows = _rows()
    assert sorted(set(described) - set(rows)) == [], "described but in no help group (add it to a HELP_* list)"
    for target, (_, description) in rows.items():
        assert description == described.get(target), target


@pytest.mark.parametrize("target", ["apply", "destroy", "full-deploy", "deploy-centralhub", "delete-trust"])
def test_the_verbs_that_change_the_hub_are_marked(target):
    assert _rows()[target][0], target


@pytest.mark.parametrize("target", ["plan", "status", "lint", "help", "package-onprem-trust-kit"])
def test_read_only_verbs_are_not_marked(target):
    assert not _rows()[target][0], target
