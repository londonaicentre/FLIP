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

"""Command-line entry point for the FLIP data enrichment upload and the wait for the conversion before it.

Installed as ``flip-xnat``; also runnable as ``python -m flip.xnat``.
"""

import argparse
import logging
import os
import sys

from flip.exceptions import XnatError
from flip.xnat.client import XnatClient
from flip.xnat.enrichment import (
    DEFAULT_RENAME,
    DEFAULT_RESOURCE,
    read_manifest,
    run_enrichment,
    wait_for_conversion,
)


def _build_parser() -> argparse.ArgumentParser:
    """Build the argument parser.

    Returns:
        argparse.ArgumentParser: The configured parser.
    """
    parser = argparse.ArgumentParser(
        prog="flip-xnat",
        description=(
            "Upload data-enrichment files (e.g. segmentation labels) into a FLIP project's XNAT. "
            "Run this on the Trust network, after the image pull and after DICOM-to-NIfTI conversion."
        ),
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    upload = subparsers.add_parser("upload", help="Upload the files listed in a manifest CSV.")
    upload.add_argument(
        "--manifest",
        required=True,
        help="CSV with columns accession_id, file_path and optionally target_filename.",
    )

    project = upload.add_mutually_exclusive_group(required=True)
    project.add_argument(
        "--flip-project-id",
        help="FLIP Central Hub project id; the XNAT project is resolved by matching secondary_ID.",
    )
    project.add_argument("--project-id", help="XNAT project id, when you already know it.")

    upload.add_argument(
        "--credentials-file",
        action="append",
        dest="credentials_files",
        metavar="PATH",
        help='JSON file of {"server": ..., "user": ..., "password": ...}. '
        "Repeat once per Trust to enrich the whole roster in a single run — each Trust's XNAT holds "
        "only its own studies, so the manifest is self-selecting and nothing is uploaded twice. "
        "Defaults to the XNAT_HOST / XNAT_USER / XNAT_PASS environment variables.",
    )
    upload.add_argument("--resource", default=DEFAULT_RESOURCE, help=f"XNAT resource (default: {DEFAULT_RESOURCE}).")
    upload.add_argument(
        "--rename",
        default=":".join(DEFAULT_RENAME),
        metavar="SOURCE:TARGET",
        help=f"Prefix swap used to derive the target filename from the image (default: {':'.join(DEFAULT_RENAME)}).",
    )
    upload.add_argument("--overwrite", action="store_true", help="Replace files that are already present.")
    upload.add_argument("--dry-run", action="store_true", help="Resolve and report, but upload nothing.")
    upload.add_argument(
        "--allow-no-op",
        action="store_true",
        help="Exit 0 even when no destination was resolved. By default that is an error, because "
        "the commonest way enrichment silently achieves nothing is every scan being skipped.",
    )
    upload.add_argument(
        "--require-full-coverage",
        action="store_true",
        help="Also fail unless every scan in the visited project(s) now carries its enrichment file.",
    )

    wait = subparsers.add_parser(
        "wait-converted",
        help="Wait until every scan of a FLIP project holds its converted NIfTI, on every XNAT given.",
    )
    wait.add_argument(
        "--flip-project-id",
        required=True,
        help="FLIP Central Hub project id; the XNAT project is resolved by matching secondary_ID.",
    )
    wait.add_argument(
        "--xnat-url",
        action="append",
        dest="xnat_urls",
        metavar="URL",
        help="XNAT base URL, repeatable, one per Trust. Credentials come from XNAT_USER / XNAT_PASS.",
    )
    wait.add_argument(
        "--credentials-file",
        action="append",
        dest="credentials_files",
        metavar="PATH",
        help='JSON file of {"server": ..., "user": ..., "password": ...}, repeatable. With neither this nor '
        "--xnat-url, the XNAT_HOST / XNAT_USER / XNAT_PASS environment variables are used.",
    )
    wait.add_argument("--resource", default=DEFAULT_RESOURCE, help=f"XNAT resource (default: {DEFAULT_RESOURCE}).")
    wait.add_argument("--timeout", type=float, default=1800, help="Longest wait in seconds (default: 1800).")
    wait.add_argument("--poll", type=float, default=15, help="Seconds between polls (default: 15).")

    return parser


def _wait_clients(args: argparse.Namespace) -> list[XnatClient]:
    """Build one client per XNAT the wait was pointed at.

    Args:
        args (argparse.Namespace): Parsed ``wait-converted`` arguments.

    Returns:
        list[XnatClient]: The clients, URLs first, then credentials files.

    Raises:
        XnatError: If ``--xnat-url`` is used without XNAT_USER and XNAT_PASS in the environment.
    """
    clients: list[XnatClient] = []
    if args.xnat_urls:
        user, password = os.environ.get("XNAT_USER"), os.environ.get("XNAT_PASS")
        if not user or not password:
            raise XnatError("--xnat-url needs XNAT_USER and XNAT_PASS in the environment")
        clients += [XnatClient(server=url, user=user, password=password) for url in args.xnat_urls]
    clients += [XnatClient.from_config_file(path) for path in args.credentials_files or []]
    return clients or [XnatClient.from_env()]


def _wait_converted(args: argparse.Namespace) -> int:
    """Run ``wait-converted``.

    Args:
        args (argparse.Namespace): Parsed arguments.

    Returns:
        int: 0 when every scan converted in time, 1 otherwise.
    """
    try:
        converted, states = wait_for_conversion(
            _wait_clients(args),
            args.flip_project_id,
            resource=args.resource,
            timeout_s=args.timeout,
            poll_s=args.poll,
        )
    except XnatError as err:
        print(f"❌ {err}", file=sys.stderr)
        return 1
    for state in states:
        print(state.render())
    if not converted:
        print(f"❌ DICOM-to-NIfTI conversion did not finish within {args.timeout:g} s", file=sys.stderr)
        if all(state.absent for state in states):
            # XNAT lists only the projects the account may read, so a login that is not a member of the
            # project looks exactly like a Trust that never pulled it.
            print(
                "   No XNAT showed the project. Either the image pull has not created it, or the XNAT account "
                "cannot read it: use one that can (on the dev kits, XNAT_SERVICE_USER, not XNAT_ADMIN_USER).",
                file=sys.stderr,
            )
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    """Run the CLI.

    Args:
        argv (list[str] | None): Argument vector, defaulting to ``sys.argv[1:]``.

    Returns:
        int: Process exit code; 0 on success, 1 on any failure.
    """
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    args = _build_parser().parse_args(argv)

    if args.command == "wait-converted":
        return _wait_converted(args)

    source_prefix, separator, target_prefix = args.rename.partition(":")
    if not separator or not source_prefix or not target_prefix:
        print(f"❌ --rename must look like SOURCE:TARGET, got {args.rename!r}", file=sys.stderr)
        return 1

    try:
        clients = (
            [XnatClient.from_config_file(path) for path in args.credentials_files]
            if args.credentials_files
            else [XnatClient.from_env()]
        )
        report = run_enrichment(
            clients,
            read_manifest(args.manifest),
            flip_project_id=args.flip_project_id,
            project_id=args.project_id,
            resource=args.resource,
            rename=(source_prefix, target_prefix),
            overwrite=args.overwrite,
            dry_run=args.dry_run,
        )
    except XnatError as err:
        print(f"❌ {err}", file=sys.stderr)
        return 1

    print(report.render())
    return report.exit_code(allow_no_op=args.allow_no_op, require_full_coverage=args.require_full_coverage)


if __name__ == "__main__":  # pragma: no cover - `python -m flip.xnat` covers this via __main__.py
    raise SystemExit(main())
