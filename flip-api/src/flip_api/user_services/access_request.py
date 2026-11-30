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

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func
from sqlmodel import Session, col, select

from flip_api.auth.auth_utils import has_permissions
from flip_api.auth.dependencies import verify_token
from flip_api.config import get_settings
from flip_api.db.database import get_engine, get_session
from flip_api.db.models.user_models import AccessRequest, PermissionRef
from flip_api.domain.interfaces.shared import (
    IAccessRequest,
    IAccessRequestRecord,
    IUpdateAccessRequestStatus,
)
from flip_api.domain.schemas.status import AccessRequestStatus
from flip_api.utils.constants import ACCESS_REQUEST_TEMPLATE_NAME
from flip_api.utils.email_sender import send_templated_email
from flip_api.utils.logger import logger
from flip_api.utils.paging_utils import IPagedData, PagingInfo, get_total_pages, paging_params

router = APIRouter(prefix="/users", tags=["user_services"])


def send_access_request_summary(db: Session) -> int:
    """Email the admin one summary of the pending requests no summary has covered yet (#2135).

    Sends nothing when there are none. The email carries only the count: names, addresses and
    reasons come from an unauthenticated form and stay in the Access Requests queue. Requests are
    marked ``email_notified`` only after the send succeeds, so a failed day is retried the next.

    Args:
        db (Session): Database session; committed when a summary is sent.

    Returns:
        int: How many requests the summary covered (0 when nothing was sent).
    """
    new_requests = db.exec(
        select(AccessRequest).where(
            AccessRequest.status == AccessRequestStatus.PENDING, col(AccessRequest.email_notified).is_(False)
        )
    ).all()
    if not new_requests:
        return 0

    send_templated_email(
        recipient=get_settings().AWS_SES_ADMIN_EMAIL_ADDRESS,
        template_name=ACCESS_REQUEST_TEMPLATE_NAME,
        template_data={"count": len(new_requests)},
    )
    now = datetime.utcnow()
    for access_request in new_requests:
        access_request.email_notified = True
        access_request.updated_at = now
        db.add(access_request)
    db.commit()
    return len(new_requests)


def send_access_request_summary_scheduled_task() -> None:
    """Scheduler entry point: run ``send_access_request_summary``, logging rather than raising on failure."""
    try:
        with Session(get_engine()) as db:
            count = send_access_request_summary(db)
        if count:
            logger.info(f"Access request summary sent to admin covering {count} request(s)")
    except Exception:
        logger.exception("Error sending the daily access request summary")


# [#114] ✅  [#699] the request is stored here; the admin hears of it in the daily summary (#2135)
@router.post("/access", status_code=status.HTTP_204_NO_CONTENT, response_model=None)
def request_access(request: IAccessRequest, db: Session = Depends(get_session)) -> None:
    """Record a platform access request.

    Nothing is emailed here: the admin hears of new requests in one daily summary
    (``send_access_request_summary``), so however many requests arrive, at most one
    admin email a day goes out (#2135).

    A repeat from an address that already has a pending request gets the same 204 but
    stores nothing (#2129).

    Args:
        request (IAccessRequest): The access request details.
        db (Session): The database session.

    Returns:
        None

    Raises:
        HTTPException: 500 if the access request cannot be persisted.
    """
    logger.info("Received access request")

    pending_id = db.exec(
        select(AccessRequest.id).where(
            func.lower(AccessRequest.email) == request.email.lower(),
            AccessRequest.status == AccessRequestStatus.PENDING,
        )
    ).first()
    if pending_id is not None:
        logger.info(f"Access request {pending_id} is already pending for this address; ignoring the repeat")
        return

    access_request = AccessRequest(
        email=request.email,
        full_name=request.full_name,
        reason_for_access=request.reason_for_access,
    )
    try:
        db.add(access_request)
        db.commit()
    except Exception as e:
        db.rollback()
        logger.exception("Failed to persist access request")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to record access request. Please try again later.",
        ) from e


@router.get(
    "/access",
    summary="List access requests",
    description="List platform access requests with pagination. Requires CAN_MANAGE_USERS permission.",
    response_model=IPagedData[IAccessRequestRecord],
    status_code=status.HTTP_200_OK,
)
def list_access_requests(
    paging_info: PagingInfo = Depends(paging_params),
    status_filter: AccessRequestStatus | None = Query(default=None, alias="status"),
    db: Session = Depends(get_session),
    token_id: UUID = Depends(verify_token),
) -> IPagedData[IAccessRequestRecord]:
    """List access requests for administrator triage, newest first.

    Args:
        paging_info (PagingInfo): The page requested.
        status_filter (AccessRequestStatus | None): Optional ``status`` query param to
            return only requests in that lifecycle state (e.g. only ``PENDING``).
        db (Session): The database session.
        token_id (UUID): ID of the authenticated user making the request.

    Returns:
        IPagedData[IAccessRequestRecord]: Paginated access requests, newest first.

    Raises:
        HTTPException: 403 if the caller lacks ``CAN_MANAGE_USERS``; 500 on database error.
    """
    if not has_permissions(token_id, [PermissionRef.CAN_MANAGE_USERS], db):
        logger.error(f"User with ID: {token_id} attempted to list access requests without permission")
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not authorised to manage access requests")

    try:
        count_stmt = select(func.count()).select_from(AccessRequest)
        data_stmt = select(AccessRequest).order_by(col(AccessRequest.created_at).desc())
        if status_filter is not None:
            count_stmt = count_stmt.where(AccessRequest.status == status_filter)
            data_stmt = data_stmt.where(AccessRequest.status == status_filter)

        total_records = db.exec(count_stmt).one_or_none() or 0
        rows = db.exec(data_stmt.offset(paging_info.offset).limit(paging_info.page_size)).all()

        return IPagedData(
            page=paging_info.page_number,
            page_size=paging_info.page_size,
            total_pages=get_total_pages(total_records, paging_info.page_size),
            total_records=total_records,
            data=[IAccessRequestRecord.model_validate(row) for row in rows],
        )  # type: ignore[call-arg]
    except Exception as e:
        logger.exception("Error listing access requests")
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Internal server error") from e


@router.patch(
    "/access/{access_request_id}",
    summary="Update an access request's status",
    description="Enroll or dismiss an access request. Requires CAN_MANAGE_USERS permission.",
    response_model=IAccessRequestRecord,
    status_code=status.HTTP_200_OK,
)
def update_access_request_status(
    access_request_id: UUID,
    update: IUpdateAccessRequestStatus,
    db: Session = Depends(get_session),
    token_id: UUID = Depends(verify_token),
) -> AccessRequest:
    """Set an access request's lifecycle status (e.g. ENROLLED / DISMISSED).

    Records the acting administrator on the row so triage is auditable. Enrolment
    itself (creating the Cognito user) is a separate step handled by the register-user
    flow; this endpoint only moves the request's status once that has been decided.

    Args:
        access_request_id (UUID): ID of the access request to update.
        update (IUpdateAccessRequestStatus): The new lifecycle status.
        db (Session): The database session.
        token_id (UUID): ID of the authenticated administrator making the request.

    Returns:
        AccessRequest: The updated access request (serialised as IAccessRequestRecord).

    Raises:
        HTTPException: 403 without ``CAN_MANAGE_USERS``; 404 if the request does not exist;
            500 on database error.
    """
    if not has_permissions(token_id, [PermissionRef.CAN_MANAGE_USERS], db):
        logger.error(f"User with ID: {token_id} attempted to update an access request without permission")
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not authorised to manage access requests")

    try:
        access_request = db.get(AccessRequest, access_request_id)
        if access_request is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Access request not found")

        access_request.status = update.status
        access_request.handled_by_user_id = token_id
        access_request.updated_at = datetime.utcnow()
        db.add(access_request)
        db.commit()
        db.refresh(access_request)
        return access_request
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        logger.exception(f"Error updating access request {access_request_id}")
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Internal server error") from e
