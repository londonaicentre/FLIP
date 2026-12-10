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
"""Fill a release's Acknowledgements section with the authors of the PRs its notes list (FLIP#2307).

Reads release notes on stdin and writes them to stdout. GitHub's generated changelog ends each PR line
with `by @<login> in <url>`; the distinct logins, bots left out, replace the template's placeholder under
the Acknowledgements heading, alphabetically. Notes with no such heading, placeholder or PR line pass
through unchanged.
"""

from __future__ import annotations

import re
import sys

PLACEHOLDER = "<!-- auto-populated by the release workflow -->"
HEADING = re.compile(r"^## .*Acknowledgements\s*$", re.MULTILINE)
AUTHOR = re.compile(r" by @([A-Za-z0-9-]+(?:\[bot\])?) in ")


def authors(notes: str) -> list[str]:
    """The distinct PR authors in the notes, bots left out, alphabetically."""
    return sorted({a for a in AUTHOR.findall(notes) if not a.endswith("[bot]")}, key=str.lower)


def fill(notes: str) -> str:
    """The notes with the Acknowledgements placeholder replaced by the PR authors."""
    heading = HEADING.search(notes)
    names = authors(notes)
    if not heading or not names:
        return notes
    at = notes.find(PLACEHOLDER, heading.end())
    if at < 0:
        return notes
    return notes[:at] + ", ".join(f"@{name}" for name in names) + notes[at + len(PLACEHOLDER) :]


if __name__ == "__main__":
    sys.stdout.write(fill(sys.stdin.read()))
