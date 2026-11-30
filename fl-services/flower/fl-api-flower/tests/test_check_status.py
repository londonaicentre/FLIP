# Copyright (c) 2026 Flower Labs GmbH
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

import json
import os
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from fl_api import app as app_module
from fl_api.schemas import ClientInfoModel, ServerInfoModel

# ── check_server_status (the SuperLink's HTTP /health route, FLIP#1914) ───────


def test_check_server_status_running(client, monkeypatch):
    monkeypatch.setenv("SUPERLINK_ADDRESS", "superlink:8000")
    monkeypatch.setattr(app_module, "_check_health", lambda _url, _timeout: True)

    response = client.get("/check_server_status")

    assert response.status_code == 200
    assert response.json()["status"] == "RUNNING"
    ServerInfoModel.model_validate(response.json())


def test_check_server_status_stopped(client, monkeypatch):
    monkeypatch.setenv("SUPERLINK_ADDRESS", "superlink:8000")
    monkeypatch.setattr(app_module, "_check_health", lambda _url, _timeout: False)

    response = client.get("/check_server_status")

    assert response.status_code == 200
    assert response.json()["status"] == "STOPPED"
    ServerInfoModel.model_validate(response.json())


def test_check_server_status_stopped_without_superlink_address(client, monkeypatch):
    monkeypatch.delenv("SUPERLINK_ADDRESS", raising=False)

    assert client.get("/check_server_status").json()["status"] == "STOPPED"


def test_health_url_is_https_only_with_root_certificates(monkeypatch):
    monkeypatch.setenv("SUPERLINK_ADDRESS", "superlink:8000")
    monkeypatch.delenv("SUPERLINK_ROOT_CERTIFICATES", raising=False)
    assert app_module._get_superlink_health_url() == "http://superlink:8000/health"

    monkeypatch.setenv("SUPERLINK_ROOT_CERTIFICATES", "/certs/ca.crt")
    assert app_module._get_superlink_health_url() == "https://superlink:8000/health"


@pytest.fixture
def health_server():
    """A local HTTP server whose /health answers with the status the test sets."""

    class Handler(BaseHTTPRequestHandler):
        answer = 200

        def do_GET(self):
            self.send_response(self.answer if self.path == "/health" else 404)
            self.end_headers()

        def log_message(self, *_args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield Handler, f"http://127.0.0.1:{server.server_port}/health"
    server.shutdown()
    server.server_close()


def test_check_health_follows_the_health_route(health_server):
    handler, url = health_server
    assert app_module._check_health(url, 2.0) is True

    handler.answer = 503
    assert app_module._check_health(url, 2.0) is False


def test_check_health_false_when_unreachable():
    assert app_module._check_health("http://127.0.0.1:1/health", 0.5) is False


def test_check_health_false_when_ca_file_missing(monkeypatch, tmp_path):
    monkeypatch.setenv("SUPERLINK_ROOT_CERTIFICATES", str(tmp_path / "absent.crt"))
    assert app_module._check_health("https://127.0.0.1:1/health", 0.5) is False


# ── register_node ─────────────────────────────────────────────────────────────


def test_register_node(client):
    app_module._node_trust_mapping.clear()

    response = client.post("/register_node", json={"name": "Trust_1", "node_id": "111"})

    assert response.status_code == 200
    assert response.json() == {"status": "registered"}
    assert app_module._node_trust_mapping == {"111": "Trust_1"}


def test_register_node_updates_existing(client):
    app_module._node_trust_mapping.clear()
    app_module._node_trust_mapping["111"] = "Trust_OLD"

    response = client.post("/register_node", json={"name": "Trust_1", "node_id": "111"})

    assert response.status_code == 200
    assert app_module._node_trust_mapping == {"111": "Trust_1"}


# ── check_client_status (federation list) ─────────────────────────────────────


def _federation_json(nodes: dict[str, str]) -> str:
    """The `flwr federation` JSON for ``{node_id: status}``."""
    return json.dumps(
        {"federation": {"nodes": [{"node_id": n, "owner": "none", "status": st} for n, st in nodes.items()]}}
    )


def _assert_statuses(response, expected: dict[str, str]) -> None:
    assert response.status_code == 200
    payload = response.json()
    assert len(payload) == len(expected)
    assert {item["name"]: item["status"] for item in payload} == expected
    for item in payload:
        ClientInfoModel.model_validate(item)


@pytest.mark.parametrize(
    ("nodes", "expected"),
    [
        pytest.param(
            {"111": "online", "222": "online"}, {"Trust_1": "CONNECTED", "Trust_2": "CONNECTED"}, id="all-online"
        ),
        pytest.param(
            {"111": "online", "222": "offline"}, {"Trust_1": "CONNECTED", "Trust_2": "DISCONNECTED"}, id="mixed-health"
        ),
        # A registered node that doesn't appear in the federation list at all is DISCONNECTED.
        pytest.param(
            {"111": "online"}, {"Trust_1": "CONNECTED", "Trust_2": "DISCONNECTED"}, id="node-missing-from-federation"
        ),
    ],
)
def test_check_client_status(client, src_root, mock_flwr_run, nodes, expected):
    app_module._node_trust_mapping.clear()
    app_module._node_trust_mapping["111"] = "Trust_1"
    app_module._node_trust_mapping["222"] = "Trust_2"

    mock_flwr_run(stdout=_federation_json(nodes))

    _assert_statuses(client.get("/check_client_status"), expected)


def test_check_client_status_with_targets(client, src_root, mock_flwr_run):
    app_module._node_trust_mapping.clear()
    app_module._node_trust_mapping["111"] = "Trust_1"
    app_module._node_trust_mapping["222"] = "Trust_2"

    mock_flwr_run(stdout=_federation_json({"111": "online", "222": "online"}))

    response = client.get("/check_client_status", params=[("targets", "Trust_2")])

    assert response.status_code == 200
    payload = response.json()
    assert len(payload) == 1
    assert payload[0] == {"name": "Trust_2", "status": "CONNECTED"}


def test_check_client_status_unknown_target(client, src_root, mock_flwr_run):
    """A target not in the node mapping is reported as DISCONNECTED."""
    app_module._node_trust_mapping.clear()
    app_module._node_trust_mapping["111"] = "Trust_1"

    mock_flwr_run(stdout=_federation_json({"111": "online"}))

    response = client.get("/check_client_status", params={"targets": ["Trust_Missing"]})

    assert response.status_code == 200
    assert response.json() == [{"name": "Trust_Missing", "status": "DISCONNECTED"}]


def test_check_client_status_empty_mapping(client, src_root, mock_flwr_run):
    """When no nodes have registered, the response is an empty list."""
    app_module._node_trust_mapping.clear()

    mock_flwr_run(stdout=_federation_json({"111": "online"}))

    response = client.get("/check_client_status")

    assert response.status_code == 200
    assert response.json() == []


@pytest.mark.parametrize(
    ("nodes", "expected"),
    [
        pytest.param(
            {"999": "online", "888": "online"}, {"Trust_1": "CONNECTED", "Trust_2": "CONNECTED"}, id="all-online"
        ),
        # Trust_2's node hasn't connected yet, so it is not in the federation list.
        pytest.param({"999": "online"}, {"Trust_1": "CONNECTED", "Trust_2": "DISCONNECTED"}, id="partial-online"),
    ],
)
def test_check_client_status_with_preregistered_nodes(client, src_root, mock_flwr_run, nodes, expected):
    """Nodes registered before SuperNodes connect (via register-supernode-keys.sh) are resolved when the
    federation list later reports them, and show DISCONNECTED while they are not yet in it."""
    app_module._node_trust_mapping.clear()

    # Simulate what register-supernode-keys.sh does: register node mappings
    # before SuperNodes connect to the SuperLink
    client.post("/register_node", json={"name": "Trust_1", "node_id": "999"})
    client.post("/register_node", json={"name": "Trust_2", "node_id": "888"})

    mock_flwr_run(stdout=_federation_json(nodes))

    _assert_statuses(client.get("/check_client_status"), expected)


# ── check_client_status on a supervised net (#2162) ───────────────────────────

MODEL = "6f1c2a8e-3b4d-4e5f-9a0b-1c2d3e4f5a6b"


def _submit(client, src_root, trusts):
    (src_root / MODEL / "app").mkdir(parents=True)
    response = client.post(f"/submit_job/{MODEL}", params={"trusts": trusts})
    assert response.status_code == 200
    return response.json()


def test_idle_net_reports_every_trust(supervised_client, fake_flwr):
    fake_flwr.nodes = {"101": "online", "102": "online"}

    _assert_statuses(
        supervised_client.get("/check_client_status"),
        {"Trust_1": "CONNECTED", "Trust_2": "CONNECTED", "Trust_3": "DISCONNECTED"},
    )


def test_unselected_slots_report_not_in_run_during_a_run(supervised_client, src_root, fake_flwr):
    run_id = _submit(supervised_client, src_root, ["Trust_1", "Trust_2"])
    fake_flwr.runs = [{"run-id": run_id, "status": "running"}]
    fake_flwr.nodes = {"101": "online"}

    _assert_statuses(
        supervised_client.get("/check_client_status"),
        {"Trust_1": "CONNECTED", "Trust_2": "DISCONNECTED", "Trust_3": "NOT_IN_RUN"},
    )
    targeted = supervised_client.get("/check_client_status", params={"targets": ["Trust_3", "Trust_1"]})
    assert targeted.json() == [
        {"name": "Trust_3", "status": "NOT_IN_RUN"},
        {"name": "Trust_1", "status": "CONNECTED"},
    ]


def test_client_status_returns_to_idle_once_the_run_has_ended(supervised_client, src_root, fake_flwr, fake_supervisor):
    run_id = _submit(supervised_client, src_root, ["Trust_1"])
    fake_supervisor.resets.clear()
    fake_flwr.runs = [{"run-id": run_id, "status": "finished:completed"}]
    fake_flwr.nodes = {"101": "online", "103": "online"}

    _assert_statuses(
        supervised_client.get("/check_client_status"),
        {"Trust_1": "CONNECTED", "Trust_2": "DISCONNECTED", "Trust_3": "CONNECTED"},
    )
    assert fake_supervisor.resets == [None]


def test_idle_net_status_does_not_list_runs(supervised_client, fake_flwr):
    supervised_client.get("/check_client_status")

    assert fake_flwr.order == ["federation"]


def test_startup_whose_reset_fails_returns_to_idle_at_the_next_status(supervised, fake_supervisor, fake_flwr):
    fake_supervisor.failures = [HTTPException(502, "The SuperLink's supervisor did not answer")]

    with TestClient(app_module.app) as test_client:
        test_client.headers["X-FL-API-Key"] = os.environ["FL_API_KEY"]
        assert app_module._lifetime == "run"
        fake_flwr.nodes = {"101": "online"}

        statuses = test_client.get("/check_client_status").json()

    assert fake_supervisor.resets == [None, None]
    assert app_module._lifetime == "idle"
    assert {s["name"]: s["status"] for s in statuses}["Trust_1"] == "CONNECTED"


def test_a_failed_runs_list_leaves_the_status_answering(supervised_client, src_root, fake_flwr, fake_supervisor):
    _submit(supervised_client, src_root, ["Trust_1"])
    fake_supervisor.resets.clear()
    fake_flwr.list_returncode = 1

    response = supervised_client.get("/check_client_status")

    assert response.status_code == 200
    assert fake_supervisor.resets == []
    assert app_module._lifetime == "run"
