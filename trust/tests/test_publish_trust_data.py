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

"""publish_trust_data: the single-copy layout, the one-commit-one-tag contract, and its refusals."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "publish_trust_data.py"


@pytest.fixture(scope="module")
def pub() -> ModuleType:
    """Import the PEP 723 script as a module (it has no package)."""
    spec = importlib.util.spec_from_file_location("publish_trust_data_under_test", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class FakeApi:
    """Records what the publisher asks of the Hub; answers with a fixed set of existing tags."""

    def __init__(self, tags: list[str], tag_error: Exception | None = None):
        self.tags = tags
        self.tag_error = tag_error
        self.commits: list[dict] = []
        self.created_tags: list[dict] = []

    def list_repo_refs(self, repo, repo_type):
        return SimpleNamespace(tags=[SimpleNamespace(name=t, target_commit="c" * 40) for t in self.tags])

    def create_commit(self, repo, repo_type, operations, commit_message, commit_description):
        self.commits.append({"repo": repo, "operations": operations, "message": commit_message})
        return SimpleNamespace(oid=f"sha-{len(self.commits)}")

    def create_tag(self, repo, tag, revision, repo_type, tag_message):
        if self.tag_error is not None:
            raise self.tag_error
        self.created_tags.append({"tag": tag, "revision": revision})


def touch(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x")
    return path


class TestLayout:
    def test_dicom_sets_and_the_card(self, pub, tmp_path):
        assert pub.path_in_repo(tmp_path / "prostate_project.tar.gz", "dicom") == "dicom/prostate_project.tar.gz"
        assert pub.path_in_repo(tmp_path / "README.md", "card") == "README.md"

    def test_a_versioned_filename_is_refused(self, pub, tmp_path):
        """The version is the tag; a suffixed file would be the old layout's second copy."""
        with pytest.raises(SystemExit, match="version is the tag"):
            pub.path_in_repo(tmp_path / "cxr_project_20260729.tar.gz", "dicom")

    def test_an_unknown_name_is_refused(self, pub, tmp_path):
        with pytest.raises(SystemExit, match="dicom/<project>.tar.gz"):
            pub.path_in_repo(tmp_path / "prostate_project.zip", "dicom")

    def test_volume_snapshots_are_no_longer_a_kind(self, pub, tmp_path):
        """The pgdata/Orthanc volume tarballs were retired with FLIP#1187: a trust seeds from canonical."""
        with pytest.raises(SystemExit, match="unknown artefact kind"):
            pub.path_in_repo(tmp_path / "trust1_pgdata.tar", "volume")

    def test_canonical_tree_maps_project_by_project(self, pub, tmp_path):
        canonical = tmp_path / "canonical"
        touch(canonical / "spleen_project" / "person.csv")
        touch(canonical / "spleen_project" / "source" / "dicom_metadata.csv")
        touch(canonical / "cxr_project" / "observation.csv")

        ops = pub.omop_csv_operations(canonical)

        assert [op.path_in_repo for op in ops] == [
            "omop-csv/cxr_project/observation.csv",
            "omop-csv/spleen_project/person.csv",
            "omop-csv/spleen_project/source/dicom_metadata.csv",
        ]

    def test_a_flat_csv_dir_is_refused(self, pub, tmp_path):
        touch(tmp_path / "person.csv")
        with pytest.raises(SystemExit, match="<project>/<table>.csv"):
            pub.omop_csv_operations(tmp_path)


class TestBuildOperations:
    def test_only_what_is_passed_is_published(self, pub, tmp_path):
        dicom = touch(tmp_path / "spleen_project.tar.gz")
        ops = pub.build_operations(None, [dicom], None)
        assert [op.path_in_repo for op in ops] == ["dicom/spleen_project.tar.gz"]

    def test_a_missing_local_file_is_refused_before_anything_uploads(self, pub, tmp_path):
        with pytest.raises(SystemExit, match="missing local file"):
            pub.build_operations(None, [tmp_path / "spleen_project.tar.gz"], None)

    def test_nothing_to_publish_is_refused(self, pub):
        with pytest.raises(SystemExit, match="nothing to publish"):
            pub.build_operations(None, [], None)

    def test_a_delete_is_one_more_operation_in_the_same_commit(self, pub, tmp_path):
        """Retiring a re-hosted DICOM set (spleen, FLIP#1221) rides in the commit that publishes its re-cut tables."""
        card = touch(tmp_path / "README.md")
        ops = pub.build_operations(None, [], card, ["dicom/spleen_project.tar.gz"])
        assert [op.path_in_repo for op in ops] == ["README.md", "dicom/spleen_project.tar.gz"]
        assert isinstance(ops[-1], pub.CommitOperationDelete)

    def test_a_delete_alone_is_something_to_publish(self, pub):
        ops = pub.build_operations(None, [], None, ["dicom/spleen_project.tar.gz"])
        assert len(ops) == 1

    def test_deleting_a_versioned_path_is_refused(self, pub):
        with pytest.raises(SystemExit, match="versioned paths are not on main"):
            pub.build_operations(None, [], None, ["dicom/spleen_project_20260729.tar.gz"])


class TestVersionFormat:
    """The tag is the half that cannot be corrected later, so it is checked like a filename is."""

    def test_a_version_that_is_not_a_date_is_refused(self, pub, tmp_path):
        with pytest.raises(SystemExit, match="YYYYMMDD"):
            pub.main(["--version", "2026101", "--dicom", str(touch(tmp_path / "spleen_project.tar.gz"))])

    def test_allow_any_tag_gets_past_the_format_check(self, pub):
        # It should fall through to the artefact checks — the tag's shape is no longer what stops it.
        with pytest.raises(SystemExit) as excinfo:
            pub.main(["--version", "rc1", "--allow-any-tag"])
        assert "YYYYMMDD" not in str(excinfo.value)


class TestPublish:
    def test_one_commit_then_the_tag_on_that_commit(self, pub, tmp_path):
        api = FakeApi(tags=["20260729"])
        ops = pub.build_operations(None, [touch(tmp_path / "spleen_project.tar.gz")], touch(tmp_path / "README.md"))

        oid = pub.publish(api, "20261001", ops, "org/data", dry_run=False)

        assert oid == "sha-1"
        assert len(api.commits) == 1
        assert [op.path_in_repo for op in api.commits[0]["operations"]] == ["dicom/spleen_project.tar.gz", "README.md"]
        assert api.commits[0]["message"] == "trust-data 20261001: 2 file(s)"
        assert api.created_tags == [{"tag": "20261001", "revision": "sha-1"}]

    def test_an_existing_tag_is_never_moved(self, pub, tmp_path):
        api = FakeApi(tags=["20260729", "20260901"])
        ops = pub.build_operations(None, [touch(tmp_path / "spleen_project.tar.gz")], None)

        with pytest.raises(SystemExit, match="already exists"):
            pub.publish(api, "20260901", ops, "org/data", dry_run=False)
        assert api.commits == []
        assert api.created_tags == []

    def test_a_tag_failure_after_the_commit_names_the_commit_and_the_recovery(self, pub, tmp_path):
        # The commit and the tag are two Hub calls, so the bytes CAN land untagged. The operator
        # must be told which commit holds them and that re-running finishes the job.
        api = FakeApi(tags=[], tag_error=RuntimeError("503 Service Unavailable"))
        ops = pub.build_operations(None, [touch(tmp_path / "spleen_project.tar.gz")], None)

        with pytest.raises(SystemExit) as excinfo:
            pub.publish(api, "20261001", ops, "org/data", dry_run=False)

        message = str(excinfo.value)
        assert "sha-1" in message
        assert "503 Service Unavailable" in message
        assert "Re-run" in message
        assert len(api.commits) == 1
        assert api.created_tags == []

    def test_dry_run_uploads_and_tags_nothing(self, pub, tmp_path, capsys):
        api = FakeApi(tags=[])
        ops = pub.build_operations(None, [touch(tmp_path / "cxr_project.tar.gz")], None)

        assert pub.publish(api, "20261001", ops, "org/data", dry_run=True) is None
        assert api.commits == []
        assert api.created_tags == []
        assert "dicom/cxr_project.tar.gz" in capsys.readouterr().out


class TestManifest:
    """trust/.data_manifest.json: the commit and the sha256 of every file a trust fetches at it."""

    def test_lfs_files_carry_their_sha256_and_the_rest_are_hashed(self, pub, tmp_path):
        csv = tmp_path / "person.csv"
        csv.write_bytes(b"person_id\n1\n")
        tree = [
            SimpleNamespace(path="README.md", size=1, lfs=None),
            SimpleNamespace(path="omop-csv/cxr_project", tree_id="x"),  # a folder
            SimpleNamespace(path="omop-csv/cxr_project/person.csv", size=1, lfs=None),
            SimpleNamespace(path="dicom/cxr_project.tar.gz", size=1, lfs=SimpleNamespace(sha256="f" * 64)),
            SimpleNamespace(path="trust1/trust1_pgdata.tar", size=1, lfs=SimpleNamespace(sha256="e" * 64)),
        ]
        api = SimpleNamespace(
            list_repo_tree=lambda repo, revision, recursive, repo_type: tree,
            hf_hub_download=lambda repo, path, revision, repo_type: str(csv),
        )

        manifest = pub.build_manifest(api, "org/data", "20261201", "c" * 40)

        assert manifest == {
            "version": "20261201",
            "commit": "c" * 40,
            "sha256": {
                "dicom/cxr_project.tar.gz": "f" * 64,
                "omop-csv/cxr_project/person.csv": hashlib.sha256(b"person_id\n1\n").hexdigest(),
            },
        }

    def test_a_tag_that_does_not_exist_is_named(self, pub):
        api = FakeApi(tags=["20261125"])
        with pytest.raises(SystemExit, match="no tag 20261201"):
            pub.write_manifest(api, "org/data", "20261201")

    @pytest.mark.parametrize("dry_run", [False, True])
    def test_a_publish_writes_the_manifest_at_its_commit_and_a_dry_run_does_not(
        self, pub, tmp_path, monkeypatch, dry_run
    ):
        api = FakeApi(tags=[])
        lfs = SimpleNamespace(sha256="f" * 64)
        api.list_repo_tree = lambda repo, revision, recursive, repo_type: [
            SimpleNamespace(path="dicom/spleen_project.tar.gz", size=1, lfs=lfs)
        ]
        monkeypatch.setattr(pub, "HfApi", lambda: api)
        monkeypatch.setattr(pub, "MANIFEST_FILE", tmp_path / ".data_manifest.json")
        argv = ["--version", "20261201", "--dicom", str(touch(tmp_path / "spleen_project.tar.gz"))]

        pub.main([*argv, "--dry-run"] if dry_run else argv)

        if dry_run:
            assert not (tmp_path / ".data_manifest.json").exists()
        else:
            assert json.loads((tmp_path / ".data_manifest.json").read_text()) == {
                "version": "20261201",
                "commit": "sha-1",
                "sha256": {"dicom/spleen_project.tar.gz": "f" * 64},
            }

    def test_manifest_only_writes_it_for_an_existing_tag(self, pub, tmp_path, monkeypatch):
        api = FakeApi(tags=["20261125"])
        api.list_repo_tree = lambda repo, revision, recursive, repo_type: []
        monkeypatch.setattr(pub, "HfApi", lambda: api)
        monkeypatch.setattr(pub, "MANIFEST_FILE", tmp_path / ".data_manifest.json")

        pub.main(["--version", "20261125", "--manifest-only"])

        assert json.loads((tmp_path / ".data_manifest.json").read_text())["commit"] == "c" * 40
        assert api.commits == []
