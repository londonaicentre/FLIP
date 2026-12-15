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
"""The Cognito app client allows only the sign-in flows FLIP uses, and no OAuth.

``ALLOW_USER_PASSWORD_AUTH`` and ``ALLOW_USER_AUTH`` let anyone holding the public client ID
send a plaintext password to ``InitiateAuth``; the UI signs in with SRP only. Re-adding one
is a one-word plan diff that does not read as a security change. The OAuth sets must be
written as ``[]`` rather than left out: the AWS provider keeps an omitted Optional+Computed
attribute at its stored value, so deleting the line would quietly keep the old flows.
Static guard over the module source, like the self-signup test.
"""

import re
from pathlib import Path

from tf_source import hcl_block, strip_comments

COGNITO_MAIN_TF = Path(__file__).resolve().parent.parent / "modules" / "cognito" / "main.tf"


def _client() -> str:
    return hcl_block(strip_comments(COGNITO_MAIN_TF.read_text()), 'resource "aws_cognito_user_pool_client" "client"')


def _assignment(block: str, name: str) -> str | None:
    match = re.search(rf"^\s*{name}\s*=\s*(\[[^\]]*\]|\S+)", block, re.MULTILINE)
    return match.group(1) if match else None


def test_client_allows_only_srp_admin_and_refresh_flows() -> None:
    flows = _assignment(_client(), "explicit_auth_flows")
    assert flows is not None, "the app client must set explicit_auth_flows"
    assert set(re.findall(r'"([A-Z_]+)"', flows)) == {
        "ALLOW_USER_SRP_AUTH",
        "ALLOW_ADMIN_USER_PASSWORD_AUTH",
        "ALLOW_REFRESH_TOKEN_AUTH",
    }, f"unexpected explicit_auth_flows {flows}: USER_PASSWORD_AUTH and USER_AUTH accept a plaintext password"


def test_client_has_oauth_off_and_set_explicitly() -> None:
    client = _client()
    assert _assignment(client, "allowed_oauth_flows_user_pool_client") == "false"
    for name in ("allowed_oauth_flows", "allowed_oauth_scopes", "supported_identity_providers"):
        assert _assignment(client, name) == "[]", f"{name} must be written as [] (omitting it keeps the stored value)"
    # flip-api reads callback_urls from live Cognito as the browser CORS allowlist.
    assert _assignment(client, "callback_urls") == "var.callback_urls"
