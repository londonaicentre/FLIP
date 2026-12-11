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

"""Tests for the generate_dev_secrets script."""

import base64
from pathlib import Path
from unittest.mock import patch

import pytest

from flip_api.scripts.generate_dev_secrets import GENERATORS, main

NAMES = tuple(GENERATORS)
EXAMPLE = Path(__file__).resolve().parents[4] / ".env.development.example"


def _run(env_file: Path) -> None:
    with patch("sys.argv", ["prog", "--env-file", str(env_file)]):
        main()


def _values(env_file: Path) -> dict[str, str]:
    # The last assignment wins, as in make and compose.
    return dict(line.split("=", 1) for line in env_file.read_text().splitlines() if "=" in line)


def test_fills_the_examples_placeholders(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    env_file = tmp_path / ".env.development"
    env_file.write_text(EXAMPLE.read_text())
    _run(env_file)
    values = _values(env_file)
    assert not any(values[name].startswith("<") for name in NAMES)
    assert len(base64.b64decode(values["AES_KEY_BASE64"], validate=True)) == 32
    assert not any(c in values[name] for name in NAMES for c in "#$")
    out = capsys.readouterr().out
    assert "Generated POSTGRES_PASSWORD, AES_KEY_BASE64, ADMIN_USER_PASSWORD" in out
    assert not any(values[name] in out for name in NAMES)


def test_keeps_values_already_set(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    env_file = tmp_path / ".env.test"
    kept = {name: f"keep-{n}" for n, name in enumerate(NAMES)}
    env_file.write_text("".join(f"{name}={value}\n" for name, value in kept.items()))
    _run(env_file)
    assert _values(env_file) == kept
    assert "already set" in capsys.readouterr().out


def test_a_later_assignment_counts_as_set(tmp_path: Path) -> None:
    # CI appends real values below the copied example's placeholders: those are the values in use.
    env_file = tmp_path / ".env.test"
    env_file.write_text("".join(f"{name}=<placeholder>\n{name}=set-later\n" for name in NAMES))
    _run(env_file)
    assert env_file.read_text().count("set-later") == len(NAMES)


def test_fills_only_what_is_missing(tmp_path: Path) -> None:
    env_file = tmp_path / ".env.test"
    env_file.write_text("SOME_VAR=hello\nPOSTGRES_PASSWORD=mine\nADMIN_USER_PASSWORD=\n")
    _run(env_file)
    values = _values(env_file)
    assert values["POSTGRES_PASSWORD"] == "mine"  # pragma: allowlist secret
    assert values["ADMIN_USER_PASSWORD"]
    assert values["AES_KEY_BASE64"]
    assert values["SOME_VAR"] == "hello"


def test_missing_env_file_exits(tmp_path: Path) -> None:
    with pytest.raises(SystemExit):
        _run(tmp_path / "absent.env")
