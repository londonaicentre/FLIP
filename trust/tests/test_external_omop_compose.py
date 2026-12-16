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

"""A Compose trust whose OMOP is in a PostgreSQL it does not run (OMOP_EXTERNAL_HOST, FLIP#2604).

`prepare-omop` fills that database with the admin's login, which the kit never holds; the trust then starts
with the overlay, which starts no omop-db and points data-access-api at it over a verified connection.
"""

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

TRUST = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TRUST.parent / "tests"))
from make_dry_run import KIT, dry_run, run_target  # noqa: E402

OVERLAY = "compose_trust.external-omop.yml"
HOST = "flip.abc.eu-west-2.rds.amazonaws.com"
EXTERNAL_KIT = (
    KIT
    + f"OMOP_EXTERNAL_HOST={HOST}\nOMOP_POSTGRES_DB=trustomopdb\nDATA_ACCESS_POSTGRES_USER=data_analyst_reader\n"
    + "DATA_ACCESS_POSTGRES_PASSWORD=reader-secret\n"  # pragma: allowlist secret
)

needs_compose = pytest.mark.skipif(not shutil.which("docker"), reason="Docker Compose CLI is needed (no daemon)")
needs_make = pytest.mark.skipif(not shutil.which("make"), reason="make is not installed")


def _services(tmp_path: Path, env: str, kit: str) -> dict:
    kit_file = tmp_path / "kit"
    kit_file.write_text(kit)
    compose = TRUST / "deploy" / "compose"
    result = subprocess.run(
        ["docker", "compose", "--env-file", str(kit_file), "--project-directory", str(TRUST)]
        + ["-f", str(compose / f"compose_trust.{env}.yml"), "-f", str(compose / OVERLAY)]
        + ["config", "--format", "json"],
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)["services"]


@needs_compose
@pytest.mark.parametrize("env", ["prod", "development"])
def test_the_node_reads_the_database_as_the_read_only_user_over_a_verified_connection(tmp_path, env):
    services = _services(tmp_path, env, EXTERNAL_KIT)
    assert "omop-db" not in services
    environment = services["data-access-api"]["environment"]
    assert (environment["POSTGRES_HOST"], str(environment["POSTGRES_PORT"])) == (HOST, "5432")
    assert environment["POSTGRES_SSLMODE"] == "verify-full"
    assert environment["POSTGRES_USER"] == "data_analyst_reader"
    assert services["trust-api"]["environment"]["OMOP_BACKEND"] == "postgres-external"


@needs_compose
def test_the_port_and_the_tls_mode_can_be_set(tmp_path):
    kit = "\n".join([EXTERNAL_KIT, "OMOP_EXTERNAL_PORT=6543", "OMOP_EXTERNAL_SSLMODE=disable", ""])
    environment = _services(tmp_path, "prod", kit)["data-access-api"]["environment"]
    assert (str(environment["POSTGRES_PORT"]), environment["POSTGRES_SSLMODE"]) == ("6543", "disable")


@needs_make
@pytest.mark.parametrize("target", ["up-trust", "_upgrade-trust-apply"])
def test_the_makefile_applies_the_overlay_for_such_a_kit_only(target):
    def starts(kit: str) -> list[str]:
        lines = [line for line in dry_run(target, kit=kit).splitlines() if "--env-file" in line and " up -d" in line]
        assert lines, "no line starts the containers"
        return lines

    assert all(OVERLAY in line for line in starts(EXTERNAL_KIT))
    assert not any(OVERLAY in line for line in starts(KIT + "OMOP_EXTERNAL_HOST=\n"))


@needs_make
def test_the_bring_up_checks_the_database_before_it_goes_on():
    recipe = dry_run("up-trust", kit=EXTERNAL_KIT)
    assert recipe.index(" up -d") < recipe.index("check_omop") < recipe.index("Starting XNAT")
    assert "check_omop" not in dry_run("up-trust")


@needs_make
def test_an_external_postgres_and_snowflake_together_are_refused():
    result = run_target("up-trust", kit=EXTERNAL_KIT + "OMOP_BACKEND=snowflake\n", dry=True)
    assert result.returncode != 0
    assert "OMOP_BACKEND=snowflake or OMOP_EXTERNAL_HOST, not both" in result.stderr


@needs_make
@pytest.mark.parametrize("target", ["seed-omop", "wait-omop-db", "omop-db-roles"])
def test_the_omop_db_verbs_refuse_and_say_where_omop_is(target):
    result = run_target(target, kit=EXTERNAL_KIT)
    assert result.returncode != 0
    assert f"reads OMOP from an external PostgreSQL (OMOP_EXTERNAL_HOST={HOST})" in result.stdout


@needs_make
def test_preparing_needs_an_external_database_and_the_admins_login(tmp_path):
    result = run_target("prepare-omop", kit=KIT)
    assert result.returncode != 0
    assert "sets no OMOP_EXTERNAL_HOST" in result.stdout
    result = run_target("prepare-omop", kit=EXTERNAL_KIT)
    assert result.returncode != 0
    assert "OMOP_ADMIN_ENV_FILE=" in result.stdout


@needs_make
def test_preparing_puts_no_password_on_a_command_line():
    recipe = dry_run("prepare-omop", "OMOP_ADMIN_ENV_FILE=/root/omop-admin.env", kit=EXTERNAL_KIT)
    assert "/flip/omop/prepare_database.sh" in recipe
    assert '--env-file "/root/omop-admin.env"' in recipe
    assert "PGSSLROOTCERT=/work/ca-bundle.pem" in recipe
    assert "reader-secret" not in recipe
    assert "-v /" not in recipe, "a bind mount names this machine's folders, which a remote docker context has not"


def test_the_seed_image_is_the_one_the_chart_runs():
    """One image runs seed_trust.sh everywhere; a pin bumped in one place alone fails here."""
    image = yaml.safe_load((TRUST / "deploy" / "helm" / "values.yaml").read_text())["trustData"]["seed"]["image"]
    pinned = re.search(r"^SEED_IMAGE = (\S+)$", (TRUST / "Makefile").read_text(), re.M)
    assert pinned
    assert pinned.group(1).split("@")[1] == image["digest"]
    assert pinned.group(1).startswith(image["repository"])
