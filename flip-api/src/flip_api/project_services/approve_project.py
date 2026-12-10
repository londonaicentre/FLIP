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

import asyncio
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlmodel import Session

from flip_api.auth.dependencies import verify_token
from flip_api.auth.identity import IdentityProvider, get_identity_provider
from flip_api.auth.trust_authority import decision_maker_for, trusts_with_admin
from flip_api.db.database import get_session
from flip_api.db.models.main_models import Projects
from flip_api.domain.interfaces.project import IProjectApproval
from flip_api.domain.interfaces.trust import ITrust
from flip_api.domain.schemas.projects import ApproveProjectBodyPayload
from flip_api.domain.schemas.status import DecisionMaker, ProjectStatus
from flip_api.project_services.services.project_services import (
    InvalidTrustDecisionsError,
    ProjectNotStagedError,
    record_trust_decisions,
)
from flip_api.trusts_services.services.trust import get_trusts
from flip_api.trusts_services.start_project_imaging_creation import queue_cohort_snapshot, queue_imaging_creation
from flip_api.utils.logger import logger
from flip_api.utils.project_manager import get_project_by_id

router = APIRouter(prefix="/projects", tags=["project_services"])


def record_project_decisions(
    project_id: UUID, payload: ApproveProjectBodyPayload, user_id: UUID, db: Session
) -> list[ITrust]:
    """
    Records trust decisions on a staged or approved project (FLIP#1258).
    The trusts in ``trusts`` approve the project and those in ``declined`` decline it; any trust named in neither
    keeps its current decision. The project is approved as soon as one trust approves; a trust still pending may be
    decided later, and joins then. If every trust declined it stays STAGED.

    Args:
        project_id (UUID): The ID of the project to decide on.
        payload (ApproveProjectBodyPayload): The trust IDs that approve the project and those that decline it.
        user_id (UUID): The ID of the user making the request.
        db (Session): The database session.

    Returns:
        list[ITrust]: The trusts this call starts — every approved trust on the call that approves the project, the
        newly approved ones on a later call — otherwise an empty list.

    Raises:
        HTTPException: 403 if the call names no trust, or a trust the caller may not decide (the trust's Trust
                       Admin decides a trust that has one, the hub admin one that does not); 404 if the project
                       does not exist; 400 on validation errors.
    """
    logger.debug(f"Attempting to approve project: {project_id} by user: {user_id}")

    # Every trust the call decides for, approving or declining: both are the site's decision.
    trust_ids = [*payload.trusts, *payload.declined]

    # 1. Check user permissions — per trust (FLIP#1258).
    #
    # A trust with a Trust Admin decides for itself: approving or declining there takes
    # CAN_APPROVE_FOR_TRUST at that trust, and the hub admin's global grant does not satisfy it.
    # A trust with none is decided by the hub admin (CAN_APPROVE_PROJECTS), as before site
    # approval existed. Each decision records which of the two made it.
    #
    # All-or-nothing: one trust the caller may not decide refuses the whole call. A partial
    # decision would be worse than a refusal — the caller gets a success for a request that
    # was only partly carried out, and some trusts are decided by someone with no authority
    # over them. `record_trust_decisions` commits the set in a single transaction for the same reason.
    #
    # The empty case is handled explicitly because this reads as "deny if any named trust is
    # unauthorised", and that is vacuously satisfied by an empty list — a request naming no
    # trusts would be authorised by anyone and would then decide nothing while reporting
    # success. Same fail-open shape as `has_permissions([])`; refused here for the same reason.
    if not trust_ids:
        logger.error(f"Approval of project {project_id} by user {user_id} named no trusts.")
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"User with ID: {user_id} was unable to approve this project",
        )

    site_run = trusts_with_admin(trust_ids, db)
    decided_as: dict[UUID, DecisionMaker] = {}
    unauthorised = []
    for trust_id in trust_ids:
        maker = decision_maker_for(user_id, trust_id, db, has_admin=trust_id in site_run)
        if maker is None:
            unauthorised.append(trust_id)
        else:
            decided_as[trust_id] = maker
    if unauthorised:
        # The detail names no trust: which trusts a user lacks authority over is not the
        # caller's business, and echoing the list would let one probe the federation's
        # role assignments. The trusts go to the hub's log instead.
        logger.error(f"User {user_id} may not decide project {project_id} for trust(s) {unauthorised}")
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"User with ID: {user_id} was unable to approve this project",
        )

    # Schema validation
    project_approval = IProjectApproval(
        project_id=project_id,
        trust_ids=payload.trusts,
        declined_trust_ids=payload.declined,
    )

    # 2. Check if project exists
    project = db.get(Projects, project_id)
    if not project:
        logger.error(f"Project with ID {project_id} not found for approval.")
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Project ID: {str(project_id)} does not exist",
        )

    # 3. Validate that the project is open to decisions: STAGED, or APPROVED with trusts still to decide.
    if project.status == ProjectStatus.UNSTAGED:
        logger.error(f"Project {project_id} is not staged, cannot record trust decisions.")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Unable to approve the project as it has not been staged",
        )

    try:
        outcome = record_trust_decisions(db, project_approval, user_id, decided_as=decided_as)

        # get_trusts with no ids returns every trust, so an empty list must never reach it.
        if not outcome.activated_trust_ids:
            logger.info(f"Project {project_id} is {outcome.project_status}; these decisions start no trust")
            return []

        logger.debug(f"Fetching endpoints for activated trusts: {outcome.activated_trust_ids} for project {project_id}")
        return get_trusts(db, ids=outcome.activated_trust_ids)

    except ProjectNotStagedError:
        # The project was unstaged between the check above and taking the project lock.
        logger.error(f"Project {project_id} was unstaged before its trust decisions were recorded.")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Unable to approve the project as it has not been staged",
        )
    except InvalidTrustDecisionsError as e:
        logger.error(f"Rejected trust decisions on project {project_id}: {e}")
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))


async def process_trust(
    request: Request, project_id: UUID, trust: ITrust, db: Session, idp: IdentityProvider
) -> dict[str, Any]:
    """
    Process a single trust by starting the imaging project creation.

    Args:
        request (Request): The FastAPI request object.
        project_id (UUID): The ID of the project.
        trust (ITrust): The trust to process (one element of the list returned by
            ``record_project_decisions``).
        db (Session): The database session.
        idp (IdentityProvider): The identity provider, resolved once by the endpoint and handed to
            ``queue_imaging_creation``, a plain function with no ``Depends()`` of its own.

    Returns:
        dict[str, Any]: A dictionary containing the result of the imaging creation for the trust.
    """
    try:
        # Start creating an imaging project for this trust. Not through the route's per-trust authority
        # check: the trusts include any approved by an earlier call, at which this caller may hold none.
        await queue_imaging_creation(request=request, project_id=project_id, trust=trust, db=db, idp=idp)

        return {"trust": trust.name, "success": True, "message": "Imaging started successfully"}

    except Exception:
        # The exception goes to the hub log only: its text can carry internal detail (FLIP#1614).
        logger.exception(f"Error processing trust {trust.name}")
        return {"trust": trust.name, "success": False, "message": "Could not start imaging; see the hub log"}


def freeze_trust_cohort(project_id: UUID, trust: ITrust, db: Session) -> dict[str, Any]:
    """
    Freeze the approved cohort at a single trust of a project created without imaging (FLIP#857, FLIP#1071).

    Args:
        project_id (UUID): The ID of the project.
        trust (ITrust): The trust to process (one element of the list returned by ``record_project_decisions``).
        db (Session): The database session.

    Returns:
        dict[str, Any]: A dictionary containing the result of queuing the trust's cohort snapshot.
    """
    try:
        queue_cohort_snapshot(project_id=project_id, trust=trust, db=db)
        return {"trust": trust.name, "success": True, "message": "Cohort snapshot queued (project has no imaging)"}

    except Exception:
        logger.exception(f"Error freezing the cohort at trust {trust.name}")
        return {
            "trust": trust.name,
            "success": False,
            "message": "Could not queue the cohort snapshot; see the hub log",
        }


@router.post("/{project_id}/approve", response_model=dict[str, Any])
async def approve_project(
    project_id: UUID,
    body: ApproveProjectBodyPayload,
    request: Request,
    db: Session = Depends(get_session),
    user_id: UUID = Depends(verify_token),
    idp: IdentityProvider = Depends(get_identity_provider),
) -> dict[str, Any]:
    """
    Records trust decisions on a project and starts image creation on every trust they activate — on the call that
    approves the project every trust approved so far, on a later call the trusts it newly approved (FLIP#1258) —
    unless the project was created without imaging (``has_imaging=False``, FLIP#1071), in which case the imaging
    stage is skipped. Every trust it activates freezes the approved cohort either way (FLIP#857). Decisions that
    activate no trust dispatch nothing.

    Args:
        project_id (UUID): The ID of the project to approve.
        body (ApproveProjectBodyPayload): The trust IDs that approve the project and those that decline it.
        request (Request): The FastAPI request object.
        db (Session): The database session.
        user_id (UUID): The ID of the current user.
        idp (IdentityProvider): The identity provider, handed to the per-trust imaging fan-out.

    Returns:
        dict[str, Any]: The project's status after the decisions and the result of the imaging creation process.

    Raises:
        HTTPException: If an error occurs during the approval or imaging creation process.
    """
    try:
        logger.debug(
            f"Recording trust decisions for project {project_id}: approve {body.trusts}, decline {body.declined}"
        )

        # FLIP#1071: read the project's kind before approval commits, so the fan-out decision below
        # needs no post-commit round-trip (a DB blip there would report "failed to approve" on a
        # project that IS approved). Deliberately NOT a 404 here: this route only authenticates
        # (verify_token) — CAN_APPROVE_FOR_TRUST is checked per trust inside
        # record_project_decisions — so
        # refusing a missing row first would tell a caller without that permission whether a project
        # exists (404) or not (403). A missing row falls through to record_project_decisions, which
        # checks the permission before it 404s, and never reaches the fan-out either way.
        project = get_project_by_id(project_id, db)
        has_imaging = project.has_imaging if project is not None else True

        # Step 1: Record the trust decisions (approves the project once every trust is decided and one approved)
        logger.info(f"Recording trust decisions on project {project_id}")
        trusts = record_project_decisions(project_id=project_id, payload=body, user_id=user_id, db=db)
        logger.debug(f"Trusts returned from approve_project: {trusts}")

        # Step 2: No trusts back means these decisions start nothing — nothing approved yet, a late decline, or an
        # approval re-sent. The project may be STAGED or already APPROVED, so its status is read back.
        if not trusts:
            logger.info(f"Trust decisions on project {project_id} start no trust")
            after = get_project_by_id(project_id, db)
            return {
                "message": "Trust decisions recorded; nothing to start",
                "projectId": project_id,
                "projectStatus": after.status if after is not None else ProjectStatus.STAGED,
            }

        # Step 3: For Each Trust — unless the project has no imaging. FLIP#1071: this is the only
        # place the hub decides what it dispatches for a tabular-only project. The project is
        # approved above exactly as before; what changes is that no CREATE_IMAGING task is queued, so
        # no trust creates an XNAT project or calls the accession-ids route — the flag is never sent
        # to a trust. Each trust still freezes the approved cohort (FLIP#857): training reads it
        # through /cohort/dataframe, which serves only the frozen members. Either way the per-trust results
        # report through the one response contract below.
        if has_imaging:
            logger.info(f"Processing {len(trusts)} trusts for project {project_id}")
            # Execute trust processing in parallel
            trust_tasks = [process_trust(request, project_id, trust, db, idp) for trust in trusts]
            start_image_results = await asyncio.gather(*trust_tasks)
            message = "Project approval workflow completed"
        else:
            logger.info(
                f"Project {project_id} has no imaging: skipping the imaging fan-out to {len(trusts)} trust(s), "
                "freezing the cohort at each"
            )
            start_image_results = [freeze_trust_cohort(project_id, trust, db) for trust in trusts]
            message = "Project approved; imaging stage skipped (project has no imaging)"

        # Check if any trust processing failed
        failures = [result for result in start_image_results if not result.get("success")]
        processed = len(start_image_results)

        # Return final response
        return {
            "message": message,
            "projectId": project_id,
            "projectStatus": ProjectStatus.APPROVED,
            "successful": len(failures) == 0,
            "trusts": {"processed": processed, "succeeded": processed - len(failures), "failed": len(failures)},
            "details": start_image_results,
        }

    except HTTPException:
        # Re-raise HTTP exceptions
        raise
    except Exception as e:
        logger.exception(f"Unhandled error during project approval for {project_id}")
        raise HTTPException(status_code=500, detail="Internal server error") from e
