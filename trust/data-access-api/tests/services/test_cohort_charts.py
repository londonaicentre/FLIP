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

"""The cohort charts beyond age, sex and modality: body site, study year, studies per patient,
ethnicity and condition categories. The SQL itself is run against Postgres by the integration
suites; these pin what each query reads, binds and returns, and how ``get_statistics`` applies the
threshold to each."""

import re
from unittest.mock import patch

import pandas as pd
import pytest
import sqlglot

from data_access_api.routers.schema import CohortQueryInput
from data_access_api.services.cohort import (
    BODY_SITE_SERIES,
    CONDITION_CATEGORY_ROOT_SNOMED_CODE,
    CONDITION_SERIES,
    ETHNICITY_SERIES,
    NOT_RECORDED_LABEL,
    OTHER_LABEL,
    STUDIES_PER_PATIENT_SERIES,
    STUDY_YEAR_SERIES,
    TOP_CONDITION_CATEGORIES,
    drop_small_buckets,
    get_body_site_distribution,
    get_condition_distribution,
    get_ethnicity_distribution,
    get_statistics,
    get_studies_per_patient_distribution,
    get_study_year_distribution,
)
from data_access_api.services.query_cache import clear_cache


@pytest.fixture(autouse=True)
def _clear_query_cache():
    clear_cache()
    yield
    clear_cache()


IMAGING_CHARTS = [
    (get_body_site_distribution, BODY_SITE_SERIES, "body_site"),
    (get_study_year_distribution, STUDY_YEAR_SERIES, "study_year"),
    (get_studies_per_patient_distribution, STUDIES_PER_PATIENT_SERIES, "studies_band"),
]
PERSON_CHARTS = [
    (get_ethnicity_distribution, ETHNICITY_SERIES, "ethnicity"),
    (get_condition_distribution, CONDITION_SERIES, "condition_category"),
]
ALL_CHARTS = IMAGING_CHARTS + PERSON_CHARTS


def _cohort_for(compute) -> pd.DataFrame:
    """A cohort the chart has something to look up for: accession ids or person ids, with a duplicate."""
    if compute in {chart for chart, _, _ in IMAGING_CHARTS}:
        return pd.DataFrame({"accession_id": ["ACC2", "ACC1", "ACC2", None]})
    return pd.DataFrame({"person_id": [3, 1, 3]})


def _executed_sql(mock_read_sql) -> str:
    return str(mock_read_sql.call_args[0][0])


@pytest.mark.parametrize(("compute", "name", "value_column"), ALL_CHARTS)
@patch("data_access_api.services.cohort._read_frame")
def test_chart_shapes_the_query_result_as_a_named_series(mock_read_sql, compute, name, value_column):
    """Every label is a string, every count an int, in the query's order."""
    mock_read_sql.return_value = pd.DataFrame({value_column: [2024, "B"], "count": [12.0, 10]})

    result = compute(_cohort_for(compute))

    assert result == {"name": name, "results": [{"value": "2024", "count": 12}, {"value": "B", "count": 10}]}


@pytest.mark.parametrize(("compute", "name", "value_column"), ALL_CHARTS)
@patch("data_access_api.services.cohort._read_frame")
def test_chart_reads_no_source_value(mock_read_sql, compute, name, value_column):
    """Labels come from standard concepts only. A ``*_source_value`` is free text a site typed in."""
    mock_read_sql.return_value = pd.DataFrame({value_column: [], "count": []})

    compute(_cohort_for(compute))

    assert "source_value" not in _executed_sql(mock_read_sql)


@pytest.mark.parametrize(("compute", "name", "value_column"), IMAGING_CHARTS)
@patch("data_access_api.services.cohort._read_frame")
def test_imaging_chart_binds_the_distinct_accession_ids(mock_read_sql, compute, name, value_column):
    mock_read_sql.return_value = pd.DataFrame({value_column: [], "count": []})

    compute(_cohort_for(compute))

    assert "omop.image_occurrence" in _executed_sql(mock_read_sql)
    assert mock_read_sql.call_args.kwargs["params"]["accession_ids"] == ["ACC2", "ACC1"]


@pytest.mark.parametrize(("compute", "name", "value_column"), PERSON_CHARTS)
@patch("data_access_api.services.cohort._read_frame")
def test_person_chart_binds_the_distinct_person_ids(mock_read_sql, compute, name, value_column):
    mock_read_sql.return_value = pd.DataFrame({value_column: [], "count": []})

    compute(_cohort_for(compute))

    assert mock_read_sql.call_args.kwargs["params"]["person_ids"] == [3, 1]


@pytest.mark.parametrize(("compute", "name", "value_column"), IMAGING_CHARTS)
@patch("data_access_api.services.cohort._read_frame")
def test_imaging_chart_is_empty_without_accession_ids(mock_read_sql, compute, name, value_column):
    """A tabular cohort, or one whose accession ids are all null, has no studies: no query is run."""
    for df in (pd.DataFrame({"person_id": range(30)}), pd.DataFrame({"accession_id": [None, float("nan")]})):
        assert compute(df) == {"name": name, "results": []}
    mock_read_sql.assert_not_called()


@pytest.mark.parametrize(("compute", "name", "value_column"), PERSON_CHARTS)
@patch("data_access_api.services.cohort._read_frame")
def test_person_chart_is_empty_without_person_ids(mock_read_sql, compute, name, value_column):
    assert compute(pd.DataFrame({"accession_id": ["ACC1"]})) == {"name": name, "results": []}
    mock_read_sql.assert_not_called()


@pytest.mark.parametrize(("compute", "name", "value_column"), ALL_CHARTS)
@patch("data_access_api.services.cohort._read_frame")
def test_chart_reports_an_unexpected_result_shape_as_no_results(mock_read_sql, compute, name, value_column, caplog):
    mock_read_sql.return_value = pd.DataFrame({"unexpected": [1]})

    with caplog.at_level("ERROR"):
        result = compute(_cohort_for(compute))

    assert result == {"name": name, "results": []}
    assert "unexpected shape" in caplog.text


@pytest.mark.parametrize(("compute", "name", "value_column"), ALL_CHARTS)
@pytest.mark.parametrize("dialect", ["postgres", "snowflake"])
@patch("data_access_api.services.cohort._read_frame")
def test_chart_sql_parses_on_both_backends(mock_read_sql, compute, name, value_column, dialect):
    """This SQL is not transpiled, so it must be written in the subset both backends share."""
    mock_read_sql.return_value = pd.DataFrame({value_column: [], "count": []})

    compute(_cohort_for(compute))

    sql = re.sub(r":(accession_ids|person_ids)\b", "('x')", _executed_sql(mock_read_sql))
    sql = sql.replace(":root_code", "'x'").replace(":not_recorded", "'x'")
    sqlglot.parse_one(sql, read=dialect)


@patch("data_access_api.services.cohort._read_frame")
def test_body_site_counts_studies_and_labels_a_missing_site_not_recorded(mock_read_sql):
    mock_read_sql.return_value = pd.DataFrame({"body_site": [], "count": []})

    get_body_site_distribution(pd.DataFrame({"accession_id": ["ACC1"]}))

    sql = _executed_sql(mock_read_sql)
    assert "anatomic_site_concept_id" in sql
    # One study is one accession, however many series it has (FLIP#2582).
    assert "COUNT(DISTINCT accession_id)" in sql
    assert mock_read_sql.call_args.kwargs["params"]["not_recorded"] == NOT_RECORDED_LABEL
    # A trust missing its vocabulary still gets an answer, labelled with the raw id (FLIP#967).
    assert "LEFT JOIN omop.concept" in sql


@patch("data_access_api.services.cohort._read_frame")
def test_study_year_buckets_by_year_only(mock_read_sql):
    mock_read_sql.return_value = pd.DataFrame({"study_year": [2023, 2024], "count": [10, 20]})

    result = get_study_year_distribution(pd.DataFrame({"accession_id": ["ACC1"]}))

    sql = _executed_sql(mock_read_sql)
    assert "EXTRACT(YEAR FROM io.image_occurrence_date)" in sql
    assert "MONTH" not in sql.upper()
    assert [item["value"] for item in result["results"]] == ["2023", "2024"]


@patch("data_access_api.services.cohort._read_frame")
def test_study_year_labels_a_study_with_no_date_not_recorded(mock_read_sql):
    """The year is text by the time it leaves the SQL: a NULL year in an integer column would turn
    the whole column to floats in pandas, and the chart would read 2024.0 and nan."""
    mock_read_sql.return_value = pd.DataFrame(
        {"study_year": ["2023", "2024", NOT_RECORDED_LABEL], "count": [10, 20, 11]}
    )

    result = get_study_year_distribution(pd.DataFrame({"accession_id": ["ACC1"]}))

    sql = _executed_sql(mock_read_sql)
    assert "io.image_occurrence_date IS NULL THEN :not_recorded" in sql
    assert "AS VARCHAR" in sql
    assert mock_read_sql.call_args.kwargs["params"]["not_recorded"] == NOT_RECORDED_LABEL
    assert [item["value"] for item in result["results"]] == ["2023", "2024", NOT_RECORDED_LABEL]


@patch("data_access_api.services.cohort._read_frame")
def test_studies_per_patient_counts_patients_into_wide_bands(mock_read_sql):
    mock_read_sql.return_value = pd.DataFrame({"studies_band": [], "count": []})

    get_studies_per_patient_distribution(pd.DataFrame({"accession_id": ["ACC1"]}))

    sql = _executed_sql(mock_read_sql)
    assert "GROUP BY io.person_id" in sql
    for band in ("'1'", "'2-4'", "'5-9'", "'10+'"):
        assert band in sql


@patch("data_access_api.services.cohort._read_frame")
def test_ethnicity_reads_the_race_concept(mock_read_sql):
    """UK conversions map ethnic group to race_concept_id; ethnicity_concept_id is the US Hispanic flag."""
    mock_read_sql.return_value = pd.DataFrame({"ethnicity": [], "count": []})

    get_ethnicity_distribution(pd.DataFrame({"person_id": [1]}))

    sql = _executed_sql(mock_read_sql)
    assert "p.race_concept_id" in sql
    assert "ethnicity_concept_id" not in sql
    assert mock_read_sql.call_args.kwargs["params"]["not_recorded"] == NOT_RECORDED_LABEL


@patch("data_access_api.services.cohort._read_frame")
def test_condition_rolls_up_to_body_system_categories(mock_read_sql):
    """Conditions are counted per patient under the direct children of the SNOMED grouper, which
    is found by its SNOMED code (bound, not interpolated) rather than a vocabulary-release id."""
    mock_read_sql.return_value = pd.DataFrame({"condition_category": [], "count": []})

    get_condition_distribution(pd.DataFrame({"person_id": [1]}))

    sql = _executed_sql(mock_read_sql)
    assert "omop.concept_ancestor" in sql
    assert "min_levels_of_separation = 1" in sql
    assert "COUNT(DISTINCT co.person_id)" in sql
    assert mock_read_sql.call_args.kwargs["params"]["root_code"] == CONDITION_CATEGORY_ROOT_SNOMED_CODE
    assert CONDITION_CATEGORY_ROOT_SNOMED_CODE not in sql


# ---------------------------------------------------------------------------
# drop_small_buckets — for distributions whose buckets overlap
# ---------------------------------------------------------------------------


def test_drop_small_buckets_keeps_only_buckets_at_the_floor_largest_first():
    results = [{"value": "a", "count": 9}, {"value": "b", "count": 10}, {"value": "c", "count": 30}]

    assert drop_small_buckets(results, min_count=10) == [{"value": "c", "count": 30}, {"value": "b", "count": 10}]


def test_drop_small_buckets_never_adds_other():
    """Overlapping buckets summed would count nobody in particular, so nothing is folded."""
    results = [{"value": "a", "count": 9}, {"value": "b", "count": 9}, {"value": "c", "count": 20}]

    assert drop_small_buckets(results, min_count=10) == [{"value": "c", "count": 20}]


def test_drop_small_buckets_applies_the_limit_after_the_floor():
    results = [{"value": str(i), "count": 10 + i} for i in range(5)]

    assert [item["value"] for item in drop_small_buckets(results, min_count=10, limit=2)] == ["4", "3"]


# ---------------------------------------------------------------------------
# get_statistics — how each new chart is thresholded
# ---------------------------------------------------------------------------


def _query_input() -> CohortQueryInput:
    return CohortQueryInput(
        encrypted_project_id="my_project",
        query_id="1",
        query_name="charts",
        query="SELECT person_id, accession_id FROM omop.image_occurrence",
        trust_id="mock_trust",
    )


def _lookups(overrides: dict[str, pd.DataFrame]):
    """A ``_read_frame`` stand-in answering each fixed lookup by a marker in its SQL."""

    def answer(query, *args, **kwargs):
        sql = str(query)
        for marker, frame in overrides.items():
            if marker in sql:
                return frame
        if "subject_count" in sql:
            return pd.DataFrame({"subject_count": [30]})
        return pd.DataFrame({"value": [], "count": []})

    return answer


def _series(stats, name):
    return next(item["results"] for item in stats.data if item["name"] == name)


@patch("data_access_api.services.cohort._read_frame")
def test_get_statistics_folds_small_ethnic_groups_into_other_held_to_the_floor(mock_read_sql):
    mock_read_sql.side_effect = _lookups(
        {"race_concept_id": pd.DataFrame({"ethnicity": ["White", "Asian", "Black", "Mixed"], "count": [12, 6, 5, 7]})}
    )
    df = pd.DataFrame({"person_id": range(30), "accession_id": [f"A{i}" for i in range(30)]})

    stats = get_statistics(df, _query_input(), threshold=10)

    assert _series(stats, ETHNICITY_SERIES) == [{"value": "White", "count": 12}, {"value": OTHER_LABEL, "count": 18}]


@patch("data_access_api.services.cohort._read_frame")
def test_get_statistics_hides_a_small_ethnic_group_from_subtraction(mock_read_sql):
    """The sex chart counts all 20 patients, so ``White: 12`` alone would say 8 have another group.

    The small remainder takes the smallest shown group with it, so what the chart leaves out is a
    bucket of at least the floor, or nothing.
    """
    mock_read_sql.side_effect = _lookups(
        {
            "race_concept_id": pd.DataFrame({"ethnicity": ["White", "Black", "Asian"], "count": [25, 12, 8]}),
            "gender_concept_id": pd.DataFrame({"sex": ["M", "F"], "count": [23, 22]}),
        }
    )
    df = pd.DataFrame({"person_id": range(45)})

    stats = get_statistics(df, _query_input(), threshold=10)

    ethnicity = _series(stats, ETHNICITY_SERIES)
    assert ethnicity == [{"value": "White", "count": 25}, {"value": OTHER_LABEL, "count": 20}]
    assert sum(item["count"] for item in ethnicity) == sum(item["count"] for item in _series(stats, "Sex Distribution"))


@patch("data_access_api.services.cohort._read_frame")
def test_get_statistics_drops_small_condition_categories_and_keeps_the_top_ones(mock_read_sql):
    categories = [f"Disorder {i}" for i in range(TOP_CONDITION_CATEGORIES + 3)]
    counts = [10 + i for i in range(TOP_CONDITION_CATEGORIES + 3)]
    mock_read_sql.side_effect = _lookups(
        {"condition_occurrence": pd.DataFrame({"condition_category": [*categories, "Rare"], "count": [*counts, 9]})}
    )
    df = pd.DataFrame({"person_id": range(30)})

    stats = get_statistics(df, _query_input(), threshold=10)

    conditions = _series(stats, CONDITION_SERIES)
    assert len(conditions) == TOP_CONDITION_CATEGORIES
    assert conditions[0] == {"value": categories[-1], "count": counts[-1]}
    assert all(item["count"] >= 10 for item in conditions)
    assert OTHER_LABEL not in {item["value"] for item in conditions}


@patch("data_access_api.services.cohort._read_frame")
def test_get_statistics_folds_small_imaging_buckets_into_other(mock_read_sql):
    mock_read_sql.side_effect = _lookups(
        {
            "anatomic_site_concept_id": pd.DataFrame({"body_site": ["Chest", "Head", "Knee"], "count": [20, 6, 4]}),
            "studies_band": pd.DataFrame({"studies_band": ["1", "2-4", "10+"], "count": [25, 4, 1]}),
        }
    )
    df = pd.DataFrame({"accession_id": [f"A{i}" for i in range(30)]})

    stats = get_statistics(df, _query_input(), threshold=10)

    assert _series(stats, BODY_SITE_SERIES) == [{"value": "Chest", "count": 20}, {"value": OTHER_LABEL, "count": 10}]
    # 4 + 1 patients are below the floor even together, and "1: 25" alone would give them away
    # against the 30 imaged patients, so the 25 go into the grouped bucket with them.
    assert _series(stats, STUDIES_PER_PATIENT_SERIES) == [{"value": OTHER_LABEL, "count": 30}]


@pytest.mark.parametrize(
    ("failing", "df"),
    [
        ("get_ethnicity_distribution", pd.DataFrame({"person_id": range(30)})),
        ("get_condition_distribution", pd.DataFrame({"person_id": range(30)})),
        ("get_body_site_distribution", pd.DataFrame({"accession_id": [f"A{i}" for i in range(30)]})),
        ("get_study_year_distribution", pd.DataFrame({"accession_id": [f"A{i}" for i in range(30)]})),
        ("get_studies_per_patient_distribution", pd.DataFrame({"accession_id": [f"A{i}" for i in range(30)]})),
    ],
)
@patch("data_access_api.services.cohort._read_frame")
def test_get_statistics_reports_a_failed_chart_empty_without_its_message(mock_read_sql, failing, df, caplog):
    """A failed lookup empties that chart only, and the log names the class, never the message."""
    mock_read_sql.side_effect = _lookups({})

    with (
        patch(f"data_access_api.services.cohort.{failing}", side_effect=RuntimeError("row value QRYMARK")),
        caplog.at_level("ERROR"),
    ):
        stats = get_statistics(df, _query_input(), threshold=10)

    assert stats.suppressed is False
    assert stats.record_count == 30
    assert "RuntimeError" in caplog.text
    assert "QRYMARK" not in caplog.text
