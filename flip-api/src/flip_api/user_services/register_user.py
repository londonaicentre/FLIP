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

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlmodel import Session

from flip_api.auth.auth_utils import has_permissions
from flip_api.auth.dependencies import verify_token
from flip_api.auth.identity import IdentityProvider, get_identity_provider
from flip_api.db.database import get_session
from flip_api.db.models.user_models import PermissionRef, UserProfile, UsersAudit
from flip_api.domain.interfaces.user import IRegisterUser, IRegisterUserDto, IRoles, IUserResponse
from flip_api.user_services.delete_user import delete_user
from flip_api.user_services.set_user_roles import set_user_roles
from flip_api.user_services.trust_admin_grants import resolve_role_grants
from flip_api.utils.logger import logger
from flip_api.utils.user_roles import get_all_roles, validate_roles

router = APIRouter(prefix="/users", tags=["user_services"])


def _rollback_cognito_on_audit_failure(idp: IdentityProvider, email: str, original_err: Exception) -> None:
    """Delete the just-created identity-provider user after a failed audit-row write.

    The audit commit owns the failure path; this helper just attempts the
    Cognito-side rollback and translates a rollback failure into the more
    explicit "manual cleanup required" 500. Callers handle the post-rollback
    "Please try again" 500 themselves so the success-path 500 stays at the
    main call site.

    Mirrors the ``_rollback_after_role_failure`` pattern in
    below so the two rollback shapes look the same.

    Args:
        idp: The identity provider the user was created in.
        email: Email of the user to delete (the username).
        original_err: The audit-write exception, chained as ``__cause__`` if
            this helper raises so the operator sees the original trigger.

    Raises:
        HTTPException: 500 with a "manual cleanup required" detail iff the
            ``delete_user`` call itself fails. A successful rollback
            returns cleanly; the caller then raises the "Please try again"
            500.
    """
    try:
        idp.delete_user(email)
    except Exception:
        logger.exception(
            f"Failed to roll back identity-provider user {email} after audit-write failure; manual cleanup required."
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                "Failed to register user; rollback also failed. Manual cleanup of the identity-provider user required."
            ),
        ) from original_err


def _create_user(user_data: IRegisterUser, db: Session, token_id: UUID, idp: IdentityProvider) -> IUserResponse:
    """
    Create the user in the identity provider and record their profile.

    The identity provider is the source of truth for user identity; we do not mirror users
    in a local table. Roles are assigned afterwards, by ``register_user``. Writes a ``UsersAudit``
    row keyed by the new user's id on success.

    Args:
        user_data (IRegisterUser): The user data to register (email + roles).
        db (Session): The database session.
        token_id (UUID): ID of the authenticated user making the request.
        idp (IdentityProvider): The configured identity provider.

    Returns:
        IUserResponse: Created user data including the new Cognito sub.

    Raises:
        HTTPException: If the user does not have permission to register a
        user, if the email is already registered, or if the identity provider
        rejects the create.
    """
    # Check permissions
    if not has_permissions(token_id, [PermissionRef.CAN_MANAGE_USERS], db):
        logger.error(f"User with ID: {token_id} attempted to register a user without permission")
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=f"User with ID: {token_id} was unable to register a user"
        )

    # Validate roles — before the identity-provider user exists, so a malformed Trust Admin request
    # (FLIP#1258) is a 400 here rather than a created-then-rolled-back user.
    available_roles = get_all_roles(db)
    validate_roles(user_data.roles, available_roles)
    resolve_role_grants(user_data.roles, user_data.trust_id, db)

    # Create the user in the identity provider (it sends the invitation)
    user_id = idp.create_user(user_data.email)

    # Store FLIP-owned profile data and audit the registration. The
    # identity provider remains the source of truth for authentication identity.
    try:
        db.add(
            UserProfile(
                user_id=user_id,
                name=user_data.name,
                organisation=user_data.organisation,
            )
        )
        db.add(UsersAudit(action="Registered user", user_id=user_id, modified_by_user_id=token_id))
        db.commit()
    except Exception as audit_err:
        db.rollback()
        logger.exception(f"Error writing audit row for new user {user_data.email}")
        # Cognito accepted the user before the audit-row write failed.
        # Roll the Cognito side back so the next retry doesn't hit
        # UsernameExistsException; the helper raises its own 500 (with a
        # distinct detail) if the rollback itself fails, otherwise we
        # fall through to the retryable "Please try again" 500.
        _rollback_cognito_on_audit_failure(idp, user_data.email, audit_err)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to register user. Please try again.",
        ) from audit_err

    return IUserResponse(
        email=user_data.email,
        name=user_data.name,
        organisation=user_data.organisation,
        roles=user_data.roles,
        trust_id=user_data.trust_id,
        user_id=user_id,
    )  # type: ignore[call-arg]


# A 404 from set_user_roles immediately after admin_create_user is Cognito's
# ListUsers (sub-filter) propagation lag — the user definitely exists, we
# just created it. Treating it as definitive would tear down a valid
# registration. A 503 is the same shape (transient Cognito read failure).
_TRANSIENT_ROLE_ASSIGNMENT_STATUSES = (
    status.HTTP_404_NOT_FOUND,
    status.HTTP_503_SERVICE_UNAVAILABLE,
)


def _rollback_after_role_failure(
    *,
    user_id: UUID,
    user_email: str,
    request: Request,
    db: Session,
    token_id: UUID,
    idp: IdentityProvider,
) -> "HTTPException":
    """Roll back a just-registered Cognito user after role assignment failed definitively.

    Returns the ``HTTPException`` to raise at the call site (chained ``from
    role_err``). If ``delete_user`` raises, builds a detail that includes
    *both* failures so the operator can see why the rollback broke — a
    plain ``except Exception`` would discard a rollback ``HTTPException``'s
    own detail.

    Args:
        user_id (UUID): Cognito sub of the just-registered user.
        user_email (str): Email of the user, for forensic logging.
        request (Request): FastAPI request, forwarded to ``delete_user``.
        db (Session): Database session.
        token_id (UUID): Authenticated caller's id.
        idp (IdentityProvider): The configured identity provider.

    Returns:
        HTTPException: 500 to raise from the caller.
    """
    logger.exception(f"Failed to set user roles for user {user_id}; rolling back")
    try:
        delete_user(user_id=user_id, request=request, db=db, token_id=token_id, idp=idp)
    except Exception as rollback_err:
        # For HTTPException, prefer `.detail` (the operator-facing message);
        # for any other exception, str() is the closest equivalent. Catching
        # both here keeps the rollback-detail extraction in one place.
        rollback_detail = rollback_err.detail if isinstance(rollback_err, HTTPException) else str(rollback_err)
        logger.exception(
            f"Failed to roll back user {user_id} ({user_email}) after role assignment "
            f"failure; manual cleanup of Cognito + user_role required."
        )
        return HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                f"Failed to set user roles for user {user_id}; rollback also failed "
                f"({rollback_detail}). Manual cleanup required."
            ),
        )

    return HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail=f"Failed to set user roles for user {user_id}. User has been deleted.",
    )


@router.post("", response_model=IRegisterUserDto, status_code=status.HTTP_201_CREATED)
def register_user(
    request: Request,
    user_data: IRegisterUser,
    db: Session = Depends(get_session),
    token_id: UUID = Depends(verify_token),
    idp: IdentityProvider = Depends(get_identity_provider),
) -> IRegisterUserDto:
    """
    Register a new user and assign roles.

    Two-phase: register the Cognito user, then assign roles. If role
    assignment fails *definitively* (4xx other than 404, or unexpected
    Exception), the Cognito user is rolled back via ``delete_user``. If
    role assignment fails *transiently* (HTTP 503, or HTTP 404 — Cognito
    ListUsers propagation lag immediately after admin_create_user) the
    rollback is skipped: the user has been registered and the operator
    (or a retry) can complete role assignment later. This avoids
    destroying valid registrations on a transient Cognito blip.

    Args:
        request (Request): The FastAPI request object.
        user_data (IRegisterUser): The user data to register, including email and roles.
        db (Session): The database session.
        token_id (UUID): The ID of the current user making the request.
        idp (IdentityProvider): The configured identity provider.

    Returns:
        IRegisterUserDto: A DTO with the new user's id, email, and roles.

    Raises:
        HTTPException: If an error occurs during registration or role assignment.
    """
    try:
        logger.info(f"Registering user: {user_data.email}")

        register_response = _create_user(user_data, db, token_id, idp)

        user_id = register_response.user_id
        roles = IRoles(roles=register_response.roles, trust_id=register_response.trust_id)  # type: ignore[call-arg]

        logger.info(f"Setting roles for user {user_id}: {roles}")

        try:
            set_roles_response = set_user_roles(user_id=user_id, roles_data=roles, db=db, token_id=token_id, idp=idp)
            logger.info(f"Roles set successfully for user {user_id}: {set_roles_response}")

        except Exception as role_err:
            # Transient Cognito read failures (HTTP 404/503 from set_user_roles)
            # must NOT trigger the rollback — the user definitely exists, we
            # just created it. Re-raise so the caller can retry.
            if isinstance(role_err, HTTPException) and role_err.status_code in _TRANSIENT_ROLE_ASSIGNMENT_STATUSES:
                logger.warning(
                    f"Role assignment for user {user_id} could not be verified "
                    f"(transient Cognito read, status={role_err.status_code}); "
                    f"leaving user in place for retry."
                )
                raise

            raise _rollback_after_role_failure(
                user_id=user_id,
                user_email=user_data.email,
                request=request,
                db=db,
                token_id=token_id,
                idp=idp,
            ) from role_err

        logger.info(f"User {user_id} registered successfully with roles {roles}")

        return IRegisterUserDto(
            user_id=user_id,
            email=register_response.email,
            name=register_response.name,
            organisation=register_response.organisation,
            roles=register_response.roles,
            trust_id=register_response.trust_id,
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Error registering user")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to register user",
        ) from e
