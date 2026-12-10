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

"""The Kubernetes self-test's checks, judged against a fake cluster (FLIP#1390).

The VM node self-test (FLIP#1406) is the acceptance checklist for every trust shape;
this is its Kubernetes form. Each check is a pure judgement over what the cluster answers, so the
fake below stands in for kubectl and helm and the tests pin what passes and what fails.
"""

import base64
import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

CHART_DIR = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("selftest_k8s", CHART_DIR / "scripts" / "selftest_k8s.py")
selftest = importlib.util.module_from_spec(_spec)
# A dataclass resolves its annotations through sys.modules, so the module must be registered first.
sys.modules["selftest_k8s"] = selftest
_spec.loader.exec_module(selftest)
node_checks = selftest.node_checks  # the shared checks the self-test runs (FLIP#1449)


def _owned(kind, name, **writers):
    """An object as `kubectl get --show-managed-fields` returns it: each writer and the field paths it owns."""

    def tree(paths):
        root: dict = {}
        for path in paths:
            node = root
            for key in path.split("/"):
                node = node.setdefault(key, {})
        return root

    managed = [
        {"manager": manager, "time": "2026-11-25T14:00:00Z", "fieldsV1": tree(paths)}
        for manager, paths in writers.items()
    ]
    return {"kind": kind, "metadata": {"name": name, "managedFields": managed}}


_ENV = 'f:spec/f:template/f:spec/f:containers/k:{"name":"trust-api"}/f:env/k:{"name":"%s"}/f:value'


def _clock(now, age=None, date="Thu, 01 Jan 1970 00:16:40 GMT"):
    """What node_checks.CLOCK prints in a container whose clock reads `now`, for a hub answer dated 1000 s."""
    return json.dumps({"before": now - 0.1, "after": now + 0.1, "date": date, "age": age})


class FakeCluster:
    """Answers the questions selftest_k8s asks of a cluster, from canned values."""

    def __init__(self, **overrides):
        self.pods = {
            c: f"{c}-0"
            for c in ("trust-api", "imaging-api", "data-access-api", "omop-db", "orthanc", "xnat-web", "fl-client")
        }
        self.workload_items = [
            {
                "kind": "Deployment",
                "metadata": {"name": "trust-api", "generation": 2},
                "spec": {"replicas": 1},
                "status": {"observedGeneration": 2, "replicas": 1, "updatedReplicas": 1, "readyReplicas": 1},
            },
            {
                "kind": "StatefulSet",
                "metadata": {"name": "omop-db"},
                "spec": {"replicas": 1},
                "status": {
                    "replicas": 1,
                    "updatedReplicas": 1,
                    "readyReplicas": 1,
                    "currentRevision": "omop-db-2",
                    "updateRevision": "omop-db-2",
                },
            },
            {
                "kind": "DaemonSet",
                "metadata": {"name": "alloy"},
                "status": {"desiredNumberScheduled": 1, "updatedNumberScheduled": 1, "numberReady": 1},
            },
        ]
        self.health = '{"status":"ok","version":"sha-1"}'
        self.hub_url = "https://hub.example/api"
        self.fl_target = "fl.hub.example:8002"
        self.hub_clock = _clock(1000.7)  # what the CLOCK script prints in trust-api; None: the hub did not answer
        self.unreachable = {"https://example.com/", "https://www.wikipedia.org/"}  # what the node's network blocks
        self.answers = {}  # a target that answers something other than "reached"
        self.diff = (0, "")  # kubectl diff of the release's manifest: exit code and output
        self.documents = []  # the manifest's objects as JSON
        # The release's objects with who wrote which fields: Helm the spec, the cluster's controllers the status.
        self.objects = [
            _owned(
                "Deployment", "trust-api", helm=[_ENV % "ENV"], **{"kube-controller-manager": ["f:status/f:replicas"]}
            )
        ]
        self.fl_client_reaches = {"imaging-api:8000"}  # the services that accept a connection from the FL client
        self.imaging_row = "1"
        self.orthanc_creds = "flip:s3cret"
        self.orthanc_statistics = '{"CountInstances": 250, "CountStudies": 25}'
        self.orthanc_anonymous_code = "401"
        self.kit_present = True
        self.fl_mounts = [
            {"name": "fl-client-kit", "mountPath": "/app/local", "subPath": "local"},
            {"name": "fl-client-kit", "mountPath": "/app/startup", "subPath": "startup"},
        ]
        self.fl_states = [(True, 0), (True, 0)]
        self.exec_log = []
        self.__dict__.update(overrides)

    def workloads(self):
        return self.workload_items

    def pod(self, component):
        return self.pods.get(component)

    def container_port(self, pod):
        return 8000

    def orthanc_credentials(self):
        return self.orthanc_creds

    def container_state(self, pod):
        return self.fl_states.pop(0)

    def mounts(self, pod, container):
        return self.fl_mounts if container == "fl-client" else []

    def manifest(self):
        return "kind: Deployment"

    def manifest_diff(self, manifest):
        return self.diff

    def manifest_objects(self, manifest):
        return self.objects

    def manifest_documents(self, manifest):
        return self.documents

    def addresses(self, pod):
        return [f"ip-{pod}"]

    def image(self, pod):
        return f"ghcr.io/londonaicentre/{pod.removesuffix('-0')}:v1"

    def logs(self, pod, lines):
        return "connecting to fl-server\nTraceback: ConnectionRefusedError\n"

    def exec(self, pod, script, stdin=None):
        self.exec_log.append((pod, script, stdin))
        if "urllib.error" in script:  # the egress probe: its targets arrive on stdin
            targets = json.loads(stdin)["targets"]
            # A tcp://ip-<pod>:<port> target is another service of the trust, asked by address.
            shut = {
                t for t in targets if t.startswith("tcp://") and t[9:].replace("-0", "") not in self.fl_client_reaches
            }
            answers = {t: "TimeoutError: timed out" if t in self.unreachable | shut else "reached" for t in targets}
            return True, json.dumps({t: self.answers.get(t, answer) for t, answer in answers.items()})
        if script == "printenv CENTRAL_HUB_API_URL":
            if self.hub_url is None:  # exec refused
                return False, 'Error from server (Forbidden): pods "trust-api-0" is forbidden'
            return True, self.hub_url
        if node_checks.CLOCK in script:  # the clock read: the hub's /health arrives on stdin
            if self.hub_clock is None:
                return False, "urllib.error.URLError: <urlopen error timed out>\ncommand terminated with exit code 1"
            return True, self.hub_clock
        if script.startswith("cat ") and "fed_client.json" in script:
            return True, json.dumps({"servers": [{"service": {"target": self.fl_target}}]})
        if "/proc/1/cmdline" in script:
            return True, f"flower-supernode\n--superlink\n{self.fl_target}\n--insecure"
        if "/health" in script:
            return (self.health is not None), self.health or "connection refused"
        if "omop.image_occurrence" in script:
            return (self.imaging_row is not None), self.imaging_row or "relation does not exist"
        if "/statistics" in script:
            return (self.orthanc_statistics is not None), self.orthanc_statistics or "401"
        if "http_code" in script:
            return True, self.orthanc_anonymous_code
        if "fed_client.json" in script or "ca.crt" in script:
            return self.kit_present, "" if self.kit_present else "missing"
        raise AssertionError(f"unexpected exec: {script}")


# ── release ready ───────────────────────────────────────────────────────────────────


def test_a_release_whose_workloads_are_all_ready_passes():
    check = selftest.check_release_ready(FakeCluster())

    assert check.ok, check.detail


def test_a_workload_short_of_its_replicas_fails_and_is_named():
    cluster = FakeCluster()
    cluster.workload_items[1]["status"]["readyReplicas"] = 0

    check = selftest.check_release_ready(cluster)

    assert not check.ok
    assert "omop-db" in check.detail


@pytest.mark.parametrize(
    ("index", "status", "why"),
    [
        # helm upgrade with a crash-looping new pod: the old one is still Ready, so the count is met.
        (0, {"replicas": 2, "updatedReplicas": 1, "readyReplicas": 1}, "old replica"),
        (0, {"replicas": 1, "updatedReplicas": 0, "readyReplicas": 1}, "old replica"),
        (0, {"replicas": 0, "updatedReplicas": 0, "readyReplicas": 0}, "0/1 updated"),
        (0, {"observedGeneration": 1}, "not yet observed"),
        (1, {"currentRevision": "omop-db-1", "updateRevision": "omop-db-2"}, "update revision"),
        (2, {"updatedNumberScheduled": 0}, "0/1 updated"),
    ],
)
def test_a_release_still_rolling_out_fails_although_its_old_pods_are_ready(index, status, why):
    cluster = FakeCluster()
    cluster.workload_items[index]["status"].update(status)

    check = selftest.check_release_ready(cluster)

    assert not check.ok
    assert why in check.detail, check.detail


def test_the_pod_tested_is_a_ready_one_never_a_terminating_one(monkeypatch):
    def pod(name, ready, deleting=False):
        meta = {"name": name, **({"deletionTimestamp": "2026-10-14T00:00:00Z"} if deleting else {})}
        return {"metadata": meta, "status": {"conditions": [{"type": "Ready", "status": str(ready)}]}}

    cluster = selftest.KubectlCluster("flip-trust", "trust-release", None)
    items = [pod("old", True, deleting=True), pod("new-crashing", False), pod("new-ready", True)]
    monkeypatch.setattr(cluster, "_json", lambda _args: {"items": items})
    assert cluster.pod("fl-client") == "new-ready"
    items[:] = [pod("old", True, deleting=True)]
    assert cluster.pod("fl-client") is None


def test_a_release_with_no_workloads_fails():
    assert not selftest.check_release_ready(FakeCluster(workload_items=[])).ok


# ── FL kit ──────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("backend", ["nvflare", "flower"])
def test_the_kit_check_looks_for_the_backends_own_kit_files(backend):
    cluster = FakeCluster()

    check = node_checks.check_fl_kit(cluster, backend)

    assert check.ok, check.detail
    script = cluster.exec_log[-1][1]
    assert ("fed_client.json" in script) == (backend == "nvflare")
    assert ("ca.crt" in script) == (backend == "flower")


def test_a_client_without_its_kit_fails():
    assert not node_checks.check_fl_kit(FakeCluster(kit_present=False), "nvflare").ok


def test_the_nvflare_kit_check_reads_the_kit_where_the_pod_mounts_it():
    """With job pods the chart mounts the kit under the parent's workspace, not /app (FLIP#1958).

    The check used to look only in /app/startup, so it failed on every job-pod trust while the client was connected.
    """
    workspace = "/var/tmp/nvflare/workspace"
    cluster = FakeCluster(
        fl_mounts=[
            {"name": "fl-client-kit", "mountPath": f"{workspace}/startup", "subPath": "startup", "readOnly": True},
            {"name": "workspace", "mountPath": workspace},
        ]
    )

    check = node_checks.check_fl_kit(cluster, "nvflare")

    assert check.ok, check.detail
    assert cluster.exec_log[-1][1] == f"test -s {workspace}/startup/fed_client.json"
    assert f"{workspace}/startup/fed_client.json" in check.detail


def test_a_client_mounting_no_kit_folder_fails_without_exec():
    cluster = FakeCluster(fl_mounts=[{"name": "workspace", "mountPath": "/var/tmp/nvflare/workspace"}])

    check = node_checks.check_fl_kit(cluster, "nvflare")

    assert not check.ok
    assert "startup/" in check.detail
    assert cluster.exec_log == []


def test_a_missing_kit_is_reported_at_the_path_the_client_reads():
    check = node_checks.check_fl_kit(FakeCluster(kit_present=False), "nvflare")

    assert not check.ok
    assert "/app/startup/fed_client.json" in check.detail


def test_no_fl_client_pod_fails_the_kit_check():
    cluster = FakeCluster()
    del cluster.pods["fl-client"]

    assert not node_checks.check_fl_kit(cluster, "nvflare").ok


# ── API health ──────────────────────────────────────────────────────────────────────


def test_an_api_answering_status_ok_passes():
    check = node_checks.check_health(FakeCluster(), "trust-api")

    assert check.ok, check.detail
    assert check.name == "trust-api health"


@pytest.mark.parametrize("body", ['{"status":"degraded"}', "not json", None])
def test_an_api_not_answering_status_ok_fails(body):
    assert not node_checks.check_health(FakeCluster(health=body), "imaging-api").ok


# ── seeding ─────────────────────────────────────────────────────────────────────────


def test_omop_with_imaging_rows_is_seeded():
    assert node_checks.check_omop_seeded(FakeCluster()).ok


@pytest.mark.parametrize("row", ["", None, "ERROR: x"], ids=["empty table", "no table", "error"])
def test_omop_without_imaging_rows_is_not_seeded(row):
    """Persons alone (Synthea's) do not count: the imaging projects were never loaded."""
    assert not node_checks.check_omop_seeded(FakeCluster(imaging_row=row)).ok


def test_orthanc_holding_studies_is_seeded_and_the_credential_goes_on_stdin():
    cluster = FakeCluster()

    seeded = node_checks.check_orthanc_seeded(cluster)

    assert seeded.ok, seeded.detail
    stats_call = next(call for call in cluster.exec_log if "/statistics" in call[1])
    assert stats_call[2] == "flip:s3cret"
    assert "s3cret" not in stats_call[1], "the credential would show in the pod's process list"


def test_an_empty_orthanc_is_not_seeded():
    seeded = node_checks.check_orthanc_seeded(
        FakeCluster(orthanc_statistics='{"CountInstances": 0, "CountStudies": 0}')
    )

    assert not seeded.ok
    assert seeded.detail == node_checks.ORTHANC_EMPTY


def test_an_unreadable_orthanc_count_fails_and_is_not_called_empty():
    seeded = node_checks.check_orthanc_seeded(FakeCluster(orthanc_statistics="<html>502</html>"))

    assert not seeded.ok
    assert seeded.detail != node_checks.ORTHANC_EMPTY


def test_an_orthanc_that_cannot_be_asked_reports_its_rows_instead_of_skipping_them():
    """An error reading Orthanc is no evidence it is empty: nothing is skipped as 'reports no instance'."""

    class Broken(FakeCluster):
        def orthanc_credentials(self):
            raise RuntimeError("Secret unreadable")

    checks = {
        c.name: c for c in selftest.run_checks(Broken(), _values(orthanc=False), lambda: (0, "C-STORE sent", ""), 0, 0)
    }

    assert checks["orthanc seeded"].status is selftest.trust_checks.Status.ERROR
    assert checks["orthanc requires auth"].ok, "the auth check needs no credentials"
    assert checks["xnat c-store"].status is not selftest.trust_checks.Status.SKIPPED


# ── Orthanc auth ────────────────────────────────────────────────────────────────────


def test_orthanc_refusing_an_anonymous_request_passes():
    auth = node_checks.check_orthanc_auth(FakeCluster())

    assert auth.ok, auth.detail
    assert auth.name == "orthanc requires auth"


@pytest.mark.parametrize("code", ["200", "000", ""])
def test_orthanc_answering_anonymously_or_not_at_all_fails(code):
    auth = node_checks.check_orthanc_auth(FakeCluster(orthanc_anonymous_code=code))

    assert not auth.ok


# ── C-STORE ─────────────────────────────────────────────────────────────────────────


def test_the_cstore_check_is_the_smokes_verdict_with_its_last_line():
    passed = node_checks.check_cstore(
        lambda: (0, "\x1b[0;32m✓ received\x1b[0m\n\x1b[0;32m✅ C-STORE smoke passed\x1b[0m\n", "")
    )
    failed = node_checks.check_cstore(lambda: (1, "▶ start\n\x1b[0;31m✗ no receiver-side evidence\x1b[0m\n", ""))

    assert passed.ok
    assert passed.detail == "✅ C-STORE smoke passed"
    assert not failed.ok
    assert failed.detail == "✗ no receiver-side evidence"


def test_an_inconclusive_smoke_fails_the_checklist():
    # smoke-cstore exits 2 when an arrival-time match is its only evidence (FLIP#1378). That is
    # a warning for an operator at a terminal, but an acceptance checklist must not pass on it.
    check = node_checks.check_cstore(lambda: (2, "⚠ inconclusive: the only evidence is an arrival time\n", ""))

    assert not check.ok
    assert check.detail.startswith("⚠ inconclusive")


def test_kubectls_stderr_chatter_is_not_mistaken_for_the_verdict():
    """kubectl exec says which container it defaulted to on stderr; the smoke speaks on stdout."""
    noise = 'Defaulted container "tomcat" out of: tomcat, prepare-data-dirs (init)\n'

    check = node_checks.check_cstore(lambda: (0, "✅ C-STORE smoke passed\n", noise))

    assert check.detail == "✅ C-STORE smoke passed"


def test_a_smoke_that_died_silently_on_stdout_reports_its_stderr():
    check = node_checks.check_cstore(lambda: (127, "", "bash: smoke-cstore.sh: No such file or directory\n"))

    assert not check.ok
    assert "No such file" in check.detail


@pytest.mark.parametrize("error", [selftest.subprocess.TimeoutExpired("bash", 600), FileNotFoundError("bash")])
def test_a_smoke_that_cannot_run_is_a_failed_check_not_a_crash(monkeypatch, error):
    def boom(*_args, **_kwargs):
        raise error

    monkeypatch.setattr(selftest.subprocess, "run", boom)

    check = node_checks.check_cstore(lambda: selftest.run_smoke("flip-trust", "trust-release", None))

    assert not check.ok
    assert check.detail == str(error)


# ── FL client ───────────────────────────────────────────────────────────────────────


def test_a_client_running_with_no_new_restarts_is_steady():
    check = node_checks.check_fl_client(
        FakeCluster(fl_states=[(True, 2), (True, 2)]), settle_seconds=0, sleep=lambda _: None
    )

    assert check.ok, check.detail


@pytest.mark.parametrize("states", [[(True, 0), (True, 1)], [(False, 0), (False, 0)], [(True, 0), (False, 1)]])
def test_a_crash_looping_or_stopped_client_is_not_steady(states):
    check = node_checks.check_fl_client(FakeCluster(fl_states=states), settle_seconds=0, sleep=lambda _: None)

    assert not check.ok
    assert check.detail.endswith("last log: connecting to fl-server Traceback: ConnectionRefusedError"), check.detail


def test_the_client_is_sampled_a_settle_period_apart():
    waited = []

    node_checks.check_fl_client(FakeCluster(), settle_seconds=45, sleep=waited.append)

    assert waited == [45]


# ── dcm2niix conversion ─────────────────────────────────────────────────────────────


WRAPPER = "dcm2niix-scan"
COMMAND = f"/xapi/projects/FLIPSELFTEST/commands/7/wrappers/{WRAPPER}"


class FakeXnat:
    """XNAT and Orthanc as XnatPod reaches them, answering each call from a route table."""

    def __init__(self, **overrides):
        self.routes = {
            ("GET", "/xapi/commands?name=dcm2niix"): (200, json.dumps([{"id": 7, "xnat": [{"name": WRAPPER}]}])),
            ("GET", "/data/projects?format=json"): (200, json.dumps({"ResultSet": {"Result": [{"ID": "a-uuid"}]}})),
            ("DELETE", "/data/projects/FLIPSELFTEST?removeFiles=true"): (200, ""),
            ("POST", "/data/projects"): (200, ""),
            ("GET", "/data/experiments/XNAT_E00042/scans?format=json"): (
                200,
                json.dumps({"ResultSet": {"Result": [{"ID": "1"}]}}),
            ),
            ("PUT", f"{COMMAND}/enabled"): (200, ""),
            ("POST", f"{COMMAND}/root/scan/launch"): (
                200,
                json.dumps({"status": "success", "workflow-id": "wf-1"}),
            ),
            ("GET", "/data/experiments/XNAT_E00042/scans/1/resources/NIFTI/files?format=json"): (
                200,
                json.dumps({"ResultSet": {"Result": [{"Name": "selftest_1.nii.gz"}, {"Name": "selftest_1.json"}]}}),
            ),
        }
        # Successive answers to the experiment and container listings; the last one repeats.
        self.experiment_answers = [[{"ID": "XNAT_E00042"}]]
        self.container_answers = [
            [],
            [{"workflow-id": "wf-1", "status": "Running"}],
            [{"workflow-id": "wf-1", "status": "Complete"}],
        ]
        self.series = ("series-a", 1)
        self.import_answer = (200, "")
        self.experiments_status = 200
        self.calls = []
        self.__dict__.update(overrides)

    def request(self, method, path, body=None, content_type=""):
        self.calls.append((method, path, body))
        if (method, path) == ("GET", "/xapi/projects/FLIPSELFTEST/containers"):
            return 200, json.dumps(self._next(self.container_answers))
        if (method, path) == ("GET", "/data/experiments?project=FLIPSELFTEST&format=json"):
            if self.experiments_status != 200:
                return self.experiments_status, "Internal Server Error"
            return 200, json.dumps({"ResultSet": {"Result": self._next(self.experiment_answers)}})
        if (method, path) not in self.routes:
            raise AssertionError(f"unexpected XNAT call: {method} {path}")
        return self.routes[(method, path)]

    @staticmethod
    def _next(answers):
        return answers.pop(0) if len(answers) > 1 else answers[0]

    def smallest_series(self, orthanc_creds):
        if isinstance(self.series, Exception):
            raise self.series
        return self.series

    def import_series(self, orthanc_creds, series_id, project):
        self.calls.append(("IMPORT", series_id, project))
        return self.import_answer


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def _convert(xnat, timeout=600, creds="flip:s3cret"):
    clock = Clock()
    return node_checks.check_conversion(xnat, creds, timeout, poll=10, sleep=clock.sleep, clock=clock)


def test_an_orthanc_with_no_convertible_series_skips_the_row_and_creates_nothing():
    """A PACS mirror of DX chest X-rays only: XNAT converts none of it, which is not this node's fault."""
    xnat = FakeXnat(series=None)

    check = _convert(xnat)

    assert check.status is node_checks.trust_checks.Status.SKIPPED, check
    assert "CR, CT, MR, PT" in check.detail
    assert not any(c[0] in ("POST", "DELETE", "IMPORT") for c in xnat.calls)


def test_an_orthanc_that_does_not_answer_fails_saying_so_not_that_modalities_are_missing():
    xnat = FakeXnat(series=node_checks.OrthancQueryError("curl: (22) The requested URL returned error: 401"))

    check = _convert(xnat)

    assert not check.ok
    assert "could not ask Orthanc" in check.detail
    assert "401" in check.detail
    assert not any(c[0] in ("POST", "DELETE", "IMPORT") for c in xnat.calls)


def test_a_session_listing_xnat_refuses_fails_with_its_status_not_as_an_empty_archive():
    xnat = FakeXnat(experiments_status=500)

    check = _convert(xnat)

    assert not check.ok
    assert "HTTP 500" in check.detail
    assert "archived no session" not in check.detail
    assert xnat.calls[-1][0] == "DELETE"


def test_a_series_converted_to_nifti_passes_and_the_project_is_deleted():
    xnat = FakeXnat()

    check = _convert(xnat)

    assert check.ok, check.detail
    assert "selftest_1.nii.gz" in check.detail
    deletes = [c for c in xnat.calls if c[0] == "DELETE"]
    assert len(deletes) == 1, "only the project this run created is deleted"
    assert xnat.calls[-1][0] == "DELETE"
    assert ("IMPORT", "series-a", "FLIPSELFTEST") in xnat.calls


def test_dcm2niix_is_launched_on_the_imported_scan():
    xnat = FakeXnat()

    _convert(xnat)

    launch = next(c for c in xnat.calls if c[1].endswith("/root/scan/launch"))
    assert json.loads(launch[2]) == {"scan": "/archive/experiments/XNAT_E00042/scans/1"}


@pytest.mark.parametrize(
    ("final", "expected"),
    [("Failed (Error)", "Failed (Error)"), ("Killed", "Killed")],
)
def test_a_container_that_ends_badly_fails_and_the_project_is_still_deleted(final, expected):
    xnat = FakeXnat(container_answers=[[{"workflow-id": "wf-1", "status": final}]])

    check = _convert(xnat)

    assert not check.ok
    assert expected in check.detail
    assert xnat.calls[-1][0] == "DELETE"


def test_a_conversion_that_never_finishes_times_out_naming_its_last_status():
    xnat = FakeXnat(container_answers=[[{"workflow-id": "wf-1", "status": "Created"}]])

    check = _convert(xnat, timeout=60)

    assert not check.ok
    assert "after 60s" in check.detail
    assert "Created" in check.detail
    assert "resourcequota" in check.detail
    assert xnat.calls[-1][0] == "DELETE"


def test_a_complete_container_without_a_nifti_file_fails():
    xnat = FakeXnat()
    xnat.routes[("GET", "/data/experiments/XNAT_E00042/scans/1/resources/NIFTI/files?format=json")] = (
        200,
        json.dumps({"ResultSet": {"Result": []}}),
    )

    check = _convert(xnat)

    assert not check.ok
    assert "no NIfTI" in check.detail


def test_another_projects_container_is_not_mistaken_for_ours():
    xnat = FakeXnat(
        container_answers=[
            [{"workflow-id": "wf-old", "status": "Complete"}, {"workflow-id": "wf-1", "status": "Running"}],
            [{"workflow-id": "wf-old", "status": "Complete"}, {"workflow-id": "wf-1", "status": "Failed"}],
        ]
    )

    check = _convert(xnat)

    assert not check.ok
    assert "Failed" in check.detail


def test_an_earlier_runs_container_is_not_read_while_ours_is_not_listed_yet():
    # XNAT keeps a deleted project's container rows, so the re-created project lists the last run's.
    xnat = FakeXnat(
        container_answers=[
            [{"workflow-id": "wf-old", "status": "Complete"}],
            [{"workflow-id": "wf-old", "status": "Complete"}, {"workflow-id": "wf-1", "status": "Failed"}],
        ]
    )

    check = _convert(xnat)

    assert not check.ok
    assert "Failed" in check.detail
    assert sum(1 for call in xnat.calls if call[1] == "/xapi/projects/FLIPSELFTEST/containers") == 2


@pytest.mark.parametrize(
    ("route", "answer", "says"),
    [
        (("GET", "/xapi/commands?name=dcm2niix"), (200, "[]"), "no dcm2niix command"),
        (("POST", "/data/projects"), (403, "forbidden"), "could not create"),
        (("PUT", f"{COMMAND}/enabled"), (500, "x"), "could not enable"),
        (
            ("POST", f"{COMMAND}/root/scan/launch"),
            (500, json.dumps({"status": "failure", "message": "no such wrapper"})),
            "refused the launch",
        ),
    ],
)
def test_each_step_that_fails_is_named(route, answer, says):
    xnat = FakeXnat()
    xnat.routes[route] = answer

    check = _convert(xnat)

    assert not check.ok
    assert says in check.detail


EXPERIMENTS = "/data/experiments?project=FLIPSELFTEST&format=json"


def test_the_archived_session_is_read_once_right_after_the_import_with_no_wait():
    xnat = FakeXnat()

    assert _convert(xnat).ok
    order = [c[1] for c in xnat.calls]
    assert order.count(EXPERIMENTS) == 1
    assert order.index("series-a") < order.index(EXPERIMENTS)
    assert not any("prearchive" in str(c[1]) for c in xnat.calls)


def test_an_import_that_archives_nothing_fails_naming_the_project():
    xnat = FakeXnat(experiment_answers=[[]])

    check = _convert(xnat)

    assert not check.ok
    assert "archived no session into FLIPSELFTEST" in check.detail
    assert [c[1] for c in xnat.calls].count(EXPERIMENTS) == 1
    assert xnat.calls[-1][0] == "DELETE"


@pytest.mark.parametrize("row", [{"label": "no-id"}, "XNAT_E00042", None])
def test_a_session_row_without_an_id_fails_the_check_instead_of_raising(row):
    xnat = FakeXnat(experiment_answers=[[row]])

    check = _convert(xnat)

    assert not check.ok
    assert "listed a session in FLIPSELFTEST with no ID" in check.detail
    assert xnat.calls[-1][0] == "DELETE"


def test_a_scan_row_without_an_id_fails_the_check_instead_of_raising():
    xnat = FakeXnat()
    xnat.routes[("GET", "/data/experiments/XNAT_E00042/scans?format=json")] = (
        200,
        json.dumps({"ResultSet": {"Result": [{"type": "CT"}]}}),
    )

    check = _convert(xnat)

    assert not check.ok
    assert "listed a scan of session XNAT_E00042 with no ID" in check.detail
    assert xnat.calls[-1][0] == "DELETE"


def test_a_failed_import_fails_and_the_project_is_still_deleted():
    xnat = FakeXnat(import_answer=(0, "could not fetch the series from Orthanc"))

    check = _convert(xnat)

    assert not check.ok
    assert "did not import" in check.detail
    assert xnat.calls[-1][0] == "DELETE"


def test_a_project_that_cannot_be_deleted_is_reported_without_changing_the_verdict():
    xnat = FakeXnat()
    answers = iter([(500, "boom")])
    real = xnat.request

    def request(method, path, body=None, content_type=""):
        if method == "DELETE":
            xnat.calls.append((method, path, body))
            return next(answers)
        return real(method, path, body, content_type)

    xnat.request = request

    check = _convert(xnat)

    assert check.ok
    assert "could not delete the FLIPSELFTEST project" in check.detail


def _listing(*projects):
    return 200, json.dumps({"ResultSet": {"Result": list(projects)}})


def test_a_project_left_by_an_interrupted_run_is_cleared_first():
    xnat = FakeXnat()
    xnat.routes[("GET", "/data/projects?format=json")] = _listing({"ID": "FLIPSELFTEST", "name": "FLIP self-test"})

    assert _convert(xnat).ok
    methods = [c[0] for c in xnat.calls]
    assert methods.index("DELETE") < methods.index("POST"), "the stale project goes before the new one is made"
    assert methods.count("DELETE") == 2


def test_a_left_project_xnat_will_not_delete_fails_before_anything_is_imported():
    xnat = FakeXnat()
    xnat.routes[("GET", "/data/projects?format=json")] = _listing({"ID": "FLIPSELFTEST", "name": "FLIP self-test"})
    xnat.routes[("DELETE", "/data/projects/FLIPSELFTEST?removeFiles=true")] = (500, "x")

    check = _convert(xnat)

    assert not check.ok
    assert "could not clear" in check.detail
    assert not [c for c in xnat.calls if c[0] in ("POST", "IMPORT")]


def test_a_project_of_the_same_id_the_check_did_not_create_is_left_alone():
    xnat = FakeXnat()
    xnat.routes[("GET", "/data/projects?format=json")] = _listing({"ID": "FLIPSELFTEST", "name": "Real study"})

    check = _convert(xnat)

    assert not check.ok
    assert "did not create" in check.detail
    assert "Real study" in check.detail
    assert not [c for c in xnat.calls if c[0] in ("POST", "DELETE")]


def test_an_unreadable_project_listing_creates_and_deletes_nothing():
    xnat = FakeXnat()
    xnat.routes[("GET", "/data/projects?format=json")] = (401, "login page")

    check = _convert(xnat)

    assert not check.ok
    assert "could not list" in check.detail
    assert not [c for c in xnat.calls if c[0] in ("POST", "DELETE")]


def test_no_orthanc_credential_fails_before_anything_is_created():
    xnat = FakeXnat()
    assert not _convert(xnat, creds=None).ok
    assert not [c for c in xnat.calls if c[0] in ("POST", "DELETE")]


# The shell XnatPod hands the pod, run for real against a stub curl: the scripts parse, and no
# credential appears on a command line. The password holds a quote, a backslash and a newline,
# the characters that would end a quoted curl config line early.
PASSWORD = 'n0t"a\\real\npassword'
STUB_CURL = """#!/bin/sh
printf '%s\\n' "$*" >> "$CURL_LOG.args"
cat >> "$CURL_LOG.config"
case "$*" in
  *tools/find*) printf '%s' "$FIND_ANSWER" ;;
  *-o*) for a; do [ "$prev" = "-o" ] && printf 'zip' > "$a"; prev="$a"; done ;;
  *) printf '%s\\n%s' "$BODY" "$CODE" ;;
esac
"""


class ShellCluster:
    """Runs XnatPod's scripts in a local sh, with the pod's environment and a stub curl."""

    def __init__(self, tmp_path, body='{"ok": true}', code="200", find_answer="[]"):
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        curl = bin_dir / "curl"
        curl.write_text(STUB_CURL)
        curl.chmod(0o755)
        self.log = tmp_path / "curl"
        self.env = {
            "PATH": f"{bin_dir}:/usr/bin:/bin",
            "XNAT_SERVICE_USER": "svc",
            "XNAT_SERVICE_PASSWORD": PASSWORD,
            "CURL_LOG": str(self.log),
            "BODY": body,
            "CODE": code,
            "FIND_ANSWER": find_answer,
        }

    def exec(self, pod, script, stdin=None):
        result = subprocess.run(["/bin/sh", "-c", script], input=stdin, capture_output=True, text=True, env=self.env)
        return result.returncode == 0, (result.stdout if result.returncode == 0 else result.stderr).strip()

    def args(self):
        return Path(f"{self.log}.args").read_text()

    def config(self):
        return Path(f"{self.log}.config").read_text()

    def credential(self):
        """The one config line curl was handed, decoded back to the credential it carries."""
        (line,) = self.config().splitlines()
        prefix, suffix = 'header = "Authorization: Basic ', '"'
        assert line.startswith(prefix), line
        assert line.endswith(suffix), line
        return base64.b64decode(line[len(prefix) : -len(suffix)]).decode()


def test_an_xnat_call_reads_status_and_body_and_keeps_the_credential_off_the_command_line(tmp_path):
    cluster = ShellCluster(tmp_path, body='{"a": 1}', code="201")

    status, body = node_checks.XnatPod(cluster, "xnat-web-0").request(
        "POST", "/data/projects", "<x/>", "application/xml"
    )

    assert (status, body) == (201, '{"a": 1}')
    assert "password" not in cluster.args()
    assert cluster.credential() == f"svc:{PASSWORD}"
    assert "http://127.0.0.1:8080/data/projects" in cluster.args()


def test_the_smallest_series_is_chosen_and_orthancs_credential_goes_on_stdin(tmp_path):
    found = [{"ID": "big", "Instances": ["1", "2", "3"]}, {"ID": "small", "Instances": ["1"]}, {"ID": "empty"}]
    cluster = ShellCluster(tmp_path, find_answer=json.dumps(found))

    series = node_checks.XnatPod(cluster, "xnat-web-0").smallest_series("flip:s3cret")

    assert series == ("small", 1)
    assert "s3cret" not in cluster.args()
    assert cluster.credential() == "flip:s3cret"


def test_the_series_is_chosen_among_the_modalities_xnat_can_convert(tmp_path):
    """A DX chest X-ray archives, but XNAT's Container Service cannot resolve its scan, so it is never offered."""
    cluster = ShellCluster(tmp_path, find_answer="[]")

    assert node_checks.XnatPod(cluster, "xnat-web-0").smallest_series("flip:s3cret") is None

    args = cluster.args()
    query, _ = json.JSONDecoder().raw_decode(args, args.index('{"Level"'))
    assert query["Query"]["Modality"].split("\\") == ["CR", "CT", "MR", "PT"]
    assert query["Limit"] == node_checks.SERIES_SAMPLE


def test_an_orthanc_query_that_fails_raises_instead_of_reading_as_no_series(tmp_path):
    cluster = ShellCluster(tmp_path)
    cluster.env["PATH"] = "/nonexistent"

    with pytest.raises(node_checks.OrthancQueryError):
        node_checks.XnatPod(cluster, "xnat-web-0").smallest_series("flip:s3cret")


def test_the_import_posts_the_series_zip_into_the_project(tmp_path):
    cluster = ShellCluster(tmp_path, body="/data/archive/projects/FLIPSELFTEST", code="200")

    status, _ = node_checks.XnatPod(cluster, "xnat-web-0").import_series("flip:s3cret", "series-a", "FLIPSELFTEST")

    assert status == 200
    args = cluster.args()
    assert "http://orthanc:8042/series/series-a/archive" in args
    assert "import-handler=DICOM-zip&PROJECT_ID=FLIPSELFTEST" in args
    assert "inbody=true" in args
    assert "action=commit&AA=true" in args
    assert "s3cret" not in args
    assert "password" not in args


def test_no_answer_from_xnat_is_status_zero(tmp_path):
    cluster = ShellCluster(tmp_path)
    cluster.env["PATH"] = "/nonexistent"

    status, _ = node_checks.XnatPod(cluster, "xnat-web-0").request("GET", "/xapi/commands")

    assert status == 0


# ── checks that need sample data (FLIP#1687) ────────────────────────────────────────


def _values(**seed):
    return {"flBackend": "nvflare", "trustData": {"seed": {"enabled": True, "omop": True, "orthanc": True, **seed}}}


def _no_smoke():
    raise AssertionError("the C-STORE smoke ran")


def _checks(values, smoke=_no_smoke, **cluster):
    return {c.name: c for c in selftest.run_checks(FakeCluster(**cluster), values, smoke, 0, 0)}


@pytest.mark.parametrize(
    ("health", "status", "says"),
    [
        ('{"status":"ok","hub_version":"v0.16.0","hub_key_match":true}', "pass", "it runs v0.16.0"),
        ('{"status":"ok","hub_key_match":false}', "fail", "key differs"),
        ('{"status":"ok","hub_key_match":null}', "fail", "no accepted heartbeat on record"),
        ('{"status":"ok"}', "fail", "a wrong TRUST_API_KEY looks like this"),
        (None, "error", "did not answer its own /health"),
    ],
    ids=["matching key", "different key", "refused or failed", "older trust-api", "trust-api down"],
)
def test_the_hub_heartbeat_is_read_from_trust_apis_health(health, status, says):
    """trust-api forgets the hub's answer when a heartbeat is refused, so "nothing on record" is a failure."""
    cluster = FakeCluster(health=health)
    check = selftest.trust_checks.run(
        "hub heartbeat", lambda: selftest.node_checks.check_hub_heartbeat(cluster, wait_seconds=0)
    )
    assert check.status.value == status, check
    assert says in check.detail


def test_the_heartbeat_waits_for_a_stack_that_has_only_just_come_up():
    cluster, naps = FakeCluster(health='{"status":"ok","hub_key_match":null}'), []

    def nap(seconds):
        naps.append(seconds)
        if len(naps) == 2:
            cluster.health = '{"status":"ok","hub_key_match":true}'

    check = selftest.node_checks.check_hub_heartbeat(cluster, wait_seconds=90, sleep=nap)
    assert check.status.value == "pass"
    assert naps == [10, 10]


def test_an_orthanc_that_could_not_be_asked_is_a_failure_never_a_skip():
    """Only Orthanc saying it is empty skips the rows that need a study (FLIP#2090 review)."""
    unreadable = _checks(_values(orthanc=False), orthanc_statistics=None)
    assert unreadable["orthanc seeded"].status.value == "fail"
    assert unreadable["xnat c-store"].status.value != "skipped"
    empty = _checks(_values(orthanc=False), orthanc_statistics='{"CountStudies": 0}')
    assert empty["orthanc seeded"].status.value == "skipped"
    assert empty["xnat c-store"].status.value == "skipped"


def test_the_orthanc_credential_never_reaches_a_command_line():
    cluster = FakeCluster()
    node_checks.check_orthanc_seeded(cluster)
    asked = [(script, stdin) for _, script, stdin in cluster.exec_log if "/statistics" in script]
    assert asked
    for script, stdin in asked:
        assert stdin
        assert stdin not in script
        assert " -u " not in script
        assert "curl -fsS -K -" in script


def test_a_kubectl_that_cannot_run_could_not_run(monkeypatch):
    def missing(*args, **kwargs):
        raise FileNotFoundError("kubectl")

    monkeypatch.setattr(selftest.subprocess, "run", missing)
    cluster = selftest.KubectlCluster("ns", "rel", None)
    check = selftest.trust_checks.run("trust-api health", lambda: node_checks.check_health(cluster, "trust-api"))
    assert check.status.value == "error"
    assert "`kubectl` did not run" in check.detail


def test_the_heartbeat_is_checked_only_when_asked_for():
    skipped = _checks(_values(), smoke=lambda: (0, "ok", ""))["hub heartbeat"]
    assert skipped.status.value == "skipped"
    assert "--hub" in skipped.detail
    cluster = FakeCluster(health='{"status":"ok","hub_key_match":true}')
    asked = {c.name: c for c in selftest.run_checks(cluster, _values(), lambda: (0, "ok", ""), 0, 0, hub=True)}
    assert asked["hub heartbeat"].status.value == "pass"
    assert asked["declared endpoints reachable"].status.value == "pass"


# ── clock (FLIP#2466) ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("hub_clock", "status", "says"),
    [
        (_clock(1001.2), "pass", "+0.2 s (±1.1 s) from the hub's clock"),
        (_clock(1004.8), "pass", "+3.8 s (±1.1 s) from the hub's clock"),
        (_clock(1005.5), "warn", "+4.5 s (±1.1 s) from the hub's clock: it may be more than the 5 s ahead"),
        (_clock(1007.5), "fail", "5.4 to 7.6 s ahead of the hub's"),
        (_clock(1047.0), "fail", "44.9 to 47.1 s ahead of the hub's. A Flower hub refuses a trust more than 5 s ahead"),
        (_clock(951.0), "pass", "-50.0 s (±1.1 s) from the hub's clock"),
        (_clock(941.1), "pass", "-59.9 s (±1.1 s) from the hub's clock"),
        (_clock(940.9), "warn", "-60.1 s (±1.1 s) from the hub's clock: behind by more than 60 s"),
        (_clock(911.0), "warn", "A Flower hub refuses a trust more than 305 s behind"),
        (_clock(691.0), "fail", "308.9 to 311.1 s behind the hub's. A Flower hub refuses a trust more than 305 s"),
        (_clock(1047.2, age="46"), "pass", "+0.2 s (±1.1 s) from the hub's clock"),
        (_clock(1001.2, date="Thu Jan  1 00:16:40 1970"), "pass", "+0.2 s (±1.1 s) from the hub's clock"),
    ],
    ids=[
        "in step",
        "under the limit",
        "too close to tell",
        "over the limit",
        "the incident",
        "behind",
        "just under the warning",
        "just over the warning",
        "far behind",
        "past Flower's limit behind",
        "a cached answer",
        "an asctime Date, which is GMT",
    ],
)
def test_the_nodes_clock_is_compared_with_the_hubs(hub_clock, status, says):
    """A Flower hub refuses a trust more than 5 s ahead of it or 305 s behind, and says nothing to it (FLIP#2466)."""
    check = selftest.node_checks.check_clock(FakeCluster(hub_clock=hub_clock))
    assert check.status.value == status, check
    assert says in check.detail
    # A warning never fails the run, and a clock that is off says how to put it right.
    assert check.ok == (status != "fail")
    assert any("timedatectl" in hint for hint in check.hints) == (status != "pass")


def test_the_clock_is_read_in_trust_api_against_the_hubs_health():
    cluster = FakeCluster()
    selftest.node_checks.check_clock(cluster)
    assert [(pod, stdin) for pod, script, stdin in cluster.exec_log if node_checks.CLOCK in script] == [
        ("trust-api-0", "https://hub.example/api/health")
    ]


@pytest.mark.parametrize(
    ("overrides", "says"),
    [
        ({"hub_clock": None}, "at https://hub.example/api/health: urllib.error.URLError: <urlopen error timed out>"),
        ({"hub_clock": _clock(1000.7, date=None)}, "at https://hub.example/api/health"),
        ({"hub_clock": _clock(1000.7, date="yesterday")}, "yesterday"),
        ({"hub_clock": ""}, "no answer"),
        ({"hub_url": None}, "could not read the hub's URL in trust-api-0: Error from server (Forbidden)"),
        ({"hub_url": ""}, "could not read the hub's URL in trust-api-0: CENTRAL_HUB_API_URL is unset"),
    ],
    ids=[
        "the hub does not answer",
        "no Date header",
        "a Date that is not one",
        "nothing printed",
        "exec refused",
        "no hub URL",
    ],
)
def test_a_hub_clock_that_cannot_be_read_could_not_run(overrides, says):
    """Nothing was learned about the node's clock, which is neither a pass nor a failure."""
    cluster = FakeCluster(**overrides)
    check = selftest.trust_checks.run("clock matches hub", lambda: selftest.node_checks.check_clock(cluster))
    assert check.status.value == "error", check
    assert says in check.detail
    assert "command terminated" not in check.detail


def test_the_clock_is_compared_only_on_a_release_joined_to_a_hub():
    assert _checks(_values(), smoke=lambda: (0, "ok", ""))["clock matches hub"].status.value == "skipped"
    cluster = FakeCluster(hub_clock=_clock(1047.0), health='{"status":"ok","hub_key_match":true}')
    checks = selftest.run_checks(cluster, _values(), lambda: (0, "ok", ""), 0, 0, hub=True)
    assert {c.name: c.status.value for c in checks}["clock matches hub"] == "fail"
    assert selftest.trust_checks.exit_code(checks) == 1
    assert any("trust-api container's" in line for line in selftest.node_checks.not_covered(checks))


@pytest.fixture
def local_hub():
    """A stand-in hub on 127.0.0.1 whose clock is `hub.skew` seconds off this machine's; yields its base URL."""
    import http.server
    import threading
    from email.utils import formatdate

    class Hub(http.server.BaseHTTPRequestHandler):
        skew = 0

        def date_time_string(self, timestamp=None):  # what send_response puts in the Date header
            return formatdate(time.time() + Hub.skew, usegmt=True)

        def do_GET(self):
            body = {"/api/health": b'{"status":"ok"}', "/api/portal": b"<html>sign in</html>"}.get(self.path, b"")
            self.send_response(200 if body else 503)
            self.send_header("Age", "0")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Hub)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield Hub, f"http://127.0.0.1:{server.server_port}/api"
    finally:
        server.shutdown()
        server.server_close()


_LOCAL = {**os.environ, "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"}


def test_the_clock_script_reads_only_the_hubs_own_health(local_hub):
    """The script itself: a 2xx /health from flip-api is read; an error, or a 2xx page that is not it, is not."""
    _, base = local_hub

    def ask(path):
        script = [sys.executable, "-c", selftest.node_checks.CLOCK]
        return subprocess.run(script, input=f"{base}{path}\n", capture_output=True, text=True, env=_LOCAL)

    answered, refused, portal = ask("/health"), ask("/down"), ask("/portal")
    read = json.loads(answered.stdout)
    assert read["before"] <= read["after"]
    assert read["age"] == "0"
    assert refused.returncode != 0
    assert "HTTP Error 503" in refused.stderr
    assert portal.returncode != 0
    assert "not the health answer of the hub" in portal.stderr


class _ShellNode:
    """trust-api as a shell on this machine: check_clock's own commands run as a container would run them."""

    def __init__(self, hub_url):
        self.env = {**_LOCAL, "CENTRAL_HUB_API_URL": hub_url}

    def pod(self, name):
        return name

    def exec(self, pod, script, stdin=None):
        done = subprocess.run(["sh", "-c", script], input=stdin, capture_output=True, text=True, env=self.env)
        return done.returncode == 0, (done.stdout if done.returncode == 0 else done.stderr).strip()


@pytest.mark.parametrize(
    ("skew", "status", "says"),
    [(0, "pass", "from the hub's clock"), (-46, "fail", "s ahead of the hub's"), (400, "fail", "s behind the hub's")],
    ids=["in step", "node 46 s ahead", "node 400 s behind"],
)
def test_the_clock_row_end_to_end(local_hub, skew, status, says):
    """check_clock's real commands, quoting and all, against a hub whose clock is `skew` seconds off."""
    hub, base = local_hub
    hub.skew = skew
    check = selftest.node_checks.check_clock(_ShellNode(base))
    assert check.status.value == status, check
    assert says in check.detail


# ── egress (FLIP#2077) ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize("backend", ["nvflare", "flower"])
def test_declared_endpoints_are_asked_from_the_containers_that_use_them(backend):
    cluster = FakeCluster()
    check = selftest.node_checks.check_declared_reachable(cluster, backend, fl_enabled=True)
    assert check.status.value == "pass", check
    assert "hub API https://hub.example/api/health" in check.detail
    assert "FL server fl.hub.example:8002" in check.detail
    probes = [(pod, json.loads(stdin)) for pod, script, stdin in cluster.exec_log if "urllib.error" in script]
    assert probes == [
        ("trust-api-0", {"targets": ["https://hub.example/api/health"], "proxied": False}),
        # The Flower client dials through the container's proxy; the NVFLARE client ignores it.
        ("fl-client-0", {"targets": ["fl.hub.example:8002"], "proxied": backend == "flower"}),
    ]


def test_a_declared_endpoint_that_does_not_answer_is_a_failure_naming_it():
    cluster = FakeCluster(unreachable={"fl.hub.example:8002"})
    check = selftest.node_checks.check_declared_reachable(cluster, "nvflare", fl_enabled=True)
    assert check.status.value == "fail"
    assert check.detail == "FL server fl.hub.example:8002: TimeoutError: timed out"


def test_a_trust_api_with_no_hub_url_is_a_failure_before_anything_is_dialled():
    cluster = FakeCluster(hub_url="")
    check = selftest.node_checks.check_declared_reachable(cluster, "nvflare", fl_enabled=True)
    assert check.status.value == "fail"
    assert "no CENTRAL_HUB_API_URL" in check.detail
    assert not [1 for _, script, _ in cluster.exec_log if "urllib.error" in script]


def test_a_development_hub_over_plain_http_is_asked_like_any_other():
    cluster = FakeCluster(hub_url="http://flip-api:8000/api")
    check = selftest.node_checks.check_declared_reachable(cluster, "nvflare", fl_enabled=True)
    assert check.status.value == "pass", check


@pytest.mark.parametrize(
    "answer",
    ["answered HTTP 403", "answered with a certificate this container does not trust"],
    ids=["an error page", "a certificate put in the way"],
)
def test_a_hub_that_answers_but_is_not_the_hub_is_a_failure(answer):
    """A refused request, or a firewall's own certificate, is an answer and not the hub (FLIP#2094 review)."""
    cluster = FakeCluster(answers={"https://hub.example/api/health": answer})
    check = selftest.node_checks.check_declared_reachable(cluster, "nvflare", fl_enabled=True)
    assert check.status.value == "fail"
    assert check.detail == f"hub API https://hub.example/api/health: {answer}"


def test_the_fl_servers_certificate_is_the_clients_to_judge_not_the_probes():
    """It is signed by the FL network's own CA, which the probe does not hold: any reply is the server."""
    untrusted = "answered with a certificate this container does not trust"
    cluster = FakeCluster(answers={"fl.hub.example:8002": untrusted})
    assert selftest.node_checks.check_declared_reachable(cluster, "nvflare", fl_enabled=True).status.value == "pass"


def test_an_fl_client_that_should_be_there_and_is_not_fails_both_rows():
    """It runs the researcher's code: a pass that never asked from it would say nothing about it."""
    cluster = FakeCluster()
    del cluster.pods["fl-client"]
    declared = selftest.node_checks.check_declared_reachable(cluster, "nvflare", fl_enabled=True)
    sampled = selftest.node_checks.check_undeclared_blocked(cluster, fl_enabled=True)
    assert declared.status.value == "fail"
    assert "no running fl-client" in declared.detail
    assert sampled.status.value == "fail"
    assert selftest.node_checks.check_undeclared_blocked(cluster, fl_enabled=False).status.value == "pass"


def test_a_node_whose_network_blocks_the_sample_passes_and_says_it_is_a_sample():
    check = selftest.node_checks.check_undeclared_blocked(FakeCluster(), fl_enabled=True)
    assert check.status.value == "pass", check
    assert "a sample, not a proof" in check.detail
    assert "example.com from trust-api-0: TimeoutError: timed out" in check.detail, "each attempt's reason is kept"


@pytest.mark.parametrize(
    "answer",
    ["answered HTTP 403", "answered with a certificate this container does not trust"],
    ids=["a block page", "a TLS-inspecting proxy"],
)
def test_a_middlebox_answering_for_an_undeclared_host_is_the_network_saying_no(answer):
    """Both sample hosts serve a 2xx under a public certificate: anything else came from in between (FLIP#2094)."""
    cluster = FakeCluster(unreachable={"https://www.wikipedia.org/"}, answers={"https://example.com/": answer})
    check = selftest.node_checks.check_undeclared_blocked(cluster, fl_enabled=False)
    assert check.status.value == "pass", check
    assert f"example.com from trust-api-0: {answer} (a middlebox answered)" in check.detail


# The probe itself, run for real against sockets on this machine: the fakes above answer in its place.


def _probe(targets, proxied=False, env=None):
    out = subprocess.run(
        [sys.executable, "-c", selftest.node_checks.PROBE],
        input=json.dumps({"targets": targets, "proxied": proxied}),
        capture_output=True,
        text=True,
        env=env,
    )
    return json.loads(out.stdout)


def _serve(reply):
    """A one-connection server on a free local port that sends `reply` (None: just close) and its address."""
    import socket
    import threading

    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)

    def answer():
        connection, _ = server.accept()
        connection.recv(4096)
        if reply:
            connection.sendall(reply)
        connection.close()
        server.close()

    threading.Thread(target=answer, daemon=True).start()
    return f"127.0.0.1:{server.getsockname()[1]}"


def test_the_probe_tells_an_answer_from_silence():
    ok = _serve(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n")
    refused = _serve(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
    hung_up, not_tls = _serve(None), _serve(b"this is not a TLS server hello\r\n")
    closed = "127.0.0.1:1"  # nothing listens on port 1
    answers = _probe([f"http://{ok}/", f"http://{refused}/", hung_up, not_tls, closed, "https://no-such-host.invalid/"])
    assert answers[f"http://{ok}/"] == "reached"
    assert answers[f"http://{refused}/"] == "answered HTTP 403"
    assert answers[hung_up].startswith("closed during the TLS hello")
    assert answers[not_tls].startswith("answered, refusing the TLS hello")
    assert "refused" in answers[closed].lower()
    assert "gaierror" in answers["https://no-such-host.invalid/"]
    judged = {target: selftest.node_checks.answered(answer) for target, answer in answers.items()}
    assert list(judged.values()) == [True, True, False, True, False, False]


def test_a_proxied_tls_hello_goes_through_the_containers_proxy():
    """The Flower client's own traffic takes HTTPS_PROXY, so its probe does too; a refused CONNECT says so."""
    import os
    import socket
    import threading

    proxy = socket.socket()
    proxy.bind(("127.0.0.1", 0))
    proxy.listen(1)
    asked = []

    def refuse():
        connection, _ = proxy.accept()
        asked.append(connection.recv(4096).split(b"\r\n", 1)[0].decode())
        connection.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
        connection.close()

    threading.Thread(target=refuse, daemon=True).start()
    env = {**os.environ, "HTTPS_PROXY": f"http://127.0.0.1:{proxy.getsockname()[1]}", "NO_PROXY": ""}
    env.pop("no_proxy", None)
    target = "fl.hub.example:9092"

    answer = _probe([target], proxied=True, env=env)[target]

    assert asked == [f"CONNECT {target} HTTP/1.1"]
    assert "Tunnel connection failed: 403" in answer
    assert not selftest.node_checks.answered(answer)
    proxy.close()


def test_an_open_network_is_a_warning_that_names_what_answered_and_never_fails_the_run():
    cluster = FakeCluster(unreachable={"https://www.wikipedia.org/"})
    check = selftest.node_checks.check_undeclared_blocked(cluster, fl_enabled=True)
    assert check.status.value == "warn"
    assert check.ok
    assert "example.com from trust-api-0, example.com from fl-client-0" in check.detail
    assert "wikipedia" not in check.detail


def test_an_fl_client_that_reaches_only_the_apis_is_isolated():
    cluster = FakeCluster()
    check = selftest.node_checks.check_fl_client_isolated(cluster)
    assert check.status.value == "pass", check
    assert "none of omop-db:5432, orthanc:4242, orthanc:8042, xnat-web:8080, xnat-web:8104" in check.detail
    pod, _, stdin = next(entry for entry in cluster.exec_log if "urllib.error" in entry[1])
    assert pod == "fl-client-0", "asked from the FL client's own container"
    assert "tcp://ip-orthanc-0:4242" in json.loads(stdin)["targets"], "by address, not by a name it may not resolve"


def test_an_fl_client_that_reaches_the_pacs_fails_and_names_the_port():
    cluster = FakeCluster(fl_client_reaches={"imaging-api:8000", "orthanc:4242", "xnat-web:8104"})
    check = selftest.node_checks.check_fl_client_isolated(cluster)
    assert check.status.value == "fail"
    assert "fl-client-0 connected to orthanc:4242, xnat-web:8104." in check.detail
    assert any("NetworkPolicy" in hint for hint in check.hints)


def test_an_fl_client_that_reaches_nothing_has_shown_nothing():
    """The control: a probe that cannot even reach imaging-api must not read as isolation."""
    check = selftest.node_checks.check_fl_client_isolated(FakeCluster(fl_client_reaches=set()))
    assert check.status.value == "fail"
    assert "could not connect to imaging-api" in check.detail


def test_isolation_with_nothing_to_ask_could_not_run_and_a_release_without_fl_has_no_such_row():
    cluster = FakeCluster()
    cluster.addresses = lambda pod: []
    check = selftest.trust_checks.run(
        "fl client isolated", lambda: selftest.node_checks.check_fl_client_isolated(cluster)
    )
    assert check.status.value == "error"
    values = {**_values(), "flClient": {"enabled": False}}
    assert "fl client isolated" not in _checks(values, smoke=lambda: (0, "ok", ""))
    assert _checks(_values(), smoke=lambda: (0, "ok", ""))["fl client isolated"].refs == ("FLIP-SR-102",)


def test_the_probe_tells_an_open_port_from_a_closed_one():
    import socket

    listening = socket.socket()
    listening.bind(("127.0.0.1", 0))
    listening.listen(1)
    shut = socket.socket()
    shut.bind(("127.0.0.1", 0))  # bound and never listening: no connection is accepted
    targets = [f"tcp://127.0.0.1:{s.getsockname()[1]}" for s in (listening, shut)]
    answers = _probe(targets)
    listening.close()
    shut.close()
    assert answers[targets[0]] == "reached"
    assert answers[targets[1]] != "reached", "refused or timed out, as the platform has it"


def test_a_report_closes_with_what_its_rows_do_not_show():
    checks = [
        selftest.passed("undeclared destinations blocked"),
        selftest.node_checks.skipped("declared endpoints reachable", "no hub"),
        selftest.failed("fl client isolated"),
    ]
    lines = selftest.node_checks.not_covered(checks, {"services ready": ("never ran",), "fl client isolated": ("x",)})
    assert len(lines) == 2, "a row that was skipped states no limit, and a platform's line replaces the shared one"
    assert lines[0].startswith("Outbound access was sampled, not proven: example.com and www.wikipedia.org")
    assert lines[1] == "x"
    drifted = selftest.node_checks.not_covered(
        [selftest.passed("no configuration drift")], {"no configuration drift": selftest.DRIFT_LIMITS}
    )
    assert drifted[0].startswith("Drift was compared for the objects of the Helm release")
    assert drifted[-1] == selftest.node_checks.DRIFT_BELOW_THE_NODE


def test_the_egress_and_drift_rows_cite_satre_whatever_they_report():
    """An early failure, an error or a skip is still the row that tests its SATRE requirements."""
    cluster = FakeCluster(hub_url="", health='{"status":"ok","hub_key_match":true}')
    cluster.pods.pop("fl-client")
    checks = {c.name: c for c in selftest.run_checks(cluster, _values(), lambda: (0, "ok", ""), 0, 0, hub=True)}
    for name in ("declared endpoints reachable", "undeclared destinations blocked"):
        assert checks[name].status.value in ("fail", "error"), checks[name]
        assert checks[name].refs == ("SATRE 5.5.01", "SATRE 2.2.11"), checks[name]
    assert checks["no configuration drift"].refs == ("SATRE 5.5.01", "SATRE 2.4.03", "SATRE 2.4.04")
    skipped = _checks(_values(), smoke=lambda: (0, "ok", ""))["declared endpoints reachable"]
    assert skipped.status.value == "skipped"
    assert skipped.refs == ("SATRE 5.5.01", "SATRE 2.2.11")


def test_a_probe_that_cannot_run_could_not_run():
    cluster = FakeCluster()
    cluster.exec = lambda pod, script, stdin=None: (False, "sh: python3: not found")
    check = selftest.trust_checks.run(
        "undeclared destinations blocked", lambda: selftest.node_checks.check_undeclared_blocked(cluster, True)
    )
    assert check.status.value == "error"
    assert "python3: not found" in check.detail


def test_a_hubless_run_skips_the_declared_endpoints_and_still_samples_the_network():
    checks = _checks(_values(), smoke=lambda: (0, "ok", ""))
    assert checks["declared endpoints reachable"].status.value == "skipped"
    assert checks["undeclared destinations blocked"].status.value == "pass"


# ── drift (FLIP#2078) ───────────────────────────────────────────────────────────────

_LIVE, _MERGED = "/tmp/LIVE-1/", "/tmp/MERGED-2/"
_API = "apps.v1.Deployment.flip-trust.trust-release-flip-trust-trust-api"
_SECRET = "v1.Secret.flip-trust.trust-release-flip-trust-secrets"  # pragma: allowlist secret
_POLICY = "networking.k8s.io.v1.NetworkPolicy.flip-trust.trust-release-flip-trust-egress"
KUBECTL_DIFF = f"""diff -u -N {_LIVE}{_API} {_MERGED}{_API}
--- {_LIVE}{_API}
+++ {_MERGED}{_API}
-        image: ghcr.io/londonaicentre/trust-api:patched
+        image: ghcr.io/londonaicentre/trust-api:v0.16.0
diff -u -N {_LIVE}{_SECRET} {_MERGED}{_SECRET}
-  aes-key: hunter2
+  aes-key: ***
diff -u -N {_LIVE}{_POLICY} {_MERGED}{_POLICY}
"""


def test_a_release_that_matches_its_manifest_has_no_drift():
    check = selftest.check_drift(FakeCluster())
    assert check.status.value == "pass", check


def test_a_field_added_by_hand_is_drift_even_though_applying_the_manifest_would_keep_it():
    """`kubectl set env` adds a variable; kubectl diff shows nothing, the API server's record of who wrote it does."""
    patched = _owned("Deployment", "trust-api", helm=[_ENV % "ENV"], **{"kubectl-set": [_ENV % "CHANGED_BY_HAND"]})
    check = selftest.check_drift(FakeCluster(objects=[patched]))
    assert check.status.value == "fail"
    assert check.detail == (
        "Deployment trust-api: spec.template.spec.containers[trust-api].env[CHANGED_BY_HAND].value "
        "set by kubectl-set on 2026-11-25T14:00:00Z, not by Helm"
    )


def test_a_field_set_by_hand_that_helm_also_sets_is_not_an_addition():
    """patch-kit-secrets writes keys the chart templates too; were the values to differ, kubectl diff says so."""
    key = "f:data/f:trust-api-key"
    shared = _owned("Secret", "trust-secrets", helm=[key], **{"kubectl-patch": [key]})
    assert selftest.check_drift(FakeCluster(objects=[shared])).status.value == "pass"


def test_a_real_kubectl_set_env_is_read_as_one_change():
    """The shape the API server returns: the list item's own marker, then the two fields set under it."""
    item = 'f:spec/f:template/f:spec/f:containers/k:{"name":"trust-api"}/f:env/k:{"name":"CHANGED_BY_HAND"}'
    patched = _owned(
        "Deployment",
        "trust-api",
        helm=[_ENV % "ENV"],
        **{"kubectl-set": [f"{item}/.", f"{item}/f:name", f"{item}/f:value"]},
    )
    detail = selftest.check_drift(FakeCluster(objects=[patched])).detail
    assert detail.startswith("Deployment trust-api: spec.template.spec.containers[trust-api].env[CHANGED_BY_HAND].name")
    assert "and 1 more set by kubectl-set" in detail


def test_a_field_the_manifest_sets_is_not_drift_whoever_wrote_it_last():
    """`kubectl rollout undo` restores Helm's image as manager `kubectl`: seen in the kind proof (FLIP#2097)."""
    image = 'f:spec/f:template/f:spec/f:containers/k:{"name":"trust-api"}/f:image'
    undone = _owned("Deployment", "trust-api", helm=[_ENV % "ENV"], kubectl=[image])
    containers = [{"name": "trust-api", "image": "ghcr.io/londonaicentre/trust-api:v1"}]
    document = {"kind": "Deployment", "metadata": {"name": "trust-api"}}
    document["spec"] = {"template": {"spec": {"containers": containers}}}
    assert selftest.check_drift(FakeCluster(objects=[undone], documents=[document])).status.value == "pass"
    other = {**document, "metadata": {"name": "imaging-api"}}  # the same field of another object is no cover
    assert selftest.check_drift(FakeCluster(objects=[undone], documents=[other])).status.value == "fail"


def test_a_manifest_path_is_followed_through_keys_list_items_and_values():
    document = {"spec": {"containers": [{"name": "a", "env": [{"name": "X", "value": "1"}]}], "finalizers": ["f1"]}}
    item = 'f:spec/f:containers/k:{"name":"a"}/f:env/k:{"name":"X"}'
    assert selftest._in_manifest(document, tuple(f"{item}/f:value".split("/")))
    assert selftest._in_manifest(document, tuple(f"{item}/.".split("/")))
    assert not selftest._in_manifest(document, tuple(item.replace('"X"', '"Y"').split("/")))
    assert selftest._in_manifest(document, ("f:spec", "f:finalizers", 'v:"f1"'))
    assert not selftest._in_manifest(document, ("f:spec", "f:replicas"))


def test_a_volume_bound_by_k3s_is_the_clusters_own_bookkeeping():
    """k3s writes as `k3s`, not `kube-controller-manager`: seen on a k3s trust, on every claim (FLIP#2096 review)."""
    claim = _owned("PersistentVolumeClaim", "orthanc", helm=["f:spec/f:resources"], k3s=["f:spec/f:volumeName"])
    assert selftest.check_drift(FakeCluster(objects=[claim])).status.value == "pass"


def test_a_kit_key_written_by_patch_kit_secrets_is_not_drift_even_once_helm_no_longer_owns_it():
    """On Helm 3 `kubectl patch` takes the key over for good; a differing value is still kubectl diff's to report."""
    rotated = _owned("Secret", "trust-secrets", helm=["f:type"], **{"kubectl-patch": ["f:data/f:trust-api-key"]})
    assert selftest.check_drift(FakeCluster(objects=[rotated])).status.value == "pass"


def test_an_object_deleted_by_hand_is_drift_naming_it_not_a_check_that_could_not_run():
    gone = f"diff -u -N {_LIVE}{_POLICY} {_MERGED}{_POLICY}\n+kind: NetworkPolicy\n"
    check = selftest.check_drift(FakeCluster(diff=(1, gone)))
    assert check.status.value == "fail"
    assert "NetworkPolicy trust-release-flip-trust-egress differs" in check.detail


def test_objects_without_field_ownership_could_not_be_compared():
    bare = {"kind": "ConfigMap", "metadata": {"name": "governance"}}
    check = selftest.trust_checks.run(
        "no configuration drift", lambda: selftest.check_drift(FakeCluster(objects=[bare]))
    )
    assert check.status.value == "error"


def test_a_restart_or_a_label_is_not_drift():
    restart = "f:spec/f:template/f:metadata/f:annotations/f:kubectl.kubernetes.io~1restartedAt"
    restarted = _owned("Deployment", "trust-api", helm=[_ENV % "ENV"], **{"kubectl-rollout": [restart]})
    labelled = _owned(
        "ConfigMap", "governance", helm=["f:data/f:doc"], **{"kubectl-label": ["f:metadata/f:labels/f:x"]}
    )
    check = selftest.check_drift(FakeCluster(objects=[restarted, labelled]))
    assert check.status.value == "pass", check
    assert "all 2 objects" in check.detail


def test_objects_that_cannot_be_read_could_not_run():
    check = selftest.trust_checks.run("no configuration drift", lambda: selftest.check_drift(FakeCluster(objects=None)))
    assert check.status.value == "error"


def test_each_object_that_differs_is_named_and_its_content_never_printed():
    check = selftest.check_drift(FakeCluster(diff=(1, KUBECTL_DIFF)))
    assert check.status.value == "fail"
    assert check.detail == (
        "Deployment trust-release-flip-trust-trust-api differs from the release's manifest; "
        "Secret trust-release-flip-trust-secrets differs from the release's manifest; "
        "NetworkPolicy trust-release-flip-trust-egress differs from the release's manifest"
    )
    assert "hunter2" not in check.detail


@pytest.mark.parametrize(
    "diff", [(2, "error: the server doesn't have a resource type"), (1, "something this check cannot read")]
)
def test_a_comparison_that_did_not_run_could_not_run(diff):
    check = selftest.trust_checks.run("no configuration drift", lambda: selftest.check_drift(FakeCluster(diff=diff)))
    assert check.status.value == "error", check


def test_the_comparison_only_reads(monkeypatch):
    """helm get manifest once, then kubectl diff: a server-side dry run that changes nothing."""
    ran = []

    def fake_run(args, **kwargs):
        ran.append((args, kwargs.get("env")))
        return subprocess.CompletedProcess(args, 0, stdout='{"kind": "ConfigMap"}', stderr="")

    monkeypatch.setattr(selftest.subprocess, "run", fake_run)
    monkeypatch.setenv("KUBECTL_EXTERNAL_DIFF", "colordiff -N -u")
    cluster = selftest.KubectlCluster("ns", "rel", "ctx")
    manifest = cluster.manifest()
    assert cluster.manifest_diff(manifest) == (0, "")  # 0: its stdout is not read
    cluster.manifest_objects(manifest)
    cluster.manifest_documents(manifest)
    assert [a[a.index("ns") + 1 :] for a, _ in ran] == [
        ["get", "manifest", "rel"],
        ["diff", "-f", "-"],
        ["get", "-f", "-", "-o", "json", "--show-managed-fields", "--ignore-not-found"],
        ["create", "--dry-run=client", "-o", "json", "-f", "-"],
    ]
    # The diff's header lines are what names the objects: the operator's own diff program could print others.
    assert ran[1][1]["KUBECTL_EXTERNAL_DIFF"] == "diff -u -N"


def test_the_release_reports_the_rows_every_platform_reports():
    """The contract that keeps the platforms from drifting (FLIP#1449); Compose's half is in test_check_node.py."""
    checks = _checks(_values(), smoke=lambda: (0, "ok", ""))
    assert list(checks) == list(selftest.node_checks.ROWS)


def test_a_release_without_sample_data_skips_what_needs_it_and_says_why():
    # Empty stores: each of these would fail if it ran.
    checks = _checks(_values(enabled=False), imaging_row="", orthanc_statistics='{"CountStudies": 0}')
    for name in ("omop seeded", "orthanc seeded", "xnat c-store", "dcm2niix conversion"):
        assert checks[name].ok, checks[name]
        assert checks[name].status is selftest.trust_checks.Status.SKIPPED, checks[name]
        assert checks[name].detail.startswith("trustData.seed.enabled=false"), checks[name]
    assert checks["orthanc requires auth"].ok
    assert all(c.ok for c in checks.values()), checks


def test_the_chart_default_without_orthanc_seeding_skips_only_the_orthanc_checks():
    checks = _checks(_values(orthanc=False), orthanc_statistics='{"CountStudies": 0}')
    assert checks["omop seeded"].detail == "omop.image_occurrence holds rows"
    for name in ("orthanc seeded", "xnat c-store", "dcm2niix conversion"):
        assert checks[name].detail.startswith("trustData.seed.orthanc=false"), checks[name]


@pytest.mark.parametrize("senders", ["PACSSTORE@10.0.0.10", ["PACSSTORE@10.0.0.10", "10.0.0.0/24"]])
def test_a_release_with_the_sender_whitelist_on_skips_the_orthanc_stores_and_says_why(senders):
    """pacs.storeSenders refuses a store from the trust's own Orthanc (FLIP#1143); that is not a broken receiver."""
    checks = _checks({**_values(), "pacs": {"storeSenders": senders}})
    for name in ("xnat c-store", "dcm2niix conversion"):
        assert checks[name].status is selftest.trust_checks.Status.SKIPPED, checks[name]
        assert checks[name].detail.startswith("XNAT's sender whitelist is on"), checks[name]
        assert "PACSSTORE@10.0.0.10" in checks[name].detail, checks[name]


@pytest.mark.parametrize(
    ("value", "expected"),
    [("", ""), (None, ""), (" A@10.0.0.1, ,B ", "A@10.0.0.1,B"), (["A@10.0.0.1", "B"], "A@10.0.0.1,B")],
)
def test_store_senders_reads_the_value_the_init_job_gets(value, expected):
    assert selftest.store_senders({"pacs": {"storeSenders": value}}) == expected
    assert selftest.store_senders({}) == ""


@pytest.mark.parametrize("seed", [{}, {"orthanc": False}], ids=["seeded", "chart default"])
def test_an_orthanc_holding_studies_is_stored_and_converted_whatever_the_orthanc_seed_says(monkeypatch, seed):
    """Orthanc's count decides, not trustData.seed.orthanc: a broken DICOM import (FLIP#1411) on a release whose
    Orthanc holds otherwise-loaded studies must not hide behind a skip."""
    converted = selftest.passed("dcm2niix conversion", "converted")
    monkeypatch.setattr(selftest.node_checks, "check_conversion", lambda *args: converted)
    checks = _checks(_values(**seed), smoke=lambda: (1, "❌ XNAT received nothing", ""))
    assert checks["xnat c-store"] == selftest.failed("xnat c-store", "❌ XNAT received nothing")
    assert checks["dcm2niix conversion"] is converted
    assert checks["orthanc seeded"].detail == "25 studies"


def test_a_release_holding_the_sites_own_data_sends_no_study():
    """trustData.seed.enabled=false means real data, as TRUST_DATA_SEED=false on Compose (FLIP#1449)."""
    checks = _checks(_values(enabled=False))  # _no_smoke: the C-STORE must not run
    assert checks["orthanc seeded"].detail == "25 studies"
    for name in ("xnat c-store", "dcm2niix conversion"):
        assert checks[name].status is selftest.trust_checks.Status.SKIPPED, checks[name]
        assert "site's own data" in checks[name].detail, checks[name]


# ── the report ──────────────────────────────────────────────────────────────────────


def test_a_report_is_headed_by_what_the_node_runs_and_the_hub_it_is_joined_to():
    cluster = FakeCluster(health='{"status":"ok","version":"v0.17.0","hub_version":"v0.17.1"}')
    asked = cluster.exec
    cluster.exec = lambda pod, script, stdin=None: (
        (True, "https://hub.example/api\n") if "printenv" in script else asked(pod, script, stdin)
    )

    alone = selftest.node_checks.identity(cluster, hub=False)
    joined = selftest.node_checks.identity(cluster, hub=True)

    assert alone["flip_release"] == "v0.17.0"
    assert alone["images"]["fl-client"] == "ghcr.io/londonaicentre/fl-client:v1"
    assert "hub" not in alone
    assert (joined["hub"], joined["hub_version"]) == ("https://hub.example/api", "v0.17.1")


def test_an_identity_that_cannot_be_read_never_stops_the_report():
    cluster = FakeCluster()

    def gone(component):
        raise RuntimeError("kubectl did not answer")

    cluster.pod = gone

    assert "kubectl did not answer" in selftest.node_checks.identity(cluster, hub=True)["identity"]


def test_the_report_matches_the_node_self_tests_shape(tmp_path):
    checks = [selftest.passed("a", "fine"), selftest.failed("b", "broken | piped\nsecond line")]

    selftest.write_report(
        checks, tmp_path, "nvflare", "2026-10-10T10:00:00Z", "2026-10-10T10:05:00Z", "20261010T100000Z"
    )

    report = json.loads((tmp_path / "selftest-k8s-nvflare-20261010T100000Z.json").read_text())
    assert list(report) == ["shape", "backend", "checker", "started", "finished", "ok", "checks"]
    assert report["ok"] is False
    assert report["backend"] == "nvflare"
    assert report["checks"][1] == {
        "name": "b",
        "ok": False,
        "status": "fail",
        "detail": "broken | piped\nsecond line",
    }
    md = (tmp_path / "latest-k8s-nvflare.md").read_text()
    assert "FAILED" in md
    assert "| ❌ | b | broken \\| piped second line |" in md, "one row, the pipe escaped"


def test_a_check_that_raises_could_not_run_and_the_rest_still_report(monkeypatch):
    def broken_smoke():
        raise RuntimeError("kubectl is not on PATH")

    monkeypatch.setattr(selftest.node_checks, "check_conversion", lambda *args: selftest.passed("dcm2niix conversion"))
    checks = _checks(_values(orthanc=True), smoke=broken_smoke)

    assert checks["xnat c-store"].status is selftest.trust_checks.Status.ERROR
    assert "kubectl is not on PATH" in checks["xnat c-store"].detail
    assert "fl client running" in checks, "later checks still ran"
    assert selftest.trust_checks.exit_code(list(checks.values())) == 2


@pytest.mark.parametrize(
    ("gpu", "api_server", "asked"),
    [
        (False, "https://127.0.0.1:6443", False),  # the release asks for no GPU
        (True, None, False),  # kubectl could not say where the cluster is
        (True, "https://abc.hcp.uksouth.azmk8s.io:443", False),  # a remote cluster: this machine says nothing
        (True, "https://127.0.0.1:6443", True),  # k3s, checked on the node itself
    ],
)
def test_the_gpu_row_asks_this_machine_only_for_a_gpu_release_on_it(monkeypatch, gpu, api_server, asked):
    """FLIP#2309: a driver on another machine, or a release on CPU, must neither pass nor fail the row."""
    calls = []

    def fake_check():
        calls.append(True)
        return selftest.node_checks.failed("gpu driver", "Driver/library version mismatch")

    monkeypatch.setattr(selftest.node_checks, "check_gpu_driver", fake_check)
    values = {**_values(), "flClient": {"gpu": {"enabled": gpu}}}
    checks = {
        c.name: c
        for c in selftest.run_checks(FakeCluster(), values, lambda: (0, "ok", ""), 0, 0, api_server=api_server)
    }
    assert bool(calls) is asked
    assert (checks["gpu driver"].status is selftest.trust_checks.Status.FAIL) is asked
    if not asked:
        assert checks["gpu driver"].status is selftest.trust_checks.Status.SKIPPED


def test_the_charts_defaults_ask_for_no_gpu():
    """FLIP#2309: ``helm get values --all`` of a default release carries jobPods.maxGpus 1 with job pods off, and
    MONAI Label's gpu.enabled with MONAI Label off: neither asks for a GPU."""
    import yaml

    defaults = yaml.safe_load((CHART_DIR / "values.yaml").read_text())
    assert not selftest.gpu_driver.helm_wants_gpu(defaults)
    assert selftest.gpu_driver.helm_wants_gpu({**defaults, "monailabel": {**defaults["monailabel"], "enabled": True}})
