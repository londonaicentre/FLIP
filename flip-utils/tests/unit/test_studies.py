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

"""A study imaging-api cannot serve is skipped and counted; anything else, or too few studies, stops the run."""

from pathlib import Path
from unittest.mock import Mock

import pandas as pd
import pytest
import requests

from flip.constants.flip_constants import ResourceType
from flip.exceptions import TooFewStudiesError
from flip.studies import DEFAULT_MIN_FETCHED_FRACTION, StudyFetcher


def _http_error(status: int) -> requests.HTTPError:
    response = requests.Response()
    response.status_code = status
    return requests.HTTPError(f"{status} from imaging-api", response=response)


def _flip(outcomes: dict[str, object]) -> Mock:
    """A FLIP whose get_by_accession_number returns a folder, or raises the exception given, per accession."""

    def get(_project_id: str, accession_id: str, resource_type: object) -> Path:
        outcome = outcomes[accession_id]
        if isinstance(outcome, BaseException):
            raise outcome
        return Path(str(outcome))

    flip = Mock()
    flip.get_by_accession_number.side_effect = get
    return flip


def test_a_404_is_skipped_and_counted(tmp_path: Path) -> None:
    flip = _flip({"ACC1": tmp_path, "ACC2": _http_error(404), "ACC3": tmp_path})
    fetcher = StudyFetcher(flip, "project", ResourceType.NIFTI)

    folders = [fetcher.fetch(accession) for accession in ("ACC1", "ACC2", "ACC3")]

    assert folders == [tmp_path, None, tmp_path]
    assert fetcher.fetched == 2
    assert fetcher.skipped == ["ACC2"]
    fetcher.check()  # 2 of 3 is above the default floor
    flip.get_by_accession_number.assert_any_call("project", "ACC2", resource_type=ResourceType.NIFTI)


def test_metrics_carry_counts_only(tmp_path: Path) -> None:
    fetcher = StudyFetcher(_flip({"ACC1": tmp_path, "ACC2": _http_error(404)}), "project", ResourceType.DICOM)
    fetcher.fetch("ACC1")
    fetcher.fetch("ACC2")

    assert fetcher.metrics(training_samples=7) == {
        "STUDIES_FETCHED": 1,
        "STUDIES_SKIPPED": 1,
        "TRAINING_SAMPLES": 7,
    }


def test_metrics_leave_out_study_counts_when_no_study_was_asked_for() -> None:
    # An app that reads a local folder in the simulator never calls fetch: a zero would say nothing was fetched.
    fetcher = StudyFetcher(_flip({}), "project", ResourceType.DICOM)

    assert fetcher.metrics(training_samples=7) == {"TRAINING_SAMPLES": 7}


def test_a_study_named_on_several_rows_is_fetched_and_counted_once(tmp_path: Path) -> None:
    flip = _flip({"ACC1": tmp_path, "ACC2": _http_error(404)})
    fetcher = StudyFetcher(flip, "project", ResourceType.NIFTI)

    folders = [fetcher.fetch(accession) for accession in ("ACC1", "ACC2", "ACC1", "ACC2")]

    assert folders == [tmp_path, None, tmp_path, None]
    assert fetcher.fetched == 1
    assert fetcher.skipped == ["ACC2"]
    assert flip.get_by_accession_number.call_count == 2


@pytest.mark.parametrize("missing", [None, float("nan"), pd.NA], ids=["none", "nan", "pd-na"])
def test_a_row_with_no_accession_id_is_passed_over_and_not_counted(tmp_path: Path, missing: object) -> None:
    flip = _flip({"ACC1": tmp_path})
    fetcher = StudyFetcher(flip, "project", ResourceType.NIFTI)

    assert fetcher.fetch(missing) is None  # type: ignore[arg-type]
    assert fetcher.fetch("ACC1") == tmp_path

    assert fetcher.rows_without_accession == 1
    assert fetcher.fetched == 1
    assert fetcher.skipped == []
    fetcher.check()  # the row is no study, so it does not count against the floor
    flip.get_by_accession_number.assert_called_once()


def test_too_few_studies_stops_the_run_with_counts_and_no_ids(tmp_path: Path) -> None:
    outcomes: dict[str, object] = {f"ACC{i}": _http_error(404) for i in range(3)}
    outcomes["ACC3"] = tmp_path
    fetcher = StudyFetcher(_flip(outcomes), "project", ResourceType.NIFTI)
    for accession in outcomes:
        fetcher.fetch(accession)

    with pytest.raises(TooFewStudiesError) as excinfo:
        fetcher.check()

    message = str(excinfo.value)
    assert "1 of 4" in message
    assert "MIN_FETCHED_FRACTION" in message
    # Flower forwards a client's exception text to the hub: no accession id may be in it.
    assert "ACC0" not in message


def test_no_study_fetched_stops_the_run_even_with_a_zero_floor() -> None:
    fetcher = StudyFetcher(_flip({"ACC1": _http_error(404)}), "project", ResourceType.NIFTI, min_fetched_fraction=0)
    fetcher.fetch("ACC1")

    with pytest.raises(TooFewStudiesError, match="0 of 1"):
        fetcher.check()


def test_the_floor_is_configurable(tmp_path: Path) -> None:
    outcomes: dict[str, object] = {"ACC1": tmp_path, "ACC2": _http_error(404)}
    strict = StudyFetcher(_flip(outcomes), "project", ResourceType.NIFTI, min_fetched_fraction=0.9)
    lenient = StudyFetcher(_flip(outcomes), "project", ResourceType.NIFTI, min_fetched_fraction=None)
    for fetcher in (strict, lenient):
        fetcher.fetch("ACC1")
        fetcher.fetch("ACC2")

    with pytest.raises(TooFewStudiesError):
        strict.check()
    lenient.check()  # None keeps the default, and 1 of 2 meets it
    assert lenient.min_fetched_fraction == DEFAULT_MIN_FETCHED_FRACTION


def test_an_empty_cohort_is_left_to_the_caller() -> None:
    StudyFetcher(_flip({}), "project", ResourceType.NIFTI).check()


@pytest.mark.parametrize("fraction", [-0.1, 1.5])
def test_a_floor_outside_zero_to_one_is_refused(fraction: float) -> None:
    with pytest.raises(ValueError, match="min_fetched_fraction"):
        StudyFetcher(_flip({}), "project", ResourceType.NIFTI, min_fetched_fraction=fraction)


@pytest.mark.parametrize(
    "error",
    [
        _http_error(500),
        _http_error(503),
        _http_error(400),
        requests.HTTPError("no response attached"),
        requests.ConnectionError("imaging-api down"),
        requests.Timeout("slow"),
        TypeError("a bug in the caller"),
        OSError("disk full"),
    ],
    ids=["500", "503", "400", "no-response", "connection", "timeout", "type-error", "os-error"],
)
def test_errors_that_are_not_about_one_study_are_raised(error: Exception) -> None:
    fetcher = StudyFetcher(_flip({"ACC1": error}), "project", ResourceType.NIFTI)

    with pytest.raises(type(error)):
        fetcher.fetch("ACC1")
    assert fetcher.skipped == []
