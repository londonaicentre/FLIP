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

import json
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException

# Assuming the models are imported like this
from flip_api.cohort_services.get_cohort_query_results import get_cohort_query_results

# Constants for testing
TEST_QUERY_ID = "query-123"
TEST_USER_ID = "user-abc"

# Mock Data Structure returned from the database exec call
MOCK_STATS = {
    "record_count": 100,
    "trusts_results": [
        {
            "name": "Age Distribution",  # Correct field name
            "results": [  # Correct field name
                {
                    "trust_name": "Trust A",  # Correct field name
                    "trust_id": "trust-1",
                    "data": [  # Correct field name
                        {"value": "some value", "count": 50},
                        {"value": "another value", "count": 50},
                    ],
                }
            ],
        },
        {
            "name": "Sex Distribution",  # Correct field name
            "results": [  # Correct field name
                {
                    "trust_name": "Trust B",  # Correct field name
                    "trust_id": "trust-2",
                    "data": [  # Correct field name
                        {"value": "yet another value", "count": 30},
                        {"value": "more data", "count": 70},
                    ],
                }
            ],
        },
    ],
}


def _configure_db_mock(mock_db: MagicMock, *, query_exists: bool, stats_json: str | None) -> None:
    """Wire up two sequential db.exec().first() results: Queries lookup then QueryStats lookup."""
    exec_results = [
        MagicMock(first=MagicMock(return_value=TEST_QUERY_ID if query_exists else None)),
        MagicMock(first=MagicMock(return_value=stats_json)),
    ]
    mock_db.exec.side_effect = exec_results


@patch("flip_api.cohort_services.get_cohort_query_results.can_access_cohort_query", return_value=True)
def test_get_cohort_results_success(mock_access):
    mock_db = MagicMock()
    _configure_db_mock(mock_db, query_exists=True, stats_json=json.dumps(MOCK_STATS))

    result = get_cohort_query_results(query_id=TEST_QUERY_ID, db=mock_db, user_id=TEST_USER_ID)

    # 200 path returns the parsed model directly (FastAPI wraps it in a 200 response)
    assert result.record_count == 100
    assert len(result.trusts_results) == 2

    # Check trust 1
    trust_a = result.trusts_results[0]
    assert trust_a.name == "Age Distribution"  # Adjusted for name
    assert len(trust_a.results) == 1
    assert trust_a.results[0].trust_name == "Trust A"
    assert trust_a.results[0].trust_id == "trust-1"
    assert len(trust_a.results[0].data) == 2
    assert trust_a.results[0].data[0].value == "some value"
    assert trust_a.results[0].data[0].count == 50

    # Check trust 2
    trust_b = result.trusts_results[1]
    assert trust_b.name == "Sex Distribution"  # Adjusted for name
    assert len(trust_b.results) == 1
    assert trust_b.results[0].trust_name == "Trust B"
    assert trust_b.results[0].trust_id == "trust-2"
    assert len(trust_b.results[0].data) == 2
    assert trust_b.results[0].data[0].value == "yet another value"
    assert trust_b.results[0].data[0].count == 30


@patch("flip_api.cohort_services.get_cohort_query_results.can_access_cohort_query", return_value=True)
def test_get_cohort_results_serves_only_the_fixed_series(mock_access):
    """Stats stored with series named after the query's own columns are served without them."""
    marker = "QRYMARK7"
    trust = {"trust_name": "Trust A", "trust_id": "trust-1"}
    stored = {
        "record_count": 30,
        "trusts_results": [
            {"name": "Age Distribution", "results": [{**trust, "data": [{"value": "30-39", "count": 30}]}]},
            {"name": "Counts", "results": [{**trust, "data": [{"value": f"{marker}\nalias", "count": 1}]}]},
            {"name": "Nulls", "results": [{**trust, "data": [{"value": f"{marker}\nalias", "count": 29}]}]},
            {"name": f"{marker}_column", "results": [{**trust, "data": [{"value": marker, "count": 1}]}]},
        ],
        "trust_record_counts": {"trust-1": 30},
    }
    mock_db = MagicMock()
    _configure_db_mock(mock_db, query_exists=True, stats_json=json.dumps(stored))

    result = get_cohort_query_results(query_id=TEST_QUERY_ID, db=mock_db, user_id=TEST_USER_ID)

    assert [series.name for series in result.trusts_results] == ["Age Distribution"]
    assert result.record_count == 30
    assert result.trust_record_counts == {"trust-1": 30}
    assert marker not in result.model_dump_json()


@patch("flip_api.cohort_services.get_cohort_query_results.can_access_cohort_query", return_value=True)
def test_get_cohort_results_pending_returns_202(mock_access):
    """Query exists in the Queries table but no QueryStats row yet — results still being gathered."""
    from fastapi.responses import JSONResponse

    mock_db = MagicMock()
    _configure_db_mock(mock_db, query_exists=True, stats_json=None)

    response = get_cohort_query_results(query_id=TEST_QUERY_ID, db=mock_db, user_id=TEST_USER_ID)

    assert isinstance(response, JSONResponse)
    assert response.status_code == 202
    body = json.loads(response.body)
    assert body["status"] == "pending"


@patch("flip_api.cohort_services.get_cohort_query_results.can_access_cohort_query", return_value=True)
def test_get_cohort_results_unknown_query_returns_404(mock_access):
    """No Queries row at all — truly unknown query_id, return 404."""
    mock_db = MagicMock()
    _configure_db_mock(mock_db, query_exists=False, stats_json=None)

    with pytest.raises(HTTPException) as exc_info:
        get_cohort_query_results(query_id=TEST_QUERY_ID, db=mock_db, user_id=TEST_USER_ID)

    assert exc_info.value.status_code == 404
    assert "Cohort query not found" in str(exc_info.value.detail)


@patch("flip_api.cohort_services.get_cohort_query_results.can_access_cohort_query", return_value=False)
def test_get_cohort_results_forbidden(mock_access):
    mock_db = MagicMock()

    with pytest.raises(HTTPException) as exc_info:
        get_cohort_query_results(query_id=TEST_QUERY_ID, db=mock_db, user_id=TEST_USER_ID)

    assert exc_info.value.status_code == 403
    assert "denied access" in str(exc_info.value.detail)


@patch("flip_api.cohort_services.get_cohort_query_results.can_access_cohort_query", return_value=True)
def test_get_cohort_results_internal_error(mock_access):
    mock_db = MagicMock()
    mock_db.exec.side_effect = Exception("Unexpected DB error")

    with pytest.raises(HTTPException) as exc_info:
        get_cohort_query_results(query_id=TEST_QUERY_ID, db=mock_db, user_id=TEST_USER_ID)

    assert exc_info.value.status_code == 500
    assert exc_info.value.detail == "Internal server error"
    assert "Unexpected DB error" not in exc_info.value.detail


@patch("flip_api.cohort_services.get_cohort_query_results.can_access_cohort_query", return_value=True)
def test_get_cohort_results_surfaces_per_trust_record_counts(mock_access):
    """trust_record_counts must reach the UI so a 0-record trust shows "0"
    rather than staying stuck on "running"."""
    stats_with_counts = {
        **MOCK_STATS,
        "trust_record_counts": {"trust-1": 100, "trust-2": 100, "trust-3": 0},
    }
    mock_db = MagicMock()
    _configure_db_mock(mock_db, query_exists=True, stats_json=json.dumps(stats_with_counts))

    result = get_cohort_query_results(query_id=TEST_QUERY_ID, db=mock_db, user_id=TEST_USER_ID)

    assert result.trust_record_counts == {"trust-1": 100, "trust-2": 100, "trust-3": 0}


@patch("flip_api.cohort_services.get_cohort_query_results.can_access_cohort_query", return_value=True)
def test_get_cohort_results_omits_trust_record_counts_backcompat(mock_access):
    """Older QueryStats rows (pre-upgrade) lack ``trust_record_counts``; that
    must still parse — degrading to an empty map — so existing queries don't
    return 500 after deploy."""
    mock_db = MagicMock()
    _configure_db_mock(mock_db, query_exists=True, stats_json=json.dumps(MOCK_STATS))

    result = get_cohort_query_results(query_id=TEST_QUERY_ID, db=mock_db, user_id=TEST_USER_ID)

    assert result.trust_record_counts == {}
