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
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from nvflare.apis.fl_constant import AdminCommandNames as AC
from nvflare.fuel.sec.authz import AuthzContext, Person
from nvflare.security.security import COMMAND_CATEGORIES, FLAuthorizer

PROVISION_DIR = Path(__file__).resolve().parents[3] / "provision"
sys.path.insert(0, str(PROVISION_DIR))  # as the provisioning scripts do, with PYTHONPATH
import flip_kit_builder  # noqa: E402

POLICY = json.loads((PROVISION_DIR / "authorization.json").read_text())
PROJECT_FILES = sorted(PROVISION_DIR.glob("net-*_project_*.yml"))

# What the fl-api sends (fl_api/routers/jobs.py through nvflare's Session): submit_job (with custom code,
# so byoc too), list_jobs, get_job_meta after submit and abort, check_status for server and clients, and
# disable_client (routers/system.py) for the slot of a deleted trust: the one command of the operate category.
FL_API_RIGHTS = {
    AC.SUBMIT_JOB,
    "byoc",
    AC.LIST_JOBS,
    AC.GET_JOB_META,
    AC.CHECK_STATUS,
    AC.ABORT_JOB,
    AC.DISABLE_CLIENT,
}
# Every admin command NVFLARE names, outside the view category (read-only status, granted as a category) and
# the fl-api's own set: shell commands, job download/clone/delete, site operations, the commands NVFLARE
# authorizes by name with no category (clone_job, download_job_components, get_job_log, app_command, ...) and
# any it adds later. Study commands are among them: NVFLARE checks those against the certificate role instead.
COMMANDS = {v for k, v in vars(AC).items() if k.isupper() and isinstance(v, str)} | set(COMMAND_CATEGORIES)
REFUSED = sorted(r for r in COMMANDS if COMMAND_CATEGORIES.get(r) != "view" and r not in FL_API_RIGHTS)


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


def test_a_kit_holds_no_per_deployment_value(kits):
    # GPU count, log level and server port are set at container start, from the kit's *.json.default.
    assert not list(kits.rglob("*.template.json"))
    assert (kits / "Trust_1" / "local" / "resources.json.default").is_file()
    assert (kits / "Trust_1" / "local" / "log_config.json.default").is_file()


@pytest.mark.parametrize("site", ["fl-server-net-1", "Trust_1", "Trust_2"])
def test_start_sh_runs_flare_in_the_foreground_and_stays_executable(kits, site):
    start = kits / site / "startup" / "start.sh"

    assert "$DIR/sub_start.sh\n" in start.read_text()
    assert "sub_start.sh &" not in start.read_text()
    assert os.access(start, os.X_OK)


NVFLARE_DEFAULT = {"format_version": "1.0", "permissions": {"project_admin": "any"}}


@pytest.fixture
def old_services(kits, tmp_path) -> Path:
    """A net provisioned before FLIP set these defaults: NVFLARE's policy, laid out as ``services/``."""
    services = tmp_path / "services"
    shutil.copytree(kits, services)
    for policy in services.glob("*/local/authorization.json.default"):
        policy.write_text(json.dumps(NVFLARE_DEFAULT))
    return services


def _files(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def test_existing_kits_get_the_policy_and_nothing_else_changes(old_services, capsys):
    before = _files(old_services)

    assert flip_kit_builder.main([str(old_services)]) == 0

    changed = {name for name, content in _files(old_services).items() if before[name] != content}
    assert changed == {f"{site}/local/authorization.json.default" for site in ("fl-server-net-1", "Trust_1", "Trust_2")}
    assert all(json.loads((old_services / name).read_text()) == POLICY for name in changed)
    assert "admin" not in capsys.readouterr().out, "the admin kit holds no site policy"


def test_applying_the_defaults_twice_changes_nothing(old_services):
    assert flip_kit_builder.main([str(old_services)]) == 0
    once = _files(old_services)

    assert flip_kit_builder.main([str(old_services)]) == 0

    assert _files(old_services) == once


def test_a_start_script_it_does_not_know_stops_it(old_services, capsys):
    # An NVFLARE template change must fail provisioning, not ship kits that background FLARE.
    (old_services / "Trust_1" / "startup" / "start.sh").write_text("#!/bin/sh\nnohup ./sub_start.sh\n")

    assert flip_kit_builder.main([str(old_services)]) == 1

    assert "update flip_kit_builder" in capsys.readouterr().err


@pytest.mark.parametrize("argv", [[], ["missing-dir"]])
def test_a_missing_services_directory_is_an_error(argv, capsys, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert flip_kit_builder.main(argv) == 1
    assert "usage:" in capsys.readouterr().err


def test_a_directory_without_kits_is_an_error(tmp_path, capsys):
    assert flip_kit_builder.main([str(tmp_path)]) == 1
    assert "no server or client kit" in capsys.readouterr().err
