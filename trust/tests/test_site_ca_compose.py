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
"""The site CA overlay hands the kit's CA bundle to trust-api alone (FLIP#2316)."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

TRUST = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TRUST.parent / "tests"))
from make_dry_run import KIT  # noqa: E402

BUNDLE = "/etc/ssl/certs/ca-certificates.crt"
IN_CONTAINER = "/etc/ssl/certs/site-ca-bundle.crt"


@pytest.mark.parametrize("env", ["prod", "development"])
def test_trust_api_alone_verifies_against_the_kits_bundle(tmp_path, env):
    if not shutil.which("docker"):
        pytest.skip("Docker Compose CLI is needed (no daemon required)")
    kit = tmp_path / "kit"
    kit.write_text(KIT + f"SITE_CA_BUNDLE={BUNDLE}\n")
    compose = TRUST / "deploy" / "compose"
    result = subprocess.run(
        ["docker", "compose", "--env-file", str(kit), "--project-directory", str(TRUST)]
        + ["-f", str(compose / f"compose_trust.{env}.yml"), "-f", str(compose / "compose_trust.site-ca.yml")]
        + ["config", "--format", "json"],
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    services = json.loads(result.stdout)["services"]
    assert {name for name, svc in services.items() if "SSL_CERT_FILE" in (svc.get("environment") or {})} == {
        "trust-api"
    }
    trust_api = services["trust-api"]
    assert trust_api["environment"]["SSL_CERT_FILE"] == IN_CONTAINER
    # Exactly this: a `bind.create_host_path` here would let Docker create a directory at a mistyped path.
    assert {"type": "bind", "source": BUNDLE, "target": IN_CONTAINER, "read_only": True} in trust_api["volumes"]
