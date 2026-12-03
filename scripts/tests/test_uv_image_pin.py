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
"""Every image that copies uv in takes the same pinned release (FLIP#2301).

``uv:latest`` made two builds of one commit differ: a release instance's FL images were not the ones CI built.
Stdlib only: CI runs each file under scripts/tests/ with plain ``python``.
"""

import re
import subprocess
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
UV_COPY = re.compile(r"^COPY --from=ghcr\.io/astral-sh/uv:(\S+)", re.M)


class UvImagePin(unittest.TestCase):
    def test_uv_is_pinned_to_one_release_everywhere(self):
        files = subprocess.run(
            ["git", "ls-files", "*Dockerfile*"], cwd=REPO, capture_output=True, text=True, check=True
        ).stdout.split()
        tags = {f: tag for f in files for tag in UV_COPY.findall((REPO / f).read_text())}
        assert tags, "no Dockerfile copies uv in; the pattern no longer matches"
        assert "latest" not in tags.values(), [f for f, t in tags.items() if t == "latest"]
        assert len(set(tags.values())) == 1, tags


if __name__ == "__main__":
    unittest.main(verbosity=1)
