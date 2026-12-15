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

"""Unit tests for the smoke's wait for XNAT's DICOM-to-NIfTI conversion (FLIP#1945)."""

from types import SimpleNamespace
from typing import Any

import pytest
import requests

from tests import xnat_nifti_wait
from tests.xnat_nifti_wait import wait_for_conversion

FLIP_PROJECT = "flip-uuid"
GSTT = "http://gstt"
KCH = "http://kch"


class FakeXnat:
    """Stands in for the session: each XNAT holds scans, and ``converted`` says which have their image."""

    def __init__(self, scans: dict[str, list[str]], converted: set[str] | None = None) -> None:
        self.scans = scans
        self.converted = converted or set()
        self.down: set[str] = set()

    def get(self, url: str, timeout: int) -> Any:
        base = next(b for b in (GSTT, KCH) if url.startswith(b))
        path = url[len(base) :].removesuffix("?format=json")
        if base in self.down:
            raise requests.exceptions.ConnectionError("refused")
        if path == "/data/projects":
            rows = [{"ID": "P1", "secondary_ID": FLIP_PROJECT}] if base in self.scans else []
        elif path == "/data/projects/P1/experiments":
            rows = [{"ID": "E1"}]
        elif path == "/data/experiments/E1/scans":
            rows = [{"URI": f"/data/experiments/E1/scans/{scan}"} for scan in self.scans[base]]
        else:
            scan = path.split("/")[5]
            if f"{base}/{scan}" not in self.converted:
                return SimpleNamespace(status_code=404)
            rows = [{"Name": "input_1.nii.gz"}]

        body = {"ResultSet": {"Result": rows}}
        return SimpleNamespace(status_code=200, raise_for_status=lambda: None, json=lambda: body)


class Clock:
    """A clock that each sleep advances, with a hook run on every sleep."""

    def __init__(self, on_sleep: Any = None) -> None:
        self.now = 0.0
        self.sleeps = 0
        self.on_sleep = on_sleep

    def sleep(self, seconds: float) -> None:
        self.now += seconds
        self.sleeps += 1
        if self.on_sleep:
            self.on_sleep()

    def __call__(self) -> float:
        return self.now


def _wait(xnat: FakeXnat, clock: Clock, urls: tuple[str, ...] = (GSTT, KCH), timeout_s: float = 60) -> bool:
    return wait_for_conversion(xnat, list(urls), FLIP_PROJECT, timeout_s, sleep=clock.sleep, clock=clock)  # type: ignore[arg-type]


def test_it_returns_at_once_when_every_scan_is_converted() -> None:
    xnat = FakeXnat({GSTT: ["1"], KCH: ["1", "2"]}, {f"{GSTT}/1", f"{KCH}/1", f"{KCH}/2"})
    clock = Clock()

    assert _wait(xnat, clock)
    assert clock.sleeps == 0


def test_it_holds_until_the_last_scan_is_converted() -> None:
    xnat = FakeXnat({GSTT: ["1"], KCH: ["1", "2"]}, {f"{GSTT}/1", f"{KCH}/1"})
    clock = Clock()

    def convert_on_the_second_sleep() -> None:
        if clock.sleeps == 2:
            xnat.converted.add(f"{KCH}/2")

    clock.on_sleep = convert_on_the_second_sleep

    assert _wait(xnat, clock)
    assert clock.sleeps == 2


def test_it_fails_when_a_scan_is_still_unconverted_at_the_timeout() -> None:
    xnat = FakeXnat({GSTT: ["1"], KCH: ["1"]}, {f"{GSTT}/1"})

    assert not _wait(xnat, Clock())


def test_an_xnat_without_the_project_is_left_out() -> None:
    xnat = FakeXnat({GSTT: ["1"]}, {f"{GSTT}/1"})

    assert _wait(xnat, Clock())


def test_it_fails_and_names_the_account_when_no_xnat_shows_the_project(capsys: pytest.CaptureFixture[str]) -> None:
    assert not _wait(FakeXnat({}), Clock())
    assert "XNAT_SERVICE_USER" in capsys.readouterr().out


def test_a_project_with_no_scans_yet_is_not_converted() -> None:
    assert not _wait(FakeXnat({GSTT: []}), Clock(), urls=(GSTT,))


def test_a_failed_request_is_retried_at_the_next_poll() -> None:
    xnat = FakeXnat({GSTT: ["1"]}, {f"{GSTT}/1"})
    xnat.down.add(GSTT)
    clock = Clock(on_sleep=xnat.down.clear)

    assert _wait(xnat, clock, urls=(GSTT,))
    assert clock.sleeps == 1


def test_main_needs_the_xnat_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("XNAT_USER", raising=False)
    monkeypatch.delenv("XNAT_PASS", raising=False)

    assert xnat_nifti_wait.main(["--flip-project-id", FLIP_PROJECT, "--timeout", "1", "--xnat-url", GSTT]) == 1
