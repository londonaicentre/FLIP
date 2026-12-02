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

"""FLIP's provisioning builder and the site authorization policy it installs (fl-services/nvflare/provision).

They live outside this project but run in its environment: ``nvflare provision`` is started with
``uv run --project fl-api-base``.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from nvflare.apis.fl_constant import AdminCommandNames as AC
from nvflare.fuel.sec.authz import AuthzContext, Person
from nvflare.security.security import COMMAND_CATEGORIES, FLAuthorizer

PROVISION_DIR = Path(__file__).resolve().parents[3] / "provision"
POLICY = json.loads((PROVISION_DIR / "authorization.json").read_text())
PROJECT_FILES = sorted(PROVISION_DIR.glob("net-*_project_*.yml"))

# What the fl-api sends (fl_api/routers/jobs.py through nvflare's Session): submit_job (with custom code,
# so byoc too), list_jobs, get_job_meta after submit and abort, check_status for server and clients.
FL_API_RIGHTS = {AC.SUBMIT_JOB, "byoc", AC.LIST_JOBS, AC.GET_JOB_META, AC.CHECK_STATUS, AC.ABORT_JOB}
# Every categorised command outside view (read-only status, granted as a category) and the fl-api's own set:
# shell commands, job download/clone/delete and site operations, and any command FLARE adds to those later.
REFUSED = sorted(r for r, c in COMMAND_CATEGORIES.items() if c != "view" and r not in FL_API_RIGHTS)


def _allowed(right: str, role: str = "project_admin") -> bool:
    user = Person("admin@nvidia.com", "AICentre", role)
    authorized, _ = FLAuthorizer("AICentre", POLICY).authorize(AuthzContext(user=user, submitter=user, right=right))
    return bool(authorized)


@pytest.mark.parametrize("right", sorted(FL_API_RIGHTS))
def test_the_hub_admin_keeps_every_right_the_fl_api_uses(right):
    assert _allowed(right)


@pytest.mark.parametrize("right", REFUSED)
def test_every_other_command_is_refused(right):
    assert not _allowed(right)


def test_no_remote_shell_command_is_allowed():
    shell = [r for r, c in COMMAND_CATEGORIES.items() if c == "shell_commands"]
    assert {AC.SHELL_LS, AC.SHELL_CAT, AC.SHELL_PWD}.issubset(shell)
    assert not any(_allowed(r) for r in shell)


@pytest.mark.parametrize("role", ["org_admin", "lead", "member"])
def test_other_roles_get_nothing(role):
    assert not any(_allowed(r, role) for r in FL_API_RIGHTS)


@pytest.mark.parametrize("project_file", PROJECT_FILES, ids=lambda p: p.name)
def test_every_project_file_runs_the_builder_on_the_files_static_file_builder_wrote(project_file):
    builders = [b["path"] for b in yaml.safe_load(project_file.read_text())["builders"]]

    assert len(PROJECT_FILES) >= 4
    assert builders.index("flip_kit_builder.FlipKitBuilder") > builders.index(
        "nvflare.lighter.impl.static_file.StaticFileBuilder"
    )


@pytest.fixture(scope="module")
def kits(tmp_path_factory) -> Path:
    """The dev net-1 project provisioned as the scripts do it: the builder's directory on PYTHONPATH."""
    workspace = tmp_path_factory.mktemp("workspace")
    subprocess.run(
        [str(Path(sys.executable).with_name("nvflare")), "provision", "-p", "net-1_project_dev.yml", "-w", workspace],
        cwd=PROVISION_DIR,
        env={**os.environ, "PYTHONPATH": str(PROVISION_DIR)},
        check=True,
        capture_output=True,
    )
    (prod,) = (workspace / "net-1").glob("prod_*")
    return prod


@pytest.mark.parametrize("site", ["fl-server-net-1", "Trust_1", "Trust_2"])
def test_every_site_kit_carries_flips_policy_as_its_default(kits, site):
    assert json.loads((kits / site / "local" / "authorization.json.default").read_text()) == POLICY
    assert not (kits / site / "local" / "authorization.json").exists(), "the site's own file is the site's to write"


@pytest.mark.parametrize("site", ["fl-server-net-1", "Trust_1", "Trust_2"])
def test_the_log_template_leaves_the_level_to_the_deployment(kits, site):
    default = (kits / site / "local" / "log_config.json.default").read_text()
    template = (kits / site / "local" / "log_config.template.json").read_text()

    assert '"level": "${LOG_LEVEL}"' in template
    assert template.replace('"level": "${LOG_LEVEL}"', '"level": "INFO"') == default


@pytest.mark.parametrize("site", ["Trust_1", "Trust_2"])
def test_a_clients_resources_template_leaves_its_gpus_to_the_deployment(kits, site):
    template = (kits / site / "local" / "resources.template.json").read_text()

    assert '"num_of_gpus": ${NUM_AVAILABLE_GPUS}' in template
    assert '"mem_per_gpu_in_GiB": ${MEMORY_PER_GPU_IN_GIB}' in template
    assert not (kits / "fl-server-net-1" / "local" / "resources.template.json").exists()


@pytest.mark.parametrize("site", ["fl-server-net-1", "Trust_1", "Trust_2"])
def test_start_sh_runs_flare_in_the_foreground_and_stays_executable(kits, site):
    start = kits / site / "startup" / "start.sh"

    assert "$DIR/sub_start.sh\n" in start.read_text()
    assert "sub_start.sh &" not in start.read_text()
    assert os.access(start, os.X_OK)
