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

"""Unit tests for the fl-signer client (FLIP#1851): what it sends, and how a failure is told from a refusal."""

import logging
from datetime import datetime
from unittest.mock import patch

import httpx
import pytest

from flip_api.config import get_settings
from flip_api.trusts_services.services import fl_signer

TOKEN = "the-admins-bearer-token"  # pragma: allowlist secret


@pytest.fixture
def signer(monkeypatch):
    """A configured signer whose one HTTP call is answered by the test."""
    monkeypatch.setattr(get_settings(), "FL_SIGNER_URL", "http://fl-signer:8080/")

    def answer(status: int = 200, json: object = None, error: Exception | None = None):
        response = httpx.Response(status, json=json, request=httpx.Request("POST", "http://fl-signer:8080"))
        return patch.object(httpx, "request", side_effect=error, return_value=response)

    return answer


@pytest.mark.parametrize("unset", [None, ""])
def test_an_unset_or_empty_signer_is_unavailable_and_nothing_is_sent(monkeypatch, unset):
    monkeypatch.setattr(get_settings(), "FL_SIGNER_URL", unset)

    with patch.object(httpx, "request") as request, pytest.raises(fl_signer.SignerUnavailable):
        fl_signer.roots()

    request.assert_not_called()


def test_issue_sends_the_hubs_name_and_org_and_the_approvers_token(signer):
    reply = {"certificate": "CERT", "expires_at": "2027-03-01T12:00:00Z"}

    with signer(json=reply) as request:
        certificate, expires_at = fl_signer.issue("net-1", "Trust_3", "CSR", TOKEN)

    assert request.call_args.args == ("POST", "http://fl-signer:8080/issue")
    assert request.call_args.kwargs["json"] == {
        "net": "net-1",
        "name": "Trust_3",
        "org": "AICentre",
        "role": "client",
        "csr": "CSR",
        "days": 90,
        "approver_token": TOKEN,
    }
    assert certificate == "CERT"
    # Naive UTC, like every timestamp column.
    assert expires_at == datetime(2027, 3, 1, 12, 0)


def test_renew_sends_the_proof_and_no_token(signer):
    with signer(json={"certificate": "CERT", "expires_at": "2027-03-01T13:00:00+01:00"}) as request:
        _, expires_at = fl_signer.renew("net-2", "CSR", "CURRENT", "c2ln")

    assert request.call_args.args == ("POST", "http://fl-signer:8080/renew")
    assert request.call_args.kwargs["json"] == {
        "net": "net-2",
        "csr": "CSR",
        "current_certificate": "CURRENT",
        "signature": "c2ln",
    }
    assert expires_at == datetime(2027, 3, 1, 12, 0)


def test_roots_are_returned_as_the_signer_gives_them(signer):
    with signer(json={"net-1": "ROOT"}) as request:
        assert fl_signer.roots() == {"net-1": "ROOT"}

    assert request.call_args.args == ("GET", "http://fl-signer:8080/roots")


@pytest.mark.parametrize("status", [400, 401, 403, 422])
def test_a_client_error_is_a_refusal(signer, status):
    with signer(status=status, json={"detail": "no"}), pytest.raises(fl_signer.SignerRefused) as refused:
        fl_signer.issue("net-1", "Trust_3", "CSR", TOKEN)

    assert refused.value.status_code == status


def test_a_server_error_or_no_answer_is_unavailable(signer):
    for status in (500, 503):
        with signer(status=status, json={}), pytest.raises(fl_signer.SignerUnavailable):
            fl_signer.issue("net-1", "Trust_3", "CSR", TOKEN)
    with signer(error=httpx.ConnectError("down")), pytest.raises(fl_signer.SignerUnavailable):
        fl_signer.issue("net-1", "Trust_3", "CSR", TOKEN)


def test_the_approvers_token_is_never_logged(signer, caplog):
    with caplog.at_level(logging.DEBUG):
        for failure in ({"status": 403, "json": {"detail": TOKEN}}, {"error": httpx.ConnectError(TOKEN)}):
            with signer(**failure), pytest.raises((fl_signer.SignerRefused, fl_signer.SignerUnavailable)):
                fl_signer.issue("net-1", "Trust_3", "CSR", TOKEN)

    assert "FL signer" in caplog.text
    assert TOKEN not in caplog.text
