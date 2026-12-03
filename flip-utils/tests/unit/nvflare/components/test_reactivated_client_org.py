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

"""A client the FL server re-activated after a restart gets its organisation back (FLIP#2158)."""

import datetime
from unittest.mock import MagicMock

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from nvflare.apis.client import Client, ClientPropKey
from nvflare.apis.event_type import EventType
from nvflare.apis.fl_context import FLContext
from nvflare.fuel.utils.admin_name_utils import new_admin_client_name
from nvflare.private.fed.server.client_manager import ClientManager
from nvflare.private.fed.server.study_cmds import StudyCommandModule

from flip.nvflare.components.reactivated_client_org import ReactivatedClientOrg

ORG = "AICentre"


def _write_cert(path, org: str | None) -> None:
    key = ec.generate_private_key(ec.SECP256R1())
    attributes = [x509.NameAttribute(NameOID.COMMON_NAME, "fl-server")]
    if org:
        attributes.append(x509.NameAttribute(NameOID.ORGANIZATION_NAME, org))
    name = x509.Name(attributes)
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + datetime.timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))


@pytest.fixture
def manager():
    return ClientManager(project_name="net-1", min_num_clients=1, max_num_clients=10)


@pytest.fixture
def engine(manager, tmp_path):
    """The server engine as the component uses it, over NVFLARE's own client manager."""
    _write_cert(tmp_path / "server.crt", ORG)
    engine = MagicMock(client_manager=manager)
    engine.get_clients.side_effect = lambda: list(manager.get_clients().values())
    engine.get_workspace.return_value.get_file_path_in_startup.side_effect = lambda name: str(tmp_path / name)
    return engine


@pytest.fixture
def fl_ctx(engine):
    ctx = MagicMock(spec=FLContext)
    ctx.get_engine.return_value = engine
    return ctx


@pytest.fixture
def component():
    component = ReactivatedClientOrg()
    component.log_info = MagicMock()
    component.log_error = MagicMock()
    return component


def _reactivate(manager: ClientManager, name: str) -> Client:
    """What a restarted server does with a running client's first heartbeat."""
    assert manager.heartbeat(f"token-{name}", name, name, FLContext()) is True
    return manager.get_client_from_name(name)


def test_nvflare_reactivates_a_client_without_its_organisation_and_study_checks_then_refuse_it(manager, engine):
    """The upstream behaviour this component is for; when this fails on a newer NVFLARE, remove the component."""
    client = _reactivate(manager, "Trust_1")

    assert not client.get_prop(ClientPropKey.ORG)
    assert StudyCommandModule._validate_sites_for_org(engine, ["Trust_1"], ORG) == ["Trust_1"]


def test_a_reactivated_client_gets_the_servers_organisation_and_passes_the_study_check(
    manager, engine, fl_ctx, component
):
    _reactivate(manager, "Trust_1")
    _reactivate(manager, "Trust_2")

    component.handle_event(EventType.CLIENT_HEARTBEAT_PROCESSED, fl_ctx)

    assert StudyCommandModule._validate_sites_for_org(engine, ["Trust_1", "Trust_2"], ORG) == []
    assert component.log_info.call_count == 2
    component.log_error.assert_not_called()


def test_an_organisation_set_at_registration_is_left_alone(manager, fl_ctx, component):
    client = _reactivate(manager, "Trust_1")
    client.set_prop(ClientPropKey.ORG, "OtherOrg")

    component.handle_event(EventType.CLIENT_HEARTBEAT_PROCESSED, fl_ctx)

    assert client.get_prop(ClientPropKey.ORG) == "OtherOrg"
    component.log_info.assert_not_called()


def test_an_admin_session_is_never_given_an_organisation(manager, fl_ctx, component):
    admin = _reactivate(manager, new_admin_client_name())

    component.handle_event(EventType.CLIENT_HEARTBEAT_PROCESSED, fl_ctx)

    assert not admin.get_prop(ClientPropKey.ORG)


def test_other_events_are_ignored(manager, fl_ctx, component):
    client = _reactivate(manager, "Trust_1")

    component.handle_event(EventType.CLIENT_HEARTBEAT_RECEIVED, fl_ctx)

    assert not client.get_prop(ClientPropKey.ORG)


def test_the_certificate_is_read_once(manager, engine, fl_ctx, component):
    _reactivate(manager, "Trust_1")
    component.handle_event(EventType.CLIENT_HEARTBEAT_PROCESSED, fl_ctx)
    _reactivate(manager, "Trust_2")
    component.handle_event(EventType.CLIENT_HEARTBEAT_PROCESSED, fl_ctx)

    assert engine.get_workspace.call_count == 1
    assert manager.get_client_from_name("Trust_2").get_prop(ClientPropKey.ORG) == ORG


@pytest.mark.parametrize("org", [None, "missing"], ids=["no organisation in the certificate", "no certificate"])
def test_a_certificate_that_gives_no_organisation_is_logged_and_never_fails_the_heartbeat(
    manager, fl_ctx, component, tmp_path, org
):
    if org is None:
        _write_cert(tmp_path / "server.crt", None)
    else:
        (tmp_path / "server.crt").unlink()
    client = _reactivate(manager, "Trust_1")

    component.handle_event(EventType.CLIENT_HEARTBEAT_PROCESSED, fl_ctx)

    assert not client.get_prop(ClientPropKey.ORG)
    component.log_error.assert_called_once()
