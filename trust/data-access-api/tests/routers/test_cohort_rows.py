"""The saved copy of an approved cohort, over a real store directory (FLIP#2594)."""

import datetime as dt
import decimal
import json
import os
import stat
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import numpy as np
import pandas as pd
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from data_access_api.config import get_settings
from data_access_api.main import app
from data_access_api.routers.cohort import _BELOW_THRESHOLD_DETAIL
from data_access_api.services import cohort_rows
from data_access_api.services.cohort import _read_frame
from tests.conftest import AUTH_HEADERS, FL_CLIENT_HEADERS, engine_returning

client = TestClient(app)

PROJECT = "8b2e9d6e-5a53-4f2e-9c37-2c8f4f0f2d11"
QUERY = "SELECT person_id, accession_id, label FROM omop.image_occurrence"
BODY = {"encrypted_project_id": "sealed", "query": QUERY}


class Omop:
    """A trust's OMOP: the rows the cohort query returns, and how often it and the imaging lookups ran."""

    def __init__(self, people: int = 12) -> None:
        self.rows = pd.DataFrame(
            {
                "person_id": range(people),
                "accession_id": [f"A{i:02d}" for i in range(people)],
                "label": [i % 2 for i in range(people)],
            }
        )
        self.cohort_queries = 0
        self.lookups = 0

    def run_cohort(self, *_args, **_kwargs) -> pd.DataFrame:
        self.cohort_queries += 1
        return self.rows.copy()

    def look_up(self, query=None, params=None, **_kwargs) -> pd.DataFrame:
        self.lookups += 1
        known = [i for i in params["accession_ids"] if i in set(self.rows["accession_id"])]
        if "COUNT(DISTINCT" in str(query):
            return pd.DataFrame({"subject_count": [len(set(known))]})
        return pd.DataFrame({"accession_id": known})

    def forget_calls(self) -> None:
        self.cohort_queries = self.lookups = 0


@pytest.fixture
def record(tmp_path, monkeypatch):
    """The project's directory in a store of its own."""
    monkeypatch.setattr(get_settings(), "COHORT_SNAPSHOT_DIR", str(tmp_path))
    return tmp_path / PROJECT


@pytest.fixture
def omop(record):
    omop = Omop()
    with (
        patch("data_access_api.routers.cohort.decrypt", return_value=PROJECT),
        patch("data_access_api.routers.cohort.get_records", side_effect=omop.run_cohort),
        patch("data_access_api.services.cohort.get_records", side_effect=omop.look_up),
    ):
        yield omop


def approve() -> None:
    assert client.post("/cohort/snapshot", json=BODY, headers=AUTH_HEADERS).status_code == 200


def train():
    return client.post("/cohort/dataframe", json=BODY, headers=FL_CLIENT_HEADERS)


def accessions():
    return client.post("/cohort/accession-ids", json=BODY, headers=AUTH_HEADERS)


def age(record, days: float, filename: str = "rows.json") -> None:
    """Make a saved file ``days`` old, in its contents and on disk."""
    path = record / filename
    saved_at = datetime.now(UTC) - timedelta(days=days)
    path.write_text(json.dumps({**json.loads(path.read_text()), "saved_at": saved_at.isoformat()}))
    os.utime(path, (saved_at.timestamp(), saved_at.timestamp()))


def test_after_approval_nothing_queries_omop(omop):
    approve()
    assert omop.cohort_queries == 1
    omop.forget_calls()

    for _ in range(5):  # rounds of one model, or models of one project
        assert train().json() == omop.rows.to_dict(orient="list")
        assert accessions().json() == {"accession_ids": list(omop.rows["accession_id"])}

    assert (omop.cohort_queries, omop.lookups) == (0, 0)


@pytest.mark.parametrize("first_id", [1234567890123456789, 12345678901234567891], ids=["bigint", "above-int64"])
def test_a_null_person_id_costs_no_approved_patient_their_rows(omop, record, first_id):
    """Approved without a NULL, read again with one: each id still matches, and is served exactly."""
    ids = [first_id + i for i in range(12)]
    omop.rows["person_id"] = ids
    approve()
    age(record, 10.1)
    rows = [*zip(ids, omop.rows["accession_id"]), (None, "A00")]
    omop.rows = _read_frame("SELECT", engine_returning(["person_id", "accession_id"], rows))

    assert train().json()["person_id"] == [*ids, None]
    assert train().json()["person_id"] == [*ids, None], "the saved copy"


def test_rows_are_read_again_once_after_the_interval_and_only_lose_people(omop, record):
    approve()
    left, joined = omop.rows.iloc[[0]], pd.DataFrame({"person_id": [99], "accession_id": ["A99"], "label": [1]})
    omop.rows = pd.concat([omop.rows.iloc[1:], joined], ignore_index=True)

    age(record, 9.9)
    assert left["person_id"][0] in train().json()["person_id"], "not due yet"

    omop.forget_calls()
    age(record, 10.1)
    assert train().json()["person_id"] == list(range(1, 12))
    assert train().json()["person_id"] == list(range(1, 12))
    assert omop.cohort_queries == 1
    assert accessions().json()["accession_ids"] == [f"A{i:02d}" for i in range(1, 12)]


def test_readers_who_find_the_rows_due_share_one_query(omop, record):
    approve()
    age(record, 11)
    omop.forget_calls()

    with ThreadPoolExecutor(4) as pool:
        assert {response.status_code for response in pool.map(lambda _: train(), range(4))} == {200}

    assert omop.cohort_queries == 1


@pytest.mark.parametrize("failure", ["query", "threshold"])
def test_a_read_that_cannot_renew_the_rows_is_refused_and_replaces_nothing(omop, record, failure):
    approve()
    age(record, 11)
    before = (record / "rows.json").read_bytes(), (record / "imaging.json").read_bytes()
    everyone = omop.rows
    if failure == "query":
        with patch("data_access_api.routers.cohort.get_records", side_effect=HTTPException(504, "Query timed out.")):
            assert train().status_code == 504
    else:
        omop.rows = everyone.iloc[:3]
        assert train().json() == {"detail": _BELOW_THRESHOLD_DETAIL}
    assert ((record / "rows.json").read_bytes(), (record / "imaging.json").read_bytes()) == before

    omop.rows = everyone
    assert train().status_code == 200, "the next read tries again"


def test_raising_the_threshold_applies_to_saved_rows(omop, monkeypatch):
    approve()
    monkeypatch.setattr(get_settings(), "COHORT_QUERY_THRESHOLD", 13)

    for response in (train(), accessions()):
        assert (response.status_code, response.json()) == (403, {"detail": _BELOW_THRESHOLD_DETAIL})


def test_a_project_approved_before_rows_were_saved_gets_its_copy_on_first_use(omop, record):
    approve()
    (record / "rows.json").unlink()
    (record / "imaging.json").unlink()
    omop.forget_calls()

    for _ in range(2):
        assert accessions().status_code == 200
    assert (omop.cohort_queries, omop.lookups) == (0, 2), "the page alone never runs the cohort query"
    for _ in range(2):
        assert train().status_code == 200
    assert omop.cohort_queries == 1


def test_deleting_the_record_deletes_the_rows(omop, record):
    approve()
    assert client.post("/cohort/snapshot/delete", json=BODY, headers=AUTH_HEADERS).json() == {"deleted": True}

    assert not record.exists()
    assert train().status_code == 403


def test_expired_rows_are_deleted_and_the_rest_of_the_record_is_kept(omop, record):
    approve()
    cohort_rows.delete_expired_rows()
    assert (record / "rows.json").exists()

    age(record, 10.1)
    cohort_rows.delete_expired_rows()

    assert sorted(path.name for path in record.iterdir()) == ["imaging.json", "membership.json"]
    assert train().status_code == 200


@pytest.mark.parametrize("content", [b"", b"{", b'{"columns": {"person_id": [4242]}}'])
def test_an_unreadable_copy_is_read_from_omop_and_its_rows_are_not_logged(omop, record, content, caplog):
    approve()
    (record / "rows.json").write_bytes(content)

    assert train().json() == omop.rows.to_dict(orient="list")
    assert "4242" not in caplog.text


def test_rows_over_the_size_limit_are_served_from_omop(omop, record, monkeypatch):
    approve()
    (record / "rows.json").unlink()
    monkeypatch.setattr(get_settings(), "SNAPSHOT_MAX_BYTES", 10)

    assert train().status_code == 200
    assert not (record / "rows.json").exists()


def test_a_store_that_cannot_be_written_still_serves(omop, record):
    approve()
    (record / "rows.json").unlink()

    with patch.object(cohort_rows.os, "replace", side_effect=OSError("read-only")):
        assert train().status_code == 200
    assert sorted(path.name for path in record.iterdir()) == ["imaging.json", "membership.json"], "no debris"


def test_a_failed_imaging_lookup_does_not_stop_training(omop, record):
    approve()
    age(record, 11)

    with patch("data_access_api.routers.cohort.keep_imaging_accessions", side_effect=RuntimeError("no table")):
        assert train().status_code == 200
    assert accessions().status_code == 200, "the list saved at approval stands"


def test_an_imaging_list_that_fell_below_the_threshold_is_not_saved(omop, record):
    """The cohort query still finds everyone, but image_occurrence is being reloaded."""
    approve()
    age(record, 11)
    everyone = omop.rows

    with patch("data_access_api.services.cohort.get_records", side_effect=lambda *_, **__: pd.DataFrame()):
        assert train().status_code == 200

    assert accessions().json()["accession_ids"] == list(everyone["accession_id"])


def test_the_imaging_list_of_a_project_nobody_trains_on_is_looked_up_again_after_the_interval(omop, record):
    """Otherwise the scans of a patient who opted out would stay in XNAT for as long as nobody trained."""
    approve()
    omop.rows = omop.rows.iloc[1:]
    omop.forget_calls()
    age(record, 9.9, "imaging.json")
    assert "A00" in accessions().json()["accession_ids"], "not due yet"

    age(record, 10.1, "imaging.json")
    for _ in range(3):
        assert "A00" not in accessions().json()["accession_ids"]

    assert (omop.cohort_queries, omop.lookups) == (0, 2)


def test_a_fresh_accession_list_is_read_from_omop_and_saved(omop):
    """imaging-api asks for one before it deletes a study from XNAT."""
    approve()
    omop.rows = omop.rows.iloc[1:]
    assert "A00" in accessions().json()["accession_ids"]

    fresh = client.post("/cohort/accession-ids", json={**BODY, "fresh": True}, headers=AUTH_HEADERS).json()

    assert "A00" not in fresh["accession_ids"]
    assert accessions().json() == fresh


def test_only_the_service_user_can_read_the_rows(omop, record):
    approve()

    assert stat.S_IMODE((record / "rows.json").stat().st_mode) == 0o600


def test_saved_rows_answer_byte_for_byte_as_fresh_ones(omop, record):
    """A round served from the copy must not see other types than the round that made it."""
    people = len(omop.rows)
    omop.rows = omop.rows.assign(
        score=[1.5, np.nan] * (people // 2),
        seen=pd.Timestamp("2021-02-03 04:05:06.7"),
        born=dt.date(1950, 1, 2),
        dose=decimal.Decimal("1.50"),
        name=["Zoë", None] * (people // 2),
        inpatient=True,
    )
    approve()
    (record / "rows.json").unlink()

    fresh, saved = train(), train()

    assert fresh.status_code == 200
    assert saved.content == fresh.content
