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

"""fl-api's client of the SuperLink supervisor (#2162), against an in-process fake supervisor."""

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
from fastapi import HTTPException

from fl_api.utils import supervisor

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "supervisors"))

import _process  # noqa: E402
import superlink_supervisor  # noqa: E402

KEY = "test-supervisor-key"  # pragma: allowlist secret
KEY_HEADER = supervisor.KEY_HEADER
LIFETIME = "0123456789abcdef0123456789abcdef"  # pragma: allowlist secret


@pytest.fixture
def supervisor_server(monkeypatch):
    """A supervisor that records each request and answers with the status and body the test sets."""

    class Handler(BaseHTTPRequestHandler):
        answer: tuple[int, dict] = (200, {"lifetime": LIFETIME, "nodes": {"Trust_1": "111"}, "slots": None})
        requests: list[dict] = []

        def do_GET(self):
            Handler.requests.append({"path": self.path, "key": self.headers.get(supervisor.KEY_HEADER)})
            self._answer()

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            Handler.requests.append({"path": self.path, "key": self.headers.get(supervisor.KEY_HEADER), "body": body})
            self._answer()

        def do_PUT(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            Handler.requests.append(
                {"method": "PUT", "path": self.path, "key": self.headers.get(KEY_HEADER), "body": body}
            )
            self._answer()

        def do_DELETE(self):
            Handler.requests.append({"method": "DELETE", "path": self.path, "key": self.headers.get(KEY_HEADER)})
            self._answer()

        def _answer(self):
            code, reply = Handler.answer
            data = json.dumps(reply).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_args):
            pass

    Handler.requests = []
    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("SUPERVISOR_URL", f"http://127.0.0.1:{server.server_port}/")
    monkeypatch.setenv("FLOWER_SUPERVISOR_KEY", KEY)
    yield Handler
    server.shutdown()
    server.server_close()


@pytest.mark.parametrize("slots", [["Trust_1", "Trust_2"], None])
def test_reset_posts_the_slots_with_the_key_and_returns_the_nodes(supervisor_server, slots):
    nodes = {"Trust_1": 111, "Trust_2": "222"}
    supervisor_server.answer = (200, {"lifetime": LIFETIME, "nodes": nodes, "slots": slots})

    assert supervisor.reset_superlink(slots) == supervisor.SuperLinkLifetime(
        LIFETIME, {"Trust_1": "111", "Trust_2": "222"}, True, slots
    )
    assert supervisor_server.requests == [{"path": "/reset", "key": KEY, "body": {"slots": slots}}]


@pytest.mark.parametrize(
    ("slots", "idle_slots", "counted"), [(["Trust_1", "Trust_2"], 9, 2), (None, 5, 5), (None, 0, 0)]
)
def test_the_reset_waits_by_the_number_of_slots_it_registers(
    supervisor_server, monkeypatch, slots, idle_slots, counted
):
    """The supervisor waits up to 30 s per key it registers, so the wait grows with them; null counts the idle keys."""
    seen: list[float] = []
    real_urlopen = supervisor.urllib.request.urlopen

    def _urlopen(request, timeout):
        seen.append(timeout)
        return real_urlopen(request, timeout=timeout)

    monkeypatch.setattr(supervisor.urllib.request, "urlopen", _urlopen)
    supervisor_server.answer = (200, {"lifetime": LIFETIME, "nodes": {"Trust_1": "1", "Trust_2": "2"}, "slots": slots})

    supervisor.reset_superlink(slots, idle_slots=idle_slots)

    assert seen == [supervisor.reset_timeout_seconds(counted)]
    assert supervisor.reset_timeout_seconds(counted) == 180 + 30 * counted


def test_the_reset_wait_covers_the_supervisors_worst_case():
    """Stop (SIGTERM, then a bounded wait after SIGKILL), the wait for the SuperLink to answer (its last look may
    start just before the deadline, after a sleep), each key's registration; on failure the stop and the wait
    again, for the restart with no key."""
    stop = superlink_supervisor.STOP_TIMEOUT_SECONDS + _process.KILL_WAIT_SECONDS
    ready = (
        superlink_supervisor.READY_TIMEOUT_DEFAULT
        + superlink_supervisor.READY_POLL_SECONDS
        + superlink_supervisor.READY_CHECK_MIN_SECONDS
    )
    for slots in range(0, 30):
        worst = 2 * (stop + ready) + superlink_supervisor.FLWR_TIMEOUT_SECONDS * slots
        assert supervisor.reset_timeout_seconds(slots) >= worst


def test_a_refused_selection_is_a_400_naming_the_slot(supervisor_server):
    supervisor_server.answer = (400, {"detail": "unknown slot 'Trust_x': a slot is named Trust_<N>"})

    with pytest.raises(HTTPException) as exc:
        supervisor.reset_superlink(["Trust_x"])

    assert exc.value.status_code == 400
    assert "Trust_x" in exc.value.detail


@pytest.mark.parametrize(
    ("code", "detail"),
    [
        (401, "missing or wrong X-Flower-Supervisor-Key"),
        (502, "the SuperLink refused the key of Trust_1: bad key"),
        (503, "the SuperLink did not answer within 60 s"),
        (500, "the reset failed; see the supervisor's log"),
    ],
)
def test_a_failed_reset_is_a_502_with_the_supervisors_detail(supervisor_server, code, detail):
    supervisor_server.answer = (code, {"detail": detail})

    with pytest.raises(HTTPException) as exc:
        supervisor.reset_superlink(["Trust_1"])

    assert exc.value.status_code == 502
    assert detail in exc.value.detail


@pytest.mark.parametrize(
    "reply",
    [
        {},
        {"lifetime": LIFETIME, "nodes": ["Trust_1"]},
        [],
        {"nodes": {"Trust_1": "111"}},
        {"lifetime": "", "nodes": {"Trust_1": "111"}},
        {"lifetime": 7, "nodes": {"Trust_1": "111"}},
        {"lifetime": LIFETIME, "nodes": {"Trust_1": "111"}},
        {"lifetime": LIFETIME, "nodes": {"Trust_1": "111"}, "slots": ["Trust_1"]},
    ],
)
def test_a_malformed_reply_is_a_502(supervisor_server, reply):
    supervisor_server.answer = (200, reply)

    with pytest.raises(HTTPException) as exc:
        supervisor.reset_superlink(None)

    assert exc.value.status_code == 502


def test_a_node_map_naming_a_slot_not_asked_for_is_a_502(supervisor_server):
    nodes = {"Trust_1": "111", "Trust_3": "333"}
    supervisor_server.answer = (200, {"lifetime": LIFETIME, "nodes": nodes, "slots": ["Trust_1"]})

    with pytest.raises(HTTPException) as exc:
        supervisor.reset_superlink(["Trust_1"])

    assert exc.value.status_code == 502
    assert "Trust_3" in exc.value.detail


def test_an_unreachable_supervisor_is_a_502(monkeypatch):
    monkeypatch.setenv("SUPERVISOR_URL", "http://127.0.0.1:1")
    monkeypatch.setenv("FLOWER_SUPERVISOR_KEY", KEY)

    with pytest.raises(HTTPException) as exc:
        supervisor.reset_superlink(None)

    assert exc.value.status_code == 502
    assert "127.0.0.1:1" in exc.value.detail


def test_a_missing_key_is_a_502_without_calling_the_supervisor(supervisor_server, monkeypatch):
    monkeypatch.delenv("FLOWER_SUPERVISOR_KEY")

    with pytest.raises(HTTPException) as exc:
        supervisor.reset_superlink(None)

    assert exc.value.status_code == 502
    assert "FLOWER_SUPERVISOR_KEY" in exc.value.detail
    assert supervisor_server.requests == []


@pytest.mark.parametrize(("url", "enabled"), [("http://fl-superlink-net-1:8100", True), ("", False), (" ", False)])
def test_supervisor_enabled_follows_supervisor_url(monkeypatch, url, enabled):
    monkeypatch.setenv("SUPERVISOR_URL", url)

    assert supervisor.supervisor_enabled() is enabled


def test_supervisor_disabled_only_by_the_explicit_opt_out(monkeypatch):
    monkeypatch.delenv("SUPERVISOR_URL", raising=False)
    for value, refused in (("1", False), ("0", True), ("true", True), ("", True)):
        monkeypatch.setenv("FLOWER_SUPERVISOR_DISABLED", value)
        if refused:
            with pytest.raises(HTTPException) as exc:
                supervisor.require_supervisor_or_opt_out()
            assert exc.value.status_code == 503
            assert "SUPERVISOR_URL" in exc.value.detail
            assert "FLOWER_SUPERVISOR_DISABLED=1" in exc.value.detail
        else:
            supervisor.require_supervisor_or_opt_out()


def test_a_configured_supervisor_needs_no_opt_out(monkeypatch):
    monkeypatch.setenv("SUPERVISOR_URL", "http://fl-superlink-net-1:8100")
    monkeypatch.delenv("FLOWER_SUPERVISOR_DISABLED", raising=False)

    supervisor.require_supervisor_or_opt_out()


@pytest.mark.parametrize("reply_slots", [None, ["Trust_2"]])
def test_a_reset_whose_kind_is_not_the_one_asked_for_is_a_502(supervisor_server, reply_slots):
    """An idle lifetime claimed for a selection, or a selection other than the one asked for, is never recorded."""
    supervisor_server.answer = (200, {"lifetime": LIFETIME, "nodes": {"Trust_1": "111"}, "slots": reply_slots})

    with pytest.raises(HTTPException) as exc:
        supervisor.reset_superlink(["Trust_1"])

    assert exc.value.status_code == 502


# --- GET /lifetime: the SuperLink running now ---

KEYS = ["Trust_1", "Trust_2", "Trust_3"]


@pytest.mark.parametrize("slots", [None, ["Trust_1"]])
def test_read_lifetime_gets_it_with_the_key(supervisor_server, slots):
    reply = {"lifetime": LIFETIME, "nodes": {"Trust_1": 111}, "slots": slots, "keys": KEYS, "ready": True}
    supervisor_server.answer = (200, reply)

    assert supervisor.read_lifetime() == supervisor.SuperLinkLifetime(
        LIFETIME, {"Trust_1": "111"}, True, slots, tuple(KEYS)
    )
    assert supervisor_server.requests == [{"path": "/lifetime", "key": KEY}]


def test_read_lifetime_while_no_superlink_is_ready(supervisor_server):
    reply = {"lifetime": None, "nodes": {}, "slots": None, "keys": KEYS, "ready": False}
    supervisor_server.answer = (200, reply)

    assert supervisor.read_lifetime() == supervisor.SuperLinkLifetime(None, {}, False, None, tuple(KEYS))


@pytest.mark.parametrize(
    "reply",
    [
        {},
        {"lifetime": LIFETIME, "nodes": {}, "slots": None, "keys": [], "ready": "yes"},
        {"lifetime": None, "nodes": {}, "slots": None, "keys": [], "ready": True},
        {"lifetime": LIFETIME, "nodes": [], "slots": None, "keys": [], "ready": True},
        {"lifetime": LIFETIME, "nodes": {}, "keys": [], "ready": True},
        {"lifetime": LIFETIME, "nodes": {}, "slots": "Trust_1", "keys": [], "ready": True},
        {"lifetime": LIFETIME, "nodes": {}, "slots": None, "keys": "Trust_1", "ready": True},
        {"lifetime": LIFETIME, "nodes": {}, "slots": None, "ready": True},
        [],
    ],
)
def test_a_malformed_lifetime_is_a_502(supervisor_server, reply):
    supervisor_server.answer = (200, reply)

    with pytest.raises(HTTPException) as exc:
        supervisor.read_lifetime()

    assert exc.value.status_code == 502


@pytest.mark.parametrize("code", [401, 500])
def test_a_refused_lifetime_read_is_a_502(supervisor_server, code):
    supervisor_server.answer = (code, {"detail": "missing or wrong X-Flower-Supervisor-Key"})

    with pytest.raises(HTTPException) as exc:
        supervisor.read_lifetime()

    assert exc.value.status_code == 502
    assert "X-Flower-Supervisor-Key" in exc.value.detail


def test_an_unreachable_supervisor_has_no_lifetime(monkeypatch):
    monkeypatch.setenv("SUPERVISOR_URL", "http://127.0.0.1:1")
    monkeypatch.setenv("FLOWER_SUPERVISOR_KEY", KEY)

    with pytest.raises(HTTPException) as exc:
        supervisor.read_lifetime()

    assert exc.value.status_code == 502


# --- SuperNode keys given to, and taken from, the supervisor (FLIP#1851) ---

PUBLIC_KEY = "ecdsa-sha2-nistp384 AAAAE2VjZHNh"


def test_a_key_is_put_with_the_supervisor_key_and_returns_the_slots_node(supervisor_server):
    supervisor_server.answer = (200, {"lifetime": LIFETIME, "node_id": 104})

    assert supervisor.change_supernode_key("Trust_4", PUBLIC_KEY) == supervisor.SlotNode(LIFETIME, "104")
    assert supervisor_server.requests == [
        {"method": "PUT", "path": "/keys/Trust_4", "key": KEY, "body": {"public_key": PUBLIC_KEY}}
    ]


def test_no_key_is_a_delete_and_a_slot_without_a_node_is_none(supervisor_server):
    supervisor_server.answer = (200, {"lifetime": None, "node_id": None})

    assert supervisor.change_supernode_key("Trust_4", None) == supervisor.SlotNode(None, None)
    assert supervisor_server.requests == [{"method": "DELETE", "path": "/keys/Trust_4", "key": KEY}]


def test_a_slot_name_cannot_reach_another_path_of_the_supervisor(supervisor_server):
    supervisor_server.answer = (200, {"lifetime": None, "node_id": None})

    supervisor.change_supernode_key("../reset", None)

    assert supervisor_server.requests[0]["path"] == "/keys/..%2Freset"


def test_a_refused_key_is_a_400_with_the_supervisors_detail(supervisor_server):
    supervisor_server.answer = (400, {"detail": "the key of Trust_4 is not an OpenSSH ECDSA public key"})

    with pytest.raises(HTTPException) as err:
        supervisor.change_supernode_key("Trust_4", "ssh-ed25519 AAAA")

    assert err.value.status_code == 400
    assert "not an OpenSSH ECDSA public key" in err.value.detail


@pytest.mark.parametrize("code", [401, 500, 502, 503])
def test_a_failed_key_change_is_a_502(supervisor_server, code):
    supervisor_server.answer = (code, {"detail": "the SuperLink refused the key of Trust_4"})

    with pytest.raises(HTTPException) as err:
        supervisor.change_supernode_key("Trust_4", PUBLIC_KEY)

    assert err.value.status_code == 502
    assert f"({code})" in err.value.detail
    assert "refused the key of Trust_4" in err.value.detail


@pytest.mark.parametrize("reply", [{}, {"lifetime": LIFETIME}, {"lifetime": 1, "node_id": "104"}, ["104"]])
def test_a_malformed_key_reply_is_a_502(supervisor_server, reply):
    supervisor_server.answer = (200, reply)

    with pytest.raises(HTTPException) as err:
        supervisor.change_supernode_key("Trust_4", PUBLIC_KEY)

    assert err.value.status_code == 502


def test_a_net_without_a_supervisor_holds_no_keys(monkeypatch):
    monkeypatch.delenv("SUPERVISOR_URL", raising=False)

    with pytest.raises(HTTPException) as err:
        supervisor.change_supernode_key("Trust_4", PUBLIC_KEY)

    assert err.value.status_code == 503
    assert "SUPERVISOR_URL" in err.value.detail
