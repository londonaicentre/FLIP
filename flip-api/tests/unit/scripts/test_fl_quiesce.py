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

"""The deploy's own FL quiesce (FLIP#2209): who owns deployment mode, and the bounded wait."""

import json
from unittest.mock import MagicMock, patch

import pytest
from sqlmodel import Session

from flip_api.db.models.main_models import SiteConfig
from flip_api.domain.interfaces.fl import IQuiesceStatus, ISchedulerStatus
from flip_api.domain.schemas.status import NetStatus
from flip_api.scripts import fl_quiesce
from flip_api.utils.site_manager import DEPLOYMENT_MODE_HELD_BY_DEPLOY


def fake_session(**flags: bool) -> MagicMock:
    """A Session whose get/add read and write a dict of SiteConfig rows: the calls the hold makes."""
    rows = {key: SiteConfig(key=key, value=value) for key, value in flags.items()}
    db = MagicMock(spec=Session)
    db.get.side_effect = lambda _model, key: rows.get(key)
    db.add.side_effect = lambda row: rows.__setitem__(row.key, row)
    db.__enter__.return_value = db
    db.rows = rows
    return db


def flag(db: MagicMock, key: str) -> bool:
    row = db.rows.get(key)
    return bool(row and row.value)


MODE, HELD = fl_quiesce.DEPLOYMENT_MODE, DEPLOYMENT_MODE_HELD_BY_DEPLOY


def status(deployment_mode: bool, *busy: str) -> IQuiesceStatus:
    schedulers = [ISchedulerStatus(net=net, status=NetStatus.BUSY) for net in busy]
    schedulers.append(ISchedulerStatus(net="net-idle", status=NetStatus.AVAILABLE))
    return IQuiesceStatus(deployment_mode=deployment_mode, fl_quiesced=not busy, schedulers=schedulers)


class TestHold:
    def test_a_deploy_releases_only_the_mode_it_turned_on(self) -> None:
        db = fake_session()
        fl_quiesce.enter(db)
        assert flag(db, MODE)
        assert flag(db, HELD)
        assert fl_quiesce.leave(db) is True
        assert not flag(db, MODE)
        assert not flag(db, HELD)

    def test_an_operators_maintenance_window_is_left_alone(self) -> None:
        db = fake_session(**{MODE: True})
        fl_quiesce.enter(db)
        db.commit.assert_not_called()
        assert fl_quiesce.leave(db) is False
        assert flag(db, MODE)

    def test_a_hold_left_by_an_earlier_deploy_is_released(self) -> None:
        db = fake_session(**{MODE: True, HELD: True})
        fl_quiesce.enter(db)
        assert fl_quiesce.leave(db) is True
        assert not flag(db, MODE)

    def test_leave_without_enter_changes_nothing(self) -> None:
        db = fake_session(**{MODE: False})
        assert fl_quiesce.leave(db) is False
        db.commit.assert_not_called()


class TestWait:
    @staticmethod
    def run(states: list[IQuiesceStatus], wait_seconds: float) -> tuple[IQuiesceStatus, list[float]]:
        now = [0.0]
        slept: list[float] = []

        def sleep(seconds: float) -> None:
            slept.append(seconds)
            now[0] += seconds

        with patch.object(fl_quiesce, "read_quiesce_status", side_effect=states):
            result = fl_quiesce.wait_until_quiesced(fake_session, wait_seconds, 30, clock=lambda: now[0], sleep=sleep)
        return result, slept

    def test_returns_as_soon_as_no_net_is_busy(self) -> None:
        result, slept = self.run([status(True, "net-1"), status(True)], wait_seconds=600)
        assert fl_quiesce.is_quiesced(result)
        assert slept == [30]

    def test_gives_up_at_the_deadline_with_the_last_state(self) -> None:
        result, slept = self.run([status(True, "net-1")] * 3, wait_seconds=60)
        assert result.schedulers[0].net == "net-1"
        assert not fl_quiesce.is_quiesced(result)
        assert slept == [30, 30]

    def test_stops_waiting_once_an_admin_turned_the_mode_off(self) -> None:
        result, slept = self.run([status(False, "net-1")], wait_seconds=600)
        assert not fl_quiesce.is_quiesced(result)
        assert not result.deployment_mode
        assert slept == []


class TestMain:
    @staticmethod
    def result_line(capsys: pytest.CaptureFixture[str]) -> dict:
        (line,) = capsys.readouterr().out.splitlines()
        assert line.startswith(fl_quiesce.RESULT_PREFIX)
        return json.loads(line.removeprefix(fl_quiesce.RESULT_PREFIX))

    def test_enter_reports_a_quiesced_hub(self, capsys: pytest.CaptureFixture[str]) -> None:
        db = fake_session()
        with patch.object(fl_quiesce, "read_quiesce_status", return_value=status(True)):
            code = fl_quiesce.main(["enter", "--wait-seconds", "0"], session_factory=lambda: db)
        assert code == 0
        assert self.result_line(capsys) == {"command": "enter", "deployment_mode": True, "quiesced": True, "busy": []}
        assert flag(db, HELD)

    def test_enter_names_the_busy_nets_when_time_runs_out(self, capsys: pytest.CaptureFixture[str]) -> None:
        with patch.object(fl_quiesce, "read_quiesce_status", return_value=status(True, "net-2")):
            code = fl_quiesce.main(["enter", "--wait-seconds", "0"], session_factory=fake_session)
        assert code == 1
        assert self.result_line(capsys) == {
            "command": "enter",
            "deployment_mode": True,
            "quiesced": False,
            "busy": ["net-2"],
        }

    def test_leave_reports_whether_it_released(self, capsys: pytest.CaptureFixture[str]) -> None:
        db = fake_session(**{MODE: True, HELD: True})
        assert fl_quiesce.main(["leave"], session_factory=lambda: db) == 0
        assert self.result_line(capsys) == {"command": "leave", "released": True}

    def test_status_changes_nothing(self, capsys: pytest.CaptureFixture[str]) -> None:
        db = fake_session()
        with patch.object(fl_quiesce, "read_quiesce_status", return_value=status(False)):
            assert fl_quiesce.main(["status"], session_factory=lambda: db) == 0
        assert self.result_line(capsys)["quiesced"] is False
        db.commit.assert_not_called()
