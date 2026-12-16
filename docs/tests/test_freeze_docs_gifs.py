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

"""freeze_docs_gifs: which recording a release gets, the pin it writes, and a release with no Hugging Face step."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from conftest import REPO_ROOT
from huggingface_hub.errors import EntryNotFoundError

RELEASE = "a" * 40


class FakeApi:
    """A dataset whose ``main`` holds ``recordings`` (newest first): dataset commit -> source commit, or None.

    It has no write methods, so a freeze that tried to write to the dataset would fail.
    """

    def __init__(self, tmp_path: Path, recordings: dict[str, str | None]):
        self.tmp_path = tmp_path
        self.recordings = recordings

    def list_repo_commits(self, repo, repo_type):
        return [SimpleNamespace(commit_id=commit) for commit in self.recordings]

    def hf_hub_download(self, repo, filename, repo_type, revision):
        source = self.recordings[revision]
        if source is None:
            raise EntryNotFoundError("no manifest")
        path = self.tmp_path / f"{revision}.json"
        path.write_text(json.dumps({"source_commit": source}))
        return str(path)


@pytest.fixture
def released(freezer, monkeypatch):
    """Pretend the release contains exactly these source commits."""
    contained: set[str] = set()
    monkeypatch.setattr(freezer, "contains", lambda release, commit: release == RELEASE and commit in contained)
    monkeypatch.setattr(freezer, "release_version", lambda: "1.2.3")
    return contained


def run(freezer, monkeypatch, api: FakeApi, out: Path) -> int:
    monkeypatch.setattr(freezer, "HfApi", lambda: api)
    return freezer.main(["--release-commit", RELEASE, "--out", str(out)])


def test_the_release_pins_the_newest_recording_it_contains(freezer, monkeypatch, tmp_path, released):
    released.update({"src-old", "src-mid"})
    api = FakeApi(tmp_path, {"hf-new": "src-after-release", "hf-mid": "src-mid", "hf-old": "src-old"})
    out = tmp_path / "pin.json"
    assert run(freezer, monkeypatch, api, out) == 0
    assert json.loads(out.read_text()) == {"version": "1.2.3", "dataset_commit": "hf-mid", "source_commit": "src-mid"}


def test_commits_without_a_manifest_are_skipped(freezer, monkeypatch, tmp_path, released):
    released.add("src")
    api = FakeApi(tmp_path, {"hf-card-only": None, "hf-rec": "src"})
    out = tmp_path / "pin.json"
    assert run(freezer, monkeypatch, api, out) == 0
    assert json.loads(out.read_text())["dataset_commit"] == "hf-rec"


def test_no_recording_in_the_release_fails_and_writes_nothing(freezer, monkeypatch, tmp_path, released):
    api = FakeApi(tmp_path, {"hf-new": "src-after-release"})
    out = tmp_path / "pin.json"
    with pytest.raises(SystemExit, match="no recording"):
        run(freezer, monkeypatch, api, out)
    assert not out.exists()


def test_the_version_is_the_one_release_yml_tags(freezer, tmp_path):
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text('[project]\nname = "flip"\nversion = "0.13.0"\n')
    assert freezer.release_version(pyproject) == "0.13.0"


def test_the_pin_is_the_file_the_docs_build_reads(freezer, fetcher):
    assert freezer.PIN == fetcher.PIN


def test_contains_asks_git_about_this_repository(freezer):
    head = "HEAD"
    assert freezer.contains(head, head)
    assert not freezer.contains(head, "0" * 40)


def test_the_release_workflow_has_no_hugging_face_step():
    """The pin is in git, so release.yml writes nothing to Hugging Face and asks for no OIDC token (#2629)."""
    text = (REPO_ROOT / ".github" / "workflows" / "release.yml").read_text()
    jobs = yaml.safe_load(text)["jobs"]
    assert "docs-gifs" not in jobs
    assert "needs" not in jobs["release"]
    assert all("id-token" not in (job.get("permissions") or {}) for job in jobs.values())
    for marker in ("HF_OIDC_RESOURCE", "hf auth token", "HF_TOKEN", "freeze_docs_gifs"):
        assert marker not in text
