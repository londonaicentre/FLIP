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

"""The access-request form's limits against Postgres: one pending request per address, matched ignoring case
(FLIP#2129), and at most ``ACCESS_REQUEST_EMAILS_PER_DAY`` admin emails a day (FLIP#2131)."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func
from sqlmodel import select

from flip_api.config import get_settings
from flip_api.db.models.user_models import AccessRequest
from flip_api.domain.schemas.status import AccessRequestStatus
from flip_api.utils.constants import ACCESS_REQUEST_EMAILS_PER_DAY


@pytest.fixture(autouse=True)
def console_backend(monkeypatch):
    """Pin the console email backend, as ``test_console_email_backend.py`` does."""
    monkeypatch.setattr(get_settings(), "EMAIL_BACKEND", "console")


def _submit(client: TestClient, email: str) -> None:
    response = client.post(
        "/api/users/access",
        json={"email": email, "full_name": "Rae Repeat", "reason_for_access": "Testing repeats"},
    )
    assert response.status_code == 204, response.text


def _rows(session, email: str) -> list[AccessRequest]:
    return list(session.exec(select(AccessRequest).where(func.lower(AccessRequest.email) == email.lower())).all())


def test_repeat_while_pending_is_ignored_whatever_the_case(client: TestClient, session):
    _submit(client, "rae.repeat@example.com")
    _submit(client, "Rae.Repeat@Example.com")

    assert len(_rows(session, "rae.repeat@example.com")) == 1


def test_a_dismissed_request_does_not_block_a_new_one(client: TestClient, session):
    _submit(client, "rae.again@example.com")
    first = _rows(session, "rae.again@example.com")[0]
    first.status = AccessRequestStatus.DISMISSED
    session.add(first)
    session.commit()

    _submit(client, "rae.again@example.com")

    statuses = sorted(row.status for row in _rows(session, "rae.again@example.com"))
    assert statuses == [AccessRequestStatus.DISMISSED, AccessRequestStatus.PENDING]


def test_past_the_daily_cap_a_request_is_stored_but_not_emailed(client: TestClient, session):
    for i in range(ACCESS_REQUEST_EMAILS_PER_DAY):
        _submit(client, f"flood{i}@example.com")

    _submit(client, "one.too.many@example.com")

    assert _rows(session, "flood0@example.com")[0].email_notified is True
    assert _rows(session, "one.too.many@example.com")[0].email_notified is False
