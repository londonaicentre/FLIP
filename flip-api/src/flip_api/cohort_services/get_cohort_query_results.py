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

import json
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path
from fastapi.responses import JSONResponse
from sqlmodel import Session, col, select

from flip_api.auth.access_manager import can_access_cohort_query
from flip_api.auth.dependencies import verify_token
from flip_api.db.database import get_session
from flip_api.db.models.main_models import Queries, QueryStats, TrustTask
from flip_api.domain.schemas.cohort import OmopCohortResultsResponse
from flip_api.domain.schemas.private import COHORT_SERIES_NAMES
from flip_api.domain.schemas.status import TaskStatus, TaskType
from flip_api.utils.logger import logger

router = APIRouter(prefix="/cohort", tags=["cohort_services"])


def _failed_trust_ids(db: Session, query_id: UUID) -> list[str]:
    """Trusts whose latest ``COHORT_QUERY`` task for this query is FAILED.

    A task fails without a cohort result when the trust could not run the query at all (for
    example, it could not decrypt the request) or when stale-task recovery gives up on it, so
    the task state is the only record of it. Only the trust ids are returned: the failure's
    detail stays in the task row and the hub logs.

    Args:
        db (Session): Database session.
        query_id (UUID): The cohort query.

    Returns:
        list[str]: The failed trusts' ids.
    """
    rows = db.exec(
        select(TrustTask.trust_id, TrustTask.status)
        .where(TrustTask.task_type == TaskType.COHORT_QUERY)
        .where(TrustTask.query_id == query_id)
        .order_by(col(TrustTask.created_at))
    ).all()
    # Oldest first, so a trust's newest task is the one kept.
    latest = {trust_id: task_status for trust_id, task_status in rows}
    return [str(trust_id) for trust_id, task_status in latest.items() if task_status == TaskStatus.FAILED]


@router.get(
    "/{query_id}",
    response_model=OmopCohortResultsResponse,
    summary="Get cohort query results",
    description=(
        "Retrieve the aggregated results of a cohort query. Returns 202 while no trust has "
        "answered or failed yet, 200 once one has, and 404 only when the query id is unknown."
    ),
    responses={
        202: {"description": "Query exists but no trust has answered or failed yet."},
        404: {"description": "No cohort query exists with the supplied id."},
    },
)
def get_cohort_query_results(
    query_id: UUID = Path(..., description="Unique identifier of the cohort query"),
    db: Session = Depends(get_session),
    user_id: UUID = Depends(verify_token),
) -> OmopCohortResultsResponse | JSONResponse:
    """
    Retrieve the aggregated results of a cohort query.

    Cohort queries are async: the hub queues tasks for all trusts, each trust runs the query
    against its OMOP database and posts results back. Until the first trust responds or fails, the
    query has nothing to show. This endpoint distinguishes three states:

    * **200** — a trust has answered or failed: the stats so far, and the failed trusts.
    * **202** — query is known but every trust is still queued or running.
    * **404** — query id is unknown (or access-layer denies it).

    Args:
        query_id (UUID): Unique identifier of the cohort query.
        db (Session): Database session dependency.
        user_id (UUID): ID of the user making the request, obtained from authentication.

    Returns:
        OmopCohortResultsResponse | JSONResponse: Results (200) or a pending marker (202).
    """
    try:
        logger.info(f"Checking access for user: {user_id} to cohort query: {query_id}")

        if not can_access_cohort_query(user_id, query_id, db):
            logger.info(f"Access denied: User {user_id} attempted to access cohort query {query_id}")
            raise HTTPException(
                status_code=403, detail=f"User with ID: {user_id} is denied access to this cohort query"
            )

        # Step 1: does the query exist at all? Needed so we can distinguish "unknown id"
        # (404) from "known but pending" (202). Without this, a freshly-submitted query
        # spuriously returns 404 during the window between POST /step/cohort and the first
        # trust's POST /cohort/results — which surfaces as a noisy error in the browser
        # console while the UI polls.
        query_exists = db.exec(select(Queries.id).where(Queries.id == query_id)).first()
        if not query_exists:
            logger.info(f"Cohort query not found for id: {query_id}")
            raise HTTPException(status_code=404, detail=f"Cohort query not found for id: {query_id}")

        # Step 2: results lookup. A single QueryStats row is expected per query.
        db_query_stats = db.exec(select(QueryStats.stats).where(QueryStats.query_id == query_id)).first()
        failed_trust_ids = _failed_trust_ids(db, query_id)

        if not db_query_stats and not failed_trust_ids:
            logger.debug(f"Cohort query {query_id} is still pending trust responses")
            return JSONResponse(
                status_code=202,
                content={"status": "pending", "detail": "Results not yet available — trust responses pending"},
            )

        query_stats = OmopCohortResultsResponse.model_validate(
            json.loads(db_query_stats) if db_query_stats else {"record_count": 0, "trusts_results": []}
        )
        # A result the trust posted is its answer, even when its task then failed too.
        answered = query_stats.trust_record_counts.keys() | query_stats.trust_errors.keys()
        query_stats.trust_failed = [trust_id for trust_id in failed_trust_ids if trust_id not in answered]
        # Stats aggregated before the series list was fixed can hold series named after the
        # query's own columns; those are not served.
        query_stats.trusts_results = [r for r in query_stats.trusts_results if r.name in COHORT_SERIES_NAMES]
        logger.info("Results have been successfully obtained")
        return query_stats

    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Error retrieving cohort query results")
        raise HTTPException(status_code=500, detail="Internal server error") from e
