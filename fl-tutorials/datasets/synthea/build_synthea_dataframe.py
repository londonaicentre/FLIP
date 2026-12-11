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

"""Build the EHR risk-prediction tutorial dataframe from the public Synthea-in-OMOP dataset.

Downloads three OMOP CDM tables of the fully synthetic 1k-person Synthea dataset from the
AWS Open Data Registry (https://registry.opendata.aws/synthea-omop/ — anonymous HTTPS, no
credentials, ~5 MB total) and derives the training CSVs the tutorial's ``.env.app`` points at:

    <output-dir>/dataframe.csv           # every person (the DEV_DATAFRAME fallback)
    <output-dir>/site1/dataframe.csv     # person_id % num_sites == 0
    <output-dir>/site2/dataframe.csv     # person_id % num_sites == 1

The feature/label logic deliberately mirrors the tutorial's ``query.sql`` (the OMOP SQL a
deployed run sends to each trust): binary pre-diagnosis condition-history flags + visit and
condition counts + demographics, labelled with first type-2-diabetes diagnosis. Sites are
split by ``person_id`` modulo — the same convention ``omop_db_tools.dataset`` uses for the
mock trusts. Change either file's feature logic and change the other to match.

Note the 1k Synthea-OMOP export carries no numeric measurement values (``value_as_number``
is empty throughout), which is why the features are condition-history flags rather than
labs/vitals.

Run via the Makefile (``make -C fl-tutorials download-synthea-data``), which invokes:
    uv run --project synthea python synthea/build_synthea_dataframe.py --output-dir ../data/synthea

``derive_features`` is pinned to ``query.sql`` by ``fl-tutorials/tests/datasets/synthea/``, which runs
the query itself on SQLite over the same tiny tables and diffs the two row for row.
"""

from __future__ import annotations

import argparse
import shutil
import sys
import urllib.request
from pathlib import Path

import pandas as pd

# The 1k-person split of the Synthea-in-OMOP dataset on the AWS Open Data Registry.
DEFAULT_BASE_URL = "https://synthea-omop.s3.amazonaws.com/synthea1k"
TABLES = ("person", "condition_occurrence", "visit_occurrence", "observation", "measurement", "death")

REQUIRED_COLUMNS = {
    "person": ["person_id", "gender_concept_id", "year_of_birth"],
    "condition_occurrence": ["person_id", "condition_source_value", "condition_start_date"],
    "visit_occurrence": ["person_id", "visit_start_date"],
    "observation": ["person_id", "observation_source_value", "observation_date"],
    "measurement": ["person_id", "measurement_source_value", "measurement_date", "value_as_number"],
    "death": ["person_id", "death_date"],
}
SOURCE_VALUE_COLUMNS = {
    "condition_source_value": str,
    "observation_source_value": str,
    "measurement_source_value": str,
}

# The landmark design, as ISO dates. Keep in lockstep with query.sql, which carries the same literals.
INDEX_DATE = "2016-01-01"
LOOKBACK_START = "2011-01-01"
FOLLOWUP_END = "2026-01-01"
INDEX_YEAR = 2016
MIN_AGE = 18

# SNOMED / LOINC codes as Synthea emits them in *_source_value. Keep in lockstep with query.sql.
T2DM_CODE = "44054006"
CONDITION_FLAGS = {
    "has_prediabetes": ("15777000",),
    "has_hypertension": ("59621000", "38341003"),  # Synthea v3 / the 2019 AWS export
    "has_hyperlipidemia": ("55822004",),
    # BMI 30+ and BMI 40+. SNOMED findings: a vocabulary-mapped conversion routes them to
    # observation, an unmapped one leaves them in condition_occurrence. Both are read.
    "has_obesity": ("162864005", "408512008"),
}
OBESITY_FLAG = "has_obesity"
MEASUREMENTS = {"bmi": "39156-5", "hba1c": "4548-4", "systolic_bp": "8480-6"}
FEMALE_GENDER_CONCEPT_ID = 8532

FEATURE_COLUMNS = [
    "age",
    "is_female",
    *CONDITION_FLAGS,
    "n_conditions_lookback",
    "n_visits_lookback",
    *MEASUREMENTS,
]

# Below this many positives per site the AUROC on a 20% validation split becomes mostly
# noise; the tutorial README documents switching the label (e.g. to another SNOMED code)
# as the fix.
MIN_POSITIVES_PER_SITE = 30


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output-dir", type=Path, required=True, help="Where dataframe.csv + site splits land")
    parser.add_argument(
        "--cache-dir",
        type=Path,
        default=None,
        help="Where the raw OMOP CSVs are cached (default: <output-dir>/.synthea-raw)",
    )
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL, help="Base URL of the Synthea-OMOP CSV tables")
    parser.add_argument("--num-sites", type=int, default=2, help="Number of site splits to write")
    parser.add_argument(
        "--split-by",
        choices=("person_id", "age"),
        default="person_id",
        help="How sites are cut: person_id modulo (like-for-like sites, the trust loader's convention) "
        "or age bands of equal size (sites whose populations differ)",
    )
    return parser.parse_args()


def fetch_tables(base_url: str, cache_dir: Path) -> dict[str, pd.DataFrame]:
    """Download (or reuse cached) raw OMOP tables and validate their schema."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    tables: dict[str, pd.DataFrame] = {}
    for table in TABLES:
        path = cache_dir / f"{table}.csv"
        if not path.exists():
            url = f"{base_url}/{table}.csv"
            print(f"⬇️  {url}")
            try:
                with urllib.request.urlopen(url, timeout=120) as response, open(path, "wb") as fh:
                    shutil.copyfileobj(response, fh)
            except Exception as err:
                path.unlink(missing_ok=True)
                raise SystemExit(
                    f"❌ Could not download {url}: {err}\n"
                    "   The AWS Open Data Synthea-OMOP layout may have changed — see "
                    "https://registry.opendata.aws/synthea-omop/"
                ) from err
        columns = REQUIRED_COLUMNS[table]
        present = pd.read_csv(path, nrows=0).columns
        missing = [column for column in columns if column not in present]
        if missing:
            raise SystemExit(f"❌ {path} is missing expected column(s) {missing} — upstream schema drift?")
        frame = pd.read_csv(path, usecols=columns, dtype=SOURCE_VALUE_COLUMNS, low_memory=False)
        tables[table] = frame
    return tables


def derive_features(tables: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """One row per person at risk on the index date: demographics, history features and the label.

    Mirrors query.sql. At risk: adults at the index date, alive, never diagnosed before it, with a
    visit in the look-back window. The flags read the whole history before the index date; the two
    counts and the last measurements read the look-back window; the label is a first diagnosis
    before the end of follow-up.
    """
    person = tables["person"]
    conditions = tables["condition_occurrence"]
    visits = tables["visit_occurrence"]
    observations = tables["observation"]
    measurements = tables["measurement"]
    death = tables["death"]
    # ISO date strings order the same as the dates they spell, which is also how query.sql compares.
    condition_date = conditions["condition_start_date"].astype(str).str[:10]
    visit_date = visits["visit_start_date"].astype(str).str[:10]

    first_dx = (
        condition_date[conditions["condition_source_value"] == T2DM_CODE]
        .groupby(conditions["person_id"])
        .min()
        .rename("dx_date")
    )

    frame = person[["person_id", "gender_concept_id", "year_of_birth"]].merge(first_dx, on="person_id", how="left")
    frame["age"] = INDEX_YEAR - frame["year_of_birth"]
    frame["is_female"] = (frame["gender_concept_id"] == FEMALE_GENDER_CONCEPT_ID).astype(int)
    frame["label_t2dm"] = (frame["dx_date"] < FOLLOWUP_END).astype(int)

    before_index = conditions[condition_date < INDEX_DATE]
    for feature, codes in CONDITION_FLAGS.items():
        flagged = set(before_index.loc[before_index["condition_source_value"].isin(codes), "person_id"])
        if feature == OBESITY_FLAG:
            found = observations["observation_source_value"].isin(codes) & (
                observations["observation_date"].astype(str).str[:10] < INDEX_DATE
            )
            flagged |= set(observations.loc[found, "person_id"])
        frame[feature] = frame["person_id"].isin(flagged).astype(int)

    in_lookback = before_index[condition_date[before_index.index] >= LOOKBACK_START]
    frame["n_conditions_lookback"] = (
        frame["person_id"]
        .map(in_lookback.groupby("person_id")["condition_source_value"].nunique())
        .fillna(0)
        .astype(int)
    )
    lookback_visits = visits[(visit_date >= LOOKBACK_START) & (visit_date < INDEX_DATE)]
    frame["n_visits_lookback"] = frame["person_id"].map(lookback_visits.groupby("person_id").size())

    measured = measurements.assign(measurement_date=measurements["measurement_date"].astype(str).str[:10])
    measured = measured[
        measured["measurement_source_value"].isin(MEASUREMENTS.values())
        & (measured["measurement_date"] >= LOOKBACK_START)
        & (measured["measurement_date"] < INDEX_DATE)
        & measured["value_as_number"].notna()
    ]
    # The last reading in the look-back window; the largest value when one day holds several.
    last_date = measured.groupby(["person_id", "measurement_source_value"])["measurement_date"].transform("max")
    last = measured[measured["measurement_date"] == last_date]
    for feature, code in MEASUREMENTS.items():
        values = last[last["measurement_source_value"] == code].groupby("person_id")["value_as_number"].max()
        frame[feature] = frame["person_id"].map(values)

    dead_before_index = set(death.loc[death["death_date"].astype(str).str[:10] < INDEX_DATE, "person_id"])
    at_risk = (
        (frame["age"] >= MIN_AGE)
        & (frame["dx_date"].isna() | (frame["dx_date"] >= INDEX_DATE))
        & frame["n_visits_lookback"].notna()
        & ~frame["person_id"].isin(dead_before_index)
    )
    frame = frame[at_risk].sort_values("person_id")
    frame["n_visits_lookback"] = frame["n_visits_lookback"].astype(int)
    return frame[["person_id", *FEATURE_COLUMNS, "label_t2dm"]]


def site_of(frame: pd.DataFrame, num_sites: int, split_by: str) -> pd.Series:
    """The 0-based site index of each row."""
    if split_by == "age":
        # Equal-sized age bands, youngest first; ties broken by person_id so the cut is reproducible.
        rank = frame.sort_values(["age", "person_id"]).index
        return pd.Series(range(len(frame)), index=rank).reindex(frame.index) * num_sites // len(frame)
    return frame["person_id"] % num_sites


def write_outputs(frame: pd.DataFrame, output_dir: Path, num_sites: int, split_by: str = "person_id") -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    frame.to_csv(output_dir / "dataframe.csv", index=False)
    print(f"✅ {output_dir / 'dataframe.csv'}: {len(frame)} persons, {frame['label_t2dm'].sum()} positive")

    site_index = site_of(frame, num_sites, split_by)
    for site in range(1, num_sites + 1):
        site_frame = frame[site_index == site - 1]
        site_dir = output_dir / f"site{site}"
        site_dir.mkdir(parents=True, exist_ok=True)
        site_frame.to_csv(site_dir / "dataframe.csv", index=False)
        positives = int(site_frame["label_t2dm"].sum())
        print(f"✅ {site_dir / 'dataframe.csv'}: {len(site_frame)} persons, {positives} positive")
        if positives < MIN_POSITIVES_PER_SITE:
            print(
                f"⚠️  site{site} has only {positives} positives (<{MIN_POSITIVES_PER_SITE}); validation "
                "AUROC will be noisy — consider a more prevalent label (see the tutorial README).",
                file=sys.stderr,
            )


def main() -> None:
    args = parse_args()
    cache_dir = args.cache_dir or (args.output_dir / ".synthea-raw")
    tables = fetch_tables(args.base_url, cache_dir)
    frame = derive_features(tables)
    write_outputs(frame, args.output_dir, args.num_sites, args.split_by)


if __name__ == "__main__":
    main()
