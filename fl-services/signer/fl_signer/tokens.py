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

"""Verifying the approver's bearer token.

The same rules as flip-api's verifier (``flip_api/auth/token_verifier.py``): RS256, exact issuer,
and the provider's own way of binding an access token to a client: Cognito's ``token_use`` and
``client_id``, Keycloak's ``typ`` and ``aud``.
"""

import json
import urllib.request
from typing import Any

import jwt
from jwt import PyJWKClient

from fl_signer.certificates import Refusal
from fl_signer.config import Settings


def _is_for(claims: dict[str, Any], audience: str) -> bool:
    if "token_use" in claims:  # Cognito: ID tokens carry "id" and no client_id
        return claims["token_use"] == "access" and claims.get("client_id") == audience
    aud = claims.get("aud", [])
    return claims.get("typ") == "Bearer" and audience in ([aud] if isinstance(aud, str) else aud)


class ApproverTokens:
    """Checks approver tokens against one issuer."""

    def __init__(self, settings: Settings) -> None:
        self._issuer = settings.SIGNER_OIDC_ISSUER
        self._audience = settings.SIGNER_OIDC_AUDIENCE
        self._jwks_url = settings.SIGNER_OIDC_JWKS_URL
        # Keyed by "is this for /issue-hub": being listed for one route allows nothing on the other.
        self._subjects = {
            False: frozenset(settings.SIGNER_APPROVER_SUBJECTS),
            True: frozenset(settings.SIGNER_HUB_APPROVER_SUBJECTS),
        }
        # Only development may run without a list: any signed-in user holds a valid token.
        self._open = settings.ENV == "development"
        self._jwks: PyJWKClient | None = None

    def _jwks_client(self) -> PyJWKClient:
        # Built once: PyJWKClient caches the key set and refetches on an unknown kid.
        if self._jwks is None:
            url = self._jwks_url
            if url is None:
                if not self._issuer.startswith(("https://", "http://")):
                    raise ValueError("SIGNER_OIDC_ISSUER is not an http(s) URL")
                with urllib.request.urlopen(f"{self._issuer}/.well-known/openid-configuration", timeout=5) as reply:
                    url = json.load(reply)["jwks_uri"]
            self._jwks = PyJWKClient(url, cache_keys=True, max_cached_keys=16, lifespan=300, timeout=5)
        return self._jwks

    def subject(self, token: str, hub: bool = False) -> str:
        """The ``sub`` of a valid token whose bearer may approve.

        Args:
            token: The approver's bearer token.
            hub: Check the ``/issue-hub`` list instead of the ``/issue`` one.

        Raises:
            Refusal: 401 for a token that does not verify, 403 for a subject that is not listed or
                when no approver is configured, 503 when the issuer's keys cannot be fetched.
        """
        subjects = self._subjects[hub]
        if not subjects and not self._open:
            raise Refusal(403, "no approver is configured")
        try:
            key = self._jwks_client().get_signing_key_from_jwt(token).key
            claims = jwt.decode(
                token,
                key,
                algorithms=["RS256"],
                issuer=self._issuer,
                options={"verify_aud": False, "require": ["exp", "iss", "sub"]},
            )
        except jwt.exceptions.PyJWKClientConnectionError:
            raise Refusal(503, "could not fetch the issuer's signing keys") from None
        except (jwt.InvalidTokenError, jwt.exceptions.PyJWKClientError):
            raise Refusal(401, "approver_token does not verify") from None
        except (OSError, ValueError, KeyError):
            raise Refusal(503, "could not read the issuer's OpenID configuration") from None
        if not _is_for(claims, self._audience):
            raise Refusal(401, "approver_token is not an access token for this hub")
        if subjects and claims["sub"] not in subjects:
            raise Refusal(403, "this approver may not issue certificates")
        return claims["sub"]
