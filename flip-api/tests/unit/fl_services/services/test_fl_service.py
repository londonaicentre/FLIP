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

import json
import logging
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

import boto3
import httpx
import pytest
from moto import mock_aws
from sqlalchemy.exc import SQLAlchemyError

from flip_api.auth.job_callback import hash_job_credential
from flip_api.config import Settings
from flip_api.db.models.main_models import FLJob, Trust
from flip_api.domain.interfaces.fl import (
    IClientStatus,
    IJobMetaData,
    IJobResources,
    IServerStatus,
    IStartTrainingBody,
)
from flip_api.domain.schemas.status import ClientStatus, FLJobStatus, JobStatus
from flip_api.domain.schemas.types import FLBackend
from flip_api.fl_services.services import fl_service
from flip_api.utils.encryption import PROJECT_ID_CONTEXT
from flip_api.utils.exceptions import DatabaseError, JobAbortedError, NotFoundError
from flip_api.utils.s3_client import PresignAudience, S3Client


@pytest.fixture
def fake_session():
    return MagicMock()


@pytest.fixture
def model_id() -> UUID:
    return uuid4()


@pytest.fixture
def fl_job_id() -> UUID:
    return uuid4()


@pytest.fixture
def mocked_settings(tmp_path):
    # FL_APP_BASE_DIR points at a per-test temp tree; individual bundler tests populate it via
    # write_base_tree(). The base application templates are read from local disk (FLIP#724), not S3.
    mock = Settings(
        FL_APP_BASE_DIR=str(tmp_path / "fl-apps"),
        SCANNED_MODEL_FILES_BUCKET="s3://mock-bucket-scanned/model_files",
        FL_APP_DESTINATION_BUCKET="s3://mock-bucket-dest/dest_files",
    )
    with patch("flip_api.fl_services.services.fl_service.get_settings", return_value=mock):
        yield mock


@pytest.fixture
def abort_mocks():
    """The collaborators abort_model_training reaches in both service modules, patched."""
    svc = "flip_api.fl_services.services.fl_service"
    sch = "flip_api.fl_services.services.fl_scheduler_service"
    job = uuid4()
    with (
        patch(f"{svc}.get_submitted_job") as job_id,
        patch(f"{svc}._lock_newest_job", return_value=(job, None)) as newest,
        patch(f"{svc}.fetch_server_status") as server,
        patch(f"{svc}.abort_job") as abort,
        patch(f"{sch}.get_net_by_job_id") as net,
        patch(f"{sch}.remove_job_from_queue") as remove,
        patch(f"{sch}.release_net_for_job") as release,
    ):
        # The model has a job in flight unless a test says otherwise.
        remove.return_value = [JobStatus.IN_PROGRESS]
        yield SimpleNamespace(
            job=job,
            job_id=job_id,
            newest=newest,
            server=server,
            abort=abort,
            net=net,
            remove=remove,
            release=release,
        )


REPO_FL_APPS = Path(__file__).resolve().parents[5] / "fl-apps"


@pytest.fixture
def real_manifest_settings():
    # The shipped fl-apps/ manifests, unmocked.
    mock = Settings(FL_APP_BASE_DIR=str(REPO_FL_APPS))
    with patch("flip_api.domain.interfaces.fl.get_settings", return_value=mock):
        yield mock


def _config_json(cfg: dict) -> dict:
    """An S3 get_object response whose body is ``cfg`` as JSON."""
    return {"Body": MagicMock(read=MagicMock(return_value=json.dumps(cfg).encode()))}


def write_base_tree(base_dir: str, backend: str, job_type: str, rel_files: list[str]) -> None:
    """Create a local base-application tree at <base_dir>/<backend>/<job_type>/ with stub files.

    Mirrors how the repo's fl-apps/ templates are laid out on disk, so the bundler's local walk
    has real files to enumerate and upload.

    Args:
        base_dir (str): The FL_APP_BASE_DIR root.
        backend (str): Backend segment (``nvflare`` or ``flower``).
        job_type (str): Job-type segment (``standard``, ``evaluation``, ...).
        rel_files (list[str]): Relative file paths to create under the job-type root.
    """
    root = Path(base_dir) / backend / job_type
    for rel in rel_files:
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"# stub for {rel}\n")


@pytest.fixture
def mock_job_types_file():
    """Provide the set of valid job types for the parametrized bundler tests.

    Job types are data (the per-backend manifest keys), not an enum. The bundler tests drive
    ``JobRequiredFiles.is_valid_job_type`` from this mapping so a name absent from it (e.g.
    "invalid") is rejected with ``UnknownJobTypeError``.
    """
    # Mirrors the real fl-apps/nvflare/required_files.json contract (evaluation requires models.py +
    # evaluator.py).
    return {
        "standard": ["trainer.py", "config.json", "models.py"],
        "fed_opt": ["trainer.py", "config.json", "models.py"],
        "evaluation": ["evaluator.py", "config.json", "models.py"],
    }


@patch("flip_api.fl_services.services.fl_service.http_post")
def test_upload_app_calls_http_post(mock_post, model_id):
    body = IStartTrainingBody(
        project_id="proj",
        cohort_query="query",
        trusts=["client1"],
        bundle_urls=["http://s3-presigned-url/file1", "http://s3-presigned-url/file2"],
        job_credential="credential",
    )
    mock_post.return_value = {"status": "ok"}
    result = fl_service.upload_app(model_id, body, "endpoint")
    assert result == {"status": "ok"}


def _refusal(status_code: int, body) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "http://fl-api-net-1:8000/upload_app/m")
    response = httpx.Response(status_code, request=request, json=body)
    return httpx.HTTPStatusError(f"Client error '{status_code}'", request=request, response=response)


def _upload_body() -> IStartTrainingBody:
    return IStartTrainingBody(
        project_id="proj", cohort_query="query", trusts=["client1"], bundle_urls=[], job_credential="credential"
    )


@pytest.mark.parametrize(
    ("status_code", "body"),
    [
        (400, {"refusal": "Choose a supported aggregator", "detail": "private path /app/src"}),
        (400, {"detail": "Bundle URL returned a redirect: 'https://s3/b/f?X-Amz-Signature=private'."}),
        (500, {"detail": "Internal server error: boom"}),
    ],
)
@patch("flip_api.fl_services.services.fl_service.http_post")
def test_upload_app_preserves_http_error_for_shared_refusal_handling(mock_post, status_code, body, model_id):
    error = _refusal(status_code, body)
    mock_post.side_effect = error

    with pytest.raises(httpx.HTTPStatusError) as raised:
        fl_service.upload_app(model_id, _upload_body(), "http://fl-api-net-1:8000")

    assert raised.value is error


def test_get_submitted_job(model_id, fl_job_id, fake_session):
    result_proxy = MagicMock()
    result_proxy.first.return_value = (fl_job_id, "job-id")
    fake_session.exec.return_value = result_proxy
    assert fl_service.get_submitted_job(model_id, fake_session) == (fl_job_id, "job-id")


def test_add_fl_backend_job_id_updates_db(fl_job_id, fake_session):
    job = MagicMock()
    fake_session.get.return_value = job

    fl_service.add_fl_backend_job_id(fl_job_id, str(uuid4()), fake_session)

    fake_session.commit.assert_called_once()


@patch("flip_api.fl_services.services.fl_service.http_post")
def test_submit_job_raises_when_no_job_id(mock_post, fl_job_id, model_id, fake_session):
    mock_post.return_value = ""
    with pytest.raises(ValueError, match="No backend job id returned"):
        fl_service.submit_job(
            fl_job_id,
            "endpoint",
            model_id,
            fake_session,
            study="proj",
            trusts=["Trust_1"],
            fl_backend=FLBackend.FLOWER,
        )


# TODO add tests for fetch_server_status, fetch_client_status
@patch("flip_api.fl_services.services.fl_service.check_server_status")
def test_fetch_server_status_success(mock_check_server):
    mock_check_server.return_value = IServerStatus(status="running")
    status = fl_service.fetch_server_status("endpoint")
    assert status.status == "running"


@patch("flip_api.fl_services.services.fl_service.check_client_status")
def test_fetch_client_status_success(mock_check_client):
    mock_check_client.return_value = [
        IClientStatus(name="Trust_1", status=ClientStatus.NO_JOBS),
        IClientStatus(name="Trust_2", status=ClientStatus.NO_REPLY),
    ]
    status = fl_service.fetch_client_status("endpoint")
    assert status[0].name == "Trust_1"
    assert status[0].status == ClientStatus.NO_JOBS
    assert status[1].name == "Trust_2"
    assert status[1].status == ClientStatus.NO_REPLY


@pytest.mark.parametrize("row", [None, (uuid4(), None)], ids=["no-job", "never-submitted"])
def test_get_submitted_job_not_found(row, model_id, fake_session):
    result_proxy = MagicMock()
    result_proxy.first.return_value = row
    fake_session.exec.return_value = result_proxy
    with pytest.raises(ValueError, match=f"No backend job ID found for model_id {model_id}"):
        fl_service.get_submitted_job(model_id, fake_session)


def test_add_fl_backend_job_id_raises_if_job_missing(fl_job_id, fake_session):
    fake_session.get.return_value = None
    with pytest.raises(ValueError, match=f"FLJob with id {fl_job_id} not found"):
        fl_service.add_fl_backend_job_id(fl_job_id, str(uuid4()), fake_session)


@patch("flip_api.fl_services.services.fl_service.check_client_status")
def test_unavailable_clients_names_only_the_clients_not_connected(mock_get_status):
    mock_get_status.return_value = [
        IClientStatus(name="Trust_2", status=ClientStatus.NO_REPLY),
        IClientStatus(name="Trust_1", status=ClientStatus.NO_JOBS),
    ]

    # Trust_3 is not in the statuses at all, which counts as not connected.
    assert fl_service.unavailable_clients(["Trust_2", "Trust_1", "Trust_3"], "endpoint") == ["Trust_2", "Trust_3"]


@patch("flip_api.fl_services.services.fl_service.check_client_status")
def test_unavailable_clients_names_every_client_when_none_is_connected(mock_get_status):
    mock_get_status.return_value = []

    assert fl_service.unavailable_clients(["Trust_1", "Trust_2"], "endpoint") == ["Trust_1", "Trust_2"]


@patch("flip_api.fl_services.services.fl_service.check_client_status")
def test_unavailable_clients_never_raises_when_the_fl_api_reports_nothing(mock_get_status):
    """No statuses means nothing is known: no client is named and the submission goes ahead (#1133)."""
    mock_get_status.return_value = None

    assert fl_service.unavailable_clients(["Trust_1"], "endpoint") == []


@pytest.mark.parametrize("status_code", [200, 401, 500])
def test_fl_api_is_serving_counts_any_nvflare_answer(status_code):
    """NVFLARE's FL API only listens once its startup has reached the FL server, so any answer means it is serving."""
    with patch.object(fl_service.httpx, "get", return_value=httpx.Response(status_code)) as mock_get:
        assert fl_service.fl_api_is_serving("http://fl-api-net-1:8000", FLBackend.NVFLARE) is True

    # The health route takes no key, and redirects are not followed: the first answer is the answer.
    mock_get.assert_called_once_with(
        "http://fl-api-net-1:8000/health/", timeout=fl_service.FL_API_PROBE_TIMEOUT_SECONDS, follow_redirects=False
    )


_NOT_ANSWERING = pytest.mark.parametrize(
    "error",
    [httpx.ConnectError("Connection refused"), httpx.ConnectTimeout("timed out"), httpx.ReadTimeout("timed out")],
    ids=["refused", "connect-timeout", "read-timeout"],
)


@_NOT_ANSWERING
def test_fl_api_is_serving_is_false_when_the_nvflare_fl_api_does_not_answer(error, caplog):
    with patch.object(fl_service.httpx, "get", side_effect=error):
        assert fl_service.fl_api_is_serving("http://fl-api-net-1:8000", FLBackend.NVFLARE) is False
    assert "http://fl-api-net-1:8000 is not answering" in caplog.text


@pytest.mark.parametrize(
    "error", [httpx.UnsupportedProtocol("no scheme"), httpx.InvalidURL("bad")], ids=["no-scheme", "invalid-url"]
)
def test_fl_api_is_serving_leaves_a_malformed_endpoint_to_fail_the_run(error):
    """A misconfigured endpoint is not a restart to wait out: counted as serving, the run fails on it as before."""
    with patch.object(fl_service.httpx, "get", side_effect=error):
        assert fl_service.fl_api_is_serving("fl-api-net-1:8000", FLBackend.NVFLARE) is True


@pytest.mark.parametrize(("reply", "serving"), [({"status": "RUNNING"}, True), ({"status": "STOPPED"}, False)])
def test_fl_api_is_serving_asks_the_flower_fl_api_about_its_superlink(reply, serving, caplog):
    """Flower's FL API listens before its SuperLink is up and its /health looks no further, so the probe asks."""
    with patch.object(fl_service, "http_get", return_value=reply) as mock_get:
        assert fl_service.fl_api_is_serving("http://fl-api-net-2:8000", FLBackend.FLOWER) is serving

    mock_get.assert_called_once_with(
        "http://fl-api-net-2:8000/check_server_status", timeout=fl_service.FL_API_PROBE_TIMEOUT_SECONDS
    )
    assert ("its SuperLink is not running" in caplog.text) is not serving


@_NOT_ANSWERING
def test_fl_api_is_serving_is_false_when_the_flower_fl_api_does_not_answer(error):
    with patch.object(fl_service, "http_get", side_effect=error):
        assert fl_service.fl_api_is_serving("http://fl-api-net-2:8000", FLBackend.FLOWER) is False


def test_fl_api_is_serving_counts_a_flower_error_status_as_serving():
    """An error answer (a wrong FL API key, say) is not an outage: the run fails on it as before."""
    error = httpx.HTTPStatusError("401", request=httpx.Request("GET", "http://x"), response=httpx.Response(401))
    with patch.object(fl_service, "http_get", side_effect=error):
        assert fl_service.fl_api_is_serving("http://fl-api-net-2:8000", FLBackend.FLOWER) is True


@patch("flip_api.fl_services.services.fl_service.http_delete")
def test_abort_job_success(mock_delete):
    mock_delete.return_value = {"status": "aborted"}
    result = fl_service.abort_job("endpoint", "job-id")
    assert result == {"status": "aborted"}


@patch("flip_api.fl_services.services.fl_service.submit_job")
@patch("flip_api.fl_services.services.fl_service.upload_app")
@patch("flip_api.fl_services.services.fl_service.encrypt")
@patch("flip_api.fl_services.services.fl_scheduler_service.get_required_training_details")
def test_start_training_with_config(
    mock_get_required,
    mock_encrypt,
    mock_upload,
    mock_submit,
    model_id,
    fl_job_id,
    fake_session,
):
    mock_get_required.return_value = MagicMock(project_id="proj", cohort_query="query")
    mock_encrypt.return_value = "encrypted"
    fake_session.get.return_value = FLJob(id=fl_job_id, model_id=model_id)  # no GPU override stored
    fake_session.exec.return_value.one_or_none.return_value = JobStatus.IN_PROGRESS  # the job is still being prepared

    fl_service.start_training(
        model_id=model_id,
        fl_job_id=fl_job_id,
        clients=["client1"],
        endpoint="endpoint",
        bundle_urls=["url"],
        session=fake_session,
        fl_backend=FLBackend.FLOWER,
    )
    mock_upload.assert_called_once()
    mock_submit.assert_called_once()
    assert mock_submit.call_args.kwargs["trusts"] == ["client1"]
    assert mock_submit.call_args.kwargs["fl_backend"] == FLBackend.FLOWER
    mock_encrypt.assert_called_once_with("proj", context=PROJECT_ID_CONTEXT)


@patch("flip_api.fl_services.services.fl_service.submit_job")
@patch("flip_api.fl_services.services.fl_service.upload_app")
@patch("flip_api.fl_services.services.fl_service.encrypt", return_value="encrypted")
@patch("flip_api.fl_services.services.fl_scheduler_service.get_required_training_details")
def test_start_training_mints_a_job_credential_and_keeps_only_its_hash(
    mock_get_required,
    mock_encrypt,
    mock_upload,
    mock_submit,
    model_id,
    fl_job_id,
    fake_session,
):
    mock_get_required.return_value = MagicMock(project_id="proj", cohort_query="query")
    job = FLJob(id=fl_job_id, model_id=model_id)
    fake_session.get.return_value = job
    fake_session.exec.return_value.one.return_value = job
    fake_session.exec.return_value.one_or_none.return_value = JobStatus.IN_PROGRESS
    committed_before_upload = []
    mock_upload.side_effect = lambda *_: committed_before_upload.append(fake_session.commit.called)

    fl_service.start_training(
        model_id=model_id,
        fl_job_id=fl_job_id,
        clients=["client1"],
        endpoint="endpoint",
        bundle_urls=["url"],
        session=fake_session,
        fl_backend=FLBackend.FLOWER,
    )

    sent = mock_upload.call_args.args[1].job_credential
    assert len(sent) >= 43  # token_urlsafe(32)
    assert job.credential_hash == hash_job_credential(sent)
    assert job.credential_hash != sent
    # Stored before the FL API hears of the job, so its first callback already finds the hash.
    assert committed_before_upload == [True]


@pytest.mark.parametrize(
    ("statuses", "uploads"),
    [
        # A concurrent abort DELETEd the job before the prepare thread reached the upload: the gate
        # must fire before the (up to 900s) app transfer even starts.
        ([JobStatus.DELETED], 0),
        # The abort landed while upload_app was in flight: the second gate must stop the job from
        # being submitted to the fl-server (submit_job is the side effect that creates the backend
        # run and stamps fl_backend_job_id onto the DELETED row).
        ([JobStatus.IN_PROGRESS, JobStatus.DELETED], 1),
        # The prepare outlived FL_JOB_PREPARE_TIMEOUT_MINUTES: the job watchdog (#727) set the model to ERROR, which
        # marked the job COMPLETED and freed the net for the next job. A job that is no longer IN_PROGRESS must not
        # reach the fl-server, or the failed model would train alongside the next one.
        ([JobStatus.IN_PROGRESS, JobStatus.COMPLETED], 1),
    ],
    ids=["deleted-before-upload", "deleted-during-upload", "watchdog-completed"],
)
@patch("flip_api.fl_services.services.fl_service.submit_job")
@patch("flip_api.fl_services.services.fl_service.upload_app")
@patch("flip_api.fl_services.services.fl_service.encrypt", return_value="encrypted")
@patch("flip_api.fl_services.services.fl_scheduler_service.get_required_training_details")
def test_start_training_stops_when_job_no_longer_in_progress(
    mock_get_required,
    mock_encrypt,
    mock_upload,
    mock_submit,
    statuses,
    uploads,
    model_id,
    fl_job_id,
    fake_session,
):
    mock_get_required.return_value = MagicMock(project_id="proj", cohort_query="query")
    fake_session.get.return_value = FLJob(id=fl_job_id, model_id=model_id)  # no GPU override stored
    fake_session.exec.return_value.one_or_none.side_effect = statuses

    with pytest.raises(JobAbortedError):
        fl_service.start_training(
            model_id=model_id,
            fl_job_id=fl_job_id,
            clients=["client1"],
            endpoint="endpoint",
            bundle_urls=["url"],
            session=fake_session,
            fl_backend=FLBackend.FLOWER,
        )

    assert mock_upload.call_count == uploads
    mock_submit.assert_not_called()


@patch("flip_api.fl_services.services.fl_service.JobRequiredFiles.is_valid_job_type", return_value=True)
@patch("flip_api.fl_services.services.fl_service.verify_bundle_paths")
@patch("flip_api.fl_services.services.fl_service.JobRequiredFiles.get_required_files")
@patch("flip_api.fl_services.services.fl_service.S3Client")
def test_bundle_nvflare_application_success(
    mock_s3, mock_required, mock_verify, mock_is_valid, model_id, mocked_settings
):
    base_dir = mocked_settings.FL_APP_BASE_DIR
    model_bucket = mocked_settings.SCANNED_MODEL_FILES_BUCKET
    dest_bucket = mocked_settings.FL_APP_DESTINATION_BUCKET

    # Base application template on the local FL_APP_BASE_DIR tree
    write_base_tree(base_dir, "nvflare", "standard", ["app/file1.py", "meta.json"])

    mock_client = mock_s3.return_value
    # Ensure get_object returns a body whose read() yields the config.json bytes
    mock_client.get_object.return_value = _config_json({"job_type": "standard"})
    mock_required.return_value = ["trainer.py", "validator.py", "models.py", "config.json"]
    mock_client.list_objects.side_effect = [
        [
            f"{model_bucket}/{model_id}/validator.py",
            f"{model_bucket}/{model_id}/trainer.py",
            f"{model_bucket}/{model_id}/models.py",
            f"{model_bucket}/{model_id}/config.json",
        ],
        [],  # Destination bucket (clear check)
    ]
    mock_client.copy_object.return_value = None
    mock_client.object_exists.return_value = False  # No files exist yet
    mock_verify.return_value = None

    dest_bucket_s3_path = fl_service.bundle_nvflare_application(model_id)

    assert dest_bucket_s3_path == f"{dest_bucket}/{model_id}"

    # Base files are uploaded from the local tree into the destination bundle
    mock_client.upload_file.assert_any_call(
        str(Path(base_dir) / "nvflare/standard/app/file1.py"),
        f"{dest_bucket}/{model_id}/app/file1.py",
    )
    # User model files are copied (S3 -> S3) into each app*/custom/
    mock_client.copy_object.assert_any_call(
        f"{model_bucket}/{model_id}/validator.py",
        f"{dest_bucket}/{model_id}/app/custom/validator.py",
    )


@patch("flip_api.fl_services.services.fl_service.JobRequiredFiles.is_valid_job_type", return_value=True)
@patch("flip_api.fl_services.services.fl_service.verify_bundle_paths")
@patch("flip_api.fl_services.services.fl_service.JobRequiredFiles.get_required_files")
@patch("flip_api.fl_services.services.fl_service.S3Client")
def test_bundle_nvflare_application_multi_site_template(
    mock_s3, mock_required, mock_verify, mock_is_valid, model_id, mocked_settings
):
    """A per-site ``app_site-N/`` folder beside ``app/`` is bundled and populated like ``app/``.

    The allowlist walk keeps FLARE's multi-site layout (FLIP#1008 review): both folders are
    mirrored from the local tree, and the researcher's files land in each folder's ``custom/``.
    """
    base_dir = mocked_settings.FL_APP_BASE_DIR
    model_bucket = mocked_settings.SCANNED_MODEL_FILES_BUCKET
    dest_bucket = mocked_settings.FL_APP_DESTINATION_BUCKET

    write_base_tree(
        base_dir,
        "nvflare",
        "standard",
        ["app/config/config_fed_server.json", "app_site-1/config/config_fed_client.json", "meta.json"],
    )

    mock_client = mock_s3.return_value
    mock_client.get_object.return_value = _config_json({"job_type": "standard"})
    mock_required.return_value = ["trainer.py", "config.json"]
    mock_client.list_objects.side_effect = [
        [f"{model_bucket}/{model_id}/trainer.py", f"{model_bucket}/{model_id}/config.json"],
        [],  # Destination bucket (clear check)
    ]
    mock_client.copy_object.return_value = None
    mock_client.object_exists.return_value = False
    mock_verify.return_value = None

    fl_service.bundle_nvflare_application(model_id)

    for rel in ("app/config/config_fed_server.json", "app_site-1/config/config_fed_client.json", "meta.json"):
        mock_client.upload_file.assert_any_call(
            str(Path(base_dir) / "nvflare/standard" / rel), f"{dest_bucket}/{model_id}/{rel}"
        )
    for app in ("app", "app_site-1"):
        mock_client.copy_object.assert_any_call(
            f"{model_bucket}/{model_id}/trainer.py", f"{dest_bucket}/{model_id}/{app}/custom/trainer.py"
        )


EVAL_MODELS = {"models": {"arkplus": {"checkpoint": "weights.pt", "path": "ArkPlus"}}}


# The checkpoint (an evaluation job's models[].checkpoint, or a standard job's top-level SERVER_CHECKPOINT) is copied
# once to a server-only ``server_checkpoints/`` prefix, NOT into any ``app*/custom/`` — so FLARE's deploy_map never
# ships it to clients. "evaluation_client_api" is the pre-rename alias: _normalise_job_type resolves it to
# "evaluation" BEFORE manifest validation and the base-dir lookup, so a pre-rename model bundles from the plain-name
# template — there is no alias directory.
@pytest.mark.parametrize(
    ("job_type", "template", "config_extra", "checkpoint", "ordinary_file", "required"),
    [
        ("evaluation", "evaluation", EVAL_MODELS, "weights.pt", "evaluator.py", ["config.json", "evaluator.py"]),
        (
            "evaluation_client_api",
            "evaluation",
            EVAL_MODELS,
            "weights.pt",
            "evaluator.py",
            ["config.json", "evaluator.py"],
        ),
        ("inference", "inference", EVAL_MODELS, "weights.pt", "inference.py", ["config.json", "inference.py"]),
        (
            "standard",
            "standard",
            {"SERVER_CHECKPOINT": "pretrained_weights.pt"},
            "pretrained_weights.pt",
            "trainer.py",
            ["trainer.py", "validator.py", "config.json", "models.py"],
        ),
    ],
    ids=["evaluation", "evaluation_client_api", "inference", "standard"],
)
@patch("flip_api.fl_services.services.fl_service.JobRequiredFiles.is_valid_job_type", return_value=True)
@patch("flip_api.fl_services.services.fl_service.verify_bundle_paths")
@patch("flip_api.fl_services.services.fl_service.JobRequiredFiles.get_required_files")
@patch("flip_api.fl_services.services.fl_service.S3Client")
def test_bundle_nvflare_application_diverts_server_checkpoint(
    mock_s3,
    mock_required,
    mock_verify,
    mock_is_valid,
    job_type,
    template,
    config_extra,
    checkpoint,
    ordinary_file,
    required,
    model_id,
    mocked_settings,
):
    base_dir = mocked_settings.FL_APP_BASE_DIR
    model_bucket = mocked_settings.SCANNED_MODEL_FILES_BUCKET
    dest_bucket = mocked_settings.FL_APP_DESTINATION_BUCKET

    # The tree lives under the RESOLVED name only — proving the alias path reads it from there.
    write_base_tree(base_dir, "nvflare", template, ["app/custom/flip.py", "meta.json"])

    mock_client = mock_s3.return_value
    mock_client.get_object.return_value = _config_json({"job_type": job_type, **config_extra})
    mock_required.return_value = required
    mock_client.list_objects.side_effect = [
        [f"{model_bucket}/{model_id}/{f}" for f in required + [checkpoint]],
        [],  # destination bucket empty (clear check)
    ]
    mock_client.copy_object.return_value = None
    mock_client.object_exists.return_value = False
    mock_verify.return_value = None

    fl_service.bundle_nvflare_application(model_id)

    # Checkpoint diverted to the server-only prefix (copied once, not per app folder).
    mock_client.copy_object.assert_any_call(
        f"{model_bucket}/{model_id}/{checkpoint}",
        f"{dest_bucket}/{model_id}/server_checkpoints/{checkpoint}",
    )
    # Checkpoint must NOT be copied into any app*/custom/.
    for call in mock_client.copy_object.call_args_list:
        args, _ = call
        if len(args) >= 2:
            assert not args[1].endswith(f"/custom/{checkpoint}"), "checkpoint must not be bundled into custom/"
    # Non-checkpoint model files still land in app/custom/.
    mock_client.copy_object.assert_any_call(
        f"{model_bucket}/{model_id}/{ordinary_file}",
        f"{dest_bucket}/{model_id}/app/custom/{ordinary_file}",
    )
    # verify_bundle_paths is told which files were diverted.
    _, verify_kwargs = mock_verify.call_args
    assert verify_kwargs["server_checkpoints"] == {checkpoint}


# An inference job may name a model the trust's image already holds: an empty ``models`` entry. Nothing is then
# diverted to the server, and the app's files reach the clients as usual.
@patch("flip_api.fl_services.services.fl_service.JobRequiredFiles.is_valid_job_type", return_value=True)
@patch("flip_api.fl_services.services.fl_service.verify_bundle_paths")
@patch("flip_api.fl_services.services.fl_service.JobRequiredFiles.get_required_files")
@patch("flip_api.fl_services.services.fl_service.S3Client")
def test_bundle_nvflare_application_inference_without_checkpoint(
    mock_s3, mock_required, mock_verify, mock_is_valid, model_id, mocked_settings
):
    model_bucket = mocked_settings.SCANNED_MODEL_FILES_BUCKET
    dest_bucket = mocked_settings.FL_APP_DESTINATION_BUCKET
    required = ["config.json", "inference.py"]
    write_base_tree(mocked_settings.FL_APP_BASE_DIR, "nvflare", "inference", ["app/custom/flip.py", "meta.json"])

    mock_client = mock_s3.return_value
    mock_client.get_object.return_value = _config_json({"job_type": "inference", "models": {"totalsegmentator": {}}})
    mock_required.return_value = required
    mock_client.list_objects.side_effect = [[f"{model_bucket}/{model_id}/{f}" for f in required], []]
    mock_client.copy_object.return_value = None
    mock_client.object_exists.return_value = False
    mock_verify.return_value = None

    fl_service.bundle_nvflare_application(model_id)

    destinations = [call.args[1] for call in mock_client.copy_object.call_args_list if len(call.args) >= 2]
    assert not any("/server_checkpoints/" in destination for destination in destinations)
    assert f"{dest_bucket}/{model_id}/app/custom/inference.py" in destinations
    _, verify_kwargs = mock_verify.call_args
    assert verify_kwargs["server_checkpoints"] == set()


@patch("flip_api.fl_services.services.fl_service.JobRequiredFiles.is_valid_job_type", return_value=True)
@patch("flip_api.fl_services.services.fl_service.verify_bundle_paths")
@patch("flip_api.fl_services.services.fl_service.JobRequiredFiles.get_required_files")
@patch("flip_api.fl_services.services.fl_service.S3Client")
@patch("flip_api.fl_services.services.fl_service.logger")
def test_bundle_nvflare_application_model_files_overwrite(
    mock_logger, mock_s3, mock_required, mock_verify, mock_is_valid, model_id, mocked_settings
):
    """
    Test that if a file in the model files has the same name as a file in the base application, the model file is not
    copied and a warning is logged.
    """
    base_dir = mocked_settings.FL_APP_BASE_DIR
    model_bucket = mocked_settings.SCANNED_MODEL_FILES_BUCKET
    dest_bucket = mocked_settings.FL_APP_DESTINATION_BUCKET

    # Base template contains flip.py under app/custom — a name the researcher must not overwrite
    write_base_tree(
        base_dir, "nvflare", "standard", ["app/custom/flip.py", "app/config/config_fed_client.json", "meta.json"]
    )

    mock_client = mock_s3.return_value
    # config.json with job_type standard
    mock_client.get_object.return_value = _config_json({"job_type": "standard"})
    mock_required.return_value = ["trainer.py", "validator.py", "config.json"]
    # Model files
    model_files = [
        f"{model_bucket}/{model_id}/trainer.py",
        f"{model_bucket}/{model_id}/validator.py",
        f"{model_bucket}/{model_id}/config.json",
        f"{model_bucket}/{model_id}/meta.json",
        f"{model_bucket}/{model_id}/flip.py",  # user trying to overwrite the flip.py in base with one in model files
    ]
    # Destination bucket is empty at first
    mock_client.list_objects.side_effect = [
        model_files,  # model bucket
        [],  # dest bucket (empty, clear check)
    ]
    mock_client.copy_object.return_value = None
    mock_verify.return_value = None

    # Simulate flip.py already exists when copying model files
    def object_exists_side_effect(key):
        if key.endswith("flip.py"):
            return True
        return False

    mock_client.object_exists.side_effect = object_exists_side_effect

    fl_service.bundle_nvflare_application(model_id)

    # Check that logger.warning was called with the message for the file
    mock_logger.warning.assert_any_call(
        "The file name flip.py is reserved for this base application, which contains a file with the same name. The "
        "researcher can't overwrite it. Skipping upload from model files."
    )

    # Verify flip.py was NOT copied from model files to destination
    model_flip_src_path = f"{model_bucket}/{model_id}/flip.py"
    model_flip_dst_path = f"{dest_bucket}/{model_id}/app/custom/flip.py"

    for call in mock_client.copy_object.call_args_list:
        args, _ = call
        if len(args) >= 2:
            assert not (args[0] == model_flip_src_path and args[1] == model_flip_dst_path), (
                "Model flip.py should not have been copied when destination already exists"
            )


@patch("flip_api.fl_services.services.fl_service.JobRequiredFiles.is_valid_job_type")
@patch("flip_api.fl_services.services.fl_service.verify_bundle_paths")
@patch("flip_api.fl_services.services.fl_service.JobRequiredFiles.get_required_files")
@patch("flip_api.fl_services.services.fl_service.S3Client")
@pytest.mark.parametrize(
    "job_type",
    [
        "standard",
        "fed_opt",
        "evaluation",
        "invalid",
    ],
)
@pytest.mark.parametrize(
    ("backend", "root_file"), [(FLBackend.NVFLARE, "meta.json"), (FLBackend.FLOWER, "pyproject.toml")]
)
def test_bundle_application_file_wrong_job_type_in_config(
    mock_s3,
    mock_required,
    mock_verify,
    mock_is_valid,
    model_id,
    mocked_settings,
    job_type,
    backend,
    root_file,
    mock_job_types_file,
):
    """
    Test that providing an invalid job type into the config.json raises an error while providing valid
    job types does not.

    Mocks the required files to be consistent with the job type provided in the config, so that the only reason for
    failure in the invalid case is the wrong job type. Validity is driven by the manifest keys
    (mock_job_types_file), so "invalid" is rejected.
    """
    base_dir = mocked_settings.FL_APP_BASE_DIR
    model_bucket = mocked_settings.SCANNED_MODEL_FILES_BUCKET

    # A base template exists for the parametrized job_type (unused for the "invalid" run, which is
    # rejected before the base directory is ever walked).
    write_base_tree(base_dir, backend, job_type, ["app/file1.py", root_file])

    mock_is_valid.side_effect = lambda jt, backend: jt in mock_job_types_file
    mock_client = mock_s3.return_value
    # Return a config.json containing the job_type string for this parametrized run
    mock_client.get_object.return_value = _config_json({"job_type": job_type})
    mock_required.return_value = ["trainer.py", "validator.py", "models.py", "config.json"]
    mock_client.list_objects.side_effect = [
        [
            f"{model_bucket}/{model_id}/validator.py",
            f"{model_bucket}/{model_id}/trainer.py",
            f"{model_bucket}/{model_id}/models.py",
            f"{model_bucket}/{model_id}/config.json",
        ],
        [],  # Destination bucket (clear check)
    ]
    mock_client.copy_object.return_value = None
    mock_client.object_exists.return_value = False  # No files exist yet
    mock_verify.return_value = None

    bundle = (
        fl_service.bundle_nvflare_application if backend == FLBackend.NVFLARE else fl_service.bundle_flower_application
    )
    if job_type == "invalid":
        with pytest.raises(fl_service.UnknownJobTypeError, match=f"Unknown job_type in config.json: {job_type}"):
            _ = bundle(model_id)
    else:
        dest_bucket_s3_path = bundle(model_id)
        assert dest_bucket_s3_path == f"{mocked_settings.FL_APP_DESTINATION_BUCKET}/{model_id}"


@patch("flip_api.fl_services.services.fl_service.verify_bundle_paths")
@patch("flip_api.fl_services.services.fl_service.JobRequiredFiles.get_required_files")
@patch("flip_api.fl_services.services.fl_service.S3Client")
def test_bundle_nvflare_application_wrong_files(mock_s3, mock_required, mock_verify, mocked_settings, model_id):
    base_dir = mocked_settings.FL_APP_BASE_DIR
    model_bucket = mocked_settings.SCANNED_MODEL_FILES_BUCKET

    write_base_tree(base_dir, "nvflare", "standard", ["app/file1.py", "meta.json"])

    mock_client = mock_s3.return_value
    # Provide an empty JSON config for tests that include config.json in model files
    mock_client.get_object.return_value = _config_json({})
    mock_required.return_value = ["trainer.py", "validator.py", "models.py", "config.json"]
    mock_client.list_objects.side_effect = [
        [
            f"{model_bucket}/{model_id}/validator.py",
            f"{model_bucket}/{model_id}/models.py",
            f"{model_bucket}/{model_id}/config.json",
        ],  # Missing trainer.py
        [],  # Destination bucket (clear check)
    ]
    mock_client.copy_object.return_value = None
    mock_verify.return_value = None

    with pytest.raises(FileNotFoundError, match="Missing required files for job type standard: trainer.py."):
        _ = fl_service.bundle_nvflare_application(model_id)


@patch("flip_api.fl_services.services.fl_service.JobRequiredFiles.is_valid_job_type", return_value=True)
@patch("flip_api.fl_services.services.fl_service.JobRequiredFiles.get_required_files")
@patch("flip_api.fl_services.services.fl_service.S3Client")
def test_bundle_flower_application_success(mock_s3, mock_required, mock_is_valid, model_id, mocked_settings):
    base_dir = mocked_settings.FL_APP_BASE_DIR
    model_bucket = mocked_settings.SCANNED_MODEL_FILES_BUCKET
    dest_bucket = mocked_settings.FL_APP_DESTINATION_BUCKET

    write_base_tree(base_dir, "flower", "standard", ["app/server_app.py", "pyproject.toml"])

    mock_client = mock_s3.return_value
    mock_client.get_object.return_value = _config_json({"job_type": "standard"})
    mock_required.return_value = ["client_app.py", "models.py"]
    mock_client.list_objects.side_effect = [
        [
            f"{model_bucket}/{model_id}/client_app.py",
            f"{model_bucket}/{model_id}/models.py",
            f"{model_bucket}/{model_id}/config.json",
        ],
        [],  # Destination bucket (clear check)
        [
            f"{dest_bucket}/{model_id}/app/server_app.py",
            f"{dest_bucket}/{model_id}/pyproject.toml",
            f"{dest_bucket}/{model_id}/app/client_app.py",
            f"{dest_bucket}/{model_id}/app/models.py",
            f"{dest_bucket}/{model_id}/app/config.json",
        ],
    ]
    mock_client.copy_object.return_value = None
    mock_client.object_exists.return_value = False

    dest_bucket_s3_path = fl_service.bundle_flower_application(model_id)

    assert dest_bucket_s3_path == f"{dest_bucket}/{model_id}"
    # Base files are uploaded from the local tree (nested app/ and root pyproject.toml both mirror 1:1)
    mock_client.upload_file.assert_any_call(
        str(Path(base_dir) / "flower/standard/app/server_app.py"),
        f"{dest_bucket}/{model_id}/app/server_app.py",
    )
    mock_client.upload_file.assert_any_call(
        str(Path(base_dir) / "flower/standard/pyproject.toml"),
        f"{dest_bucket}/{model_id}/pyproject.toml",
    )
    # User model files are copied (S3 -> S3) into app/
    mock_client.copy_object.assert_any_call(
        f"{model_bucket}/{model_id}/client_app.py",
        f"{dest_bucket}/{model_id}/app/client_app.py",
    )


@patch("flip_api.fl_services.services.fl_service.JobRequiredFiles.is_valid_job_type", return_value=True)
@patch("flip_api.fl_services.services.fl_service.JobRequiredFiles.get_required_files")
@patch("flip_api.fl_services.services.fl_service.S3Client")
@patch("flip_api.fl_services.services.fl_service.logger")
def test_bundle_flower_application_model_files_overwrite(
    mock_logger, mock_s3, mock_required, mock_is_valid, model_id, mocked_settings
):
    base_dir = mocked_settings.FL_APP_BASE_DIR
    model_bucket = mocked_settings.SCANNED_MODEL_FILES_BUCKET
    dest_bucket = mocked_settings.FL_APP_DESTINATION_BUCKET

    # Base template contains server_app.py — a name the researcher must not overwrite
    write_base_tree(base_dir, "flower", "standard", ["app/server_app.py", "pyproject.toml"])

    mock_client = mock_s3.return_value
    mock_client.get_object.return_value = _config_json({"job_type": "standard"})
    mock_required.return_value = ["client_app.py", "models.py"]
    model_files = [
        f"{model_bucket}/{model_id}/client_app.py",
        f"{model_bucket}/{model_id}/models.py",
        f"{model_bucket}/{model_id}/config.json",
        f"{model_bucket}/{model_id}/server_app.py",
    ]
    mock_client.list_objects.side_effect = [
        model_files,
        [],  # Destination bucket (clear check)
        [
            f"{dest_bucket}/{model_id}/app/server_app.py",
            f"{dest_bucket}/{model_id}/pyproject.toml",
            f"{dest_bucket}/{model_id}/app/client_app.py",
            f"{dest_bucket}/{model_id}/app/models.py",
            f"{dest_bucket}/{model_id}/app/config.json",
        ],
    ]
    mock_client.copy_object.return_value = None

    def object_exists_side_effect(key):
        if key.endswith("server_app.py"):
            return True
        return False

    mock_client.object_exists.side_effect = object_exists_side_effect

    fl_service.bundle_flower_application(model_id)

    mock_logger.warning.assert_any_call(
        "The file name server_app.py is reserved for this base application, which contains a file with the same "
        "name. The researcher can't overwrite it. Skipping upload from model files."
    )

    model_src_path = f"{model_bucket}/{model_id}/server_app.py"
    model_dst_path = f"{dest_bucket}/{model_id}/app/server_app.py"

    for call in mock_client.copy_object.call_args_list:
        args, _ = call
        if len(args) >= 2:
            assert not (args[0] == model_src_path and args[1] == model_dst_path), (
                "Model server_app.py should not have been copied when destination already exists"
            )


@patch("flip_api.fl_services.services.fl_service.JobRequiredFiles.get_required_files")
@patch("flip_api.fl_services.services.fl_service.S3Client")
def test_bundle_flower_application_wrong_files(mock_s3, mock_required, mocked_settings, model_id):
    base_dir = mocked_settings.FL_APP_BASE_DIR
    model_bucket = mocked_settings.SCANNED_MODEL_FILES_BUCKET

    write_base_tree(base_dir, "flower", "standard", ["app/server_app.py", "pyproject.toml"])

    mock_client = mock_s3.return_value
    mock_client.get_object.return_value = _config_json({})
    mock_required.return_value = ["client_app.py", "models.py"]
    mock_client.list_objects.side_effect = [
        [
            f"{model_bucket}/{model_id}/client_app.py",
            f"{model_bucket}/{model_id}/config.json",
        ],  # Missing models.py
        [],  # Destination bucket (clear check)
    ]
    mock_client.copy_object.return_value = None

    with pytest.raises(FileNotFoundError, match="Missing required files for job type standard: models.py."):
        _ = fl_service.bundle_flower_application(model_id)


@pytest.mark.parametrize("checkpoint", [None, "weights.pt", "nested/pretrained.pt"])
def test_verify_bundle_paths_success(model_id, mocked_settings, checkpoint):
    model_bucket = mocked_settings.SCANNED_MODEL_FILES_BUCKET
    dest_bucket = mocked_settings.FL_APP_DESTINATION_BUCKET

    model_bucket_s3_path = f"{model_bucket}/{model_id}"
    dest_bucket_s3_path = f"{dest_bucket}/{model_id}"

    # Relative paths of the base files we uploaded 1:1 into destination
    base_rel_paths = [
        "app_site1/config/config_fed_client.json",
        "app_site1/custom/flip.py",
        "app_site2/config/config_fed_server.json",
        "app_site2/custom/flip.py",
    ]

    # Model files we copied into each app*/custom/, and meta.json once at root
    model_files = [
        f"{model_bucket_s3_path}/trainer.py",
        f"{model_bucket_s3_path}/validator.py",
        f"{model_bucket_s3_path}/config.json",
        f"{model_bucket_s3_path}/meta.json",
    ]
    if checkpoint:
        model_files.append(f"{model_bucket_s3_path}/{checkpoint}")

    app_folders = {"app_site1", "app_site2"}

    # What we expect in destination after bundling
    expected_dest_keys = set()

    # base mirrored
    for rel in base_rel_paths:
        expected_dest_keys.add(f"{dest_bucket_s3_path}/{rel}")

    # meta.json once
    expected_dest_keys.add(f"{dest_bucket_s3_path}/meta.json")

    # model files into each app/custom (skip meta.json)
    for file in model_files:
        rel = file.replace(f"{model_bucket_s3_path}/", "", 1)
        if rel == "meta.json":
            continue
        if rel == checkpoint:
            expected_dest_keys.add(f"{dest_bucket_s3_path}/server_checkpoints/{rel}")
            continue
        for app in app_folders:
            expected_dest_keys.add(f"{dest_bucket_s3_path}/{app}/custom/{rel}")

    mock_s3 = MagicMock()
    mock_s3.list_objects.return_value = list(expected_dest_keys)

    # Should not raise
    fl_service.verify_bundle_paths(
        s3=mock_s3,
        fl_backend=FLBackend.NVFLARE,
        base_rel_paths=base_rel_paths,
        model_files=model_files,
        app_folders=app_folders,
        model_bucket_s3_path=model_bucket_s3_path,
        dest_bucket_s3_path=dest_bucket_s3_path,
        server_checkpoints={checkpoint} if checkpoint else None,
    )

    mock_s3.list_objects.assert_called_once_with(dest_bucket_s3_path)


@pytest.mark.parametrize(
    ("backend", "root_file", "model_dir", "meta_path"),
    [
        (FLBackend.NVFLARE, "meta.json", "app/custom", "meta.json"),
        (FLBackend.FLOWER, "pyproject.toml", "app", "app/meta.json"),
    ],
)
@pytest.mark.parametrize("unexpected_path", [None, ".venv/pyvenv.cfg", "server_checkpoints/stale.pt"])
@patch("flip_api.fl_services.services.fl_service.JobRequiredFiles.is_valid_job_type", return_value=True)
@patch("flip_api.fl_services.services.fl_service.JobRequiredFiles.get_required_files")
@patch("flip_api.fl_services.services.fl_service.S3Client")
def test_bundle_application_verifies_exact_destination(
    mock_s3,
    mock_required,
    mock_is_valid,
    mocked_settings,
    model_id,
    backend,
    root_file,
    model_dir,
    meta_path,
    unexpected_path,
):
    """Both bundlers reject leftover objects, including undeclared server checkpoints."""
    write_base_tree(mocked_settings.FL_APP_BASE_DIR, backend, "standard", ["app/server.py", root_file])
    source = f"{mocked_settings.SCANNED_MODEL_FILES_BUCKET}/{model_id}"
    destination = f"{mocked_settings.FL_APP_DESTINATION_BUCKET}/{model_id}"
    model_files = [f"{source}/{rel}" for rel in ("config.json", "trainer.py", "meta.json")]
    expected = {
        f"{destination}/app/server.py",
        f"{destination}/{root_file}",
        f"{destination}/{model_dir}/config.json",
        f"{destination}/{model_dir}/trainer.py",
        f"{destination}/{meta_path}",
    }
    actual = expected | ({f"{destination}/{unexpected_path}"} if unexpected_path else set())
    mock_client = mock_s3.return_value
    mock_client.get_object.return_value = _config_json({"job_type": "standard"})
    mock_client.list_objects.side_effect = [model_files, [], sorted(actual)]
    mock_client.object_exists.return_value = False
    mock_required.return_value = ["config.json", "trainer.py"]
    bundle = (
        fl_service.bundle_nvflare_application if backend == FLBackend.NVFLARE else fl_service.bundle_flower_application
    )

    if unexpected_path:
        with pytest.raises(RuntimeError, match="1 unexpected files") as error:
            bundle(model_id)
        assert f"{destination}/{unexpected_path}" in str(error.value)
        assert "exactly the expected files" in str(error.value)
    else:
        assert bundle(model_id) == destination


@mock_aws
def test_bundle_verification_and_cleanup_cover_keys_after_first_s3_page(monkeypatch):
    """A stale 1,001st key is rejected; a legitimate large bundle can be listed and cleared."""
    for variable in ("AWS_PROFILE", "AWS_DEFAULT_PROFILE", "AWS_ENDPOINT_URL", "AWS_ENDPOINT_URL_S3"):
        monkeypatch.delenv(variable, raising=False)
    boto = boto3.client("s3", region_name="us-east-1")
    boto.create_bucket(Bucket="large-bundle")
    base_rel_paths = [f"app/file{i:04d}.py" for i in range(1000)]
    for rel in base_rel_paths:
        boto.put_object(Bucket="large-bundle", Key=f"model/{rel}", Body=b"x")
    settings = MagicMock(AWS_REGION="us-east-1", S3_PUBLIC_ENDPOINT_URL=None)
    with patch("flip_api.utils.s3_client.get_settings", return_value=settings):
        s3 = S3Client()
        destination = "s3://large-bundle/model"
        verification = {
            "s3": s3,
            "fl_backend": FLBackend.NVFLARE,
            "base_rel_paths": base_rel_paths,
            "model_files": [],
            "app_folders": {"app"},
            "model_bucket_s3_path": "s3://source/model",
            "dest_bucket_s3_path": destination,
        }
        stale_key = "model/zzz-stale.py"
        boto.put_object(Bucket="large-bundle", Key=stale_key, Body=b"stale")
        with pytest.raises(RuntimeError, match="1 unexpected files") as error:
            fl_service.verify_bundle_paths(**verification)
        assert f"s3://large-bundle/{stale_key}" in str(error.value)

        result = s3.delete_objects(s3.list_objects(destination))
        assert len(result["large-bundle"]["Deleted"]) == 1001
        assert s3.list_objects(destination) == []
        base_rel_paths.append("app/file1000.py")
        for rel in base_rel_paths:
            boto.put_object(Bucket="large-bundle", Key=f"model/{rel}", Body=b"rerun")
        fl_service.verify_bundle_paths(**verification)
        assert len(fl_service.get_bundle_urls(destination)) == 1001


def test_verify_bundle_paths_raises_on_missing_file(model_id, mocked_settings):
    model_bucket = mocked_settings.SCANNED_MODEL_FILES_BUCKET
    dest_bucket = mocked_settings.FL_APP_DESTINATION_BUCKET

    model_bucket_s3_path = f"{model_bucket}/{model_id}"
    dest_bucket_s3_path = f"{dest_bucket}/{model_id}"

    base_rel_paths = [
        "app_site1/custom/flip.py",
    ]
    model_files = [
        f"{model_bucket_s3_path}/trainer.py",
        f"{model_bucket_s3_path}/meta.json",
    ]
    app_folders = {"app_site1"}

    # Build the full expected set (same logic as the helper)
    expected_dest_keys = set()

    for rel in base_rel_paths:
        expected_dest_keys.add(f"{dest_bucket_s3_path}/{rel}")

    expected_dest_keys.add(f"{dest_bucket_s3_path}/meta.json")

    for file in model_files:
        rel = file.replace(f"{model_bucket_s3_path}/", "", 1)
        if rel == "meta.json":
            continue
        for app in app_folders:
            expected_dest_keys.add(f"{dest_bucket_s3_path}/{app}/custom/{rel}")

    # Remove one expected key to simulate failed copy
    missing_key = next(iter(expected_dest_keys))
    actual_dest_keys = set(expected_dest_keys)
    actual_dest_keys.remove(missing_key)

    mock_s3 = MagicMock()
    mock_s3.list_objects.return_value = list(actual_dest_keys)

    with pytest.raises(RuntimeError, match=r"missing files"):
        fl_service.verify_bundle_paths(
            s3=mock_s3,
            fl_backend=FLBackend.NVFLARE,
            base_rel_paths=base_rel_paths,
            model_files=model_files,
            app_folders=app_folders,
            model_bucket_s3_path=model_bucket_s3_path,
            dest_bucket_s3_path=dest_bucket_s3_path,
        )


@patch("flip_api.fl_services.services.fl_service.S3Client")
def test_get_bundle_urls_success(mock_s3, mocked_settings, model_id):
    mock_client = mock_s3.return_value

    # build the expected path exactly like prod code
    expected_s3_path = f"{mocked_settings.FL_APP_DESTINATION_BUCKET}/{model_id}"

    files = [
        f"s3://dest/{model_id}/file1.csv",
        f"s3://dest/{model_id}/file2.csv",
    ]
    mock_client.list_objects.return_value = files
    mock_client.get_presigned_url.side_effect = [
        "https://dest/file1.csv",
        "https://dest/file2.csv",
    ]

    urls = fl_service.get_bundle_urls(expected_s3_path)

    assert urls == ["https://dest/file1.csv", "https://dest/file2.csv"]
    mock_client.list_objects.assert_called_once_with(expected_s3_path)
    # The fl-api fetches bundles over the docker network, so the URLs are signed for the internal endpoint.
    mock_client.get_presigned_url.assert_any_call(files[0], audience=PresignAudience.INTERNAL)
    mock_client.get_presigned_url.assert_any_call(files[1], audience=PresignAudience.INTERNAL)


@patch("flip_api.fl_services.services.fl_service.S3Client")
def test_get_bundle_urls_list_objects_failure(mock_s3, mocked_settings, model_id):
    mock_client = mock_s3.return_value
    mock_client.list_objects.side_effect = Exception("boom")

    # build the expected path exactly like prod code
    expected_s3_path = f"{mocked_settings.FL_APP_DESTINATION_BUCKET}/{model_id}"

    with pytest.raises(RuntimeError) as exc:
        fl_service.get_bundle_urls(expected_s3_path)

    # message contains context
    assert "Failed to list objects in S3 bucket" in str(exc.value)
    assert str(model_id) in str(exc.value)

    # presigning never attempted
    mock_client.get_presigned_url.assert_not_called()


@patch("flip_api.fl_services.services.fl_service.S3Client")
def test_get_bundle_urls_presign_failure(mock_s3, mocked_settings, model_id):
    mock_client = mock_s3.return_value
    files = [
        f"s3://dest/{model_id}/file1.csv",
        f"s3://dest/{model_id}/file2.csv",
    ]
    mock_client.list_objects.return_value = files
    mock_client.get_presigned_url.side_effect = Exception("presign exploded")

    # build the expected path exactly like prod code
    expected_s3_path = f"{mocked_settings.FL_APP_DESTINATION_BUCKET}/{model_id}"

    with pytest.raises(RuntimeError) as exc:
        fl_service.get_bundle_urls(expected_s3_path)

    assert "Failed to generate presigned URLs" in str(exc.value)

    # list called once, presign attempted (it will stop on first exception)
    mock_client.list_objects.assert_called_once()
    mock_client.get_presigned_url.assert_called_once_with(files[0], audience=PresignAudience.INTERNAL)


@patch("flip_api.fl_services.services.fl_service.http_get")
def test_extract_current_job_data_success(mock_http_get):
    net_endpoint = "http://fl-api-endpoint"
    fl_backend_job_id = "job123"

    # Mock backend job list response
    mock_http_get.return_value = [
        {"job_id": "job123", "status": "RUNNING"},
        {"job_id": "job999", "status": "FINISHED"},
    ]

    result = fl_service.extract_current_job_data(net_endpoint, fl_backend_job_id)

    # Ensure the correct job was returned
    assert result.job_id == "job123"
    assert result.status == "RUNNING"

    # Verify correct HTTP endpoint called (with the generous Flower-aware timeout)
    mock_http_get.assert_called_once_with(f"{net_endpoint}/list_jobs", timeout=30, params=[])


@patch("flip_api.fl_services.services.fl_service.http_get")
def test_extract_current_job_data_not_found_returns_none(mock_http_get):
    mock_http_get.return_value = [{"job_id": "other", "status": "RUNNING"}]
    net_endpoint = "http://fl-api-endpoint"
    fl_backend_job_id = "missing-job"

    assert fl_service.extract_current_job_data(net_endpoint, fl_backend_job_id) is None


@patch("flip_api.fl_services.services.fl_service.http_get")
def test_extract_current_job_data_returns_a_job_still_waiting_to_start(mock_http_get):
    # A job the backend has not started yet (FLARE waiting for a trust's resources) is aborted too. Left
    # queued, it could still start later, or report to a model the user has since queued again (#1390).
    mock_http_get.return_value = [{"job_id": "job123", "status": "PENDING"}]

    result = fl_service.extract_current_job_data("http://fl-api-endpoint", "job123")

    assert result is not None
    assert result.status == "PENDING"


@pytest.mark.parametrize("status", ["FINISHED", "FAILED", "STOPPED"])
@patch("flip_api.fl_services.services.fl_service.http_get")
def test_extract_current_job_data_ignores_a_job_that_has_ended(mock_http_get, status):
    mock_http_get.return_value = [{"job_id": "job123", "status": status}]

    assert fl_service.extract_current_job_data("http://fl-api-endpoint", "job123") is None


@patch("flip_api.fl_services.services.fl_service.http_get")
def test_extract_current_job_data_multiple_found(mock_http_get):
    net_endpoint = "http://fl-api-endpoint"
    fl_backend_job_id = "duplicate-job"

    mock_http_get.return_value = [
        {"job_id": "duplicate-job", "status": "RUNNING"},
        {"job_id": "duplicate-job", "status": "RUNNING"},
    ]

    with pytest.raises(ValueError, match="Multiple running jobs found"):
        fl_service.extract_current_job_data(net_endpoint, fl_backend_job_id)


@patch("flip_api.fl_services.services.fl_service.http_get")
def test_list_backend_jobs_parses_every_job(mock_http_get):
    mock_http_get.return_value = [
        {"job_id": "a", "status": "RUNNING"},
        {"job_id": "b", "status": "FAILED"},
    ]

    jobs = fl_service.list_backend_jobs("http://fl-api")

    assert jobs is not None
    assert [(j.job_id, j.status) for j in jobs] == [("a", FLJobStatus.RUNNING), ("b", FLJobStatus.FAILED)]
    mock_http_get.assert_called_once_with("http://fl-api/list_jobs", timeout=30, params=[])


@pytest.mark.parametrize(
    "failure",
    [
        httpx.ConnectError("connection refused"),
        httpx.HTTPStatusError(
            "500 Internal Server Error",
            request=httpx.Request("GET", "http://fl-api/list_jobs"),
            response=httpx.Response(500),
        ),
    ],
)
@patch("flip_api.fl_services.services.fl_service.http_get")
def test_list_backend_jobs_returns_none_when_the_fl_api_cannot_answer(mock_http_get, failure):
    mock_http_get.side_effect = failure

    assert fl_service.list_backend_jobs("http://fl-api") is None


@pytest.mark.parametrize(
    "body",
    [
        "Internal Server Error",
        {"detail": "not a list"},
        [{"job_id": "a", "status": "EXPLODED"}],
    ],
)
@patch("flip_api.fl_services.services.fl_service.http_get")
def test_list_backend_jobs_returns_none_for_a_malformed_reply(mock_http_get, body):
    mock_http_get.return_value = body

    assert fl_service.list_backend_jobs("http://fl-api") is None


@patch("flip_api.fl_services.services.fl_service.extract_current_job_data")
def test_abort_model_training_success(
    mock_extract_current_job_data,
    model_id,
    fake_session,
    abort_mocks,
):
    abort_mocks.job_id.return_value = (abort_mocks.job, "job123")
    abort_mocks.net.return_value = MagicMock(endpoint="http://fl-api-endpoint", name="net1")
    abort_mocks.server.return_value = {"status": "stopped"}
    mock_extract_current_job_data.return_value = IJobMetaData(job_id="job123", status="RUNNING")

    fake_session.get.return_value = MagicMock(project_id=None)
    fl_service.abort_model_training(model_id, fake_session)
    abort_mocks.abort.assert_called_once_with("http://fl-api-endpoint", "job123", study=None)
    # The dequeue DELETEs the job, so update_fl_scheduler can no longer free the net —
    # the abort path must release it itself once the abort has been delivered.
    abort_mocks.release.assert_called_once_with(abort_mocks.job, fake_session)


@patch("flip_api.fl_services.services.fl_service.extract_current_job_data")
def test_abort_model_training_idempotent_when_no_running_job(
    mock_extract_current_job_data,
    model_id,
    fake_session,
    abort_mocks,
):
    abort_mocks.job_id.return_value = (abort_mocks.job, "job123")
    abort_mocks.net.return_value = MagicMock(endpoint="http://fl-api-endpoint", name="net1")
    abort_mocks.server.return_value = {"status": "stopped"}
    mock_extract_current_job_data.return_value = None

    # No running job -> idempotent no-op: must not raise and must not call abort_job.
    fl_service.abort_model_training(model_id, fake_session)
    abort_mocks.abort.assert_not_called()
    abort_mocks.release.assert_called_once_with(abort_mocks.job, fake_session)


@patch("flip_api.fl_services.services.fl_service.http_get")
def test_abort_model_training_aborts_a_job_still_waiting_to_start(
    mock_http_get,
    model_id,
    fake_session,
    abort_mocks,
):
    # FLARE holds a job no trust has the resources for; Abort job must take it out of FLARE's queue, or
    # its reporter can still set the model to ERROR after the user queues the model again (#1390).
    abort_mocks.job_id.return_value = (abort_mocks.job, "job123")
    abort_mocks.net.return_value = MagicMock(endpoint="http://fl-api-endpoint", name="net1")
    abort_mocks.server.return_value = {"status": "started"}
    mock_http_get.return_value = [{"job_id": "job123", "status": "PENDING"}]

    fake_session.get.return_value = MagicMock(project_id=None)
    fl_service.abort_model_training(model_id, fake_session)

    abort_mocks.abort.assert_called_once_with("http://fl-api-endpoint", "job123", study=None)
    abort_mocks.release.assert_called_once_with(abort_mocks.job, fake_session)


def test_add_fl_job_creates_job(model_id, fake_session):
    trusts = [Trust(id=uuid4(), name="client1"), Trust(id=uuid4(), name="client2")]
    fl_service.add_fl_job(model_id, trusts, fake_session)

    fake_session.add.assert_called_once()
    fake_session.commit.assert_called_once()
    fake_session.refresh.assert_called_once()

    # The persisted FLJob attaches the Trust rows via the `fl_job_trust` link relationship.
    persisted_job = fake_session.add.call_args.args[0]
    assert persisted_job.trusts == trusts


def test_add_fl_job_rollback_on_exception(model_id):
    fake_session = MagicMock()
    fake_session.add.side_effect = Exception("DB Error")
    with pytest.raises(Exception, match="DB Error"):
        fl_service.add_fl_job(model_id, [Trust(id=uuid4(), name="client1")], fake_session)
    fake_session.rollback.assert_called_once()


@patch("flip_api.fl_services.get_status.fetch_server_status")
@patch("flip_api.fl_services.services.fl_scheduler_service.get_nets")
@patch("flip_api.fl_services.services.fl_service.Session")
def test_keep_fl_api_session_alive_pings_each_net(mock_session, mock_get_nets, mock_fetch):
    # The keep-alive poll pings every net's check_server_status and reconciles no backend.
    mock_session.return_value.__enter__.return_value = MagicMock()
    mock_get_nets.return_value = [
        MagicMock(endpoint="http://net1:8000"),
        MagicMock(endpoint="http://net2:8000"),
    ]

    fl_service.keep_fl_api_session_alive()

    assert mock_fetch.call_count == 2
    mock_fetch.assert_any_call("http://net1:8000")
    mock_fetch.assert_any_call("http://net2:8000")


@patch("flip_api.fl_services.get_status.fetch_server_status", side_effect=Exception("boom"))
@patch("flip_api.fl_services.services.fl_scheduler_service.get_nets")
@patch("flip_api.fl_services.services.fl_service.Session")
def test_keep_fl_api_session_alive_swallows_errors(mock_session, mock_get_nets, mock_fetch):
    # A failed status check for one net must not propagate (it is logged and ignored).
    mock_session.return_value.__enter__.return_value = MagicMock()
    mock_get_nets.return_value = [MagicMock(endpoint="http://net1:8000")]

    fl_service.keep_fl_api_session_alive()

    mock_fetch.assert_called_once_with("http://net1:8000")


# --- submit_job success path ---------------------------------------------------------------------


@patch("flip_api.fl_services.services.fl_service.add_fl_backend_job_id")
@patch("flip_api.fl_services.services.fl_service.http_post")
def test_submit_job_persists_backend_id_on_success(mock_post, mock_add, fl_job_id, model_id, fake_session):
    """A valid backend job id from the FL API is persisted against the FLJob row."""
    mock_post.return_value = "backend-job-99"

    fl_service.submit_job(
        fl_job_id, "endpoint", model_id, fake_session, study="proj", trusts=["Trust_1"], fl_backend=FLBackend.FLOWER
    )

    mock_post.assert_called_once_with(
        f"endpoint/submit_job/{model_id}",
        timeout=fl_service.flower_submit_timeout_seconds(1),
        params=[
            ("study", "proj"),
            ("trusts", "Trust_1"),
            (
                "deadline_seconds",
                str(fl_service.flower_submit_timeout_seconds(1) - fl_service.SUBMIT_JOB_ANSWER_MARGIN_SECONDS),
            ),
        ],
    )
    mock_add.assert_called_once_with(fl_job_id, "backend-job-99", fake_session)


@patch("flip_api.fl_services.services.fl_service.add_fl_backend_job_id")
@patch("flip_api.fl_services.services.fl_service.http_post")
def test_an_nvflare_submit_is_sent_as_before_flower_runs_were_scoped(
    mock_post, mock_add, fl_job_id, model_id, fake_session
):
    """NVFLARE's submit has its own short wait and only the study; the trusts and the deadline are Flower's (#2162)."""
    mock_post.return_value = "backend-job-99"

    fl_service.submit_job(
        fl_job_id,
        "endpoint",
        model_id,
        fake_session,
        study="proj",
        trusts=["Trust_1", "Trust_2"],
        fl_backend=FLBackend.NVFLARE,
    )

    mock_post.assert_called_once_with(f"endpoint/submit_job/{model_id}", timeout=30, params=[("study", "proj")])


def test_the_submit_wait_grows_with_the_trusts_of_the_run():
    """A Flower submit resets the SuperLink to the run's trusts' keys, each registered in up to 30 s (#2162)."""
    assert fl_service.flower_submit_timeout_seconds(1) == (
        fl_service.SUBMIT_JOB_TIMEOUT_BASE_SECONDS + fl_service.SUBMIT_JOB_TIMEOUT_PER_TRUST_SECONDS
    )
    assert fl_service.flower_submit_timeout_seconds(3) - fl_service.flower_submit_timeout_seconds(2) == (
        fl_service.SUBMIT_JOB_TIMEOUT_PER_TRUST_SECONDS
    )


def test_an_nvflare_job_is_given_longer_to_reach_its_fl_server_than_upload_and_submit_may_take():
    """The job watchdog fails a job with no backend id after FL_JOB_PREPARE_TIMEOUT_MINUTES: not while the hub
    still waits for the submit that would start it. The margin is for bundling the app before the upload."""
    prepare = Settings.model_fields["FL_JOB_PREPARE_TIMEOUT_MINUTES"].default * 60

    assert prepare - (fl_service.UPLOAD_APP_TIMEOUT_SECONDS + fl_service.NVFLARE_SUBMIT_JOB_TIMEOUT_SECONDS) >= 300


# --- check_server_status / check_client_status (the raw FL-API calls) ----------------------------


@patch("flip_api.fl_services.services.fl_service.http_get")
def test_check_server_status_success(mock_http_get):
    mock_http_get.return_value = {"status": "running"}

    result = fl_service.check_server_status("endpoint")

    assert isinstance(result, IServerStatus)
    assert result.status == "running"
    mock_http_get.assert_called_once_with("endpoint/check_server_status", timeout=30)


@patch("flip_api.fl_services.services.fl_service.http_get")
def test_check_server_status_returns_none_when_no_response(mock_http_get):
    mock_http_get.return_value = None

    assert fl_service.check_server_status("endpoint") is None


def _fl_api_unreachable() -> httpx.HTTPError:
    return httpx.RequestError("connection refused")


def _fl_api_answers_500() -> httpx.HTTPError:
    # FLARE's FL API answers 500 from its catch-all handler when the fl-server behind it is down.
    request = httpx.Request("GET", "http://fl-api/check_server_status")
    return httpx.HTTPStatusError("500 Internal Server Error", request=request, response=httpx.Response(500))


@pytest.mark.parametrize(
    ("error_factory", "expected_error_logs"),
    [(_fl_api_unreachable, 0), (_fl_api_answers_500, 1)],
    ids=["fl-api-unreachable", "fl-api-answers-500"],
)
@pytest.mark.parametrize(
    "check", [fl_service.check_server_status, fl_service.check_client_status], ids=["server", "client"]
)
@patch("flip_api.fl_services.services.fl_service.logger")
@patch("flip_api.fl_services.services.fl_service.http_get")
def test_check_status_logs_a_failed_request_once(mock_http_get, mock_logger, check, error_factory, expected_error_logs):
    # http_get logs a RequestError itself before re-raising it, so logging it here too would print the same
    # line twice on every status poll; an error response is not logged by http_get, so it is logged here.
    mock_http_get.side_effect = error_factory()

    assert check("endpoint") is None
    assert mock_logger.error.call_count == expected_error_logs


@patch("flip_api.fl_services.services.fl_service.http_get")
def test_check_client_status_success(mock_http_get):
    mock_http_get.return_value = [
        {"name": "Trust_1", "status": "no_jobs"},
        {"name": "Trust_2", "status": "no_reply"},
    ]

    result = fl_service.check_client_status("endpoint")

    assert [c.name for c in result] == ["Trust_1", "Trust_2"]
    # online is derived from the status: no_jobs -> online, no_reply -> offline.
    assert result[0].online is True
    assert result[1].online is False
    mock_http_get.assert_called_once_with("endpoint/check_client_status", timeout=30)


@patch("flip_api.fl_services.services.fl_service.http_get")
def test_check_client_status_returns_none_when_no_response(mock_http_get):
    mock_http_get.return_value = None

    assert fl_service.check_client_status("endpoint") is None


@patch("flip_api.fl_services.services.fl_service.http_get")
def test_check_client_status_returns_an_empty_list_when_no_client_is_connected(mock_http_get):
    """FLARE drops a client from its list once it stops answering, so [] means every client is offline."""
    mock_http_get.return_value = []

    assert fl_service.check_client_status("endpoint") == []


# --- fetch_* unavailable branches ----------------------------------------------------------------


@patch("flip_api.fl_services.services.fl_service.check_server_status")
def test_fetch_server_status_returns_none_when_unavailable(mock_check_server):
    mock_check_server.return_value = None

    assert fl_service.fetch_server_status("endpoint") is None


@patch("flip_api.fl_services.services.fl_service.check_client_status")
def test_fetch_client_status_returns_none_when_unavailable(mock_check_client):
    mock_check_client.return_value = None

    assert fl_service.fetch_client_status("endpoint") is None


# --- bundle_nvflare_application error / edge paths ------------------------------------------------


@patch("flip_api.fl_services.services.fl_service.S3Client")
def test_bundle_nvflare_application_no_model_files(mock_s3, mocked_settings, model_id):
    mock_s3.return_value.list_objects.return_value = []

    with pytest.raises(FileNotFoundError, match="Model files missing on the S3 bucket"):
        fl_service.bundle_nvflare_application(model_id)


@patch("flip_api.fl_services.services.fl_service.S3Client")
def test_bundle_nvflare_application_no_base_files(mock_s3, mocked_settings, model_id):
    model_bucket = mocked_settings.SCANNED_MODEL_FILES_BUCKET

    mock_client = mock_s3.return_value
    # No base tree written -> the local FL_APP_BASE_DIR/nvflare/standard directory is absent
    mock_client.get_object.return_value = _config_json({})
    mock_client.list_objects.side_effect = [
        [
            f"{model_bucket}/{model_id}/trainer.py",
            f"{model_bucket}/{model_id}/config.json",
        ],
    ]

    with pytest.raises(FileNotFoundError, match="Base application files missing in the local base directory"):
        fl_service.bundle_nvflare_application(model_id)


@patch("flip_api.fl_services.services.fl_service.JobRequiredFiles.is_valid_job_type", return_value=True)
@patch("flip_api.fl_services.services.fl_service.S3Client")
def test_bundle_nvflare_application_missing_root_file(mock_s3, mock_is_valid, mocked_settings, model_id):
    """A template with ``app/`` files but no ``meta.json`` is rejected at bundle time.

    Without this guard the bundle uploads cleanly and only fails at the FL server, far from the
    cause — FLARE has no job definition to deploy.
    """
    base_dir = mocked_settings.FL_APP_BASE_DIR
    model_bucket = mocked_settings.SCANNED_MODEL_FILES_BUCKET

    write_base_tree(base_dir, "nvflare", "standard", ["app/file1.py"])  # app/ present, meta.json absent

    mock_client = mock_s3.return_value
    mock_client.get_object.return_value = _config_json({"job_type": "standard"})
    mock_client.list_objects.side_effect = [
        [
            f"{model_bucket}/{model_id}/trainer.py",
            f"{model_bucket}/{model_id}/config.json",
        ],
    ]

    with pytest.raises(FileNotFoundError, match="Base application root file missing"):
        fl_service.bundle_nvflare_application(model_id)


@patch("flip_api.fl_services.services.fl_service.JobRequiredFiles.is_valid_job_type", return_value=True)
@patch("flip_api.fl_services.services.fl_service.S3Client")
def test_bundle_nvflare_application_root_file_without_app_folder(mock_s3, mock_is_valid, mocked_settings, model_id):
    """A template holding only ``meta.json`` — no ``app/`` or ``app_*/`` — is rejected.

    The third malformed-template shape: it passes the "nothing deployable" and "root file" guards,
    so it needs its own, and it is caught before the destination bucket is touched.
    """
    base_dir = mocked_settings.FL_APP_BASE_DIR
    model_bucket = mocked_settings.SCANNED_MODEL_FILES_BUCKET

    write_base_tree(base_dir, "nvflare", "standard", ["meta.json"])  # root file only

    mock_client = mock_s3.return_value
    mock_client.get_object.return_value = _config_json({"job_type": "standard"})
    mock_client.list_objects.side_effect = [
        [
            f"{model_bucket}/{model_id}/trainer.py",
            f"{model_bucket}/{model_id}/config.json",
        ],
    ]

    with pytest.raises(FileNotFoundError, match=r"Base application app folder missing .* app/ or app_\*/"):
        fl_service.bundle_nvflare_application(model_id)

    mock_client.delete_objects.assert_not_called()
    mock_client.upload_file.assert_not_called()


@patch("flip_api.fl_services.services.fl_service.JobRequiredFiles.get_required_files")
@patch("flip_api.fl_services.services.fl_service.S3Client")
def test_bundle_nvflare_application_no_app_folders(mock_s3, mock_required, mocked_settings, model_id):
    """Base tree without an ``app/`` folder is rejected.

    Under the FLIP#1008 allowlist nothing outside ``app/`` is bundleable, so a template holding
    only ``notapp/`` yields an empty file list and is rejected at the first check rather than
    later by the app-folder scan. The error names the rule and the debug log lists what was
    excluded, so a visibly non-empty directory reporting "missing" is still diagnosable.
    """
    base_dir = mocked_settings.FL_APP_BASE_DIR
    model_bucket = mocked_settings.SCANNED_MODEL_FILES_BUCKET

    write_base_tree(base_dir, "nvflare", "standard", ["notapp/file1.py"])  # no app* folder

    mock_client = mock_s3.return_value
    mock_client.get_object.return_value = _config_json({})
    mock_client.list_objects.side_effect = [
        [
            f"{model_bucket}/{model_id}/trainer.py",
            f"{model_bucket}/{model_id}/config.json",
        ],
        [],  # destination bucket empty (clear check)
    ]
    mock_client.copy_object.return_value = None

    with pytest.raises(FileNotFoundError, match="Base application files missing"):
        fl_service.bundle_nvflare_application(model_id)


@patch("flip_api.fl_services.services.fl_service.verify_bundle_paths")
@patch("flip_api.fl_services.services.fl_service.JobRequiredFiles.get_required_files")
@patch("flip_api.fl_services.services.fl_service.S3Client")
def test_bundle_nvflare_application_clears_existing_dest(
    mock_s3, mock_required, mock_verify, mocked_settings, model_id
):
    """Stale destination files from an earlier run are cleared before the new bundle is written.

    The config.json here has no ``job_type`` key, which doubles as the pin on the documented live
    fallback: key absent -> the ``standard`` job type is assumed and the bundle succeeds.
    """
    base_dir = mocked_settings.FL_APP_BASE_DIR
    model_bucket = mocked_settings.SCANNED_MODEL_FILES_BUCKET
    dest_bucket = mocked_settings.FL_APP_DESTINATION_BUCKET

    write_base_tree(base_dir, "nvflare", "standard", ["app/file1.py", "meta.json"])

    mock_client = mock_s3.return_value
    mock_client.get_object.return_value = _config_json({})
    mock_required.return_value = ["trainer.py", "validator.py", "config.json"]
    model_files = [
        f"{model_bucket}/{model_id}/trainer.py",
        f"{model_bucket}/{model_id}/validator.py",
        f"{model_bucket}/{model_id}/config.json",
    ]
    stale_dest_files = [f"{dest_bucket}/{model_id}/stale.py"]
    mock_client.list_objects.side_effect = [model_files, stale_dest_files]
    mock_client.object_exists.return_value = False
    mock_verify.return_value = None

    result = fl_service.bundle_nvflare_application(model_id)

    assert result == f"{dest_bucket}/{model_id}"
    mock_client.delete_objects.assert_called_once_with(stale_dest_files)


@patch("flip_api.fl_services.services.fl_service.JobRequiredFiles.get_required_files")
@patch("flip_api.fl_services.services.fl_service.S3Client")
def test_bundle_nvflare_application_missing_config_json_is_rejected(mock_s3, mock_required, mocked_settings, model_id):
    """config.json is a required FLARE file, so a submission without one never reaches a Trust.

    The bundler refuses at the guard — before clearing the destination bucket — instead of logging
    a doomed ``job_type=standard`` guess that the required-files check would reject moments later.
    """
    model_bucket = mocked_settings.SCANNED_MODEL_FILES_BUCKET

    write_base_tree(mocked_settings.FL_APP_BASE_DIR, "nvflare", "standard", ["app/file1.py"])

    mock_client = mock_s3.return_value
    mock_required.return_value = ["trainer.py", "config.json", "models.py"]
    mock_client.list_objects.side_effect = [
        [
            f"{model_bucket}/{model_id}/trainer.py",
            f"{model_bucket}/{model_id}/models.py",
        ],  # no config.json
        [],  # destination bucket (clear check)
    ]

    with pytest.raises(FileNotFoundError, match="No config.json"):
        fl_service.bundle_nvflare_application(model_id)

    mock_client.delete_objects.assert_not_called()


@patch("flip_api.fl_services.services.fl_service.verify_bundle_paths")
@patch("flip_api.fl_services.services.fl_service.JobRequiredFiles.get_required_files")
@patch("flip_api.fl_services.services.fl_service.S3Client")
def test_bundle_nvflare_application_empty_manifest_is_rejected(
    mock_s3, mock_required, mock_verify, mocked_settings, model_id
):
    """An empty required-files lookup means the manifest is missing or malformed, never a real job type.

    ``JobRequiredFiles.get_required_files`` returns ``[]`` when the manifest under FL_APP_BASE_DIR
    is absent, which would otherwise let the bundle through with zero required-file validation.
    """
    model_bucket = mocked_settings.SCANNED_MODEL_FILES_BUCKET

    write_base_tree(mocked_settings.FL_APP_BASE_DIR, "nvflare", "standard", ["app/file1.py", "meta.json"])

    mock_client = mock_s3.return_value
    mock_client.get_object.return_value = _config_json({})
    mock_required.return_value = []
    mock_client.list_objects.side_effect = [
        [f"{model_bucket}/{model_id}/config.json"],
        [],  # destination bucket (clear check)
    ]
    mock_client.object_exists.return_value = False
    mock_verify.return_value = None

    with pytest.raises(RuntimeError, match="missing or malformed"):
        fl_service.bundle_nvflare_application(model_id)


# --- bundle_flower_application error / edge paths -------------------------------------------------


@patch("flip_api.fl_services.services.fl_service.S3Client")
def test_bundle_flower_application_no_model_files(mock_s3, mocked_settings, model_id):
    mock_s3.return_value.list_objects.return_value = []

    with pytest.raises(FileNotFoundError, match="Model files missing on the S3 bucket"):
        fl_service.bundle_flower_application(model_id)


@patch("flip_api.fl_services.services.fl_service.S3Client")
def test_bundle_flower_application_no_base_files(mock_s3, mocked_settings, model_id):
    model_bucket = mocked_settings.SCANNED_MODEL_FILES_BUCKET

    mock_client = mock_s3.return_value
    # No base tree written -> the local FL_APP_BASE_DIR/flower/standard directory is absent
    mock_client.get_object.return_value = _config_json({})
    mock_client.list_objects.side_effect = [
        [
            f"{model_bucket}/{model_id}/client_app.py",
            f"{model_bucket}/{model_id}/config.json",
        ],
    ]

    with pytest.raises(FileNotFoundError, match="Base application files missing in the local base directory"):
        fl_service.bundle_flower_application(model_id)


@patch("flip_api.fl_services.services.fl_service.JobRequiredFiles.is_valid_job_type", return_value=True)
@patch("flip_api.fl_services.services.fl_service.S3Client")
def test_bundle_flower_application_missing_root_file(mock_s3, mock_is_valid, mocked_settings, model_id):
    """A template with ``app/`` files but no ``pyproject.toml`` is rejected at bundle time.

    Without this guard the bundle uploads cleanly and only fails at the FL server, far from the
    cause — fl-api-flower cannot build a FAB without the run-root ``pyproject.toml``.
    """
    base_dir = mocked_settings.FL_APP_BASE_DIR
    model_bucket = mocked_settings.SCANNED_MODEL_FILES_BUCKET

    write_base_tree(base_dir, "flower", "standard", ["app/server_app.py"])  # app/ present, pyproject.toml absent

    mock_client = mock_s3.return_value
    mock_client.get_object.return_value = _config_json({"job_type": "standard"})
    mock_client.list_objects.side_effect = [
        [
            f"{model_bucket}/{model_id}/client_app.py",
            f"{model_bucket}/{model_id}/config.json",
        ],
    ]

    with pytest.raises(FileNotFoundError, match="Base application root file missing"):
        fl_service.bundle_flower_application(model_id)


@patch("flip_api.fl_services.services.fl_service.JobRequiredFiles.is_valid_job_type", return_value=True)
@patch("flip_api.fl_services.services.fl_service.S3Client")
def test_bundle_flower_application_root_file_without_app_folder(mock_s3, mock_is_valid, mocked_settings, model_id):
    """A template holding only ``pyproject.toml`` — no ``app/`` — is rejected.

    Without this guard a FAB with no app package would be built and only fail at the SuperLink.
    Caught before the destination bucket is touched.
    """
    base_dir = mocked_settings.FL_APP_BASE_DIR
    model_bucket = mocked_settings.SCANNED_MODEL_FILES_BUCKET

    write_base_tree(base_dir, "flower", "standard", ["pyproject.toml"])  # root file only

    mock_client = mock_s3.return_value
    mock_client.get_object.return_value = _config_json({"job_type": "standard"})
    mock_client.list_objects.side_effect = [
        [
            f"{model_bucket}/{model_id}/client_app.py",
            f"{model_bucket}/{model_id}/config.json",
        ],
    ]

    with pytest.raises(FileNotFoundError, match=r"Base application app folder missing .* app/ and one of"):
        fl_service.bundle_flower_application(model_id)

    mock_client.delete_objects.assert_not_called()
    mock_client.upload_file.assert_not_called()


@patch("flip_api.fl_services.services.fl_service.JobRequiredFiles.is_valid_job_type", return_value=True)
@patch("flip_api.fl_services.services.fl_service.S3Client")
def test_bundle_flower_application_rejects_more_than_one_app_package(
    mock_s3, mock_is_valid, mocked_settings, model_id, monkeypatch
):
    """Widening Flower's app-folder rule is refused by name rather than by a bare unpack error.

    A FAB has exactly one app package, and the bundler takes the destination folder from the
    returned set by single-element unpack. Giving FLOWER a ``BUNDLED_APP_DIR_PREFIXES`` entry would
    otherwise surface as ``ValueError: too many values to unpack`` raised from inside the bundler —
    the species of unnamed error :func:`_assert_backends_have_bundling_rules` exists to eliminate.
    """
    monkeypatch.setitem(fl_service.BUNDLED_APP_DIR_PREFIXES, FLBackend.FLOWER, ("app_",))
    base_dir = mocked_settings.FL_APP_BASE_DIR
    model_bucket = mocked_settings.SCANNED_MODEL_FILES_BUCKET

    write_base_tree(base_dir, "flower", "standard", ["app/server_app.py", "app_site1/server_app.py", "pyproject.toml"])

    mock_client = mock_s3.return_value
    mock_client.get_object.return_value = _config_json({"job_type": "standard"})
    mock_client.list_objects.side_effect = [
        [
            f"{model_bucket}/{model_id}/client_app.py",
            f"{model_bucket}/{model_id}/config.json",
        ],
    ]

    with pytest.raises(RuntimeError, match="exactly one app package"):
        fl_service.bundle_flower_application(model_id)

    mock_client.delete_objects.assert_not_called()
    mock_client.upload_file.assert_not_called()


@patch("flip_api.fl_services.services.fl_service.JobRequiredFiles.is_valid_job_type", return_value=True)
@patch("flip_api.fl_services.services.fl_service.JobRequiredFiles.get_required_files")
@patch("flip_api.fl_services.services.fl_service.S3Client")
def test_bundle_flower_application_clears_existing_dest(
    mock_s3, mock_required, mock_is_valid, mocked_settings, model_id
):
    """Stale destination files from an earlier run are cleared before the new bundle is written."""
    base_dir = mocked_settings.FL_APP_BASE_DIR
    model_bucket = mocked_settings.SCANNED_MODEL_FILES_BUCKET
    dest_bucket = mocked_settings.FL_APP_DESTINATION_BUCKET

    write_base_tree(base_dir, "flower", "standard", ["app/server_app.py", "pyproject.toml"])

    mock_client = mock_s3.return_value
    mock_client.get_object.return_value = _config_json({"job_type": "standard"})
    mock_required.return_value = ["client_app.py", "config.json", "models.py"]
    model_files = [
        f"{model_bucket}/{model_id}/client_app.py",
        f"{model_bucket}/{model_id}/config.json",
        f"{model_bucket}/{model_id}/models.py",
    ]
    stale_dest_files = [f"{dest_bucket}/{model_id}/stale.py"]
    mock_client.list_objects.side_effect = [
        model_files,
        stale_dest_files,
        [
            f"{dest_bucket}/{model_id}/app/server_app.py",
            f"{dest_bucket}/{model_id}/pyproject.toml",
            f"{dest_bucket}/{model_id}/app/client_app.py",
            f"{dest_bucket}/{model_id}/app/models.py",
            f"{dest_bucket}/{model_id}/app/config.json",
        ],
    ]
    mock_client.object_exists.return_value = False

    result = fl_service.bundle_flower_application(model_id)

    assert result == f"{dest_bucket}/{model_id}"
    mock_client.delete_objects.assert_called_once_with(stale_dest_files)


@patch("flip_api.fl_services.services.fl_service.JobRequiredFiles.get_required_files")
@patch("flip_api.fl_services.services.fl_service.S3Client")
def test_bundle_flower_application_missing_config_json_is_rejected(mock_s3, mock_required, mocked_settings, model_id):
    """config.json is a required Flower file, so a submission without one never reaches a Trust.

    Without it the bundler cannot know the job type, and silently defaulting to ``standard`` would
    ship an evaluation app as a training job (FLIP job-type selection reads only this file). The
    bundler refuses at the guard — before clearing the destination bucket — instead of logging a
    doomed ``job_type=standard`` guess that the required-files check would reject moments later.
    """
    base_dir = mocked_settings.FL_APP_BASE_DIR
    model_bucket = mocked_settings.SCANNED_MODEL_FILES_BUCKET

    write_base_tree(base_dir, "flower", "standard", ["app/server_app.py", "pyproject.toml"])

    mock_client = mock_s3.return_value
    mock_required.return_value = ["client_app.py", "config.json", "models.py"]
    mock_client.list_objects.side_effect = [
        [
            f"{model_bucket}/{model_id}/client_app.py",
            f"{model_bucket}/{model_id}/models.py",
        ],  # no config.json
        [],  # destination bucket (clear check)
    ]

    with pytest.raises(FileNotFoundError, match="No config.json"):
        fl_service.bundle_flower_application(model_id)

    mock_client.delete_objects.assert_not_called()


@patch("flip_api.fl_services.services.fl_service.JobRequiredFiles.get_required_files")
@patch("flip_api.fl_services.services.fl_service.S3Client")
def test_bundle_flower_application_empty_manifest_is_rejected(mock_s3, mock_required, mocked_settings, model_id):
    """An empty required-files lookup means the manifest is missing or malformed, never a real job type.

    ``JobRequiredFiles.get_required_files`` returns ``[]`` when the manifest under FL_APP_BASE_DIR
    is absent, which would otherwise let the bundle through with zero required-file validation.
    """
    base_dir = mocked_settings.FL_APP_BASE_DIR
    model_bucket = mocked_settings.SCANNED_MODEL_FILES_BUCKET

    write_base_tree(base_dir, "flower", "standard", ["app/server_app.py", "pyproject.toml"])

    mock_client = mock_s3.return_value
    mock_client.get_object.return_value = _config_json({})
    mock_required.return_value = []
    mock_client.list_objects.side_effect = [
        [f"{model_bucket}/{model_id}/config.json"],
        [],  # destination bucket (clear check)
    ]
    mock_client.object_exists.return_value = False

    with pytest.raises(RuntimeError, match="missing or malformed"):
        fl_service.bundle_flower_application(model_id)


# --- extract_current_job_data malformed response -------------------------------------------------


@patch("flip_api.fl_services.services.fl_service.http_get")
def test_extract_current_job_data_non_list_raises(mock_http_get):
    # FL API returning a single object instead of a list is a contract violation -> fail loudly.
    mock_http_get.return_value = {"job_id": "job123", "status": "RUNNING"}

    with pytest.raises(ValueError, match="Unexpected response format"):
        fl_service.extract_current_job_data("http://fl-api-endpoint", "job123")


@pytest.mark.parametrize("abort_error", [None, httpx.ConnectError("down")], ids=["aborted", "abort-fails"])
@patch("flip_api.fl_services.services.fl_service.abort_job")
@patch("flip_api.fl_services.services.fl_service.add_fl_backend_job_id", side_effect=SQLAlchemyError("db blip"))
@patch("flip_api.fl_services.services.fl_service.http_post", return_value="run-1")
def test_submit_job_aborts_a_run_whose_id_it_cannot_save(
    mock_post, mock_add, mock_abort, abort_error, fl_job_id, model_id, fake_session
):
    # Nothing else knows the id. The first error is raised either way: a ConnectError would requeue the job.
    mock_abort.side_effect = abort_error

    with pytest.raises(SQLAlchemyError, match="db blip"):
        fl_service.submit_job(
            fl_job_id, "http://net-1", model_id, fake_session, "study-a", ["Trust_1"], FLBackend.NVFLARE
        )

    mock_abort.assert_called_once_with("http://net-1", "run-1", study="study-a")


# --- abort_model_training guard clauses ----------------------------------------------------------


@patch("flip_api.fl_services.services.fl_service.extract_current_job_data")
def test_abort_model_training_pre_submit_frees_net(
    mock_extract_current_job_data,
    model_id,
    fake_session,
    abort_mocks,
):
    # Pre-running window (#787): the job was scheduled (net BUSY) but never submitted to the
    # fl-server, so fl_backend_job_id is still NULL and the backend-job-id lookup raises.
    abort_mocks.job_id.side_effect = ValueError("No FL backend job ID found")

    fl_service.abort_model_training(model_id, fake_session)

    # The job is dequeued and the BUSY net released immediately — not left for the watchdog.
    abort_mocks.remove.assert_called_once_with(model_id, fake_session)
    abort_mocks.release.assert_called_once_with(abort_mocks.job, fake_session)
    # There is nothing to abort on the fl-server side.
    abort_mocks.server.assert_not_called()
    mock_extract_current_job_data.assert_not_called()
    abort_mocks.abort.assert_not_called()


@patch("flip_api.fl_services.services.fl_service.extract_current_job_data")
def test_abort_model_training_pre_pickup_net_not_found_frees_net(
    mock_extract_current_job_data,
    model_id,
    fake_session,
    abort_mocks,
):
    # The newest job was submitted but no net is pinned to it any more (released, or taken by
    # another job): the net lookup raises NotFoundError and no FL server is asked.
    abort_mocks.job_id.return_value = (abort_mocks.job, "job-1")
    abort_mocks.net.side_effect = NotFoundError(f"Net not found for job ID: {model_id}")

    fl_service.abort_model_training(model_id, fake_session)

    abort_mocks.remove.assert_called_once_with(model_id, fake_session)
    abort_mocks.release.assert_called_once_with(abort_mocks.job, fake_session)
    abort_mocks.server.assert_not_called()
    mock_extract_current_job_data.assert_not_called()
    abort_mocks.abort.assert_not_called()


@pytest.mark.parametrize("removed", [[], [JobStatus.COMPLETED]], ids=["no-job", "finished-job"])
@patch("flip_api.model_services.services.model_service.add_log")
def test_abort_model_training_finished_model_adds_no_activity(
    mock_add_log,
    removed,
    model_id,
    fake_session,
    abort_mocks,
):
    # Deleting a project aborts each of its models, most of them long finished and with no net
    # pinned: the scheduler release still runs, but the activity gains no "aborted" line.
    abort_mocks.remove.return_value = removed
    abort_mocks.job_id.return_value = (abort_mocks.job, "job-1")
    abort_mocks.net.side_effect = NotFoundError(f"Net not found for job ID: {model_id}")

    fl_service.abort_model_training(model_id, fake_session)

    abort_mocks.release.assert_called_once_with(abort_mocks.job, fake_session)
    abort_mocks.abort.assert_not_called()
    mock_add_log.assert_not_called()


@patch("flip_api.fl_services.services.fl_service.extract_current_job_data")
def test_abort_model_training_retry_after_failed_abort_still_reaches_the_server(
    mock_extract_current_job_data,
    model_id,
    fake_session,
    abort_mocks,
):
    # The first Stop dequeued the job, then its abort request failed. The job is DELETED, so there
    # is nothing left to dequeue, but its net is still pinned: the retry must still abort it.
    abort_mocks.remove.return_value = []
    abort_mocks.job_id.return_value = (abort_mocks.job, "job123")
    abort_mocks.net.return_value = MagicMock(endpoint="http://fl-api-endpoint", name="net1")
    abort_mocks.server.return_value = {"status": "started"}
    mock_extract_current_job_data.return_value = IJobMetaData(job_id="job123", status="RUNNING")
    fake_session.get.return_value = MagicMock(project_id=None)

    fl_service.abort_model_training(model_id, fake_session)

    abort_mocks.abort.assert_called_once_with("http://fl-api-endpoint", "job123", study=None)


@patch("flip_api.model_services.services.model_service.add_log")
def test_abort_model_training_queued_job_notes_the_abort(mock_add_log, model_id, fake_session, abort_mocks):
    # A job still waiting in the queue has no backend job yet: it is dropped and the activity says so.
    abort_mocks.remove.return_value = [JobStatus.QUEUED]
    abort_mocks.job_id.side_effect = ValueError("No FL backend job ID found")

    fl_service.abort_model_training(model_id, fake_session)

    mock_add_log.assert_called_once_with(
        model_id, "Training job aborted before start; training slot released.", fake_session
    )
    abort_mocks.abort.assert_not_called()


@patch("flip_api.fl_services.services.fl_service.extract_current_job_data")
def test_abort_model_training_db_error_propagates(
    mock_extract_current_job_data,
    model_id,
    fake_session,
    abort_mocks,
):
    # A DB failure during the dequeue means the abort did NOT happen: it must propagate, not be
    # treated as the pre-running window (which would release the net and report success while
    # the job is still queued).
    abort_mocks.job_id.side_effect = ValueError("No FL backend job ID found")
    abort_mocks.remove.side_effect = DatabaseError("Error removing job from queue")

    with pytest.raises(DatabaseError, match="Error removing job from queue"):
        fl_service.abort_model_training(model_id, fake_session)

    abort_mocks.release.assert_not_called()
    abort_mocks.server.assert_not_called()
    abort_mocks.abort.assert_not_called()


@patch("flip_api.fl_services.services.fl_service._run_may_be_live", return_value=True)
@patch("flip_api.fl_services.services.fl_service.extract_current_job_data")
def test_abort_model_training_raises_when_server_not_running(
    mock_extract_current_job_data,
    mock_run_may_be_live,
    model_id,
    fake_session,
    abort_mocks,
):
    abort_mocks.job_id.return_value = (abort_mocks.job, "job123")
    abort_mocks.net.return_value = MagicMock(endpoint="http://fl-api-endpoint", name="net1")
    abort_mocks.server.return_value = None  # FL server is down

    with pytest.raises(ValueError, match="FL Server not running"):
        fl_service.abort_model_training(model_id, fake_session)

    # The abort must short-circuit before consulting the job list or issuing an abort.
    mock_extract_current_job_data.assert_not_called()
    abort_mocks.abort.assert_not_called()
    # The abort was never delivered, so the net must NOT be released — the job may still be live.
    abort_mocks.release.assert_not_called()
    # Nor is the job dequeued: a retried Stop must find it, and its net, as they were.
    abort_mocks.remove.assert_not_called()


@pytest.mark.parametrize(
    ("server_status", "job_list"),
    [
        (None, None),
        ({"status": "started"}, httpx.ConnectError("unreachable")),
        ({"status": "started"}, httpx.ConnectTimeout("unreachable")),
        ({"status": "started"}, httpx.ReadTimeout("slow")),
        (
            {"status": "started"},
            httpx.HTTPStatusError("500", request=MagicMock(), response=MagicMock(status_code=500)),
        ),
    ],
    ids=["server-down", "job-list-unreachable", "job-list-connect-timeout", "job-list-timeout", "job-list-error"],
)
@patch("flip_api.fl_services.services.fl_service.record_fl_api_failure")
@patch("flip_api.fl_services.services.fl_service._run_may_be_live", return_value=False)
@patch("flip_api.fl_services.services.fl_service.extract_current_job_data")
def test_abort_model_training_finished_job_does_not_need_the_server(
    mock_extract_current_job_data,
    mock_run_may_be_live,
    mock_record_fl_api_failure,
    server_status,
    job_list,
    model_id,
    fake_session,
    abort_mocks,
):
    # A finished job's net stays pinned to it until the net takes another job. Deleting such a
    # model while that net's FL server is down or gives no job list still succeeds, still removes
    # the job, and adds no failure to the model's activity.
    abort_mocks.remove.return_value = [JobStatus.COMPLETED]
    abort_mocks.job_id.return_value = (abort_mocks.job, "job123")
    abort_mocks.net.return_value = MagicMock(endpoint="http://fl-api-endpoint", name="net1")
    abort_mocks.server.return_value = server_status
    mock_extract_current_job_data.side_effect = job_list

    fl_service.abort_model_training(model_id, fake_session)

    abort_mocks.remove.assert_called_once_with(model_id, fake_session)
    abort_mocks.release.assert_called_once_with(abort_mocks.job, fake_session)
    abort_mocks.abort.assert_not_called()
    mock_record_fl_api_failure.assert_not_called()


@pytest.mark.parametrize(
    "job_list",
    [ValueError("Unexpected response format"), ValueError("Multiple running jobs found")],
    ids=["malformed-list", "job-listed-twice"],
)
@patch("flip_api.fl_services.services.fl_service.record_fl_api_failure")
@patch("flip_api.fl_services.services.fl_service._run_may_be_live", return_value=False)
@patch("flip_api.fl_services.services.fl_service.extract_current_job_data")
def test_abort_model_training_finished_job_needs_an_answer_it_can_read(
    mock_extract_current_job_data,
    mock_run_may_be_live,
    mock_record_fl_api_failure,
    job_list,
    model_id,
    fake_session,
    abort_mocks,
):
    # A job list that is malformed or ambiguous raises even for an ended job (#2553).
    abort_mocks.job_id.return_value = (abort_mocks.job, "job123")
    abort_mocks.net.return_value = MagicMock(endpoint="http://fl-api-endpoint", name="net1")
    abort_mocks.server.return_value = {"status": "started"}
    mock_extract_current_job_data.side_effect = job_list

    with pytest.raises(ValueError, match=str(job_list)):
        fl_service.abort_model_training(model_id, fake_session)

    mock_record_fl_api_failure.assert_not_called()
    abort_mocks.remove.assert_not_called()
    abort_mocks.release.assert_not_called()
    abort_mocks.abort.assert_not_called()


def test_abort_model_training_aborts_a_job_submitted_between_the_lookup_and_the_dequeue(
    model_id, fake_session, abort_mocks
):
    # The submit returned just after the lookup found no backend job id. Its gate may have passed
    # already, so the Stop must not dequeue as if nothing ran (#2553).
    abort_mocks.job_id.side_effect = [ValueError("No backend job ID found"), (abort_mocks.job, "job123")]
    abort_mocks.newest.return_value = (abort_mocks.job, "job123")
    abort_mocks.net.return_value = MagicMock(endpoint="http://fl-api-endpoint", name="net1")
    abort_mocks.server.return_value = {"status": "started"}

    with patch("flip_api.fl_services.services.fl_service.extract_current_job_data", return_value=object()):
        fl_service.abort_model_training(model_id, fake_session)

    fake_session.rollback.assert_called_once()
    abort_mocks.abort.assert_called_once()
    assert abort_mocks.abort.call_args.args[:2] == ("http://fl-api-endpoint", "job123")
    abort_mocks.remove.assert_called_once_with(model_id, fake_session)


# --- local base-file helper + local-directory bundling edge cases (FLIP#724) ----------------------


def test_list_local_base_files_missing_dir_returns_empty(tmp_path):
    # A non-existent base directory yields no files (bundlers turn this into FileNotFoundError).
    assert fl_service.list_local_base_files(tmp_path / "does-not-exist", FLBackend.FLOWER) == []


def test_list_local_base_files_skips_symlinks(tmp_path, caplog):
    # A symlinked file/dir inside FL_APP_BASE_DIR must not pull host files outside the template
    # tree into the uploaded bundle.
    base = tmp_path / "base"
    (base / "app").mkdir(parents=True)
    (base / "app" / "real.py").write_text("x")

    external_file = tmp_path / "external_secret.txt"
    external_file.write_text("secret")
    external_dir = tmp_path / "external_dir"
    external_dir.mkdir()
    (external_dir / "leak.py").write_text("leak")

    (base / "app" / "link.py").symlink_to(external_file)  # symlinked file
    (base / "linked_dir").symlink_to(external_dir)  # symlinked directory
    (base / "app" / "linked_sub").symlink_to(external_dir)  # symlinked dir INSIDE app/

    with caplog.at_level(logging.DEBUG):
        assert fl_service.list_local_base_files(base, FLBackend.FLOWER) == ["app/real.py"]

    # Every one of the three is named in the debug log — including the symlinked directory nested
    # inside app/, which os.walk(followlinks=False) lists but never enters, so it has to be pruned
    # explicitly to be recorded rather than vanish silently.
    assert "'app/link.py'" in caplog.text
    assert "'linked_dir'" in caplog.text
    assert "'app/linked_sub/'" in caplog.text


def test_list_local_base_files_excludes_local_dev_artefacts(tmp_path):
    # In dev the repo's fl-apps/ tree is bind-mounted into flip-api, so a developer's .venv,
    # __pycache__ or tool caches sit inside the template directory and would otherwise be
    # mirrored into the bucket and shipped to every trust. None of them is enumerated: they are
    # excluded because they are neither app/ nor an allowed root file (FLIP#1008).
    base = tmp_path / "base"
    (base / "app").mkdir(parents=True)
    (base / "app" / "client_app.py").write_text("x")
    (base / "pyproject.toml").write_text("x")

    (base / ".venv" / "lib" / "python3.12" / "site-packages").mkdir(parents=True)
    (base / ".venv" / "pyvenv.cfg").write_text("x")
    (base / ".venv" / "lib" / "python3.12" / "site-packages" / "_virtualenv.py").write_text("x")
    (base / ".ruff_cache").mkdir()
    (base / ".ruff_cache" / "CACHEDIR.TAG").write_text("x")
    (base / ".DS_Store").write_text("x")

    assert fl_service.list_local_base_files(base, FLBackend.FLOWER) == ["app/client_app.py", "pyproject.toml"]


def test_list_local_base_files_excludes_unknown_tool_output(tmp_path):
    # The point of allowlisting over a denylist: a cache from a tool nobody enumerated is still
    # excluded, because the rule is positional rather than a list of known offenders.
    base = tmp_path / "base"
    (base / "app").mkdir(parents=True)
    (base / "app" / "server_app.py").write_text("x")
    (base / "pyproject.toml").write_text("x")

    for unknown in (".tox", ".nox", "htmlcov", ".idea", "dist", "standard_app.egg-info"):
        (base / unknown).mkdir()
        (base / unknown / "junk.txt").write_text("x")

    assert fl_service.list_local_base_files(base, FLBackend.FLOWER) == ["app/server_app.py", "pyproject.toml"]


def test_list_local_base_files_excludes_compiled_python_inside_app(tmp_path):
    # __pycache__/*.pyc appears INSIDE app/, so position alone cannot exclude it — the app folder
    # is the thing being allowed. Within it the rule inverts to a name-based exclusion.
    base = tmp_path / "base"
    (base / "app" / "__pycache__").mkdir(parents=True)
    (base / "app" / "client_app.py").write_text("x")
    (base / "app" / "__pycache__" / "client_app.cpython-312.pyc").write_text("x")
    (base / "app" / "stale.pyc").write_text("x")
    (base / "app" / "stale.pyo").write_text("x")
    (base / "pyproject.toml").write_text("x")

    assert fl_service.list_local_base_files(base, FLBackend.FLOWER) == ["app/client_app.py", "pyproject.toml"]


@pytest.mark.parametrize("fl_backend", [FLBackend.NVFLARE, FLBackend.FLOWER])
def test_list_local_base_files_excludes_tooling_artefacts_inside_app(tmp_path, fl_backend):
    """Compiled Python is not the only artefact that lands inside ``app/``.

    A template directory is a live uv project root, so the tools that run there write into the app
    folder as well as beside it: ``.venv/``, ``.flwr/``, ``.ruff_cache/``, a stray ``.env``, a
    resolved ``uv.lock``, and ``.DS_Store`` in every directory the Finder displays — at any depth,
    including ``app/config/``. Before this rule the walk kept all of them, so the allowlist was
    closed at the template root only and the incident that motivated FLIP#1008 (a ``.venv``
    reaching the run directory) remained reachable one level down.
    """
    base = tmp_path / "base"
    (base / "app" / "config").mkdir(parents=True)
    (base / "app" / ".venv" / "lib").mkdir(parents=True)
    (base / "app" / ".flwr").mkdir()
    (base / "app" / ".ruff_cache").mkdir()
    # Deployable content, at both depths.
    (base / "app" / "client_app.py").write_text("x")
    (base / "app" / "config" / "settings.json").write_text("{}")
    # Artefacts.
    (base / "app" / ".venv" / "pyvenv.cfg").write_text("x")
    (base / "app" / ".venv" / "lib" / "thing.py").write_text("x")
    (base / "app" / ".flwr" / "cache.db").write_text("x")
    (base / "app" / ".ruff_cache" / "x.json").write_text("{}")
    (base / "app" / ".DS_Store").write_text("x")
    (base / "app" / ".env").write_text("SECRET=1")
    (base / "app" / "uv.lock").write_text("x")
    (base / "app" / "config" / ".DS_Store").write_text("x")
    root_file = "meta.json" if fl_backend == FLBackend.NVFLARE else "pyproject.toml"
    (base / root_file).write_text("{}")

    assert fl_service.list_local_base_files(base, fl_backend) == [
        "app/client_app.py",
        "app/config/settings.json",
        root_file,
    ]


def test_list_local_base_files_excludes_developer_files_that_are_not_artefacts(tmp_path):
    # recipe.py regenerates the committed configs on a developer's workstation; README.md is
    # documentation; the per-template required_files.json is the source for the backend-level
    # manifest flip-api reads one directory up. All three are real files that a denylist could
    # never exclude, and none of them belongs at a trust.
    base = tmp_path / "base"
    (base / "app" / "config").mkdir(parents=True)
    (base / "app" / "config" / "config_fed_server.json").write_text("{}")
    (base / "meta.json").write_text("{}")
    (base / "recipe.py").write_text("x")
    (base / "README.md").write_text("x")
    (base / "required_files.json").write_text("[]")

    assert fl_service.list_local_base_files(base, FLBackend.NVFLARE) == [
        "app/config/config_fed_server.json",
        "meta.json",
    ]


# Files a committed template may carry that the bundle deliberately leaves behind, as paths relative
# to the template root. Anything else appearing in fl-apps/ must either ship or be added here as a
# considered decision. Matched as whole relative paths rather than by basename: a nested
# `docs/README.md` is a different decision from the root `README.md`, and exempting it by name would
# let a dropped nested file through the guard silently.
KNOWN_UNBUNDLED_TEMPLATE_FILES = frozenset({"README.md", "recipe.py", "required_files.json"})

# Path components that mark untracked tooling output rather than committed template content.
# A template directory is a live uv project root, so the tools that run there write into it: a
# developer's `uv sync` leaves a `.venv/` inside `fl-apps/flower/standard` and
# `fl-apps/flower/evaluation`, which is their normal state, and the dev compose bind-mounts that
# same tree into flip-api, so the Dockerised `make -C flip-api test` sees it too. Excluding it here
# keeps the guard measuring what its name says — the committed tree — rather than the filesystem.
# `git ls-files` would express "committed" exactly, but this suite also runs inside the flip-api
# image, where fl-apps is baked in with neither git nor a `.git` directory, so the rule has to be
# expressible from the path alone. Nothing is lost: keeping gitignored junk out of the *bundle* is
# the bundler's job, asserted by test_list_local_base_files_excludes_local_dev_artefacts and
# test_list_local_base_files_excludes_tooling_artefacts_inside_app.
UNTRACKED_TEMPLATE_PATH_COMPONENTS = frozenset({"__pycache__"})


def _is_untracked_template_component(name: str) -> bool:
    """Whether a path component under a template is tooling output rather than committed content.

    Args:
        name (str): A single path component (not a path).

    Returns:
        bool: True if the component is dot-prefixed or a known tooling directory.
    """
    return name.startswith(".") or name in UNTRACKED_TEMPLATE_PATH_COMPONENTS


def _committed_template_files(template: Path) -> set[str]:
    """The template's committed files, as paths relative to its root.

    Prunes untracked directories in place rather than filtering after the fact, so a real ``.venv``
    is never descended into — it holds thousands of files.

    Args:
        template (Path): A ``fl-apps/<backend>/<job_type>`` template root.

    Returns:
        set[str]: Relative POSIX paths of every committed file under ``template``.
    """
    committed: set[str] = set()
    for dirpath, dirnames, filenames in os.walk(template):
        dirnames[:] = [d for d in dirnames if not _is_untracked_template_component(d)]
        here = Path(dirpath)
        committed.update(
            (here / name).relative_to(template).as_posix()
            for name in filenames
            if not _is_untracked_template_component(name)
        )
    return committed


def _committed_fl_apps_dir() -> Path:
    """Locate the committed ``fl-apps/`` tree, which sits at a different depth per run context.

    Running from a checkout the tree is at the repo root, two levels above ``flip-api/``; inside
    the flip-api image it is baked at ``/app/fl-apps`` (Dockerfile), one level up from the tests.
    ``FL_APP_BASE_DIR`` overrides both, matching what the bundler itself reads.

    Returns:
        Path: The first candidate that exists.

    Raises:
        AssertionError: If no candidate resolves, rather than skipping — a guard that cannot find
            the tree must fail loudly instead of passing vacuously.
    """
    here = Path(__file__).resolve()
    candidates = [
        *([Path(os.environ["FL_APP_BASE_DIR"])] if os.environ.get("FL_APP_BASE_DIR") else []),
        here.parents[5] / "fl-apps",
        here.parents[4] / "fl-apps",
    ]
    for candidate in candidates:
        if candidate.is_dir():
            return candidate
    raise AssertionError(f"committed fl-apps tree not found; tried {[str(c) for c in candidates]}")


@pytest.mark.parametrize("fl_backend", [FLBackend.NVFLARE, FLBackend.FLOWER])
def test_every_committed_template_file_either_ships_or_is_known_unbundled(fl_backend):
    """Bind the allowlist to the templates actually shipped, not only to synthesised trees.

    Every other test here builds its own tree under ``tmp_path``, so the rule is verified against
    fixtures rather than against ``fl-apps/``. That leaves the failure mode this change is meant to
    prevent: a template gains a root-level file the rule does not recognise — a run-root
    ``config.toml``, a second config, a new non-``app_`` directory — and it is dropped with only a
    ``logger.debug`` line, surfacing at a trust instead of in CI. Asserting the complement here
    means a new file either ships or forces a deliberate entry in
    :data:`KNOWN_UNBUNDLED_TEMPLATE_FILES`.
    """
    backend_dir = _committed_fl_apps_dir() / fl_backend
    assert backend_dir.is_dir(), f"no committed templates for {fl_backend} at {backend_dir}"

    templates = sorted(p for p in backend_dir.iterdir() if p.is_dir())
    # Guard the guard: an empty roster would make every assertion below vacuous.
    assert templates, f"no job-type templates found under {backend_dir}"

    for template in templates:
        bundled = set(fl_service.list_local_base_files(template, fl_backend))
        committed = _committed_template_files(template)
        assert committed, f"template {template.name} has no committed files"
        unaccounted = {rel for rel in committed - bundled if rel not in KNOWN_UNBUNDLED_TEMPLATE_FILES}
        assert not unaccounted, (
            f"{fl_backend}/{template.name}: committed but not bundled and not a known exclusion: "
            f"{sorted(unaccounted)}. Either the allowlist should keep it, or add it to "
            f"KNOWN_UNBUNDLED_TEMPLATE_FILES."
        )


def test_committed_template_files_ignores_untracked_tooling_output(tmp_path):
    # The guard above measures the committed tree, not the filesystem. A template directory is a
    # live uv project root, so a working copy routinely carries a .venv and tool caches inside it —
    # if those counted, the guard would fail on exactly the trees this change protects, and its
    # message would advise exempting them as template files.
    template = tmp_path / "standard"
    (template / "app" / "__pycache__").mkdir(parents=True)
    (template / "app" / "server_app.py").write_text("x")
    (template / "app" / "__pycache__" / "server_app.cpython-312.pyc").write_bytes(b"x")
    (template / "pyproject.toml").write_text("x")
    (template / ".venv" / "lib").mkdir(parents=True)
    (template / ".venv" / "pyvenv.cfg").write_text("x")
    (template / ".venv" / "lib" / "_virtualenv.py").write_text("x")
    (template / ".ruff_cache").mkdir()
    (template / ".ruff_cache" / "CACHEDIR.TAG").write_text("x")

    assert _committed_template_files(template) == {"app/server_app.py", "pyproject.toml"}


def test_committed_template_files_keeps_ordinary_nested_content(tmp_path):
    # The narrowing must not blunt the guard: anything a template genuinely commits still counts,
    # at every depth, so a file the allowlist drops is still reported as unaccounted.
    template = tmp_path / "standard"
    (template / "app" / "config").mkdir(parents=True)
    (template / "app" / "config" / "config_fed_server.json").write_text("{}")
    (template / "docs").mkdir()
    (template / "docs" / "README.md").write_text("x")
    (template / "meta.json").write_text("{}")

    assert _committed_template_files(template) == {
        "app/config/config_fed_server.json",
        "docs/README.md",
        "meta.json",
    }


@pytest.mark.parametrize("fl_backend", list(FLBackend))
def test_every_backend_has_bundling_rules(fl_backend):
    """A backend added to FLBackend without both maps raised a bare KeyError from inside the bundler.

    FLBackend's docstring invites adding a backend "in this one place", so the omission is a
    realistic mistake; this fails in CI instead.
    """
    assert fl_backend in fl_service.BUNDLED_APP_DIR_PREFIXES
    assert fl_backend in fl_service.BUNDLED_ROOT_FILES


def test_list_local_base_files_root_file_is_per_backend(tmp_path):
    # Each backend keeps exactly one root file: FLARE's job definition, Flower's FAB definition.
    # The other backend's is not deployable here and must not ride along.
    base = tmp_path / "base"
    (base / "app").mkdir(parents=True)
    (base / "app" / "keep.py").write_text("x")
    (base / "meta.json").write_text("{}")
    (base / "pyproject.toml").write_text("x")

    assert fl_service.list_local_base_files(base, FLBackend.NVFLARE) == ["app/keep.py", "meta.json"]
    assert fl_service.list_local_base_files(base, FLBackend.FLOWER) == ["app/keep.py", "pyproject.toml"]


def _multi_site_template(tmp_path: Path) -> Path:
    """A FLARE-style template with per-site app variants beside ``app/``.

    ``meta.json``'s ``deploy_map`` names each folder and FLARE deploys it to the sites listed —
    the layout ``bundle_nvflare_application`` scans for and fl-api-base's job assembly documents.
    """
    base = tmp_path / "base"
    (base / "app" / "config").mkdir(parents=True)
    (base / "app" / "config" / "config_fed_server.json").write_text("{}")
    (base / "app_site1" / "config").mkdir(parents=True)
    (base / "app_site1" / "config" / "config_fed_client.json").write_text("{}")
    (base / "app_site-2" / "custom").mkdir(parents=True)
    (base / "app_site-2" / "custom" / "flip.py").write_text("x")
    (base / "meta.json").write_text("{}")
    (base / "pyproject.toml").write_text("x")
    return base


def test_list_local_base_files_keeps_nvflare_per_site_app_folders(tmp_path):
    # FLARE's multi-site layout is a documented capability (app_site-N folders named in
    # meta.json's deploy_map), so the allowlist must keep app_* beside app/ — the positional rule
    # is "an app folder", not "a directory literally named app".
    base = _multi_site_template(tmp_path)

    assert fl_service.list_local_base_files(base, FLBackend.NVFLARE) == [
        "app/config/config_fed_server.json",
        "app_site-2/custom/flip.py",
        "app_site1/config/config_fed_client.json",
        "meta.json",
    ]


def test_list_local_base_files_flower_keeps_only_app(tmp_path, caplog):
    # A Flower App Bundle has exactly one app package, so the same tree under the Flower rule
    # bundles app/ alone and records the per-site folders as excluded.
    base = _multi_site_template(tmp_path)

    with caplog.at_level(logging.DEBUG):
        kept = fl_service.list_local_base_files(base, FLBackend.FLOWER)

    assert kept == ["app/config/config_fed_server.json", "pyproject.toml"]
    assert "'app_site1/'" in caplog.text
    assert "'app_site-2/'" in caplog.text


@pytest.mark.parametrize("fl_backend", [FLBackend.NVFLARE, FLBackend.FLOWER])
def test_list_local_base_files_rejects_app_lookalike_dirs(tmp_path, fl_backend, caplog):
    # Merely starting with "app" is not enough on either backend: apps/ and application/ are not
    # app folders and must not ride along under a prefix match.
    base = tmp_path / "base"
    (base / "app").mkdir(parents=True)
    (base / "app" / "keep.py").write_text("x")
    for lookalike in ("apps", "application", "appendix"):
        (base / lookalike).mkdir()
        (base / lookalike / "stray.py").write_text("x")
    (base / "meta.json").write_text("{}")
    (base / "pyproject.toml").write_text("x")

    with caplog.at_level(logging.DEBUG):
        kept = fl_service.list_local_base_files(base, fl_backend)

    assert [p for p in kept if p.startswith("app/")] == ["app/keep.py"]
    assert not [p for p in kept if p.startswith(("apps/", "application/", "appendix/"))]
    for lookalike in ("apps", "application", "appendix"):
        assert f"'{lookalike}/'" in caplog.text


def test_is_bundled_app_dir_is_per_backend():
    assert fl_service.is_bundled_app_dir("app", FLBackend.NVFLARE)
    assert fl_service.is_bundled_app_dir("app", FLBackend.FLOWER)
    assert fl_service.is_bundled_app_dir("app_site1", FLBackend.NVFLARE)
    assert fl_service.is_bundled_app_dir("app_site-1", FLBackend.NVFLARE)
    assert not fl_service.is_bundled_app_dir("app_site1", FLBackend.FLOWER)
    for lookalike in ("apps", "application", "app-site1", "myapp", ""):
        assert not fl_service.is_bundled_app_dir(lookalike, FLBackend.NVFLARE)
        assert not fl_service.is_bundled_app_dir(lookalike, FLBackend.FLOWER)
    assert fl_service.describe_bundled_app_dirs(FLBackend.NVFLARE) == "app/ or app_*/"
    assert fl_service.describe_bundled_app_dirs(FLBackend.FLOWER) == "app/"


def test_list_local_base_files_returns_sorted_nested_relpaths(tmp_path):
    (tmp_path / "app" / "custom" / "sub").mkdir(parents=True)
    (tmp_path / "app" / "custom" / "sub" / "deep.py").write_text("x")
    (tmp_path / "app" / "config").mkdir(parents=True)
    (tmp_path / "app" / "config" / "config_fed_server.json").write_text("{}")
    (tmp_path / "pyproject.toml").write_text("x")

    # Directories are not returned, only files; paths are relative POSIX and sorted.
    assert fl_service.list_local_base_files(tmp_path, FLBackend.FLOWER) == [
        "app/config/config_fed_server.json",
        "app/custom/sub/deep.py",
        "pyproject.toml",
    ]


def test_list_local_base_files_logs_what_it_dropped(tmp_path, caplog):
    # FL_APP_BASE_DIR may point at an operator-provided tree, where the allowlist fails CLOSED.
    # The debug log is what makes such an omission diagnosable from the bundling logs instead of
    # surfacing later as a missing file at a trust.
    base = tmp_path / "base"
    (base / "app").mkdir(parents=True)
    (base / "app" / "client_app.py").write_text("x")
    (base / "pyproject.toml").write_text("x")
    (base / "operator_extra.py").write_text("x")

    with caplog.at_level(logging.DEBUG):
        kept = fl_service.list_local_base_files(base, FLBackend.FLOWER)

    assert kept == ["app/client_app.py", "pyproject.toml"]
    assert "operator_extra.py" in caplog.text


@patch("flip_api.fl_services.services.fl_service.JobRequiredFiles.is_valid_job_type", return_value=True)
@patch("flip_api.fl_services.services.fl_service.verify_bundle_paths")
@patch("flip_api.fl_services.services.fl_service.JobRequiredFiles.get_required_files")
@patch("flip_api.fl_services.services.fl_service.S3Client")
def test_bundle_nvflare_application_uploads_nested_base_paths(
    mock_s3, mock_required, mock_verify, mock_is_valid, model_id, mocked_settings
):
    """Deeply nested base files are uploaded to matching nested destination keys (paths not flattened)."""
    base_dir = mocked_settings.FL_APP_BASE_DIR
    model_bucket = mocked_settings.SCANNED_MODEL_FILES_BUCKET
    dest_bucket = mocked_settings.FL_APP_DESTINATION_BUCKET

    write_base_tree(
        base_dir, "nvflare", "standard", ["app/config/config_fed_server.json", "app/custom/sub/deep.py", "meta.json"]
    )

    mock_client = mock_s3.return_value
    mock_client.get_object.return_value = _config_json({"job_type": "standard"})
    mock_required.return_value = ["config.json"]
    mock_client.list_objects.side_effect = [
        [f"{model_bucket}/{model_id}/config.json"],
        [],  # dest clear
    ]
    mock_client.object_exists.return_value = False
    mock_verify.return_value = None

    fl_service.bundle_nvflare_application(model_id)

    mock_client.upload_file.assert_any_call(
        str(Path(base_dir) / "nvflare/standard/app/custom/sub/deep.py"),
        f"{dest_bucket}/{model_id}/app/custom/sub/deep.py",
    )
    mock_client.upload_file.assert_any_call(
        str(Path(base_dir) / "nvflare/standard/app/config/config_fed_server.json"),
        f"{dest_bucket}/{model_id}/app/config/config_fed_server.json",
    )


@patch("flip_api.fl_services.services.fl_service.JobRequiredFiles.is_valid_job_type", return_value=True)
@patch("flip_api.fl_services.services.fl_service.verify_bundle_paths")
@patch("flip_api.fl_services.services.fl_service.JobRequiredFiles.get_required_files")
@patch("flip_api.fl_services.services.fl_service.S3Client")
def test_bundle_nvflare_application_propagates_upload_failure(
    mock_s3, mock_required, mock_verify, mock_is_valid, model_id, mocked_settings
):
    """A failed base-file upload aborts the bundle (the error is not swallowed)."""
    base_dir = mocked_settings.FL_APP_BASE_DIR
    model_bucket = mocked_settings.SCANNED_MODEL_FILES_BUCKET

    write_base_tree(base_dir, "nvflare", "standard", ["app/file1.py", "meta.json"])

    mock_client = mock_s3.return_value
    mock_client.get_object.return_value = _config_json({"job_type": "standard"})
    mock_required.return_value = ["config.json"]
    mock_client.list_objects.side_effect = [
        [f"{model_bucket}/{model_id}/config.json"],
        [],  # dest clear
    ]
    mock_client.upload_file.side_effect = Exception("S3 upload boom")

    with pytest.raises(Exception, match="S3 upload boom"):
        fl_service.bundle_nvflare_application(model_id)


class TestNormaliseJobType:
    """The pre-rename alias contract, exercised against the REAL in-repo manifest — no mocks.

    The manifest dropped every ``*_client_api`` key when the Client-API templates took over the
    plain names, so validation alone would reject every pre-rename model at training start.
    ``_normalise_job_type`` is what keeps the documented "aliases survive for models created
    before the rename" contract true — these tests pin that unmocked, so a future cleanup of
    either half (the alias map or the manifest) cannot silently break it again.
    """

    @pytest.mark.parametrize(
        ("alias", "resolved"),
        [
            ("standard_client_api", "standard"),
            ("evaluation_client_api", "evaluation"),
        ],
    )
    def test_pre_rename_aliases_resolve_against_the_real_manifest(self, real_manifest_settings, alias, resolved):
        assert fl_service._normalise_job_type(alias, FLBackend.NVFLARE) == resolved

    @pytest.mark.parametrize("job_type", ["standard", "evaluation", "fed_opt", "inference"])
    def test_plain_names_pass_through_against_the_real_manifest(self, real_manifest_settings, job_type):
        assert fl_service._normalise_job_type(job_type, FLBackend.NVFLARE) == job_type

    def test_retired_names_are_absent_from_the_real_manifest(self, real_manifest_settings):
        """The breaking manifest change itself: the *_client_api keys are gone — only the alias
        map keeps those uploads working."""
        for alias in fl_service.JOB_TYPE_ALIASES:
            assert not fl_service.JobRequiredFiles.is_valid_job_type(alias, FLBackend.NVFLARE)

    @pytest.mark.parametrize("job_type", ["diffusion_model", "diffusion_model_client_api"])
    def test_the_removed_diffusion_model_job_type_is_refused(self, real_manifest_settings, job_type):
        """The two-stage diffusion job type is gone from the manifest, under either spelling."""
        with pytest.raises(fl_service.UnknownJobTypeError):
            fl_service._normalise_job_type(job_type, FLBackend.NVFLARE)

    def test_unknown_type_error_names_the_valid_set_and_the_fix(self, real_manifest_settings):
        with pytest.raises(fl_service.UnknownJobTypeError) as excinfo:
            fl_service._normalise_job_type("not_a_job_type", FLBackend.NVFLARE)
        message = str(excinfo.value)
        assert "standard" in message
        assert "re-upload" in message


class TestRealRequiredFilesManifests:
    """The shipped ``fl-apps/<backend>/required_files.json`` manifests, unmocked.

    Every other required-files test patches ``get_required_files``, so nothing pinned what the
    committed manifests actually say — which is how the Flower ones drifted into omitting
    ``config.json``. That file is the only way either backend selects a job type
    (``bundle_*_application`` reads ``job_type`` from it and nothing else), so a job type that
    does not require it is reachable only by the ``standard`` default.
    """

    @pytest.mark.parametrize("fl_backend", [FLBackend.NVFLARE, FLBackend.FLOWER])
    def test_every_job_type_requires_config_json(self, real_manifest_settings, fl_backend):
        job_types = fl_service.JobRequiredFiles.get_all_job_types_with_files(fl_backend)

        assert job_types, f"no job types found in the real {fl_backend} manifest"
        for job_type, required_files in job_types.items():
            assert "config.json" in required_files, (
                f"{fl_backend}/{job_type} does not require config.json, so it can only ever be "
                f"reached through the '{fl_service.DEFAULT_JOB_TYPE}' default."
            )

    def test_flower_standard_required_files(self, real_manifest_settings):
        assert fl_service.JobRequiredFiles.get_required_files("standard", FLBackend.FLOWER) == [
            "client_app.py",
            "config.json",
            "models.py",
        ]


# ── GPU request (FLIP#70) ───────────────────────────────────────────────────────────


def test_add_fl_job_stores_a_gpu_override(model_id, fake_session):
    fl_service.add_fl_job(model_id, [], fake_session, resources=IJobResources(num_gpus=1))

    job = fake_session.add.call_args.args[0]
    assert job.num_gpus == 1


def test_add_fl_job_without_an_override_leaves_the_column_null(model_id, fake_session):
    fl_service.add_fl_job(model_id, [], fake_session)

    job = fake_session.add.call_args.args[0]
    assert job.num_gpus is None


def _start(model_id, fl_job_id, fake_session, job, upload_reply=None):
    """Run start_training against a stored job row; return what was uploaded and what was logged."""
    fake_session.get.return_value = job
    fake_session.exec.return_value.one_or_none.return_value = JobStatus.IN_PROGRESS  # the job is still being prepared
    with (
        patch("flip_api.fl_services.services.fl_service.submit_job"),
        patch("flip_api.fl_services.services.fl_service.upload_app", return_value=upload_reply) as upload,
        patch("flip_api.fl_services.services.fl_service.encrypt", return_value="encrypted"),
        patch(
            "flip_api.fl_services.services.fl_scheduler_service.get_required_training_details",
            return_value=MagicMock(project_id="proj", cohort_query="query"),
        ),
        patch("flip_api.model_services.services.model_service.add_log") as add_log,
    ):
        fl_service.start_training(
            model_id, fl_job_id, ["Trust_1"], "endpoint", ["url"], fake_session, fl_backend=FLBackend.FLOWER
        )
    return upload.call_args.args[1], [(c.args[1], c.kwargs.get("success", True)) for c in add_log.call_args_list]


def test_start_training_sends_the_runs_override_to_the_fl_api(model_id, fl_job_id, fake_session):
    job = FLJob(id=fl_job_id, model_id=model_id, num_gpus=2)

    body, _ = _start(model_id, fl_job_id, fake_session, job)

    assert body.resources == IJobResources(num_gpus=2)


def test_start_training_without_an_override_sends_none(model_id, fl_job_id, fake_session):
    body, _ = _start(model_id, fl_job_id, fake_session, FLJob(id=fl_job_id, model_id=model_id))

    assert body.resources is None


def test_start_training_logs_the_request_the_fl_api_applied_and_where_it_came_from(model_id, fl_job_id, fake_session):
    reply = {"message": "ok", "resources": {"num_gpus": 1}, "resources_source": "meta.json"}

    _, logged = _start(model_id, fl_job_id, fake_session, FLJob(id=fl_job_id, model_id=model_id), reply)

    assert ("GPU request per trust: 1 GPU (from the job's meta.json)", True) in logged


def test_start_training_logs_the_platform_default_gpu_request(model_id, fl_job_id, fake_session):
    reply = {"message": "ok", "resources": {"num_gpus": 0}, "resources_source": "default"}

    _, logged = _start(model_id, fl_job_id, fake_session, FLJob(id=fl_job_id, model_id=model_id), reply)

    assert ("GPU request per trust: no GPU (the platform default)", True) in logged


def test_start_training_logs_a_cpu_only_override(model_id, fl_job_id, fake_session):
    job = FLJob(id=fl_job_id, model_id=model_id, num_gpus=0)
    reply = {"message": "ok", "resources": {"num_gpus": 0}, "resources_source": "submission"}

    _, logged = _start(model_id, fl_job_id, fake_session, job, reply)

    assert ("GPU request per trust: no GPU (set for this run)", True) in logged


@patch("flip_api.fl_services.services.fl_service.logger")
def test_start_training_skips_the_log_for_an_unreadable_gpu_request(mock_logger, model_id, fl_job_id, fake_session):
    reply = {"message": "ok", "resources": {"num_gpus": "lots"}}

    _, logged = _start(model_id, fl_job_id, fake_session, FLJob(id=fl_job_id, model_id=model_id), reply)

    assert logged == []
    assert "Unreadable GPU request" in mock_logger.warning.call_args.args[0]


def test_start_training_says_when_flower_records_but_does_not_enforce_the_request(model_id, fl_job_id, fake_session):
    job = FLJob(id=fl_job_id, model_id=model_id, num_gpus=1)
    reply = {"message": "ok", "resources": {"num_gpus": 1}, "resources_enforced": False}

    _, logged = _start(model_id, fl_job_id, fake_session, job, reply)

    assert (
        "GPU request per trust: 1 GPU, recorded but not enforced: Flower does not schedule jobs by GPU",
        False,
    ) in logged


def test_start_training_warns_when_the_fl_api_ignored_an_override(model_id, fl_job_id, fake_session):
    """An fl-api that predates per-job requests drops the field silently; say so instead of implying it applied."""
    job = FLJob(id=fl_job_id, model_id=model_id, num_gpus=1)

    _, logged = _start(model_id, fl_job_id, fake_session, job, {"message": "ok"})

    assert any("did not report applying the GPU request" in text and not ok for text, ok in logged)


def test_start_training_logs_nothing_about_gpus_when_flower_got_no_override(model_id, fl_job_id, fake_session):
    reply = {"message": "ok", "resources": None, "resources_enforced": False}
    _, logged = _start(model_id, fl_job_id, fake_session, FLJob(id=fl_job_id, model_id=model_id), reply)

    assert logged == []


# --- the project's NVFLARE study on submit, list and abort (FLIP#1678) ---------------------------

PROJECT_STUDY = "8b2e9d6e-5a53-4f2e-9c37-2c8f4f0f2d11"


@patch("flip_api.fl_services.services.fl_service.submit_job")
@patch("flip_api.fl_services.services.fl_service.upload_app")
@patch("flip_api.fl_services.services.fl_service.encrypt")
@patch("flip_api.fl_services.services.fl_scheduler_service.get_required_training_details")
def test_start_training_submits_under_the_project_study(
    mock_get_required, mock_encrypt, mock_upload, mock_submit, model_id, fl_job_id, fake_session
):
    mock_get_required.return_value = MagicMock(project_id=PROJECT_STUDY, cohort_query="query")
    mock_encrypt.return_value = "encrypted"
    fake_session.get.return_value = FLJob(id=fl_job_id, model_id=model_id)
    fake_session.exec.return_value.one_or_none.return_value = JobStatus.IN_PROGRESS

    fl_service.start_training(
        model_id=model_id,
        fl_job_id=fl_job_id,
        clients=["client1"],
        endpoint="endpoint",
        bundle_urls=["url"],
        session=fake_session,
        fl_backend=FLBackend.FLOWER,
    )

    assert mock_submit.call_args.kwargs["study"] == PROJECT_STUDY


@pytest.mark.parametrize("status_after_submit", [JobStatus.DELETED, JobStatus.COMPLETED], ids=["stopped", "completed"])
@patch("flip_api.fl_services.services.fl_service.abort_job")
@patch("flip_api.fl_services.services.fl_service.submit_job")
@patch("flip_api.fl_services.services.fl_service.upload_app")
@patch("flip_api.fl_services.services.fl_service.encrypt", return_value="encrypted")
@patch("flip_api.fl_services.services.fl_scheduler_service.get_required_training_details")
def test_start_training_raises_when_the_job_ended_during_the_submit(
    mock_get_required,
    mock_encrypt,
    mock_upload,
    mock_submit,
    mock_abort,
    status_after_submit,
    model_id,
    fl_job_id,
    fake_session,
):
    # The submit request is the window: a Stop in it finds no backend job id and aborts nothing (#2553).
    # The caller, prepare_and_start_training, aborts the run.
    mock_get_required.return_value = MagicMock(project_id=PROJECT_STUDY, cohort_query="query")
    fake_session.get.return_value = FLJob(id=fl_job_id, model_id=model_id)
    fake_session.exec.return_value.one_or_none.side_effect = [
        JobStatus.IN_PROGRESS,
        JobStatus.IN_PROGRESS,
        status_after_submit,
    ]

    with pytest.raises(JobAbortedError):
        fl_service.start_training(
            model_id=model_id,
            fl_job_id=fl_job_id,
            clients=["client1"],
            endpoint="endpoint",
            bundle_urls=["url"],
            session=fake_session,
            fl_backend=FLBackend.FLOWER,
        )

    mock_submit.assert_called_once()
    mock_abort.assert_not_called()


@patch("flip_api.fl_services.services.fl_service.add_fl_backend_job_id")
@patch("flip_api.fl_services.services.fl_service.http_post")
def test_submit_job_sends_the_study(mock_post, mock_add, fl_job_id, model_id, fake_session):
    mock_post.return_value = "backend-job-99"

    fl_service.submit_job(
        fl_job_id,
        "endpoint",
        model_id,
        fake_session,
        study=PROJECT_STUDY,
        trusts=["Trust_1", "Trust_2"],
        fl_backend=FLBackend.NVFLARE,
    )

    mock_post.assert_called_once_with(f"endpoint/submit_job/{model_id}", timeout=30, params=[("study", PROJECT_STUDY)])


def test_submit_job_sends_the_trust_slot_names():
    with (
        patch("flip_api.fl_services.services.fl_service.add_fl_backend_job_id"),
        patch("flip_api.fl_services.services.fl_service.http_post", return_value="job-1") as mock_post,
    ):
        fl_service.submit_job(
            uuid4(),
            "endpoint",
            uuid4(),
            MagicMock(),
            study="proj",
            trusts=["Trust_1", "Trust_2"],
            fl_backend=FLBackend.FLOWER,
        )

    params = mock_post.call_args.kwargs["params"]
    assert [v for k, v in params if k == "trusts"] == ["Trust_1", "Trust_2"]
    assert ("study", "proj") in params


@patch("flip_api.fl_services.services.fl_service.http_get")
def test_list_backend_jobs_sends_each_study(mock_http_get):
    mock_http_get.return_value = []

    fl_service.list_backend_jobs("http://fl-api-net-1:8000", ["a", "b"])

    mock_http_get.assert_called_once_with(
        "http://fl-api-net-1:8000/list_jobs", timeout=30, params=[("study", "a"), ("study", "b")]
    )


@patch("flip_api.fl_services.services.fl_service.http_get")
def test_extract_current_job_data_sends_the_study(mock_http_get):
    mock_http_get.return_value = [{"job_id": "job123", "status": "RUNNING"}]

    fl_service.extract_current_job_data("http://fl-api", "job123", study=PROJECT_STUDY)

    mock_http_get.assert_called_once_with("http://fl-api/list_jobs", timeout=30, params=[("study", PROJECT_STUDY)])


@patch("flip_api.fl_services.services.fl_service.http_delete")
def test_abort_job_sends_the_study(mock_delete):
    mock_delete.return_value = {"status": "aborted"}

    fl_service.abort_job("endpoint", "job-id", study=PROJECT_STUDY)

    mock_delete.assert_called_once_with("endpoint/abort_job/job-id", timeout=30, params=[("study", PROJECT_STUDY)])


@patch("flip_api.fl_services.services.fl_service.extract_current_job_data")
@patch("flip_api.fl_services.services.fl_service.get_submitted_job")
@patch("flip_api.fl_services.services.fl_service.fetch_server_status")
@patch("flip_api.fl_services.services.fl_service.abort_job")
@patch("flip_api.fl_services.services.fl_scheduler_service.get_net_by_job_id")
@patch("flip_api.fl_services.services.fl_scheduler_service.remove_job_from_queue")
@patch("flip_api.fl_services.services.fl_scheduler_service.release_net_for_job")
def test_abort_model_training_uses_the_models_project_study(
    mock_release,
    mock_remove,
    mock_get_net,
    mock_abort,
    mock_fetch_server_status,
    mock_get_submitted_job,
    mock_extract_current_job_data,
    model_id,
    fake_session,
):
    mock_remove.return_value = [JobStatus.IN_PROGRESS]
    mock_get_submitted_job.return_value = (uuid4(), "job123")
    mock_get_net.return_value = MagicMock(endpoint="http://fl-api-endpoint", name="net1")
    mock_fetch_server_status.return_value = {"status": "running"}
    mock_extract_current_job_data.return_value = IJobMetaData(job_id="job123", status="RUNNING")
    fake_session.get.return_value = MagicMock(project_id=UUID(PROJECT_STUDY))

    fl_service.abort_model_training(model_id, fake_session)

    mock_extract_current_job_data.assert_called_once_with("http://fl-api-endpoint", "job123", study=PROJECT_STUDY)
    mock_abort.assert_called_once_with("http://fl-api-endpoint", "job123", study=PROJECT_STUDY)


# ---------------------------------------------------------------------
# disable_retired_clients (FLIP#2550)
# ---------------------------------------------------------------------


def _session_returning(*results):
    session = MagicMock()
    session.exec.side_effect = [MagicMock(all=MagicMock(return_value=list(r))) for r in results]
    return session


@patch("flip_api.fl_services.services.fl_service.http_post")
def test_disable_retired_clients_names_every_retired_slot_to_the_given_net(mock_post):
    session = _session_returning(["Trust_2", "Trust_5"])

    assert fl_service.disable_retired_clients(session, "http://fl-api-net-1:8000") == []

    assert [c.args[0] for c in mock_post.call_args_list] == [
        "http://fl-api-net-1:8000/disable_client/Trust_2",
        "http://fl-api-net-1:8000/disable_client/Trust_5",
    ]


@patch("flip_api.fl_services.services.fl_service.http_post")
def test_disable_retired_clients_without_a_net_goes_to_every_nvflare_net(mock_post):
    session = _session_returning(["Trust_2"], ["http://fl-api-net-1:8000", "http://fl-api-net-2:8000"])

    fl_service.disable_retired_clients(session)

    assert [c.args[0] for c in mock_post.call_args_list] == [
        "http://fl-api-net-1:8000/disable_client/Trust_2",
        "http://fl-api-net-2:8000/disable_client/Trust_2",
    ]


@patch("flip_api.fl_services.services.fl_service.http_post")
def test_disable_retired_clients_calls_nothing_when_no_slot_is_retired(mock_post):
    session = _session_returning([])

    assert fl_service.disable_retired_clients(session) == []

    mock_post.assert_not_called()
    assert session.exec.call_count == 1


@patch("flip_api.fl_services.services.fl_service.http_post")
def test_disable_retired_clients_never_raises_and_still_tries_the_next_net(mock_post):
    """A net whose FL API is down is given up on at its first failure; the others are still told."""
    mock_post.side_effect = [httpx.ConnectError("down"), None, None]
    session = _session_returning(["Trust_2", "Trust_5"], ["http://fl-api-net-1:8000", "http://fl-api-net-2:8000"])

    assert fl_service.disable_retired_clients(session) == ["http://fl-api-net-1:8000"]

    assert [c.args[0] for c in mock_post.call_args_list] == [
        "http://fl-api-net-1:8000/disable_client/Trust_2",
        "http://fl-api-net-2:8000/disable_client/Trust_2",
        "http://fl-api-net-2:8000/disable_client/Trust_5",
    ]


@patch("flip_api.fl_services.services.fl_service.http_post")
def test_disable_retired_clients_a_refused_name_does_not_stop_the_next_name(mock_post):
    """A name the FL API answers with an error status is reported, and the names after it are still sent."""
    request = httpx.Request("POST", "http://fl-api-net-1:8000/disable_client/Trust_2")
    refused = httpx.HTTPStatusError("422", request=request, response=httpx.Response(422, request=request))
    mock_post.side_effect = [refused, None]
    session = _session_returning(["Trust_2", "Trust_5"])

    assert fl_service.disable_retired_clients(session, "http://fl-api-net-1:8000") == ["http://fl-api-net-1:8000"]

    assert [c.args[0] for c in mock_post.call_args_list] == [
        "http://fl-api-net-1:8000/disable_client/Trust_2",
        "http://fl-api-net-1:8000/disable_client/Trust_5",
    ]
