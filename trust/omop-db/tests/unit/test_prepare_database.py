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


"""``files/prepare_database.sh`` with ``psql`` stubbed: what it runs on an empty database, and on a prepared one."""

import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "files" / "prepare_database.sh"
ENV = {
    "OMOP_DB_HOST": "db.example",
    "OMOP_POSTGRES_DB": "trustomopdb",
    "OMOP_POSTGRES_USER": "flipadmin",
    "OMOP_POSTGRES_PASSWORD": "admin-secret",  # pragma: allowlist secret
    "DATA_ACCESS_POSTGRES_PASSWORD": "reader-secret",  # pragma: allowlist secret
}


def _run(tmp_path: Path, prepared: str, **env: str) -> tuple[subprocess.CompletedProcess[str], str]:
    """Run the script and return its result and one line per psql call: its TLS settings, then its arguments."""
    log = tmp_path / "psql.log"
    psql = tmp_path / "psql"
    psql.write_text(
        f'#!/bin/bash\necho "$PGSSLMODE ${{PGSSLROOTCERT:-no-ca}} $*" >> "{log}"\n'
        f'case "$*" in *to_regclass*) echo {prepared} ;; esac\n'
    )
    psql.chmod(0o755)
    result = subprocess.run(
        ["bash", str(SCRIPT)],
        env={"PATH": f"{tmp_path}:{os.environ['PATH']}", **ENV, **env},
        capture_output=True,
        text=True,
        check=False,
    )
    return result, log.read_text() if log.exists() else ""


def test_an_empty_database_gets_the_schema_in_one_transaction_then_the_login(tmp_path):
    result, calls = _run(tmp_path, "f")
    assert result.returncode == 0, result.stderr
    (schema,) = [line for line in calls.splitlines() if "10_ddl.sql" in line]
    assert "--single-transaction" in schema
    assert schema.index("10_ddl.sql") < schema.index("20_primary_keys.sql") < schema.index("30_indices.sql")
    assert calls.index("30_indices.sql") < calls.index("create_readonly_users.sql")


def test_a_prepared_database_keeps_its_tables(tmp_path):
    result, calls = _run(tmp_path, "t")
    assert result.returncode == 0, result.stderr
    assert "10_ddl.sql" not in calls
    assert "create_readonly_users.sql" in calls


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        ({}, "verify-full /etc/ssl/certs/omop-ca-bundle.pem"),
        ({"PGSSLMODE": "verify-ca"}, "verify-ca /etc/ssl/certs/omop-ca-bundle.pem"),
        ({"PGSSLMODE": "require"}, "require no-ca"),
        ({"PGSSLMODE": "disable"}, "disable no-ca"),
    ],
)
def test_the_certificate_is_checked_unless_told_otherwise(tmp_path, mode, expected):
    _, calls = _run(tmp_path, "t", **mode)
    assert all(line.startswith(expected) for line in calls.splitlines())


@pytest.mark.parametrize("missing", ENV)
def test_a_missing_setting_stops_it_before_the_database(tmp_path, missing):
    result, calls = _run(tmp_path, "t", **{missing: ""})
    assert result.returncode != 0
    assert missing in result.stderr
    assert not calls
