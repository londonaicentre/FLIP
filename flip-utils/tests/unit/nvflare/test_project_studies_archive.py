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

"""A project's study entry where job pods read XNAT's archive in place (FLIP#1857)."""

import json
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
import requests
import yaml
from nvflare.app_opt.job_launcher.study_runtime import load_study_runtime_file, resolve_study_runtime

from flip.nvflare.k8s_job_mode import ARCHIVE_POD_PATCH, POD_TEMPLATE, STUDY_RUNTIME, STUDY_RUNTIME_DEFAULT
from flip.nvflare.project_studies import study_runtime

PROJECT = "8b2e9d6e-5a53-4f2e-9c37-2c8f4f0f2d11"
XNAT_PROJECT = "7e2cc411-ba93-48af-8474-79e56c266013"
IMAGE = "ghcr.io/londonaicentre/flare-fl-client:stag"
STREAM = {"name": "IMAGES_TRANSPORT", "value": "stream"}
ARCHIVE_VOLUME = {"name": "xnat-archive", "persistentVolumeClaim": {"claimName": "xnat-web", "readOnly": True}}
# The chart's job-pod template runs the pod as the FL image's user; the archive patch must keep that.
NON_ROOT = {"runAsNonRoot": True, "runAsUser": 1000}
XNAT_WEB_NODE = {
    "podAffinity": {
        "requiredDuringSchedulingIgnoredDuringExecution": [
            {"labelSelector": {"matchLabels": {"app.kubernetes.io/component": "xnat-web"}}, "topologyKey": "h"}
        ]
    }
}


def add_project_study(local: Path, project: str) -> None:
    """Put the built file where the kit's ``study_runtime.yaml`` links to, as ``make sync-project-studies`` does."""
    (local / STUDY_RUNTIME).write_text(json.dumps(study_runtime(local, [project])))


@pytest.fixture
def local(tmp_path) -> Path:
    """A switched kit's ``local/`` with the chart's template and archive patch for ``jobPods.images: archive``."""
    local = tmp_path / "local"
    (local / "pod_specs").mkdir(parents=True)
    job = {"name": "nvflare_job", "env": [STREAM], "volumeMounts": [{"name": "dshm", "mountPath": "/dev/shm"}]}
    volumes = [{"name": "dshm", "emptyDir": {"medium": "Memory"}}]
    pod = {
        "apiVersion": "v1",
        "kind": "Pod",
        "spec": {"securityContext": NON_ROOT, "containers": [job], "volumes": volumes},
    }
    (local / POD_TEMPLATE).write_text(yaml.safe_dump(pod))
    patch = {
        "spec": {
            "securityContext": {"supplementalGroups": [1001]},
            "affinity": XNAT_WEB_NODE,
            "volumes": [ARCHIVE_VOLUME],
        }
    }
    (local / ARCHIVE_POD_PATCH).write_text(yaml.safe_dump(patch))
    default = {"container": {"image": IMAGE}, "pod_template": POD_TEMPLATE}
    (local / STUDY_RUNTIME_DEFAULT).write_text(json.dumps({"format_version": 2, "studies": {"default": default}}))
    return local


@pytest.fixture
def imaging_api():
    """imaging-api's lookup route: the test sets ``reply``, or ``status`` for an error."""
    api = Mock(reply={"xnat_project_id": XNAT_PROJECT, "archived": True}, status=200)

    def get(url, **kwargs):
        api.calls.append((url, kwargs))
        if api.status != 200:
            error = requests.HTTPError(f"{api.status} Error", response=Mock(status_code=api.status))
            return Mock(raise_for_status=Mock(side_effect=error))
        return Mock(json=lambda: api.reply)

    api.calls = []
    with (
        patch("flip.nvflare.project_studies.FlipConstants") as constants,
        patch("flip.nvflare.project_studies.requests.get", side_effect=get),
    ):
        constants.IMAGING_API_URL = "http://imaging-api:8000/"
        constants.TRUST_INTERNAL_SERVICE_KEY_HEADER = "x-trust-internal-service-key"  # pragma: allowlist secret
        constants.TRUST_INTERNAL_SERVICE_KEY = "test-fl-client-key"  # pragma: allowlist secret
        yield api


def _pod(local: Path) -> dict:
    return json.loads((local / STUDY_RUNTIME).read_text())["studies"][PROJECT]["pod_template"]


def _job(local: Path) -> dict:
    [job] = _pod(local)["spec"]["containers"]
    return job


def _assert_streams(local: Path) -> None:
    """The pod streams and carries nothing of XNAT's, so it runs on any node while xnat-web is down."""
    pod = _pod(local)
    [job] = pod["spec"]["containers"]
    assert job["volumeMounts"] == [{"name": "dshm", "mountPath": "/dev/shm"}]
    assert job["env"] == [STREAM]
    assert [v["name"] for v in pod["spec"]["volumes"]] == ["dshm"]
    assert "affinity" not in pod["spec"]
    assert pod["spec"]["securityContext"] == NON_ROOT


def test_a_projects_job_pods_mount_only_that_projects_archive_directory_read_only(local, imaging_api):
    add_project_study(local, PROJECT)

    pod = _pod(local)
    assert pod["spec"]["volumes"] == [{"name": "dshm", "emptyDir": {"medium": "Memory"}}, ARCHIVE_VOLUME]
    # XNAT's group reads the archive, added to the pod's non-root user; on a ReadWriteOnce volume the pod lands
    # on xnat-web's node.
    assert pod["spec"]["securityContext"] == {**NON_ROOT, "supplementalGroups": [1001]}
    assert pod["spec"]["affinity"] == XNAT_WEB_NODE
    job = _job(local)
    assert job["volumeMounts"] == [
        {"name": "dshm", "mountPath": "/dev/shm"},
        {
            "name": "xnat-archive",
            "mountPath": "/app/data/xnat-archive",
            "subPath": f"archive/{XNAT_PROJECT}",
            "readOnly": True,
        },
    ]
    assert job["env"] == [{"name": "IMAGES_TRANSPORT", "value": "archive"}]
    # One route, which the fl-client's own key opens: the launcher holds no key that lists or changes projects.
    [(url, kwargs)] = imaging_api.calls
    assert url == f"http://imaging-api:8000/download/project/{PROJECT}"
    assert kwargs["headers"] == {"x-trust-internal-service-key": "test-fl-client-key"}


def test_nvflare_reads_the_entry_as_that_studys_runtime(local, imaging_api):
    add_project_study(local, PROJECT)

    runtime_file = str(local / STUDY_RUNTIME)
    runtime = resolve_study_runtime(load_study_runtime_file(runtime_file, launcher_mode="k8s"), PROJECT, runtime_file)

    assert runtime.pod_template["spec"]["containers"][0]["volumeMounts"][-1]["subPath"] == f"archive/{XNAT_PROJECT}"


@pytest.mark.parametrize(
    ("reply", "status"),
    [
        (None, 404),  # tabular, or not approved here: the trust holds no XNAT project for it
        ({"xnat_project_id": XNAT_PROJECT, "archived": False}, 200),  # nothing archived yet: no directory to mount
        (None, 500),  # more than one XNAT project claims it: imaging-api refuses to pick
        ({"xnat_project_id": "../other", "archived": True}, 200),
    ],
)
def test_without_one_archived_xnat_project_the_pod_mounts_nothing_and_streams(local, imaging_api, reply, status):
    imaging_api.reply, imaging_api.status = reply, status

    add_project_study(local, PROJECT)

    _assert_streams(local)


def test_the_operator_is_told_why_a_project_streams(local, imaging_api, capsys):
    imaging_api.reply = {"xnat_project_id": XNAT_PROJECT, "archived": False}

    add_project_study(local, PROJECT)

    err = capsys.readouterr().err
    assert f"project {PROJECT}: its job pods stream" in err
    assert "its jobs mount the archive once it has" in err


@pytest.mark.parametrize(
    "reply",
    [
        Mock(raise_for_status=Mock(side_effect=requests.HTTPError("500 Server Error"))),
        Mock(json=lambda: ["not", "an", "object"]),
        Mock(json=lambda: {"xnat_project_id": XNAT_PROJECT}),  # does not say whether anything is archived
    ],
)
def test_the_pod_streams_when_imaging_api_answers_with_an_error_or_an_unexpected_shape(local, imaging_api, reply):
    with patch("flip.nvflare.project_studies.requests.get", return_value=reply):
        add_project_study(local, PROJECT)

    _assert_streams(local)


def test_the_pod_streams_when_imaging_api_cannot_answer(local, imaging_api):
    """A job of a project with no imaging must start while XNAT is down; a pod with no mount stays in its project."""
    with patch("flip.nvflare.project_studies.requests.get", side_effect=requests.ReadTimeout("slow")):
        add_project_study(local, PROJECT)

    _assert_streams(local)


def test_without_the_charts_archive_patch_nothing_is_asked_of_imaging_api_and_the_pod_streams(local, imaging_api):
    """images: project or stream renders no patch: the sync does not look for an XNAT archive."""
    (local / ARCHIVE_POD_PATCH).unlink()

    add_project_study(local, PROJECT)

    _assert_streams(local)
    assert imaging_api.calls == []
