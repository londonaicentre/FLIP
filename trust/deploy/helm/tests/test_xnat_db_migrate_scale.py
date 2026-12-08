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

"""The xnat-db dump hook's scaler, against a stand-in API server (FLIP#2071).

The property under test is the one the upgrade's safety rests on: xnat-web is stopped only for the
dump, and **every** exit that stopped it either leaves a verified dump behind or puts xnat-web back
at the replica count it had. A real cluster cannot be asked for the failure paths cheaply, so the
Kubernetes side is a small HTTP server here: it records the scale calls, answers the pod list, and
can be made to refuse a call on demand.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

CHART_DIR = Path(__file__).resolve().parents[1]
MODULE = CHART_DIR / "config" / "xnat_db_migrate_scale.py"

_spec = importlib.util.spec_from_file_location("xnat_db_migrate_scale", MODULE)
assert _spec is not None
assert _spec.loader is not None
scale = importlib.util.module_from_spec(_spec)
sys.modules["xnat_db_migrate_scale"] = scale
_spec.loader.exec_module(scale)


class _FakeApiServer:
    """The three calls the scaler makes, and nothing else.

    ``pods`` is the queue of answers the pod list gives, one per call, so a test can make xnat-web
    take a few polls to disappear. ``refuse`` makes every write fail with 403, standing in for a
    Role that was not applied.
    """

    def __init__(
        self,
        *,
        replicas: int | None = 1,
        pods: list[list[str]] | None = None,
        refuse: bool = False,
        garbage_pods: bool = False,
        reorder_once: bool = False,
    ) -> None:
        self.replicas = replicas
        self.pods = pods if pods is not None else [[]]
        self.refuse = refuse
        # A 200 whose body is not JSON: a proxy's error page, which used to escape run() unhandled.
        self.garbage_pods = garbage_pods
        self.scales: list[int] = []
        self.pod_calls = 0
        # The Deployment's managedFields, by manager: Helm applied it, and each update adds its manager.
        self.managers: list[str] = ["helm"]
        # The Deployment controller writes status between the hook's read and its patch, once: its entry
        # moves to the front, shifting every index the patch names.
        self.reorder_once = reorder_once
        self.release_patches = 0
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):  # noqa: A002 - the base signature; silences stderr
                pass

            def _send(self, code: int, body: dict) -> None:
                payload = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler's interface
                assert self.headers["Authorization"] == "Bearer test-token"  # pragma: allowlist secret
                if "/pods" in self.path:
                    if outer.garbage_pods:
                        payload = b"<html>gateway</html>"
                        self.send_response(200)
                        self.send_header("Content-Type", "text/html")
                        self.send_header("Content-Length", str(len(payload)))
                        self.end_headers()
                        self.wfile.write(payload)
                        return
                    answer = outer.pods[min(outer.pod_calls, len(outer.pods) - 1)]
                    outer.pod_calls += 1
                    self._send(200, {"items": [{"metadata": {"name": name}} for name in answer]})
                else:
                    managed = [{"manager": name, "operation": "Update"} for name in outer.managers]
                    self._send(200, {"metadata": {"managedFields": managed}, "spec": {"replicas": outer.replicas}})

            def do_PATCH(self):  # noqa: N802
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length))
                if outer.refuse:
                    self._send(403, {"message": "deployments is forbidden"})
                    return
                if self.headers["Content-Type"] == "application/json-patch+json":
                    outer.release_patches += 1
                    if outer.reorder_once:
                        outer.reorder_once = False
                        outer.managers.insert(0, "kube-controller-manager")
                    # Applied as the API server does: all of it or, when a test op fails, none (422).
                    managers = list(outer.managers)
                    for test, remove in zip(body[::2], body[1::2], strict=True):
                        index = int(remove["path"].rsplit("/", 1)[1])
                        assert test["path"] == f"/metadata/managedFields/{index}/manager"
                        if index >= len(managers) or managers[index] != test["value"]:
                            self._send(422, {"message": "the server rejected our request: test operation failed"})
                            return
                        del managers[index]
                    outer.managers = managers
                    self._send(200, {})
                    return
                manager = parse_qs(urlparse(self.path).query).get("fieldManager", ["Python-urllib"])[0]
                if manager not in outer.managers:
                    outer.managers.append(manager)
                outer.scales.append(body["spec"]["replicas"])
                self._send(200, {})

        self.httpd = HTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self) -> _FakeApiServer:
        self.thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.httpd.server_port}"


@pytest.fixture
def plan_dir(tmp_path: Path) -> Path:
    (tmp_path / "plan").write_text("dump\n")
    return tmp_path


def _args(plan_dir: Path, url: str, timeout: float = 5.0) -> argparse.Namespace:
    return scale.parse_args(
        [
            "--namespace",
            "flip-trust",
            "--deployment",
            "flip-trust-xnat-web",
            "--selector",
            "app.kubernetes.io/component=xnat-web",
            "--plan-dir",
            str(plan_dir),
            "--timeout-seconds",
            str(timeout),
            "--api-server",
            url,
        ]
    )


def _api(url: str):
    return scale.KubeApi(url, "test-token", None)  # pragma: allowlist secret


def _answer(plan_dir: Path, result: str, delay: float = 0.0) -> threading.Thread:
    """Stand in for the dump container: wait for `go`, then report `result`."""

    def respond() -> None:
        deadline = time.monotonic() + 10
        while not (plan_dir / "go").exists():
            if (plan_dir / "abort").exists() or time.monotonic() > deadline:
                return
            time.sleep(0.02)
        time.sleep(delay)
        (plan_dir / "dump-result").write_text(result)

    thread = threading.Thread(target=respond, daemon=True)
    thread.start()
    return thread


def test_a_skip_plan_never_touches_xnat_web(tmp_path: Path):
    (tmp_path / "plan").write_text("skip\n")
    with _FakeApiServer() as server:
        assert scale.run(_api(server.url), _args(tmp_path, server.url)) == 0
        assert server.scales == [], "a release that does not change the major must leave XNAT alone"


def test_xnat_web_is_stopped_before_the_dump_and_left_down_on_success(plan_dir: Path):
    """On success the upgrade itself brings xnat-web back, onto the restored database."""
    with _FakeApiServer(pods=[["xnat-web-1"], ["xnat-web-1"], []]) as server:
        _answer(plan_dir, "ok")
        assert scale.run(_api(server.url), _args(plan_dir, server.url)) == 0
        assert server.scales == [0]
        assert (plan_dir / "go").exists()
        assert server.pod_calls >= 3, "the wait must keep polling while a terminating pod is listed"
        assert server.managers == ["helm"], "the upgrade's server-side apply must find spec.replicas unclaimed"


def test_a_failed_dump_puts_xnat_web_back_before_the_job_fails(plan_dir: Path):
    with _FakeApiServer(replicas=2, pods=[[]]) as server:
        _answer(plan_dir, "failed")
        assert scale.run(_api(server.url), _args(plan_dir, server.url)) == 1
        assert server.scales == [0, 2], "xnat-web must come back at the replica count it had"
        assert server.managers == ["helm"], "the next upgrade's apply must not stop on the restore's claim"


def test_a_dump_that_never_reports_times_out_and_restores(plan_dir: Path):
    with _FakeApiServer(pods=[[]]) as server:
        assert scale.run(_api(server.url), _args(plan_dir, server.url, timeout=1.0)) == 1
        assert server.scales == [0, 1]
        assert server.managers == ["helm"]


def test_xnat_web_pods_that_never_go_time_out_and_restore(plan_dir: Path):
    with _FakeApiServer(pods=[["xnat-web-1"]]) as server:
        assert scale.run(_api(server.url), _args(plan_dir, server.url, timeout=1.0)) == 1
        assert server.scales == [0, 1]
        assert (plan_dir / "abort").exists(), "the dump container must be told to stop waiting"
        assert not (plan_dir / "go").exists()
        assert server.managers == ["helm"]


def test_a_refused_scale_aborts_without_claiming_xnat_web_is_down(plan_dir: Path, capsys):
    """The scale was refused, so the Deployment was never touched: nothing to restore, nothing down."""
    with _FakeApiServer(refuse=True) as server:
        assert scale.run(_api(server.url), _args(plan_dir, server.url)) == 1
        assert server.scales == []
        assert (plan_dir / "abort").exists()
        assert not (plan_dir / "go").exists()
    assert "XNAT is DOWN" not in capsys.readouterr().err


def test_a_retry_after_an_attempt_left_xnat_web_at_zero_restores_it(plan_dir: Path):
    """`previous` is read live: the earlier attempt's own scale-to-0 must not become "where it was"."""
    with _FakeApiServer(replicas=0, pods=[[]]) as server:
        _answer(plan_dir, "failed")
        assert scale.run(_api(server.url), _args(plan_dir, server.url)) == 1
        assert server.scales == [0, 1]


def test_an_answer_that_is_not_json_still_puts_xnat_web_back(plan_dir: Path, capsys):
    """A proxy's HTML error page is not an ApiError unless it is made one, and it used to escape run()."""
    with _FakeApiServer(pods=[[]], garbage_pods=True) as server:
        assert scale.run(_api(server.url), _args(plan_dir, server.url)) == 1
        assert server.scales == [0, 1]
        assert (plan_dir / "abort").exists(), "the dump container must be told its dump is no longer wanted"
        assert server.managers == ["helm"]
    assert "could not stop xnat-web" in capsys.readouterr().err


def test_a_half_written_result_is_not_a_verdict(plan_dir: Path):
    """The dump writes `dump-result` atomically; an empty file is a write that has not landed yet."""
    (plan_dir / "dump-result").write_text("")
    with _FakeApiServer(pods=[[]]) as server:

        def respond() -> None:
            deadline = time.monotonic() + 10
            while not (plan_dir / "go").exists() and time.monotonic() < deadline:
                time.sleep(0.02)
            time.sleep(0.3)
            (plan_dir / "dump-result").write_text("ok")

        responder = threading.Thread(target=respond, daemon=True)
        responder.start()
        assert scale.run(_api(server.url), _args(plan_dir, server.url)) == 0
        responder.join()
        assert server.scales == [0], "an empty read must not be mistaken for a failed dump"


def test_an_unreadable_deployment_stops_before_anything_is_changed(plan_dir: Path):
    api = _api("http://127.0.0.1:1")  # nothing listens here
    assert scale.run(api, _args(plan_dir, "http://127.0.0.1:1", timeout=1.0)) == 1
    assert (plan_dir / "abort").exists()


def test_an_absent_replica_count_reads_as_one(plan_dir: Path):
    """Kubernetes defaults spec.replicas to 1; restoring 0 would leave XNAT down."""
    with _FakeApiServer(pods=[[]]) as server:
        server.replicas = None
        _answer(plan_dir, "failed")
        assert scale.run(_api(server.url), _args(plan_dir, server.url)) == 1
        assert server.scales == [0, 1]


@pytest.mark.parametrize(
    "error",
    [scale.ApiError("PATCH -> HTTP 403", 403), ConnectionResetError("reset"), RuntimeError("IncompleteRead")],
)
def test_a_replicas_claim_that_cannot_be_released_is_reported_and_the_dump_still_counts(
    plan_dir: Path, capsys, error: Exception
):
    """Releasing the field is after the dump: no failure of it may undo a good dump, which would leave
    xnat-web at 0 with the hook failed and nothing restored. It only says what is left to do."""
    with _FakeApiServer(pods=[[]]) as server:
        _answer(plan_dir, "ok")
        api = _api(server.url)

        def fail(namespace: str, deployment: str) -> int:
            raise error

        api.release_replicas = fail
        assert scale.run(api, _args(plan_dir, server.url)) == 0
        assert server.scales == [0]
    err = capsys.readouterr().err
    assert scale.FIELD_MANAGER in err
    assert "could not stop xnat-web" not in err


def test_a_skip_releases_a_claim_an_earlier_run_left(tmp_path: Path):
    """Once the volume is on the new major every upgrade plans `skip`, so the skip has to heal a claim
    a run before it could not release, or every later upgrade stops on it."""
    (tmp_path / "plan").write_text("skip\n")
    with _FakeApiServer() as server:
        server.managers = ["helm", scale.FIELD_MANAGER]
        assert scale.run(_api(server.url), _args(tmp_path, server.url)) == 0
        assert server.scales == []
        assert server.managers == ["helm"]


def test_every_entry_of_the_hook_is_released_wherever_it_sits():
    with _FakeApiServer() as server:
        server.managers = ["helm", scale.FIELD_MANAGER, "kube-controller-manager", scale.FIELD_MANAGER]
        assert _api(server.url).release_replicas("flip-trust", "flip-trust-xnat-web") == 2
        assert server.managers == ["helm", "kube-controller-manager"]


def test_a_release_refused_because_the_entries_moved_is_read_again():
    """A status write between the read and the patch shifts the indexes; the test op refuses the patch."""
    with _FakeApiServer(reorder_once=True) as server:
        server.managers = ["helm", scale.FIELD_MANAGER]
        assert _api(server.url).release_replicas("flip-trust", "flip-trust-xnat-web") == 1
        assert server.release_patches == 2
        assert server.managers == ["kube-controller-manager", "helm"]


def test_nothing_to_release_sends_no_patch():
    with _FakeApiServer() as server:
        assert _api(server.url).release_replicas("flip-trust", "flip-trust-xnat-web") == 0
        assert server.release_patches == 0


def test_sigterm_during_the_dump_still_restores_and_releases(plan_dir: Path, monkeypatch):
    """The Job's deadline sends SIGTERM; the handler turns it into SystemExit so the finally still runs."""

    def deadline(plan_dir: str, deadline: float) -> str:
        scale._terminated(15, None)
        return "unreachable"

    monkeypatch.setattr(scale, "wait_for_result", deadline)
    with _FakeApiServer(pods=[[]]) as server:
        with pytest.raises(SystemExit):
            scale.run(_api(server.url), _args(plan_dir, server.url))
        assert server.scales == [0, 1]
        assert server.managers == ["helm"]
        assert (plan_dir / "abort").exists()
