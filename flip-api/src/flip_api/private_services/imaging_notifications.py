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

"""Post-processing for completed CREATE_IMAGING tasks: persist status and email notifications."""

import json
import re
from uuid import UUID

from botocore.exceptions import BotoCoreError
from cryptography.exceptions import InvalidTag
from sqlmodel import Session, col, or_, select

from flip_api.db.models.main_models import Queries, Trust, TrustTask, XNATImageStatus, XNATProjectStatus
from flip_api.domain.interfaces.trust import (
    IAddedImagingUser,
    ICreatedImagingProject,
    ICreatedImagingUser,
    ICreateImagingProject,
    ISesProjectAccessTemplateData,
    ISesTemplateData,
)
from flip_api.domain.schemas.users import CognitoUser
from flip_api.private_services.project_images_helpers import insert_status
from flip_api.utils.constants import IMAGING_INVITE_TEMPLATE_NAME, IMAGING_PROJECT_ACCESS_TEMPLATE_NAME
from flip_api.utils.email_sender import EmailDispatchError, send_templated_email
from flip_api.utils.encryption import XNAT_SETUP_PATH_CONTEXT, decrypt
from flip_api.utils.logger import logger

# These emails go out from the hub's sender, so only the hub's own data decides who gets them and what they say. The
# two fields the hub cannot supply are held to the shapes imaging-api produces: the set-password path of its
# XNAT_SETUP_PATH_TEMPLATE (an alias token and its secret, each URL-encoded) and an XNAT username.
_TOKEN_PART = r"[A-Za-z0-9%._~-]{1,256}"
_SETUP_PATH = re.compile(rf"/app/template/XDATScreen_UpdateUser\.vm\?a={_TOKEN_PART}&s={_TOKEN_PART}")
_USERNAME = re.compile(r"[A-Za-z0-9._@-]{1,128}")


def _addressed_to_members[U: (ICreatedImagingUser, IAddedImagingUser)](
    users: list[U], members: dict[str, CognitoUser], mailed: set[str], task_id: UUID
) -> list[U]:
    """The users in a trust's result that the hub may mail, each under the hub's own address for them.

    A user is kept only if the hub sent them to the trust in the task's payload, has not already been kept for this
    task, and has a username of the expected shape. Anyone else is logged and dropped, so the result cannot add a
    recipient or mail a member twice.

    Args:
        users (list[ICreatedImagingUser] | list[IAddedImagingUser]): The users the trust returned.
        members (dict[str, CognitoUser]): The project's enabled members from the payload, keyed by casefolded email.
        mailed (set[str]): Casefolded addresses already kept for this task; updated in place.
        task_id (UUID): The task, for the log lines.

    Returns:
        list[ICreatedImagingUser] | list[IAddedImagingUser]: The kept users, each with the payload's email.
    """
    kept: list[U] = []
    for user in users:
        key = user.email.casefold()
        member = members.get(key)
        if member is None:
            logger.error(f"Task {task_id}: the trust returned {user.email}, who is not a project member — not mailed")
        elif key in mailed:
            logger.warning(f"Task {task_id}: the trust returned {user.email} more than once — mailed once")
        elif not _USERNAME.fullmatch(user.username):
            logger.error(f"Task {task_id}: the trust returned a malformed username for {user.email} — not mailed")
        else:
            mailed.add(key)
            kept.append(user.model_copy(update={"email": member.email}))
    return kept


def _recorded_for_another_project(xnat_project_id: UUID, trust_id: UUID, project_id: UUID, db: Session) -> bool:
    """Whether an imaging project id is already on record for a different trust or hub project.

    Args:
        xnat_project_id (UUID): The imaging project id the trust returned.
        trust_id (UUID): The trust that returned it.
        project_id (UUID): The hub project the task was for.
        db (Session): Database session.

    Returns:
        bool: True if a status row holds this id for another trust or another project.
    """
    statement = (
        select(XNATProjectStatus.id)
        .where(XNATProjectStatus.xnat_project_id == xnat_project_id)
        .where(
            or_(
                col(XNATProjectStatus.trust_id).is_distinct_from(trust_id),
                col(XNATProjectStatus.project_id).is_distinct_from(project_id),
            )
        )
        .limit(1)
    )
    return db.exec(statement).first() is not None


def handle_imaging_task_completed(task: TrustTask, db: Session) -> None:
    """Post-process a successful CREATE_IMAGING task: persist status and send email notifications.

    Sends invite emails to the users the trust flagged for invitation (accounts
    created this run, and existing accounts that have never logged in and were
    re-invited), and project access notifications to existing users who were
    added to the project. Only project members the hub listed in the task's
    payload are mailed, at the payload's address and with the hub's project name;
    the trust's result chooses which of them gets which email.

    Called after the task result has been committed to the database.
    Any exceptions are expected to be caught by the caller.

    Failures are classified, not counted. A ``BotoCoreError`` — no region, no
    credentials, an unreachable endpoint — is systemic: nothing can be sent for
    any recipient, so it aborts the run. Both callers (``trust_tasks`` and the
    ``stale_task_recovery`` sweep) clear ``needs_post_processing`` only on a
    clean return, so swallowing that would discard the retry and leave those
    users with no invite and no trace in the retry queue. Anything else,
    notably a ``ClientError`` such as SES ``MessageRejected`` on one bad
    address, is that recipient's problem alone: it is logged and skipped so the
    remaining recipients still get their mail and the task reaches a terminal
    state.

    Counting failures instead (raising when all attempts failed) cannot make
    that distinction on the batch shape this actually runs with — one created
    XNAT user and no added users, so a single permanently rejected address
    would look identical to an outage. ``retry_failed_post_processing`` has no
    attempt cap and never increments ``retry_count``, so such a task would be
    re-sent every sweep forever.

    Args:
        task (TrustTask): The completed CREATE_IMAGING task with result data.
        db (Session): Database session.

    Raises:
        ValueError: If the task has no result data.
        EmailDispatchError: If dispatch failed systemically, so no recipient
            could have been reached.
    """
    if not task.result:
        raise ValueError(f"Task {task.id} has no result data")
    imaging_project = _parse_imaging_result(task.result)

    request = ICreateImagingProject.model_validate_json(task.payload)
    project_id = request.project_id

    # Persist imaging project status to database (idempotent: skip if already exists from a prior attempt)
    existing_status = db.exec(
        select(XNATProjectStatus)
        .where(XNATProjectStatus.trust_id == task.trust_id)
        .where(XNATProjectStatus.project_id == project_id)
        .where(XNATProjectStatus.retrieve_image_status == XNATImageStatus.CREATED)
    ).first()

    if not existing_status:
        # The id is the trust's to choose. One already on record for another project or trust would
        # give two rows to a lookup that expects one and break the imaging status of both projects,
        # so the result is dropped: no status row, no emails, and nothing for a retry to change.
        if _recorded_for_another_project(imaging_project.imaging_project_id, task.trust_id, project_id, db):
            logger.error(
                f"Trust {task.trust_id} returned imaging project id {imaging_project.imaging_project_id} for project "
                f"{project_id}, but that id is already recorded for another project — result refused"
            )
            return
        query_id = _get_latest_query_id(project_id, db)
        insert_status(
            trust_id=task.trust_id,
            xnat_project_id=imaging_project.imaging_project_id,
            project_id=project_id,
            status=XNATImageStatus.CREATED,
            db=db,
            query_id=query_id,
        )
        logger.info(f"Saved imaging project status for '{imaging_project.name}'")
    else:
        logger.info(f"Status row already exists for trust {task.trust_id}, project {project_id} — skipping insert")

    # Skip emails if no users to notify
    if not imaging_project.created_users and not imaging_project.added_users:
        logger.info(f"No users to notify for imaging project '{imaging_project.name}'")
        return

    members = {user.email.casefold(): user for user in request.users if not user.is_disabled}
    mailed: set[str] = set()
    invited = _addressed_to_members(imaging_project.created_users, members, mailed, task.id)
    notified = _addressed_to_members(imaging_project.added_users, members, mailed, task.id)

    trust = db.exec(select(Trust).where(Trust.id == task.trust_id)).first()
    trust_name = trust.name if trust else "Unknown Trust"

    # Open every invite before sending anything. A link that fails authentication is not a
    # per-recipient problem: every setup path in this result was sealed by the same trust under
    # the same key, so it means the hub's and the trust's AES_KEY_BASE64 differ or one side is on
    # the other side of a payload-format change. Completing the task would lose the only copy of
    # the set-password link, so raise and let the task stay queued for post-processing instead.
    try:
        setup_paths = [decrypt(user.encrypted_setup_path, context=XNAT_SETUP_PATH_CONTEXT) for user in invited]
    except (InvalidTag, KeyError, ValueError) as e:
        raise EmailDispatchError(
            f"XNAT invite from trust '{trust_name}' for task {task.id} failed authentication "
            f"({type(e).__name__}): the hub's and the trust's AES_KEY_BASE64 differ, or the two run "
            "builds with different payload formats — the task stays queued for retry"
        ) from e

    # Send invite emails to newly created users. The email carries a host-less "set your own
    # password" link (an XNAT alias-token path), never a password (FLIP-PT-079). The link is
    # decrypted here only to place it in the email — no standing credential is ever transmitted.
    for user, setup_path in zip(invited, setup_paths, strict=True):
        if not _SETUP_PATH.fullmatch(setup_path):
            logger.error(f"Task {task.id}: the trust returned a malformed set-password path for {user.email} — skipped")
            continue
        try:
            template_data = ISesTemplateData(
                trust_name=trust_name,
                project_name=request.project_name,
                project_id=project_id,
                username=user.username,
                setup_path=setup_path,
            )

            send_templated_email(
                recipient=user.email,
                template_name=IMAGING_INVITE_TEMPLATE_NAME,
                template_data=template_data.model_dump(mode="json"),
            )
            logger.info(f"XNAT invite dispatched to {user.email} for project '{request.project_name}'")

        except BotoCoreError as e:
            raise EmailDispatchError(
                f"Imaging notification dispatch failed systemically for task {task.id} "
                f"({type(e).__name__}) — no recipient could be reached, so the task stays "
                "queued for retry"
            ) from e
        except Exception as e:
            # exception(), not error(): the traceback is what distinguishes a
            # rejected address from a template or decrypt fault.
            logger.exception(f"Failed to send invite email to {user.email}: {e}")

    # Send project access notifications to existing users (no password)
    for added_user in notified:
        try:
            access_template_data = ISesProjectAccessTemplateData(
                trust_name=trust_name,
                project_name=request.project_name,
                project_id=project_id,
                username=added_user.username,
            )

            send_templated_email(
                recipient=added_user.email,
                template_name=IMAGING_PROJECT_ACCESS_TEMPLATE_NAME,
                template_data=access_template_data.model_dump(mode="json"),
            )
            logger.info(
                f"Project access notification dispatched to {added_user.email} for project '{request.project_name}'"
            )

        except BotoCoreError as e:
            raise EmailDispatchError(
                f"Imaging notification dispatch failed systemically for task {task.id} "
                f"({type(e).__name__}) — no recipient could be reached, so the task stays "
                "queued for retry"
            ) from e
        except Exception as e:
            logger.exception(f"Failed to send project access email to {added_user.email}: {e}")


def _get_latest_query_id(project_id: UUID, db: Session) -> UUID | None:
    """Get the most recent query ID for a project, or None.

    Args:
        project_id (UUID): ID of the project.
        db (Session): Database session.

    Returns:
        UUID | None: The query ID, or None if no queries exist.
    """
    query = db.exec(
        select(Queries).where(Queries.project_id == project_id).order_by(col(Queries.created).desc()).limit(1)
    ).first()
    return query.id if query else None


def _parse_imaging_result(result_json: str) -> ICreatedImagingProject:
    """Parse the task result JSON into a structured imaging project response.

    Args:
        result_json (str): JSON string from the task result.

    Returns:
        ICreatedImagingProject: Structured imaging project response.

    Raises:
        json.JSONDecodeError: If result_json is not valid JSON.
        ValueError: If required fields (ID, name) are missing from the result.
    """
    data = json.loads(result_json)

    if "ID" not in data or "name" not in data:
        missing = [field for field in ("ID", "name") if field not in data]
        raise ValueError(f"Imaging result missing required fields: {missing}")

    return ICreatedImagingProject(
        imaging_project_id=data["ID"],
        name=data["name"],
        created_users=data.get("created_users", []),
        added_users=data.get("added_users", []),
    )
