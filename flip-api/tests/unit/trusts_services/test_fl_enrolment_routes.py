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

"""Unit tests for the FL enrolment routes (FLIP#1851): who may call which, and what each hands the service."""

from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials

from flip_api.db.models.main_models import Trust
from flip_api.db.models.user_models import PermissionRef
from flip_api.domain.schemas.trusts import FLEnrolmentApproval
from flip_api.main import app
from flip_api.trusts_services import fl_enrolment as routes

MODULE = "flip_api.trusts_services.fl_enrolment"


@pytest.fixture
def trust() -> Trust:
    return Trust(id=uuid4(), name="GSTT")


@pytest.fixture
def db(trust) -> MagicMock:
    session = MagicMock()
    session.get.return_value = trust
    return session


def _caller(hub_admin: bool = False, trust_admin: bool = False):
    """Patch the two permission checks to describe one caller."""
    return (
        patch(f"{MODULE}.has_permissions", return_value=hub_admin),
        patch(f"{MODULE}.has_trust_permissions", return_value=trust_admin),
    )


def test_every_route_is_registered_under_the_api_prefix():
    registered = {(method, route.path) for route in app.routes for method in getattr(route, "methods", ())}

    assert {
        ("POST", "/api/trust/fl-enrolment"),
        ("GET", "/api/trust/fl-enrolment"),
        ("GET", "/api/trust/{trust_id}/fl-enrolment"),
        ("POST", "/api/trust/{trust_id}/fl-enrolment/{enrolment_id}/approve"),
        ("POST", "/api/trust/{trust_id}/fl-enrolment/{enrolment_id}/reject"),
        ("DELETE", "/api/trust/{trust_id}/fl-enrolment"),
    } <= registered


def test_a_trust_with_no_request_gets_a_404(trust):
    with patch(f"{MODULE}.fl_enrolment.latest_for_trust", return_value=None):
        with pytest.raises(HTTPException) as missing:
            routes.get_own_fl_enrolment.__wrapped__(request=MagicMock(), db=MagicMock(), authenticated_trust=trust)

    assert missing.value.status_code == 404


def test_the_trusts_own_admin_may_read_but_not_decide(trust, db):
    user = uuid4()
    hub, own = _caller(trust_admin=True)
    with hub, own as scoped, patch(f"{MODULE}.fl_enrolment") as service:
        routes.get_fl_enrolment(trust_id=trust.id, db=db, user_id=user, idp=MagicMock())
        scoped.assert_called_once_with(user, [PermissionRef.CAN_MANAGE_TRUST_KIT], trust.id, db)

        decisions = (
            lambda: routes.approve_fl_enrolment(
                trust_id=trust.id,
                enrolment_id=uuid4(),
                body=FLEnrolmentApproval(fingerprint="SHA256:x"),
                db=db,
                user_id=user,
                credentials=HTTPAuthorizationCredentials(scheme="Bearer", credentials="token"),
            ),
            lambda: routes.reject_fl_enrolment(trust_id=trust.id, enrolment_id=uuid4(), db=db, user_id=user),
            lambda: routes.revoke_fl_enrolment(trust_id=trust.id, db=db, user_id=user),
        )
        for decide in decisions:
            with pytest.raises(HTTPException) as refused:
                decide()
            assert refused.value.status_code == 403

    service.approve.assert_not_called()
    service.reject.assert_not_called()
    service.revoke.assert_not_called()


def test_anyone_else_is_refused_and_an_unknown_trust_is_a_404(trust, db):
    hub, own = _caller()
    with hub, own, pytest.raises(HTTPException) as refused:
        routes.get_fl_enrolment(trust_id=trust.id, db=db, user_id=uuid4(), idp=MagicMock())
    assert refused.value.status_code == 403

    db.get.return_value = None
    with pytest.raises(HTTPException) as missing:
        routes.get_fl_enrolment(trust_id=uuid4(), db=db, user_id=uuid4(), idp=MagicMock())
    assert missing.value.status_code == 404


def test_approve_hands_the_signer_the_admins_own_token_and_answers_nothing(trust, db):
    user, enrolment = uuid4(), uuid4()
    hub, own = _caller(hub_admin=True)
    with hub, own, patch(f"{MODULE}.fl_enrolment") as service:
        answer = routes.approve_fl_enrolment(
            trust_id=trust.id,
            enrolment_id=enrolment,
            body=FLEnrolmentApproval(fingerprint="SHA256:abc"),
            db=db,
            user_id=user,
            credentials=HTTPAuthorizationCredentials(scheme="Bearer", credentials="the-admins-token"),
        )

    assert answer is None
    service.approve.assert_called_once_with(trust, enrolment, "SHA256:abc", user, "the-admins-token", db)


def test_the_decision_routes_answer_with_no_content():
    by_path = {(m, r.path): r for r in app.routes for m in getattr(r, "methods", ())}

    for key in (
        ("POST", "/api/trust/{trust_id}/fl-enrolment/{enrolment_id}/approve"),
        ("POST", "/api/trust/{trust_id}/fl-enrolment/{enrolment_id}/reject"),
        ("DELETE", "/api/trust/{trust_id}/fl-enrolment"),
    ):
        assert by_path[key].status_code == 204
