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
#
"""Load the DICOM vocabulary (NEMA PS3, freely redistributable) into OMOP.

Adapted from https://github.com/paulnagy/DICOM2OMOP (Apache 2.0), specifically
dicom_standard_to_omop/load_dicom_to_omop.ipynb — see THIRD_PARTY_NOTICES.md.

The vocab bundle (see ``make fetch-vocab-dicom``) ships plain CSVs only; the
upstream notebook's pickled relationship frame is converted to CSV when the
bundle is published, so nothing here deserialises pickles.
"""

import argparse
import zipfile
from datetime import date, datetime
from pathlib import Path

import pandas as pd
from sqlalchemy import Engine, create_engine, text

from omop_db_tools.config import get_settings
from omop_db_tools.import_tables import validate_identifier

DEFAULT_VOCAB_DIR = Path("data/vocab_dicom_paulnagy_20260109")

REQUIRED_VOCAB_FILES = (
    "omop_table_staging_v5.csv",
    "cs_values_maps_to.csv",
    "cs_values_maps_to_value.csv",
    "part3_to_part16_relationship_via_CID.csv",
)


def safe_insert(table: str, df: pd.DataFrame, engine: Engine) -> None:
    """Insert rows with ON CONFLICT DO NOTHING, reporting inserted vs skipped.

    Duplicate-skipping relies on a primary key or unique constraint on the
    target table (true for CONCEPT, VOCABULARY and CONCEPT_CLASS in this
    schema). CONCEPT_RELATIONSHIP carries no unique constraint, so re-running
    against an already-loaded database duplicates relationship rows, which is
    why ``make load-dicom-vocab`` skips a database that already has it.

    Args:
        table (str): Target table name in the omop schema.
        df (pd.DataFrame): Rows to insert; column names must be plain SQL identifiers.
        engine (Engine): Target database engine.
    """
    table = validate_identifier(table)
    columns = [validate_identifier(column) for column in df.columns]
    cols = ", ".join(columns)
    placeholders = ", ".join([f":{column}" for column in columns])
    insert_sql = text(f"INSERT INTO omop.{table} ({cols}) VALUES ({placeholders}) ON CONFLICT DO NOTHING")
    inserted = 0
    with engine.begin() as conn:
        for _, row in df.iterrows():
            inserted += conn.execute(insert_sql, row.to_dict()).rowcount
    print(f"   omop.{table}: inserted={inserted} skipped={len(df) - inserted}")


def ensure_vocab_dir(vocab_dir: Path) -> None:
    """Ensure the DICOM vocabulary directory exists and is complete, extracting its sibling zip if needed.

    Raises:
        FileNotFoundError: When neither the directory nor its zip exists, or the
            directory (pre-existing or freshly extracted) is missing expected
            CSVs — e.g. after an interrupted extraction or a repacked bundle
            whose top-level directory name doesn't match.
    """
    if not (vocab_dir.exists() and any(vocab_dir.iterdir())):
        vocab_zip = Path(f"{vocab_dir}.zip")
        if not vocab_zip.is_file():
            raise FileNotFoundError(f"Neither {vocab_dir} nor {vocab_zip} exists — run `make fetch-vocab-dicom` first.")
        print(f"Extracting {vocab_zip} → {vocab_dir} ...")
        with zipfile.ZipFile(vocab_zip, "r") as zip_ref:
            # zipfile.extractall does not sanitise ../ members — refuse any
            # entry that would escape the extraction root (the zip is fetched,
            # not repo-controlled).
            for member in zip_ref.namelist():
                member_path = Path(member)
                if member_path.is_absolute() or ".." in member_path.parts:
                    raise ValueError(f"Unsafe member path in {vocab_zip}: {member!r}")
            zip_ref.extractall(vocab_dir.parent)
        print("Extraction complete!")
    else:
        print(f"Using existing directory: {vocab_dir}")
    missing = [name for name in REQUIRED_VOCAB_FILES if not (vocab_dir / name).is_file()]
    if missing:
        raise FileNotFoundError(
            f"{vocab_dir} is missing {missing} — delete the directory and its .zip, "
            "then re-run `make fetch-vocab-dicom`"
        )


# The scaffolding concept the loader inserts first (the DICOM vocabulary itself); its presence is
# the "already loaded" signal.
DICOM_VOCABULARY_CONCEPT_ID = 2128000000


def dicom_vocabulary_loaded(engine: Engine) -> bool:
    """Whether the DICOM vocabulary has been loaded into this database."""
    with engine.connect() as conn:
        row = conn.execute(
            text("SELECT 1 FROM omop.concept WHERE concept_id = :cid"), {"cid": DICOM_VOCABULARY_CONCEPT_ID}
        ).first()
    return row is not None


def vocabulary_metadata_frames() -> dict[str, pd.DataFrame]:
    """The DICOM scaffolding rows, keyed by target table.

    Pure data, no database: the Postgres loader below inserts them row by row, while the
    Snowflake seeder (``snowflake_seed.py``) writes them to CSV and COPYs them. Keeping one
    definition means the two paths cannot drift in what "the DICOM vocabulary" is.

    Returns:
        dict[str, pd.DataFrame]: Frames for CONCEPT, VOCABULARY and CONCEPT_CLASS.
    """
    return {
        "CONCEPT": _dicom_concept_scaffolding(),
        "VOCABULARY": _dicom_vocabulary_row(),
        "CONCEPT_CLASS": _dicom_concept_classes(),
    }


def concept_frame(vocab_dir: Path) -> pd.DataFrame:
    """The DICOM CONCEPT definitions from the staging CSV, dates and VARCHAR(1) fields fixed.

    Args:
        vocab_dir (Path): Directory holding the DICOM vocab CSVs.

    Returns:
        pd.DataFrame: Concept rows ready to load.
    """
    omop_table_staging = pd.read_csv(vocab_dir / "omop_table_staging_v5.csv")
    # errors="raise": a malformed date should name the offending value here, not
    # surface later as an opaque NOT NULL / adaptation failure inside the insert.
    omop_table_staging["valid_start_date"] = pd.to_datetime(
        omop_table_staging["valid_start_date"].astype(str), format="%Y%m%d", errors="raise"
    )
    omop_table_staging["valid_end_date"] = pd.to_datetime(
        omop_table_staging["valid_end_date"].astype(str), format="%Y%m%d", errors="raise"
    )
    # FIX: OMOP VARCHAR(1) fields should be NULL for DICOM
    omop_table_staging["standard_concept"] = None
    omop_table_staging["invalid_reason"] = None
    return omop_table_staging


def relationship_frame(vocab_dir: Path) -> pd.DataFrame:
    """The CONCEPT_RELATIONSHIP rows from the three relationship CSVs, concatenated.

    Args:
        vocab_dir (Path): Directory holding the DICOM vocab CSVs.

    Returns:
        pd.DataFrame: Relationship rows ready to load.
    """
    # 1. Attributes-CID-ValueSets
    concept_relationship_staging = pd.read_csv(vocab_dir / "part3_to_part16_relationship_via_CID.csv")
    # 2. Attributes-Code String values
    cs_values_maps_to_value = pd.read_csv(vocab_dir / "cs_values_maps_to_value.csv")
    # 3. DICOM Code String to OMOP Standard coding systems
    cs_values_maps_to = pd.read_csv(vocab_dir / "cs_values_maps_to.csv")
    return pd.concat(
        [
            _fix_relationship_dates(_drop_index_columns(concept_relationship_staging)),
            _fix_relationship_dates(cs_values_maps_to_value),
            _fix_relationship_dates(_drop_index_columns(cs_values_maps_to)),
        ],
        ignore_index=True,
    )


def load_vocabulary_metadata(engine: Engine) -> None:
    """Insert the DICOM VOCABULARY / CONCEPT_CLASS scaffolding concepts (2128000000-2)."""
    print("Ensuring DICOM vocabulary and concept class concepts exist (2128000000-2)...")
    df_vocab_concept = _dicom_concept_scaffolding()
    safe_insert("CONCEPT", df_vocab_concept, engine)

    print("Loading DICOM VOCABULARY...")
    safe_insert("VOCABULARY", _dicom_vocabulary_row(), engine)

    print("Loading DICOM CONCEPT_CLASS...")
    safe_insert("CONCEPT_CLASS", _dicom_concept_classes(), engine)


def _dicom_concept_scaffolding() -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "concept_id": DICOM_VOCABULARY_CONCEPT_ID,
                "concept_name": "Digital Imaging and Communications in Medicine (DICOM)",
                "domain_id": "Metadata",
                "vocabulary_id": "Vocabulary",
                "concept_class_id": "Vocabulary",
                "standard_concept": None,
                "concept_code": "DICOM",
                "valid_start_date": date(1970, 1, 1),
                "valid_end_date": date(2099, 12, 31),
                "invalid_reason": None,
            },
            {
                "concept_id": 2128000001,
                "concept_name": "DICOM Attributes",
                "domain_id": "Metadata",
                "vocabulary_id": "Concept Class",
                "concept_class_id": "Concept Class",
                "standard_concept": None,
                "concept_code": "DICOM",
                "valid_start_date": date(1970, 1, 1),
                "valid_end_date": date(2099, 12, 31),
                "invalid_reason": None,
            },
            {
                "concept_id": 2128000002,
                "concept_name": "DICOM Value Sets",
                "domain_id": "Metadata",
                "vocabulary_id": "Concept Class",
                "concept_class_id": "Concept Class",
                "standard_concept": None,
                "concept_code": "DICOM",
                "valid_start_date": date(1970, 1, 1),
                "valid_end_date": date(2099, 12, 31),
                "invalid_reason": None,
            },
        ]
    )


def _dicom_vocabulary_row() -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "vocabulary_id": "DICOM",
                "vocabulary_name": "Digital Imaging and Communications in Medicine (NEMA)",
                "vocabulary_reference": "https://www.dicomstandard.org/current",
                "vocabulary_version": "NEMA Standard PS3",
                "vocabulary_concept_id": DICOM_VOCABULARY_CONCEPT_ID,
            }
        ]
    )


def _dicom_concept_classes() -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "concept_class_id": "DICOM Attributes",
                "concept_class_name": "DICOM Attributes",
                "concept_class_concept_id": 2128000001,
            },
            {
                "concept_class_id": "DICOM Value Sets",
                "concept_class_name": "DICOM Value Sets",
                "concept_class_concept_id": 2128000002,
            },
        ]
    )


def load_concepts(engine: Engine, vocab_dir: Path) -> None:
    """Load the DICOM CONCEPT definitions from the staging CSV."""
    print("Loading DICOM CONCEPT definitions...")
    safe_insert("CONCEPT", concept_frame(vocab_dir), engine)


def _drop_index_columns(df: pd.DataFrame) -> pd.DataFrame:
    return df.loc[:, ~df.columns.str.contains("^Unnamed")]


def _fix_relationship_dates(df: pd.DataFrame) -> pd.DataFrame:
    df["valid_start_date"] = datetime.strptime("19930101", "%Y%m%d").date()
    df["valid_end_date"] = datetime.strptime("20991231", "%Y%m%d").date()
    return df


def load_relationships(engine: Engine, vocab_dir: Path) -> None:
    """Load CONCEPT_RELATIONSHIP rows from the three relationship CSVs."""
    print("Loading DICOM relationships...")
    safe_insert("CONCEPT_RELATIONSHIP", relationship_frame(vocab_dir), engine)


def main(argv: list[str] | None = None) -> None:
    """CLI entry point: load the full DICOM vocabulary into the OMOP database."""
    parser = argparse.ArgumentParser(description="Load the DICOM vocabulary tables into OMOP.")
    parser.add_argument(
        "--vocab-dir",
        type=Path,
        default=DEFAULT_VOCAB_DIR,
        help="Directory holding the DICOM vocab CSVs (a sibling <dir>.zip is auto-extracted).",
    )
    guard = parser.add_mutually_exclusive_group()
    guard.add_argument(
        "--skip-if-loaded",
        action="store_true",
        help="Do nothing when the DICOM vocabulary is already present (its scaffolding concept "
        f"{DICOM_VOCABULARY_CONCEPT_ID} exists) — the safe mode for a database that may have been seeded "
        "already, since concept_relationship has no unique key and a re-run would duplicate its rows.",
    )
    guard.add_argument("--force", action="store_true", help="Load even if the vocabulary is present.")
    args = parser.parse_args(argv)

    engine = create_engine(get_settings().OMOP_DATABASE_URL.get_secret_value(), echo=False)
    if args.skip_if_loaded and dicom_vocabulary_loaded(engine):
        print(f"⏭️  DICOM vocabulary already loaded (concept {DICOM_VOCABULARY_CONCEPT_ID} present) — skipping.")
        return

    print("🩻 Loading DICOM vocabulary tables...")
    ensure_vocab_dir(args.vocab_dir)

    load_vocabulary_metadata(engine)
    load_concepts(engine, args.vocab_dir)
    load_relationships(engine, args.vocab_dir)
    print("DICOM vocabulary load complete!")


if __name__ == "__main__":
    main()
