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
  site operations. Each site checks commands addressed to it against its own file, and a site that
  writes its own ``local/authorization.json`` overrides the default, as NVFLARE documents.
- ``local/log_config.template.json`` and, for clients, ``local/resources.template.json``: the kit's
  defaults with the values a deployment sets left as ``${LOG_LEVEL}``, ``${NUM_AVAILABLE_GPUS}`` and
  ``${MEMORY_PER_GPU_IN_GIB}``, filled in when the container starts.
- ``startup/start.sh`` runs ``sub_start.sh`` in the foreground, so the container lives as long as FLARE.

The provisioning scripts put this directory on ``PYTHONPATH`` (``provision/scripts/restructure-lib.sh``).
"""

import os
import re
import shutil
from pathlib import Path

from nvflare.lighter.entity import Project
from nvflare.lighter.spec import Builder, ProvisionContext

AUTHORIZATION_POLICY = Path(__file__).with_name("authorization.json")

LOG_LEVEL = (re.compile(r'"level"\s*:\s*"INFO"'), '"level": "${LOG_LEVEL}"')
GPU_COUNT = (re.compile(r'"num_of_gpus"\s*:\s*[0-9]+'), '"num_of_gpus": ${NUM_AVAILABLE_GPUS}')
GPU_MEMORY = (re.compile(r'"mem_per_gpu_in_GiB"\s*:\s*[0-9]+'), '"mem_per_gpu_in_GiB": ${MEMORY_PER_GPU_IN_GIB}')


def _template(local_dir: Path, name: str, *substitutions: tuple[re.Pattern[str], str]) -> None:
    """Write ``<name>.template.json`` from ``<name>.json.default`` with the given values left as placeholders."""
    text = (local_dir / f"{name}.json.default").read_text()
    for pattern, placeholder in substitutions:
        text = pattern.sub(placeholder, text)
    (local_dir / f"{name}.template.json").write_text(text)


class FlipKitBuilder(Builder):
    def build(self, project: Project, ctx: ProvisionContext):
        server = project.get_server()
        sites = ([server] if server else []) + project.get_clients()
        for site in sites:
            local_dir = Path(ctx.get_local_dir(site))
            shutil.copyfile(AUTHORIZATION_POLICY, local_dir / "authorization.json.default")
            _template(local_dir, "log_config", LOG_LEVEL)
            if site is not server:
                _template(local_dir, "resources", GPU_COUNT, GPU_MEMORY)

            start = Path(ctx.get_kit_dir(site)) / "start.sh"
            mode = os.stat(start).st_mode
            start.write_text(start.read_text().replace("$DIR/sub_start.sh &", "$DIR/sub_start.sh"))
            os.chmod(start, mode)
