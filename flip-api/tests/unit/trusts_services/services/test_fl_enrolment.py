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

"""Unit tests for FL enrolment (FLIP#1851): the public material, the status transitions and the calls to the nets."""

import base64
import hashlib
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, call
from uuid import uuid4

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, rsa
from cryptography.x509.oid import NameOID
from fastapi import HTTPException

from flip_api.config import get_settings
from flip_api.db.models.main_models import FLEnrolment, Trust
from flip_api.domain.schemas.actions import TrustAuditAction
from flip_api.domain.schemas.status import FLEnrolmentStatus
from flip_api.domain.schemas.trusts import FLEnrolmentRenewal, FLEnrolmentRequest
from flip_api.domain.schemas.types import FLBackend
from flip_api.trusts_services.services import fl_enrolment as svc
from flip_api.trusts_services.services import fl_signer

NETS = {"net-1": "http://fl-api-net-1:8000", "net-2": "http://fl-api-net-2:8000"}
EXPIRES = datetime(2027, 3, 1, 12, 0)


def _ssh(key) -> str:
    return key.public_key().public_bytes(serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH).decode()


def _csr(key, name: str = "Trust_3") -> str:
    builder = x509.CertificateSigningRequestBuilder().subject_name(
        x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    )
    return builder.sign(key, hashes.SHA256()).public_bytes(serialization.Encoding.PEM).decode()


def _certificate(key) -> str:
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Trust_3")])
    now = datetime.now(timezone.utc)
    builder = x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
    builder = builder.serial_number(1).not_valid_before(now).not_valid_after(now + timedelta(days=1))
    return builder.sign(key, hashes.SHA256()).public_bytes(serialization.Encoding.PEM).decode()


@pytest.fixture(scope="module")
def rsa_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture(scope="module")
def next_rsa_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture(scope="module")
def ec_key() -> ec.EllipticCurvePrivateKey:
    return ec.generate_private_key(ec.SECP384R1())


@pytest.fixture
def hub(monkeypatch):
    """A hub of one backend with two nets, its calls to the nets and the audit recorded instead of made."""

    def configure(backend: FLBackend) -> MagicMock:
        monkeypatch.setattr(get_settings(), "FL_BACKEND", backend)
        monkeypatch.setattr(get_settings(), "NET_ENDPOINTS", NETS)
        calls = MagicMock()
        monkeypatch.setattr(svc, "http_put", calls.put)
        monkeypatch.setattr(svc, "http_delete", calls.delete)
        monkeypatch.setattr(svc, "audit_trust_action", calls.audit)
        monkeypatch.setattr(svc, "_slot_name", lambda trust_id, db: "Trust_3")
        return calls

    return configure


@pytest.fixture
def trust() -> Trust:
    return Trust(id=uuid4(), name="GSTT")


def _row(trust: Trust, backend: FLBackend, material: str, status=FLEnrolmentStatus.PENDING, **kw) -> FLEnrolment:
    key = svc.parse_public_material(backend, material)
    return FLEnrolment(
        trust_id=trust.id,
        fl_backend=backend,
        public_material=material,
        fingerprint=svc.fingerprint(key),
        status=status,
        **kw,
    )


def _live(monkeypatch, *rows: FLEnrolment) -> None:
    monkeypatch.setattr(svc, "_live", lambda trust_id, db: list(rows))


def _audited(calls: MagicMock) -> list[TrustAuditAction]:
    return [c.args[2] for c in calls.audit.call_args_list]


class TestFingerprint:
    def test_is_sha256_of_the_der_public_key_unpadded(self, ec_key):
        der = ec_key.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        expected = "SHA256:" + base64.b64encode(hashlib.sha256(der).digest()).decode().rstrip("=")

        assert svc.fingerprint(ec_key.public_key()) == expected
        assert not expected.endswith("=")

    def test_a_csr_has_the_fingerprint_of_its_key(self, rsa_key):
        parsed = svc.parse_public_material(FLBackend.NVFLARE, _csr(rsa_key))

        assert svc.fingerprint(parsed) == svc.fingerprint(rsa_key.public_key())


class TestPublicMaterial:
    @pytest.mark.parametrize("curve", [ec.SECP256R1(), ec.SECP384R1(), ec.SECP521R1()])
    def test_flower_takes_a_nist_ecdsa_key(self, curve):
        svc.parse_public_material(FLBackend.FLOWER, _ssh(ec.generate_private_key(curve)))

    def test_flower_refuses_other_key_types(self, rsa_key):
        for line in (_ssh(ed25519.Ed25519PrivateKey.generate()), _ssh(rsa_key)):
            with pytest.raises(ValueError, match="one OpenSSH public key line"):
                svc.parse_public_material(FLBackend.FLOWER, line)

    def test_flower_refuses_more_than_one_line(self, ec_key):
        with pytest.raises(ValueError, match="one OpenSSH public key line"):
            svc.parse_public_material(FLBackend.FLOWER, f"{_ssh(ec_key)}\n{_ssh(ec_key)}")

    def test_flower_refuses_a_key_that_does_not_decode(self):
        with pytest.raises(ValueError, match="cannot be read"):
            svc.parse_public_material(FLBackend.FLOWER, "ecdsa-sha2-nistp384 AAAAnotakey")

    def test_nvflare_refuses_what_is_not_a_csr(self, ec_key):
        with pytest.raises(ValueError, match="certificate signing request in PEM"):
            svc.parse_public_material(FLBackend.NVFLARE, _ssh(ec_key))

    def test_nvflare_refuses_a_short_or_non_rsa_key(self, ec_key):
        short = rsa.generate_private_key(public_exponent=65537, key_size=1024)
        for csr in (_csr(short), _csr(ec_key)):
            with pytest.raises(ValueError, match="RSA key of at least 2048 bits"):
                svc.parse_public_material(FLBackend.NVFLARE, csr)

    def test_nvflare_refuses_a_csr_not_signed_by_its_own_key(self, rsa_key):
        der = bytearray(x509.load_pem_x509_csr(_csr(rsa_key).encode()).public_bytes(serialization.Encoding.DER))
        der[-1] ^= 0x01  # the last byte of the signature
        tampered = x509.load_der_x509_csr(bytes(der)).public_bytes(serialization.Encoding.PEM).decode()

        with pytest.raises(ValueError, match="not signed by its own key"):
            svc.parse_public_material(FLBackend.NVFLARE, tampered)


class TestRequest:
    def test_another_backend_than_the_hubs_is_a_422(self, hub, trust, ec_key):
        hub(FLBackend.NVFLARE)

        with pytest.raises(HTTPException) as refused:
            svc.request_enrolment(
                trust, FLEnrolmentRequest(fl_backend=FLBackend.FLOWER, public_material=_ssh(ec_key)), MagicMock()
            )

        assert refused.value.status_code == 422

    def test_malformed_material_is_a_422(self, hub, trust):
        hub(FLBackend.FLOWER)

        with pytest.raises(HTTPException) as refused:
            svc.request_enrolment(
                trust, FLEnrolmentRequest(fl_backend=FLBackend.FLOWER, public_material="not a key"), MagicMock()
            )

        assert refused.value.status_code == 422

    def test_a_trust_without_a_kit_slot_is_a_409(self, monkeypatch, trust, ec_key):
        monkeypatch.setattr(get_settings(), "FL_BACKEND", FLBackend.FLOWER)
        db = MagicMock()
        db.exec.return_value.first.return_value = None

        with pytest.raises(HTTPException) as refused:
            svc.request_enrolment(
                trust, FLEnrolmentRequest(fl_backend=FLBackend.FLOWER, public_material=_ssh(ec_key)), db
            )

        assert refused.value.status_code == 409

    def test_the_same_key_again_returns_the_request_already_made(self, hub, monkeypatch, trust, ec_key):
        calls = hub(FLBackend.FLOWER)
        existing = _row(trust, FLBackend.FLOWER, _ssh(ec_key), FLEnrolmentStatus.APPROVED)
        _live(monkeypatch, existing)
        db = MagicMock()

        # A trailing newline, as a .pub file has, is the same key.
        body = FLEnrolmentRequest(fl_backend=FLBackend.FLOWER, public_material=_ssh(ec_key) + "\n")
        assert svc.request_enrolment(trust, body, db) is existing
        db.add.assert_not_called()
        calls.audit.assert_not_called()

    def test_a_new_key_is_pending_and_replaces_the_earlier_pending_request(self, hub, monkeypatch, trust, ec_key):
        calls = hub(FLBackend.FLOWER)
        approved = _row(
            trust, FLBackend.FLOWER, _ssh(ec.generate_private_key(ec.SECP384R1())), FLEnrolmentStatus.APPROVED
        )
        pending = _row(trust, FLBackend.FLOWER, _ssh(ec.generate_private_key(ec.SECP384R1())))
        _live(monkeypatch, pending, approved)

        row = svc.request_enrolment(
            trust, FLEnrolmentRequest(fl_backend=FLBackend.FLOWER, public_material=_ssh(ec_key)), MagicMock()
        )

        assert row.status is FLEnrolmentStatus.PENDING
        assert row.fingerprint == svc.fingerprint(ec_key.public_key())
        assert pending.status is FLEnrolmentStatus.SUPERSEDED
        # The key in use stays in use until an admin approves the new one.
        assert approved.status is FLEnrolmentStatus.APPROVED
        assert _audited(calls) == [TrustAuditAction.FL_ENROLMENT_REQUESTED]
        assert calls.audit.call_args.kwargs["detail"] == {"fl_backend": "flower", "fingerprint": row.fingerprint}
        calls.put.assert_not_called()


class TestRenewal:
    def _body(self, rsa_key, next_rsa_key, certificate_key=None) -> FLEnrolmentRequest:
        certificate = _certificate(certificate_key or rsa_key)
        return FLEnrolmentRequest(
            fl_backend=FLBackend.NVFLARE,
            public_material=_csr(next_rsa_key),
            renewal=FLEnrolmentRenewal(certificates=dict.fromkeys(NETS, certificate), signature="c2ln"),
        )

    def test_a_valid_renewal_is_approved_at_once_with_no_admin(self, hub, monkeypatch, trust, rsa_key, next_rsa_key):
        calls = hub(FLBackend.NVFLARE)
        current = _row(trust, FLBackend.NVFLARE, _csr(rsa_key), FLEnrolmentStatus.APPROVED)
        _live(monkeypatch, current)
        renew = MagicMock(side_effect=[("CERT-1", EXPIRES + timedelta(hours=1)), ("CERT-2", EXPIRES)])
        monkeypatch.setattr(fl_signer, "renew", renew)
        body = self._body(rsa_key, next_rsa_key)

        row = svc.request_enrolment(trust, body, MagicMock())

        assert row.status is FLEnrolmentStatus.APPROVED
        assert row.decided_by_user_id is None
        assert row.certificates == {"net-1": "CERT-1", "net-2": "CERT-2"}
        assert row.expires_at == EXPIRES
        assert current.status is FLEnrolmentStatus.SUPERSEDED
        assert _audited(calls) == [TrustAuditAction.FL_ENROLMENT_RENEWED]
        assert calls.audit.call_args.kwargs["detail"]["expires_at"] == EXPIRES.isoformat()
        # The CSR goes to the signer byte for byte: the signature is over those bytes.
        assert renew.call_args_list[0] == call(
            "net-1", body.public_material, body.renewal.certificates["net-1"], "c2ln"
        )

    def test_a_renewal_the_signer_refuses_waits_for_an_admin(self, hub, monkeypatch, trust, rsa_key, next_rsa_key):
        calls = hub(FLBackend.NVFLARE)
        current = _row(trust, FLBackend.NVFLARE, _csr(rsa_key), FLEnrolmentStatus.APPROVED)
        _live(monkeypatch, current)
        monkeypatch.setattr(fl_signer, "renew", MagicMock(side_effect=fl_signer.SignerRefused(400)))

        row = svc.request_enrolment(trust, self._body(rsa_key, next_rsa_key), MagicMock())

        assert row.status is FLEnrolmentStatus.PENDING
        assert row.certificates is None
        assert current.status is FLEnrolmentStatus.APPROVED
        assert _audited(calls) == [TrustAuditAction.FL_ENROLMENT_REQUESTED]

    def test_a_certificate_of_another_key_never_reaches_the_signer(
        self, hub, monkeypatch, trust, rsa_key, next_rsa_key
    ):
        hub(FLBackend.NVFLARE)
        _live(monkeypatch, _row(trust, FLBackend.NVFLARE, _csr(rsa_key), FLEnrolmentStatus.APPROVED))
        renew = MagicMock()
        monkeypatch.setattr(fl_signer, "renew", renew)
        someone_elses = rsa.generate_private_key(public_exponent=65537, key_size=2048)

        row = svc.request_enrolment(trust, self._body(rsa_key, next_rsa_key, someone_elses), MagicMock())

        assert row.status is FLEnrolmentStatus.PENDING
        renew.assert_not_called()

    def test_a_revoked_trust_cannot_renew(self, hub, monkeypatch, trust, rsa_key, next_rsa_key):
        hub(FLBackend.NVFLARE)
        _live(monkeypatch)  # nothing APPROVED any more
        renew = MagicMock()
        monkeypatch.setattr(fl_signer, "renew", renew)

        row = svc.request_enrolment(trust, self._body(rsa_key, next_rsa_key), MagicMock())

        assert row.status is FLEnrolmentStatus.PENDING
        renew.assert_not_called()

    def test_the_same_key_after_a_revoke_needs_an_admin_again(self, hub, monkeypatch, trust, rsa_key):
        """trust-api posts its key again when its enrolment is gone; a revoked key is never re-approved silently."""
        calls = hub(FLBackend.NVFLARE)
        _live(monkeypatch)  # the revoked row is SUPERSEDED, so not live

        row = svc.request_enrolment(
            trust, FLEnrolmentRequest(fl_backend=FLBackend.NVFLARE, public_material=_csr(rsa_key)), MagicMock()
        )

        assert row.status is FLEnrolmentStatus.PENDING
        assert _audited(calls) == [TrustAuditAction.FL_ENROLMENT_REQUESTED]
        # The next poll's re-POST finds it and adds nothing.
        _live(monkeypatch, row)
        again = FLEnrolmentRequest(fl_backend=FLBackend.NVFLARE, public_material=_csr(rsa_key))
        assert svc.request_enrolment(trust, again, MagicMock()) is row

    def test_an_unavailable_signer_records_nothing(self, hub, monkeypatch, trust, rsa_key, next_rsa_key):
        calls = hub(FLBackend.NVFLARE)
        current = _row(trust, FLBackend.NVFLARE, _csr(rsa_key), FLEnrolmentStatus.APPROVED)
        _live(monkeypatch, current)
        monkeypatch.setattr(fl_signer, "renew", MagicMock(side_effect=fl_signer.SignerUnavailable("down")))
        db = MagicMock()

        with pytest.raises(HTTPException) as unavailable:
            svc.request_enrolment(trust, self._body(rsa_key, next_rsa_key), db)

        assert unavailable.value.status_code == 503
        db.add.assert_not_called()
        db.commit.assert_not_called()
        calls.audit.assert_not_called()
        assert current.status is FLEnrolmentStatus.APPROVED


class TestApprove:
    def _db(self, row: FLEnrolment, key_in_use_elsewhere: bool = False) -> MagicMock:
        db = MagicMock()
        db.get.return_value = row
        # The one query approve makes itself: another trust's APPROVED enrolment with this key.
        db.exec.return_value.first.return_value = uuid4() if key_in_use_elsewhere else None
        return db

    def test_a_flower_key_another_trust_is_enrolled_with_is_a_409(self, hub, monkeypatch, trust, ec_key):
        calls = hub(FLBackend.FLOWER)
        row = _row(trust, FLBackend.FLOWER, _ssh(ec_key))
        _live(monkeypatch, row)

        with pytest.raises(HTTPException) as conflict:
            svc.approve(trust, row.id, row.fingerprint, uuid4(), "token", self._db(row, key_in_use_elsewhere=True))

        assert conflict.value.status_code == 409
        calls.put.assert_not_called()
        assert row.status is FLEnrolmentStatus.PENDING

    def test_flower_registers_the_key_on_every_net(self, hub, monkeypatch, trust, ec_key):
        calls = hub(FLBackend.FLOWER)
        earlier = _row(
            trust, FLBackend.FLOWER, _ssh(ec.generate_private_key(ec.SECP384R1())), FLEnrolmentStatus.APPROVED
        )
        row = _row(trust, FLBackend.FLOWER, _ssh(ec_key))
        _live(monkeypatch, row, earlier)
        admin = uuid4()

        svc.approve(trust, row.id, row.fingerprint, admin, "token", self._db(row))

        assert calls.put.call_args_list == [
            call(f"{endpoint}/supernode_keys/Trust_3", {"public_key": row.public_material}, timeout=90)
            for endpoint in NETS.values()
        ]
        assert row.status is FLEnrolmentStatus.APPROVED
        assert row.decided_by_user_id == admin
        assert row.decided_at is not None
        assert earlier.status is FLEnrolmentStatus.SUPERSEDED
        assert _audited(calls) == [TrustAuditAction.FL_ENROLMENT_APPROVED]

    def test_a_net_that_fails_leaves_the_request_pending(self, hub, monkeypatch, trust, ec_key):
        calls = hub(FLBackend.FLOWER)
        calls.put.side_effect = [None, httpx.ConnectError("down")]
        row = _row(trust, FLBackend.FLOWER, _ssh(ec_key))
        _live(monkeypatch, row)
        db = self._db(row)

        with pytest.raises(HTTPException) as failed:
            svc.approve(trust, row.id, row.fingerprint, uuid4(), "token", db)

        assert failed.value.status_code == 502
        assert row.status is FLEnrolmentStatus.PENDING
        db.commit.assert_not_called()
        calls.audit.assert_not_called()

    def test_another_fingerprint_is_a_400_and_no_net_is_called(self, hub, monkeypatch, trust, ec_key):
        calls = hub(FLBackend.FLOWER)
        row = _row(trust, FLBackend.FLOWER, _ssh(ec_key))
        _live(monkeypatch, row)

        with pytest.raises(HTTPException) as refused:
            svc.approve(trust, row.id, "SHA256:somethingelse", uuid4(), "token", self._db(row))

        assert refused.value.status_code == 400
        calls.put.assert_not_called()
        assert row.status is FLEnrolmentStatus.PENDING

    @pytest.mark.parametrize("decided", [FLEnrolmentStatus.APPROVED, FLEnrolmentStatus.REJECTED])
    def test_a_decided_request_is_a_409(self, hub, monkeypatch, trust, ec_key, decided):
        hub(FLBackend.FLOWER)
        row = _row(trust, FLBackend.FLOWER, _ssh(ec_key), decided)
        _live(monkeypatch, row)

        for decide in (
            lambda: svc.approve(trust, row.id, row.fingerprint, uuid4(), "token", self._db(row)),
            lambda: svc.reject(trust, row.id, uuid4(), self._db(row)),
        ):
            with pytest.raises(HTTPException) as conflict:
                decide()
            assert conflict.value.status_code == 409

    def test_another_trusts_request_is_a_404(self, hub, monkeypatch, trust, ec_key):
        hub(FLBackend.FLOWER)
        row = _row(Trust(id=uuid4(), name="Other"), FLBackend.FLOWER, _ssh(ec_key))
        _live(monkeypatch)

        with pytest.raises(HTTPException) as missing:
            svc.approve(trust, row.id, row.fingerprint, uuid4(), "token", self._db(row))

        assert missing.value.status_code == 404

    def test_nvflare_has_a_certificate_issued_for_every_net(self, hub, monkeypatch, trust, rsa_key):
        calls = hub(FLBackend.NVFLARE)
        row = _row(trust, FLBackend.NVFLARE, _csr(rsa_key))
        _live(monkeypatch, row)
        issue = MagicMock(side_effect=[("CERT-1", EXPIRES), ("CERT-2", EXPIRES + timedelta(days=1))])
        monkeypatch.setattr(fl_signer, "issue", issue)

        svc.approve(trust, row.id, row.fingerprint, uuid4(), "the-admins-token", self._db(row))

        assert issue.call_args_list == [
            call(net, "Trust_3", row.public_material, "the-admins-token") for net in ("net-1", "net-2")
        ]
        assert row.status is FLEnrolmentStatus.APPROVED
        assert row.certificates == {"net-1": "CERT-1", "net-2": "CERT-2"}
        assert row.expires_at == EXPIRES
        assert calls.audit.call_args.kwargs["detail"]["expires_at"] == EXPIRES.isoformat()
        calls.put.assert_not_called()

    def test_nvflare_without_a_signer_is_a_503_and_stays_pending(self, hub, monkeypatch, trust, rsa_key):
        hub(FLBackend.NVFLARE)
        monkeypatch.setattr(get_settings(), "FL_SIGNER_URL", None)
        row = _row(trust, FLBackend.NVFLARE, _csr(rsa_key))
        _live(monkeypatch, row)
        db = self._db(row)

        with pytest.raises(HTTPException) as unavailable:
            svc.approve(trust, row.id, row.fingerprint, uuid4(), "token", db)

        assert unavailable.value.status_code == 503
        assert row.status is FLEnrolmentStatus.PENDING
        db.commit.assert_not_called()

    def test_a_certificate_issued_before_a_later_net_failed_is_not_kept(self, hub, monkeypatch, trust, rsa_key):
        hub(FLBackend.NVFLARE)
        row = _row(trust, FLBackend.NVFLARE, _csr(rsa_key))
        _live(monkeypatch, row)
        monkeypatch.setattr(
            fl_signer, "issue", MagicMock(side_effect=[("CERT-1", EXPIRES), fl_signer.SignerRefused(400)])
        )

        with pytest.raises(HTTPException) as failed:
            svc.approve(trust, row.id, row.fingerprint, uuid4(), "token", self._db(row))

        assert failed.value.status_code == 502
        assert row.status is FLEnrolmentStatus.PENDING
        assert row.certificates is None

    @pytest.mark.parametrize(("signer_status", "expected"), [(401, 403), (403, 403), (400, 502), (404, 502)])
    def test_the_signers_refusal_of_the_approver_is_a_403(
        self, hub, monkeypatch, trust, rsa_key, signer_status, expected
    ):
        hub(FLBackend.NVFLARE)
        row = _row(trust, FLBackend.NVFLARE, _csr(rsa_key))
        _live(monkeypatch, row)
        monkeypatch.setattr(fl_signer, "issue", MagicMock(side_effect=fl_signer.SignerRefused(signer_status)))
        db = self._db(row)

        with pytest.raises(HTTPException) as failed:
            svc.approve(trust, row.id, row.fingerprint, uuid4(), "token", db)

        assert failed.value.status_code == expected
        assert row.status is FLEnrolmentStatus.PENDING
        db.commit.assert_not_called()

    def test_reject_changes_no_net(self, hub, monkeypatch, trust, ec_key):
        calls = hub(FLBackend.FLOWER)
        row = _row(trust, FLBackend.FLOWER, _ssh(ec_key))
        _live(monkeypatch, row)

        svc.reject(trust, row.id, uuid4(), self._db(row))

        assert row.status is FLEnrolmentStatus.REJECTED
        assert _audited(calls) == [TrustAuditAction.FL_ENROLMENT_REJECTED]
        calls.put.assert_not_called()
        calls.delete.assert_not_called()


class TestRevoke:
    def test_flower_unregisters_the_key_on_every_net(self, hub, monkeypatch, trust, ec_key):
        calls = hub(FLBackend.FLOWER)
        row = _row(trust, FLBackend.FLOWER, _ssh(ec_key), FLEnrolmentStatus.APPROVED)
        _live(monkeypatch, row)
        db = MagicMock()

        svc.revoke(trust, uuid4(), db)

        assert calls.delete.call_args_list == [
            call(f"{endpoint}/supernode_keys/Trust_3", timeout=90) for endpoint in NETS.values()
        ]
        assert row.status is FLEnrolmentStatus.SUPERSEDED
        assert _audited(calls) == [TrustAuditAction.FL_ENROLMENT_REVOKED]
        db.commit.assert_called_once()

    def test_a_net_that_fails_leaves_the_enrolment_approved(self, hub, monkeypatch, trust, ec_key):
        calls = hub(FLBackend.FLOWER)
        calls.delete.side_effect = httpx.ConnectError("down")
        row = _row(trust, FLBackend.FLOWER, _ssh(ec_key), FLEnrolmentStatus.APPROVED)
        _live(monkeypatch, row)
        db = MagicMock()

        with pytest.raises(HTTPException) as failed:
            svc.revoke(trust, uuid4(), db)

        assert failed.value.status_code == 502
        assert row.status is FLEnrolmentStatus.APPROVED
        db.commit.assert_not_called()

    def test_nvflare_calls_nothing(self, hub, monkeypatch, trust, rsa_key):
        calls = hub(FLBackend.NVFLARE)
        row = _row(trust, FLBackend.NVFLARE, _csr(rsa_key), FLEnrolmentStatus.APPROVED)
        _live(monkeypatch, row)

        svc.revoke(trust, uuid4(), MagicMock())

        assert row.status is FLEnrolmentStatus.SUPERSEDED
        calls.delete.assert_not_called()

    def test_nothing_approved_is_a_404(self, hub, monkeypatch, trust, ec_key):
        hub(FLBackend.FLOWER)
        _live(monkeypatch, _row(trust, FLBackend.FLOWER, _ssh(ec_key)))

        with pytest.raises(HTTPException) as missing:
            svc.revoke(trust, uuid4(), MagicMock())

        assert missing.value.status_code == 404

    def test_deleting_a_trust_fails_while_a_net_still_admits_its_key(self, hub, monkeypatch, trust, ec_key):
        calls = hub(FLBackend.FLOWER)
        calls.delete.side_effect = httpx.ConnectError("down")
        _live(monkeypatch, _row(trust, FLBackend.FLOWER, _ssh(ec_key), FLEnrolmentStatus.APPROVED))

        with pytest.raises(httpx.ConnectError):
            svc.withdraw(trust, "Trust_3", None, MagicMock())


class TestViews:
    def _state(self, monkeypatch, trust, ec_key, is_trust_admin: bool):
        pending = _row(trust, FLBackend.FLOWER, _ssh(ec_key), requested_at=datetime(2026, 12, 2))
        current = _row(
            trust,
            FLBackend.FLOWER,
            _ssh(ec.generate_private_key(ec.SECP384R1())),
            FLEnrolmentStatus.APPROVED,
            requested_at=datetime(2026, 12, 1),
        )
        db = MagicMock()
        db.exec.return_value.all.return_value = [pending, current]
        monkeypatch.setattr(svc, "_slot_name", lambda trust_id, db: "Trust_3")
        monkeypatch.setattr(svc, "has_trust_permissions", lambda *a: is_trust_admin)
        return svc.state_for_admin(trust.id, uuid4(), db, MagicMock()), pending, current

    def test_a_hub_admin_is_not_shown_the_pending_fingerprint(self, monkeypatch, trust, ec_key):
        """They must type what the trust's operator reads out; the key in use is no secret."""
        state, _, current = self._state(monkeypatch, trust, ec_key, is_trust_admin=False)

        assert state.pending.fingerprint is None
        assert state.pending.status is FLEnrolmentStatus.PENDING
        assert state.current.fingerprint == current.fingerprint

    def test_the_trusts_own_admin_sees_the_pending_fingerprint(self, monkeypatch, trust, ec_key):
        state, pending, _ = self._state(monkeypatch, trust, ec_key, is_trust_admin=True)

        assert state.pending.fingerprint == pending.fingerprint
        assert state.pending.requested_at.utcoffset() is not None

    def test_a_renewal_has_no_decider_and_an_approval_names_its_admin(self, trust, ec_key):
        idp = MagicMock()
        idp.get_user.return_value.email = "admin@example.com"
        row = _row(trust, FLBackend.FLOWER, _ssh(ec_key), FLEnrolmentStatus.APPROVED)

        assert svc._view(row, "Trust_3", idp).decided_by is None
        row.decided_by_user_id = uuid4()
        assert svc._view(row, "Trust_3", idp).decided_by == "admin@example.com"

    def test_the_trust_gets_the_roots_and_whether_a_job_is_running(self, monkeypatch, trust, rsa_key):
        monkeypatch.setattr(svc, "_slot_name", lambda trust_id, db: "Trust_3")
        monkeypatch.setattr(svc, "is_busy", lambda trust_id, db: True)
        monkeypatch.setattr(fl_signer, "roots", lambda: {"net-1": "ROOT"})
        row = _row(trust, FLBackend.NVFLARE, _csr(rsa_key), FLEnrolmentStatus.APPROVED, certificates={"net-1": "CERT"})

        seen = svc.for_trust(row, MagicMock())

        assert (seen.fl_name, seen.busy) == ("Trust_3", True)
        assert seen.certificates == {"net-1": "CERT"}
        assert seen.root_certificates == {"net-1": "ROOT"}

    def test_a_pending_request_asks_the_signer_nothing(self, monkeypatch, trust, rsa_key):
        monkeypatch.setattr(svc, "_slot_name", lambda trust_id, db: "Trust_3")
        monkeypatch.setattr(svc, "is_busy", lambda trust_id, db: False)
        monkeypatch.setattr(fl_signer, "roots", MagicMock(side_effect=AssertionError("not called")))

        seen = svc.for_trust(_row(trust, FLBackend.NVFLARE, _csr(rsa_key)), MagicMock())

        assert seen.root_certificates is None
        assert seen.busy is False


class TestLatestForTrust:
    def _latest(self, row):
        db = MagicMock()
        db.exec.return_value.first.return_value = row
        return svc.latest_for_trust(uuid4(), db)

    def test_no_request_and_a_revoked_one_are_both_nothing(self, trust, ec_key):
        assert self._latest(None) is None
        assert self._latest(_row(trust, FLBackend.FLOWER, _ssh(ec_key), FLEnrolmentStatus.SUPERSEDED)) is None

    @pytest.mark.parametrize(
        "status", [FLEnrolmentStatus.PENDING, FLEnrolmentStatus.APPROVED, FLEnrolmentStatus.REJECTED]
    )
    def test_the_most_recent_request_is_returned_while_it_stands(self, trust, ec_key, status):
        row = _row(trust, FLBackend.FLOWER, _ssh(ec_key), status)

        assert self._latest(row) is row


class TestPushFlowerKeys:
    def test_every_approved_key_is_put_and_a_failure_does_not_stop_the_rest(self, monkeypatch):
        no_supervisor = httpx.Response(503, request=httpx.Request("PUT", "http://fl-api-net-1:8000"))
        put = MagicMock(
            side_effect=[httpx.HTTPStatusError("503", request=no_supervisor.request, response=no_supervisor), None]
        )
        monkeypatch.setattr(svc, "http_put", put)
        db = MagicMock()
        db.exec.return_value.all.return_value = [("Trust_1", "KEY-1"), ("Trust_2", "KEY-2")]

        svc.push_flower_keys("http://fl-api-net-1:8000", db)

        assert put.call_args_list == [
            call("http://fl-api-net-1:8000/supernode_keys/Trust_1", {"public_key": "KEY-1"}, timeout=90),
            call("http://fl-api-net-1:8000/supernode_keys/Trust_2", {"public_key": "KEY-2"}, timeout=90),
        ]
