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

"""The Admin Users project list and removing a member, against real tables."""

from uuid import uuid4

import pytest
from fastapi import HTTPException, status
from sqlmodel import select

from flip_api.db.models.main_models import ProjectUserAccess
from flip_api.db.models.user_models import RoleRef, UserRole, UsersAudit
from flip_api.domain.schemas.status import ProjectStatus
from flip_api.user_services.user_projects import get_user_projects, remove_user_from_project


@pytest.fixture
def admin_id(session):
    admin = uuid4()
    session.add(UserRole(user_id=admin, role_id=RoleRef.ADMIN.value))
    session.commit()
    return admin


@pytest.fixture
def researcher_id(session):
    researcher = uuid4()
    session.add(UserRole(user_id=researcher, role_id=RoleRef.RESEARCHER.value))
    session.commit()
    return researcher


def _project(session, project_factory, *, member=None, **fields):
    project = project_factory.build(deleted=False, **fields)
    session.add(project)
    session.flush()
    if member:
        session.add(ProjectUserAccess(project_id=project.id, user_id=member))
    session.commit()
    return project


def test_lists_owned_and_member_projects_by_name(session, project_factory, admin_id, researcher_id):
    owned = _project(
        session,
        project_factory,
        name="B owned",
        owner_id=researcher_id,
        member=researcher_id,
        status=ProjectStatus.UNSTAGED,
        has_imaging=True,
    )
    joined = _project(
        session,
        project_factory,
        name="A joined",
        owner_id=uuid4(),
        member=researcher_id,
        status=ProjectStatus.APPROVED,
        has_imaging=True,
    )
    _project(session, project_factory, name="Someone else's", owner_id=uuid4())
    deleted = _project(session, project_factory, name="Deleted", owner_id=uuid4(), member=researcher_id)
    deleted.deleted = True
    session.add(deleted)
    session.commit()

    projects = get_user_projects(researcher_id, session, admin_id)

    assert [(p.id, p.name, p.is_owner) for p in projects] == [
        (joined.id, "A joined", False),
        (owned.id, "B owned", True),
    ]
    assert projects[0].status == ProjectStatus.APPROVED
    assert [p.has_trust_imaging for p in projects] == [True, False]


def test_listing_needs_can_manage_users(session, researcher_id):
    with pytest.raises(HTTPException) as exc:
        get_user_projects(researcher_id, session, researcher_id)

    assert exc.value.status_code == status.HTTP_403_FORBIDDEN


@pytest.mark.parametrize("project_status", list(ProjectStatus))
def test_removes_a_member_at_any_project_status(session, project_factory, admin_id, researcher_id, project_status):
    project = _project(
        session,
        project_factory,
        name="Spleen study",
        owner_id=uuid4(),
        member=researcher_id,
        status=project_status,
        has_imaging=False,
    )
    other = _project(session, project_factory, owner_id=uuid4(), member=researcher_id)

    remove_user_from_project(researcher_id, project.id, session, admin_id)

    left = session.exec(select(ProjectUserAccess.project_id).where(ProjectUserAccess.user_id == researcher_id)).all()
    assert left == [other.id]
    audit = session.exec(select(UsersAudit).where(UsersAudit.user_id == researcher_id)).one()
    assert audit.action == f"Removed from project Spleen study ({project.id})"
    assert audit.modified_by_user_id == admin_id


def test_refuses_to_remove_the_owner(session, project_factory, admin_id, researcher_id):
    project = _project(session, project_factory, owner_id=researcher_id, member=researcher_id)

    with pytest.raises(HTTPException) as exc:
        remove_user_from_project(researcher_id, project.id, session, admin_id)

    assert exc.value.status_code == status.HTTP_409_CONFLICT
    assert session.exec(select(ProjectUserAccess).where(ProjectUserAccess.user_id == researcher_id)).one()


def test_removing_needs_can_manage_users(session, project_factory, researcher_id):
    project = _project(session, project_factory, owner_id=uuid4(), member=researcher_id)

    with pytest.raises(HTTPException) as exc:
        remove_user_from_project(researcher_id, project.id, session, researcher_id)

    assert exc.value.status_code == status.HTTP_403_FORBIDDEN
    assert session.exec(select(ProjectUserAccess).where(ProjectUserAccess.user_id == researcher_id)).one()


def test_not_found_for_a_deleted_project_or_a_non_member(session, project_factory, admin_id, researcher_id):
    deleted = project_factory.build(deleted=True, owner_id=uuid4())
    session.add(deleted)
    session.commit()
    not_joined = _project(session, project_factory, owner_id=uuid4())

    for project_id in (deleted.id, not_joined.id, uuid4()):
        with pytest.raises(HTTPException) as exc:
            remove_user_from_project(researcher_id, project_id, session, admin_id)
        assert exc.value.status_code == status.HTTP_404_NOT_FOUND

    assert session.exec(select(UsersAudit)).all() == []


def test_audit_says_xnat_access_stays_for_an_approved_imaging_project(
    session, project_factory, admin_id, researcher_id
):
    project = _project(
        session,
        project_factory,
        name="Spleen study",
        owner_id=uuid4(),
        member=researcher_id,
        status=ProjectStatus.APPROVED,
        has_imaging=True,
    )

    remove_user_from_project(researcher_id, project.id, session, admin_id)

    audit = session.exec(select(UsersAudit).where(UsersAudit.user_id == researcher_id)).one()
    assert audit.action.endswith("on the hub; XNAT access at the trusts not revoked")
