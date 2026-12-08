# Copyright (c) 2026 Guy's and St Thomas' NHS Foundation Trust & King's College London
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""HUB_DOMAIN, and the ALB_SUBDOMAIN name it replaced in v0.18 (FLIP#2383).

An env file written before v0.18 names the hub's domain ALB_SUBDOMAIN. Until v0.19 the
Makefile still reads it, so such a file plans the same hub instead of an empty domain.
"""

import os
from pathlib import Path

import pytest
from make_probe import probe_make
from test_iam_permissions_boundary import STUB_ENV

AWS_DIR = Path(__file__).resolve().parents[1]
HUB_DOMAIN = "$${TF_VAR_hub_domain-UNSET}"


def _hub_domain(tmp_path: Path, extra_env: dict[str, str]) -> str:
    env_file = tmp_path / ".env.probe-stag"
    env_file.write_text("".join(f"{k}={v}\n" for k, v in {**STUB_ENV, **extra_env}.items()))
    env = {
        k: v for k, v in os.environ.items() if not k.startswith("TF_VAR_") and k not in ("HUB_DOMAIN", "ALB_SUBDOMAIN")
    }
    (value,) = probe_make(AWS_DIR, [HUB_DOMAIN], {"HUB": "stag", "MAIN_ENV_FILE": str(env_file)}, env=env)
    return value


@pytest.mark.parametrize(
    ("extra_env", "expected"),
    [
        ({"HUB_DOMAIN": "new.example.org"}, "new.example.org"),
        ({"ALB_SUBDOMAIN": "old.example.org"}, "old.example.org"),
        ({"HUB_DOMAIN": "new.example.org", "ALB_SUBDOMAIN": "old.example.org"}, "new.example.org"),
    ],
    ids=["new-name", "old-name-only", "new-name-wins"],
)
def test_terraform_gets_the_hub_domain(tmp_path: Path, extra_env: dict[str, str], expected: str) -> None:
    assert _hub_domain(tmp_path, extra_env) == expected
