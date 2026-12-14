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

"""Integration coverage of ``submit_cohort_query``, against real Postgres.

The caller names a project and sends SQL; the hub creates the ``Queries`` row itself, so there is no
query id to point at another project's row. A mocked session cannot show what was written: only a real
database shows that the new row belongs to the caller's project, that the tasks carry its SQL, and
that a project the caller cannot modify gains no row and no ``TrustTask``.
"""

from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlmodel import Session, select

from flip_api.cohort_services.submit_cohort_query import submit_cohort_query
from flip_api.db.models.main_models import Queries, TrustTask
from flip_api.domain.schemas.cohort import CohortQueryInput
from flip_api.domain.schemas.status import ProjectStatus

# The projects are imaging projects (the project_factory default), so their cohorts have to
# project accession_id or submission refuses them (FLIP#1071).
SQL = "SELECT accession_id, person_id FROM omop.image_occurrence"


@pytest.fixture
def own_project(session: Session, project_factory):
    """A project the caller owns — ``can_modify_project`` passes on ownership alone."""
    owner_id = uuid4()
    project = project_factory.build(owner_id=owner_id, deleted=False, status=ProjectStatus.UNSTAGED)
    session.add(project)
    session.commit()

    return owner_id, project


@pytest.fixture
def other_project(session: Session, project_factory):
    """A project the caller has nothing to do with."""
    project = project_factory.build(owner_id=uuid4(), deleted=False, status=ProjectStatus.UNSTAGED)
    session.add(project)
    session.commit()

    return project


def test_cannot_submit_a_query_to_another_project(session: Session, own_project, other_project, trust_factory):
    """Owner of project A, naming project B → refused, and B gains no query and no task."""
    owner_id, _ = own_project
    session.add(trust_factory.build())
    session.commit()

    payload = CohortQueryInput(name="poison", query=SQL, projectId=other_project.id)

    with pytest.raises(HTTPException) as exc_info:
        submit_cohort_query(payload, session, owner_id)

    assert exc_info.value.status_code == 403

    session.expire_all()
    assert session.exec(select(Queries).where(Queries.project_id == other_project.id)).all() == []
    assert session.exec(select(TrustTask)).all() == []


def test_saves_the_query_on_the_callers_project_and_dispatches_its_sql(session: Session, own_project, trust_factory):
    """Positive control: the caller's own project gains the query, and every task carries its SQL."""
    owner_id, project = own_project
    trust = trust_factory.build()
    session.add(trust)
    session.commit()

    result = submit_cohort_query(CohortQueryInput(name="mine", query=SQL, projectId=project.id), session, owner_id)

    session.expire_all()
    saved = session.get(Queries, result.query_id)
    assert saved is not None
    assert saved.project_id == project.id
    assert saved.query == SQL
    assert saved.created_by == owner_id

    # `trust` is in conftest's _PRESERVED_TABLES, so other files' rows persist and the submit fans
    # out to all of them. Filter by this query's id — those tasks are unambiguously ours.
    tasks = session.exec(select(TrustTask).where(TrustTask.query_id == result.query_id)).all()
    assert trust.id in {t.trust_id for t in tasks}
    assert trust.id in saved.queried_trust_ids
    for task in tasks:
        assert SQL in task.payload
