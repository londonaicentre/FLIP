#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["requests>=2.32.5", "pydicom>=3.0.1"]
# ///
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
"""Seed a running trust Orthanc with this trust's slice of each project's DICOMs (FLIP#1100).

The DICOM twin of ``omop_db_tools.import_tables``: both read the same published OMOP tables and both
select this trust's rows by ``source_trust``, so the studies this puts into a trust's PACS are exactly
the ones its OMOP ``image_occurrence`` rows point at — by construction, not by keeping two snapshots
in lockstep by hand.

Per project, at one revision of the dataset (the data-version tag pinned in ``trust/.data_version``
unless ``--revision`` / ``HF_TRUST_DATA_REVISION`` says otherwise)::

    omop-csv/<project>/image_occurrence.csv  →  accession_id WHERE source_trust == <trust>
    dicom/<project>.tar.gz                   →  <accession>/*.dcm, streamed once into a cache
    each matching <accession>/*.dcm          →  POST /instances on this trust's Orthanc

At the pinned version both files are fetched at the commit ``trust/.data_manifest.json`` names and
checked against its sha256 before anything reaches Orthanc (``--manifest`` / ``TRUST_DATA_MANIFEST``
point elsewhere). Any other revision is refused unless ``TRUST_DATA_UNPINNED=1`` says to fetch it
unchecked.

Idempotent by construction: Orthanc dedupes on SOPInstanceUID and answers ``AlreadyStored`` for a
re-POST, so a re-run uploads nothing and changes nothing. Refuses to upload anything at all if any
accession in this trust's OMOP slice has no directory in the archive — that mismatch is the exact
failure this pipeline exists to prevent, and it must be loud.

A project whose DICOMs are NOT on the dataset — regenerated locally from a public source instead of
re-hosted (spleen and brain MRI since FLIP#1221) — is seeded with ``--source <dicom tree>
--tables-dir <canonical tables>``, the same two inputs ``publish_dicom.py`` verifies: the tree is read
in any layout, grouped by the ``AccessionNumber`` tag, and the slice is selected from the local
``image_occurrence.csv`` by the same ``source_trust`` column.

Normally reached through ``make -C trust seed-orthanc KIT=<CODE>``, which supplies the slot number,
the PACS port and the credentials from the kit. Direct use, at the kit's ``PACS_LOOPBACK_PORT``
(Orthanc's own plain HTTP; ``PACS_UI_PORT`` is web-proxy's HTTPS)::

    ORTHANC_USERNAME=… ORTHANC_PASSWORD=… uv run trust/orthanc/seed_orthanc.py \\
        --trust-index 2 --orthanc-url http://127.0.0.1:18044 --projects cxr_project
    ORTHANC_USERNAME=… ORTHANC_PASSWORD=… uv run trust/orthanc/seed_orthanc.py \\
        --trust-index 1 --orthanc-url http://127.0.0.1:18042 --projects brain_mri_project \\
        --source ../../fl-tutorials/data/brain_mri/dicom --tables-dir ../../fl-tutorials/data/brain_mri/canonical
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
import shutil
import sys
import tarfile
import time
from collections import Counter
from pathlib import Path
from typing import IO

import pydicom
import requests

HF_TRUST_DATA_REPO = os.environ.get("HF_TRUST_DATA_REPO", "londonaicentre/trust-data")

DEFAULT_PROJECTS = ["cxr_project"]
# The one pin for the whole trust dataset — a git tag on the HF dataset. The OMOP side reads the
# same file, so the CSVs and the DICOM set are always the same version.
DATA_VERSION_FILE = Path(__file__).resolve().parents[1] / ".data_version"
# The tag's commit and each file's sha256, written by publish_trust_data.py beside the pin.
MANIFEST_FILE = DATA_VERSION_FILE.with_name(".data_manifest.json")
COMPLETE_MARKER = ".complete"
# The published column that says which trust a study belongs to — the same one omop_db_tools
# partitions by, which is what makes a trust's OMOP rows and its PACS studies agree.
SOURCE_TRUST_COLUMN = "source_trust"
PAIRING_ERROR = "❌ --source and --tables-dir go together: a local DICOM tree needs the local tables it was cut from"


KIT_HINT = "it comes from the trust's kit file; use `make -C trust seed-orthanc KIT=<CODE>` to supply it"


def require_env(name: str, hint: str) -> str:
    """One environment variable, or a message naming it — never a bare ``KeyError`` traceback."""
    value = os.environ.get(name)
    if not value:
        raise SystemExit(f"❌ {name} is not set — {hint}")
    return value


def default_orthanc_url() -> str:
    """Orthanc's own HTTP on the host's loopback (FLIP#2549); PACS_UI_PORT is web-proxy's HTTPS listener.

    Returns:
        str: ``http://127.0.0.1:$PACS_LOOPBACK_PORT``.
    """
    return f"http://127.0.0.1:{require_env('PACS_LOOPBACK_PORT', KIT_HINT)}"


def hf_url(revision: str, path: str, repo: str = HF_TRUST_DATA_REPO) -> str:
    """URL of one dataset file at a revision. The version is the revision, never part of the path."""
    return f"https://huggingface.co/datasets/{repo}/resolve/{revision}/{path}"


def resolve_revision(explicit: str | None) -> str:
    """The revision to fetch at: ``--revision``, else ``HF_TRUST_DATA_REVISION``, else the pinned tag."""
    return explicit or os.environ.get("HF_TRUST_DATA_REVISION") or DATA_VERSION_FILE.read_text().strip()


def pin(revision: str, manifest_path: Path) -> tuple[str, dict[str, str] | None]:
    """The revision to fetch at and the sha256 each file must have; None for another revision allowed unchecked.

    Raises:
        SystemExit: If there is no manifest, or ``revision`` is not the pinned one and ``TRUST_DATA_UNPINNED``
            is not 1.
    """
    if not manifest_path.is_file():
        raise SystemExit(f"❌ no dataset manifest at {manifest_path}: pass --manifest or set TRUST_DATA_MANIFEST")
    manifest = json.loads(manifest_path.read_text())
    if revision in (manifest["version"], manifest["commit"]):
        return manifest["commit"], manifest["sha256"]
    if os.environ.get("TRUST_DATA_UNPINNED") != "1":
        raise SystemExit(
            f"❌ revision {revision} is not the pinned version {manifest['version']} ({manifest_path.name}), "
            "so its files cannot be checked; set TRUST_DATA_UNPINNED=1 to fetch it unchecked"
        )
    print(f"⚠️  revision {revision} is not the pinned version {manifest['version']}: its files are not checked")
    return revision, None


def check_sha256(path_in_repo: str, actual: str, expected: dict[str, str] | None) -> None:
    """Refuse a file unless it is the one the manifest pins (no check when unpinned)."""
    if expected is None:
        return
    if path_in_repo not in expected:
        raise SystemExit(f"❌ {path_in_repo} is not in the dataset manifest, so it cannot be checked")
    if expected[path_in_repo] != actual:
        raise SystemExit(f"❌ {path_in_repo}: sha256 {actual} is not the pinned {expected[path_in_repo]}")


class _HashingReader:
    """Hashes what is read through it, so a streamed archive is checked without a second pass."""

    def __init__(self, raw: IO[bytes]) -> None:
        self.raw, self.sha256 = raw, hashlib.sha256()

    def read(self, size: int = -1) -> bytes:
        chunk = self.raw.read(size)
        self.sha256.update(chunk)
        return chunk


def select_accessions(rows: list[dict[str, str]], trust_index: int) -> list[str]:
    """This trust's accession numbers from a published ``image_occurrence`` table.

    Args:
        rows (list[dict[str, str]]): The CSV rows, each carrying ``accession_id`` and ``source_trust``.
        trust_index (int): 1-based trust index, compared against ``source_trust``.

    Returns:
        list[str]: Accession ids, in table order, duplicates removed.

    Raises:
        SystemExit: If the published table carries no ``source_trust`` column, or a row's value is
            not an integer. This tool is the one most likely to be pointed at a brand-new dataset
            by hand, so it says what is wrong with the data rather than surfacing a KeyError.
    """
    if rows and SOURCE_TRUST_COLUMN not in rows[0]:
        raise SystemExit(
            f"❌ the published image_occurrence table carries no {SOURCE_TRUST_COLUMN!r} column "
            f"(columns: {', '.join(rows[0])}).\n"
            f"   The seed selects a trust's studies by that column, so the dataset has to be "
            f"republished with it — see trust/omop-db/README.md."
        )
    seen: dict[str, None] = {}
    for line, row in enumerate(rows, start=2):  # +2: the header is line 1
        raw = row[SOURCE_TRUST_COLUMN]
        try:
            source_trust = int(raw)
        except (TypeError, ValueError):
            raise SystemExit(
                f"❌ image_occurrence line {line}: {SOURCE_TRUST_COLUMN}={raw!r} is not a trust number. "
                f"Every row needs one — republish the table with the column filled in."
            ) from None
        if source_trust == trust_index:
            seen.setdefault(row["accession_id"], None)
    return list(seen)


def missing_accessions(project_dir: Path, accessions: list[str]) -> list[str]:
    """Accessions in this trust's OMOP slice with no DICOM directory in the archive."""
    return [a for a in accessions if not (project_dir / a).is_dir()]


def fetch_image_occurrence(
    revision: str, project: str, cache_dir: Path, fetch_at: str | None = None, expected: dict[str, str] | None = None
) -> list[dict[str, str]]:
    """The published ``image_occurrence.csv`` for a project at ``revision``, cached beside the DICOMs.

    Fetched at ``fetch_at`` (the pinned commit), and checked against ``expected`` on every read, the cached
    copy too.
    """
    path_in_repo = f"omop-csv/{project}/image_occurrence.csv"
    cache = cache_dir / revision / project / "image_occurrence.csv"
    if not cache.is_file():
        response = requests.get(hf_url(fetch_at or revision, path_in_repo), timeout=120)
        response.raise_for_status()
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_bytes(response.content)
    content = cache.read_bytes()
    try:
        check_sha256(path_in_repo, hashlib.sha256(content).hexdigest(), expected)
    except SystemExit:
        cache.unlink()
        raise
    return list(csv.DictReader(io.StringIO(content.decode("utf-8"), newline="")))


def ensure_dicoms(
    revision: str,
    project: str,
    cache_dir: Path,
    attempts: int = 3,
    fetch_at: str | None = None,
    expected: dict[str, str] | None = None,
) -> Path:
    """Stream ``dicom/<project>.tar.gz`` at ``revision`` into the cache once; return the project directory.

    The cache is keyed by revision (``<cache_dir>/<revision>/<project>/``), so a bump never reuses
    the previous version's instances. Extracts as it downloads (no 2× disk, no waiting for the whole
    archive), and marks completion with a file so a run interrupted mid-extract is redone rather
    than trusted. With ``expected``, the archive's sha256 is taken as it streams and a mismatch removes
    what was extracted; the marker records it, so a tree extracted from other bytes is fetched again.

    Retried, because this is a ~2 GB stream over the public internet and an ``IncompleteRead``
    part-way through is a real occurrence: only the Kubernetes hook has a Job ``backoffLimit``
    behind it, so on a dev host and on the EC2 play a single transient fault would otherwise fail
    the whole bring-up and cost the operator the entire stream again.
    """
    project_dir = cache_dir / revision / project
    path_in_repo = f"dicom/{project}.tar.gz"
    marker = project_dir / COMPLETE_MARKER
    if expected is not None and path_in_repo not in expected:
        raise SystemExit(f"❌ {path_in_repo} is not in the dataset manifest, so it cannot be checked")
    pinned = expected[path_in_repo] if expected is not None else None
    if marker.is_file() and (pinned is None or marker.read_text().splitlines()[1:2] == [pinned]):
        return project_dir
    url = hf_url(fetch_at or revision, path_in_repo)
    print(f"📦 {project}: streaming {url} into {project_dir}", flush=True)
    for attempt in range(1, attempts + 1):
        # Whatever a cut-short attempt extracted goes, so the next one starts on an empty
        # directory rather than over half a tree; the marker is what makes that safe to do.
        shutil.rmtree(project_dir, ignore_errors=True)
        project_dir.mkdir(parents=True, exist_ok=True)
        try:
            with requests.get(url, stream=True, timeout=300) as response:
                response.raise_for_status()
                stream = _HashingReader(response.raw)
                with tarfile.open(fileobj=stream, mode="r|gz") as tar:
                    tar.extractall(project_dir, filter="data")
                while stream.read(1 << 20):  # the tail after the tar's end, which the archive's sha256 covers
                    pass
        except (requests.RequestException, tarfile.TarError, EOFError, OSError) as error:
            if attempt == attempts:
                raise
            print(f"   retry {attempt}/{attempts} after {type(error).__name__}: {error}", flush=True)
            time.sleep(attempt * 5)
            continue
        try:
            check_sha256(path_in_repo, stream.sha256.hexdigest(), expected)
        except SystemExit:
            shutil.rmtree(project_dir, ignore_errors=True)
            raise
        marker.write_text(f"{url}\n{stream.sha256.hexdigest()}\n")
        return project_dir
    raise AssertionError("unreachable")


def upload_instance(session: requests.Session, orthanc_url: str, data: bytes, attempts: int = 3) -> str:
    """POST one instance; return Orthanc's ``Status`` (``Success`` or ``AlreadyStored``).

    Retries on connection errors and 5xx — a trust Orthanc under a bulk load can hiccup — but a
    4xx is a real rejection and is raised at once.
    """
    for attempt in range(1, attempts + 1):
        try:
            response = session.post(
                f"{orthanc_url}/instances", data=data, headers={"Content-Type": "application/dicom"}, timeout=120
            )
        except requests.ConnectionError as error:
            if attempt == attempts:
                raise
            print(f"   retry {attempt}/{attempts} after {error.__class__.__name__}", flush=True)
            time.sleep(attempt)
            continue
        if response.status_code >= 500 and attempt < attempts:
            print(f"   retry {attempt}/{attempts} after HTTP {response.status_code}", flush=True)
            time.sleep(attempt)
            continue
        response.raise_for_status()
        return str(response.json().get("Status", "?"))
    raise AssertionError("unreachable")


def delete_studies(session: requests.Session, orthanc_url: str, accessions: list[str]) -> int:
    """Delete every study in Orthanc whose AccessionNumber is one of ``accessions``."""
    deleted = 0
    for accession in accessions:
        found = session.post(
            f"{orthanc_url}/tools/find",
            json={"Level": "Study", "Query": {"AccessionNumber": accession}},
            timeout=60,
        )
        found.raise_for_status()
        for study_id in found.json():
            session.delete(f"{orthanc_url}/studies/{study_id}", timeout=120).raise_for_status()
            deleted += 1
    return deleted


def scan_local_tree(source: Path) -> dict[str, list[Path]]:
    """Every ``*.dcm`` under ``source``, in any layout, grouped by its ``AccessionNumber`` tag (headers only).

    A regenerated set is laid out however its converter chose — spleen's by subject, brain MRI's by
    accession — so the tree is read the way ``publish_dicom.py`` reads it: by the tag, not the path.
    """
    files = sorted(Path(source).rglob("*.dcm"))
    if not files:
        raise SystemExit(f"❌ no *.dcm under {source} — regenerate the set first (see the dataset's README)")
    by_accession: dict[str, list[Path]] = {}
    for i, path in enumerate(files, 1):
        ds = pydicom.dcmread(str(path), stop_before_pixels=True)
        by_accession.setdefault(str(ds.AccessionNumber), []).append(path)
        if i % 5000 == 0 or i == len(files):
            print(f"   scanned {i}/{len(files)} instances under {source}", flush=True)
    return by_accession


def read_local_image_occurrence(tables_dir: Path, project: str) -> list[dict[str, str]]:
    """``image_occurrence.csv`` from a local canonical tree (``<tables_dir>/<project>/``), the pre-publish twin of
    :func:`fetch_image_occurrence` — the same input ``publish_dicom.py --tables-dir`` verifies against."""
    path = Path(tables_dir) / project / "image_occurrence.csv"
    if not path.is_file():
        raise SystemExit(f"❌ missing canonical table: {path} (build it with `omop_db_tools.dataset build`)")
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def seed_project(
    session: requests.Session,
    orthanc_url: str,
    revision: str,
    project: str,
    trust_index: int,
    cache_dir: Path,
    clear: bool,
    dry_run: bool,
    source: Path | None = None,
    tables_dir: Path | None = None,
    remove_only: bool = False,
    fetch_at: str | None = None,
    expected: dict[str, str] | None = None,
) -> Counter:
    """Seed one project. Published (``revision``) by default; with ``source`` + ``tables_dir`` a project whose
    DICOMs are NOT on the dataset is seeded from a local tree (any layout) and local canonical tables
    (spleen, brain_mri — FLIP#1221) — same selection by ``source_trust``, same zero-mismatch guard.
    ``remove_only`` deletes this trust's studies for the project instead of uploading anything."""
    if (source is None) != (tables_dir is None):
        raise SystemExit(PAIRING_ERROR)
    local = source is not None
    if tables_dir is not None:
        rows = read_local_image_occurrence(tables_dir, project)
    else:
        rows = fetch_image_occurrence(revision, project, cache_dir, fetch_at, expected)
    accessions = select_accessions(rows, trust_index)
    if remove_only:
        # Unseed: this trust's studies for the project, as the tables at this revision (or these local
        # tables) name them — how a re-cut project's previous studies leave a PACS. No DICOM is resolved.
        print(f"🧹 {project}: trust {trust_index} owns {len(accessions)} studies to remove", flush=True)
        if dry_run:
            return Counter({"dry-run-remove": len(accessions)})
        return Counter({"removed": delete_studies(session, orthanc_url, accessions)})
    if source is not None:
        tree = scan_local_tree(source)
        missing = [a for a in accessions if a not in tree]
        where = f"the local tree {source}"
    else:
        project_dir = ensure_dicoms(revision, project, cache_dir, fetch_at=fetch_at, expected=expected)
        missing = missing_accessions(project_dir, accessions)
        tree = {a: sorted((project_dir / a).glob("*.dcm")) for a in accessions if a not in missing}
        where = f"dicom/{project}.tar.gz @ {revision}"
    if missing:
        noun = "DICOM" if local else "DICOM directory"
        raise SystemExit(
            f"❌ {project}: {len(missing)} of trust {trust_index}'s {len(accessions)} accessions have no {noun} "
            f"in {where} (e.g. {missing[:3]}). The OMOP slice and the DICOM set disagree — nothing "
            "uploaded. Check the set with publish_dicom.py --verify-only."
        )
    files = [p for a in accessions for p in tree[a]]
    print(f"📦 {project}: trust {trust_index} owns {len(accessions)} studies / {len(files)} instances", flush=True)
    if dry_run:
        return Counter({"dry-run": len(files)})
    if clear:
        print(f"🧹 {project}: removing existing studies for these accessions …", flush=True)
        print(f"   removed {delete_studies(session, orthanc_url, accessions)} study(ies)", flush=True)
    outcomes: Counter = Counter()
    for i, path in enumerate(files, 1):
        outcomes[upload_instance(session, orthanc_url, path.read_bytes())] += 1
        if i % 500 == 0 or i == len(files):
            print(f"   {i}/{len(files)} — {dict(outcomes)}", flush=True)
    return outcomes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--trust-index", type=int, required=True, help="1-based; matched against source_trust")
    parser.add_argument("--projects", nargs="+", default=DEFAULT_PROJECTS)
    parser.add_argument(
        "--revision",
        default=None,
        help=f"dataset revision to seed from: a data-version tag, main, or a sha. Default: $HF_TRUST_DATA_REVISION, "
        f"else the pinned tag in {DATA_VERSION_FILE}",
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        default=Path(os.environ.get("TRUST_DATA_MANIFEST") or MANIFEST_FILE),
        help=f"the dataset manifest. Default: $TRUST_DATA_MANIFEST, else {MANIFEST_FILE}",
    )
    parser.add_argument("--orthanc-url", default=None, help="default: http://127.0.0.1:$PACS_LOOPBACK_PORT")
    parser.add_argument("--cache-dir", type=Path, default=Path(__file__).resolve().parent / "volumes" / "dicom")
    parser.add_argument("--clear-projects", action="store_true", help="delete these projects' studies first")
    parser.add_argument(
        "--remove-only",
        action="store_true",
        help="unseed: delete this trust's studies for these projects, as the tables at --revision (or --tables-dir) "
        "name them, and upload nothing — how a re-cut project's previous studies leave a PACS",
    )
    parser.add_argument("--dry-run", action="store_true", help="resolve and count; upload nothing")
    parser.add_argument(
        "--source",
        type=Path,
        default=None,
        help="a local DICOM tree (any layout) for a project whose DICOMs are not on the dataset; with --tables-dir",
    )
    parser.add_argument(
        "--tables-dir",
        type=Path,
        default=None,
        help="local canonical tables (<dir>/<project>/<table>.csv) the local tree was cut from; with --source",
    )
    args = parser.parse_args(argv)
    if (args.source is None) != (args.tables_dir is None):
        raise SystemExit(PAIRING_ERROR)

    revision = resolve_revision(args.revision)
    fetch_at, expected = (revision, None) if args.tables_dir else pin(revision, args.manifest)
    orthanc_url = args.orthanc_url or default_orthanc_url()
    session = requests.Session()
    session.auth = (require_env("ORTHANC_USERNAME", KIT_HINT), require_env("ORTHANC_PASSWORD", KIT_HINT))

    if not args.dry_run:
        session.get(f"{orthanc_url}/system", timeout=30).raise_for_status()

    total: Counter = Counter()
    for project in args.projects:
        total += seed_project(
            session,
            orthanc_url,
            revision,
            project,
            args.trust_index,
            args.cache_dir,
            args.clear_projects,
            args.dry_run,
            source=args.source,
            tables_dir=args.tables_dir,
            remove_only=args.remove_only,
            fetch_at=fetch_at,
            expected=expected,
        )
    provenance = f"local tree {args.source}" if args.source else f"revision {revision}"
    print(f"\n✅ trust {args.trust_index} @ {orthanc_url}: {dict(total)} across {args.projects} ({provenance})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
