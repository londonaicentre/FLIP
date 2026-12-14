#!/usr/bin/env python3
#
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

"""Reading the trust kit file, shared by the renderer and the kit sync.

Parsing is ``trust/deploy/scripts/trust_kit_lib.read_kit``, the one rule every Python reader of a
kit uses, so a kit line cannot render one way into a spec and reach a SECRET object, or a Helm or
Compose trust, another way.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

_KIT_LIB_DIR = str(Path(__file__).resolve().parents[1] / "scripts")
if _KIT_LIB_DIR not in sys.path:
    sys.path.insert(0, _KIT_LIB_DIR)

import trust_kit_lib  # noqa: E402 — the one Python reader of a kit file

#: The ``HUB`` -> kit-file token map lives in ``deploy/env_mode.mk`` and nowhere else.
#: Scripts here take the resolved token as ``--env``; the Makefile injects it.
DEFAULT_ENV = "development"


def read_env_vars(env_path: Path) -> dict[str, str]:
    """The kit file as every Python reader reads it (``trust_kit_lib.read_kit``); empty when there is none."""
    return trust_kit_lib.read_kit(env_path) if env_path.exists() else {}


def is_placeholder(value: str) -> bool:
    """True if a kit value is empty or still a scaffolding placeholder (``<...>``)."""
    v = (value or "").strip()
    return not v or (v.startswith("<") and v.endswith(">"))


def resolve_env(env: str | None) -> str:
    """The kit-file env token, refusing to guess when ``HUB`` is set without ``--env``.

    Two copies of the HUB map is how the LZA tokens drifted out of step, so this script
    keeps none: with ``HUB`` set it insists on being run through the Makefile.
    """
    if env:
        return env
    hub = os.environ.get("HUB", "")
    if hub:
        sys.exit(
            f"❌ HUB={hub!r} is set but --env is not.\n"
            "   HUB maps to the kit-file token in deploy/env_mode.mk only. Run this through\n"
            "   the Snowflake Makefile, which injects it:\n"
            f"       make -C trust/deploy/snowflake <target> KIT=<CODE> HUB={hub}\n"
            "   Or pass the token directly:  --env <token>"
        )
    return DEFAULT_ENV


def kit_path(repo_root: Path, code: str, env: str) -> Path:
    return repo_root / "trust" / f".env.{code}.{env}"
