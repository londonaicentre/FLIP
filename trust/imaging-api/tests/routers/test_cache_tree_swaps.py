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

"""
The FL client writes its net's images folder while imaging-api reads it, and here it moves at the worst moment.

Right before the k-th file imaging-api opens, a folder of the study is exchanged for links out of it, for every k
in turn. Once a file is open, renaming its path no longer changes what is read, so this attacker, who may act
before any open, is the strongest a reader that opens by descriptor faces; no timing is involved. A route passes
when nothing from outside the study reaches the response or XNAT, whichever open the exchange came before.
"""

import io
import os
import sys
import tarfile
from collections.abc import Callable
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

SECRET = b"from outside the study"
_PROJECT = "decrypted-project-id"


class Attacker:
    """Runs ``exchange`` once, right before the ``at``-th file opened in this process."""

    active: "Attacker | None" = None

    def __init__(self, at: int, exchange: Callable[[], None]) -> None:
        self.at, self.exchange, self.opens, self.struck = at, exchange, 0, False

    def before_open(self) -> None:
        self.opens += 1
        if self.opens == self.at:
            Attacker.active = None  # the attacker's own file calls are not imaging-api's
            try:
                self.exchange()
                self.struck = True
            finally:
                Attacker.active = self


def _audit(event: str, args: tuple) -> None:
    if event == "open" and Attacker.active is not None:
        Attacker.active.before_open()


sys.addaudithook(_audit)  # a hook cannot be removed; it does nothing while no attacker is active


def _exchange(path: Path, replacement: Callable[[Path], None]) -> None:
    """Moves ``path`` aside and puts ``replacement(path)`` in its place."""
    path.rename(path.with_name(path.name + ".old"))
    replacement(path)


def _links_to(target: Path, names: list[str]) -> Callable[[Path], None]:
    """A folder whose entries, of the given names, all link to ``target``."""

    def make(path: Path) -> None:
        path.mkdir()
        for name in names:
            (path / name).symlink_to(target)

    return make


def _link_to(target: Path) -> Callable[[Path], None]:
    return lambda path: path.symlink_to(target, target_is_directory=True)


def _every_open(attempt: Callable[[Path, int], bytes | None], tmp_path: Path) -> list[bytes]:
    """Runs ``attempt`` in a fresh tree with the exchange before its 1st, 2nd, ... open, until it opens no more."""
    seen: list[bytes] = []
    for at in range(1, 1000):
        root = tmp_path / f"at-{at}"
        root.mkdir()
        sent = attempt(root, at)
        if sent is None:
            return seen
        seen.append(sent)
    raise AssertionError("the route never stopped opening files")


# ── the tar stream route ──


_FILES = Path("scans/1/resources/NIFTI/files")
_NAMES = ("a.nii", "b.nii", "c.nii")


def _write_study(study: Path, content: bytes) -> None:
    (study / _FILES).mkdir(parents=True)
    for name in _NAMES:
        (study / _FILES / name).write_bytes(content)


def _study(root: Path) -> tuple[Path, Path, Path]:
    """
    A cached study of three files in net1, plus decoys laid out like it: another net's copy of the study, a copy
    outside the images root, and a file outside it standing for imaging-api's process environment.
    """
    images, outside = root / "images", root / "outside"
    study = images / "net1" / _PROJECT / "ACC1"
    _write_study(study, b"study")
    _write_study(images / "net2" / _PROJECT / "ACC1", SECRET)
    _write_study(outside, SECRET)
    (outside / "environ").write_bytes(SECRET)
    return images, outside, study


_STREAM_EXCHANGES = {
    # The review's proof: the files' folder becomes links to a file outside the images root.
    "files become links": lambda images, outside, study: _exchange(
        study / _FILES, _links_to(outside / "environ", list(_NAMES))
    ),
    "a folder becomes a link out": lambda images, outside, study: _exchange(
        study / "scans", _link_to(outside / "scans")
    ),
    "the study becomes another net's": lambda images, outside, study: _exchange(
        study, _link_to(images / "net2" / _PROJECT / "ACC1")
    ),
    "the project becomes another net's": lambda images, outside, study: _exchange(
        study.parent, _link_to(images / "net2" / _PROJECT)
    ),
}


@pytest.fixture
def served():
    with (
        patch("imaging_api.routers.download.decrypt", return_value=_PROJECT),
        patch("imaging_api.routers.download.is_served", new_callable=AsyncMock, return_value=True),
    ):
        yield


@pytest.mark.parametrize("exchange", _STREAM_EXCHANGES.values(), ids=_STREAM_EXCHANGES.keys())
def test_the_stream_never_sends_what_an_exchange_points_at(client, served, tmp_path, exchange):
    def attempt(root: Path, at: int) -> bytes | None:
        images, outside, study = _study(root)
        attacker = Attacker(at, lambda: exchange(images, outside, study))
        with (
            patch("imaging_api.services.download.BASE_IMAGES_DOWNLOAD_DIR", str(images)),
            patch(
                "imaging_api.routers.download.download_and_unzip_images",
                new_callable=AsyncMock,
                return_value=str(images / "net1" / _PROJECT / "ACC1"),
            ),
        ):
            Attacker.active = attacker
            try:
                body = client.post(
                    "/download/images/net1/stream",
                    json={"encrypted_central_hub_project_id": "x", "accession_id": "ACC1"},
                ).content
            except FileNotFoundError:  # a level of the study became a link before the stream reached it
                body = b""
            finally:
                Attacker.active = None
        if not attacker.struck:
            return None
        if body:
            tarfile.open(fileobj=io.BytesIO(body)).getmembers()  # still a readable archive
        return body

    sent = _every_open(attempt, tmp_path)

    assert len(sent) >= 3, "the exchange came before fewer opens than the study has files"
    assert not [at for at, body in enumerate(sent, start=1) if SECRET in body]


def test_the_stream_sends_the_study_when_nothing_moves(client, served, tmp_path):
    images, _, _ = _study(tmp_path)
    with (
        patch("imaging_api.services.download.BASE_IMAGES_DOWNLOAD_DIR", str(images)),
        patch(
            "imaging_api.routers.download.download_and_unzip_images",
            new_callable=AsyncMock,
            return_value=str(images / "net1" / _PROJECT / "ACC1"),
        ),
    ):
        body = client.post(
            "/download/images/net1/stream", json={"encrypted_central_hub_project_id": "x", "accession_id": "ACC1"}
        ).content

    with tarfile.open(fileobj=io.BytesIO(body)) as tar:
        assert {m.name: tar.extractfile(m).read() for m in tar.getmembers()} == {
            f"ACC1/{_FILES}/{name}": b"study" for name in _NAMES
        }


def test_the_stream_leaves_out_links_and_special_files_already_in_place(client, served, tmp_path):
    images, outside, study = _study(tmp_path)
    (study / _FILES / "link.nii").symlink_to(outside / "environ")
    os.mkfifo(study / _FILES / "fifo.nii")  # would block a plain open() for reading
    with (
        patch("imaging_api.services.download.BASE_IMAGES_DOWNLOAD_DIR", str(images)),
        patch(
            "imaging_api.routers.download.download_and_unzip_images",
            new_callable=AsyncMock,
            return_value=str(images / "net1" / _PROJECT / "ACC1"),
        ),
    ):
        body = client.post(
            "/download/images/net1/stream", json={"encrypted_central_hub_project_id": "x", "accession_id": "ACC1"}
        ).content

    with tarfile.open(fileobj=io.BytesIO(body)) as tar:
        assert sorted(Path(m.name).name for m in tar.getmembers()) == list(_NAMES)


# ── the mount upload route ──

_EXPERIMENT_WITH_SCAN1 = {
    "items": [
        {
            "data_fields": {"subject_ID": "SUBJ1"},
            "children": [
                {
                    "field": "scans/scan",
                    "items": [{"meta": {"xsi:type": "xnat:crScanData"}, "data_fields": {"ID": "1"}}],
                }
            ],
        }
    ]
}

_UPLOAD_EXCHANGES = {
    "files become links": lambda upload, outside: _exchange(
        upload / "job", _links_to(outside / "environ", ["a.nii", "b.nii"])
    ),
    "a folder becomes a link out": lambda upload, outside: _exchange(upload / "job", _link_to(outside)),
}


@pytest.mark.parametrize("exchange", _UPLOAD_EXCHANGES.values(), ids=_UPLOAD_EXCHANGES.keys())
def test_an_upload_never_sends_xnat_what_an_exchange_points_at(client, tmp_path, exchange):
    def attempt(root: Path, at: int) -> bytes | None:
        images, outside = root / "images", root / "outside"
        job = images / "net1" / "upload" / "job"
        job.mkdir(parents=True)
        for name in ("a.nii", "b.nii"):
            (job / name).write_bytes(b"segmentation")
        outside.mkdir()
        for name in ("environ", "a.nii", "b.nii"):
            (outside / name).write_bytes(SECRET)
        sent: list[bytes] = []

        def put(url: str, data: io.BufferedReader, **kwargs: object) -> MagicMock:
            sent.append(data.read())
            return MagicMock(ok=True, content=b"", headers={})

        attacker = Attacker(at, lambda: exchange(images / "net1" / "upload", outside))
        with (
            patch("imaging_api.routers.download.decrypt", return_value=_PROJECT),
            patch("imaging_api.services.upload.BASE_IMAGES_DOWNLOAD_DIR", str(images)),
            patch(
                "imaging_api.services.upload.get_project_from_central_hub_project_id", return_value=MagicMock(ID="P")
            ),
            patch("imaging_api.services.upload.get_experiment", return_value=_EXPERIMENT_WITH_SCAN1),
            patch("imaging_api.services.upload.requests.put", side_effect=put),
        ):
            Attacker.active = attacker
            try:
                client.put(
                    "/upload/images/net1",
                    json={
                        "encrypted_central_hub_project_id": "x",
                        "accession_id": "ACC1",
                        "scan_id": "1",
                        "resource_id": "SEG",
                        "files": ["job/a.nii", "job/b.nii"],
                    },
                )
            finally:
                Attacker.active = None
        return b"".join(sent) if attacker.struck else None

    sent = _every_open(attempt, tmp_path)

    assert len(sent) >= 2, "the exchange came before fewer opens than the upload has files"
    assert not [at for at, body in enumerate(sent, start=1) if SECRET in body]
