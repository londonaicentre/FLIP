# Copyright (c) 2026 Guy's and St Thomas' NHS Foundation Trust & King's College London
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Unit tests for the demo-video recorder's credential fallback, app-file listing, tutorial copy, frame timing and
workspace reset."""

import json
import os
from contextlib import nullcontext
from pathlib import Path
from urllib.parse import quote

import pytest
import requests

from flip_api.db.models.user_models import RoleRef
from flip_api.domain.schemas.projects import ProjectDetails
from flip_api.utils import constants
from tests import demo_recorder, demo_video, seed_demo_projects
from tests.demo_recorder import FrameSink
from tests.demo_segments import Persona, strip_licence_header
from tests.demo_video import (
    APPS,
    REPO_ROOT,
    app_files_for,
    check_reused_project_matches_profile,
    reset_researcher_workspace,
    resolve_trust_admin,
    resolve_ui_credentials,
    trust_admin_of,
)
from tests.e2e_smoke import TUTORIALS, SmokeFailure, describe_tutorial

CREDENTIAL_VARS = [
    "DEMO_RESEARCHER_EMAIL",
    "DEMO_RESEARCHER_PASSWORD",
    "DEMO_ADMIN_EMAIL",
    "DEMO_ADMIN_PASSWORD",
    "DEMO_TRUST_ADMIN_EMAIL",
    "DEMO_TRUST_ADMIN_PASSWORD",
    "ADMIN_USER_PASSWORD",
]


@pytest.fixture(autouse=True)
def _clear_credential_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in CREDENTIAL_VARS:
        monkeypatch.delenv(var, raising=False)


RESEARCHER_ENV = {
    "DEMO_RESEARCHER_EMAIL": "researcher@example.com",
    "DEMO_RESEARCHER_PASSWORD": "researcher-pw",  # pragma: allowlist secret
}
ADMIN_ENV = {"DEMO_ADMIN_EMAIL": "admin@example.com", "DEMO_ADMIN_PASSWORD": "admin-pw"}  # pragma: allowlist secret
WELL_KNOWN = (constants.ADMIN_EMAIL_1, "well-known-pw")


@pytest.mark.parametrize(
    ("env", "expected_researcher", "expected_admin", "expected_fallback"),
    [
        (
            {**RESEARCHER_ENV, **ADMIN_ENV},
            ("researcher@example.com", "researcher-pw"),
            ("admin@example.com", "admin-pw"),
            [],
        ),
        (
            {**ADMIN_ENV, "ADMIN_USER_PASSWORD": "well-known-pw"},  # pragma: allowlist secret
            WELL_KNOWN,
            ("admin@example.com", "admin-pw"),
            ["researcher"],
        ),
        (
            {**RESEARCHER_ENV, "ADMIN_USER_PASSWORD": "well-known-pw"},  # pragma: allowlist secret
            ("researcher@example.com", "researcher-pw"),
            WELL_KNOWN,
            ["admin"],
        ),
        # An email without its password (or vice versa) must not half-configure a persona.
        (
            {
                "DEMO_RESEARCHER_EMAIL": "researcher@example.com",
                "DEMO_ADMIN_PASSWORD": "admin-pw",  # pragma: allowlist secret
                "ADMIN_USER_PASSWORD": "well-known-pw",  # pragma: allowlist secret
            },
            WELL_KNOWN,
            WELL_KNOWN,
            ["researcher", "admin"],
        ),
    ],
    ids=["fully-configured", "no-researcher", "no-admin", "partial"],
)
def test_resolve_ui_credentials(
    monkeypatch: pytest.MonkeyPatch, env, expected_researcher, expected_admin, expected_fallback
) -> None:
    for var, value in env.items():
        monkeypatch.setenv(var, value)

    researcher, admin, fallback_roles = resolve_ui_credentials()

    assert researcher == expected_researcher
    assert admin == expected_admin
    assert fallback_roles == expected_fallback


def test_no_usable_credentials_raises() -> None:
    with pytest.raises(SmokeFailure, match="No usable UI credentials"):
        resolve_ui_credentials()


def test_app_files_filters_hidden_pyc_and_blacklisted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BLACKLISTED_MODEL_FILES", "server_app.py, strategy.py")
    for name in ("client_app.py", "config.json", "server_app.py", ".hidden", "cached.pyc"):
        (tmp_path / name).write_text("content")
    (tmp_path / "subdir").mkdir()

    assert app_files_for(tmp_path) == ["client_app.py", "config.json"]


def test_app_files_empty_dir_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BLACKLISTED_MODEL_FILES", "")
    with pytest.raises(SmokeFailure, match="No uploadable app files"):
        app_files_for(tmp_path)


APP_BACKENDS = [(app, backend) for app, profile in sorted(APPS.items()) for backend in sorted(profile["backends"])]


@pytest.mark.parametrize(("app", "backend"), APP_BACKENDS)
def test_every_recorded_app_resolves_to_a_known_tutorial(app: str, backend: str) -> None:
    """The recorder takes its project description from e2e_smoke's TUTORIALS, keyed off the app path.

    That key is a directory name in another tree (``fl-tutorials/``), so moving or renaming a tutorial
    would silently drop the recording to ``describe_tutorial``'s generic fallback — a demo video whose
    projects list reads "Training the ... application across the participating trusts' data." Pin the
    resolution instead of trusting it, and pin the description against the cap it is posted through.
    """
    app_dir = REPO_ROOT / APPS[app]["backends"][backend]["app_dir"]
    tutorial_dir = app_dir.parent.name

    assert tutorial_dir in TUTORIALS, (
        f"{app}/{backend} points at {tutorial_dir!r}, which TUTORIALS does not describe: the recording "
        "would fall back to generic copy"
    )
    copy = describe_tutorial(app_dir)
    assert copy is TUTORIALS[tutorial_dir]
    ProjectDetails(name=APPS[app]["project_name"], description=copy.task)


# ---------------------------------------------------------------------------------------------
# check_reused_project_matches_profile: a resumed project's has_imaging must agree with --app.
# ---------------------------------------------------------------------------------------------


def _stub_project_has_imaging(monkeypatch: pytest.MonkeyPatch, value: bool) -> None:
    monkeypatch.setattr(demo_video.e2e_smoke, "project_has_imaging", lambda client, headers, project_id: value)


@pytest.mark.parametrize(
    ("app", "project_imaging"), [("xray", True), ("spleen", True), ("prostate", True), ("ehr", False)]
)
def test_reused_project_matching_its_profile_passes(monkeypatch: pytest.MonkeyPatch, app: str, project_imaging: bool):
    _stub_project_has_imaging(monkeypatch, project_imaging)
    check_reused_project_matches_profile(requests.Session(), {}, "proj-1", app, APPS[app])  # no raise


def test_resuming_an_ehr_project_under_the_default_xray_profile_is_refused(monkeypatch: pytest.MonkeyPatch):
    """The trap the guard exists for: --app defaults to xray, so a bare --project-id resume of an EHR
    project would wait on an imaging import that never starts. Fail up front, naming the fix."""
    _stub_project_has_imaging(monkeypatch, False)
    with pytest.raises(SmokeFailure, match=r"has_imaging=false.*--app xray records a imaging study.*pass --app ehr"):
        check_reused_project_matches_profile(requests.Session(), {}, "proj-1", "xray", APPS["xray"])


def test_resuming_an_imaging_project_under_the_ehr_profile_is_refused(monkeypatch: pytest.MonkeyPatch):
    """The inverse would skip the imaging wait and upload the EHR app onto an imaging project."""
    _stub_project_has_imaging(monkeypatch, True)
    match = r"has_imaging=true.*tabular-only study.*pass --app prostate / spleen / xray"
    with pytest.raises(SmokeFailure, match=match):
        check_reused_project_matches_profile(requests.Session(), {}, "proj-1", "ehr", APPS["ehr"])


def test_licence_header_is_stripped_from_the_on_camera_query() -> None:
    sql = "-- Copyright (c) 2026\n-- Licensed under Apache\n\nSELECT 1\n-- trailing note\nFROM x"

    assert strip_licence_header(sql) == "SELECT 1\n-- trailing note\nFROM x"


def test_each_frame_is_held_until_the_next_and_the_last_until_the_stop(tmp_path: Path) -> None:
    sink = FrameSink(tmp_path)
    # Chromium's frame clock runs far from ours: only the differences between its timestamps count.
    for ts, arrival in [(500_000.0, 1_000.0), (500_040.0, 1_045.0), (502_040.0, 3_050.0)]:
        sink.frames.append({"file": f"{len(sink.frames):06d}.jpg", "ts": ts, "arrival": arrival})

    lines = sink.write_concat(stop_ms=9_050.0).read_text().splitlines()

    assert lines == [
        "file '000000.jpg'",
        "duration 0.0400",
        "file '000001.jpg'",
        "duration 2.0000",
        "file '000002.jpg'",
        "duration 6.0000",
        # The concat demuxer only honours the last duration when the last file is repeated.
        "file '000002.jpg'",
    ]


RESEARCHER = Persona("flip-demo-researcher@example.com", "pw", role="researcher")
RESEARCHER_ID = "11111111-1111-1111-1111-111111111111"
SOMEONE_ELSE = "22222222-2222-2222-2222-222222222222"
TRUSTS = [{"id": "t1", "code": "GSTT"}]


def _response(body=None, status: int = 200) -> requests.Response:
    response = requests.Response()
    response.status_code = status
    if body is not None:
        response._content = json.dumps(body).encode()
    return response


class FakeHub(requests.Session):
    """Paged GETs answered from a path→pages table; every DELETE is recorded."""

    def __init__(self, pages: dict[str, list[list[dict]]]) -> None:
        super().__init__()
        self.pages = pages
        self.deleted: list[str] = []
        self.seeded: list[tuple] = []

    def paged_get(self, client, path: str, headers) -> requests.Response:  # signature of tests.e2e_smoke._get
        prefix, _, query = path.partition("&pageNumber=")
        page = int(query.split("&")[0])
        rows = self.pages[prefix]
        return _response({"data": rows[page - 1], "totalPages": len(rows)})

    def delete(self, url, **kwargs) -> requests.Response:
        self.deleted.append(str(url).rsplit("/", 1)[-1])
        return _response(status=204)


def _hub(monkeypatch: pytest.MonkeyPatch, users: list[list[dict]], projects: list[list[dict]]) -> FakeHub:
    hub = FakeHub(
        {
            f"/users?search={quote(RESEARCHER.email)}": users,
            f"/projects?owner={RESEARCHER_ID}": projects,
        }
    )
    monkeypatch.setattr(seed_demo_projects, "_get", hub.paged_get)
    monkeypatch.setattr(demo_video, "sign_in_headers", lambda persona: {"authorization": f"Bearer {persona.email}"})
    monkeypatch.setattr(
        seed_demo_projects,
        "seed_catalogue",
        lambda client, headers, trusts, entries, owner: hub.seeded.append((trusts, owner)),
    )
    return hub


def test_workspace_reset_deletes_only_the_demo_researchers_own_projects(monkeypatch: pytest.MonkeyPatch) -> None:
    hub = _hub(
        monkeypatch,
        users=[[{"id": SOMEONE_ELSE, "email": "flip-demo-researcher@example.com.other"}],
               [{"id": RESEARCHER_ID, "email": "FLIP-Demo-Researcher@example.com"}]],
        projects=[[{"id": "p1", "ownerId": RESEARCHER_ID}, {"id": "shared", "ownerId": SOMEONE_ELSE}],
                  [{"id": "p2", "ownerId": RESEARCHER_ID}]],
    )  # fmt: skip

    assert reset_researcher_workspace(hub, {}, RESEARCHER, TRUSTS) == 2
    assert hub.deleted == ["p1", "p2"]


def test_workspace_reset_keeps_the_researchers_catalogue(monkeypatch: pytest.MonkeyPatch) -> None:
    catalogue_name = seed_demo_projects.CATALOGUE[0]["name"]
    hub = _hub(
        monkeypatch,
        users=[[{"id": RESEARCHER_ID, "email": RESEARCHER.email}]],
        projects=[[{"id": "take", "name": "Last take", "ownerId": RESEARCHER_ID},
                   {"id": "catalogue", "name": catalogue_name, "ownerId": RESEARCHER_ID}]],
    )  # fmt: skip

    assert reset_researcher_workspace(hub, {}, RESEARCHER, TRUSTS) == 1
    assert hub.deleted == ["take"]


def test_workspace_reset_seeds_the_catalogue_as_the_researcher(monkeypatch: pytest.MonkeyPatch) -> None:
    hub = _hub(monkeypatch, users=[[{"id": RESEARCHER_ID, "email": RESEARCHER.email}]], projects=[[]])

    reset_researcher_workspace(hub, {}, RESEARCHER, TRUSTS)

    owner = seed_demo_projects.Owner(RESEARCHER_ID, {"authorization": f"Bearer {RESEARCHER.email}"})
    assert hub.seeded == [(TRUSTS, owner)]


def test_workspace_reset_never_runs_for_the_fallback_admin(monkeypatch: pytest.MonkeyPatch) -> None:
    hub = _hub(monkeypatch, users=[[]], projects=[[{"id": "admins-project", "ownerId": RESEARCHER_ID}]])
    fallback = Persona(constants.ADMIN_EMAIL_1, "pw", role="researcher", fallback=True)

    assert reset_researcher_workspace(hub, {}, fallback, TRUSTS) == 0
    assert hub.deleted == []
    assert hub.seeded == []


def test_workspace_reset_refuses_an_unknown_demo_researcher(monkeypatch: pytest.MonkeyPatch) -> None:
    hub = _hub(monkeypatch, users=[[{"id": SOMEONE_ELSE, "email": "someone@example.com"}]], projects=[[]])

    with pytest.raises(SmokeFailure, match="make demo-users"):
        reset_researcher_workspace(hub, {}, RESEARCHER, TRUSTS)
    assert hub.deleted == []
    assert hub.seeded == []


def test_workspace_reset_is_on_by_default_and_can_be_kept() -> None:
    assert demo_video.parse_args([]).keep_workspace is False
    assert demo_video.parse_args(["--keep-workspace"]).keep_workspace is True


def test_the_encode_is_capped_and_writes_the_take(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr(demo_recorder.subprocess, "run", lambda cmd, **kwargs: calls.append(cmd))
    rec = demo_recorder.Take(page=None, frames_dir=tmp_path, scale=2)  # type: ignore[arg-type]
    rec.sink.frames.append({"file": "000000.jpg", "ts": 0.0, "arrival": 0.0})

    out = rec.encode(tmp_path / "segments" / "01-create-project.mp4")

    (cmd,) = calls
    # Uncapped, x264 at 4K reached 5.5 GB on the 32-core dev box.
    assert cmd[cmd.index("-threads") + 1] == str(demo_recorder.ENCODE_THREADS)
    assert cmd[cmd.index("-rc-lookahead") + 1] == "20"
    assert "scale=3024:1700" in cmd[cmd.index("-vf") + 1]
    assert cmd[-1] == str(out.resolve())


def test_the_take_is_recorded_at_the_macbook_window_by_default() -> None:
    args = demo_video.parse_args([])

    assert (args.viewport, args.video_scale) == ((1512, 850), 2)


def test_a_viewport_can_be_chosen_and_is_encoded_at_its_size(tmp_path: Path) -> None:
    args = demo_video.parse_args(["--viewport", "1280x800", "--video-scale", "3"])
    rec = demo_recorder.Take(page=None, frames_dir=tmp_path, scale=args.video_scale, viewport=args.viewport)  # type: ignore[arg-type]

    assert (rec.width, rec.height) == (3840, 2400)


@pytest.mark.parametrize("value", ["1512", "1512x", "x850", "1511x850", "1512x851", "wide"])
def test_a_viewport_h264_cannot_encode_is_refused(value: str) -> None:
    with pytest.raises(SystemExit):
        demo_video.parse_args(["--viewport", value])


def test_a_take_with_no_frames_is_refused(tmp_path: Path) -> None:
    rec = demo_recorder.Take(page=None, frames_dir=tmp_path, scale=1)  # type: ignore[arg-type]

    with pytest.raises(RuntimeError, match="no frames"):
        rec.encode(tmp_path / "out.mp4")


class FakeClock:
    """Stands in for ``demo_video.time``: sleeping advances the clock instantly."""

    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class FakeXnat(requests.Session):
    """Answers XNAT GETs by URL fragment; container listings come from a script, one per poll."""

    def __init__(self, container_polls: list) -> None:
        super().__init__()
        self.container_polls = container_polls
        self.calls: list[tuple[str, str]] = []

    def get(self, url, **kwargs) -> requests.Response:
        url = str(url)
        self.calls.append(("GET", url))
        if url.endswith("/containers"):
            poll = self.container_polls.pop(0) if len(self.container_polls) > 1 else self.container_polls[0]
            if isinstance(poll, Exception):
                raise poll
            return _response([{"status": status} for status in poll])
        if "/data/projects?" in url:
            return _response({"ResultSet": {"Result": [{"ID": "xp1", "secondary_ID": "flip-1"}]}})
        if "/experiments?" in url:
            return _response({"ResultSet": {"Result": [{"ID": "XNAT_E1"}]}})
        return _response({"ResultSet": {"Result": []}})  # assessors

    def delete(self, url, **kwargs) -> requests.Response:
        self.calls.append(("DELETE", str(url)))
        return _response()


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> FakeClock:
    fake = FakeClock()
    monkeypatch.setattr(demo_video, "time", fake)
    return fake


def _container_polls(xnat: FakeXnat) -> int:
    return sum(1 for _, url in xnat.calls if url.endswith("/containers"))


def test_the_xnat_wait_returns_once_the_project_conversions_drain(clock: FakeClock) -> None:
    xnat = FakeXnat([["Created", "Finalizing", "Complete"], ["Finalizing", "Complete"], ["Complete", "Failed"]])

    demo_video.wait_for_xnat_conversions(xnat, "http://xnat", "xp1", poll_s=10)

    assert _container_polls(xnat) == 3
    assert ("GET", "http://xnat/xapi/projects/xp1/containers") in xnat.calls


def test_a_stalled_container_queue_does_not_hold_the_take(clock: FakeClock, capsys) -> None:
    # A finalize stall leaves jobs in Finalizing for good.
    xnat = FakeXnat([["Finalizing"] * 14])

    demo_video.wait_for_xnat_conversions(xnat, "http://xnat", "xp1", timeout_s=900, stall_s=90, poll_s=10)

    assert 90 <= clock.now < 900
    assert "unchanged for 90s" in capsys.readouterr().out


def test_a_queue_still_moving_at_the_timeout_is_recorded_anyway(clock: FakeClock, capsys) -> None:
    xnat = FakeXnat([["Created"] * n for n in range(300, 0, -1)])

    demo_video.wait_for_xnat_conversions(xnat, "http://xnat", "xp1", timeout_s=120, stall_s=90, poll_s=10)

    assert clock.now == 120
    assert "still running after 120s" in capsys.readouterr().out


def test_container_query_errors_are_retried_not_taken_for_a_stall(clock: FakeClock) -> None:
    xnat = FakeXnat([requests.exceptions.ConnectionError()] * 12 + [[]])

    demo_video.wait_for_xnat_conversions(xnat, "http://xnat", "xp1", timeout_s=900, stall_s=90, poll_s=10)

    assert clock.now == 120  # twelve failed polls, then the empty queue
    assert _container_polls(xnat) == 13


def test_xnat_sessions_are_cleared_after_the_last_poll(clock: FakeClock, monkeypatch: pytest.MonkeyPatch) -> None:
    # Any request after the sweep opens a session, which the browser's login then makes "2 sessions from one IP".
    xnat = FakeXnat([["Created"], []])
    monkeypatch.setattr(demo_video.requests, "Session", lambda: xnat)

    resolved = demo_video.resolve_xnat_ids("http://xnat", "admin", "pw", "flip-1")

    assert resolved == {"project": "xp1", "experiment": "XNAT_E1", "has_segmentation": ""}
    assert xnat.calls[-1] == ("DELETE", "http://xnat/xapi/users/active/admin")
    assert _container_polls(xnat) == 2


def test_workspace_reset_spares_kept_projects(monkeypatch: pytest.MonkeyPatch) -> None:
    hub = _hub(
        monkeypatch,
        users=[[{"id": RESEARCHER_ID, "email": RESEARCHER.email}]],
        projects=[[{"id": "old-take", "ownerId": RESEARCHER_ID}, {"id": "monai-label", "ownerId": RESEARCHER_ID}]],
    )

    assert reset_researcher_workspace(hub, {}, RESEARCHER, TRUSTS, keep=["monai-label"]) == 1
    assert hub.deleted == ["old-take"]


def test_keep_project_is_repeatable() -> None:
    assert demo_video.parse_args([]).keep_project == []
    assert demo_video.parse_args(["--keep-project", "a", "--keep-project", "b"]).keep_project == ["a", "b"]


def test_trust_admin_used_when_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEMO_TRUST_ADMIN_EMAIL", "trust-admin@example.com")
    monkeypatch.setenv("DEMO_TRUST_ADMIN_PASSWORD", "trust-admin-pw")
    assert resolve_trust_admin() == Persona("trust-admin@example.com", "trust-admin-pw", role="trust admin")


def test_missing_trust_admin_leaves_the_approval_to_the_admin(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEMO_TRUST_ADMIN_EMAIL", "trust-admin@example.com")
    assert resolve_trust_admin() is None


@pytest.mark.parametrize("segment_fails", [False, True])
def test_trust_admin_grant_is_revoked_after_the_segment(monkeypatch: pytest.MonkeyPatch, segment_fails: bool) -> None:
    """Held past the segment, the grant would refuse every admin approval at that trust on the shared stack."""
    posts: list[tuple[str, dict]] = []

    def post(client, path, body, headers):
        posts.append((path, body))
        return _response()

    monkeypatch.setattr(seed_demo_projects, "find_user_id", lambda client, headers, email: RESEARCHER_ID)
    monkeypatch.setattr(demo_video.e2e_smoke, "_post", post)
    persona = Persona("trust-admin@example.com", "pw", role="trust admin")
    trust = {"id": "t1", "name": "GSTT"}

    with pytest.raises(RuntimeError) if segment_fails else nullcontext():
        with trust_admin_of(requests.Session(), {}, persona, trust):
            assert posts == [
                (f"/users/{RESEARCHER_ID}/roles", {"roles": [str(RoleRef.TRUST_ADMIN.value)], "trustId": "t1"})
            ]
            if segment_fails:
                raise RuntimeError("segment failed")
    assert posts[-1] == (f"/users/{RESEARCHER_ID}/roles", {"roles": [str(RoleRef.RESEARCHER.value)]})


# ---------------------------------------------------------------------------------------------
# parse_args resolves the app profile: a backend the app lacks, and the DICOM-SEG settings.
# ---------------------------------------------------------------------------------------------


def test_an_app_without_the_backend_is_refused_before_the_take(capsys: pytest.CaptureFixture[str]) -> None:
    """Prostate is Flower-only; on the default NVFLARE it would otherwise fail after the ~6 min image pull."""
    with pytest.raises(SystemExit):
        demo_video.parse_args(["--app", "prostate", "--fl-backend", "nvflare"])
    assert "--app prostate has no nvflare app; it records on flower" in capsys.readouterr().err


def test_every_backend_of_any_app_is_a_choice() -> None:
    assert demo_video.parse_args(["--app", "prostate", "--fl-backend", "flower"]).fl_backend == "flower"


@pytest.mark.parametrize(
    ("app", "label", "collection", "scan_id"),
    [
        ("spleen", "Spleen", "Reference annotation", None),
        ("prostate", "Prostate", "Reference annotation", "1"),
    ],
)
def test_the_published_segmentation_follows_the_app_profile(
    app: str, label: str, collection: str, scan_id: str | None
) -> None:
    args = demo_video.parse_args(["--app", app, "--fl-backend", "flower", "--publish-segmentations"])
    assert (args.seg_segment_label, args.seg_collection_name, args.seg_scan_id) == (
        label,
        collection,
        scan_id,
    )


def test_the_seg_flags_override_the_profile() -> None:
    args = demo_video.parse_args(
        ["--app", "prostate", "--fl-backend", "flower", "--seg-segment-label", "Gland", "--seg-scan-id", "X"]
    )
    assert (args.seg_segment_label, args.seg_collection_name, args.seg_scan_id) == (
        "Gland",
        "Reference annotation",
        "X",
    )


def test_publishing_segmentations_for_a_classification_app_is_refused(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        demo_video.parse_args(["--app", "xray", "--publish-segmentations"])
    assert "--publish-segmentations needs a segmentation app" in capsys.readouterr().err


def test_the_seg_upload_gets_the_profile_scan_and_every_xnat_url() -> None:
    """On a stack with offset ports the uploader's default XNATs are other services, so the URLs ride through."""
    args = demo_video.parse_args(
        [
            "--app",
            "prostate",
            "--fl-backend",
            "flower",
            "--publish-segmentations",
            "--seg-xnat-url",
            "http://127.0.0.1:28105",
            "--seg-xnat-url",
            "http://127.0.0.1:28107",
        ]
    )
    assert demo_video.seg_upload_argv(args, "proj-1") == [
        "--flip-project-id",
        "proj-1",
        "--segment-label",
        "Prostate",
        "--collection-name",
        "Reference annotation",
        "--limit",
        "4",
        "--scan-id",
        "1",
        "--xnat-url",
        "http://127.0.0.1:28105",
        "--xnat-url",
        "http://127.0.0.1:28107",
    ]


def test_without_seg_urls_the_uploader_keeps_its_defaults() -> None:
    args = demo_video.parse_args(["--app", "spleen", "--fl-backend", "flower", "--publish-segmentations"])
    argv = demo_video.seg_upload_argv(args, "proj-1")
    assert "--xnat-url" not in argv
    assert "--scan-id" not in argv


def test_ffmpeg_comes_with_the_dev_group(monkeypatch: pytest.MonkeyPatch) -> None:
    """No recording host is guaranteed a system ffmpeg: the bundled one is used unless FFMPEG names another."""
    monkeypatch.delenv("FFMPEG", raising=False)
    exe = Path(demo_recorder.ffmpeg_exe())
    assert exe.is_file()
    assert os.access(exe, os.X_OK)


def test_ffmpeg_env_overrides_the_bundled_one(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FFMPEG", "/opt/ffmpeg/bin/ffmpeg")
    assert demo_recorder.ffmpeg_exe() == "/opt/ffmpeg/bin/ffmpeg"


TRUSTS = [{"code": "KCH", "name": "King's College Hospital"}, {"code": "GSTT", "name": "Guy's and St Thomas' Trust"}]


@pytest.mark.parametrize(
    ("kit", "first"),
    [
        ({"_KIT_CODE": "KCH"}, "KCH"),  # segment 3's XNAT is KCH's, so segment 2 approves there
        ({"_KIT_CODE": "GSTT"}, "GSTT"),
        (None, "GSTT"),  # no kit publishes the port: by code, the same every run
    ],
)
def test_segment_2_approves_at_the_trust_segment_3_shows(
    monkeypatch: pytest.MonkeyPatch, kit: dict[str, str] | None, first: str
) -> None:
    monkeypatch.setattr(demo_video.xnat_seg_upload, "kit_values", lambda url: kit)
    ordered = demo_video.site_first(list(TRUSTS), "http://127.0.0.1:18107")
    assert [t["code"] for t in ordered][0] == first
    assert len(ordered) == 2


def test_to_segment_before_from_segment_is_refused(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        demo_video.parse_args(["--app", "spleen", "--from-segment", "4", "--to-segment", "3"])
    assert "--to-segment 3 is before --from-segment 4" in capsys.readouterr().err


def test_one_segment_can_be_re_recorded() -> None:
    args = demo_video.parse_args(["--app", "spleen", "--from-segment", "3", "--to-segment", "3"])
    assert (args.from_segment, args.to_segment) == (3, 3)
