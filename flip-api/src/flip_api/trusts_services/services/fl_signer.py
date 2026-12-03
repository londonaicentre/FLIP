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
"""Client of the fl-signer, the one service that can sign with the FL nets' root keys (FLIP#1851).

flip-api never holds a root key: it passes on a trust's certificate signing request and gets back a
client certificate. A first issue carries the approving admin's own bearer token, which the signer
verifies for itself; a renewal carries proof of the trust's current key instead.
"""

from datetime import datetime, timezone
from typing import Any

import httpx

from flip_api.config import get_settings
from flip_api.utils.logger import logger

# The org of every FL participant certificate (the O of the centrally provisioned ones).
FL_ORG = "AICentre"
CLIENT_CERTIFICATE_DAYS = 90
_TIMEOUT_SECONDS = 30


class SignerUnavailable(Exception):
    """The signer is not configured, cannot be reached or failed: nothing was decided, try again later."""


class SignerRefused(Exception):
    """The signer answered that it will not sign this request."""

    def __init__(self, status_code: int) -> None:
        super().__init__(f"the FL signer refused the request (HTTP {status_code})")
        self.status_code = status_code


def _call(method: str, path: str, body: dict[str, Any] | None = None) -> Any:
    """One request to the signer. The body may hold a bearer token, so it is never logged."""
    base = get_settings().FL_SIGNER_URL
    # Empty counts as unset: a compose file passes the variable through whether or not it is set.
    if not base:
        raise SignerUnavailable("FL_SIGNER_URL not set")
    try:
        response = httpx.request(method, f"{base.rstrip('/')}{path}", json=body, timeout=_TIMEOUT_SECONDS)
    except httpx.RequestError as e:
        logger.error(f"FL signer unreachable on {path}: {type(e).__name__}")
        raise SignerUnavailable("the FL signer could not be reached") from e
    if response.is_client_error:
        logger.warning(f"FL signer refused {path} (HTTP {response.status_code})")
        raise SignerRefused(response.status_code)
    if not response.is_success:
        logger.error(f"FL signer failed on {path} (HTTP {response.status_code})")
        raise SignerUnavailable(f"the FL signer failed (HTTP {response.status_code})")
    return response.json()


def _issued(reply: dict[str, str]) -> tuple[str, datetime]:
    """The certificate and its expiry as naive UTC, the convention of the timestamp columns."""
    expires_at = datetime.fromisoformat(reply["expires_at"])
    if expires_at.tzinfo is not None:
        expires_at = expires_at.astimezone(timezone.utc).replace(tzinfo=None)
    return reply["certificate"], expires_at


def roots() -> dict[str, str]:
    """Each net's root certificate, ``{"net-1": "<PEM>"}``."""
    return _call("GET", "/roots")


def issue(net: str, name: str, csr: str, approver_token: str) -> tuple[str, datetime]:
    """A client certificate for ``name`` on ``net``, issued on the authority of the admin whose token this is."""
    body = {
        "net": net,
        "name": name,
        "org": FL_ORG,
        "role": "client",
        "csr": csr,
        "days": CLIENT_CERTIFICATE_DAYS,
        "approver_token": approver_token,
    }
    return _issued(_call("POST", "/issue", body))


def renew(net: str, csr: str, current_certificate: str, signature: str) -> tuple[str, datetime]:
    """A certificate for a new key, with the name of ``current_certificate``, whose key signed the request."""
    body = {"net": net, "csr": csr, "current_certificate": current_certificate, "signature": signature}
    return _issued(_call("POST", "/renew", body))
