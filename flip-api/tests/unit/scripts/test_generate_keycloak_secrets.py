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

"""Tests for the generate_keycloak_secrets script."""

from pathlib import Path
from unittest.mock import patch

import pytest

from flip_api.scripts.generate_keycloak_secrets import SECRETS, main

NAMES = tuple(SECRETS)


def _run(env_file: Path, *extra: str) -> None:
    with patch("sys.argv", ["prog", "--env-file", str(env_file), *extra]):
        main()


def _values(env_file: Path) -> dict[str, str]:
    return dict(line.split("=", 1) for line in env_file.read_text().splitlines() if "=" in line)


def test_mints_both_when_empty(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    env_file = tmp_path / ".env.test"
    env_file.write_text("SOME_VAR=hello\nKEYCLOAK_ADMIN_PASSWORD=\nKEYCLOAK_ADMIN_CLIENT_SECRET=\n")
    _run(env_file)
    values = _values(env_file)
    assert all(len(values[name]) >= 32 for name in NAMES)
    assert values["KEYCLOAK_ADMIN_PASSWORD"] != values["KEYCLOAK_ADMIN_CLIENT_SECRET"]
    assert values["SOME_VAR"] == "hello"
    out = capsys.readouterr().out
    assert out == "Generated Keycloak secrets in .env.test\n"
    assert not any(values[name] in out for name in NAMES)


def test_appends_when_absent(tmp_path: Path) -> None:
    env_file = tmp_path / ".env.test"
    env_file.write_text("SOME_VAR=hello\n# KEYCLOAK_ADMIN_PASSWORD=admin\n")
    _run(env_file)
    assert all(_values(env_file)[name] for name in NAMES)


def test_keeps_existing_values(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    env_file = tmp_path / ".env.test"
    kept = {name: f"keep-{n}" for n, name in enumerate(NAMES)}
    env_file.write_text("".join(f"{name}={value}\n" for name, value in kept.items()))
    _run(env_file)
    assert _values(env_file) == kept
    assert "already set" in capsys.readouterr().out


def test_replaces_the_old_shipped_defaults(tmp_path: Path) -> None:
    env_file = tmp_path / ".env.test"
    env_file.write_text("".join(f"{name}={old}\n" for name, old in SECRETS.items()))
    _run(env_file)
    values = _values(env_file)
    assert all(values[name] != old for name, old in SECRETS.items())


def test_force_rotates(tmp_path: Path) -> None:
    env_file = tmp_path / ".env.test"
    env_file.write_text("KEYCLOAK_ADMIN_PASSWORD=old\nKEYCLOAK_ADMIN_CLIENT_SECRET=old\n")
    _run(env_file, "--force")
    assert all(_values(env_file)[name] != "old" for name in NAMES)


def test_missing_env_file_exits(tmp_path: Path) -> None:
    with pytest.raises(SystemExit):
        _run(tmp_path / "absent.env")
