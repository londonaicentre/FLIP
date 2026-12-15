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
import uuid
from unittest.mock import MagicMock, patch
from uuid import UUID

import pytest
from fastapi import HTTPException, status
from fastapi.testclient import TestClient

from flip_api.auth.access_manager import authenticate_trust
from flip_api.db.database import get_session
from flip_api.db.models.main_models import Trust
from flip_api.domain.schemas.cohort import OmopCohortResultsResponse
from flip_api.domain.schemas.private import (
    AggregatedCohortStats,
    AggregatedFieldResult,
    AggregatedTrustFieldResult,
    OmopCohortResults,
    OmopData,
    Results,
    TrustSpecificData,
)
from flip_api.domain.schemas.status import ProjectStatus, TaskStatus
from flip_api.main import app
from flip_api.private_services.receive_cohort_results import (
    _NOT_DISPATCHED_DETAIL,
    _aggregate_and_save_results,
    _save_individual_result,
)


@pytest.fixture
def sample_omop_data_dict():
    return {
        "name": "age_group",
        "results": [
            {"value": "<50", "count": 5},
            {"value": ">=50", "count": 5},
        ],
    }


@pytest.fixture
def sample_cohort_dict(sample_omop_data_dict):
    return {
        "query_id": str(uuid.uuid4()),
        "trust_id": str(uuid.uuid4()),
        "created": "2023-10-01T12:00:00Z",
        "record_count": 10,
        "data": [sample_omop_data_dict],
    }


@pytest.fixture
def sample_cohort_payload(sample_cohort_dict):
    return OmopCohortResults(**sample_cohort_dict)


class TestPydanticModels:
    def test_omop_data_creation(self, sample_omop_data_dict):
        data = OmopData(**sample_omop_data_dict)
        assert data.name == sample_omop_data_dict["name"]
        assert [r.model_dump() for r in data.results] == sample_omop_data_dict["results"]

    def test_cohort_results_payload_creation(self, sample_cohort_dict):
        payload = OmopCohortResults(**sample_cohort_dict)
        assert str(payload.query_id) == sample_cohort_dict["query_id"]
        assert str(payload.trust_id) == sample_cohort_dict["trust_id"]
        assert payload.record_count == sample_cohort_dict["record_count"]
        assert len(payload.data) == 1
        assert payload.data[0].name == sample_cohort_dict["data"][0]["name"]

    def test_cohort_results_payload_data_validator_none(self, sample_cohort_dict):
        sample_cohort_dict["record_count"] = 0
        sample_cohort_dict["data"] = None
        payload = OmopCohortResults(**sample_cohort_dict)
        assert payload.data == []

    def test_cohort_results_payload_data_validator_empty_list(self, sample_cohort_dict):
        sample_cohort_dict["record_count"] = 0
        sample_cohort_dict["data"] = []
        payload = OmopCohortResults(**sample_cohort_dict)
        assert payload.data == []

    def test_trust_specific_data_creation(self, sample_omop_data_dict):
        data = TrustSpecificData(record_count=5, data=[OmopData(**sample_omop_data_dict)])
        assert data.record_count == 5
        assert len(data.data) == 1

    def test_aggregated_trust_field_result_creation(self):
        res = AggregatedTrustFieldResult(data={"<50": 2}, trust_name="Trust X", trust_id="trustX_id")
        assert res.trust_name == "Trust X"

    def test_aggregated_field_result_creation(self):
        agg_res = AggregatedFieldResult(name="age_group", results=[])
        assert agg_res.name == "age_group"

    def test_aggregated_cohort_stats_creation(self):
        stats = AggregatedCohortStats(record_count=100, trusts_results=[], trust_record_counts={})
        assert stats.record_count == 100
        assert stats.trust_record_counts == {}

    def test_aggregated_cohort_stats_carries_per_trust_counts(self):
        """trust_record_counts lets the UI distinguish "responded with 0"
        from "never responded" — without it a privacy-suppressed 0-record
        trust appears identical to a still-running one."""
        stats = AggregatedCohortStats(
            record_count=5,
            trusts_results=[],
            trust_record_counts={"trustA": 5, "trustB": 0},
        )
        assert stats.trust_record_counts == {"trustA": 5, "trustB": 0}

    def test_aggregated_cohort_stats_carries_trust_errors(self):
        stats = AggregatedCohortStats(
            record_count=5,
            trusts_results=[],
            trust_record_counts={"trustA": 5},
            trust_errors={"trustB": "Invalid SQL"},
        )
        assert stats.trust_errors == {"trustB": "Invalid SQL"}

    def test_omop_cohort_results_accepts_error_field(self, sample_cohort_dict):
        """Trusts must be able to report a failed cohort query so the hub can
        track per-trust error state and the UI can show a red chip."""
        sample_cohort_dict["record_count"] = 0
        sample_cohort_dict["data"] = []
        sample_cohort_dict["error"] = "Database connection failed"
        payload = OmopCohortResults(**sample_cohort_dict)
        assert payload.error == "Database connection failed"

    def test_omop_cohort_results_error_defaults_to_none(self, sample_cohort_dict):
        payload = OmopCohortResults(**sample_cohort_dict)
        assert payload.error is None

    def test_omop_cohort_results_accepts_suppressed_flag(self, sample_cohort_dict):
        """A privacy-suppressed trust reports record_count=0 with suppressed=True so the
        hub can flag the below-threshold trust (a genuine zero is flagged the same way, so
        it reveals no membership) (#519)."""
        sample_cohort_dict["record_count"] = 0
        sample_cohort_dict["data"] = []
        sample_cohort_dict["suppressed"] = True
        payload = OmopCohortResults(**sample_cohort_dict)
        assert payload.suppressed is True

    def test_omop_cohort_results_suppressed_defaults_to_false(self, sample_cohort_dict):
        payload = OmopCohortResults(**sample_cohort_dict)
        assert payload.suppressed is False

    def test_aggregated_cohort_stats_carries_trust_suppressed(self):
        stats = AggregatedCohortStats(
            record_count=5,
            trusts_results=[],
            trust_record_counts={"trustA": 5, "trustB": 0},
            trust_suppressed=["trustB"],
        )
        assert stats.trust_suppressed == ["trustB"]
        assert stats.trust_record_counts == {"trustA": 5, "trustB": 0}


class TestSaveIndividualResult:
    def test_save_general_db_exception(self, mock_db_session: MagicMock, sample_cohort_payload: OmopCohortResults):
        mock_db_session.exec.side_effect = Exception("Some generic DB error")

        with pytest.raises(HTTPException) as exc_info:
            _save_individual_result(mock_db_session, sample_cohort_payload)

        assert exc_info.value.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR
        # The domain message (which query) stays; the exception text does not (#906).
        assert exc_info.value.detail == f"Error saving cohort results: {sample_cohort_payload.query_id}"
        assert "Some generic DB error" not in exc_info.value.detail
        mock_db_session.commit.assert_not_called()
        mock_db_session.rollback.assert_called_once()

    def test_save_keeps_only_the_fixed_series(self, mock_db_session: MagicMock, sample_cohort_dict: dict):
        """A series named after a column of the query's result is not stored, whatever the trust sent."""
        marker = "QRYMARK7"
        sample_cohort_dict["data"] = [
            {"name": "Counts", "results": [{"value": f"{marker}\nalias", "count": 1}]},
            {"name": "Nulls", "results": [{"value": f"{marker}\nalias", "count": 9}]},
            {"name": "Sex Distribution", "results": [{"value": "F", "count": 10}]},
        ]
        mock_db_session.exec.return_value.first.return_value = None

        _save_individual_result(mock_db_session, OmopCohortResults(**sample_cohort_dict))

        stored = mock_db_session.add.call_args[0][0].data
        assert marker not in stored
        assert json.loads(stored)["data"] == [{"name": "Sex Distribution", "results": [{"value": "F", "count": 10}]}]

    @pytest.mark.parametrize(
        ("reported", "stored"),
        [
            ("400: The table 'ROWMARK7' does not exist.", "internal_error"),
            ('psycopg2.errors.UndefinedTable: relation "ROWMARK7" does not exist', "internal_error"),
            ("500: query_failed", "query_failed"),
            (None, None),
        ],
        ids=["wrapped-detail", "driver-text", "known-category", "no-error"],
    )
    def test_save_stores_an_error_as_its_category(
        self, mock_db_session: MagicMock, sample_cohort_dict: dict, reported, stored
    ):
        """The error text a trust reports is not kept: the stored row holds the category alone."""
        mock_db_session.exec.return_value.first.return_value = None
        payload = OmopCohortResults(**{**sample_cohort_dict, "record_count": 0, "data": [], "error": reported})

        _save_individual_result(mock_db_session, payload)

        row = mock_db_session.add.call_args[0][0].data
        assert "ROWMARK7" not in row
        assert json.loads(row)["error"] == stored


class TestInvalidQueryReason:
    """The validator's reason for refusing a query is the one error text the hub keeps and shows."""

    REASON = "'pg_sleep' is not an allowed function."

    def _saved(self, mock_db_session: MagicMock, sample_cohort_dict: dict, **fields) -> dict:
        mock_db_session.exec.return_value.first.return_value = None
        payload = OmopCohortResults(**{**sample_cohort_dict, "record_count": 0, "data": [], **fields})
        _save_individual_result(mock_db_session, payload)
        return json.loads(mock_db_session.add.call_args[0][0].data)

    def test_the_reason_is_stored_beside_the_category(self, mock_db_session: MagicMock, sample_cohort_dict: dict):
        stored = self._saved(mock_db_session, sample_cohort_dict, error="invalid_query", error_detail=self.REASON)

        assert stored["error"] == "invalid_query"
        assert stored["error_detail"] == self.REASON

    @pytest.mark.parametrize(
        "error",
        ["query_failed", "500: query_failed", "internal_error", "400: The table 'ROWMARK7' does not exist.", "boom"],
    )
    def test_no_other_category_keeps_words(self, mock_db_session: MagicMock, sample_cohort_dict: dict, error):
        """Whatever a trust sends as ``error_detail``, it is kept for an invalid query alone."""
        stored = self._saved(
            mock_db_session, sample_cohort_dict, error=error, error_detail="relation ROWMARK7 does not exist"
        )

        assert stored["error_detail"] is None
        assert "ROWMARK7" not in json.dumps(stored)

    def test_the_stored_reason_is_bounded_and_printable(self, mock_db_session: MagicMock, sample_cohort_dict: dict):
        stored = self._saved(
            mock_db_session, sample_cohort_dict, error="invalid_query", error_detail="bad\x1b[4m\n" + "x" * 5000
        )

        assert len(stored["error_detail"]) == 500
        assert stored["error_detail"].isprintable()

    def test_the_reason_reaches_the_submitter_through_the_results_route(self, mock_db_session: MagicMock):
        """Aggregated into the stats the hub stores, and served by ``GET /cohort/{query_id}``."""
        from flip_api.cohort_services.get_cohort_query_results import get_cohort_query_results

        refused, failed, answered = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
        rows = [
            (
                "Trust A",
                refused,
                TrustSpecificData(
                    record_count=0, data=[], error="invalid_query", error_detail=self.REASON
                ).model_dump_json(),
            ),
            (
                "Trust B",
                failed,
                # A database failure: a category, and no words even if a trust sent some.
                TrustSpecificData(
                    record_count=0, data=[], error="500: query_failed", error_detail="relation ROWMARK7 does not exist"
                ).model_dump_json(),
            ),
            ("Trust C", answered, TrustSpecificData(record_count=12, data=[]).model_dump_json()),
        ]
        stats_row = MagicMock()
        mock_db_session.exec.return_value.all.return_value = rows
        mock_db_session.exec.return_value.first.return_value = stats_row

        _aggregate_and_save_results(mock_db_session, uuid.uuid4())

        assert "ROWMARK7" not in stats_row.stats
        read_db = MagicMock()
        read_db.exec.side_effect = [
            MagicMock(first=MagicMock(return_value="query-id")),
            MagicMock(first=MagicMock(return_value=stats_row.stats)),
            MagicMock(all=MagicMock(return_value=[])),
        ]
        with patch("flip_api.cohort_services.get_cohort_query_results.can_access_cohort_query", return_value=True):
            response = get_cohort_query_results(query_id=uuid.uuid4(), db=read_db, user_id=uuid.uuid4())

        assert isinstance(response, OmopCohortResultsResponse)
        assert response.trust_errors == {
            str(refused): f"Invalid query: {self.REASON}",
            str(failed): "query_failed",
        }
        assert response.trust_record_counts == {str(answered): 12}
        assert response.record_count == 12

    def test_an_invalid_query_without_a_reason_is_shown_as_its_category(self, mock_db_session: MagicMock):
        trust_id = uuid.uuid4()
        stats_row = MagicMock()
        mock_db_session.exec.return_value.all.return_value = [
            ("T", trust_id, TrustSpecificData(record_count=0, data=[], error="invalid_query").model_dump_json())
        ]
        mock_db_session.exec.return_value.first.return_value = stats_row

        _aggregate_and_save_results(mock_db_session, uuid.uuid4())

        assert json.loads(stats_row.stats)["trust_errors"] == {str(trust_id): "invalid_query"}


class TestAggregateAndSaveResults:
    @pytest.fixture
    def query_id_for_agg(self):
        return str(uuid.uuid4())

    @pytest.fixture
    def mock_aggregation_select_success(self, mock_db_session: MagicMock):
        trust_a_data_str = TrustSpecificData(
            record_count=2, data=[OmopData(name="Age Distribution", results=[Results(value="40-49", count=2)])]
        ).model_dump_json()
        trust_b_data_str = TrustSpecificData(
            record_count=3, data=[OmopData(name="Age Distribution", results=[Results(value="40-49", count=3)])]
        ).model_dump_json()

        mock_select_result = [
            ("Trust A Name", uuid.uuid4(), trust_a_data_str),
            ("Trust B Name", uuid.uuid4(), trust_b_data_str),
        ]
        return mock_select_result

    def test_aggregate_success(
        self, mock_db_session: MagicMock, query_id_for_agg: UUID, mock_aggregation_select_success: MagicMock
    ):
        mock_insert_stats_result = MagicMock()
        mock_insert_stats_result.all.return_value.count = 1

        mock_db_session.exec.return_value.all.return_value = mock_aggregation_select_success

        _aggregate_and_save_results(mock_db_session, query_id_for_agg)

        assert mock_db_session.exec.call_count == 3

        # First exec takes the per-query serialization lock on the parent Queries row (#579).
        lock_sql = str(mock_db_session.exec.call_args_list[0][0][0])
        assert "FROM queries" in lock_sql
        assert "FOR UPDATE" in lock_sql

        select_call_args = mock_db_session.exec.call_args_list[1]
        assert "SELECT trust.name, query_result.trust_id, query_result.data" in str(select_call_args[0][0])

        mock_db_session.commit.assert_called_once()
        mock_db_session.rollback.assert_not_called()

    def test_aggregate_fail_to_save_stats(
        self, mock_db_session: MagicMock, query_id_for_agg: UUID, mock_aggregation_select_success: MagicMock
    ):
        mock_db_session.exec.return_value.all.return_value = mock_aggregation_select_success
        mock_db_session.commit.side_effect = Exception("Failed to save aggregated stats")

        with pytest.raises(HTTPException) as exc_info:
            _aggregate_and_save_results(mock_db_session, query_id_for_agg)

        assert exc_info.value.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR
        assert exc_info.value.detail == f"Error during aggregation for query_id {query_id_for_agg}"
        assert "Failed to save aggregated stats" not in exc_info.value.detail
        mock_db_session.commit.assert_called_once()
        mock_db_session.rollback.assert_called_once()

    def test_aggregate_db_exception_on_select(self, mock_db_session: MagicMock, query_id_for_agg: UUID):
        mock_db_session.exec.side_effect = Exception("DB error on SELECT")

        with pytest.raises(HTTPException) as exc_info:
            _aggregate_and_save_results(mock_db_session, query_id_for_agg)

        assert exc_info.value.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR
        assert exc_info.value.detail == f"Error during aggregation for query_id {query_id_for_agg}"
        assert "DB error on SELECT" not in exc_info.value.detail
        mock_db_session.rollback.assert_called_once()

    def test_aggregate_includes_per_trust_record_counts(self, mock_db_session: MagicMock, query_id_for_agg: UUID):
        """The saved QueryStats JSON must include ``trust_record_counts`` so the
        UI can show "0" for trusts whose count was privacy-suppressed instead of
        leaving them stuck on "running"."""
        trust_a_id = uuid.uuid4()
        trust_b_id = uuid.uuid4()
        trust_c_id = uuid.uuid4()

        trust_a_data = TrustSpecificData(
            record_count=7, data=[OmopData(name="Age Distribution", results=[Results(value="40-49", count=7)])]
        ).model_dump_json()
        trust_b_data = TrustSpecificData(
            record_count=4, data=[OmopData(name="Age Distribution", results=[Results(value="40-49", count=4)])]
        ).model_dump_json()
        trust_c_data = TrustSpecificData(record_count=0, data=[]).model_dump_json()

        rows = [
            ("Trust A", trust_a_id, trust_a_data),
            ("Trust B", trust_b_id, trust_b_data),
            ("Trust C", trust_c_id, trust_c_data),
        ]

        existing_stats_mock = MagicMock()
        mock_db_session.exec.return_value.all.return_value = rows
        mock_db_session.exec.return_value.first.return_value = existing_stats_mock

        _aggregate_and_save_results(mock_db_session, query_id_for_agg)

        saved = json.loads(existing_stats_mock.stats)
        assert saved["record_count"] == 11
        assert saved["trust_record_counts"] == {
            str(trust_a_id): 7,
            str(trust_b_id): 4,
            str(trust_c_id): 0,
        }

    def test_save_stores_the_patient_count(self, mock_db_session: MagicMock, sample_cohort_dict: dict):
        """The trust's patient count is kept beside its row count (FLIP#2582)."""
        sample_cohort_dict["subject_count"] = 12
        mock_db_session.exec.return_value.first.return_value = None

        _save_individual_result(mock_db_session, OmopCohortResults(**sample_cohort_dict))

        assert json.loads(mock_db_session.add.call_args[0][0].data)["subject_count"] == 12

    @pytest.mark.parametrize(
        ("rows", "expected"),
        [
            # Longitudinal tabular (36 visit rows, 12 patients) beside an imaging trust (20 studies,
            # 15 patients); a suppressed trust and an errored one add nothing.
            pytest.param(
                [
                    TrustSpecificData(record_count=36, subject_count=12, data=[]),
                    TrustSpecificData(record_count=20, subject_count=15, data=[]),
                    TrustSpecificData(record_count=0, subject_count=0, data=[], suppressed=True),
                    TrustSpecificData(record_count=0, data=[], error="query_failed"),
                ],
                27,
                id="summed",
            ),
            # A trust that predates the count answered with rows: a sum without it would undercount.
            pytest.param(
                [
                    TrustSpecificData(record_count=36, subject_count=12, data=[]),
                    TrustSpecificData(record_count=20, data=[]),
                ],
                None,
                id="a-trust-without-the-count",
            ),
            # One that answered with no rows adds no patients either way.
            pytest.param(
                [
                    TrustSpecificData(record_count=36, subject_count=12, data=[]),
                    TrustSpecificData(record_count=0, data=[], suppressed=True),
                ],
                12,
                id="an-old-trust-with-no-rows",
            ),
        ],
    )
    def test_aggregate_totals_the_patient_count(
        self, mock_db_session: MagicMock, query_id_for_agg: UUID, rows, expected
    ):
        existing_stats_mock = MagicMock()
        mock_db_session.exec.return_value.all.return_value = [
            (f"Trust {i}", uuid.uuid4(), ptd.model_dump_json()) for i, ptd in enumerate(rows)
        ]
        mock_db_session.exec.return_value.first.return_value = existing_stats_mock

        _aggregate_and_save_results(mock_db_session, query_id_for_agg)

        assert json.loads(existing_stats_mock.stats)["subject_count"] == expected

    def test_aggregate_leaves_out_series_a_stored_row_still_holds(
        self, mock_db_session: MagicMock, query_id_for_agg: UUID
    ):
        """A result stored before the series were fixed still aggregates, without its other series."""
        marker = "QRYMARK7"
        trust_id = uuid.uuid4()
        trust_data = TrustSpecificData(
            record_count=30,
            data=[
                OmopData(name="Counts", results=[Results(value=f"{marker}\nalias", count=1)]),
                OmopData(name="Nulls", results=[Results(value=f"{marker}\nalias", count=29)]),
                OmopData(name="Modality Distribution", results=[Results(value="Computed tomography", count=30)]),
            ],
        ).model_dump_json()
        existing_stats_mock = MagicMock()
        mock_db_session.exec.return_value.all.return_value = [("Trust A", trust_id, trust_data)]
        mock_db_session.exec.return_value.first.return_value = existing_stats_mock

        _aggregate_and_save_results(mock_db_session, query_id_for_agg)

        assert marker not in existing_stats_mock.stats
        saved = json.loads(existing_stats_mock.stats)
        assert saved["record_count"] == 30
        assert [series["name"] for series in saved["trusts_results"]] == ["Modality Distribution"]

    def test_aggregate_keeps_every_chart_the_trust_computes(self, mock_db_session: MagicMock, query_id_for_agg: UUID):
        """Every series data-access-api's ``get_statistics`` emits is on the list, so none is dropped."""
        names = [
            "Age Distribution",
            "Sex Distribution",
            "Ethnicity Distribution",
            "Condition Distribution",
            "Modality Distribution",
            "Body Site Distribution",
            "Study Year Distribution",
            "Studies Per Patient Distribution",
        ]
        trust_data = TrustSpecificData(
            record_count=30, data=[OmopData(name=name, results=[Results(value="x", count=30)]) for name in names]
        ).model_dump_json()
        existing_stats_mock = MagicMock()
        mock_db_session.exec.return_value.all.return_value = [("Trust A", uuid.uuid4(), trust_data)]
        mock_db_session.exec.return_value.first.return_value = existing_stats_mock

        _aggregate_and_save_results(mock_db_session, query_id_for_agg)

        saved = json.loads(existing_stats_mock.stats)
        assert [series["name"] for series in saved["trusts_results"]] == sorted(names)

    def test_aggregate_flags_suppressed_trusts(self, mock_db_session: MagicMock, query_id_for_agg: UUID):
        """A privacy-suppressed trust still counts as "responded" (count 0 in
        trust_record_counts) but is also listed in ``trust_suppressed`` so the UI
        renders a "suppressed" chip instead of a literal 0 (#519)."""
        trust_a_id = uuid.uuid4()
        trust_b_id = uuid.uuid4()

        trust_a_data = TrustSpecificData(
            record_count=7, data=[OmopData(name="Age Distribution", results=[Results(value="40-49", count=7)])]
        ).model_dump_json()
        # Below-threshold trust: count suppressed to 0, suppressed=True.
        trust_b_data = TrustSpecificData(record_count=0, data=[], suppressed=True).model_dump_json()

        rows = [
            ("Trust A", trust_a_id, trust_a_data),
            ("Trust B", trust_b_id, trust_b_data),
        ]

        existing_stats_mock = MagicMock()
        mock_db_session.exec.return_value.all.return_value = rows
        mock_db_session.exec.return_value.first.return_value = existing_stats_mock

        _aggregate_and_save_results(mock_db_session, query_id_for_agg)

        saved = json.loads(existing_stats_mock.stats)
        # Suppressed count contributes 0 to the total and still appears as "responded".
        assert saved["record_count"] == 7
        assert saved["trust_record_counts"] == {str(trust_a_id): 7, str(trust_b_id): 0}
        assert saved["trust_suppressed"] == [str(trust_b_id)]

    def test_aggregate_surfaces_trust_errors(self, mock_db_session: MagicMock, query_id_for_agg: UUID):
        """Errored trusts go into ``trust_errors`` (not ``trust_record_counts``)
        so the UI can show a red "error" chip instead of "running"."""
        trust_a_id = uuid.uuid4()
        trust_b_id = uuid.uuid4()

        trust_a_data = TrustSpecificData(
            record_count=5,
            data=[OmopData(name="Age Distribution", results=[Results(value="40-49", count=5)])],
        ).model_dump_json()
        # Raw trust-side error text — must be redacted to a safe category
        # (S-8) before the UI sees it.
        trust_b_data = TrustSpecificData(
            record_count=0, data=[], error="psycopg2.errors.UndefinedColumn ..."
        ).model_dump_json()

        rows = [
            ("Trust A", trust_a_id, trust_a_data),
            ("Trust B", trust_b_id, trust_b_data),
        ]

        existing_stats_mock = MagicMock()
        mock_db_session.exec.return_value.all.return_value = rows
        mock_db_session.exec.return_value.first.return_value = existing_stats_mock

        _aggregate_and_save_results(mock_db_session, query_id_for_agg)

        saved = json.loads(existing_stats_mock.stats)
        # Errored trust must not contribute to the aggregate record count and
        # must not appear in trust_record_counts (otherwise UI would render "0").
        assert saved["record_count"] == 5
        assert saved["trust_record_counts"] == {str(trust_a_id): 5}
        # Unknown raw text collapses to ``internal_error``.
        assert saved["trust_errors"] == {str(trust_b_id): "internal_error"}

    def test_aggregate_passes_through_known_error_categories(self, mock_db_session: MagicMock, query_id_for_agg: UUID):
        """A trust-side error that already arrives as one of the known
        categories (``query_failed`` / ``query_timeout`` / ``internal_error``)
        is preserved verbatim — no information loss when the source is
        already redacted.
        """
        trust_id = uuid.uuid4()
        trust_data = TrustSpecificData(record_count=0, data=[], error="query_failed").model_dump_json()
        existing_stats_mock = MagicMock()
        mock_db_session.exec.return_value.all.return_value = [("T", trust_id, trust_data)]
        mock_db_session.exec.return_value.first.return_value = existing_stats_mock

        _aggregate_and_save_results(mock_db_session, query_id_for_agg)

        saved = json.loads(existing_stats_mock.stats)
        assert saved["trust_errors"] == {str(trust_id): "query_failed"}

    def test_aggregate_strips_status_prefix_from_wrapped_error(
        self, mock_db_session: MagicMock, query_id_for_agg: UUID
    ):
        """trust-api wraps upstream HTTPException details as ``"500: <detail>"``.
        The redactor must recognise the trailing category and keep it.
        """
        trust_id = uuid.uuid4()
        trust_data = TrustSpecificData(record_count=0, data=[], error="500: query_failed").model_dump_json()
        existing_stats_mock = MagicMock()
        mock_db_session.exec.return_value.all.return_value = [("T", trust_id, trust_data)]
        mock_db_session.exec.return_value.first.return_value = existing_stats_mock

        _aggregate_and_save_results(mock_db_session, query_id_for_agg)

        saved = json.loads(existing_stats_mock.stats)
        assert saved["trust_errors"] == {str(trust_id): "query_failed"}


class TestReceiveCohortResultsEndpointAuth:
    """Endpoint-level test for the trust ownership check in receive_cohort_results_endpoint.

    ``authenticate_trust`` returns the resolved ``Trust`` row, so the endpoint
    compares ``authenticated_trust.id`` against the payload's ``trust_id``
    directly — no DB lookup, no "trust name not found" path.
    """

    @pytest.fixture
    def client(self):
        return TestClient(app)

    def test_returns_403_when_trust_id_does_not_match_authenticated_trust(self, client):
        """POST with a trust_id that belongs to a different trust should be rejected."""
        authenticated = Trust(id=uuid.uuid4(), name="Authed Trust")
        other_trust_id = uuid.uuid4()
        app.dependency_overrides[authenticate_trust] = lambda: authenticated

        payload = {
            "query_id": str(uuid.uuid4()),
            "trust_id": str(other_trust_id),
            "created": "2023-10-01T12:00:00Z",
            "record_count": 5,
            "data": [],
        }
        try:
            response = client.post("/api/cohort/results", json=payload)
            assert response.status_code == 403
            assert "not authorised" in response.json()["detail"]
        finally:
            app.dependency_overrides.pop(authenticate_trust, None)


class TestReceiveCohortResultsDispatchGate:
    """A result is written only for a query the hub dispatched to this trust, while the project is UNSTAGED.

    The session is mocked in the order the gate reads: first the trust's ``cohort_query`` task
    statuses for the query, then the ``(query id, project status)`` row. Saving and aggregation
    are patched out so each test asserts whether the write path was reached.
    """

    @pytest.fixture
    def trust(self):
        return Trust(id=uuid.uuid4(), name="Dispatched Trust")

    @pytest.fixture
    def payload(self, trust):
        return {
            "query_id": str(uuid.uuid4()),
            "trust_id": str(trust.id),
            "created": "2023-10-01T12:00:00Z",
            "record_count": 5,
            "data": [],
        }

    @staticmethod
    def _post(mock_db_session, trust, payload, task_statuses, query_row):
        mock_db_session.exec.side_effect = [
            MagicMock(all=MagicMock(return_value=task_statuses)),
            MagicMock(first=MagicMock(return_value=query_row)),
        ]
        app.dependency_overrides[authenticate_trust] = lambda: trust
        app.dependency_overrides[get_session] = lambda: mock_db_session
        try:
            with (
                patch("flip_api.private_services.receive_cohort_results._save_individual_result") as save,
                patch("flip_api.private_services.receive_cohort_results._aggregate_and_save_results") as aggregate,
            ):
                response = TestClient(app).post("/api/cohort/results", json=payload)
        finally:
            app.dependency_overrides.pop(authenticate_trust, None)
            app.dependency_overrides.pop(get_session, None)
        return response, save, aggregate

    @pytest.mark.parametrize("task_status", [TaskStatus.IN_PROGRESS, TaskStatus.COMPLETED, TaskStatus.FAILED])
    def test_dispatched_task_and_unstaged_project_writes_the_result(self, mock_db_session, trust, payload, task_status):
        query_row = (UUID(payload["query_id"]), ProjectStatus.UNSTAGED)
        response, save, aggregate = self._post(mock_db_session, trust, payload, [task_status], query_row)

        assert response.status_code == 200, response.text
        save.assert_called_once()
        aggregate.assert_called_once_with(mock_db_session, UUID(payload["query_id"]))

    def test_query_without_a_project_is_accepted(self, mock_db_session, trust, payload):
        query_row = (UUID(payload["query_id"]), None)
        response, save, _ = self._post(mock_db_session, trust, payload, [TaskStatus.IN_PROGRESS], query_row)

        assert response.status_code == 200, response.text
        save.assert_called_once()

    def test_no_task_for_query_and_trust_is_refused_without_a_query_lookup(self, mock_db_session, trust, payload):
        """Covers both a query dispatched to other trusts and a query id that does not exist:
        neither has a task for this trust, and the refusal is identical so nothing is leaked."""
        response, save, aggregate = self._post(mock_db_session, trust, payload, [], None)

        assert response.status_code == 403
        assert response.json()["detail"] == _NOT_DISPATCHED_DETAIL
        assert "not found" not in _NOT_DISPATCHED_DETAIL.lower()
        assert mock_db_session.exec.call_count == 1
        save.assert_not_called()
        aggregate.assert_not_called()

    @pytest.mark.parametrize("task_status", [TaskStatus.PENDING, TaskStatus.CANCELLED])
    def test_task_not_yet_handed_to_the_trust_is_refused(self, mock_db_session, trust, payload, task_status):
        query_row = (UUID(payload["query_id"]), ProjectStatus.UNSTAGED)
        response, save, _ = self._post(mock_db_session, trust, payload, [task_status], query_row)

        assert response.status_code == 403
        assert response.json()["detail"] == _NOT_DISPATCHED_DETAIL
        save.assert_not_called()

    def test_dispatched_task_whose_query_row_is_gone_is_404_not_500(self, mock_db_session, trust, payload):
        response, save, _ = self._post(mock_db_session, trust, payload, [TaskStatus.IN_PROGRESS], None)

        assert response.status_code == 404
        save.assert_not_called()

    @pytest.mark.parametrize("project_status", [ProjectStatus.STAGED, ProjectStatus.APPROVED])
    def test_project_no_longer_unstaged_is_refused(self, mock_db_session, trust, payload, project_status):
        query_row = (UUID(payload["query_id"]), project_status)
        response, save, aggregate = self._post(mock_db_session, trust, payload, [TaskStatus.IN_PROGRESS], query_row)

        assert response.status_code == 403
        assert "staged/approved" in response.json()["detail"]
        save.assert_not_called()
        aggregate.assert_not_called()
