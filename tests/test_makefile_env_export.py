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
"""Every Makefile that loads an env file exports only the names that file assigns.

``export $(shell sed 's/=.*//' <file>)`` keeps every line that has no ``=`` whole, so each word of
a comment becomes an export name. Make exports a name nothing assigns as an empty string, which
then overrides a service's own ``env_file`` and defaults. The strict form below lists only the
``KEY`` of each ``KEY=value`` line.

Usage:
    python3 tests/test_makefile_env_export.py
"""

from __future__ import annotations

import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from make_dry_run import REPO, main  # noqa: E402

STRICT = r"sed -n 's/^[[:space:]]*\([A-Za-z_][A-Za-z0-9_]*\)=.*/\1/p'"
EXPORT_FROM_SED = re.compile(r"^\s*export\s+\$\(shell\s+sed\b")


def tracked_makefiles() -> list[str]:
    files = subprocess.run(["git", "ls-files", "-z"], cwd=REPO, check=True, capture_output=True, text=True).stdout
    return [f for f in files.split("\0") if re.search(r"(^|/)(GNU)?[Mm]akefile[^/]*$|\.mk$", f)]


class EnvExportForm(unittest.TestCase):
    def test_every_env_file_export_uses_the_strict_form(self) -> None:
        offenders = [
            f"{name}:{number}: {line.strip()}"
            for name in tracked_makefiles()
            for number, line in enumerate((REPO / name).read_text(encoding="utf-8").splitlines(), 1)
            if EXPORT_FROM_SED.match(line) and f"$(shell {STRICT} " not in line
        ]
        assert not offenders, f"use `export $(shell {STRICT} <file>)`:\n" + "\n".join(offenders)

    def test_the_strict_form_exports_assigned_names_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "env").write_text(
                "# Prose naming UNASSIGNED_PORT, which no line sets\n"
                "ASSIGNED=one\n"
                "  INDENTED=two\n"
                "export EXPORTED=three\n"
            )
            Path(tmp, "Makefile").write_text(
                f"include env\nexport $(shell {STRICT} env)\nshow:\n\t@env\n",
            )
            env = subprocess.run(["make", "-s", "show"], cwd=tmp, check=True, capture_output=True, text=True).stdout
        names = {line.split("=", 1)[0]: line.split("=", 1)[1] for line in env.splitlines() if "=" in line}
        assert (names["ASSIGNED"], names["INDENTED"], names["EXPORTED"]) == ("one", "two", "three"), names
        for word in ("UNASSIGNED_PORT", "Prose", "which", "#"):
            assert word not in names, f"{word} exported from a comment"


if __name__ == "__main__":
    main()
