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

"""HTTP utilities for internal service-to-service calls on the central hub.

Used exclusively by the FL service to communicate with FL Net API endpoints
(e.g. the compose service name fl-api-net-1:8000, or fl-api-net-1.flip.local:8000
on ECS). These are plain HTTP calls between co-located Docker services — no TLS
required. Every call carries the FL API key (``FL_API_KEY`` in ``FL_API_KEY_HEADER``),
which every FL API route but /health requires.

NOT used for hub↔trust communication, which is handled via the task polling
system (trusts poll the hub; see private_services/trust_tasks.py).
"""

from collections.abc import Sequence
from typing import Any

import httpx

from flip_api.config import get_settings
from flip_api.utils.logger import logger


def _headers(request_id: str | None, json_body: bool = False) -> dict[str, str]:
    """The FL API key, plus the tracing id and content type when the call carries them."""
    settings = get_settings()
    headers = {settings.FL_API_KEY_HEADER: settings.FL_API_KEY}
    if request_id:
        headers["x-request-id"] = request_id
    if json_body:
        headers["Content-Type"] = "application/json"
    return headers


def _researcher_refusal(response: httpx.Response) -> str | None:
    """Read only text the FL API explicitly marks for researchers."""
    if response.is_client_error:
        try:
            body = response.json()
        except ValueError:
            return None
        refusal = body.get("refusal") if isinstance(body, dict) else None
        if isinstance(refusal, str) and refusal.strip():
            return refusal
    return None


def fl_api_error_message(error: httpx.HTTPStatusError) -> str:
    """Format an FL API failure for the activity feed without exposing internal details."""
    refusal = _researcher_refusal(error.response)
    if refusal:
        return f"The FL server refused the job: {refusal}"
    return f"The FL server refused the job (HTTP {error.response.status_code})."


def _optional(**kwargs: Any) -> dict[str, Any]:
    """The keyword arguments that were given, so httpx keeps its own defaults for the rest."""
    return {key: value for key, value in kwargs.items() if value is not None}


def http_get(
    url: str,
    request_id: str | None = None,
    timeout: float | None = None,
    params: Sequence[tuple[str, str]] | None = None,
) -> Any:
    """Perform an HTTP GET request to the specified URL with optional request ID for tracing.

    Args:
        url (str): The URL to GET.
        request_id (str | None): Optional value for the ``x-request-id`` header used for
            distributed tracing.
        timeout (float | None): Optional request timeout in seconds. When None, httpx defaults
            are used (5s) — too tight for slower Flower FL API endpoints, so pass an explicit
            value for those (see ``check_client_status``).
        params (Sequence[tuple[str, str]] | None): Optional query parameters; a key may repeat.

    Returns:
        Any: Parsed JSON body when the response is JSON; otherwise the raw response text.

    Raises:
        httpx.RequestError: If the request cannot be sent (connection, timeout, etc.).
        httpx.HTTPStatusError: If the response status is 4xx/5xx (via ``raise_for_status``).
    """
    headers = _headers(request_id)
    with httpx.Client() as client:
        try:
            response = client.get(url, headers=headers, **_optional(timeout=timeout, params=params))
            response.raise_for_status()
            try:
                return response.json()
            except ValueError:
                return response.text
        except httpx.RequestError as e:
            logger.error(f"HTTP GET failed for {url}: {e}")
            raise


def http_post(
    url: str,
    request_id: str | None = None,
    data: dict | None = None,
    timeout: float | None = None,
    params: Sequence[tuple[str, str]] | None = None,
) -> Any:
    """Perform an HTTP POST request to the specified URL with optional request ID for tracing.

    Args:
        url (str): The URL to POST to.
        request_id (str | None): Optional value for the ``x-request-id`` header used for
            distributed tracing.
        data (dict | None): JSON-serialisable body to send.
        timeout (float | None): Optional request timeout in seconds. When None, httpx defaults
            are used.
        params (Sequence[tuple[str, str]] | None): Optional query parameters; a key may repeat.

    Returns:
        Any: Parsed JSON body when the response is JSON; otherwise the raw response text.

    Raises:
        httpx.RequestError: If the request cannot be sent (connection, timeout, etc.).
        httpx.HTTPStatusError: If the response status is 4xx/5xx (via ``raise_for_status``).
    """
    headers = _headers(request_id, json_body=True)
    with httpx.Client() as client:
        try:
            response = client.post(url, headers=headers, json=data, **_optional(timeout=timeout, params=params))

            response.raise_for_status()
            try:
                return response.json()
            except ValueError:
                return response.text
        except httpx.RequestError as e:
            logger.error(f"HTTP POST failed for {url}: {e}")
            raise


def http_put(url: str, data: dict, timeout: float | None = None) -> None:
    """Perform an HTTP PUT request with a JSON body, for routes that answer with no content.

    Args:
        url (str): The URL to PUT to.
        data (dict): JSON-serialisable body to send.
        timeout (float | None): Optional request timeout in seconds. When None, httpx defaults are used.

    Raises:
        httpx.RequestError: If the request cannot be sent (connection, timeout, etc.).
        httpx.HTTPStatusError: If the response status is 4xx/5xx (via ``raise_for_status``).
    """
    with httpx.Client() as client:
        try:
            response = client.put(url, headers=_headers(None, json_body=True), json=data, **_optional(timeout=timeout))
            response.raise_for_status()
        except httpx.RequestError as e:
            logger.error(f"HTTP PUT failed for {url}: {e}")
            raise


def http_delete(
    url: str,
    request_id: str | None = None,
    params: Sequence[tuple[str, str]] | None = None,
    timeout: float | None = None,
) -> Any:
    """Perform an HTTP DELETE request to the specified URL with optional request ID for tracing.

    Args:
        url (str): The URL to DELETE.
        request_id (str | None): Optional value for the ``x-request-id`` header used for
            distributed tracing.
        params (Sequence[tuple[str, str]] | None): Optional query parameters; a key may repeat.
        timeout (float | None): Optional request timeout in seconds. When None, httpx defaults are used.

    Returns:
        Any: Parsed JSON body when the response is JSON; otherwise the raw response text.

    Raises:
        httpx.RequestError: If the request cannot be sent (connection, timeout, etc.).
        httpx.HTTPStatusError: If the response status is 4xx/5xx (via ``raise_for_status``).
    """
    headers = _headers(request_id)
    with httpx.Client() as client:
        try:
            response = client.delete(url, headers=headers, **_optional(params=params, timeout=timeout))
            response.raise_for_status()
            try:
                return response.json()
            except ValueError:
                return response.text
        except httpx.RequestError as e:
            logger.error(f"HTTP DELETE failed for {url}: {e}")
            raise
