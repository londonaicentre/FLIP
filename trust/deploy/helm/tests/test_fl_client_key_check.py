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

"""config/fl_client_key_check.py: the pre-upgrade check of a trust Secret kept outside the release."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import yaml

MODULE = Path(__file__).resolve().parents[1] / "config" / "fl_client_key_check.py"
_spec = importlib.util.spec_from_file_location("fl_client_key_check", MODULE)
assert _spec is not None
assert _spec.loader is not None
check_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check_mod)

INTERNAL_KEY = "abc-123_x"
# fl_client_key("abc-123_x"), pinned alike in the services, the trust Makefile and the chart.
FL_CLIENT_KEY = "a388d819a22203daba57bef3eaa6fbd4abb10a6a720f7630a91756672adce472"  # pragma: allowlist secret


def _secret(tmp_path: Path, **entries: str) -> Path:
    for name, value in entries.items():
        (tmp_path / name.replace("_", "-")).write_text(value)
    return tmp_path


def test_a_secret_with_the_derived_key_passes(tmp_path, capsys):
    secret = _secret(tmp_path, trust_internal_service_key=INTERNAL_KEY, trust_fl_client_key=FL_CLIENT_KEY)
    assert check_mod.main(["check", str(secret)]) == 0
    assert capsys.readouterr().err == ""


def test_a_secret_without_the_entry_is_refused_with_the_command_that_adds_it(tmp_path, capsys):
    secret = _secret(tmp_path, trust_internal_service_key=INTERNAL_KEY)
    assert check_mod.main(["check", str(secret)]) == 1
    err = capsys.readouterr().err
    assert "no `trust-fl-client-key`" in err
    assert "apply-trust-secret" in err


def test_a_key_left_behind_by_a_rotation_is_refused(tmp_path, capsys):
    secret = _secret(tmp_path, trust_internal_service_key="rotated", trust_fl_client_key=FL_CLIENT_KEY)
    assert check_mod.main(["check", str(secret)]) == 1
    assert "was not derived" in capsys.readouterr().err


def test_no_value_is_printed(tmp_path, capsys):
    secret = _secret(tmp_path, trust_internal_service_key="rotated", trust_fl_client_key=FL_CLIENT_KEY)
    check_mod.main(["check", str(secret)])
    out = "".join(capsys.readouterr())
    assert "rotated" not in out.replace("rotated without it", "")
    assert FL_CLIENT_KEY not in out


def test_a_missing_secret_is_refused(tmp_path):
    assert "no `trust-internal-service-key`" in check_mod.check(tmp_path)


def test_the_ci_secret_fixture_passes(tmp_path):
    """CI installs the chart onto ci/test-secret.yaml, a Secret outside the release."""
    fixture = yaml.safe_load((MODULE.parents[1] / "ci" / "test-secret.yaml").read_text())["stringData"]
    for name in ("trust-internal-service-key", "trust-fl-client-key"):
        (tmp_path / name).write_text(fixture[name])
    assert check_mod.check(tmp_path) == ""
