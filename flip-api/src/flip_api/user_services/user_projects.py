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

from fastapi import APIRouter, Depends, HTTPException, status
from sqlmodel import Session, col, delete, or_, select

from flip_api.auth.auth_utils import has_permissions
from flip_api.auth.dependencies import verify_token
from flip_api.db.database import get_session
from flip_api.db.models.main_models import Projects, ProjectUserAccess
from flip_api.db.models.user_models import PermissionRef, UsersAudit
from flip_api.domain.schemas.status import ProjectStatus
from flip_api.domain.schemas.users import IUserProject
from flip_api.utils.logger import logger

router = APIRouter(prefix="/users", tags=["user_services"])


def _has_trust_imaging(project: Projects) -> bool:
    """Whether trusts may hold an XNAT project, with the project's members in it, for this project.

    Args:
        project (Projects): The project.

    Returns:
        bool: True for an approved project with an imaging stage.
    """
    return project.has_imaging and project.status == ProjectStatus.APPROVED


def _require_user_manager(token_id: UUID, db: Session) -> None:
    """Refuse a caller who cannot manage users.

    Args:
        token_id (UUID): ID of the authenticated user.
        db (Session): The database session.

    Raises:
        HTTPException: 403 if the caller lacks CAN_MANAGE_USERS.
    """
    if not has_permissions(token_id, [PermissionRef.CAN_MANAGE_USERS], db):
        logger.error(f"User with ID: {token_id} was unable to manage users")
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=f"User with ID: {token_id} was unable to manage users"
        )


@router.get("/{user_id}/projects", response_model=list[IUserProject])
def get_user_projects(
    user_id: UUID,
    db: Session = Depends(get_session),
    token_id: UUID = Depends(verify_token),
) -> list[IUserProject]:
    """
    List the live projects a user owns or is a member of, by name.

    Args:
        user_id (UUID): The user whose projects to list.
        db (Session): The database session.
        token_id (UUID): ID of the authenticated user.

    Returns:
        list[IUserProject]: One entry per project, with its status and whether the user owns it.

    Raises:
        HTTPException: 403 if the caller lacks CAN_MANAGE_USERS.
    """
    _require_user_manager(token_id, db)

    member_of = select(ProjectUserAccess.project_id).where(ProjectUserAccess.user_id == user_id)
    projects = db.exec(
        select(Projects)
        .where(col(Projects.deleted).is_(False), or_(Projects.owner_id == user_id, col(Projects.id).in_(member_of)))
        .order_by(col(Projects.name), col(Projects.id))
    ).all()

    return [
        IUserProject(
            id=project.id,
            name=project.name,
            status=project.status,
            isOwner=project.owner_id == user_id,
            hasTrustImaging=_has_trust_imaging(project),
        )
        for project in projects
    ]


@router.delete("/{user_id}/projects/{project_id}", status_code=status.HTTP_204_NO_CONTENT, response_model=None)
def remove_user_from_project(
    user_id: UUID,
    project_id: UUID,
    db: Session = Depends(get_session),
    token_id: UUID = Depends(verify_token),
) -> None:
    """
    Take away a user's access to a project they are a member of, whatever the project's status.

    The project edit can only change members while the project is unstaged, so this is the one way to
    remove someone from a staged or approved project. The owner cannot be removed: a project always has one.

    This revokes hub access only. For an approved imaging project each trust added the members to its XNAT
    project at approval, and nothing here takes the user out of those: the audit row says so.

    Args:
        user_id (UUID): The user to remove.
        project_id (UUID): The project to remove them from.
        db (Session): The database session.
        token_id (UUID): ID of the authenticated user.

    Raises:
        HTTPException: 403 if the caller lacks CAN_MANAGE_USERS, 404 if there is no such live project or the
            user is not a member of it, 409 if the user owns the project.
    """
    _require_user_manager(token_id, db)

    project = db.get(Projects, project_id)
    if project is None or project.deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found.")
    if project.owner_id == user_id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The user owns this project and cannot be removed from it.",
        )

    removed = db.execute(
        delete(ProjectUserAccess).where(
            col(ProjectUserAccess.project_id) == project_id, col(ProjectUserAccess.user_id) == user_id
        )
    )
    if not removed.rowcount:  # type: ignore[attr-defined]
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="The user is not a member of this project.")

    db.add(
        UsersAudit(
            action=f"Removed from project {project.name} ({project_id})"
            + (" on the hub; XNAT access at the trusts not revoked" if _has_trust_imaging(project) else ""),
            user_id=user_id,
            modified_by_user_id=token_id,
        )
    )
    db.commit()
    logger.info(f"User {token_id} removed user {user_id} from project {project_id}")
