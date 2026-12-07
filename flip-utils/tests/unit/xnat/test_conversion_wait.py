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

"""The wait for XNAT's DICOM-to-NIfTI conversion, and its ``flip-xnat wait-converted`` command.

The image pull counts a study as imported before XNAT has converted it, so a job started straight
after the pull runs on the studies converted so far and still succeeds (FLIP#1945). The wait must
therefore never report success on a partly converted project.
"""

import pytest

from flip.xnat import cli
from flip.xnat.client import XnatClient
from flip.xnat.enrichment import wait_for_conversion
from tests.unit.xnat.helpers import FakeResponse, FakeSession, resolvable_project_routes

CONVERTED = ["input_spleen_2.nii.gz"]
FILES_ROUTE = "/resources/NIFTI/files"


def _files(names: list[str]) -> FakeResponse:
    return FakeResponse(payload={"ResultSet": {"Result": [{"Name": name} for name in names]}})


def _client(name: str, files: list[str], flip_project_id: str | None = "flip-uuid") -> XnatClient:
    client = XnatClient(server=f"http://xnat-{name}.example", user="u", password="p")
    client._session = FakeSession(resolvable_project_routes(files, flip_project_id))  # type: ignore[assignment]
    return client


class Clock:
    """A clock that only moves when the wait sleeps, with a hook run on each sleep."""

    def __init__(self, on_sleep=None) -> None:
        self.now = 0.0
        self.sleeps = 0
        self.on_sleep = on_sleep

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds
        self.sleeps += 1
        if self.on_sleep:
            self.on_sleep(self.sleeps)


class TestWaitForConversion:
    def test_a_converted_project_returns_at_once(self):
        clock = Clock()

        converted, states = wait_for_conversion([_client("a", CONVERTED)], "flip-uuid", sleep=clock.sleep, clock=clock)

        assert converted is True
        assert clock.sleeps == 0
        assert (states[0].scans_converted, states[0].scans_total) == (2, 2)

    def test_it_waits_until_the_conversion_lands(self):
        client = _client("a", [])

        def convert_on_third_sleep(sleeps: int) -> None:
            if sleeps == 3:
                client._session.routes[FILES_ROUTE] = _files(CONVERTED)

        clock = Clock(convert_on_third_sleep)

        converted, states = wait_for_conversion([client], "flip-uuid", poll_s=10, sleep=clock.sleep, clock=clock)

        assert converted is True
        assert clock.sleeps == 3
        assert states[0].scans_converted == 2

    def test_an_unchanged_count_is_repeated_once_a_minute(self, caplog):
        """The count is logged when it changes, so a stalled conversion would otherwise print nothing."""
        clock = Clock()

        with caplog.at_level("INFO"):
            wait_for_conversion(
                [_client("a", [])], "flip-uuid", timeout_s=150, poll_s=10, sleep=clock.sleep, clock=clock
            )

        still_waiting = [r.getMessage() for r in caplog.records if r.getMessage().startswith("Still waiting")]
        assert [m.split(":")[0] for m in still_waiting] == [
            "Still waiting after 60 s of 150 s",
            "Still waiting after 120 s of 150 s",
        ]
        assert "0/2 scan(s) converted" in still_waiting[0]

    def test_a_resource_holding_only_other_files_is_not_converted(self):
        clock = Clock()

        converted, states = wait_for_conversion(
            [_client("a", ["labels.json"])], "flip-uuid", timeout_s=30, poll_s=10, sleep=clock.sleep, clock=clock
        )

        assert converted is False
        assert (states[0].scans_converted, states[0].scans_total) == (0, 2)

    def test_a_timeout_reports_what_is_still_missing(self):
        clock = Clock()

        converted, states = wait_for_conversion(
            [_client("a", [])], "flip-uuid", timeout_s=30, poll_s=10, sleep=clock.sleep, clock=clock
        )

        assert converted is False
        assert clock.sleeps == 3
        assert "0/2 scan(s) converted" in states[0].render()

    def test_one_unconverted_trust_holds_the_whole_roster_back(self):
        clock = Clock()

        converted, states = wait_for_conversion(
            [_client("a", CONVERTED), _client("b", [])],
            "flip-uuid",
            timeout_s=20,
            poll_s=10,
            sleep=clock.sleep,
            clock=clock,
        )

        assert converted is False
        assert [state.converted for state in states] == [True, False]

    def test_a_trust_without_the_project_is_left_out(self):
        clock = Clock()

        converted, states = wait_for_conversion(
            [_client("a", CONVERTED), _client("b", [], flip_project_id=None)],
            "flip-uuid",
            sleep=clock.sleep,
            clock=clock,
        )

        assert converted is True
        assert states[1].absent is True

    def test_no_trust_holding_the_project_is_not_success(self):
        clock = Clock()

        converted, _ = wait_for_conversion(
            [_client("a", [], flip_project_id=None)],
            "flip-uuid",
            timeout_s=20,
            poll_s=10,
            sleep=clock.sleep,
            clock=clock,
        )

        assert converted is False

    def test_a_failed_poll_is_retried(self):
        client = _client("a", CONVERTED)
        client._session.routes = {"/data/projects": FakeResponse(status_code=503, text="busy")}

        def recover(sleeps: int) -> None:
            client._session.routes = resolvable_project_routes(CONVERTED)

        clock = Clock(recover)

        converted, states = wait_for_conversion([client], "flip-uuid", poll_s=10, sleep=clock.sleep, clock=clock)

        assert converted is True
        assert clock.sleeps == 1
        assert states[0].error is None

    def test_a_converted_scan_is_not_asked_about_again(self):
        client = _client("a", CONVERTED)
        clock = Clock()

        wait_for_conversion(
            [client, _client("b", [])], "flip-uuid", timeout_s=30, poll_s=10, sleep=clock.sleep, clock=clock
        )

        assert sum(FILES_ROUTE in url for url in client._session.gets) == 2


class TestWaitConvertedCommand:
    @pytest.fixture(autouse=True)
    def _no_real_sleep(self, monkeypatch):
        clock = Clock()
        monkeypatch.setattr("flip.xnat.enrichment.time.sleep", clock.sleep)
        monkeypatch.setattr("flip.xnat.enrichment.time.monotonic", clock)

    def _stub_urls(self, monkeypatch, **files_by_url: list[str]) -> None:
        original = XnatClient.__init__

        def init(self, server, user, password, **kwargs):
            original(self, server, user, password, **kwargs)
            self._session = FakeSession(resolvable_project_routes(files_by_url[server.rsplit("/", 1)[-1]]))

        monkeypatch.setattr(XnatClient, "__init__", init)
        monkeypatch.setenv("XNAT_USER", "u")
        monkeypatch.setenv("XNAT_PASS", "p")

    def test_a_converted_roster_exits_zero(self, monkeypatch, capsys):
        self._stub_urls(monkeypatch, a=CONVERTED, b=CONVERTED)

        code = cli.main(
            ["wait-converted", "--flip-project-id", "flip-uuid", "--xnat-url", "http://a", "--xnat-url", "http://b"]
        )

        assert code == 0
        assert capsys.readouterr().out.count("2/2 scan(s) converted") == 2

    def test_a_timeout_exits_one_and_names_the_trust_that_is_behind(self, monkeypatch, capsys):
        self._stub_urls(monkeypatch, a=CONVERTED, b=[])

        code = cli.main(
            ["wait-converted", "--flip-project-id", "flip-uuid", "--xnat-url", "http://a", "--xnat-url", "http://b"]
            + ["--timeout", "30", "--poll", "10"]
        )

        captured = capsys.readouterr()
        assert code == 1
        assert "http://b: 0/2 scan(s) converted" in captured.out
        assert "did not finish within 30 s" in captured.err

    def test_no_visible_project_anywhere_points_at_the_account(self, monkeypatch, capsys):
        """XNAT lists only the projects an account may read, so the wrong login looks like no project."""
        original = XnatClient.__init__

        def init(self, server, user, password, **kwargs):
            original(self, server, user, password, **kwargs)
            self._session = FakeSession(resolvable_project_routes([], flip_project_id=None))

        monkeypatch.setattr(XnatClient, "__init__", init)
        monkeypatch.setenv("XNAT_USER", "u")
        monkeypatch.setenv("XNAT_PASS", "p")

        code = cli.main(
            [
                "wait-converted",
                "--flip-project-id",
                "flip-uuid",
                "--xnat-url",
                "http://a",
                "--timeout",
                "20",
                "--poll",
                "10",
            ]
        )

        captured = capsys.readouterr()
        assert code == 1
        assert "that this account can see" in captured.out
        assert "XNAT account" in captured.err

    def test_a_url_without_credentials_in_the_environment_exits_one(self, monkeypatch, capsys):
        monkeypatch.delenv("XNAT_USER", raising=False)
        monkeypatch.delenv("XNAT_PASS", raising=False)

        code = cli.main(["wait-converted", "--flip-project-id", "flip-uuid", "--xnat-url", "http://a"])

        assert code == 1
        assert "XNAT_USER and XNAT_PASS" in capsys.readouterr().err
