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

"""The Synthea EHR dataframe build: ``derive_features`` must agree with the tutorial's ``query.sql``.

The tutorial trains on two cohorts that are meant to be the same thing in two languages: on the
platform, ``query.sql`` runs against each trust's OMOP; on the simulator, ``derive_features`` runs
the same rules in pandas over the raw Synthea tables. Nothing structural pins them to each other (a
byte-comparison cannot span SQL and pandas), and the tutorial-app tests start from an already-derived
frame, so a drift here would let ``make run-tutorial`` train on a different cohort than a deployed
run with every test green. This module is that pin: it runs the actual ``query.sql`` on SQLite over
the same tiny tables and diffs the two outputs row for row. The query uses nothing Postgres-only —
schema-qualified names (attached here as ``omop``), ``MAX(CASE …)``, ``COUNT(DISTINCT …)``, ISO text
dates — so SQLite is a faithful stand-in and no service is needed.

The fixture persons are chosen to exercise each rule the docstring of ``derive_features`` states:
the four at-risk conditions (adult, alive, undiagnosed at the index date, seen in the look-back
window), both window boundaries, each risk-factor flag and where it is read from, the two counts,
the last-measurement rule and the label.
"""

from __future__ import annotations

import hashlib
import importlib.util
import sqlite3
import sys
from pathlib import Path
from types import ModuleType

import pandas as pd
import pytest

FL_TUTORIALS_DIR = Path(__file__).resolve().parents[3]
SCRIPT_PATH = FL_TUTORIALS_DIR / "datasets" / "synthea" / "build_synthea_dataframe.py"
# Both backends' copies are byte-identical (scripts/check_tutorial_sync.sh pins the Flower copy to
# the FLARE one); test the reference and the copy both, so either drifting from pandas is caught.
QUERY_FILES = {
    "nvflare": FL_TUTORIALS_DIR / "nvflare" / "tabular_classification" / "ehr_risk_prediction" / "query.sql",
    "flower": FL_TUTORIALS_DIR / "flower" / "tabular_classification" / "ehr_risk_prediction" / "query.sql",
}


@pytest.fixture(scope="module")
def build() -> ModuleType:
    spec = importlib.util.spec_from_file_location("build_synthea_dataframe", SCRIPT_PATH)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------------------------------------
# Fixture persons. Index date 2016-01-01, look-back from 2011-01-01, follow-up to 2026-01-01.
#   1  diagnosed in follow-up (label 1); prediabetes from before the look-back still flags;
#      obesity recorded as an observation; the last of two look-back HbA1c readings is kept
#   2  never diagnosed; the older hypertension code; two BMI readings on one day (the larger wins);
#      a blood-pressure row with no value is skipped
#   3  seen only before the look-back window -> not under observation, excluded
#   4  diagnosed before the index date -> not at risk, excluded
#   5  aged 16 at the index date -> excluded
#   6  died before the index date -> excluded
#   8  no condition recorded before the index date -> excluded
#   7  diagnosed after follow-up ends (label 0); obesity recorded as a condition; a visit on the
#      first day of the look-back counts, one on the index date does not; dies in follow-up, stays
# ---------------------------------------------------------------------------------------------
T2DM = "44054006"
PREDIABETES = "15777000"
OBESITY = "162864005"
SEVERE_OBESITY = "408512008"
HYPERTENSION_2019_EXPORT = "38341003"
HYPERLIPIDEMIA = "55822004"
UNRELATED = "195967001"  # asthma: recorded, but not one of the flagged risk factors
BMI, HBA1C, SYSTOLIC_BP = "39156-5", "4548-4", "8480-6"


@pytest.fixture
def tables() -> dict[str, pd.DataFrame]:
    person = pd.DataFrame(
        {
            "person_id": [1, 2, 3, 4, 5, 6, 7, 8],
            "gender_concept_id": [8532, 8507, 8532, 8507, 8532, 8507, 8532, 8507],
            "year_of_birth": [1960, 1985, 1990, 1970, 2000, 1950, 1970, 1980],
            "location_id": [10, 20, 10, 10, 10, 10, 10, 10],
        }
    )
    location = pd.DataFrame({"location_id": [10, 20], "county": ["Big County", "Small County"]})
    condition = pd.DataFrame(
        [
            (1, PREDIABETES, "2010-05-01"),  # before the look-back: flags, but is not counted
            (1, UNRELATED, "2012-01-01"),
            (1, UNRELATED, "2013-01-01"),  # same code twice: the distinct count must not double count
            (1, T2DM, "2018-06-30"),
            (2, HYPERTENSION_2019_EXPORT, "2014-03-03"),
            (2, HYPERLIPIDEMIA, "2015-04-04"),
            (4, T2DM, "2012-01-01"),
            (5, PREDIABETES, "2014-01-01"),
            (6, HYPERLIPIDEMIA, "2013-01-01"),
            (7, SEVERE_OBESITY, "2009-02-02"),
            (7, UNRELATED, "2016-01-01"),  # on the index date: strictly-before excludes it
            (7, T2DM, "2026-03-01"),  # after follow-up ends
            (8, UNRELATED, "2017-01-01"),  # no condition before the index date: not in the cohort
        ],
        columns=["person_id", "condition_source_value", "condition_start_date"],
    )
    visit = pd.DataFrame(
        [
            (1, "2011-06-01"),
            (1, "2015-12-31"),
            (1, "2017-01-01"),  # after the index date: not counted
            (2, "2012-01-01"),
            (2, "2013-01-01"),
            (2, "2014-01-01"),
            (3, "2010-12-31"),  # the day before the look-back opens
            (4, "2014-01-01"),
            (5, "2014-01-01"),
            (6, "2013-01-01"),
            (7, "2011-01-01"),  # first day of the look-back: counted
            (7, "2016-01-01"),  # the index date itself: not counted
            (8, "2013-01-01"),
        ],
        columns=["person_id", "visit_start_date"],
    )
    observation = pd.DataFrame(
        [
            (1, OBESITY, "2013-07-07"),
            (2, OBESITY, "2016-02-02"),  # recorded after the index date: no flag
        ],
        columns=["person_id", "observation_source_value", "observation_date"],
    )
    measurement = pd.DataFrame(
        [
            (1, HBA1C, "2013-01-01", 5.9),
            (1, HBA1C, "2015-01-01", 6.2),  # the last look-back reading
            (1, HBA1C, "2017-01-01", 7.0),  # after the index date
            (2, BMI, "2014-05-05", 27.0),
            (2, BMI, "2014-05-05", 28.5),
            (2, SYSTOLIC_BP, "2012-02-02", 130.0),
            (2, SYSTOLIC_BP, "2015-02-02", None),  # a later row with no value does not hide the reading
            (7, BMI, "2010-01-01", 41.0),  # before the look-back
        ],
        columns=["person_id", "measurement_source_value", "measurement_date", "value_as_number"],
    )
    death = pd.DataFrame([(6, "2015-06-06"), (7, "2020-01-01")], columns=["person_id", "death_date"])
    return {
        "person": person,
        "location": location,
        "condition_occurrence": condition,
        "visit_occurrence": visit,
        "observation": observation,
        "measurement": measurement,
        "death": death,
    }


NA = float("nan")
EXPECTED = pd.DataFrame(
    [
        # person_id, age, is_female, prediab, htn, lipid, obesity, n_cond, n_visits, bmi, hba1c, sbp, label
        (1, 56, 1, 1, 0, 0, 1, 1, 2, NA, 6.2, NA, 1),
        (2, 31, 0, 0, 1, 1, 0, 2, 3, 28.5, NA, 130.0, 0),
        (7, 46, 1, 0, 0, 0, 1, 0, 1, NA, NA, NA, 0),
    ],
    columns=[
        "person_id",
        "age",
        "is_female",
        "has_prediabetes",
        "has_hypertension",
        "has_hyperlipidemia",
        "has_obesity",
        "n_conditions_lookback",
        "n_visits_lookback",
        "bmi",
        "hba1c",
        "systolic_bp",
        "label_t2dm",
    ],
)


def _normalised(frame: pd.DataFrame) -> pd.DataFrame:
    """Same rows in a comparable shape: ordered by person_id, every column as float64 (a missing
    measurement is NaN on both sides)."""
    out = frame.sort_values("person_id").reset_index(drop=True)
    return out.astype("float64")


def _run_query_on_sqlite(query_file: Path, tables: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """Run the tutorial's query.sql, unmodified, over the fixture tables in an in-memory SQLite."""
    conn = sqlite3.connect(":memory:")
    conn.execute("ATTACH DATABASE ':memory:' AS omop")
    for name, frame in tables.items():
        # pandas' plain-sqlite3 writer ignores schema=, so stage in main and move under omop.
        frame.to_sql(name, conn, index=False)
        conn.execute(f"CREATE TABLE omop.{name} AS SELECT * FROM main.{name}")
        conn.execute(f"DROP TABLE main.{name}")
    try:
        return pd.read_sql_query(query_file.read_text(encoding="utf-8"), conn)
    finally:
        conn.close()


def test_derive_features_matches_the_stated_rules(build: ModuleType, tables: dict[str, pd.DataFrame]):
    """Each rule, asserted directly so a failure names the rule rather than just 'differs from SQL'."""
    frame = build.derive_features(tables)

    assert list(frame.columns) == list(EXPECTED.columns)
    assert set(frame["person_id"]) == {1, 2, 7}, "only persons at risk on the index date belong to the cohort"
    pd.testing.assert_frame_equal(_normalised(frame), _normalised(EXPECTED))


@pytest.mark.parametrize("backend", sorted(QUERY_FILES))
def test_derive_features_matches_query_sql_row_for_row(
    build: ModuleType, tables: dict[str, pd.DataFrame], backend: str
):
    """The pandas cohort and the SQL cohort are the same cohort — the guarantee the tutorial rests on."""
    from_sql = _run_query_on_sqlite(QUERY_FILES[backend], tables)
    from_pandas = build.derive_features(tables)

    assert list(from_sql.columns) == list(from_pandas.columns), "column order/names drifted between the two"
    pd.testing.assert_frame_equal(_normalised(from_sql), _normalised(from_pandas))


def test_the_sql_side_is_the_expected_cohort_too(tables: dict[str, pd.DataFrame]):
    """Guards the guard: if both sides drifted the same way the parity test would still pass."""
    from_sql = _run_query_on_sqlite(QUERY_FILES["nvflare"], tables)
    pd.testing.assert_frame_equal(_normalised(from_sql), _normalised(EXPECTED))


def test_write_outputs_splits_sites_by_person_id_modulo(
    build: ModuleType, tables: dict[str, pd.DataFrame], tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    """site<k> holds person_id % num_sites == k-1 — the convention the trust loader also uses."""
    frame = build.derive_features(tables)
    build.write_outputs(frame, build.site_table(frame, tables, 2), tmp_path)

    everyone = pd.read_csv(tmp_path / "dataframe.csv")
    site1 = pd.read_csv(tmp_path / "site1" / "dataframe.csv")
    site2 = pd.read_csv(tmp_path / "site2" / "dataframe.csv")
    assert sorted(everyone["person_id"]) == [1, 2, 7]
    assert sorted(site1["person_id"]) == [2]
    assert sorted(site2["person_id"]) == [1, 7]
    assert list(site1.columns) == list(everyone.columns) == list(EXPECTED.columns)
    # Too few positives per site to train on: the build says so rather than leaving it to the AUROC.
    assert "positives" in capsys.readouterr().err


def test_site_table_gives_every_split_for_every_person(build: ModuleType, tables: dict[str, pd.DataFrame]):
    """One row per cohort person, one column per --split-by choice, each a 0-based site index."""
    frame = build.derive_features(tables)
    sites = build.site_table(frame, tables, 2).set_index("person_id")

    assert sorted(sites.index) == [1, 2, 7]
    assert list(sites.columns) == [build.SPLIT_COLUMNS[split] for split in build.SPLITS]
    assert sites["person_id_modulo"].to_dict() == {1: 1, 2: 0, 7: 1}
    # Persons 1 and 7 live in the larger county, which is dealt first; person 2 in the smaller one.
    assert sites["region"].to_dict() == {1: 0, 2: 1, 7: 0}
    # Aged 31 and 46 in the younger band, 56 in the older.
    assert sites["age"].to_dict() == {1: 1, 2: 0, 7: 0}


def test_size_and_outcome_splits_on_a_larger_cohort(build: ModuleType):
    """size: nine persons in ten at the first of two sites. outcome: the diagnosed dealt 2 : 1."""
    frame = pd.DataFrame({"person_id": range(600), "age": 40, "label_t2dm": [1] * 300 + [0] * 300})
    tables = {
        "person": pd.DataFrame({"person_id": range(600), "location_id": 1}),
        "location": pd.DataFrame({"location_id": [1], "county": ["Only County"]}),
    }
    sites = build.site_table(frame, tables, 2)

    assert sites["size"].value_counts().to_dict() == {0: 540, 1: 60}
    diagnosed = sites.loc[frame["label_t2dm"] == 1, "outcome"].value_counts().to_dict()
    undiagnosed = sites.loc[frame["label_t2dm"] == 0, "outcome"].value_counts().to_dict()
    assert diagnosed == {0: 200, 1: 100}
    assert undiagnosed == {0: 150, 1: 150}
    assert set(sites["region"]) == {0}, "one county cannot be cut in two"


def test_write_outputs_writes_the_chosen_split(build: ModuleType, tables: dict[str, pd.DataFrame], tmp_path: Path):
    """--split-by picks which column of sites.csv becomes site<k>/."""
    frame = build.derive_features(tables)
    build.write_outputs(frame, build.site_table(frame, tables, 2), tmp_path, split_by="age")

    assert sorted(pd.read_csv(tmp_path / "site1" / "dataframe.csv")["person_id"]) == [2, 7]
    assert sorted(pd.read_csv(tmp_path / "site2" / "dataframe.csv")["person_id"]) == [1]
    assert list(pd.read_csv(tmp_path / "sites.csv").columns) == ["person_id", *build.SPLIT_COLUMNS.values()]


def _cache(tables: dict[str, pd.DataFrame], cache_dir: Path) -> None:
    cache_dir.mkdir()
    for name, frame in tables.items():
        frame.to_csv(cache_dir / f"{name}.csv", index=False)


def test_fetch_tables_refuses_a_cached_table_the_manifest_does_not_pin(
    build: ModuleType, tables: dict[str, pd.DataFrame], tmp_path: Path
):
    """A cache left by an older data version holds another cohort; it must not be read as this one."""
    cache_dir = tmp_path / "raw"
    _cache(tables, cache_dir)
    pinned = {
        f"{build.PATH_IN_DATASET}/{name}.csv": hashlib.sha256((cache_dir / f"{name}.csv").read_bytes()).hexdigest()
        for name in build.TABLES
    }

    assert set(build.fetch_tables("unused", cache_dir, pinned)) == set(build.TABLES)

    pinned[f"{build.PATH_IN_DATASET}/person.csv"] = "0" * 64
    with pytest.raises(SystemExit, match=r"person\.csv is not the file data version"):
        build.fetch_tables("unused", cache_dir, pinned)


def test_the_manifest_pins_every_table_at_the_default_source(build: ModuleType):
    """The default download is checked: the checkout's manifest carries a sha256 for each table."""
    pinned = build.pinned_sha256(build.DEFAULT_BASE_URL)
    assert {f"{build.PATH_IN_DATASET}/{name}.csv" for name in build.TABLES} <= set(pinned)
    assert build.pinned_sha256("file:///elsewhere") == {}
