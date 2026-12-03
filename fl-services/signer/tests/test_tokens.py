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

import time

import pytest

from fl_signer.certificates import Refusal
from fl_signer.tokens import ApproverTokens
from tests.conftest import AUDIENCE, SUBJECT, new_key


@pytest.fixture
def tokens(settings):
    return ApproverTokens(settings)


def refused(tokens: ApproverTokens, token: str) -> int:
    with pytest.raises(Refusal) as refusal:
        tokens.subject(token)
    return refusal.value.status_code


def test_a_keycloak_access_token_names_its_subject(tokens, idp):
    assert tokens.subject(idp.token()) == SUBJECT


def test_a_keycloak_audience_may_be_a_single_string(tokens, idp):
    assert tokens.subject(idp.token(aud=AUDIENCE)) == SUBJECT


def test_a_cognito_access_token_names_its_subject(tokens, idp):
    assert tokens.subject(idp.cognito_token()) == SUBJECT


def test_the_keys_come_from_the_issuers_discovery_document_once(settings, idp):
    tokens = ApproverTokens(settings)
    idp.requests.clear()

    tokens.subject(idp.token())
    tokens.subject(idp.token())

    assert idp.requests == ["/realms/flip/.well-known/openid-configuration", "/realms/flip/certs"]


def test_a_jwks_url_replaces_discovery(settings, idp):
    tokens = ApproverTokens(settings.model_copy(update={"SIGNER_OIDC_JWKS_URL": f"{idp.issuer}/certs"}))
    idp.requests.clear()

    assert tokens.subject(idp.token()) == SUBJECT
    assert idp.requests == ["/realms/flip/certs"]


@pytest.mark.parametrize(
    "claims",
    [
        {"iss": "https://elsewhere.example/realms/flip"},
        {"exp": int(time.time()) - 10},
        {"exp": None},
        {"sub": None},
        {"aud": ["account"]},
        {"aud": None},
        {"aud": None, "azp": AUDIENCE},  # mirrors flip-api: Keycloak binds by aud, not azp
        {"typ": "ID"},
        {"typ": "Refresh"},
    ],
)
def test_a_keycloak_token_that_breaks_a_rule_is_refused(tokens, idp, claims):
    assert refused(tokens, idp.token(**claims)) == 401


@pytest.mark.parametrize(
    "claims",
    [{"token_use": "id"}, {"client_id": "another-client"}, {"client_id": None}, {"token_use": "id", "aud": AUDIENCE}],
)
def test_a_cognito_token_that_breaks_a_rule_is_refused(tokens, idp, claims):
    assert refused(tokens, idp.cognito_token(**claims)) == 401


def test_a_token_signed_by_another_key_is_refused(tokens, idp):
    assert refused(tokens, idp.token(key=new_key())) == 401


def test_a_token_with_an_unknown_kid_or_no_signature_is_refused(tokens, idp):
    import jwt

    payload = {"iss": idp.issuer, "sub": SUBJECT, "exp": int(time.time()) + 60, "typ": "Bearer", "aud": AUDIENCE}
    assert refused(tokens, jwt.encode(payload, idp.key, algorithm="RS256", headers={"kid": "other"})) == 401
    assert refused(tokens, jwt.encode(payload, "x" * 32, algorithm="HS256", headers={"kid": "k1"})) == 401
    assert refused(tokens, "not-a-token") == 401


def test_the_subject_allowlist(settings, idp):
    allowed = ApproverTokens(settings.model_copy(update={"SIGNER_APPROVER_SUBJECTS": [SUBJECT]}))
    others = ApproverTokens(settings.model_copy(update={"SIGNER_APPROVER_SUBJECTS": ["someone-else"]}))

    assert allowed.subject(idp.token()) == SUBJECT
    assert refused(others, idp.token()) == 403


def test_the_two_lists_are_independent(settings, idp):
    trust_only = ApproverTokens(
        settings.model_copy(update={"ENV": "production", "SIGNER_APPROVER_SUBJECTS": [SUBJECT]})
    )
    hub_only = ApproverTokens(
        settings.model_copy(update={"ENV": "production", "SIGNER_HUB_APPROVER_SUBJECTS": [SUBJECT]})
    )

    assert trust_only.subject(idp.token()) == SUBJECT
    assert hub_only.subject(idp.token(), hub=True) == SUBJECT
    for tokens, hub in ((trust_only, True), (hub_only, False)):
        with pytest.raises(Refusal, match="no approver is configured") as refusal:
            tokens.subject(idp.token(), hub=hub)
        assert refusal.value.status_code == 403


def test_a_listed_trust_approver_is_not_a_hub_approver(settings, idp):
    lists = {"SIGNER_APPROVER_SUBJECTS": [SUBJECT], "SIGNER_HUB_APPROVER_SUBJECTS": ["someone-else"]}
    for env in ("development", "production"):
        tokens = ApproverTokens(settings.model_copy(update={"ENV": env} | lists))
        assert tokens.subject(idp.token()) == SUBJECT
        with pytest.raises(Refusal, match="may not issue") as refusal:
            tokens.subject(idp.token(), hub=True)
        assert refusal.value.status_code == 403


@pytest.mark.parametrize("env", ["production", "staging"])
@pytest.mark.parametrize("hub", [False, True])
def test_an_empty_list_refuses_every_token_outside_development(settings, idp, env, hub):
    tokens = ApproverTokens(settings.model_copy(update={"ENV": env}))
    for token in (idp.token(), idp.cognito_token(), "not-a-token"):
        with pytest.raises(Refusal, match="no approver is configured") as refusal:
            tokens.subject(token, hub=hub)
        assert refusal.value.status_code == 403


@pytest.mark.parametrize("hub", [False, True])
def test_an_empty_list_admits_any_valid_token_in_development(settings, idp, hub):
    assert ApproverTokens(settings).subject(idp.token(), hub=hub) == SUBJECT


def test_an_unreachable_issuer_is_a_503_not_a_refused_token(settings, idp):
    # Port 9 (discard) on loopback: nothing listens there.
    discovery = ApproverTokens(settings.model_copy(update={"SIGNER_OIDC_ISSUER": "http://127.0.0.1:9/realms/flip"}))
    jwks = ApproverTokens(settings.model_copy(update={"SIGNER_OIDC_JWKS_URL": "http://127.0.0.1:9/certs"}))

    assert refused(discovery, idp.token()) == 503
    assert refused(jwks, idp.token()) == 503
