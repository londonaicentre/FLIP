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

"""The suite's shared modules import without MONAI or torch.

``conftest.py`` imports ``tutorial_apps`` for every test in this suite, so a module-level MONAI import
there makes a missing torch fail the whole collection, including the tests that never touch a model
or a transform. The check runs in a fresh interpreter: this one has long since imported both.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent


def test_conftest_and_tutorial_apps_import_neither_monai_nor_torch() -> None:
    probe = (
        "import sys\n"
        "import conftest, tutorial_apps\n"
        "loaded = sorted(n for n in ('monai', 'torch') if n in sys.modules)\n"
        "assert not loaded, f'imported at module scope: {loaded}'\n"
    )
    result = subprocess.run([sys.executable, "-c", probe], cwd=TESTS_DIR, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
