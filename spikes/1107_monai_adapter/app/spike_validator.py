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

"""A stand-in for the seal analyser (FLIP#1114), used by both arms of the FLIP#1107 spike.

The spike asks *where* a validator can run and *what it sees*, not what the real allowlist should
contain. So the policy here is deliberately small: a handful of denied modules, builtins and ``os``
calls. What it does have to get right is the input:

- the **merged** config of each workflow: every config file plus FLIP's overrides, as the
  ``ConfigWorkflow``'s parser holds them after construction and before ``initialize()``;
- with ``%`` macros **expanded**, because MONAI expands them inside ``parse()``, after this point, and
  a macro can pull content from another file (``%/path/file.json#id``). Expansion here only reads
  files under the bundle's ``configs/`` directory. MONAI's own expansion reads any path, resolved
  against the process's working directory.

``validate`` returns a report, plus snapshots of what it checked, so ``drift`` can list every id
that changed between validation and execution.
"""

from __future__ import annotations

import ast
import re
from copy import deepcopy
from pathlib import Path
from typing import Any

import spike_guards
from monai.bundle import ConfigParser

DENIED_MODULES = {"subprocess", "socket", "pickle", "ctypes", "shutil", "runpy", "importlib", "pydoc", "urllib", "http"}
DENIED_MODULES |= {"requests", "builtins", "sys"}
DENIED_NAMES = {
    "__import__",
    "eval",
    "exec",
    "compile",
    "open",
    "getattr",
    "setattr",
    "globals",
    "locals",
    "breakpoint",
}
_REFERENCE = re.compile(r"@[\w#:]+")
DENIED_OS_CALLS = {"system", "popen", "remove", "unlink", "rmdir", "removedirs", "rename", "putenv", "kill", "fork"}


class BundleRejected(ValueError):
    """The bundle's merged config failed the spike policy."""


def _expand_macros(node: Any, root: dict, configs_dir: Path) -> Any:
    if isinstance(node, dict):
        return {k: _expand_macros(v, root, configs_dir) for k, v in node.items()}
    if isinstance(node, list):
        return [_expand_macros(v, root, configs_dir) for v in node]
    if isinstance(node, str) and node.startswith("%"):
        path, ids = ConfigParser.split_path_id(node[1:])
        if not path:
            return deepcopy(ConfigParser(config=root)[ids])
        source = (configs_dir / path).resolve()
        if not source.is_relative_to(configs_dir.resolve()):
            raise BundleRejected(f"macro {node!r} reads {source}, outside the bundle's configs/")
        return deepcopy(ConfigParser(config=ConfigParser.load_config_file(source))[ids])
    return node


def _check_expression(expression: str) -> None:
    # MONAI swaps each @id reference for a lookup before eval(); a placeholder name parses the same way.
    try:
        tree = ast.parse(_REFERENCE.sub("_ref", expression))
    except SyntaxError as e:
        raise BundleRejected(f"expression does not parse: ${expression}") from e
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            modules = [node.module or ""] if isinstance(node, ast.ImportFrom) else [a.name for a in node.names]
            if any(m.split(".")[0] in DENIED_MODULES for m in modules):
                raise BundleRejected(f"expression imports a denied module: ${expression}")
        elif isinstance(node, ast.Name) and node.id in DENIED_NAMES:
            raise BundleRejected(f"expression uses {node.id}: ${expression}")
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("__"):
                raise BundleRejected(f"expression reaches a dunder attribute: ${expression}")
            if isinstance(node.value, ast.Name) and node.value.id == "os" and node.attr in DENIED_OS_CALLS:
                raise BundleRejected(f"expression calls os.{node.attr}: ${expression}")
            if isinstance(node.value, ast.Name) and node.value.id in DENIED_MODULES:
                raise BundleRejected(f"expression uses {node.value.id}.{node.attr}: ${expression}")


def _walk(node: Any, targets: list[str], expressions: list[str]) -> None:
    if isinstance(node, dict):
        target = node.get("_target_")
        if isinstance(target, str):
            targets.append(target)
        for value in node.values():
            _walk(value, targets, expressions)
    elif isinstance(node, list):
        for value in node:
            _walk(value, targets, expressions)
    elif isinstance(node, str) and node.startswith("$"):
        expressions.append(node[1:])


def validate(parsers: dict[str, ConfigParser], bundle_root: str, overrides: dict[str, Any]) -> dict[str, Any]:
    """Check every workflow's merged config before anything in it is instantiated or evaluated.

    Args:
        parsers: workflow name to the parser of a constructed, not yet initialized, ``ConfigWorkflow``.
        bundle_root: the bundle directory; macros may only read under its ``configs/``.
        overrides: FLIP's overrides, used to prove the validator saw them.

    Returns:
        The report for ``spike_guards.write_report``, with the expanded configs under ``_snapshots``.

    Raises:
        BundleRejected: a ``_target_``, expression or macro breaks the spike policy.
    """
    configs_dir = Path(bundle_root) / "configs"
    report: dict[str, Any] = {"_snapshots": {}}
    for name, parser in parsers.items():
        merged = _expand_macros(parser.get(), parser.get(), configs_dir)
        targets: list[str] = []
        expressions: list[str] = []
        _walk(merged, targets, expressions)
        for target in targets:
            if target.split(".")[0] in DENIED_MODULES or target.startswith("os."):
                raise BundleRejected(f"_target_ {target!r} is denied")
        for expression in expressions:
            _check_expression(expression)
        checked = ConfigParser(config=merged)
        report[name] = {
            "targets": len(targets),
            "expressions": len(expressions),
            "overrides_seen": all(checked.get(k) == v for k, v in overrides.items()),
            "checkpoint_loaders_seen": sum("CheckpointLoader" in t for t in targets),
            "trainer_seen": "train#trainer" in checked,
        }
        report["_snapshots"][name] = merged
    report["execution_when_validated"] = spike_guards.counts()
    return report


def _flatten(node: Any, prefix: str = "") -> dict[str, str]:
    if isinstance(node, dict):
        return {k: v for key, value in node.items() for k, v in _flatten(value, f"{prefix}#{key}").items()}
    if isinstance(node, list):
        return {k: v for i, value in enumerate(node) for k, v in _flatten(value, f"{prefix}#{i}").items()}
    # parse() rewrites the legacy "#" separator in references to "::"; that is not a change of meaning.
    return {prefix.lstrip("#"): repr(node).replace("::", "#")}


def drift(snapshots: dict[str, Any], parsers: dict[str, ConfigParser]) -> dict[str, list[str]]:
    """Ids whose value differs between what ``validate`` checked and what the workflow now holds."""
    result = {}
    for name, parser in parsers.items():
        before, after = _flatten(snapshots[name]), _flatten(parser.get())
        result[name] = sorted(k for k in before.keys() | after.keys() if before.get(k) != after.get(k))
    return result
