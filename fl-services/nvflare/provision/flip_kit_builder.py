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
"""

import os
import shutil
from pathlib import Path

from nvflare.lighter.entity import Project
from nvflare.lighter.spec import Builder, ProvisionContext

AUTHORIZATION_POLICY = Path(__file__).with_name("authorization.json")
BACKGROUND_START = "$DIR/sub_start.sh &"


class FlipKitBuilder(Builder):
    def build(self, project: Project, ctx: ProvisionContext):
        server = project.get_server()
        sites = ([server] if server else []) + project.get_clients()
        for site in sites:
            shutil.copyfile(AUTHORIZATION_POLICY, Path(ctx.get_local_dir(site)) / "authorization.json.default")

            start = Path(ctx.get_kit_dir(site)) / "start.sh"
            script, mode = start.read_text(), os.stat(start).st_mode
            if BACKGROUND_START not in script:
                # NVFLARE changed its template: a kit that backgrounds FLARE would exit its container at once.
                raise ValueError(f"{start} does not start sub_start.sh as {BACKGROUND_START!r}: update FlipKitBuilder")
            start.write_text(script.replace(BACKGROUND_START, BACKGROUND_START.removesuffix(" &")))
            os.chmod(start, mode)
