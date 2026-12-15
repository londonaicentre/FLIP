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

"""End-to-end cohort query tests across trust-api → data-access-api → omop-db.

The chain runs without any ``httpx`` / ``make_request`` mocks: data-access-api is a real
process talking to a real Postgres seeded from ``fixtures/omop_seed.sql`` (MI-CDM shape —
``image_occurrence`` joined to ``concept`` for modality lookups). Counts in the seed are
stable, so assertions read like SQL: "20 CT scans in the dataset, expect modality counts
to add up to 20". When a count assertion drifts you should update the seed and the
test together — the comments at the top of the seed call out the expected totals.
"""

import json
from typing import Any

import pytest

from trust_api.services.task_handlers import handle_cohort_query
from trust_api.utils.http import INVALID_QUERY, UPSTREAM_ERROR_DETAIL


def _payload(query: str, query_id: str = "qid-1", trust_id: str = "trust_test") -> dict[str, Any]:
    """Compact CohortQueryInput-shaped payload used across every test."""
    return {
        "encrypted_project_id": "enc-project-1",
        "query_id": query_id,
        "query_name": "B3 integration test",
        "query": query,
        "trust_id": trust_id,
    }


# Every series a cohort that projects person_id and accession_id comes back with.
_FIXED_SERIES = {
    "Age Distribution",
    "Sex Distribution",
    "Ethnicity Distribution",
    "Condition Distribution",
    "Modality Distribution",
    "Body Site Distribution",
    "Study Year Distribution",
    "Studies Per Patient Distribution",
}


def _aggregate(stats: dict[str, Any], name: str) -> dict[str, int]:
    """Pull a single named aggregate (e.g. "Sex Distribution") out of the StatisticsResponse data list.

    Returns a ``{value: count}`` mapping. Raises if the aggregate is missing — that's
    the symptom every regression in this code path produces, so a hard failure is right.
    """
    for group in stats["data"]:
        if group["name"] == name:
            return {entry["value"]: int(entry["count"]) for entry in group["results"]}
    raise AssertionError(f"Aggregate {name!r} not found in stats data: {stats['data']}")


# ---------------------------------------------------------------------------
# Happy path — enough rows to clear the threshold; assertions cover the SQL
# template (counts, age + sex distribution) end-to-end.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_happy_path_image_counts_and_age_sex(stub_hub_received):
    """Full cohort query over the image_occurrence table returns deterministic aggregates."""
    result = await handle_cohort_query(
        _payload("SELECT person_id, modality_concept_id, accession_id FROM omop.image_occurrence")
    )

    assert result == {"success": True}

    # Exactly one POST should have hit the stub hub: the cohort/results callback.
    assert len(stub_hub_received) == 1
    callback = stub_hub_received[0]
    assert callback["path"].rstrip("/").endswith("/cohort/results")

    body = json.loads(callback["body"])
    assert body["query_id"] == "qid-1"
    assert body["trust_id"] == "trust_test"
    assert body["record_count"] == 32

    # The fixed distributions and nothing else: no series is named after, or counted per, a
    # column the query projected.
    assert {g["name"] for g in body["data"]} == _FIXED_SERIES

    # Sex Distribution: persons 1-20 appear in image_occurrence; 10 M, 10 F. The SQL
    # groups by gender_source_value of distinct person_id. The compose stack runs at the
    # platform floor, COHORT_QUERY_THRESHOLD=10 (see trust/deploy/compose/compose.test.yml),
    # so each sex clears the bucket-rollup threshold and neither is grouped.
    sex = _aggregate(body, "Sex Distribution")
    assert sex == {"M": 10, "F": 10}

    # Age Distribution: 20 distinct person_ids, decade-bucketed. The seed's birth years are
    # spread so no bucket reaches 10, so every bucket rolls into the single "Other (grouped)" row.
    age = _aggregate(body, "Age Distribution")
    assert age == {"Other (grouped)": 20}

    # Ethnicity: 12 White, 8 Asian among the imaged persons. Asian is below 10: alone in the
    # grouped bucket it would publish its exact count, and left out it is 20 (the sex chart's
    # total) less 12, so White is grouped with it.
    assert _aggregate(body, "Ethnicity Distribution") == {"Other (grouped)": 20}

    # Conditions roll up to the body-system categories: 12 persons with asthma (respiratory);
    # the 5 with hypertension (cardiovascular) are below the floor and dropped, never summed.
    assert _aggregate(body, "Condition Distribution") == {"Disorder of respiratory system": 12}

    # Imaging charts count the cohort's studies: 10 CT spleen, 10 CT head, and the 12 MR/XR
    # studies with no anatomic site recorded; every study is from 2024. Persons 1-12 each have
    # two studies; the 8 single-study persons 13-20 fall below the floor, and are grouped with the
    # 12 for the same reason as ethnicity.
    assert _aggregate(body, "Body Site Distribution") == {"Spleen": 10, "Head": 10, "Not recorded": 12}
    assert _aggregate(body, "Study Year Distribution") == {"2024": 32}
    assert _aggregate(body, "Studies Per Patient Distribution") == {"Other (grouped)": 20}


@pytest.mark.asyncio
async def test_multiple_aggregates_join_returns_all_groups(stub_hub_received):
    """Joining person + image_occurrence + concept still produces every aggregate."""
    query = (
        "SELECT p.person_id, p.gender_source_value, c.concept_name AS modality, io.accession_id "
        "FROM omop.person p "
        "INNER JOIN omop.image_occurrence io ON io.person_id = p.person_id "
        "LEFT JOIN omop.concept c ON c.concept_id = io.modality_concept_id"
    )
    result = await handle_cohort_query(_payload(query, query_id="qid-join"))

    assert result == {"success": True}
    body = json.loads(stub_hub_received[0]["body"])
    assert body["query_id"] == "qid-join"
    assert body["record_count"] == 32  # one row per image_occurrence

    # The aliases the query chose (``modality``) and the columns it projected name no series.
    assert {g["name"] for g in body["data"]} == _FIXED_SERIES


@pytest.mark.asyncio
async def test_realistic_cte_multi_join_shaped_query(stub_hub_received):
    """Mirror the shape of ``flip-api/tests/example_query.sql`` — CTEs + multi-table
    chain + concept-name filter — at small scale.

    The simpler tests above cover the SQL plumbing for a single-table SELECT; this one
    exercises the patterns FLIP users actually write: a procedure-concept CTE, the
    canonical person → visit → procedure → image join, and a ``WHERE`` on
    ``concept_name`` to project a specific cohort. Seed has 10 CT Spleen procedures
    (persons 1-6, 13-16) and 10 CT Head procedures (the rest of 1-20) so the filter returns
    a deterministic 10-row result that clears the threshold of 10.
    """
    query = """
        WITH procedure_concept AS (
            SELECT concept_id, concept_name
            FROM omop.concept
            WHERE domain_id = 'Procedure'
        ),
        modality_concept AS (
            SELECT concept_id, concept_name
            FROM omop.concept
            WHERE concept_class_id = 'Modality'
        )
        SELECT
            p.person_id,
            p.gender_source_value,
            pr.procedure_occurrence_id,
            pr.procedure_date,
            proc_c.concept_name AS procedure_name,
            io.accession_id,
            io.image_occurrence_date,
            mod_c.concept_name AS modality
        FROM omop.person p
        LEFT JOIN omop.visit_occurrence v ON v.person_id = p.person_id
        LEFT JOIN omop.procedure_occurrence pr ON pr.visit_occurrence_id = v.visit_occurrence_id
        LEFT JOIN omop.image_occurrence io ON io.procedure_occurrence_id = pr.procedure_occurrence_id
        LEFT JOIN procedure_concept proc_c ON proc_c.concept_id = pr.procedure_concept_id
        LEFT JOIN modality_concept mod_c ON mod_c.concept_id = io.modality_concept_id
        WHERE proc_c.concept_name = 'CT Spleen'
    """
    result = await handle_cohort_query(_payload(query, query_id="qid-realistic"))

    assert result == {"success": True}
    body = json.loads(stub_hub_received[0]["body"])
    assert body["query_id"] == "qid-realistic"
    # Ten persons (1-6, 13-16) had a CT Spleen procedure in the seed; the CTE filter must
    # drop the other ten (CT Head) plus the four imaging-less persons (21-24) plus the MR/XR
    # rows whose procedure_occurrence_id is NULL.
    assert body["record_count"] == 10
    assert {g["name"] for g in body["data"]} == _FIXED_SERIES


# ---------------------------------------------------------------------------
# Failure modes — each one asserts the handler reports failure cleanly without
# crashing, and that the stub hub never receives a callback.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_below_threshold_result_suppresses_to_hub(stub_hub_received):
    """A non-zero below-threshold cohort (4 XR rows in the seed) is privacy-suppressed by
    data-access-api (200 + empty data, suppressed=True). trust-api treats it as success and
    forwards the suppressed result to the hub so the per-trust chip resolves to "responded"
    with record_count=0 instead of being stuck on "running"."""
    result = await handle_cohort_query(
        # modality_concept_id 4013632 = 'XR'; the seed has 4 such rows (below the threshold
        # of 10) — a genuine below-threshold count, not a zero match.
        _payload("SELECT * FROM omop.image_occurrence WHERE modality_concept_id = 4013632")
    )

    assert result == {"success": True}
    assert len(stub_hub_received) == 1
    callback = stub_hub_received[0]
    assert callback["path"].rstrip("/").endswith("/cohort/results")
    body = json.loads(callback["body"])
    assert body["query_id"] == "qid-1"
    assert body["trust_id"] == "trust_test"
    assert body["record_count"] == 0
    # The suppression flag must survive the trust-api passthrough so the hub/UI can render
    # the "below-threshold" chip (a genuine zero is suppressed the same way) (#519).
    assert body["suppressed"] is True


@pytest.mark.asyncio
async def test_malformed_payload_validation_error(stub_hub_received):
    """Missing required fields in the payload short-circuit before we know which (query_id,
    trust_id) to report against, so trust-api can't usefully tell the hub. No hub callback."""
    # No query_name / encrypted_project_id / query_id / trust_id.
    result = await handle_cohort_query({"query": "SELECT 1"})

    assert result["success"] is False
    assert "validation error" in result["error"].lower()
    assert stub_hub_received == []


@pytest.mark.asyncio
async def test_data_access_api_unreachable_reports_error_to_hub(monkeypatch, stub_hub_received):
    """When data-access-api is unreachable, trust-api still posts an error envelope to the
    hub so the per-trust chip transitions to "errored" instead of being stuck on "running"."""
    from trust_api.services import task_handlers

    # 127.0.0.1:1 — port 1 is privileged and effectively guaranteed to refuse.
    monkeypatch.setattr(task_handlers, "DATA_ACCESS_API_URL", "http://127.0.0.1:1")

    result = await handle_cohort_query(_payload("SELECT * FROM omop.image_occurrence"))

    assert result["success"] is False
    # ``make_request`` maps connection errors to HTTPException(502, "Failed to connect ...").
    assert "failed to connect" in result["error"].lower() or "502" in result["error"]
    # trust-api now reports failures to the hub too — the chip resolves to "errored".
    assert len(stub_hub_received) == 1
    body = json.loads(stub_hub_received[0]["body"])
    assert body["query_id"] == "qid-1"
    assert body["trust_id"] == "trust_test"
    assert body["record_count"] == 0
    assert "failed to connect" in body["error"].lower() or "502" in body["error"]


@pytest.mark.asyncio
async def test_sql_injection_attempt_rejected(stub_hub_received):
    """Multi-statement payloads (e.g. trailing ``DROP``) are filtered by data-access-api's
    validate_query. trust-api forwards the failure to the hub so the chip resolves to "errored"."""
    result = await handle_cohort_query(_payload("SELECT * FROM omop.image_occurrence; DROP TABLE omop.person"))

    assert result["success"] is False
    # The AST-based validate_query enforces a single-statement invariant before any DDL/
    # DML check, so query-stacking is a 400 that data-access-api marks as a refusal of the
    # query itself. That is the one upstream text trust-api relays: the kind, and the reason.
    assert result["error"] == INVALID_QUERY
    assert len(stub_hub_received) == 1
    body = json.loads(stub_hub_received[0]["body"])
    assert body["error"] == INVALID_QUERY
    assert "one sql statement" in body["error_detail"].lower()


@pytest.mark.asyncio
async def test_missing_table_returns_failure(stub_hub_received):
    """Querying a table that doesn't exist surfaces as a 400 from data-access-api and is
    reported to the hub as an error envelope (per-trust chip → "errored")."""
    result = await handle_cohort_query(_payload("SELECT * FROM omop.does_not_exist"))

    assert result["success"] is False
    # The status code and a fixed detail: nothing the database said travels on.
    assert result["error"] == f"400: {UPSTREAM_ERROR_DETAIL}"
    assert len(stub_hub_received) == 1
    body = json.loads(stub_hub_received[0]["body"])
    assert body["error"] == f"400: {UPSTREAM_ERROR_DETAIL}"
    assert "error_detail" not in body
