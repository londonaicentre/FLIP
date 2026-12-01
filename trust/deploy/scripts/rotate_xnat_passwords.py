#!/usr/bin/env python3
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
"""Mint new XNAT admin and service passwords into a trust's kit file (FLIP#1569).

Both passwords are trust-local: the hub never sees them. ``configure-xnat.sh`` applies them to a running
XNAT on the next deploy or upgrade:

- the service password: the account already exists, so the run signs in with the kit's value and, when
  XNAT refuses it, sets it as admin;
- the admin password: this script moves the value XNAT holds into ``XNAT_ADMIN_PREVIOUS_PASSWORD``. The
  run signs in with that once and changes the admin password to the new ``XNAT_ADMIN_PASSWORD``; from
  then on the configured password is the one used, and the previous value is only probed while the
  configured one is refused. Remove the line after a successful deploy.

The two new values are minted independently, so the admin and service accounts never share one.

Run it on the copy of the kit the trust is deployed from, and redistribute that copy if it lives
elsewhere: a kit delivered later from an older copy would put the old passwords back. Then deploy:
``make upgrade-onprem-trust KIT=<CODE>`` (Compose), or ``make -C trust/deploy/helm deploy-trust-k8s
KIT=<CODE> HUB=<env>`` (Helm). The Helm deploy carries the new values itself — ``sync-kit-override``
writes the kit's XNAT slots into ``values-secrets.yaml`` before the chart is rendered, so the Secret
holds them before ``xnat-init`` runs — and then restarts imaging-api, monailabel and xnat-web onto
what the Secret now holds. A Snowflake trust does not carry
``XNAT_ADMIN_PREVIOUS_PASSWORD``, so a full rotation is refused for it (``TRUST_PLATFORM=snowflake``
in the kit): use ``make -C trust/deploy/snowflake rotate-xnat-passwords``, which passes
``--service-only``, and change the admin password in XNAT by hand.

On Compose the new service password reaches imaging-api first: ``up -d`` recreates it before
``configure-xnat.sh`` runs, so for that gap its XNAT calls fail with 401, each one a failed login, and
XNAT locks an account after about 20. ``configure-xnat.sh`` converges the password before its plugin
wait to keep that gap to seconds, but a Helm trust is the other way round — the pods keep the old
value until the deploy restarts them after ``xnat-init``. Either way, rotate in a quiet window; the
Compose window has not been measured end to end on a site yet, so size it from the probe rate above
rather than from a number.

Usage (from trust/): ``make rotate-xnat-passwords KIT=<CODE> HUB=<env> [SERVICE_ONLY=1]``, or directly:
    python3 deploy/scripts/rotate_xnat_passwords.py --kit-file .env.<CODE>.<env> [--service-only]

Stdlib only, like every kit writer: it runs on a bare trust host.
"""

from __future__ import annotations

import argparse
import secrets
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import trust_kit_lib  # noqa: E402

ADMIN = "XNAT_ADMIN_PASSWORD"
PREVIOUS = "XNAT_ADMIN_PREVIOUS_PASSWORD"
SERVICE = "XNAT_SERVICE_PASSWORD"
PLATFORM = "TRUST_PLATFORM"


def _live_values(lines: list[str]) -> dict[str, str]:
    """The kit's ``KEY=value`` lines that are not commented out (the last one wins, as in Make and Compose)."""
    values: dict[str, str] = {}
    for line in lines:
        if line.lstrip().startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip()
    return values


def _mint(*avoid: str) -> str:
    """A new password, the same shape new_trust.py mints, never equal to any of ``avoid``."""
    while True:
        value = secrets.token_urlsafe(24)
        if value not in avoid:
            return value


def rotate(kit_file: Path, service_only: bool = False) -> None:
    """Write new XNAT passwords into ``kit_file``, keeping every other line and the 0600 mode.

    Args:
        kit_file (Path): The trust's kit file.
        service_only (bool): Rotate the service password alone and leave the admin one as it is.

    Raises:
        FileNotFoundError: The kit file does not exist.
        ValueError: The kit lacks a live XNAT admin or service password, or an admin rotation is
            still pending: rotating again would drop the only record of the password XNAT holds.
    """
    lines = kit_file.read_text().splitlines()
    values = _live_values(lines)
    missing = [key for key in (ADMIN, SERVICE) if not values.get(key)]
    if missing:
        raise ValueError(f"{kit_file} has no {' or '.join(missing)}; this is not a trust kit")
    if not service_only and values.get(PREVIOUS):
        raise ValueError(
            f"{kit_file} already has {PREVIOUS}: an admin password rotation is pending. Deploy it first; "
            f"once configure-xnat.sh reports 'Admin password changed', remove the {PREVIOUS} line and run this again"
        )
    if not service_only and values.get(PLATFORM) == "snowflake":
        raise ValueError(
            f"{kit_file} is a Snowflake trust ({PLATFORM}=snowflake): the SPCS specs carry no {PREVIOUS}, so "
            f"configure-xnat.sh could not apply a new admin password and every restart would then fail on the "
            f"missing previous value. Rotate the service password alone "
            f"(make -C trust/deploy/snowflake rotate-xnat-passwords, or --service-only) and change the admin "
            f"password in XNAT itself"
        )
    old_admin, old_service = values[ADMIN], values[SERVICE]
    if service_only:
        lines = trust_kit_lib.upsert(lines, SERVICE, _mint(old_service, old_admin))
    else:
        new_admin = _mint(old_admin, old_service)
        lines = trust_kit_lib.upsert(lines, PREVIOUS, old_admin)
        lines = trust_kit_lib.upsert(lines, ADMIN, new_admin)
        lines = trust_kit_lib.upsert(lines, SERVICE, _mint(old_service, old_admin, new_admin))
    trust_kit_lib.write_secure(kit_file, lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--kit-file", type=Path, required=True, help="the trust's kit file, trust/.env.<CODE>.<env>")
    parser.add_argument(
        "--service-only", action="store_true", help="rotate XNAT_SERVICE_PASSWORD alone, leaving the admin password"
    )
    args = parser.parse_args(argv)
    try:
        rotate(args.kit_file, service_only=args.service_only)
    except (OSError, ValueError) as exc:
        print(f"❌ {exc}", file=sys.stderr)
        return 1
    rotated = SERVICE if args.service_only else f"{ADMIN} and {SERVICE} (old admin value kept as {PREVIOUS})"
    print(f"✅ New {rotated} written to {args.kit_file}. Deploy the trust from it to apply them to XNAT.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
