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

"""The saved copy of an approved cohort: its rows, and which of its accessions are imaging studies (FLIP#2594).

Training reads a project's cohort once a job (NVFLARE) or twice a round (Flower), and an open project page
asks for its accessions every ten seconds. Served from OMOP, each of those is a query on the site's billed
warehouse when the OMOP is in Snowflake. So what one query returned is kept here and served again.

Two files join ``membership.json`` in the project's directory (``cohort_snapshot.py``), and go with it when
the record is deleted:

- ``rows.json``: the rows as ``/cohort/dataframe`` answers them. Patient data. Served until it is
  ``COHORT_REFRESH_DAYS`` old; the route then runs the query again. The file is deleted at that age, so the
  rows of a project nobody trains on, or that has been deleted, do not stay.
- ``imaging.json``: the approved accessions that are imaging studies. Identifiers, like the membership. It is
  written again with the rows, and looked up again on its own at the same age: imaging-api asks for it all the
  time, so a patient who has left OMOP leaves XNAT too in a project nobody trains on.

Neither is the approved cohort. Who may be served is ``membership.json`` alone, so a copy that is missing,
unreadable or could not be written costs a query and nothing else: reads answer None, and writes log rather
than raise. ``COHORT_REFRESH_DAYS=0`` keeps no copy.
"""

import asyncio
import os
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, TypeVar

from pydantic import TypeAdapter

from data_access_api.config import get_settings
from data_access_api.services.cohort_snapshot import record_dir, record_dirs
from data_access_api.utils.logger import logger

_ROWS_FILENAME = "rows.json"
_IMAGING_FILENAME = "imaging.json"
_EXPIRY_INTERVAL_SECONDS = 3600

# A file from another release of this layout fails to parse as these, and so reads as no copy.


@dataclass(frozen=True)
class SavedRows:
    """The cohort's rows, column by column, and the distinct subjects they cover."""

    columns: dict[str, list[Any]]
    subject_count: int
    saved_at: datetime


@dataclass(frozen=True)
class SavedImaging:
    """The approved accessions that are imaging studies, and the distinct subjects behind them."""

    accession_ids: list[str]
    subject_count: int
    saved_at: datetime


_Saved = TypeVar("_Saved", SavedRows, SavedImaging)


def _max_age() -> timedelta:
    return timedelta(days=get_settings().COHORT_REFRESH_DAYS)


def _expired(saved_at: datetime) -> bool:
    """Whether rows saved at ``saved_at`` are due again. A time in the future (a clock set back) is."""
    age = datetime.now(UTC) - saved_at
    return age >= _max_age() or age < timedelta(0)


def _read(path: Path, kind: type[_Saved]) -> _Saved | None:
    try:
        return TypeAdapter(kind).validate_json(path.read_bytes())
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        # ``ValueError`` covers pydantic's, whose text quotes the input: patient rows. The class alone.
        logger.error(f"Saved cohort file {path.name} of project {path.parent.name} is unreadable ({type(e).__name__})")
        return None


def _write(project_id: str, filename: str, saved: SavedRows | SavedImaging) -> None:
    """Replace one file of the project's record, atomically, readable by this service's user alone."""
    directory = record_dir(project_id)
    if directory is None or not _max_age():
        return
    work = directory / f".{filename}-{uuid.uuid4().hex[:8]}"
    try:
        payload = TypeAdapter(type(saved)).dump_json(saved)
        max_bytes = get_settings().SNAPSHOT_MAX_BYTES
        if len(payload) > max_bytes:
            logger.warning(
                f"Not saving {filename} of project {project_id}: {len(payload)} bytes is over the {max_bytes}-byte "
                "limit (SNAPSHOT_MAX_BYTES). Every read of it queries OMOP."
            )
            return
        # The directory is never created here: it is the membership's, so a project deleted meanwhile stays so.
        with open(os.open(work, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(work, directory / filename)
    except (OSError, ValueError) as e:
        work.unlink(missing_ok=True)
        logger.error(
            f"Could not save {filename} of project {project_id} ({type(e).__name__}); every read of it queries OMOP"
        )


def load_rows(project_id: str) -> SavedRows | None:
    """The project's saved rows, or None when there are none or they are ``COHORT_REFRESH_DAYS`` old."""
    directory = record_dir(project_id)
    saved = _read(directory / _ROWS_FILENAME, SavedRows) if directory else None
    return None if saved is None or _expired(saved.saved_at) else saved


def save_rows(project_id: str, columns: dict[str, list[Any]], subject_count: int) -> None:
    """Save the rows ``/cohort/dataframe`` serves for the project, in place of any saved before."""
    _write(project_id, _ROWS_FILENAME, SavedRows(columns, subject_count, datetime.now(UTC)))


def load_imaging(project_id: str) -> SavedImaging | None:
    """The project's saved imaging accessions, or None when there are none or they are due again."""
    directory = record_dir(project_id)
    saved = _read(directory / _IMAGING_FILENAME, SavedImaging) if directory else None
    return None if saved is None or _expired(saved.saved_at) else saved


def save_imaging(project_id: str, accession_ids: Sequence[str], subject_count: int) -> None:
    """Save the accessions ``/cohort/accession-ids`` serves for the project, in place of any saved before."""
    _write(project_id, _IMAGING_FILENAME, SavedImaging(list(accession_ids), subject_count, datetime.now(UTC)))


def delete_expired_rows() -> None:
    """Delete every project's rows that are due again. They would not be served, so nothing is lost."""
    for directory in record_dirs():
        path = directory / _ROWS_FILENAME
        try:
            saved_at = datetime.fromtimestamp(path.stat().st_mtime, UTC)
            if _expired(saved_at):
                path.unlink()
                logger.info(f"Deleted the saved cohort rows of project {directory.name}: saved {saved_at:%Y-%m-%d}")
        except FileNotFoundError:
            continue
        except OSError as e:
            logger.error(f"Could not delete the saved cohort rows of project {directory.name} ({type(e).__name__})")


async def run_row_expiry() -> None:
    """Delete expired rows every hour, for the app's lifetime. Reads no OMOP."""
    while True:
        try:
            await asyncio.to_thread(delete_expired_rows)
        except Exception as e:
            logger.error(f"Saved cohort rows could not be swept ({type(e).__name__}); trying again in an hour")
        await asyncio.sleep(_EXPIRY_INTERVAL_SECONDS)
