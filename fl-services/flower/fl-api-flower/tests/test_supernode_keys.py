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

"""The hub registers and removes the SuperNode key a trust made itself (FLIP#1851).

``PUT`` and ``DELETE /supernode_keys/{slot_name}`` forward to the SuperLink's supervisor and keep fl-api's own
node map and idle slots in step with what it reports. The supervisor is replaced by a recorder here.
"""

import pytest
from fastapi import HTTPException

from fl_api import app as app_module
from fl_api.utils.supervisor import SlotNode

PUBLIC_KEY = "ecdsa-sha2-nistp384 AAAAE2VjZHNh"
LIFETIME = "0123456789abcdef0123456789abcdef"  # pragma: allowlist secret


@pytest.fixture
def key_changes(monkeypatch):
    """Each ``change_supernode_key`` call; it answers with ``reply`` or raises ``error``."""

    class Changes(list):
        reply = SlotNode(LIFETIME, "104")
        error: HTTPException | None = None

        def __call__(self, slot, public_key):
            self.append((slot, public_key))
            if self.error is not None:
                raise self.error
            return self.reply

    changes = Changes()
    monkeypatch.setattr(app_module, "change_supernode_key", changes)
    return changes


def test_put_forwards_the_key_and_answers_204(client, key_changes):
    response = client.put("/supernode_keys/Trust_4", json={"public_key": PUBLIC_KEY})

    assert response.status_code == 204
    assert response.content == b""
    assert key_changes == [("Trust_4", PUBLIC_KEY)]


def test_delete_forwards_the_removal_and_answers_204(client, key_changes):
    key_changes.reply = SlotNode(LIFETIME, None)

    response = client.delete("/supernode_keys/Trust_4")

    assert response.status_code == 204
    assert key_changes == [("Trust_4", None)]


def test_a_key_registered_on_the_lifetime_fl_api_knows_joins_the_node_map(client, key_changes):
    app_module._superlink_lifetime = LIFETIME
    app_module._node_trust_mapping.update({"101": "Trust_1", "102": "Trust_4"})

    assert client.put("/supernode_keys/Trust_4", json={"public_key": PUBLIC_KEY}).status_code == 204

    # The slot's old node is gone with its old key.
    assert app_module._node_trust_mapping == {"101": "Trust_1", "104": "Trust_4"}
    assert "Trust_4" in app_module._idle_slots


def test_a_key_unregistered_on_the_lifetime_fl_api_knows_leaves_the_node_map(client, key_changes):
    app_module._superlink_lifetime = LIFETIME
    app_module._node_trust_mapping.update({"101": "Trust_1", "104": "Trust_4"})
    app_module._idle_slots = {"Trust_1", "Trust_4"}
    key_changes.reply = SlotNode(LIFETIME, None)

    assert client.delete("/supernode_keys/Trust_4").status_code == 204

    assert app_module._node_trust_mapping == {"101": "Trust_1"}
    assert app_module._idle_slots == {"Trust_1"}


def test_a_key_changed_during_a_run_keeps_the_runs_node_map(client, key_changes):
    """The run's SuperLink still holds the slot's key, which the supervisor reports as the slot's node."""
    app_module._superlink_lifetime = LIFETIME
    app_module._lifetime, app_module._run_slots = "run", {"Trust_4"}
    app_module._node_trust_mapping.update({"104": "Trust_4"})

    assert client.delete("/supernode_keys/Trust_4").status_code == 204

    assert app_module._node_trust_mapping == {"104": "Trust_4"}


@pytest.mark.parametrize("lifetime", [None, "another-lifetime"])
def test_a_lifetime_fl_api_does_not_know_leaves_the_node_map_alone(client, key_changes, lifetime):
    app_module._superlink_lifetime = LIFETIME
    app_module._node_trust_mapping.update({"101": "Trust_1"})
    key_changes.reply = SlotNode(lifetime, "104" if lifetime else None)

    assert client.put("/supernode_keys/Trust_4", json={"public_key": PUBLIC_KEY}).status_code == 204

    assert app_module._node_trust_mapping == {"101": "Trust_1"}
    assert "Trust_4" in app_module._idle_slots


@pytest.mark.parametrize("code", [400, 502, 503])
@pytest.mark.parametrize("method", ["put", "delete"])
def test_the_supervisors_refusal_is_the_answer_and_nothing_is_recorded(client, key_changes, method, code):
    key_changes.error = HTTPException(status_code=code, detail="refused")
    kwargs = {"json": {"public_key": PUBLIC_KEY}} if method == "put" else {}

    response = getattr(client, method)("/supernode_keys/Trust_4", **kwargs)

    assert response.status_code == code
    assert response.json() == {"detail": "refused"}
    assert app_module._idle_slots == set()
    assert app_module._node_trust_mapping == {}


@pytest.mark.parametrize(
    "body", [{}, {"public_key": 1}, {"public_key": PUBLIC_KEY, "private_key": "x"}, {"public_key": "x" * 2000}]
)
def test_a_malformed_body_is_422_and_nothing_is_forwarded(client, key_changes, body):
    assert client.put("/supernode_keys/Trust_4", json=body).status_code == 422
    assert key_changes == []


@pytest.mark.parametrize("method", ["put", "delete"])
def test_the_routes_need_the_fl_api_key(client, key_changes, method):
    client.headers.pop("X-FL-API-Key")
    kwargs = {"json": {"public_key": PUBLIC_KEY}} if method == "put" else {}

    assert getattr(client, method)("/supernode_keys/Trust_4", **kwargs).status_code == 401
    assert key_changes == []


def test_without_a_supervisor_the_routes_answer_503(client):
    """The standalone harness, which runs unsupervised, holds its keys as files alone."""
    response = client.put("/supernode_keys/Trust_4", json={"public_key": PUBLIC_KEY})

    assert response.status_code == 503
    assert "SUPERVISOR_URL" in response.json()["detail"]
