#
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

"""Wait until every scan of a FLIP project holds its converted NIfTI, on every trust XNAT given.

XNAT converts DICOM to NIfTI after the image pull has counted a study as imported, so a job started
straight after the pull finds only the studies converted so far. A smoke whose app reads NIfTI and has
no label upload to fail on an unconverted scan runs this as its data-enrichment step::

    uv run python -m tests.xnat_nifti_wait --flip-project-id <uuid> --xnat-url <url> [--xnat-url <url>]

Credentials come from ``XNAT_USER`` / ``XNAT_PASS``. The account must be able to read the project: XNAT
lists only the projects an account may read, so one that cannot looks like a trust that never pulled it.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from collections.abc import Callable

import requests

from tests.xnat_seg_upload import find_project

IMAGE_PREFIX = "input_"


def _log(message: str) -> None:
    print(message, flush=True)


def count_converted(xnat: requests.Session, xnat_url: str, flip_project_id: str) -> tuple[int, int] | None:
    """Count the scans of a FLIP project that hold a converted image, at one XNAT.

    Args:
        xnat (requests.Session): Authenticated session.
        xnat_url (str): Base URL of the XNAT.
        flip_project_id (str): FLIP project UUID.

    Returns:
        tuple[int, int] | None: ``(converted, total)`` scans, or None when this XNAT shows no such project.
    """
    project_id = find_project(xnat, xnat_url, flip_project_id)
    if not project_id:
        return None

    experiments = xnat.get(f"{xnat_url}/data/projects/{project_id}/experiments?format=json", timeout=120)
    experiments.raise_for_status()
    converted = total = 0
    for experiment in experiments.json()["ResultSet"]["Result"]:
        scans = xnat.get(f"{xnat_url}/data/experiments/{experiment['ID']}/scans?format=json", timeout=120)
        scans.raise_for_status()
        for scan in scans.json()["ResultSet"]["Result"]:
            total += 1
            # A scan with no NIFTI resource yet answers 404.
            files = xnat.get(f"{xnat_url}{scan['URI']}/resources/NIFTI/files?format=json", timeout=120)
            if files.status_code < 300 and any(
                str(row.get("Name", "")).startswith(IMAGE_PREFIX) for row in files.json()["ResultSet"]["Result"]
            ):
                converted += 1

    return converted, total


def wait_for_conversion(
    xnat: requests.Session,
    xnat_urls: list[str],
    flip_project_id: str,
    timeout_s: float,
    poll_s: float = 15,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> bool:
    """Poll every XNAT until each scan of the project is converted, or the timeout passes.

    An XNAT that shows no such project is another trust's and is left out, as long as one does show it.
    A failed request is retried at the next poll: XNAT answers slowly while it converts.

    Args:
        xnat (requests.Session): Authenticated session.
        xnat_urls (list[str]): Base URL of each trust's XNAT.
        flip_project_id (str): FLIP project UUID.
        timeout_s (float): Longest wait in seconds.
        poll_s (float): Seconds between polls.
        sleep (Callable[[float], None]): Sleep function, replaceable in tests.
        clock (Callable[[], float]): Monotonic clock, replaceable in tests.

    Returns:
        bool: True when everything converted in time.
    """
    deadline = clock() + timeout_s
    while True:
        pending = holders = 0
        for xnat_url in xnat_urls:
            try:
                counts = count_converted(xnat, xnat_url, flip_project_id)
            except requests.exceptions.RequestException as exc:
                _log(f"  ⚠️ {xnat_url}: {exc}")
                pending += 1
                continue
            if counts is None:
                _log(f"  ↷ {xnat_url}: no project with secondary_ID={flip_project_id} that this account can read")
                continue
            converted, total = counts
            _log(f"  ⏳ {xnat_url}: {converted}/{total} scan(s) converted")
            holders += 1
            if total == 0 or converted < total:
                pending += 1

        if holders and not pending:
            return True
        if clock() >= deadline:
            if not holders and not pending:
                _log(
                    "  No XNAT showed the project. Either the image pull has not created it, or the account "
                    "cannot read it (on the dev kits use XNAT_SERVICE_USER, not XNAT_ADMIN_USER)."
                )
            return False
        sleep(poll_s)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse the command line."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "--flip-project-id",
        required=True,
        help="FLIP project UUID; matched against each XNAT project's secondary_ID",
    )
    parser.add_argument(
        "--xnat-url", action="append", dest="xnat_urls", required=True, help="Trust XNAT base URL; repeatable"
    )
    parser.add_argument("--timeout", type=float, default=1800, help="Longest wait in seconds (default: %(default)s)")

    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Entry point."""
    args = parse_args(argv)
    user, password = os.environ.get("XNAT_USER"), os.environ.get("XNAT_PASS")
    if not user or not password:
        _log("❌ XNAT_USER and XNAT_PASS must be set")
        return 1

    xnat = requests.Session()
    xnat.auth = (user, password)
    _log(f"⏳ Waiting for DICOM-to-NIfTI conversion of FLIP project {args.flip_project_id} (timeout {args.timeout:g}s)")
    if not wait_for_conversion(xnat, args.xnat_urls, args.flip_project_id, args.timeout):
        _log(f"❌ Conversion did not finish within {args.timeout:g}s")
        return 1

    _log("✅ Every scan is converted")

    return 0


if __name__ == "__main__":
    sys.exit(main())
