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

"""A trust enrolling its own FL key, against real rows (FLIP#1851).

Which request is the trust's current one, what a newer request or a revoke does to the others, and what
the trust and each kind of admin are shown are properties of the committed ``fl_enrolment`` and
``trusts_audit`` rows, so they are checked here. The FL nets and the signer are the only things mocked.
"""

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, call, patch
from uuid import UUID, uuid4

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.x509.oid import NameOID
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from sqlmodel import select

from flip_api.config import get_settings
from flip_api.db.models.main_models import FLEnrolment, FLKitSlot, Trust, TrustsAudit
from flip_api.db.models.user_models import RoleRef, UserRole
from flip_api.domain.interfaces.trust import ICreateTrust
from flip_api.domain.schemas.actions import TrustAuditAction
from flip_api.domain.schemas.status import FLEnrolmentStatus
from flip_api.domain.schemas.trusts import FLEnrolmentApproval, FLEnrolmentRenewal, FLEnrolmentRequest
from flip_api.domain.schemas.types import FLBackend
from flip_api.scripts.delete_trust import delete_one_trust
from flip_api.trusts_services.admin_create_trust import admin_create_trust
from flip_api.trusts_services.fl_enrolment import (
    approve_fl_enrolment,
    get_fl_enrolment,
    reject_fl_enrolment,
    revoke_fl_enrolment,
)
from flip_api.trusts_services.services import fl_enrolment as svc
from flip_api.trusts_services.services import fl_signer
from tests.integration.conftest import admin_user

ENDPOINT = "http://fl-api-net-1:8000"
TOKEN = HTTPAuthorizationCredentials(scheme="Bearer", credentials="the-admins-token")
EXPIRES = datetime(2027, 3, 1, 12, 0)


@pytest.fixture
def nets(monkeypatch) -> MagicMock:
    """A Flower hub with one net, its key calls recorded instead of made."""
    monkeypatch.setattr(get_settings(), "FL_BACKEND", FLBackend.FLOWER)
    monkeypatch.setattr(get_settings(), "NET_ENDPOINTS", {"net-1": ENDPOINT})
    calls = MagicMock()
    monkeypatch.setattr(svc, "http_put", calls.put)
    monkeypatch.setattr(svc, "http_delete", calls.delete)
    return calls


@pytest.fixture
def world(session, nets) -> dict:
    """A trust with an FL kit slot, its Trust Admin, and a hub admin."""
    hub_admin = admin_user(session)
    tag = uuid4().hex[:8]
    slot_name = f"Trust_{int(tag[:6], 16)}"
    with patch("flip_api.trusts_services.services.register_trust.resolve_fl_kit_slot_names") as slots:
        slots.return_value = [slot_name]
        created = admin_create_trust(ICreateTrust(name=f"Enrol {tag}", code="ENR"), db=session, token_id=hub_admin)
    trust_admin = uuid4()
    session.add(UserRole(user_id=trust_admin, role_id=RoleRef.TRUST_ADMIN.value, trust_id=created.id))
    session.commit()
    idp = MagicMock()
    idp.get_user.return_value.email = "hub-admin@example.com"
    return {
        "trust": created.id,
        "name": created.name,
        "slot": slot_name,
        "hub_admin": hub_admin,
        "trust_admin": trust_admin,
        "idp": idp,
    }


def _flower_key() -> str:
    key = ec.generate_private_key(ec.SECP384R1()).public_key()
    return key.public_bytes(serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH).decode()


def _post(session, world: dict, material: str, backend: FLBackend = FLBackend.FLOWER, renewal=None) -> FLEnrolment:
    body = FLEnrolmentRequest(fl_backend=backend, public_material=material, renewal=renewal)
    return svc.request_enrolment(session.get(Trust, world["trust"]), body, session)


def _state(session, world: dict, user: str = "hub_admin"):
    return get_fl_enrolment(trust_id=world["trust"], db=session, user_id=world[user], idp=world["idp"])


def _approve(session, world: dict, row: FLEnrolment, fingerprint: str | None = None, user: str = "hub_admin") -> None:
    approve_fl_enrolment(
        trust_id=world["trust"],
        enrolment_id=row.id,
        body=FLEnrolmentApproval(fingerprint=fingerprint or row.fingerprint),
        db=session,
        user_id=world[user],
        credentials=TOKEN,
    )


def _status(session, row_id: UUID) -> FLEnrolmentStatus:
    session.expire_all()
    return session.get(FLEnrolment, row_id).status


def _actions(session, trust_id: UUID) -> list[TrustAuditAction]:
    session.expire_all()
    rows = session.exec(select(TrustsAudit).where(TrustsAudit.trust_id == trust_id)).all()
    return [row.action for row in sorted(rows, key=lambda row: row.audit_date)]


def test_a_request_waits_for_an_admin_and_the_same_key_adds_nothing(session, world, nets):
    key = _flower_key()

    first = _post(session, world, key)
    again = _post(session, world, key)

    assert first.status is FLEnrolmentStatus.PENDING
    assert again.id == first.id
    seen = svc.for_trust(svc.latest_for_trust(world["trust"], session), session)
    assert (seen.id, seen.status, seen.fl_name, seen.busy) == (
        first.id,
        FLEnrolmentStatus.PENDING,
        world["slot"],
        False,
    )
    assert seen.certificates is None
    nets.put.assert_not_called()
    assert _actions(session, world["trust"]) == [
        TrustAuditAction.REGISTERED,
        TrustAuditAction.FL_ENROLMENT_REQUESTED,
    ]


def test_only_the_trusts_own_admin_is_shown_the_pending_fingerprint(session, world):
    """The hub admin types what the trust's operator reads out; showing it would let them copy it."""
    row = _post(session, world, _flower_key())

    assert _state(session, world, "hub_admin").pending.fingerprint is None
    assert _state(session, world, "trust_admin").pending.fingerprint == row.fingerprint

    _approve(session, world, row)

    for viewer in ("hub_admin", "trust_admin"):
        state = _state(session, world, viewer)
        assert state.pending is None
        assert state.current.fingerprint == row.fingerprint
        assert state.current.decided_by == "hub-admin@example.com"


def test_approval_needs_the_fingerprint_and_registers_the_key_on_the_net(session, world, nets):
    row = _post(session, world, _flower_key())

    with pytest.raises(HTTPException) as refused:
        _approve(session, world, row, fingerprint="SHA256:whatthehubadminguessed")
    assert refused.value.status_code == 400
    assert _status(session, row.id) is FLEnrolmentStatus.PENDING
    nets.put.assert_not_called()

    _approve(session, world, row)

    nets.put.assert_called_once_with(
        f"{ENDPOINT}/supernode_keys/{world['slot']}", {"public_key": row.public_material}, timeout=90
    )
    session.expire_all()
    approved = session.get(FLEnrolment, row.id)
    assert approved.status is FLEnrolmentStatus.APPROVED
    assert approved.decided_by_user_id == world["hub_admin"]
    assert svc.latest_for_trust(world["trust"], session).id == row.id
    with pytest.raises(HTTPException) as conflict:
        _approve(session, world, row)
    assert conflict.value.status_code == 409
    assert _actions(session, world["trust"])[-2:] == [
        TrustAuditAction.FL_ENROLMENT_REQUESTED,
        TrustAuditAction.FL_ENROLMENT_APPROVED,
    ]


def test_a_net_that_fails_leaves_nothing_approved(session, world, nets):
    row = _post(session, world, _flower_key())
    nets.put.side_effect = RuntimeError("not an httpx error: a bug must not approve either")

    with pytest.raises(RuntimeError):
        _approve(session, world, row)
    session.rollback()

    assert _status(session, row.id) is FLEnrolmentStatus.PENDING
    assert TrustAuditAction.FL_ENROLMENT_APPROVED not in _actions(session, world["trust"])


def test_only_a_hub_admin_decides(session, world, nets):
    row = _post(session, world, _flower_key())
    outsider = uuid4()
    session.add(UserRole(user_id=outsider, role_id=RoleRef.RESEARCHER.value))
    session.commit()
    world["outsider"] = outsider

    for user in ("trust_admin", "outsider"):
        for decide in (
            lambda user=user: _approve(session, world, row, user=user),
            lambda user=user: reject_fl_enrolment(
                trust_id=world["trust"], enrolment_id=row.id, db=session, user_id=world[user]
            ),
            lambda user=user: revoke_fl_enrolment(trust_id=world["trust"], db=session, user_id=world[user]),
        ):
            with pytest.raises(HTTPException) as refused:
                decide()
            assert refused.value.status_code == 403
            session.rollback()
    with pytest.raises(HTTPException) as refused:
        _state(session, world, "outsider")
    assert refused.value.status_code == 403

    assert _status(session, row.id) is FLEnrolmentStatus.PENDING
    nets.put.assert_not_called()


def test_a_new_key_replaces_the_old_one_only_once_it_is_approved(session, world, nets):
    old = _post(session, world, _flower_key())
    _approve(session, world, old)
    superseded = _post(session, world, _flower_key())
    new = _post(session, world, _flower_key())

    assert _status(session, superseded.id) is FLEnrolmentStatus.SUPERSEDED
    assert _status(session, old.id) is FLEnrolmentStatus.APPROVED
    state = _state(session, world, "trust_admin")
    assert (state.current.id, state.pending.id) == (old.id, new.id)
    # The trust is told about its newest request; the key in use carries on meanwhile.
    assert svc.latest_for_trust(world["trust"], session).id == new.id

    _approve(session, world, new)

    assert _status(session, old.id) is FLEnrolmentStatus.SUPERSEDED
    state = _state(session, world)
    assert (state.current.id, state.pending) == (new.id, None)


def test_a_flower_key_one_trust_is_enrolled_with_cannot_be_approved_for_another(session, world, nets):
    key = _flower_key()
    _approve(session, world, _post(session, world, key))
    with patch("flip_api.trusts_services.services.register_trust.resolve_fl_kit_slot_names") as slots:
        slots.return_value = [f"{world['slot']}9"]
        other = admin_create_trust(
            ICreateTrust(name=f"{world['name']} two", code="ENR2"), db=session, token_id=world["hub_admin"]
        )
    theirs = _post(session, {"trust": other.id}, key)
    nets.put.reset_mock()

    with pytest.raises(HTTPException) as conflict:
        _approve(session, {**world, "trust": other.id}, theirs)

    assert conflict.value.status_code == 409
    assert _status(session, theirs.id) is FLEnrolmentStatus.PENDING
    nets.put.assert_not_called()


def test_a_rejected_request_is_what_the_trust_is_told(session, world, nets):
    row = _post(session, world, _flower_key())

    reject_fl_enrolment(trust_id=world["trust"], enrolment_id=row.id, db=session, user_id=world["hub_admin"])

    assert _status(session, row.id) is FLEnrolmentStatus.REJECTED
    assert svc.latest_for_trust(world["trust"], session).status is FLEnrolmentStatus.REJECTED
    assert _state(session, world).pending is None
    nets.put.assert_not_called()


def test_a_revoked_key_is_unregistered_and_needs_an_admin_to_come_back(session, world, nets):
    """trust-api posts its key again when its enrolment is gone: one new PENDING request, not one a minute."""
    key = _flower_key()
    row = _post(session, world, key)
    _approve(session, world, row)

    revoke_fl_enrolment(trust_id=world["trust"], db=session, user_id=world["hub_admin"])

    nets.delete.assert_called_once_with(f"{ENDPOINT}/supernode_keys/{world['slot']}", timeout=90)
    assert _status(session, row.id) is FLEnrolmentStatus.SUPERSEDED
    assert svc.latest_for_trust(world["trust"], session) is None
    assert _state(session, world).current is None
    with pytest.raises(HTTPException) as nothing:
        revoke_fl_enrolment(trust_id=world["trust"], db=session, user_id=world["hub_admin"])
    assert nothing.value.status_code == 404

    again = _post(session, world, key)
    once_more = _post(session, world, key)

    assert again.id != row.id
    assert again.status is FLEnrolmentStatus.PENDING
    assert once_more.id == again.id
    assert svc.latest_for_trust(world["trust"], session).id == again.id
    assert nets.put.call_count == 1  # the first approval only
    assert _actions(session, world["trust"])[-3:] == [
        TrustAuditAction.FL_ENROLMENT_APPROVED,
        TrustAuditAction.FL_ENROLMENT_REVOKED,
        TrustAuditAction.FL_ENROLMENT_REQUESTED,
    ]


def test_every_approved_flower_key_is_pushed_before_a_job_and_no_other(session, world, nets):
    approved = _post(session, world, _flower_key())
    _approve(session, world, approved)
    _post(session, world, _flower_key())  # PENDING: not pushed
    nets.put.reset_mock()

    svc.push_flower_keys(ENDPOINT, session)

    mine = call(f"{ENDPOINT}/supernode_keys/{world['slot']}", {"public_key": approved.public_material}, timeout=90)
    # The trust table outlives a test, so other tests' approved keys may be pushed too.
    assert nets.put.call_args_list.count(mine) == 1
    assert all("supernode_keys/" in c.args[0] for c in nets.put.call_args_list)


def test_deleting_a_trust_revokes_its_enrolment_and_keeps_the_audit(session, world, nets):
    row = _post(session, world, _flower_key())
    _approve(session, world, row)

    assert delete_one_trust(world["name"], session)["status"] == "deleted"

    nets.delete.assert_called_once_with(f"{ENDPOINT}/supernode_keys/{world['slot']}", timeout=90)
    session.expire_all()
    assert session.exec(select(FLEnrolment).where(FLEnrolment.trust_id == world["trust"])).all() == []
    assert (
        session.exec(select(FLKitSlot).where(FLKitSlot.slot_name == world["slot"])).one().assigned_to_trust_id is None
    )
    assert _actions(session, world["trust"])[-2:] == [
        TrustAuditAction.FL_ENROLMENT_REVOKED,
        TrustAuditAction.DELETED,
    ]


# --- NVFLARE: certificates from the signer, and renewal without an admin. ---


def _csr(key: rsa.RSAPrivateKey) -> str:
    # The placeholder subject trust-api sends: the name and org come from the hub's record, never from here.
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "fl-client")])
    builder = x509.CertificateSigningRequestBuilder().subject_name(name)
    return builder.sign(key, hashes.SHA256()).public_bytes(serialization.Encoding.PEM).decode()


def _certificate(key: rsa.RSAPrivateKey) -> str:
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Trust_1")])
    now = datetime.now(timezone.utc)
    builder = x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
    builder = builder.serial_number(1).not_valid_before(now).not_valid_after(now + timedelta(days=1))
    return builder.sign(key, hashes.SHA256()).public_bytes(serialization.Encoding.PEM).decode()


@pytest.fixture
def signer(monkeypatch, nets) -> MagicMock:
    """An NVFLARE hub whose signer issues whatever it is asked for."""
    monkeypatch.setattr(get_settings(), "FL_BACKEND", FLBackend.NVFLARE)
    calls = MagicMock()
    calls.issue.return_value = ("ISSUED", EXPIRES)
    calls.renew.return_value = ("RENEWED", EXPIRES + timedelta(days=60))
    calls.roots.return_value = {"net-1": "ROOT"}
    for name in ("issue", "renew", "roots"):
        monkeypatch.setattr(fl_signer, name, getattr(calls, name))
    return calls


def test_an_nvflare_approval_stores_the_certificate_the_signer_issued(session, world, signer):
    row = _post(session, world, _csr(rsa.generate_private_key(65537, 2048)), FLBackend.NVFLARE)

    _approve(session, world, row)

    signer.issue.assert_called_once_with("net-1", world["slot"], row.public_material, "the-admins-token")
    seen = svc.for_trust(svc.latest_for_trust(world["trust"], session), session)
    assert seen.status is FLEnrolmentStatus.APPROVED
    assert seen.certificates == {"net-1": "ISSUED"}
    assert seen.root_certificates == {"net-1": "ROOT"}
    assert seen.expires_at == EXPIRES.replace(tzinfo=timezone.utc)


def test_without_a_signer_an_nvflare_request_stays_pending(session, world, signer, monkeypatch):
    monkeypatch.setattr(fl_signer, "issue", MagicMock(side_effect=fl_signer.SignerUnavailable("FL_SIGNER_URL not set")))
    row = _post(session, world, _csr(rsa.generate_private_key(65537, 2048)), FLBackend.NVFLARE)

    with pytest.raises(HTTPException) as unavailable:
        _approve(session, world, row)

    assert unavailable.value.status_code == 503
    assert _status(session, row.id) is FLEnrolmentStatus.PENDING


def test_a_renewal_is_approved_at_once_and_becomes_what_the_trust_reads(session, world, signer):
    key, next_key = rsa.generate_private_key(65537, 2048), rsa.generate_private_key(65537, 2048)
    first = _post(session, world, _csr(key), FLBackend.NVFLARE)
    _approve(session, world, first)
    proof = FLEnrolmentRenewal(certificates={"net-1": _certificate(key)}, signature="c2ln")

    renewed = _post(session, world, _csr(next_key), FLBackend.NVFLARE, renewal=proof)

    assert renewed.status is FLEnrolmentStatus.APPROVED
    assert renewed.decided_by_user_id is None
    assert renewed.certificates == {"net-1": "RENEWED"}
    assert _status(session, first.id) is FLEnrolmentStatus.SUPERSEDED
    assert svc.latest_for_trust(world["trust"], session).id == renewed.id
    state = _state(session, world)
    assert state.current.id == renewed.id
    assert state.current.decided_by is None  # an automatic renewal
    assert _actions(session, world["trust"])[-1] is TrustAuditAction.FL_ENROLMENT_RENEWED


def test_an_invalid_renewal_proof_is_a_request_for_an_admin(session, world, signer):
    """A certificate of some other key: the trust's current enrolment stays as it is."""
    key = rsa.generate_private_key(65537, 2048)
    first = _post(session, world, _csr(key), FLBackend.NVFLARE)
    _approve(session, world, first)
    forged = FLEnrolmentRenewal(
        certificates={"net-1": _certificate(rsa.generate_private_key(65537, 2048))}, signature="c2ln"
    )

    request = _post(session, world, _csr(rsa.generate_private_key(65537, 2048)), FLBackend.NVFLARE, renewal=forged)

    signer.renew.assert_not_called()
    assert request.status is FLEnrolmentStatus.PENDING
    assert _status(session, first.id) is FLEnrolmentStatus.APPROVED
    state = _state(session, world, "trust_admin")
    assert (state.current.id, state.pending.id) == (first.id, request.id)
