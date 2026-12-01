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
"""``datasets/weights/fetch_weights.py`` — the host-side half of the offline-apps rule (FLIP#1206).

The script stages the checkpoint a tutorial ships beside its code. These tests pin the contract
without touching the network: every entry pins a full sha256 and a file is checked against all of
it, on a fresh download and on a file already staged, so one that only shares the eight-char
prefix in its staged name is refused; the file lands under the requested directory with the name
torch.hub expects, and a failed or refused download stages nothing.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from tutorial_apps import TUTORIALS_ROOT, load_module

fetch_weights = load_module("fetch_weights_under_test", TUTORIALS_ROOT / "datasets" / "weights" / "fetch_weights.py")

GOOD_BYTES = b"checkpoint"
GOOD_SHA256 = hashlib.sha256(GOOD_BYTES).hexdigest()
# Same first 63 hex chars (so the same eight-char staged name) as GOOD_SHA256, different digest.
NEAR_MISS_SHA256 = GOOD_SHA256[:-1] + ("0" if GOOD_SHA256[-1] != "0" else "1")


def _register(monkeypatch, sha256: str):
    spec = fetch_weights.Checkpoint(
        "https://huggingface.co/org/tiny/resolve/main/tiny.pth", sha256=sha256, stage_as=f"tiny-{sha256[:8]}.pth"
    )
    monkeypatch.setitem(fetch_weights.CHECKPOINTS, "tiny", spec)
    return spec


@pytest.fixture
def spec(monkeypatch):
    """A checkpoint pinned to the full sha256 of ``GOOD_BYTES``."""
    return _register(monkeypatch, GOOD_SHA256)


@pytest.fixture
def near_miss_spec(monkeypatch):
    """A checkpoint whose pin shares the staged-name prefix with ``GOOD_BYTES`` but not the full digest."""
    return _register(monkeypatch, NEAR_MISS_SHA256)


# Hosts a checkpoint may be fetched from. An allowlist rather than a single hardcoded prefix,
# because the backbones come from more than one publisher now — but still a closed set, so adding a
# source is a visible decision in the diff rather than a URL nobody reviewed. Dropbox is where the
# Ark+ authors publish their checkpoint; the pinned digest, not the host, is what is trusted.
TRUSTED_HOSTS = ("https://download.pytorch.org/models/", "https://huggingface.co/", "https://www.dropbox.com/")


def test_known_checkpoints_pin_a_full_digest_and_a_hash_named_file():
    """Every entry pins its full sha256 and is staged under a name carrying its prefix.

    The digest is the whole integrity story: the file is fetched over the network once and then
    trusted by every later run, so nothing may be stageable without one. The staged name carries
    the first eight hex chars, so an app can check a checkpoint against its own filename.
    """
    for arch, checkpoint in fetch_weights.CHECKPOINTS.items():
        assert checkpoint.url.startswith(TRUSTED_HOSTS), arch
        assert len(checkpoint.sha256) == 64, arch
        assert checkpoint.hash_prefix == checkpoint.sha256[:8], arch
        assert Path(checkpoint.filename).stem.endswith(f"-{checkpoint.hash_prefix}"), arch
    assert "medicalnet_resnet10" in fetch_weights.CHECKPOINTS


@pytest.mark.parametrize(
    "sha256",
    [GOOD_SHA256[:8], GOOD_SHA256 + "0", GOOD_SHA256.upper(), "z" * 64, ""],
    ids=["prefix-only", "too-long", "uppercase", "not-hex", "empty"],
)
def test_a_checkpoint_without_a_full_sha256_is_refused(sha256):
    with pytest.raises(ValueError, match="full 64-char"):
        fetch_weights.Checkpoint("https://huggingface.co/org/x.pth", sha256=sha256)


def test_a_checkpoint_with_no_sha256_cannot_be_defined():
    with pytest.raises(TypeError):
        fetch_weights.Checkpoint("https://huggingface.co/org/x.pth")  # type: ignore[call-arg]


def test_stage_downloads_verifies_and_renames_into_place(spec, tmp_path, monkeypatch):
    calls: list[dict] = []

    def fake_download(url, dst, **kwargs):
        calls.append({"url": url, "hash_prefix": kwargs["hash_prefix"]})
        Path(dst).write_bytes(GOOD_BYTES)

    monkeypatch.setattr(fetch_weights, "download_url_to_file", fake_download)
    target = fetch_weights.stage("tiny", tmp_path / "weights")
    assert target == tmp_path / "weights" / f"tiny-{GOOD_SHA256[:8]}.pth"
    assert target.read_bytes() == GOOD_BYTES
    assert calls == [{"url": spec.url, "hash_prefix": GOOD_SHA256[:8]}]
    assert sorted(p.name for p in target.parent.iterdir()) == [target.name], "no .part file left behind"


def test_a_download_matching_only_the_prefix_is_refused_and_removed(near_miss_spec, tmp_path, monkeypatch):
    # torch.hub's own check sees only the prefix, which this file passes; the full digest must not.
    monkeypatch.setattr(fetch_weights, "download_url_to_file", lambda url, dst, **k: Path(dst).write_bytes(GOOD_BYTES))
    with pytest.raises(RuntimeError, match=f"expected {NEAR_MISS_SHA256}"):
        fetch_weights.stage("tiny", tmp_path / "weights")
    assert list((tmp_path / "weights").iterdir()) == [], "neither the final name nor the .part may remain"


def test_stage_reuses_an_existing_file_only_after_rehashing_it(spec, tmp_path, monkeypatch):
    monkeypatch.setattr(fetch_weights, "download_url_to_file", lambda *a, **k: pytest.fail("must not download"))
    target = tmp_path / spec.filename
    target.write_bytes(GOOD_BYTES)
    assert fetch_weights.stage("tiny", tmp_path) == target

    target.write_bytes(b"tampered")
    with pytest.raises(RuntimeError, match=f"expected {GOOD_SHA256}"):
        fetch_weights.stage("tiny", tmp_path)


def test_a_staged_file_matching_only_the_prefix_is_refused(near_miss_spec, tmp_path, monkeypatch):
    monkeypatch.setattr(fetch_weights, "download_url_to_file", lambda *a, **k: pytest.fail("must not download"))
    (tmp_path / near_miss_spec.filename).write_bytes(GOOD_BYTES)
    with pytest.raises(RuntimeError, match=f"expected {NEAR_MISS_SHA256}"):
        fetch_weights.stage("tiny", tmp_path)


def test_a_failed_download_stages_nothing(spec, tmp_path, monkeypatch):
    def refuse(url, dst, **kwargs):
        Path(dst).write_bytes(b"partial")
        raise RuntimeError("invalid hash value")

    monkeypatch.setattr(fetch_weights, "download_url_to_file", refuse)
    with pytest.raises(RuntimeError, match="invalid hash value"):
        fetch_weights.stage("tiny", tmp_path / "weights")
    assert not (tmp_path / "weights" / spec.filename).exists(), "the final name must never hold a partial file"


def test_cli_stages_the_named_checkpoint(spec, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(fetch_weights, "download_url_to_file", lambda url, dst, **k: Path(dst).write_bytes(GOOD_BYTES))
    fetch_weights.main(["tiny", "--out", str(tmp_path / "out")])
    assert (tmp_path / "out" / spec.filename).read_bytes() == GOOD_BYTES
    assert spec.filename in capsys.readouterr().out


def test_cli_check_accepts_a_file_with_the_pinned_digest(spec, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(fetch_weights, "download_url_to_file", lambda *a, **k: pytest.fail("must not download"))
    copy = tmp_path / "obtained-elsewhere.pth"
    copy.write_bytes(GOOD_BYTES)
    fetch_weights.main(["tiny", "--check", str(copy)])
    assert "matches" in capsys.readouterr().out


def test_cli_check_refuses_a_file_matching_only_the_prefix(near_miss_spec, tmp_path):
    copy = tmp_path / "obtained-elsewhere.pth"
    copy.write_bytes(GOOD_BYTES)
    with pytest.raises(RuntimeError, match=f"expected {NEAR_MISS_SHA256}"):
        fetch_weights.main(["tiny", "--check", str(copy)])


def test_cli_refuses_an_unknown_architecture(tmp_path):
    with pytest.raises(SystemExit) as excinfo:
        fetch_weights.main(["not-a-network", "--out", str(tmp_path)])
    assert excinfo.value.code == 2
