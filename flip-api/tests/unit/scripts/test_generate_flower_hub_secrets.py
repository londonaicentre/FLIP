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
"""Tests for the generate_flower_hub_secrets script."""

from pathlib import Path
from unittest.mock import patch

import pytest

from flip_api.scripts.generate_flower_hub_secrets import main

KEYS = ("FLOWER_SUPEREXEC_SECRET", "FLOWER_SUPERVISOR_KEY")


def _run(env_file: Path, *extra: str) -> None:
    with patch("sys.argv", ["prog", "--env-file", str(env_file), *extra]):
        main()


def _values(env_file: Path) -> dict[str, str]:
    pairs = (line.split("=", 1) for line in env_file.read_text().splitlines() if "=" in line)
    return {key: value for key, value in pairs if key in KEYS}


def test_mints_both_when_empty(tmp_path: Path) -> None:
    env_file = tmp_path / ".env.test"
    env_file.write_text("SOME_VAR=hello\nFLOWER_SUPEREXEC_SECRET=\nFLOWER_SUPERVISOR_KEY=\n")
    _run(env_file)
    assert all(len(value) >= 32 for value in _values(env_file).values())
    assert set(_values(env_file)) == set(KEYS)
    assert "SOME_VAR=hello" in env_file.read_text()


def test_appends_when_absent(tmp_path: Path) -> None:
    env_file = tmp_path / ".env.test"
    env_file.write_text("SOME_VAR=hello\n")
    _run(env_file)
    assert all(_values(env_file).values())
    assert set(_values(env_file)) == set(KEYS)


def test_keeps_existing_values(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    env_file = tmp_path / ".env.test"
    env_file.write_text("FLOWER_SUPEREXEC_SECRET=keep-a\nFLOWER_SUPERVISOR_KEY=keep-b\n")
    _run(env_file)
    assert _values(env_file) == {
        "FLOWER_SUPEREXEC_SECRET": "keep-a",  # pragma: allowlist secret
        "FLOWER_SUPERVISOR_KEY": "keep-b",  # pragma: allowlist secret
    }
    assert "already set" in capsys.readouterr().out


def test_mints_only_the_missing_one(tmp_path: Path) -> None:
    env_file = tmp_path / ".env.test"
    env_file.write_text("FLOWER_SUPEREXEC_SECRET=keep-a\nFLOWER_SUPERVISOR_KEY=\n")
    _run(env_file)
    values = _values(env_file)
    assert values["FLOWER_SUPEREXEC_SECRET"] == "keep-a"  # pragma: allowlist secret
    assert len(values["FLOWER_SUPERVISOR_KEY"]) >= 32


def test_force_regenerates_both(tmp_path: Path) -> None:
    env_file = tmp_path / ".env.test"
    env_file.write_text("FLOWER_SUPEREXEC_SECRET=old-a\nFLOWER_SUPERVISOR_KEY=old-b\n")
    _run(env_file, "--force")
    values = _values(env_file)
    assert values["FLOWER_SUPEREXEC_SECRET"] != "old-a"  # pragma: allowlist secret
    assert values["FLOWER_SUPERVISOR_KEY"] != "old-b"


def test_the_two_values_differ(tmp_path: Path) -> None:
    env_file = tmp_path / ".env.test"
    env_file.write_text("")
    _run(env_file)
    values = _values(env_file)
    assert values["FLOWER_SUPEREXEC_SECRET"] != values["FLOWER_SUPERVISOR_KEY"]


def test_never_prints_a_secret(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    env_file = tmp_path / ".env.test"
    env_file.write_text("")
    _run(env_file)
    out = capsys.readouterr().out
    assert not any(value in out for value in _values(env_file).values())


def test_missing_env_file_exits(tmp_path: Path) -> None:
    with pytest.raises(SystemExit):
        _run(tmp_path / "absent.env")
