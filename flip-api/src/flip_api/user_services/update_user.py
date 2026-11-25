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

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlmodel import Session

from flip_api.auth.auth_utils import has_permissions
from flip_api.auth.dependencies import verify_token
from flip_api.auth.identity import IdentityProvider, get_identity_provider
from flip_api.db.database import get_session
from flip_api.db.models.user_models import PermissionRef, UserProfile, UsersAudit
from flip_api.domain.interfaces.project import IUpdateXnatProfile
from flip_api.domain.schemas.users import UpdateUser, UpdateUserResponse
from flip_api.project_services.services.image_service import update_xnat_user_profile
from flip_api.utils.logger import logger

router = APIRouter(prefix="/users", tags=["user_services"])


# [#114] ✅
@router.put(
    "/{user_id}",
    summary="Update user",
    description="Update a user's disabled status and profile details",
    response_model=UpdateUserResponse,
    response_model_exclude_none=True,
    status_code=status.HTTP_200_OK,
)
def update_user_endpoint(
    user_id: UUID,
    user_update: UpdateUser,
    request: Request,
    db: Session = Depends(get_session),
    token_id: UUID = Depends(verify_token),
    idp: IdentityProvider = Depends(get_identity_provider),
) -> UpdateUserResponse:
    """
    Update user details with disabled status

    Requires CAN_MANAGE_USERS permission

    Args:
        user_id (UUID): The ID of the user to update
        user_update (UpdateUser): The user fields to update
        request (Request): The FastAPI request object
        db (Session): The database session
        token_id (UUID): The ID of the token used for authentication
        idp (IdentityProvider): The configured identity provider

    Returns:
        UpdateUserResponse: The updated user fields

    Raises:
        HTTPException: If the user does not have permission to update a user, if the user is not found, if the
        caller tries to enable or disable their own account (409), or if there is an error updating the user in
        Cognito or the database.
    """
    try:
        # Check if user has permission to manage users
        if not has_permissions(token_id, [PermissionRef.CAN_MANAGE_USERS], db):
            logger.error(f"User with ID: {token_id} was unable to manage users")
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN, detail=f"User with ID: {token_id} was unable to manage users"
            )

        # A disabled admin's token can still pass in another process for up to a minute and must
        # not undo the disable; nor may an admin lock themselves out.
        if user_update.disabled is not None and user_id == token_id:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="You cannot enable or disable your own account; ask another admin to do it.",
            )

        # Look up the username (email). `get_username` raises 404 if the
        # sub is gone — propagate it directly via the outer HTTPException
        # re-raise.
        username = idp.get_username(user_id)

        if user_update.disabled is not None:
            # Update the user in the identity provider
            idp.set_enabled(username, not user_update.disabled)

            # Update XNAT user profile. If this fails after the Cognito mutation
            # has already landed, surface the partial state explicitly so the
            # operator can reconcile — otherwise the generic "Failed to update
            # user" catch-all is indistinguishable from "nothing happened".
            set_user_enabled_data = IUpdateXnatProfile(
                email=username,
                enabled=not user_update.disabled,
            )

            try:
                update_xnat_user_profile(set_user_enabled_data, db)
            except Exception as xnat_err:
                # Despite the name, ``update_xnat_user_profile`` does not call
                # XNAT directly — it enqueues one ``TrustTask`` per trust
                # (via ``db.add``) and then ``db.commit()``s. If that commit
                # fails mid-flight, the session has buffered TrustTask rows
                # that need rolling back so the next request on this session
                # doesn't inherit a poisoned transaction. (HTTP-to-XNAT
                # happens later, in the trust-poll worker pulling those
                # queued tasks.)
                db.rollback()
                logger.exception(
                    f"Identity-provider update succeeded for user_id={user_id} (initiated by {token_id}) "
                    f"but XNAT profile update failed; manual XNAT reconciliation required."
                )
                raise HTTPException(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    detail=(
                        "Identity-provider update succeeded but XNAT profile update failed; "
                        "user state partially updated — please verify and contact ops."
                    ),
                ) from xnat_err

        # Cognito + XNAT mutations succeeded; record the audit row. If the
        # audit commit fails, the user-visible state has already changed
        # (Cognito enable/disable + XNAT profile flip) — surface a 500 so
        # the operator knows reconciliation may be needed, and log enough
        # to do it. A retry is safe (admin_enable_user / admin_disable_user
        # are idempotent).
        profile_updated = user_update.name is not None or user_update.organisation is not None
        action = None
        if user_update.disabled is not None:
            action = "Disabled user" if user_update.disabled else "Enabled user"
        if profile_updated and action is None:
            action = "Updated user profile"
        elif profile_updated and action is not None:
            action = f"{action} and updated profile"

        try:
            if profile_updated:
                profile = db.get(UserProfile, user_id)
                if profile is None:
                    profile = UserProfile(user_id=user_id)
                if user_update.name is not None:
                    profile.name = user_update.name
                if user_update.organisation is not None:
                    profile.organisation = user_update.organisation
                profile.updated_at = datetime.utcnow()
                db.add(profile)

            db.add(
                UsersAudit(
                    action=action or "Updated user",
                    user_id=user_id,
                    modified_by_user_id=token_id,
                )
            )
            db.commit()
        except Exception as audit_err:
            db.rollback()
            logger.exception(
                f"{action} succeeded for user_id={user_id} "
                f"(initiated by {token_id}) but audit-row write failed; manual "
                f"audit-log reconciliation required."
            )
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=(f"{action} succeeded, but audit log write failed — please verify and contact ops."),
            ) from audit_err

        response = UpdateUserResponse(
            disabled=user_update.disabled,
            name=user_update.name,
            organisation=user_update.organisation,
        )
        logger.info(f"User updated successfully: {response}")
        return response

    except HTTPException:
        # Re-raise HTTP exceptions
        raise

    except Exception as e:
        logger.exception("Failed to update user")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to update user",
        ) from e
