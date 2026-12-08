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

"""The Secret that carries a Snowflake trust's private key into data-access-api (FLIP#2355).

The kit names the key as a path; the script reads it, refuses what the service could not load, and
`make deploy-release` runs it before Helm for a kit with OMOP_BACKEND=snowflake.
"""

import base64
import importlib.util
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

CHART_DIR = Path(__file__).resolve().parent.parent
SCRIPT = CHART_DIR / "scripts" / "snowflake_key_secret.py"
_spec = importlib.util.spec_from_file_location("snowflake_key_secret", SCRIPT)
snowflake_key_secret = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(snowflake_key_secret)

# The framing of a key, with no key in it: the script checks the form, the service loads the key.
PEM = b"-----BEGIN PRIVATE KEY-----\nbm90IGEga2V5\n-----END PRIVATE KEY-----\n"  # pragma: allowlist secret

needs_make = pytest.mark.skipif(shutil.which("make") is None, reason="make is not installed")


def _kit(tmp_path: Path, key: bytes = PEM, **lines: str) -> dict[str, str]:
    (tmp_path / "key.p8").write_bytes(key)
    return {"OMOP_BACKEND": "snowflake", "SNOWFLAKE_PRIVATE_KEY_FILE": str(tmp_path / "key.p8"), **lines}


def test_the_key_travels_byte_for_byte_and_alone(tmp_path):
    assert snowflake_key_secret.secret_data(_kit(tmp_path)) == {"private-key": PEM}


def test_an_encrypted_key_takes_its_passphrase_along(tmp_path):
    key = PEM.replace(b"PRIVATE KEY", b"ENCRYPTED PRIVATE KEY")
    data = snowflake_key_secret.secret_data(_kit(tmp_path, key, SNOWFLAKE_PRIVATE_KEY_PASSPHRASE="open sesame"))
    assert data == {"private-key": key, "passphrase": b"open sesame"}


def test_a_relative_path_resolves_against_the_trust_tree(tmp_path):
    (tmp_path / "keys").mkdir()
    (tmp_path / "keys" / "snowflake.p8").write_bytes(PEM)
    kit = {"OMOP_BACKEND": "snowflake", "SNOWFLAKE_PRIVATE_KEY_FILE": "keys/snowflake.p8"}  # pragma: allowlist secret
    assert snowflake_key_secret.secret_data(kit, trust_dir=tmp_path) == {"private-key": PEM}


@pytest.mark.parametrize(
    ("kit", "said"),
    [
        ({"SNOWFLAKE_PRIVATE_KEY_FILE": "/k"}, "does not set OMOP_BACKEND=snowflake"),
        ({"OMOP_BACKEND": "snowflake"}, "SNOWFLAKE_PRIVATE_KEY_FILE is not set"),
        ({"OMOP_BACKEND": "snowflake", "SNOWFLAKE_PRIVATE_KEY_FILE": "/no/such/key.p8"}, "could not be read"),
    ],
)
def test_a_kit_with_no_key_to_install_is_refused(kit, said):
    with pytest.raises(ValueError, match=said):
        snowflake_key_secret.secret_data(kit)


@pytest.mark.parametrize(
    "not_a_key",
    [
        b"",
        b"ssh-rsa AAAA",
        b"-----BEGIN RSA PRIVATE KEY-----\nx\n-----END RSA PRIVATE KEY-----\n",  # pragma: allowlist secret
    ],
)
def test_a_file_the_service_could_not_load_is_refused(tmp_path, not_a_key):
    with pytest.raises(ValueError, match="not a PKCS#8 PEM private key"):
        snowflake_key_secret.secret_data(_kit(tmp_path, not_a_key))


def test_the_secret_is_what_the_chart_mounts(tmp_path):
    kit_file = tmp_path / ".env.SF1.stag"
    (tmp_path / "key.p8").write_bytes(PEM)
    kit_file.write_text(f"OMOP_BACKEND=snowflake\nSNOWFLAKE_PRIVATE_KEY_FILE='{tmp_path / 'key.p8'}'\n")
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--kit-file", str(kit_file), "--name", "r-flip-trust-snowflake-key"]
        + ["--namespace", "flip-trust"],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    secret = yaml.safe_load(result.stdout)
    assert (secret["kind"], secret["metadata"]["name"], secret["metadata"]["namespace"]) == (
        "Secret",
        "r-flip-trust-snowflake-key",
        "flip-trust",
    )
    assert {key: base64.b64decode(value) for key, value in secret["data"].items()} == {"private-key": PEM}


def test_a_refusal_prints_no_secret(tmp_path):
    kit_file = tmp_path / ".env.SF1.stag"
    kit_file.write_text("OMOP_BACKEND=snowflake\n")
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--kit-file", str(kit_file), "--name", "n", "--namespace", "ns"],
        capture_output=True,
        text=True,
    )
    assert (result.returncode, result.stdout) == (1, "")
    assert "SNOWFLAKE_PRIVATE_KEY_FILE is not set" in result.stderr


def _deploy_release(tmp_path: Path, kit: str) -> str:
    kit_file = tmp_path / ".env.SF1.stag"
    kit_file.write_text(kit)
    return subprocess.run(
        ["make", "-n", "-C", str(CHART_DIR), "deploy-release", "KIT=SF1", "HUB=stag", f"KIT_FILE={kit_file}"],
        capture_output=True,
        text=True,
        timeout=120,
    ).stdout


@needs_make
def test_a_deploy_of_a_snowflake_kit_installs_the_key_before_helm(tmp_path):
    recipe = _deploy_release(tmp_path, "OMOP_BACKEND=snowflake\n")
    assert "snowflake-key-secret" in recipe
    assert recipe.index("snowflake-key-secret") < recipe.index("upgrade --install")


@needs_make
@pytest.mark.parametrize("kit", ["", "OMOP_BACKEND=\n", "OMOP_BACKEND=postgres\n", "#OMOP_BACKEND=snowflake\n"])
def test_a_deploy_of_any_other_kit_does_not(tmp_path, kit):
    assert "snowflake-key-secret" not in _deploy_release(tmp_path, kit)
