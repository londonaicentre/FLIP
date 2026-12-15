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

"""A Compose trust whose OMOP is in the site's Snowflake (OMOP_BACKEND=snowflake, FLIP#2355).

The overlay gives data-access-api the account and its key as a read-only file, tells trust-api which
health probe to use and starts no omop-db; trust/Makefile applies it by the kit alone, and its
omop-db steps skip or refuse.
"""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

TRUST = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TRUST.parent / "tests"))
from make_dry_run import KIT, dry_run, run_target  # noqa: E402

OVERLAY = "compose_trust.snowflake-omop.yml"
KEY = "/etc/flip/snowflake_key.p8"
PAT = "/etc/flip/snowflake_pat"
IN_CONTAINER = "/run/secrets/snowflake_credential"
ACCOUNT = {
    "SNOWFLAKE_ACCOUNT": "ORG-ACCT.privatelink",
    "SNOWFLAKE_WAREHOUSE": "FLIP_WH",
    "SNOWFLAKE_DATABASE": "FLIP_DB",
    "SNOWFLAKE_ROLE": "FLIP_OMOP_READER",
    "SNOWFLAKE_USER": "FLIP_DATA_ACCESS_USER",
}
SNOWFLAKE_KIT = (
    KIT
    + "OMOP_BACKEND=snowflake\n"
    + "".join(f"{key}={value}\n" for key, value in ACCOUNT.items())
    + f"SNOWFLAKE_PRIVATE_KEY_FILE={KEY}\n"
)
PAT_KIT = SNOWFLAKE_KIT.replace(f"SNOWFLAKE_PRIVATE_KEY_FILE={KEY}", f"SNOWFLAKE_PAT_FILE={PAT}")

needs_compose = pytest.mark.skipif(not shutil.which("docker"), reason="Docker Compose CLI is needed (no daemon)")
needs_make = pytest.mark.skipif(not shutil.which("make"), reason="make is not installed")


def _config(tmp_path: Path, env: str, kit: str, overlay: bool = True) -> subprocess.CompletedProcess[str]:
    kit_file = tmp_path / "kit"
    kit_file.write_text(kit)
    compose = TRUST / "deploy" / "compose"
    files = ["-f", str(compose / f"compose_trust.{env}.yml")] + (["-f", str(compose / OVERLAY)] if overlay else [])
    return subprocess.run(
        ["docker", "compose", "--env-file", str(kit_file), "--project-directory", str(TRUST), *files]
        + ["config", "--format", "json"],
        text=True,
        capture_output=True,
        check=False,
    )


def _services(tmp_path: Path, env: str, kit: str, overlay: bool = True) -> dict:
    result = _config(tmp_path, env, kit, overlay)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)["services"]


@needs_compose
@pytest.mark.parametrize("env", ["prod", "development"])
def test_data_access_api_gets_the_account_and_the_key_as_a_read_only_file(tmp_path, env):
    data_access = _services(tmp_path, env, SNOWFLAKE_KIT)["data-access-api"]
    environment = data_access["environment"]
    assert {key: environment[key] for key in ACCOUNT} == ACCOUNT
    assert environment["OMOP_BACKEND"] == "snowflake"
    assert environment["SNOWFLAKE_SCHEMA"] == "OMOP"
    # The path in the container, not the kit's path on the host.
    assert environment["SNOWFLAKE_PRIVATE_KEY_FILE"] == IN_CONTAINER
    assert environment["SNOWFLAKE_PAT_FILE"] == ""
    # Exactly this: a `bind.create_host_path` here would let Docker create a directory at a mistyped path.
    assert {"type": "bind", "source": KEY, "target": IN_CONTAINER, "read_only": True} in data_access["volumes"]


@needs_compose
@pytest.mark.parametrize("env", ["prod", "development"])
def test_an_access_token_is_mounted_in_place_of_the_key(tmp_path, env):
    services = _services(tmp_path, env, PAT_KIT)
    data_access = services["data-access-api"]
    assert data_access["environment"]["SNOWFLAKE_PAT_FILE"] == IN_CONTAINER
    assert data_access["environment"]["SNOWFLAKE_PRIVATE_KEY_FILE"] == ""
    assert {"type": "bind", "source": PAT, "target": IN_CONTAINER, "read_only": True} in data_access["volumes"]
    assert not [name for name, svc in services.items() if name != "data-access-api" and PAT in json.dumps(svc)]


@needs_make
def test_a_key_and_a_token_together_are_refused_before_anything_runs():
    result = run_target("up-trust", kit=SNOWFLAKE_KIT + f"SNOWFLAKE_PAT_FILE={PAT}\n", dry=True)
    assert result.returncode != 0
    assert "SNOWFLAKE_PRIVATE_KEY_FILE or SNOWFLAKE_PAT_FILE, not both" in result.stderr


@needs_compose
@pytest.mark.parametrize("env", ["prod", "development"])
def test_only_data_access_api_is_handed_the_account(tmp_path, env):
    services = _services(tmp_path, env, SNOWFLAKE_KIT)
    holders = {
        name for name, svc in services.items() if any("SNOWFLAKE" in key for key in svc.get("environment") or {})
    }
    assert holders == {"data-access-api"}
    assert not [name for name, svc in services.items() if name != "data-access-api" and KEY in json.dumps(svc)]


@needs_compose
@pytest.mark.parametrize("env", ["prod", "development"])
def test_trust_api_is_told_and_no_omop_db_is_started(tmp_path, env):
    services = _services(tmp_path, env, SNOWFLAKE_KIT)
    assert services["trust-api"]["environment"]["OMOP_BACKEND"] == "snowflake"
    assert "omop-db" not in services


@needs_compose
@pytest.mark.parametrize("env", ["prod", "development"])
def test_without_the_overlay_the_trust_is_the_postgres_one(tmp_path, env):
    """The kit lines alone change nothing: trust/Makefile adds the overlay, and only for OMOP_BACKEND=snowflake."""
    services = _services(tmp_path, env, SNOWFLAKE_KIT, overlay=False)
    assert "omop-db" in services
    assert not [key for key in services["data-access-api"]["environment"] if "SNOWFLAKE" in key]


@needs_compose
@pytest.mark.parametrize("missing", [*ACCOUNT, "SNOWFLAKE_PRIVATE_KEY_FILE"])
def test_a_kit_without_a_line_the_service_needs_is_refused(tmp_path, missing):
    kit = "".join(line + "\n" for line in SNOWFLAKE_KIT.splitlines() if not line.startswith(f"{missing}="))
    result = _config(tmp_path, "prod", kit)
    assert result.returncode != 0
    assert f"OMOP_BACKEND=snowflake needs {missing}" in result.stderr


def _compose_lines(recipe: str) -> list[str]:
    """The lines that start or recreate the trust's containers."""
    return [line for line in recipe.splitlines() if "docker compose --env-file" in line and " up -d" in line]


@needs_make
@pytest.mark.parametrize("target", ["up-trust", "_upgrade-trust-apply"])
def test_the_makefile_applies_the_overlay_for_a_snowflake_kit_only(target):
    snowflake = _compose_lines(dry_run(target, kit=SNOWFLAKE_KIT))
    assert snowflake, "no line starts the containers"
    assert all(OVERLAY in line for line in snowflake), snowflake
    for kit in (KIT, KIT + "OMOP_BACKEND=postgres\n", KIT + "OMOP_BACKEND=\n"):
        postgres = _compose_lines(dry_run(target, kit=kit))
        assert postgres, "no line starts the containers"
        assert not any(OVERLAY in line for line in postgres), postgres


@needs_make
def test_a_quoted_value_reads_as_the_services_read_it():
    lines = _compose_lines(dry_run("up-trust", kit=SNOWFLAKE_KIT.replace("=snowflake", '="snowflake"')))
    assert lines, "no line starts the containers"
    assert all(OVERLAY in line for line in lines), lines


@needs_make
def test_a_backend_the_services_do_not_know_is_refused_before_anything_runs():
    result = run_target("up-trust", kit=KIT + "OMOP_BACKEND=oracle\n", dry=True)
    assert result.returncode != 0
    assert "OMOP_BACKEND must be postgres or snowflake, not 'oracle'" in result.stderr


@needs_make
def test_a_first_install_waits_for_the_pacs_and_never_for_an_omop_db():
    recipe = dry_run("ensure-seeded", kit=SNOWFLAKE_KIT)
    assert "Waiting for omop-db" not in recipe
    assert "OMOP (SCR) is in the site's Snowflake" in recipe
    assert "Waiting for omop-db" in dry_run("ensure-seeded")


@needs_make
def test_an_upgrade_re_applies_no_role_in_a_database_that_is_not_there():
    assert "omop-db-roles" not in dry_run("_upgrade-trust-apply", kit=SNOWFLAKE_KIT)
    assert "omop-db-roles" in dry_run("_upgrade-trust-apply")


@needs_make
@pytest.mark.parametrize(
    "target", ["seed-omop", "unseed-omop", "remove-stray-studies", "wait-omop-db", "omop-db-roles"]
)
def test_the_omop_db_verbs_refuse_a_snowflake_trust(target):
    result = run_target(target, kit=SNOWFLAKE_KIT)
    assert result.returncode != 0
    assert (
        f"it has no omop-db for {'wait-omop-db' if target == 'omop-db-roles' else target} to work on" in result.stdout
    )
    assert "CALLED" not in result.stdout
