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

"""Direct ``/cohort`` endpoint tests against data-access-api + a real MI-CDM Postgres.

Complements the trust-api integration suite — that one goes through trust-api's
handler; this one drives data-access-api directly to keep coverage focused on the
SQL template + MI-CDM schema layer. Same compose stack, same seed (``image_occurrence``
joined to ``concept`` for modality lookups), asserts on counts that match the seed
comments (omop_seed.sql).
"""

import httpx
import pytest

from tests.integration.conftest import AUTH_HEADERS, FL_CLIENT_HEADERS


@pytest.fixture
def http_client(data_access_api_url: str):
    """Plain httpx client with auth pre-baked. Per-test scope so timeouts stay tight."""
    with httpx.Client(base_url=data_access_api_url, headers=AUTH_HEADERS, timeout=30.0) as client:
        yield client


def _cohort_payload(query: str) -> dict:
    return {
        "encrypted_project_id": "enc-1",
        "query_id": "qid-direct",
        "query_name": "B3 direct test",
        "query": query,
        "trust_id": "trust_test",
    }


# Row-level routes key everything on the hub project id, which must be a UUID (it becomes a
# directory name in the snapshot store).
_PROJECT_A = "0b91a3f2-30c3-4bd5-9a1e-2f24c7f5a111"
_PROJECT_B = "4d5e6f70-8192-4a3b-bc4d-5e6f70819222"


def _dataframe_payload(query: str, project_id: str = _PROJECT_A) -> dict:
    """Payload for the row-level + snapshot routes, which take ``DataframeQuery``.

    ``encrypted_project_id`` is encrypted with the same AES key the container is configured
    with, so the decrypt path stays real rather than mocked. The import is function-local:
    the conftest pins ``AES_KEY_BASE64`` before any ``data_access_api`` module builds its
    Settings singleton.
    """
    from data_access_api.utils.encryption import PROJECT_ID_CONTEXT, encrypt

    return {"encrypted_project_id": encrypt(project_id, context=PROJECT_ID_CONTEXT), "query": query}


def test_cohort_endpoint_returns_aggregates_for_image_occurrences(http_client):
    """All 32 image_occurrence rows clear the threshold and come back with the full aggregate set."""
    response = http_client.post(
        "/cohort",
        json=_cohort_payload("SELECT person_id, modality_concept_id, accession_id FROM omop.image_occurrence"),
    )
    assert response.status_code == 200, response.text

    body = response.json()
    assert body["record_count"] == 32
    # The fixed distributions and nothing else: no series per projected column.
    series = {g["name"]: {r["value"]: r["count"] for r in g["results"]} for g in body["data"]}
    assert set(series) == {
        "Age Distribution",
        "Sex Distribution",
        "Ethnicity Distribution",
        "Condition Distribution",
        "Modality Distribution",
        "Body Site Distribution",
        "Study Year Distribution",
        "Studies Per Patient Distribution",
    }
    # The new charts' SQL against real Postgres (counts from the seed comments). No bucket below
    # the threshold of 10 is shown: Asian (8) and the single-study patients (8) would each be the
    # cohort's 20 patients less the one bucket shown beside them, so they are grouped with it, and
    # the overlapping hypertension category (5) is dropped.
    assert series["Ethnicity Distribution"] == {"Other (grouped)": 20}
    assert series["Condition Distribution"] == {"Disorder of respiratory system": 12}
    assert series["Body Site Distribution"] == {"Spleen": 10, "Head": 10, "Not recorded": 12}
    assert series["Study Year Distribution"] == {"2024": 32}
    assert series["Studies Per Patient Distribution"] == {"Other (grouped)": 20}


def test_cohort_endpoint_suppresses_below_threshold(http_client):
    """A non-zero below-threshold cohort (4 XR rows in the seed) is privacy-suppressed:
    HTTP 200 with record_count=0, empty data and suppressed=True (#519)."""
    response = http_client.post(
        "/cohort",
        json=_cohort_payload(
            # modality_concept_id 4013632 = 'XR' (Plain Film); the seed has 4 such rows,
            # below the threshold of 10 — a genuine below-threshold count, not a zero.
            "SELECT person_id, modality_concept_id, accession_id "
            "FROM omop.image_occurrence WHERE modality_concept_id = 4013632"
        ),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["record_count"] == 0
    assert body["data"] == []
    # The 0 is privacy suppression of a real (1-9) count; a genuine zero is suppressed the
    # same way, so the flag can't reveal which 0s were genuine (#519).
    assert body["suppressed"] is True


def test_cohort_endpoint_genuine_zero_is_suppressed(http_client):
    """Privacy regression: a query matching no rows is suppressed identically to a
    below-threshold count (record_count=0, suppressed=True), so the wire never reveals a
    genuine zero apart from a small count (#519, security review)."""
    response = http_client.post(
        "/cohort",
        json=_cohort_payload("SELECT * FROM omop.image_occurrence WHERE accession_id = 'NONEXISTENT'"),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["record_count"] == 0
    assert body["data"] == []
    assert body["suppressed"] is True


def test_cohort_endpoint_rejects_unsafe_sql(http_client):
    """validate_query rejects SQL injection attempts. The AST-based validator drops the
    multi-statement payload before the second statement (``DROP``) can reach Postgres."""
    response = http_client.post(
        "/cohort",
        json=_cohort_payload("SELECT * FROM omop.image_occurrence; DROP TABLE omop.person"),
    )
    assert response.status_code == 400
    # validate_query enforces "exactly one statement per request" as its first rule, so
    # query-stacking attempts are caught before the DDL/DML test.
    assert "one sql statement" in response.json()["detail"].lower()


def test_cohort_endpoint_requires_auth_header(data_access_api_url):
    """The ``/cohort`` router is gated by the trust-internal service key."""
    with httpx.Client(base_url=data_access_api_url, timeout=30.0) as client:
        response = client.post("/cohort", json=_cohort_payload("SELECT * FROM omop.image_occurrence"))
    assert response.status_code == 401


def test_cohort_endpoint_refuses_the_fl_client(http_client):
    """Statistics takes trust-api's key; the fl-client's, which job code can read, is refused."""
    response = http_client.post(
        "/cohort", json=_cohort_payload("SELECT * FROM omop.image_occurrence"), headers=FL_CLIENT_HEADERS
    )
    assert response.status_code == 401


# ---------------------------------------------------------------------------
# Snapshot lifecycle: the row-level routes serve ONLY the frozen approved cohort
# (FLIP#857). Each test uses its own project UUID so the per-session store never
# couples tests; snapshots are cleaned up where a later test would collide.
# ---------------------------------------------------------------------------

_SEED_COHORT_QUERY = (
    "SELECT c.concept_code AS modality, io.accession_id "
    "FROM omop.image_occurrence io "
    "LEFT JOIN omop.concept c ON c.concept_id = io.modality_concept_id"
)


def _create_snapshot(http_client, query: str, project_id: str) -> httpx.Response:
    return http_client.post("/cohort/snapshot", json=_dataframe_payload(query, project_id))


def test_row_level_routes_refuse_without_a_snapshot(http_client):
    """Fail-closed: no approved snapshot ⇒ no row-level data, on both routes."""
    payload = _dataframe_payload("SELECT * FROM omop.image_occurrence", "97fca5ab-0000-4000-8000-000000000001")
    for path in ("/cohort/dataframe", "/cohort/accession-ids"):
        headers = FL_CLIENT_HEADERS if path == "/cohort/dataframe" else AUTH_HEADERS
        response = http_client.post(path, json=payload, headers=headers)
        assert response.status_code == 403, response.text
        assert response.json()["detail"] == "No approved cohort snapshot exists for this project."


def test_fl_client_key_cannot_define_or_destroy_a_cohort(http_client):
    """End-to-end: the fl-client's key, which researcher code can read, is refused on the
    snapshot routes that define and destroy a project's frozen cohort."""
    from data_access_api.utils.encryption import PROJECT_ID_CONTEXT, encrypt

    create = http_client.post(
        "/cohort/snapshot", json=_dataframe_payload(_SEED_COHORT_QUERY, _PROJECT_B), headers=FL_CLIENT_HEADERS
    )
    assert create.status_code == 401, create.text
    delete = http_client.post(
        "/cohort/snapshot/delete",
        json={"encrypted_project_id": encrypt(_PROJECT_B, context=PROJECT_ID_CONTEXT)},
        headers=FL_CLIENT_HEADERS,
    )
    assert delete.status_code == 401, delete.text


def test_snapshot_then_dataframe_serves_the_frozen_cohort(http_client):
    """The full approval-time flow: freeze once, then serve — ignoring the client's SQL."""
    created = _create_snapshot(http_client, _SEED_COHORT_QUERY, _PROJECT_A)
    assert created.status_code == 200, created.text
    body = created.json()
    assert body["row_count"] == 32
    assert body["has_accessions"] is True
    assert set(body["columns"]) == {"modality", "accession_id"}

    # The served query is hostile-looking and never executed: the approved query of record runs instead.
    response = http_client.post(
        "/cohort/dataframe", json=_dataframe_payload("SELECT * FROM omop.person", _PROJECT_A), headers=FL_CLIENT_HEADERS
    )
    assert response.status_code == 200, response.text
    frame = response.json()
    assert set(frame.keys()) == {"modality", "accession_id"}
    assert len(frame["modality"]) == 32
    assert frame["modality"].count("CT") == 20
    assert frame["modality"].count("MR") == 8
    assert frame["modality"].count("XR") == 4
    assert len(set(frame["accession_id"])) == 32

    # And the frozen accession pointer set serves from the same artefact.
    ids_response = http_client.post(
        "/cohort/accession-ids",
        json=_dataframe_payload("SELECT 1 AS nothing FROM omop.person", _PROJECT_A),
    )
    assert ids_response.status_code == 200, ids_response.text
    accession_ids = ids_response.json()["accession_ids"]
    assert len(accession_ids) == 32
    assert "ACC-1001" in accession_ids


def test_accession_ids_releases_only_values_that_are_imaging_accessions(http_client):
    """Values aliased to ``accession_id`` that are not imaging accessions are never returned.

    The real accessions clear the floor on their own, so before FLIP#1259's fix every value came
    back — person-level data riding out under the alias, past a ``cohort.dataframe`` deny. The
    snapshot freezes only the values that resolved through ``omop.image_occurrence``, so the
    accession route serves those while the training frame keeps every row it was approved with.
    """
    project_id = "97fca5ab-0000-4000-8000-000000000006"
    created = _create_snapshot(
        http_client,
        "SELECT accession_id FROM omop.image_occurrence "
        "UNION ALL SELECT concat(p.person_id, '|', p.year_of_birth) AS accession_id FROM omop.person p",
        project_id,
    )
    assert created.status_code == 200, created.text

    response = http_client.post(
        "/cohort/accession-ids", json=_dataframe_payload("SELECT 1 AS one FROM omop.person", project_id)
    )
    assert response.status_code == 200, response.text
    accession_ids = response.json()["accession_ids"]
    assert len(accession_ids) == 32
    assert all(value.startswith("ACC-") for value in accession_ids), accession_ids


def test_tabular_snapshot_serves_empty_accession_list(http_client):
    """A frozen cohort without accession_id is a tabular project: imaging no-ops, no error.

    (Pre-snapshot, a cohort not projecting accession_id produced an UndefinedColumn 400 out
    of the live wrapped query; with frozen serving the column's absence is a legitimate
    project shape, recorded in the snapshot's metadata.)
    """
    created = _create_snapshot(http_client, "SELECT person_id FROM omop.person", _PROJECT_B)
    assert created.status_code == 200, created.text
    assert created.json()["has_accessions"] is False

    response = http_client.post(
        "/cohort/accession-ids",
        json=_dataframe_payload("SELECT person_id FROM omop.person", _PROJECT_B),
    )
    assert response.status_code == 200, response.text
    assert response.json()["accession_ids"] == []


def test_below_threshold_snapshot_is_refused_and_persists_nothing(http_client):
    """The disclosure floor is enforced at freeze time; a refused freeze leaves no artefact.

    modality_concept_id 4013632 = 'XR'; the seed has 4 such rows, under the stack's
    COHORT_QUERY_THRESHOLD of 10. The refusal text matches the row-level routes' fixed
    below-threshold string, and a zero-row cohort refuses byte-identically so the snapshot
    route cannot act as a row-count oracle either.
    """
    project_id = "97fca5ab-0000-4000-8000-000000000002"
    below = _create_snapshot(
        http_client,
        "SELECT accession_id FROM omop.image_occurrence WHERE modality_concept_id = 4013632",
        project_id,
    )
    zero = _create_snapshot(
        http_client,
        "SELECT accession_id FROM omop.image_occurrence WHERE accession_id = 'NONEXISTENT'",
        project_id,
    )
    assert below.status_code == zero.status_code == 403
    assert below.text == zero.text
    assert below.json()["detail"] == "Cohort is too small for row-level data to be released."

    # Nothing was persisted: the project still refuses row-level serving outright.
    response = http_client.post(
        "/cohort/dataframe",
        json=_dataframe_payload("SELECT 1 AS one FROM omop.person", project_id),
        headers=FL_CLIENT_HEADERS,
    )
    assert response.status_code == 403
    assert response.json()["detail"] == "No approved cohort snapshot exists for this project."


def test_snapshot_gates_on_distinct_subjects_not_rows(http_client):
    """Sixteen imaging rows from eight patients is eight subjects — under the stack's floor of 10
    even though the row count clears it — so nothing is frozen; and a cohort exposing neither
    person_id nor accession_id is refused as a 400 naming the column, never persisted."""
    project_id = "97fca5ab-0000-4000-8000-000000000005"
    few_subjects = _create_snapshot(
        http_client,
        "SELECT person_id, accession_id FROM omop.image_occurrence WHERE person_id BETWEEN 1 AND 8",
        project_id,
    )
    assert few_subjects.status_code == 403, few_subjects.text
    assert few_subjects.json()["detail"] == "Cohort is too small for row-level data to be released."

    uncountable = _create_snapshot(http_client, "SELECT modality_concept_id FROM omop.image_occurrence", project_id)
    assert uncountable.status_code == 400, uncountable.text
    assert "person_id" in uncountable.json()["detail"]

    response = http_client.post(
        "/cohort/dataframe",
        json=_dataframe_payload("SELECT 1 AS one FROM omop.person", project_id),
        headers=FL_CLIENT_HEADERS,
    )
    assert response.status_code == 403
    assert response.json()["detail"] == "No approved cohort snapshot exists for this project."


def test_snapshot_route_rejects_unsafe_sql(http_client):
    """validate_query remains the authority on the one query the snapshot route executes."""
    response = _create_snapshot(
        http_client,
        "INSERT INTO omop.person (person_id) VALUES (999)",
        "97fca5ab-0000-4000-8000-000000000003",
    )
    assert response.status_code == 400, response.text


def test_snapshot_freezes_once_and_delete_removes_it(http_client):
    """Freeze-once, the FLIP#997 teardown hook, and a fresh freeze once the record is gone, end to end."""
    from data_access_api.utils.encryption import PROJECT_ID_CONTEXT, encrypt

    project_id = "97fca5ab-0000-4000-8000-000000000004"
    first = _create_snapshot(http_client, _SEED_COHORT_QUERY, project_id)
    assert first.status_code == 200, first.text

    # A repeated request (the hub re-queues a snapshot whose result it never received) keeps the
    # frozen membership rather than re-running a query that could admit new patients.
    repeated = _create_snapshot(http_client, "SELECT person_id, accession_id FROM omop.image_occurrence", project_id)
    assert repeated.status_code == 200, repeated.text
    assert repeated.json() == first.json()

    deleted = http_client.post(
        "/cohort/snapshot/delete",
        json={"encrypted_project_id": encrypt(project_id, context=PROJECT_ID_CONTEXT)},
    )
    assert deleted.status_code == 200
    assert deleted.json() == {"deleted": True}
    again = http_client.post(
        "/cohort/snapshot/delete",
        json={"encrypted_project_id": encrypt(project_id, context=PROJECT_ID_CONTEXT)},
    )
    assert again.json() == {"deleted": False}

    refused = http_client.post(
        "/cohort/dataframe",
        json=_dataframe_payload("SELECT 1 AS one FROM omop.person", project_id),
        headers=FL_CLIENT_HEADERS,
    )
    assert refused.status_code == 403

    # A record that is gone (deleted here; lost with the store in the field) is frozen afresh when the hub
    # re-queues the snapshot — the one way a trust's membership is ever written a second time.
    refrozen = _create_snapshot(http_client, "SELECT person_id, accession_id FROM omop.image_occurrence", project_id)
    assert refrozen.status_code == 200, refrozen.text
    served = http_client.post(
        "/cohort/dataframe",
        json=_dataframe_payload("SELECT 1 AS one FROM omop.person", project_id),
        headers=FL_CLIENT_HEADERS,
    )
    assert set(served.json().keys()) == {"person_id", "accession_id"}
