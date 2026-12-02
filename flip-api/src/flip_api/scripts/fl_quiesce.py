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

"""Quiesce FL for a Central Hub deploy, from the deploy itself (FLIP#2209).

``terraform_apply.yml`` runs this as a one-off task on the deployed flip-api task definition, so the
check needs only the deploy's AWS role and the database, not a hub login. ``enter`` turns deployment
mode on (#770: queued jobs hold, new ones are refused) and waits for every net to leave BUSY;
``leave`` turns it off again, but only if a deploy turned it on, so an operator's own maintenance
window is never ended by a deploy. A person who changes the mode from the admin page takes it over
(``update_site_details`` clears the deploy's marker).

Each command prints one ``FLIP_QUIESCE_RESULT {json}`` line, which the workflow reads from the
task's log. It does not read the exit code: Fargate misreports one-off tasks' exit codes.

Usage:
    python -m flip_api.scripts.fl_quiesce enter --wait-seconds 3600
    python -m flip_api.scripts.fl_quiesce status
    python -m flip_api.scripts.fl_quiesce leave
"""

import argparse
import json
import sys
import time
from collections.abc import Callable
from typing import Any

from sqlmodel import Session

from flip_api.db.database import get_engine
from flip_api.db.models.main_models import SiteConfig
from flip_api.domain.interfaces.fl import IQuiesceStatus
from flip_api.domain.schemas.status import NetStatus
from flip_api.fl_services.get_quiesce_status import read_quiesce_status
from flip_api.utils.site_manager import DEPLOYMENT_MODE_HELD_BY_DEPLOY

RESULT_PREFIX = "FLIP_QUIESCE_RESULT "
DEPLOYMENT_MODE = "DeploymentMode"


def _flag(db: Session, key: str) -> bool:
    row = db.get(SiteConfig, key)
    return bool(row and row.value)


def _set_flag(db: Session, key: str, value: bool) -> None:
    row = db.get(SiteConfig, key)
    if row:
        row.value = value
    else:
        db.add(SiteConfig(key=key, value=value))


def enter(db: Session) -> None:
    """Turn deployment mode on for a deploy, unless it is on already.

    A mode an operator turned on stays theirs. A hold left by an earlier deploy that never reached
    ``leave`` keeps its marker, so this deploy's ``leave`` ends it.

    Args:
        db (Session): Database session.
    """
    if _flag(db, DEPLOYMENT_MODE):
        return
    _set_flag(db, DEPLOYMENT_MODE, True)
    _set_flag(db, DEPLOYMENT_MODE_HELD_BY_DEPLOY, True)
    db.commit()


def leave(db: Session) -> bool:
    """Turn deployment mode off if a deploy turned it on.

    Args:
        db (Session): Database session.

    Returns:
        bool: Whether deployment mode was released.
    """
    if not _flag(db, DEPLOYMENT_MODE_HELD_BY_DEPLOY):
        return False
    _set_flag(db, DEPLOYMENT_MODE, False)
    _set_flag(db, DEPLOYMENT_MODE_HELD_BY_DEPLOY, False)
    db.commit()
    return True


def is_quiesced(status: IQuiesceStatus) -> bool:
    """Safe to deploy: deployment mode on and no net BUSY. The mode is checked too, as an admin can turn it off."""
    return status.deployment_mode and status.fl_quiesced


def wait_until_quiesced(
    session_factory: Callable[[], Session],
    wait_seconds: float,
    poll_seconds: float,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> IQuiesceStatus:
    """Poll the quiesce state until it is safe to deploy, the wait runs out, or deployment mode is turned off.

    Args:
        session_factory (Callable[[], Session]): Opens a fresh session per poll, so each read sees committed state.
        wait_seconds (float): How long to wait for the running jobs to finish.
        poll_seconds (float): Interval between reads.
        clock (Callable[[], float]): Monotonic clock, injectable for tests.
        sleep (Callable[[float], None]): Sleep function, injectable for tests.

    Returns:
        IQuiesceStatus: The last state read.
    """
    deadline = clock() + wait_seconds
    while True:
        with session_factory() as db:
            status = read_quiesce_status(db)
        # An admin who turns the mode off mid-wait lets jobs start again: waiting on would not help.
        if is_quiesced(status) or not status.deployment_mode or clock() >= deadline:
            return status
        sleep(poll_seconds)


def _summary(status: IQuiesceStatus) -> dict[str, Any]:
    return {
        "deployment_mode": status.deployment_mode,
        "quiesced": is_quiesced(status),
        "busy": [s.net for s in status.schedulers if s.status == NetStatus.BUSY],
    }


def main(argv: list[str] | None = None, session_factory: Callable[[], Session] | None = None) -> int:
    """Run one command and print its result line.

    Args:
        argv (list[str] | None): Arguments, defaulting to the process's own.
        session_factory (Callable[[], Session] | None): Session factory, defaulting to the hub database.

    Returns:
        int: 0 on success; 1 when ``enter`` could not quiesce in time.
    """
    parser = argparse.ArgumentParser(description="Quiesce FL for a Central Hub deploy (FLIP#2209).")
    commands = parser.add_subparsers(dest="command", required=True)
    enter_parser = commands.add_parser("enter", help="Turn deployment mode on and wait for no net to be BUSY.")
    enter_parser.add_argument("--wait-seconds", type=float, default=3600)
    enter_parser.add_argument("--poll-seconds", type=float, default=30)
    commands.add_parser("status", help="Report the quiesce state.")
    commands.add_parser("leave", help="Turn deployment mode off if a deploy turned it on.")
    args = parser.parse_args(argv)

    if session_factory is None:
        engine = get_engine()

        def session_factory() -> Session:
            return Session(engine)

    result: dict[str, Any] = {"command": args.command}
    if args.command == "leave":
        with session_factory() as db:
            result["released"] = leave(db)
    else:
        if args.command == "enter":
            with session_factory() as db:
                enter(db)
            status = wait_until_quiesced(session_factory, args.wait_seconds, args.poll_seconds)
        else:
            with session_factory() as db:
                status = read_quiesce_status(db)
        result |= _summary(status)

    print(RESULT_PREFIX + json.dumps(result), flush=True)
    return 1 if args.command == "enter" and not result["quiesced"] else 0


if __name__ == "__main__":
    sys.exit(main())
