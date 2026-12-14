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

"""Unit tests for the authenticated trust-list endpoint (GET /trust).

This single list-of-trusts endpoint powers both the trust pickers and the
Connection Status page. It is deliberately NOT admin-gated: every authenticated
role (Researcher, Viewer, Admin) may read it. The fields it returns are benign
trust metadata — no secrets. Creating a trust (POST /admin/trusts) remains
admin-only. The counts that span every project are kept to the callers allowed
to see every project: project counts to CAN_MANAGE_PROJECTS, job counts to hub
admins.
"""

import json
import uuid
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException, status
from fastapi.testclient import TestClient

from flip_api.auth.dependencies import verify_token
from flip_api.db.database import get_session
from flip_api.db.models.main_models import Trust
from flip_api.db.models.user_models import PermissionRef
from flip_api.domain.schemas.private import ServiceHealthEntry, ServiceHealthStatus
from flip_api.domain.schemas.status import JobStatus
from flip_api.main import app
from flip_api.trusts_services.get_trusts import _as_utc_iso, get_trusts

client = TestClient(app)


@pytest.fixture(autouse=True)
def granted():
    """The caller's hub-wide permissions, mocked: none (a user with no role) unless a test adds some."""
    held: set[PermissionRef] = set()
    with patch(
        "flip_api.trusts_services.get_trusts.has_permissions",
        side_effect=lambda _user_id, permissions, _db: all(p in held for p in permissions),
    ):
        yield held


# What a hub admin holds of the two permissions the list checks.
HUB_ADMIN = {PermissionRef.CAN_MANAGE_PROJECTS, PermissionRef.CAN_ACCESS_ADMIN_PANEL}


def _make_trust(name: str = "GSTT", code: str = "GST", region: str = "London") -> Trust:
    return Trust(
        id=uuid.uuid4(),
        name=name,
        code=code,
        region=region,
        api_key_hash="hash",  # pragma: allowlist secret
        created_at=datetime(2026, 1, 1, 9, 0, 0, tzinfo=timezone.utc),
    )


class TestAsUtcIso:
    """`_as_utc_iso` tags naive timestamps so the browser doesn't treat them as local."""

    def test_returns_none_for_none(self):
        assert _as_utc_iso(None) is None

    def test_appends_z_marker_and_millisecond_precision(self):
        # The Trust columns are `timestamp without time zone`; persistence
        # strips the tz, but the helper must still output a UTC-tagged ISO.
        dt = datetime(2026, 5, 27, 12, 34, 56, 789000)
        out = _as_utc_iso(dt)
        assert out is not None
        assert out.endswith("Z")
        assert out == "2026-05-27T12:34:56.789Z"


def _db_with_trusts_and_counts(trusts, count_rows, job_rows=()):
    """Return a session mock whose `.exec(...).all()` calls drive the endpoint's queries, in order:
    the trust list, then the per-trust project counts and job counts for a caller allowed each.
    """
    db = MagicMock()
    trust_exec = MagicMock()
    trust_exec.all.return_value = trusts
    count_exec = MagicMock()
    count_exec.all.return_value = count_rows
    job_exec = MagicMock()
    job_exec.all.return_value = list(job_rows)
    db.exec.side_effect = [trust_exec, count_exec, job_exec]
    return db


def test_get_trusts_returns_serialised_trusts_with_project_counts(granted):
    granted.add(PermissionRef.CAN_MANAGE_PROJECTS)
    trust_a = _make_trust("Trust A", "TA", "London")
    trust_b = _make_trust("Trust B", "TB", "Manchester")
    db = _db_with_trusts_and_counts(
        trusts=[trust_a, trust_b],
        count_rows=[(trust_a.id, 3)],  # Trust B has no rows → count defaults to 0.
    )

    result = get_trusts(db=db, user_id=uuid.uuid4())

    assert len(result) == 2
    by_id = {r.id: r for r in result}
    assert by_id[trust_a.id].project_count == 3
    assert by_id[trust_a.id].name == "Trust A"
    assert by_id[trust_a.id].code == "TA"
    assert by_id[trust_a.id].region == "London"
    assert by_id[trust_a.id].last_heartbeat is None
    # Trust B was absent from the count rows → defaults to 0.
    assert by_id[trust_b.id].project_count == 0


def test_get_trusts_counts_each_trusts_queued_and_in_progress_jobs_for_a_hub_admin(granted):
    """The Jobs column (FLIP#1739): counts across every project, so for hub admins only."""
    granted.update(HUB_ADMIN)
    busy = _make_trust("Busy", "BSY", "London")
    idle = _make_trust("Idle", "IDL", "London")
    db = _db_with_trusts_and_counts(
        trusts=[busy, idle],
        count_rows=[],
        job_rows=[(busy.id, JobStatus.QUEUED, 2), (busy.id, JobStatus.IN_PROGRESS, 1)],
    )

    by_id = {r.id: r for r in get_trusts(db=db, user_id=uuid.uuid4())}

    assert (by_id[busy.id].jobs_queued, by_id[busy.id].jobs_in_progress) == (2, 1)
    assert (by_id[idle.id].jobs_queued, by_id[idle.id].jobs_in_progress) == (0, 0)


def test_get_trusts_keeps_job_counts_from_a_caller_who_is_not_a_hub_admin():
    """A researcher or viewer must not learn how many jobs other people's projects run on a trust."""
    busy = _make_trust("Busy", "BSY", "London")
    db = _db_with_trusts_and_counts(
        trusts=[busy], count_rows=[], job_rows=[(busy.id, JobStatus.QUEUED, 2), (busy.id, JobStatus.IN_PROGRESS, 1)]
    )

    (result,) = get_trusts(db=db, user_id=uuid.uuid4())

    assert (result.jobs_queued, result.jobs_in_progress) == (None, None)
    assert db.exec.call_count == 1, "the job counts are not even queried"


def test_get_trusts_keeps_project_counts_from_a_caller_who_cannot_manage_projects():
    """A user with no role, a viewer or a researcher must not learn how many projects are staged on a trust."""
    trust = _make_trust("Staged", "STG", "London")
    db = _db_with_trusts_and_counts(trusts=[trust], count_rows=[(trust.id, 4)])

    (result,) = get_trusts(db=db, user_id=uuid.uuid4())

    assert result.project_count is None
    assert db.exec.call_count == 1, "the project counts are not even queried"


def test_get_trusts_gives_project_counts_to_a_project_manager_who_is_not_a_hub_admin(granted):
    granted.add(PermissionRef.CAN_MANAGE_PROJECTS)
    trust = _make_trust("Staged", "STG", "London")
    db = _db_with_trusts_and_counts(
        trusts=[trust], count_rows=[(trust.id, 4)], job_rows=[(trust.id, JobStatus.QUEUED, 2)]
    )

    (result,) = get_trusts(db=db, user_id=uuid.uuid4())

    assert result.project_count == 4
    assert (result.jobs_queued, result.jobs_in_progress) == (None, None)


def test_get_trusts_tags_heartbeat_as_utc():
    trust = _make_trust("Beat", "BT", "London")
    trust.last_heartbeat = datetime(2026, 5, 27, 12, 0, 0)
    db = _db_with_trusts_and_counts(trusts=[trust], count_rows=[])

    result = get_trusts(db=db, user_id=uuid.uuid4())

    assert result[0].last_heartbeat is not None
    assert result[0].last_heartbeat.endswith("Z")


def test_get_trusts_serialises_services_health():
    """A reported snapshot round-trips as typed entries, with a Z-tagged timestamp."""
    trust = _make_trust("Healthy", "HL", "London")
    services = {
        "trust-api": {"status": "healthy", "version": "0.3.0", "response_ms": None},
        "xnat": {"status": "down", "version": None, "response_ms": None},
        "fl-client": {"status": "unknown", "version": "sha-abc1234", "response_ms": None, "job_mode": "pods"},
    }
    trust.services_health = services
    trust.services_health_at = datetime(2026, 5, 27, 12, 0, 0)
    db = _db_with_trusts_and_counts(trusts=[trust], count_rows=[])

    result = get_trusts(db=db, user_id=uuid.uuid4())

    assert result[0].services == {key: ServiceHealthEntry(**entry) for key, entry in services.items()}
    assert result[0].services["fl-client"].job_mode == "pods"
    # The roster key stays free-form: the hub is roster-agnostic, so a trust can
    # report a service the hub has never heard of without a hub deploy.
    trust.services_health = {"brand-new-service": {"status": "healthy", "version": None, "response_ms": 12}}
    db = _db_with_trusts_and_counts(trusts=[trust], count_rows=[])
    assert get_trusts(db=db, user_id=uuid.uuid4())[0].services == {
        "brand-new-service": ServiceHealthEntry(status=ServiceHealthStatus.HEALTHY, version=None, response_ms=12)
    }
    assert result[0].services_updated_at == "2026-05-27T12:00:00.000Z"


def test_services_contract_is_published_in_the_openapi_schema():
    """`services` is typed rather than `dict[str, Any]` so a generated client sees
    the {status, version, response_ms, job_mode} contract instead of arbitrary JSON."""
    entry = app.openapi()["components"]["schemas"]["ServiceHealthEntry"]["properties"]

    assert set(entry) == {"status", "version", "response_ms", "job_mode"}
    services = app.openapi()["components"]["schemas"]["ITrustStatus"]["properties"]["services"]
    assert "ServiceHealthEntry" in json.dumps(services)


def test_get_trusts_drops_a_stored_snapshot_that_no_longer_parses():
    """Typing the field means an unparseable row could fail the whole response —
    and this endpoint also backs every trust picker. The bad snapshot is dropped
    to "no data" for that trust; the rest of the list is unaffected.
    """
    good = _make_trust("Good", "GD", "London")
    good.services_health = {"trust-api": {"status": "healthy", "version": "0.3.0", "response_ms": 5}}
    bad = _make_trust("Bad", "BD", "London")
    # e.g. a hub rolled back past a status-vocabulary widening, or hand-edited JSONB.
    bad.services_health = {"trust-api": {"status": "starting-up"}}
    db = _db_with_trusts_and_counts(trusts=[good, bad], count_rows=[])

    result = get_trusts(db=db, user_id=uuid.uuid4())

    by_name = {r.name: r for r in result}
    assert by_name["Good"].services is not None
    assert by_name["Bad"].services is None


def test_get_trusts_nulls_services_when_never_reported():
    """A trust that has never sent a snapshot (pre-collector trust-api) serialises
    both new fields as null — the UI renders every non-core service as No data."""
    trust = _make_trust("Legacy", "LG", "London")
    db = _db_with_trusts_and_counts(trusts=[trust], count_rows=[])

    result = get_trusts(db=db, user_id=uuid.uuid4())

    assert result[0].services is None
    assert result[0].services_updated_at is None


def test_get_trusts_drops_null_trust_ids_from_count_aggregation(granted):
    """The count query is a left-join-style group_by; a NULL `trust_id` row
    is a join orphan and must not poison the counts map.
    """
    granted.add(PermissionRef.CAN_MANAGE_PROJECTS)
    trust = _make_trust("Solo", "SOLO", "South")
    db = _db_with_trusts_and_counts(
        trusts=[trust],
        count_rows=[(None, 99), (trust.id, 5)],
    )

    result = get_trusts(db=db, user_id=uuid.uuid4())

    assert len(result) == 1
    assert result[0].project_count == 5


def test_get_trusts_lists_trusts_by_their_label():
    """By code, else name, the label the UI shows; without an ORDER BY the order changes with each heartbeat (#2569)."""
    db = _db_with_trusts_and_counts(trusts=[], count_rows=[])

    get_trusts(db=db, user_id=uuid.uuid4())

    statement = db.exec.call_args_list[0].args[0]
    assert str(statement).endswith("ORDER BY coalesce(trust.code, trust.name), trust.name")


def test_get_trusts_returns_empty_list_when_no_trusts():
    db = _db_with_trusts_and_counts(trusts=[], count_rows=[])

    result = get_trusts(db=db, user_id=uuid.uuid4())

    assert result == []


def test_get_trusts_500_on_database_error():
    db = MagicMock()
    db.exec.side_effect = Exception("db down")

    with pytest.raises(HTTPException) as exc_info:
        get_trusts(db=db, user_id=uuid.uuid4())

    assert exc_info.value.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR
    assert "Internal server error" in exc_info.value.detail


def test_get_trusts_re_raises_inner_http_exception():
    """An HTTPException raised mid-query must surface unchanged — the generic
    500 catch-all is for unexpected errors only, not for HTTP-shaped ones.
    """
    db = MagicMock()
    db.exec.side_effect = HTTPException(status_code=418, detail="teapot")

    with pytest.raises(HTTPException) as exc_info:
        get_trusts(db=db, user_id=uuid.uuid4())

    assert exc_info.value.status_code == 418
    assert exc_info.value.detail == "teapot"


def test_endpoint_is_accessible_to_authenticated_non_admin():
    """Regression for #557: a non-admin (no admin permission anywhere in the
    call) must get a 200 with the trust list — never a 403. The endpoint has no
    admin gate, so verifying the token is the only requirement. The counts that
    span every project come back null.
    """
    trust = _make_trust("Researcher-visible", "RV", "London")
    db = _db_with_trusts_and_counts(trusts=[trust], count_rows=[(trust.id, 2)])

    app.dependency_overrides[get_session] = lambda: db
    app.dependency_overrides[verify_token] = lambda: uuid.uuid4()
    try:
        response = client.get("/api/trust")
    finally:
        del app.dependency_overrides[get_session]
        del app.dependency_overrides[verify_token]

    assert response.status_code == 200
    body = response.json()
    assert len(body) == 1
    assert body[0]["name"] == "Researcher-visible"
    assert body[0]["code"] == "RV"
    assert body[0]["region"] == "London"
    assert body[0]["project_count"] is None
    assert body[0]["jobs_queued"] is None
    assert body[0]["jobs_in_progress"] is None


def test_endpoint_returns_project_counts_to_a_hub_admin(granted):
    granted.update(HUB_ADMIN)
    trust = _make_trust("Admin-visible", "AV", "London")
    db = _db_with_trusts_and_counts(trusts=[trust], count_rows=[(trust.id, 2)], job_rows=[])

    app.dependency_overrides[get_session] = lambda: db
    app.dependency_overrides[verify_token] = lambda: uuid.uuid4()
    try:
        response = client.get("/api/trust")
    finally:
        del app.dependency_overrides[get_session]
        del app.dependency_overrides[verify_token]

    assert response.status_code == 200
    (row,) = response.json()
    assert (row["project_count"], row["jobs_queued"], row["jobs_in_progress"]) == (2, 0, 0)


def test_endpoint_returns_generic_500_detail_on_database_error():
    """The merged endpoint surfaces a generic 500 body — no exception text leak."""
    db = MagicMock()
    db.exec.side_effect = Exception("Database error")

    app.dependency_overrides[get_session] = lambda: db
    app.dependency_overrides[verify_token] = lambda: uuid.uuid4()
    try:
        response = client.get("/api/trust")
    finally:
        del app.dependency_overrides[get_session]
        del app.dependency_overrides[verify_token]

    assert response.status_code == 500
    assert response.json() == {"detail": "Internal server error"}
