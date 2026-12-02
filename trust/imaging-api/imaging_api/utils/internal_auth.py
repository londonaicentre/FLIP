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

"""Trust-internal service authentication for the imaging-api.

The imaging-api proxies privileged XNAT operations using a service account.
Without caller authentication, any container on the trust Docker network or
any operator with SSM port-forward access can drive those operations as the
service account. Every router except ``/health`` therefore requires a
shared-secret header, compared in constant time, and the secret depends on
who the router serves:

- ``authenticate_internal_service`` — the per-trust ``TRUST_INTERNAL_SERVICE_KEY``,
  held by trust-api. Guards every control route (projects, users, PACS, retrieval).
- ``authenticate_fl_client`` — the fl-client's key, ``fl_client_key()`` of the
  trust-internal key. Guards only the image download/upload routes a job uses.

The fl-client runs researcher code, so it never holds the trust-internal key:
anything in its process could read it and drive the control routes. The
derivation is one-way, so its key opens the job routes and nothing else, and
services that hold the trust-internal key derive it rather than carry a second
secret; rotating the trust-internal key rotates both.

It is deliberately distinct from the per-job credential that protects
fl-server → flip-api on the Central Hub: a leaked trust key only compromises
that trust's APIs, and a hub credential cannot drive any trust.
"""

import hashlib
import hmac

from fastapi import HTTPException, Security, status
from fastapi.security.api_key import APIKeyHeader

from imaging_api.config import get_settings
from imaging_api.utils.logger import logger

_settings = get_settings()

internal_key_header_scheme = APIKeyHeader(
    name=_settings.TRUST_INTERNAL_SERVICE_KEY_HEADER,
    auto_error=False,
)


def fl_client_key(internal_key: str) -> str:
    """Derive the fl-client's key from the trust-internal key.

    Must match data-access-api, the trust Makefile and the Helm chart, which hand the result to the fl-client.

    Args:
        internal_key (str): The per-trust ``TRUST_INTERNAL_SERVICE_KEY``.

    Returns:
        str: The hex SHA-256 of ``flip-fl-client:<internal_key>``.
    """
    return hashlib.sha256(f"flip-fl-client:{internal_key}".encode()).hexdigest()


def _verify(api_key: str | None, expected: str, other: str, other_holder: str) -> None:
    """Refuse a request whose key is not ``expected``; ``other`` is the key of the other kind of caller."""
    if not api_key:
        logger.warning("Trust-internal service authentication failed: key missing from request.")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated: trust-internal service key is missing.",
        )

    if not expected:
        # Fail closed: refusing to start without the key would block /health too.
        # Returning 401 keeps health checks working while blocking every privileged route.
        logger.warning("Trust-internal service authentication failed: TRUST_INTERNAL_SERVICE_KEY not configured.")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Trust-internal service auth not configured.",
        )

    if not hmac.compare_digest(api_key.encode(), expected.encode()):
        if other and hmac.compare_digest(api_key.encode(), other.encode()):
            # Not a wrong key: the caller is not one this route serves, or it and this service were
            # started from different releases (the fl-client held the trust-internal key before 0.17).
            logger.warning(f"Trust-internal service authentication failed: the caller sent {other_holder} key.")
        else:
            logger.warning("Trust-internal service authentication failed: invalid key.")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid trust-internal service key.",
        )


def authenticate_internal_service(api_key: str | None = Security(internal_key_header_scheme)) -> None:
    """Authenticate trust-api, the only caller of the control routes.

    Args:
        api_key (str | None): The plaintext key from the request header.

    Raises:
        HTTPException: 401 if the key is missing, unconfigured, or invalid.
    """
    internal_key = get_settings().TRUST_INTERNAL_SERVICE_KEY
    _verify(api_key, internal_key, fl_client_key(internal_key) if internal_key else "", "the fl-client's")


def authenticate_fl_client(api_key: str | None = Security(internal_key_header_scheme)) -> None:
    """Authenticate the fl-client on the image download/upload routes.

    Args:
        api_key (str | None): The fl-client's key from the request header.

    Raises:
        HTTPException: 401 if the key is missing, unconfigured, or invalid.
    """
    internal_key = get_settings().TRUST_INTERNAL_SERVICE_KEY
    _verify(api_key, fl_client_key(internal_key) if internal_key else "", internal_key, "the trust-internal")
