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

"""Write a FLARE kit's files that carry this deployment's own values, before FLARE starts.

    python -m flip.nvflare.site_config <kit dir>     # the dir holding the kit's local/ and startup/

Run by the fl-client's init step and the fl-server's entrypoint. A kit carries NVFLARE's defaults as
``local/<name>.json.default``, the same for every deployment. The values that differ per deployment come
from the environment, are set in the parsed default and written as ``local/<name>.json``, which NVFLARE
reads in preference:

- ``LOG_LEVEL`` (default ``INFO``, any name ``logging`` knows): the root logger's level in ``log_config.json``.
- ``NUM_AVAILABLE_GPUS`` (default 1) and ``MEMORY_PER_GPU_IN_GIB`` (default 16), client kits only: what
  ``resources.json`` tells NVFLARE's scheduler this site has (FLIP#1509).
- ``FL_EDGE_PORT``, client kits only: the FL server port in ``startup/fed_client.json`` (FLIP#2051,
  ``flip.nvflare.server_port``). Unset leaves the kit's own.

The previous render is removed first, so a failure leaves the kit without one and its client refuses
to start. Site policy is not written here: the privacy filter is ``flip.nvflare.site_policy``.
"""

import json
import logging
import os
import sys
from pathlib import Path
from typing import Any

from flip.nvflare.server_port import ENV_VAR as PORT_ENV_VAR
from flip.nvflare.server_port import set_server_port


def _number(name: str, default: int, *, whole: bool) -> int | float:
    """Return the environment's non-negative number ``name``, or ``default`` when unset or empty."""
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        value = -1.0
    if not 0 <= value < float("inf") or (whole and not value.is_integer()):
        raise ValueError(f"{name} must be a non-negative {'whole ' if whole else ''}number, got {raw!r}")
    return int(value) if value.is_integer() else value


def _default(local_dir: Path, name: str) -> Any:
    return json.loads((local_dir / f"{name}.json.default").read_text())


def _write(local_dir: Path, name: str, config: Any) -> None:
    """Write ``<name>.json`` beside its target and rename, so a read-only previous file is replaced."""
    tmp = local_dir / f"{name}.json.tmp"
    tmp.write_text(json.dumps(config, indent=2) + "\n")
    os.replace(tmp, local_dir / f"{name}.json")


def log_config(local_dir: Path, level: str) -> Any:
    """Return the kit's default log config with the root logger at ``level``.

    Raises:
        ValueError: If the level is not a logging level, or the default has no root logger.
    """
    levels = logging.getLevelNamesMapping()
    if level not in levels:
        raise ValueError(f"LOG_LEVEL must be one of {', '.join(sorted(levels, key=levels.__getitem__))}, got {level!r}")
    config = _default(local_dir, "log_config")
    try:
        config["loggers"]["root"]["level"] = level
    except (KeyError, TypeError) as exc:
        raise ValueError(f"{local_dir}/log_config.json.default has no loggers.root") from exc
    return config


def resources(local_dir: Path, gpus: int | float, memory_gib: int | float) -> Any:
    """Return the kit's default resources with the resource manager offering this site's GPUs.

    Raises:
        ValueError: If the default has no ``resource_manager`` component.
    """
    config = _default(local_dir, "resources")
    try:
        manager = next(c for c in config["components"] if c["id"] == "resource_manager")
        manager["args"].update(num_of_gpus=gpus, mem_per_gpu_in_GiB=memory_gib)
    except (KeyError, TypeError, StopIteration) as exc:
        raise ValueError(f"{local_dir}/resources.json.default has no resource_manager component") from exc
    return config


def render(kit: Path) -> list[str]:
    """Write the kit's per-deployment files from the environment.

    Returns:
        list[str]: One line per file written, for the log.

    Raises:
        OSError: If a default cannot be read or a file cannot be written.
        ValueError: If a value is invalid or a default lacks the field it sets.
    """
    local_dir, startup = kit / "local", kit / "startup"
    # A server kit is told by its own file, so a client kit that lost fed_client.json is not taken for one.
    is_client = not (startup / "fed_server.json").exists()
    rendered = ["log_config", "resources"] if is_client else ["log_config"]
    for name in rendered:
        (local_dir / f"{name}.json").unlink(missing_ok=True)

    # Everything is checked and built before anything is written, so a refused value leaves no render.
    level = os.environ.get("LOG_LEVEL", "").strip().upper() or "INFO"
    files = {"log_config": log_config(local_dir, level)}
    done = [f"log_config.json: LOG_LEVEL={level}"]
    if is_client:
        fed_client = startup / "fed_client.json"
        if not fed_client.is_file():
            raise ValueError(f"{startup} has no fed_client.json or fed_server.json: not a FLARE kit")
        gpus = _number("NUM_AVAILABLE_GPUS", 1, whole=True)
        memory = _number("MEMORY_PER_GPU_IN_GIB", 16, whole=False)
        files["resources"] = resources(local_dir, gpus, memory)
        done.append(f"resources.json: NUM_AVAILABLE_GPUS={gpus}, MEMORY_PER_GPU_IN_GIB={memory}")
        port = os.environ.get(PORT_ENV_VAR, "").strip()
        if port and (old := set_server_port(fed_client, port)) is not None:
            done.append(f"startup/fed_client.json: server port {old} -> {port} ({PORT_ENV_VAR})")
    for name, config in files.items():
        _write(local_dir, name, config)
    return done


def main(argv: list[str] | None = None) -> int:
    """Render the kit named on the command line.

    Args:
        argv (list[str] | None): The arguments, the kit directory; ``sys.argv[1:]`` if None.

    Returns:
        int: 0 on success, 1 on an invalid value or a kit that cannot be rendered.
    """
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print("usage: python -m flip.nvflare.site_config <kit dir>", file=sys.stderr)
        return 1
    kit = Path(args[0])
    try:
        for line in render(kit):
            print(f"[site-config] {kit}: {line}")
    except (OSError, ValueError) as exc:
        print(f"[site-config] {kit}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
