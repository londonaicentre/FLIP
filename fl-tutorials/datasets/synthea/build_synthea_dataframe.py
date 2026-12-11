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

"""Build the EHR risk-prediction tutorial dataframe from a Synthea cohort in OMOP CDM tables.

Downloads seven OMOP tables (person, location, condition_occurrence, visit_occurrence, observation,
measurement, death; about 120 MB) of a fully synthetic 29,028-person Synthea cohort from the
``londonaicentre/trust-data`` dataset on Hugging Face (anonymous HTTPS, at the data version in
``trust/.data_version``) and derives the training CSVs the tutorial's ``.env.app`` points at:

    <output-dir>/dataframe.csv           # every person at risk (the DEV_DATAFRAME fallback)
    <output-dir>/sites.csv               # every person's site under each --split-by choice
    <output-dir>/site1/dataframe.csv     # the first site under --split-by (default: person_id modulo)
    <output-dir>/site2/dataframe.csv     # the second

The feature/label logic deliberately mirrors the tutorial's ``query.sql`` (the OMOP SQL a
deployed run sends to each trust): a landmark cohort of adults at risk on the index date, history
flags, look-back counts and last measurements, labelled with a first type-2-diabetes diagnosis in
follow-up. Change either file's feature logic and change the other to match. The default site
split is ``person_id`` modulo, the convention ``omop_db_tools.dataset`` uses for the mock trusts;
``site_table`` describes the others.

Run via the Makefile (``make -C fl-tutorials download-synthea-data``), which invokes:
    uv run --project synthea python synthea/build_synthea_dataframe.py --output-dir ../data/synthea

``derive_features`` is pinned to ``query.sql`` by ``fl-tutorials/tests/datasets/synthea/``, which runs
the query itself on SQLite over the same tiny tables and diffs the two row for row.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
import urllib.request
from pathlib import Path

import pandas as pd

# The tutorial's Synthea extract on londonaicentre/trust-data, at the data version the repo pins.
TRUST_DIR = Path(__file__).resolve().parents[3] / "trust"
DATA_VERSION = (TRUST_DIR / ".data_version").read_text().strip()
PATH_IN_DATASET = "omop-csv/synthea_ehr_project"
DEFAULT_BASE_URL = f"https://huggingface.co/datasets/londonaicentre/trust-data/resolve/{DATA_VERSION}/{PATH_IN_DATASET}"
TABLES = ("person", "location", "condition_occurrence", "visit_occurrence", "observation", "measurement", "death")

REQUIRED_COLUMNS = {
    "person": ["person_id", "gender_concept_id", "year_of_birth", "location_id"],
    "location": ["location_id", "county"],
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

# The ways to cut the cohort into sites; `sites.csv` carries all of them, `--split-by` picks the one
# written to site<k>/. See site_table() for what each does.
SPLITS = ("person_id", "region", "size", "outcome", "age")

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
        choices=SPLITS,
        default="person_id",
        help="How sites are cut: person_id modulo (like-for-like sites, the trust loader's convention), "
        "region (the larger counties against the smaller), size (one large site, the rest small), "
        "outcome (sites with different diagnosis rates) or age (age bands of equal size)",
    )
    return parser.parse_args()


def pinned_sha256(base_url: str) -> dict[str, str]:
    """The sha256 the dataset manifest pins for each file, when ``base_url`` is the pinned dataset; else none."""
    manifest = json.loads((TRUST_DIR / ".data_manifest.json").read_text())
    if base_url != DEFAULT_BASE_URL or manifest["version"] != DATA_VERSION:
        print(f"⚠️  {base_url} is not the pinned dataset: its tables are not checked against the manifest")
        return {}
    return manifest["sha256"]


def fetch_tables(base_url: str, cache_dir: Path, expected: dict[str, str]) -> dict[str, pd.DataFrame]:
    """Download (or reuse cached) raw OMOP tables and validate their bytes (where pinned) and schema."""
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
                    "   Is that data version tagged on https://huggingface.co/datasets/londonaicentre/trust-data ?"
                ) from err
        pinned = expected.get(f"{PATH_IN_DATASET}/{table}.csv")
        if expected and hashlib.sha256(path.read_bytes()).hexdigest() != pinned:
            raise SystemExit(
                f"❌ {path} is not the file data version {DATA_VERSION} pins (a cache from an older version "
                f"holds another cohort).\n   Remove {cache_dir} and run again to download it afresh."
            )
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
    visit in the look-back window and a condition recorded before the index date. The flags read
    the whole history before the index date; the two counts and the last measurements read the
    look-back window; the label is a first diagnosis before the end of follow-up.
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
        & frame["person_id"].isin(before_index["person_id"])
        & ~frame["person_id"].isin(dead_before_index)
    )
    frame = frame[at_risk].sort_values("person_id")
    frame["n_visits_lookback"] = frame["n_visits_lookback"].astype(int)
    return frame[["person_id", *FEATURE_COLUMNS, "label_t2dm"]]


def _bands(frame: pd.DataFrame, order: list[str], num_sites: int) -> pd.Series:
    """Equal-sized bands along ``order`` (ties broken by person_id), as a 0-based site index."""
    rank = frame.sort_values([*order, "person_id"]).index
    return pd.Series(range(len(frame)), index=rank).reindex(frame.index) * num_sites // len(frame)


def site_table(frame: pd.DataFrame, tables: dict[str, pd.DataFrame], num_sites: int) -> pd.DataFrame:
    """The 0-based site of every person under each way of cutting the cohort (one column per split).

    ``person_id``  person_id modulo: like-for-like sites.
    ``region``     whole counties, the most populous first, dealt to sites in equal shares: sites that
                   differ the way real catchment areas do.
    ``size``       the first site holds 90% of the persons when there are two sites (each further
                   site takes a tenth): a small site beside a large one.
    ``outcome``    the diagnosed are dealt to sites in the ratio n : n-1 : ... : 1, the undiagnosed
                   evenly: sites whose diagnosis rates differ.
    ``age``        age bands of equal size, youngest first: a strong shift in one predictor.
    """
    if not 2 <= num_sites <= 10:
        raise SystemExit("❌ --num-sites must be between 2 and 10")
    person_id = frame["person_id"]
    sites = pd.DataFrame({"person_id": person_id, "person_id_modulo": person_id % num_sites})

    person = tables["person"].merge(tables["location"], on="location_id", how="left")
    county = person_id.map(person.set_index("person_id")["county"]).fillna("")
    county_size = county.map(county.value_counts())
    ahead = (
        frame.assign(county=county, county_size=county_size)
        .sort_values(["county_size", "county", "person_id"], ascending=[False, True, True])
        .groupby("county", sort=False)
        .ngroup()
    )
    # Persons in counties larger than this one, as a share of the cohort, picks the county's site.
    people_ahead = ahead.map(county_size.groupby(ahead).first().cumsum().shift(fill_value=0))
    sites["region"] = (people_ahead * num_sites // len(frame)).clip(upper=num_sites - 1).reindex(frame.index)

    sites["size"] = (person_id % 10 - (10 - num_sites)).clip(lower=0)

    shares = [share for site in range(num_sites) for share in [site] * (num_sites - site)]
    diagnosed = (person_id % len(shares)).map(dict(enumerate(shares)))
    sites["outcome"] = diagnosed.where(frame["label_t2dm"] == 1, person_id % num_sites)

    sites["age"] = _bands(frame, ["age"], num_sites)
    return sites.astype(int)


SPLIT_COLUMNS = {
    "person_id": "person_id_modulo",
    "region": "region",
    "size": "size",
    "outcome": "outcome",
    "age": "age",
}


def write_outputs(frame: pd.DataFrame, sites: pd.DataFrame, output_dir: Path, split_by: str = "person_id") -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    frame.to_csv(output_dir / "dataframe.csv", index=False)
    sites.to_csv(output_dir / "sites.csv", index=False)
    print(f"✅ {output_dir / 'dataframe.csv'}: {len(frame)} persons, {frame['label_t2dm'].sum()} positive")
    print(f"✅ {output_dir / 'sites.csv'}: every person's site under each of {', '.join(SPLITS)}")

    site_index = sites[SPLIT_COLUMNS[split_by]].to_numpy()
    for site in range(1, int(site_index.max()) + 2):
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
    tables = fetch_tables(args.base_url, cache_dir, pinned_sha256(args.base_url))
    frame = derive_features(tables)
    write_outputs(frame, site_table(frame, tables, args.num_sites), args.output_dir, args.split_by)


if __name__ == "__main__":
    main()
