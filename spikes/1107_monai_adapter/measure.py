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

"""Measure each arm's adapter against the FLIP#1107 exit criteria.

- **LOC**: logical lines, i.e. statements, without blank lines, comments or docstrings. It excludes the
  probe calls (``spike_guards``), which are spike instrumentation, not adapter code.
- **MONAI API**: what the file imports from ``monai``, and every attribute it reads on a MONAI object.
  Whether each one is public or internal is decided in the ADR, not here.

Usage: python measure.py <client.py> [<client.py> ...]
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

# Names the arms bind to MONAI objects, so an attribute read on them is a use of MONAI's API.
MONAI_OBJECTS = {"algo", "update", "trainer", "evaluator", "workflow", "workflows", "wf"}


def _is_probe(node: ast.stmt) -> bool:
    return "spike_guards" in ast.unparse(node) or "drift_after_initialize" in ast.unparse(node)


def logical_lines(tree: ast.Module) -> int:
    count = 0
    for node in ast.walk(tree):
        if not isinstance(node, ast.stmt) or _is_probe(node):
            continue
        is_docstring = isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
        if not is_docstring and not isinstance(node, (ast.Import, ast.ImportFrom)):
            count += 1
    return count


def monai_api(tree: ast.Module) -> tuple[list[str], list[str]]:
    imports = sorted(
        f"{n.module}.{a.name}"
        for n in ast.walk(tree)
        if isinstance(n, ast.ImportFrom) and (n.module or "").startswith("monai")
        for a in n.names
    )
    attributes = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Attribute):
            base = n.value
            while isinstance(base, (ast.Attribute, ast.Subscript)):
                base = base.value
            if isinstance(base, ast.Name) and base.id in MONAI_OBJECTS:
                attributes.add(ast.unparse(n))
    return imports, sorted(attributes)


def main() -> int:
    for arg in sys.argv[1:]:
        tree = ast.parse(Path(arg).read_text())
        imports, attributes = monai_api(tree)
        print(f"{arg}\n  logical lines: {logical_lines(tree)}")
        print(f"  monai imports ({len(imports)}): {', '.join(imports)}")
        print(f"  monai attributes ({len(attributes)}):")
        for a in attributes:
            print(f"    {a}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
