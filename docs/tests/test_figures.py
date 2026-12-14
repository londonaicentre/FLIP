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

"""The committed figures are what ``scripts/figures.py`` draws, and every one of them is shown somewhere."""

from __future__ import annotations

import subprocess

from conftest import REPO_ROOT, load_script

figures = load_script("figures")


def test_committed_figures_match_the_generator() -> None:
    stale = [rel for rel, draw in figures.FIGURES.items() if (REPO_ROOT / rel).read_text() != draw().render()]
    assert not stale, f"redraw with `make -C docs figures` and commit: {stale}"


def test_every_figure_is_referenced() -> None:
    tracked = subprocess.run(
        ["git", "ls-files", "*.rst", "*.md"], cwd=REPO_ROOT, check=True, capture_output=True, text=True
    ).stdout.split()
    text = "\n".join((REPO_ROOT / p).read_text() for p in tracked)
    unused = [rel for rel in figures.FIGURES if rel.rsplit("/", 1)[1] not in text]
    assert not unused, f"figures no page or README shows: {unused}"
