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
"""A trust enrolling an FL key it made itself (FLIP#1851).

The trust keeps the private key and posts the public half: a SuperNode public key (Flower) or a
certificate signing request (NVFLARE). A hub admin approves it against the fingerprint the trust's
operator reads out, and only then does the hub register the key on every net (Flower) or have the
fl-signer issue a certificate for every net (NVFLARE). An NVFLARE renewal proves itself with the
trust's current key and needs no admin.

One request per trust is APPROVED at a time and at most one PENDING; whatever a newer request
replaces becomes SUPERSEDED.
"""

import base64
import hashlib
import hmac
from datetime import datetime, timezone
from uuid import UUID

import httpx
from cryptography import x509
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.hazmat.primitives.asymmetric.types import PublicKeyTypes
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat, load_ssh_public_key
from fastapi import HTTPException, status
from sqlmodel import Session, col, select

from flip_api.auth.auth_utils import has_trust_permissions
from flip_api.auth.identity import IdentityProvider
from flip_api.auth.identity.errors import UserNotFoundError
from flip_api.config import get_settings
from flip_api.db.models.main_models import FLEnrolment, FLKitSlot, Trust
from flip_api.db.models.user_models import PermissionRef
from flip_api.domain.schemas.actions import TrustAuditAction
from flip_api.domain.schemas.status import FLEnrolmentStatus
from flip_api.domain.schemas.trusts import (
    FLEnrolmentForTrust,
    FLEnrolmentRenewal,
    FLEnrolmentRequest,
    FLEnrolmentState,
    FLEnrolmentView,
)
from flip_api.domain.schemas.types import FLBackend
from flip_api.trusts_services.services import fl_signer
from flip_api.trusts_services.services.auto_upgrade import is_busy
from flip_api.trusts_services.utils.audit_helper import audit_trust_action
from flip_api.utils.http import http_delete, http_put
from flip_api.utils.logger import logger

_FLOWER_KEY_TYPES = ("ecdsa-sha2-nistp256", "ecdsa-sha2-nistp384", "ecdsa-sha2-nistp521")
_MIN_RSA_BITS = 2048
# The supervisor may run `flwr supernode register` before it answers.
_KEY_CALL_TIMEOUT_SECONDS = 90


def fingerprint(public_key: PublicKeyTypes) -> str:
    """``SHA256:`` + unpadded base64 of SHA-256 over the key's DER SubjectPublicKeyInfo.

    The same on the trust, the hub and the UI: it is what the admin compares with the trust's operator.
    """
    der = public_key.public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
    return "SHA256:" + base64.b64encode(hashlib.sha256(der).digest()).decode().rstrip("=")


def parse_public_material(backend: FLBackend, material: str) -> PublicKeyTypes:
    """The public key a trust is enrolling.

    Args:
        backend (FLBackend): Flower takes an OpenSSH public key line, NVFLARE a PEM CSR.
        material (str): What the trust posted.

    Returns:
        PublicKeyTypes: The key, for its fingerprint.

    Raises:
        ValueError: The material is not what the backend takes; the message is safe to return.
    """
    if backend is FLBackend.FLOWER:
        if len(material.splitlines()) != 1 or material.split(" ", 1)[0] not in _FLOWER_KEY_TYPES:
            raise ValueError(f"Flower takes one OpenSSH public key line of type {', '.join(_FLOWER_KEY_TYPES)}.")
        try:
            key = load_ssh_public_key(material.encode())
        except (ValueError, UnsupportedAlgorithm) as e:
            raise ValueError("The OpenSSH public key cannot be read.") from e
        if not isinstance(key, ec.EllipticCurvePublicKey):
            raise ValueError("The OpenSSH public key is not an ECDSA key.")
        return key
    try:
        csr = x509.load_pem_x509_csr(material.encode())
    except ValueError as e:
        raise ValueError("NVFLARE takes a certificate signing request in PEM.") from e
    if not csr.is_signature_valid:
        raise ValueError("The certificate signing request is not signed by its own key.")
    public_key = csr.public_key()
    if not isinstance(public_key, rsa.RSAPublicKey) or public_key.key_size < _MIN_RSA_BITS:
        raise ValueError(f"The certificate signing request needs an RSA key of at least {_MIN_RSA_BITS} bits.")
    return public_key


def _now() -> datetime:
    """Naive UTC, the convention of the timestamp columns."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _utc(value: datetime | None) -> datetime | None:
    """A stored timestamp marked as the UTC it is, or a client reads it as local time."""
    return value.replace(tzinfo=timezone.utc) if value else None


def _slot_name(trust_id: UUID, db: Session) -> str:
    """The trust's FL name, or a 409: without a kit slot it has no name to enrol under."""
    name = db.exec(select(FLKitSlot.slot_name).where(FLKitSlot.assigned_to_trust_id == trust_id)).first()
    if name is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "This trust has no FL kit slot assigned.")
    return name


def _live(trust_id: UUID, db: Session) -> list[FLEnrolment]:
    """The trust's PENDING and APPROVED requests, newest first, with the trust's row locked.

    The lock makes requests and decisions for one trust take turns, so two cannot both leave an
    APPROVED or a PENDING row behind.
    """
    db.exec(select(Trust.id).where(Trust.id == trust_id).with_for_update())
    return list(
        db.exec(
            select(FLEnrolment)
            .where(FLEnrolment.trust_id == trust_id)
            .where(col(FLEnrolment.status).in_([FLEnrolmentStatus.PENDING, FLEnrolmentStatus.APPROVED]))
            .order_by(col(FLEnrolment.requested_at).desc())
        ).all()
    )


def _audit(trust: Trust, row: FLEnrolment, action: TrustAuditAction, user_id: UUID | None, db: Session) -> None:
    detail = {"fl_backend": row.fl_backend.value, "fingerprint": row.fingerprint}
    if row.expires_at:
        detail["expires_at"] = row.expires_at.isoformat()
    audit_trust_action(trust.id, trust.name, action, user_id, db, detail=detail)


def _is_renewal_of(current: FLEnrolment, renewal: FLEnrolmentRenewal) -> bool:
    """Whether the renewal presents, for every net, a certificate of the key the hub approved for this trust.

    The signer checks the certificates and the signature; this ties them to the trust that is asking.
    """
    if set(renewal.certificates) != set(get_settings().NET_ENDPOINTS):
        return False
    try:
        return all(
            fingerprint(x509.load_pem_x509_certificate(pem.encode()).public_key()) == current.fingerprint
            for pem in renewal.certificates.values()
        )
    except ValueError:
        return False


def request_enrolment(trust: Trust, body: FLEnrolmentRequest, db: Session) -> FLEnrolment:
    """Record a trust's request, or return the one it already made for this key.

    Args:
        trust (Trust): The authenticated trust.
        body (FLEnrolmentRequest): The public material, and for an NVFLARE renewal the proof of the current key.
        db (Session): Database session.

    Returns:
        FLEnrolment: PENDING, or APPROVED when a valid renewal was signed at once.

    Raises:
        HTTPException: 422 for another backend than the hub's or malformed material; 409 if the trust has
            no FL kit slot; 503 if a renewal could not reach the signer (nothing is recorded: ask again).
    """
    settings = get_settings()
    if body.fl_backend != settings.FL_BACKEND:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"This hub runs {settings.FL_BACKEND.value}.")
    _slot_name(trust.id, db)
    # A CSR stays byte for byte as sent: a renewal's signature is over those bytes.
    material = body.public_material.strip() if body.fl_backend is FLBackend.FLOWER else body.public_material
    try:
        key_fingerprint = fingerprint(parse_public_material(body.fl_backend, material))
    except ValueError as e:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(e)) from e

    live = _live(trust.id, db)
    same = next((row for row in live if row.fingerprint == key_fingerprint), None)
    if same is not None:
        return same

    row = FLEnrolment(
        trust_id=trust.id, fl_backend=body.fl_backend, public_material=material, fingerprint=key_fingerprint
    )
    action = TrustAuditAction.FL_ENROLMENT_REQUESTED
    current = next((r for r in live if r.status is FLEnrolmentStatus.APPROVED), None)
    if body.renewal and current and body.fl_backend is FLBackend.NVFLARE and _is_renewal_of(current, body.renewal):
        try:
            issued = {
                net: fl_signer.renew(net, material, certificate, body.renewal.signature)
                for net, certificate in sorted(body.renewal.certificates.items())
            }
        except fl_signer.SignerUnavailable as e:
            db.rollback()
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "The FL signer is not available.") from e
        except fl_signer.SignerRefused:
            # Not a renewal the signer accepts: a first enrolment, which an admin decides.
            pass
        else:
            row.certificates = {net: certificate for net, (certificate, _) in issued.items()}
            row.expires_at = min(expires_at for _, expires_at in issued.values())
            row.status = FLEnrolmentStatus.APPROVED
            row.decided_at = _now()
            action = TrustAuditAction.FL_ENROLMENT_RENEWED

    for earlier in live:
        if earlier.status is FLEnrolmentStatus.PENDING or row.status is FLEnrolmentStatus.APPROVED:
            earlier.status = FLEnrolmentStatus.SUPERSEDED
            db.add(earlier)
    db.add(row)
    _audit(trust, row, action, None, db)
    db.commit()
    db.refresh(row)
    logger.info(f"Trust {trust.name} FL enrolment {row.id} ({row.fingerprint}): {action.value}")
    return row


def latest_for_trust(trust_id: UUID, db: Session) -> FLEnrolment | None:
    """The trust's most recent request, unless it was revoked.

    The most recent row is SUPERSEDED only after a revoke (anything else that supersedes a row is a newer
    row), and then the trust has no enrolment until it asks again.
    """
    row = db.exec(
        select(FLEnrolment).where(FLEnrolment.trust_id == trust_id).order_by(col(FLEnrolment.requested_at).desc())
    ).first()
    return None if row is None or row.status is FLEnrolmentStatus.SUPERSEDED else row


def for_trust(row: FLEnrolment, db: Session) -> FLEnrolmentForTrust:
    """A request as its trust reads it.

    Raises:
        HTTPException: 503 if an approved NVFLARE enrolment's root certificates cannot be fetched: the trust
            must not install a certificate without the root to compare with its kit's.
    """
    roots = None
    if row.status is FLEnrolmentStatus.APPROVED and row.fl_backend is FLBackend.NVFLARE:
        try:
            roots = fl_signer.roots()
        except (fl_signer.SignerUnavailable, fl_signer.SignerRefused) as e:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "The FL signer is not available.") from e
    return FLEnrolmentForTrust(
        id=row.id,
        status=row.status,
        fl_backend=row.fl_backend,
        fl_name=_slot_name(row.trust_id, db),
        fingerprint=row.fingerprint,
        certificates=row.certificates,
        root_certificates=roots,
        expires_at=_utc(row.expires_at),
        busy=is_busy(row.trust_id, db),
    )


def _view(
    row: FLEnrolment | None, fl_name: str, idp: IdentityProvider, show_fingerprint: bool = True
) -> FLEnrolmentView | None:
    if row is None:
        return None
    decided_by = None
    if row.decided_by_user_id:
        try:
            decided_by = idp.get_user(user_id=row.decided_by_user_id).email
        except UserNotFoundError:
            pass
    return FLEnrolmentView(
        id=row.id,
        status=row.status,
        fl_backend=row.fl_backend,
        fl_name=fl_name,
        fingerprint=row.fingerprint if show_fingerprint else None,
        requested_at=row.requested_at.replace(tzinfo=timezone.utc),
        decided_at=_utc(row.decided_at),
        decided_by=decided_by,
        expires_at=_utc(row.expires_at),
    )


def state_for_admin(trust_id: UUID, user_id: UUID, db: Session, idp: IdentityProvider) -> FLEnrolmentState:
    """The trust's key in use and its request awaiting a decision, for its card.

    The pending request's fingerprint is shown to the trust's own Trust Admin only: a hub admin has to
    type it as the trust's operator reads it out, which showing it here would turn into a copy.
    """
    rows = db.exec(
        select(FLEnrolment)
        .where(FLEnrolment.trust_id == trust_id)
        .where(col(FLEnrolment.status).in_([FLEnrolmentStatus.PENDING, FLEnrolmentStatus.APPROVED]))
        .order_by(col(FLEnrolment.requested_at).desc())
    ).all()
    if not rows:
        return FLEnrolmentState()
    fl_name = _slot_name(trust_id, db)
    by_status = {row.status: row for row in reversed(rows)}  # the newest of each status wins
    return FLEnrolmentState(
        current=_view(by_status.get(FLEnrolmentStatus.APPROVED), fl_name, idp),
        pending=_view(
            by_status.get(FLEnrolmentStatus.PENDING),
            fl_name,
            idp,
            show_fingerprint=has_trust_permissions(user_id, [PermissionRef.CAN_MANAGE_TRUST_KIT], trust_id, db),
        ),
    )


def _pending(trust: Trust, enrolment_id: UUID, db: Session) -> tuple[FLEnrolment, list[FLEnrolment]]:
    """The request to decide and the trust's live requests, or a 404 / 409."""
    live = _live(trust.id, db)
    row = db.get(FLEnrolment, enrolment_id)
    if row is None or row.trust_id != trust.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Enrolment {enrolment_id} not found for this trust")
    if row.status is not FLEnrolmentStatus.PENDING:
        raise HTTPException(status.HTTP_409_CONFLICT, f"This enrolment is {row.status.value}, not PENDING.")
    return row, live


def approve(
    trust: Trust, enrolment_id: UUID, confirmed_fingerprint: str, user_id: UUID, approver_token: str, db: Session
) -> None:
    """Approve a request: register the key on every net (Flower) or have a certificate issued for every net (NVFLARE).

    All nets or none: if one fails the request stays PENDING and the admin approves again. A Flower net
    that already took the key keeps it until then (the admin did confirm it; the retry is the same PUT), and
    certificates the signer issued for the earlier NVFLARE nets are dropped, never handed to the trust.

    Args:
        trust (Trust): The trust.
        enrolment_id (UUID): Its PENDING request.
        confirmed_fingerprint (str): The fingerprint the admin read from the trust's operator.
        user_id (UUID): The approving admin.
        approver_token (str): The admin's own bearer token, which the signer verifies for itself.
        db (Session): Database session.

    Raises:
        HTTPException: 404 if the trust has no such request; 409 unless it is PENDING, for the hub's backend,
            the trust has a kit slot and no other trust is enrolled with the same Flower key; 400 if the
            fingerprint differs; 503 if the signer is not configured or not reachable; 403 if the signer does
            not accept the admin's token; 502 if a net's FL API or the signer refuses for another reason.
    """
    row, live = _pending(trust, enrolment_id, db)
    if not hmac.compare_digest(confirmed_fingerprint.encode(), row.fingerprint.encode()):
        db.rollback()
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "The fingerprint does not match this enrolment.")
    settings = get_settings()
    if row.fl_backend != settings.FL_BACKEND:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, f"This hub runs {settings.FL_BACKEND.value}.")
    fl_name = _slot_name(trust.id, db)
    if row.fl_backend is FLBackend.FLOWER and _key_in_use_elsewhere(row, db):
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "Another trust is enrolled with this key.")

    try:
        if row.fl_backend is FLBackend.FLOWER:
            for endpoint in settings.NET_ENDPOINTS.values():
                _put_key(endpoint, fl_name, row.public_material)
        else:
            issued = {
                net: fl_signer.issue(net, fl_name, row.public_material, approver_token)
                for net in sorted(settings.NET_ENDPOINTS)
            }
            row.certificates = {net: certificate for net, (certificate, _) in issued.items()}
            row.expires_at = min(expires_at for _, expires_at in issued.values())
    except fl_signer.SignerUnavailable as e:
        db.rollback()
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "The FL signer is not available.") from e
    except (fl_signer.SignerRefused, httpx.HTTPError) as e:
        db.rollback()
        logger.error(f"Approving FL enrolment {enrolment_id} of trust {trust.name} failed: {type(e).__name__}")
        # The signer checks the approver for itself: its 401/403 is about this admin, not about a net.
        if isinstance(e, fl_signer.SignerRefused) and e.status_code in (401, 403):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "The FL signer does not accept you as an approver.") from e
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY, "The FL nets did not all accept this enrolment; nothing was approved."
        ) from e

    for earlier in live:
        if earlier.status is FLEnrolmentStatus.APPROVED:
            earlier.status = FLEnrolmentStatus.SUPERSEDED
            db.add(earlier)
    row.status = FLEnrolmentStatus.APPROVED
    row.decided_by_user_id = user_id
    row.decided_at = _now()
    db.add(row)
    _audit(trust, row, TrustAuditAction.FL_ENROLMENT_APPROVED, user_id, db)
    db.commit()
    logger.info(f"User {user_id} approved FL enrolment {row.id} ({row.fingerprint}) of trust {trust.name}")


def _key_in_use_elsewhere(row: FLEnrolment, db: Session) -> bool:
    """Whether another trust's APPROVED Flower enrolment has this key: a SuperLink admits a key under one name."""
    other = db.exec(
        select(FLEnrolment.id)
        .where(FLEnrolment.fingerprint == row.fingerprint)
        .where(FLEnrolment.trust_id != row.trust_id)
        .where(FLEnrolment.status == FLEnrolmentStatus.APPROVED)
        .where(FLEnrolment.fl_backend == FLBackend.FLOWER)
    ).first()
    return other is not None


def reject(trust: Trust, enrolment_id: UUID, user_id: UUID, db: Session) -> None:
    """Reject a PENDING request.

    Raises:
        HTTPException: 404 if the trust has no such request; 409 unless it is PENDING.
    """
    row, _ = _pending(trust, enrolment_id, db)
    row.status = FLEnrolmentStatus.REJECTED
    row.decided_by_user_id = user_id
    row.decided_at = _now()
    db.add(row)
    _audit(trust, row, TrustAuditAction.FL_ENROLMENT_REJECTED, user_id, db)
    db.commit()
    logger.info(f"User {user_id} rejected FL enrolment {row.id} of trust {trust.name}")


def _put_key(endpoint: str, fl_name: str, public_key: str) -> None:
    http_put(f"{endpoint}/supernode_keys/{fl_name}", {"public_key": public_key}, timeout=_KEY_CALL_TIMEOUT_SECONDS)


def withdraw(trust: Trust, fl_name: str, user_id: UUID | None, db: Session) -> bool:
    """Mark the trust's APPROVED request SUPERSEDED, after unregistering a Flower key on every net.

    NVFLARE has nothing to call: with no APPROVED request the hub renews nothing, and the certificate
    lives until it expires. Does not commit. Also what deleting a trust calls, with no user.

    Returns:
        bool: Whether there was an APPROVED request.

    Raises:
        httpx.HTTPError: A net's FL API did not unregister the key; nothing is changed.
    """
    row = next((r for r in _live(trust.id, db) if r.status is FLEnrolmentStatus.APPROVED), None)
    if row is None:
        return False
    settings = get_settings()
    # A key enrolled before the hub switched to NVFLARE is registered on no net the hub runs now.
    if row.fl_backend is FLBackend.FLOWER and settings.FL_BACKEND is FLBackend.FLOWER:
        for endpoint in settings.NET_ENDPOINTS.values():
            http_delete(f"{endpoint}/supernode_keys/{fl_name}", timeout=_KEY_CALL_TIMEOUT_SECONDS)
    row.status = FLEnrolmentStatus.SUPERSEDED
    db.add(row)
    _audit(trust, row, TrustAuditAction.FL_ENROLMENT_REVOKED, user_id, db)
    return True


def revoke(trust: Trust, user_id: UUID, db: Session) -> None:
    """Revoke the trust's approved enrolment.

    Raises:
        HTTPException: 404 if the trust has no approved enrolment; 502 if a net did not unregister the
            key, in which case the enrolment stays APPROVED and the revoke can be repeated.
    """
    fl_name = _slot_name(trust.id, db)
    try:
        revoked = withdraw(trust, fl_name, user_id, db)
    except httpx.HTTPError as e:
        db.rollback()
        logger.error(f"Revoking the FL enrolment of trust {trust.name} failed: {type(e).__name__}")
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY, "An FL net did not unregister the key; nothing was revoked."
        ) from e
    if not revoked:
        db.rollback()
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This trust has no approved FL enrolment.")
    db.commit()
    logger.info(f"User {user_id} revoked the FL enrolment of trust {trust.name}")


def push_flower_keys(endpoint: str, db: Session) -> None:
    """Register every APPROVED Flower key on one net again, so a SuperLink whose key volume was rebuilt heals.

    Best effort: a key that does not go through (a net without a supervisor answers 503) never fails
    the job; it leaves that one trust unable to join, which the run reports.
    """
    keys = db.exec(
        select(FLKitSlot.slot_name, FLEnrolment.public_material)
        .join(FLEnrolment, col(FLEnrolment.trust_id) == col(FLKitSlot.assigned_to_trust_id))
        .where(FLEnrolment.status == FLEnrolmentStatus.APPROVED)
        .where(FLEnrolment.fl_backend == FLBackend.FLOWER)
    ).all()
    for fl_name, public_key in keys:
        try:
            _put_key(endpoint, fl_name, public_key)
        except httpx.HTTPError as e:
            logger.warning(f"Could not register the FL key of {fl_name} at {endpoint}: {type(e).__name__}")
