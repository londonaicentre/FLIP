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

"""FLIP's provisioning builder: everything in a FLARE kit that differs from what NVFLARE writes.

Listed in each ``net-*_project_*.yml`` after ``StaticFileBuilder``, whose files it changes, so the
defaults a FLIP kit carries are set in one place, at provisioning:

- ``local/authorization.json.default`` becomes FLIP's policy (``authorization.json`` beside this file).
  NVFLARE's own default gives ``project_admin`` every right. FLIP's hub is the only ``project_admin``,
  and its fl-api sends only ``submit_job``, ``list_jobs``, ``get_job_meta``, ``check_status`` and
  ``abort_job`` (study commands are checked against the certificate role, not this policy), so the
  policy grants those and refuses the rest: remote shell commands, job download, clone and delete, and
  site operations. Each site checks the commands addressed to it against its own copy.
- ``startup/start.sh`` runs ``sub_start.sh`` in the foreground, so the container lives as long as FLARE.

Values that differ per deployment (GPU count, log level, server port) are not set here: a container sets them
at start, from the kit's ``*.json.default`` files (``flip.nvflare.site_config``).

The provisioning scripts put this directory on ``PYTHONPATH`` (``provision/scripts/restructure-lib.sh``).

A network provisioned before a default changed gets it without new certificates:
``python -m flip_kit_builder <workspace>/net-<N>/services`` (``make apply-kit-defaults``) sets the same
defaults in the kits already there.
"""

import os
import shutil
import sys
from pathlib import Path

from nvflare.lighter.entity import Project
from nvflare.lighter.spec import Builder, ProvisionContext

AUTHORIZATION_POLICY = Path(__file__).with_name("authorization.json")
BACKGROUND_START = "$DIR/sub_start.sh &"
FOREGROUND_START = "$DIR/sub_start.sh"


def apply_defaults(kit: Path) -> None:
    """Set FLIP's defaults in one server or client kit: the directory holding ``local/`` and ``startup/``.

    Raises:
        ValueError: If the kit's ``start.sh`` starts ``sub_start.sh`` in neither of the two known ways.
    """
    shutil.copyfile(AUTHORIZATION_POLICY, kit / "local" / "authorization.json.default")

    start = kit / "startup" / "start.sh"
    script, mode = start.read_text(), os.stat(start).st_mode
    if BACKGROUND_START in script:
        start.write_text(script.replace(BACKGROUND_START, FOREGROUND_START))
        os.chmod(start, mode)
    elif FOREGROUND_START not in script:
        # NVFLARE changed its template: a kit that backgrounds FLARE would exit its container at once.
        raise ValueError(f"{start} does not start sub_start.sh as {BACKGROUND_START!r}: update flip_kit_builder")


class FlipKitBuilder(Builder):
    def build(self, project: Project, ctx: ProvisionContext) -> None:
        server = project.get_server()
        for site in ([server] if server else []) + project.get_clients():
            apply_defaults(Path(ctx.get_ws_dir(site)))


def main(argv: list[str] | None = None) -> int:
    """Set FLIP's defaults in the kits a network already has: every server and client kit under ``services/``.

    Args:
        argv (list[str] | None): The arguments, a net's ``services`` directory; ``sys.argv[1:]`` if None.

    Returns:
        int: 0 when every kit was updated, 1 on a missing directory or a kit that cannot be updated.
    """
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1 or not Path(args[0]).is_dir():
        print("usage: python -m flip_kit_builder <workspace>/net-<N>/services", file=sys.stderr)
        return 1
    kits = [d for d in sorted(Path(args[0]).iterdir()) if any((d / "startup").glob("fed_[cs]*.json"))]
    try:
        for kit in kits:
            apply_defaults(kit)
            print(f"✅ {kit}: FLIP's kit defaults applied")
    except (OSError, ValueError) as exc:
        print(f"❌ {exc}", file=sys.stderr)
        return 1
    if not kits:
        print(f"❌ no server or client kit under {args[0]}", file=sys.stderr)
    return 0 if kits else 1


if __name__ == "__main__":
    sys.exit(main())
