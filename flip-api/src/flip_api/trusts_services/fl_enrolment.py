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
"""FL enrolment routes (FLIP#1851): the trust's own (trust API key) and the admins' (bearer token).

A trust posts the public half of an FL key it made itself and polls for the decision. A hub admin
approves it against the fingerprint the trust's operator reads out; the trust's own Trust Admin can
see where it stands.
"""

from uuid import UUID

from fastapi import APIRouter, Body, Depends, HTTPException, Path, Request, status
from fastapi.security import HTTPAuthorizationCredentials
from sqlmodel import Session

from flip_api.auth.access_manager import authenticate_trust
from flip_api.auth.auth_utils import has_permissions, has_trust_permissions
from flip_api.auth.dependencies import security, verify_token
from flip_api.auth.identity import IdentityProvider, get_identity_provider
from flip_api.db.database import get_session
from flip_api.db.models.main_models import Trust
from flip_api.db.models.user_models import PermissionRef
from flip_api.domain.schemas.trusts import (
    FLEnrolmentApproval,
    FLEnrolmentForTrust,
    FLEnrolmentRequest,
    FLEnrolmentState,
)
from flip_api.trusts_services.services import fl_enrolment
from flip_api.utils.logger import logger
from flip_api.utils.rate_limiter import limiter

router = APIRouter(prefix="/trust", tags=["trusts_services"])


# --- The trust: authenticated with its own API key, like the task poll. ---


@router.post(
    "/fl-enrolment",
    summary="The authenticated trust asks to enrol an FL key it made itself.",
    response_model=FLEnrolmentForTrust,
)
@limiter.limit("30/minute")
def request_fl_enrolment(
    request: Request,
    body: FLEnrolmentRequest = Body(...),
    db: Session = Depends(get_session),
    authenticated_trust: Trust = Depends(authenticate_trust),
) -> FLEnrolmentForTrust:
    """Record the request, or return the one already made for this key. A valid NVFLARE renewal is approved at once.

    Raises:
        HTTPException: 409 if the trust has no FL kit slot; 422 for malformed material or another backend
            than the hub's; 503 if the signer is needed and not available.
    """
    return fl_enrolment.for_trust(fl_enrolment.request_enrolment(authenticated_trust, body, db), db)


@router.get(
    "/fl-enrolment",
    summary="The authenticated trust's latest FL enrolment request.",
    response_model=FLEnrolmentForTrust,
)
@limiter.limit("30/minute")
def get_own_fl_enrolment(
    request: Request,
    db: Session = Depends(get_session),
    authenticated_trust: Trust = Depends(authenticate_trust),
) -> FLEnrolmentForTrust:
    """The trust's newest request that nothing has replaced, with its certificates once approved.

    Raises:
        HTTPException: 404 if the trust has made no request; 503 if the signer is needed and not available.
    """
    row = fl_enrolment.latest_for_trust(authenticated_trust.id, db)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This trust has no FL enrolment request.")
    return fl_enrolment.for_trust(row, db)


# --- The admins. ---


def _trust(trust_id: UUID, user_id: UUID, db: Session, *, trust_admin: bool = False) -> Trust:
    """The trust, if the caller is a hub admin or, where ``trust_admin`` allows it, the trust's own Trust Admin.

    Raises:
        HTTPException: 404 if the trust does not exist; 403 for any other caller.
    """
    trust = db.get(Trust, trust_id)
    if trust is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Trust {trust_id} not found")
    if not (
        has_permissions(user_id, [PermissionRef.CAN_ACCESS_ADMIN_PANEL], db)
        or (trust_admin and has_trust_permissions(user_id, [PermissionRef.CAN_MANAGE_TRUST_KIT], trust_id, db))
    ):
        logger.error(f"User {user_id} may not manage the FL enrolment of trust {trust_id}")
        raise HTTPException(status.HTTP_403_FORBIDDEN, "You may not manage this trust's FL enrolment.")
    return trust


@router.get(
    "/{trust_id}/fl-enrolment",
    summary="A trust's FL enrolment: the key in use and a request awaiting a decision.",
    response_model=FLEnrolmentState,
)
def get_fl_enrolment(
    trust_id: UUID = Path(..., description="The trust."),
    db: Session = Depends(get_session),
    user_id: UUID = Depends(verify_token),
    idp: IdentityProvider = Depends(get_identity_provider),
) -> FLEnrolmentState:
    """Where the trust's enrolment stands, for its card.

    Raises:
        HTTPException: 404 if the trust does not exist; 403 unless the caller is a hub admin or its Trust Admin.
    """
    trust = _trust(trust_id, user_id, db, trust_admin=True)
    return fl_enrolment.state_for_admin(trust.id, user_id, db, idp)


@router.post(
    "/{trust_id}/fl-enrolment/{enrolment_id}/approve",
    summary="Approve a trust's FL enrolment request against its key's fingerprint.",
    status_code=status.HTTP_204_NO_CONTENT,
)
def approve_fl_enrolment(
    trust_id: UUID = Path(..., description="The trust."),
    enrolment_id: UUID = Path(..., description="The PENDING request."),
    body: FLEnrolmentApproval = Body(...),
    db: Session = Depends(get_session),
    user_id: UUID = Depends(verify_token),
    credentials: HTTPAuthorizationCredentials = Depends(security),
) -> None:
    """Admit the key on every FL net, or on none.

    Raises:
        HTTPException: 404/403 as above (hub admins only); 400 if the fingerprint is not the request's; 409 unless
            it is PENDING; 503 if the FL signer is not available; 403 if it does not accept the caller as an
            approver; 502 if a net refuses. On any of them nothing
            is approved.
    """
    trust = _trust(trust_id, user_id, db)
    # The signer verifies the approving admin's own token; it is passed on and never stored or logged.
    fl_enrolment.approve(trust, enrolment_id, body.fingerprint, user_id, credentials.credentials, db)


@router.post(
    "/{trust_id}/fl-enrolment/{enrolment_id}/reject",
    summary="Reject a trust's FL enrolment request.",
    status_code=status.HTTP_204_NO_CONTENT,
)
def reject_fl_enrolment(
    trust_id: UUID = Path(..., description="The trust."),
    enrolment_id: UUID = Path(..., description="The PENDING request."),
    db: Session = Depends(get_session),
    user_id: UUID = Depends(verify_token),
) -> None:
    """Turn the request down; the trust's key in use, if any, is untouched.

    Raises:
        HTTPException: 404/403 as above (hub admins only); 409 unless it is PENDING.
    """
    trust = _trust(trust_id, user_id, db)
    fl_enrolment.reject(trust, enrolment_id, user_id, db)


@router.delete(
    "/{trust_id}/fl-enrolment",
    summary="Revoke a trust's approved FL enrolment.",
    status_code=status.HTTP_204_NO_CONTENT,
)
def revoke_fl_enrolment(
    trust_id: UUID = Path(..., description="The trust."),
    db: Session = Depends(get_session),
    user_id: UUID = Depends(verify_token),
) -> None:
    """Flower: unregister the key on every net. NVFLARE: stop renewing; the certificate lives until it expires.

    Raises:
        HTTPException: 404/403 as above (hub admins only); 404 if nothing is approved; 502 if a net did not
            unregister the key, in which case nothing is revoked.
    """
    trust = _trust(trust_id, user_id, db)
    fl_enrolment.revoke(trust, user_id, db)
