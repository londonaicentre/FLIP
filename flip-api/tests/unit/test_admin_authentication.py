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
"""The Cognito branch of ``admin_authentication`` names what is wrong when it cannot sign in."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError
from pydantic import SecretStr

from tests.integration import utils


class _InvalidParameter(Exception):
    pass


@pytest.fixture
def cognito(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    settings = SimpleNamespace(
        AUTH_BACKEND="cognito",
        AWS_REGION="eu-west-2",
        AWS_PROFILE="dev",
        AWS_COGNITO_USER_POOL_ID="eu-west-2_POOL",
        AWS_COGNITO_APP_CLIENT_ID="client-1",
        ADMIN_USER_PASSWORD=SecretStr("pw"),  # pragma: allowlist secret
    )
    monkeypatch.setattr(utils, "get_settings", lambda: settings)
    client = MagicMock()
    client.exceptions.InvalidParameterException = _InvalidParameter
    # The pool never allows USER_PASSWORD_AUTH, so the first call always fails this way.
    client.initiate_auth.side_effect = _InvalidParameter("USER_PASSWORD_AUTH flow not enabled for this client")
    monkeypatch.setattr(utils.boto3, "Session", MagicMock(return_value=MagicMock(client=lambda *a, **k: client)))
    return client


def test_falls_back_to_the_admin_flow(cognito: MagicMock) -> None:
    cognito.admin_initiate_auth.return_value = {"AuthenticationResult": {"AccessToken": "tok"}}

    assert utils.admin_authentication() == {"scheme": "Bearer", "authorization": "Bearer tok"}
    assert cognito.admin_initiate_auth.call_args.kwargs["AuthFlow"] == "ADMIN_NO_SRP_AUTH"


def test_names_the_missing_permission(cognito: MagicMock) -> None:
    cognito.admin_initiate_auth.side_effect = ClientError(
        {"Error": {"Code": "AccessDeniedException", "Message": "denied"}}, "AdminInitiateAuth"
    )

    with pytest.raises(RuntimeError, match="cognito-idp:AdminInitiateAuth") as raised:
        utils.admin_authentication()
    # Chained to the denial itself, not reported as caused by the expected USER_PASSWORD_AUTH refusal.
    assert isinstance(raised.value.__cause__, ClientError)
    assert raised.value.__cause__.__context__ is None


def test_other_admin_errors_pass_through(cognito: MagicMock) -> None:
    cognito.admin_initiate_auth.side_effect = ClientError(
        {"Error": {"Code": "NotAuthorizedException", "Message": "Incorrect username or password."}},
        "AdminInitiateAuth",
    )

    with pytest.raises(ClientError, match="Incorrect username or password"):
        utils.admin_authentication()


def test_names_the_challenge(cognito: MagicMock) -> None:
    cognito.admin_initiate_auth.return_value = {"ChallengeName": "SOFTWARE_TOKEN_MFA", "Session": "s"}

    with pytest.raises(RuntimeError, match="SOFTWARE_TOKEN_MFA"):
        utils.admin_authentication()
