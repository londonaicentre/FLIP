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

"""Delivery of a job's hub credential to the directory the FL server reads."""

from uuid import uuid4

import pytest
from fastapi import HTTPException

from fl_api.utils.job_credential import deliver_job_credential

CREDENTIAL = "job-credential-sentinel"  # pragma: allowlist secret (synthetic sentinel)


def test_credential_is_written_under_the_model_id(tmp_path, monkeypatch):
    directory = tmp_path / "shared" / ".job-credentials"
    monkeypatch.setenv("JOB_CREDENTIAL_DIR", str(directory))
    model_id = str(uuid4())

    deliver_job_credential(model_id, CREDENTIAL)

    assert (directory / model_id).read_text() == CREDENTIAL


def test_the_next_job_leaves_no_earlier_credential_behind(tmp_path, monkeypatch):
    monkeypatch.setenv("JOB_CREDENTIAL_DIR", str(tmp_path))
    earlier, model_id = str(uuid4()), str(uuid4())
    deliver_job_credential(earlier, "earlier")

    deliver_job_credential(model_id, CREDENTIAL)

    assert [path.name for path in tmp_path.iterdir()] == [model_id]


def test_a_hub_that_sends_no_credential_changes_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("JOB_CREDENTIAL_DIR", str(tmp_path))
    deliver_job_credential(str(uuid4()), "earlier")

    deliver_job_credential(str(uuid4()), None)

    assert len(list(tmp_path.iterdir())) == 1


def test_a_credential_with_nowhere_to_go_fails_the_upload(monkeypatch):
    monkeypatch.delenv("JOB_CREDENTIAL_DIR", raising=False)

    with pytest.raises(HTTPException) as failed:
        deliver_job_credential(str(uuid4()), CREDENTIAL)

    assert failed.value.status_code == 500
    assert CREDENTIAL not in failed.value.detail


@pytest.mark.parametrize("model_id", ["../escaped", "/etc/passwd"])
def test_a_model_id_that_leaves_the_directory_is_refused_before_anything_is_touched(tmp_path, monkeypatch, model_id):
    directory = tmp_path / "credentials"
    monkeypatch.setenv("JOB_CREDENTIAL_DIR", str(directory))
    earlier = str(uuid4())
    deliver_job_credential(earlier, "earlier")

    with pytest.raises(HTTPException) as refused:
        deliver_job_credential(model_id, CREDENTIAL)

    assert refused.value.status_code == 400
    assert [path.name for path in directory.iterdir()] == [earlier]
    assert not (tmp_path / "escaped").exists()


@pytest.mark.parametrize("target_exists", [True, False])
def test_a_link_in_place_of_the_directory_is_not_followed(tmp_path, monkeypatch, target_exists):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "client.key").write_text("kept")
    directory = tmp_path / ".job-credentials"
    directory.symlink_to(elsewhere if target_exists else tmp_path / "missing", target_is_directory=True)
    monkeypatch.setenv("JOB_CREDENTIAL_DIR", str(directory))

    with pytest.raises(HTTPException) as failed:
        deliver_job_credential(str(uuid4()), CREDENTIAL)

    assert failed.value.status_code == 500
    assert [path.name for path in elsewhere.iterdir()] == ["client.key"]


def test_a_folder_left_in_the_directory_does_not_block_the_next_job(tmp_path, monkeypatch):
    monkeypatch.setenv("JOB_CREDENTIAL_DIR", str(tmp_path))
    (tmp_path / "left-behind" / "nested").mkdir(parents=True)
    (tmp_path / "left-behind" / "nested" / "file").write_text("x")
    model_id = str(uuid4())

    deliver_job_credential(model_id, CREDENTIAL)

    assert [path.name for path in tmp_path.iterdir()] == [model_id]


def test_a_link_to_a_folder_left_in_the_directory_is_removed_and_the_folder_kept(tmp_path, monkeypatch):
    directory = tmp_path / "credentials"
    directory.mkdir()
    kept = tmp_path / "startup"
    kept.mkdir()
    (kept / "client.key").write_text("kept")
    (directory / "left-behind").symlink_to(kept, target_is_directory=True)
    monkeypatch.setenv("JOB_CREDENTIAL_DIR", str(directory))
    model_id = str(uuid4())

    deliver_job_credential(model_id, CREDENTIAL)

    assert [path.name for path in directory.iterdir()] == [model_id]
    assert (kept / "client.key").read_text() == "kept"


def test_a_link_left_in_the_directory_is_removed_and_its_target_kept(tmp_path, monkeypatch):
    directory = tmp_path / "credentials"
    directory.mkdir()
    kept = tmp_path / "client.key"
    kept.write_text("kept")
    model_id = str(uuid4())
    # Under the next job's own name, where a write that followed the link would replace the target.
    (directory / model_id).symlink_to(kept)
    monkeypatch.setenv("JOB_CREDENTIAL_DIR", str(directory))

    deliver_job_credential(model_id, CREDENTIAL)

    assert kept.read_text() == "kept"
    assert not (directory / model_id).is_symlink()
    assert (directory / model_id).read_text() == CREDENTIAL
