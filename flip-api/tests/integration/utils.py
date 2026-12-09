# Copyright (c) Guy's and St Thomas' NHS Foundation Trust & King's College London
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

import os

import boto3
from botocore.exceptions import ClientError, ProfileNotFound

from flip_api.auth.identity.keycloak import password_grant
from flip_api.config import get_settings
from flip_api.utils.constants import ADMIN_EMAIL_1 as ADMIN_EMAIL


def admin_authentication():
    """
    Authenticate as an admin user through the configured identity provider.

    Returns the request headers for the hub. Under ``AUTH_BACKEND=keycloak``
    this is the same OIDC password grant the UI uses, against the public URL
    (so the token's ``iss`` is the one flip-api verifies); the refresh token
    is left in ``FLIP_E2E_REFRESH_TOKEN`` for the smoke's ``_maybe_refresh``.
    Under cognito it is the IAM-gated admin flow, which needs AWS credentials.
    """
    settings = get_settings()
    if settings.AUTH_BACKEND == "keycloak":
        assert settings.KEYCLOAK_PUBLIC_URL is not None
        assert settings.ADMIN_USER_PASSWORD is not None
        tokens = password_grant(
            settings.KEYCLOAK_PUBLIC_URL,
            settings.KEYCLOAK_REALM,
            settings.KEYCLOAK_CLIENT_ID,
            ADMIN_EMAIL,
            settings.ADMIN_USER_PASSWORD.get_secret_value(),
        )
        os.environ.setdefault("FLIP_E2E_REFRESH_TOKEN", tokens.get("refresh_token", ""))
        return {"scheme": "Bearer", "authorization": "Bearer " + tokens["access_token"]}

    # Build a client using an explicit profile when available.
    # This avoids surprises when pytest runs in a different environment.
    region = settings.AWS_REGION
    profile = settings.AWS_PROFILE

    try:
        session = boto3.Session(profile_name=profile)  # loads ~/.aws/config
    except ProfileNotFound:
        # Fall back to env/instance-role creds
        session = boto3.Session()

    client = session.client("cognito-idp", region_name=region)

    password = settings.ADMIN_USER_PASSWORD.get_secret_value()
    try:
        response = client.initiate_auth(
            ClientId=settings.AWS_COGNITO_APP_CLIENT_ID,
            AuthFlow="USER_PASSWORD_AUTH",
            AuthParameters={"USERNAME": ADMIN_EMAIL, "PASSWORD": password},
        )
    except client.exceptions.InvalidParameterException as e:
        if "USER_PASSWORD_AUTH" not in str(e):
            raise  # another parameter error (a missing PASSWORD, say): surface it, never return None
        # FLIP's pool never allows USER_PASSWORD_AUTH (deploy/aws/modules/cognito/main.tf lists only
        # SRP, ADMIN_USER_PASSWORD and REFRESH_TOKEN), so the first call always lands here. The admin
        # flow runs outside this handler so its own error is not reported as caused by that one.
        response = None

    if response is None:
        try:
            response = client.admin_initiate_auth(
                UserPoolId=settings.AWS_COGNITO_USER_POOL_ID,
                ClientId=settings.AWS_COGNITO_APP_CLIENT_ID,
                AuthFlow="ADMIN_NO_SRP_AUTH",
                AuthParameters={"USERNAME": ADMIN_EMAIL, "PASSWORD": password},
            )
        except ClientError as err:
            if err.response["Error"]["Code"] != "AccessDeniedException":
                raise
            raise RuntimeError(
                f"Cognito admin sign-in needs cognito-idp:AdminInitiateAuth on the caller (AWS profile "
                f"{profile!r}); the app client allows no other password flow."
            ) from err

    if "AuthenticationResult" not in response:
        raise RuntimeError(
            f"Cognito answered {ADMIN_EMAIL}'s sign-in with the {response.get('ChallengeName')!r} challenge; "
            "this helper needs an admin user with no MFA and no pending password change."
        )
    return {"scheme": "Bearer", "authorization": "Bearer " + response["AuthenticationResult"]["AccessToken"]}
