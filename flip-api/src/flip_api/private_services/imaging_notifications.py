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
    ISesProjectAccessTemplateData,
    ISesTemplateData,
)
from flip_api.private_services.project_images_helpers import insert_status
from flip_api.utils.constants import IMAGING_INVITE_TEMPLATE_NAME, IMAGING_PROJECT_ACCESS_TEMPLATE_NAME
from flip_api.utils.email_sender import EmailDispatchError, send_templated_email
from flip_api.utils.encryption import XNAT_SETUP_PATH_CONTEXT, decrypt
from flip_api.utils.logger import logger

# These emails go out from the hub's sender, so only the hub's own data decides who gets them and what they say. Of
# the two fields only the trust knows, the set-password path must have the shape of imaging-api's
# XNAT_SETUP_PATH_TEMPLATE (an alias token and its secret, each URL-encoded), and the XNAT username, which can predate
# FLIP's username rules, may hold the characters of an XNAT login and nothing that reads as a link.
_TOKEN_PART = r"[A-Za-z0-9%._~-]{1,256}"
_SETUP_PATH = re.compile(rf"/app/template/XDATScreen_UpdateUser\.vm\?a={_TOKEN_PART}&s={_TOKEN_PART}")
_USERNAME = re.compile(r"[A-Za-z0-9._@+-]{1,128}")


def _addressed_to_members[U: (ICreatedImagingUser, IAddedImagingUser)](
    users: list[U], members: dict[str, str], task_id: UUID
) -> list[U]:
    """The users in a trust's result that the hub may mail, each with the hub's own address for them.

    A user who is not a member, is repeated, or has a malformed username is dropped, with one log line for the lot.

    Args:
        users (list[ICreatedImagingUser] | list[IAddedImagingUser]): The users the trust returned.
        members (dict[str, str]): Casefolded member address to the hub's address. An entry is removed once used, so
            a member is mailed at most once per task.
        task_id (UUID): The task, for the log line.

    Returns:
        list[ICreatedImagingUser] | list[IAddedImagingUser]: The users to mail, with the hub's addresses.
    """
    kept: list[U] = []
    dropped: list[str] = []
    for user in users:
        key = user.email.casefold()
        if key in members and _USERNAME.fullmatch(user.username):
            kept.append(user.model_copy(update={"email": members.pop(key)}))
        else:
            dropped.append(user.email)
    if dropped:
        logger.error(
            f"Task {task_id}: {len(dropped)} user(s) in the trust's result are not project members, are repeated or "
            f"have a malformed username — not mailed (first: {', '.join(dropped[:3])})"
        )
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
            could have been reached, or an invite cannot be opened or carries a
            set-password path of an unknown shape. The task stays queued.
    """
    if not task.result:
        raise ValueError(f"Task {task.id} has no result data")
    imaging_project = _parse_imaging_result(task.result)

    # The payload is the hub's own (ICreateImagingProject), read as written rather than validated again: a check
    # that a stored task fails would raise before the status row on every retry.
    payload = json.loads(task.payload)
    project_id = UUID(payload["project_id"])
    project_name = payload["project_name"]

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
        logger.info(f"Saved imaging project status for '{project_name}'")
    else:
        logger.info(f"Status row already exists for trust {task.trust_id}, project {project_id} — skipping insert")

    members = {user["email"].casefold(): user["email"] for user in payload["users"] if not user.get("is_disabled")}
    invited = _addressed_to_members(imaging_project.created_users, members, task.id)
    notified = _addressed_to_members(imaging_project.added_users, members, task.id)
    if not invited and not notified:
        logger.info(f"No users to notify for imaging project '{project_name}'")
        return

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
    # A path of another shape is held back for the same reason: it is the only copy of the link, and a trust on a
    # release with a different link format is a version mismatch, not a bad recipient.
    if not all(_SETUP_PATH.fullmatch(path) for path in setup_paths):
        raise EmailDispatchError(
            f"XNAT invite from trust '{trust_name}' for task {task.id} carries a set-password path this hub does not "
            "recognise: the trust may run a release with a different link format — the task stays queued for retry"
        )

    # Send invite emails to newly created users. The email carries a host-less "set your own
    # password" link (an XNAT alias-token path), never a password (FLIP-PT-079). The link is
    # decrypted here only to place it in the email — no standing credential is ever transmitted.
    for user, setup_path in zip(invited, setup_paths, strict=True):
        try:
            template_data = ISesTemplateData(
                trust_name=trust_name,
                project_name=project_name,
                project_id=project_id,
                username=user.username,
                setup_path=setup_path,
            )

            send_templated_email(
                recipient=user.email,
                template_name=IMAGING_INVITE_TEMPLATE_NAME,
                template_data=template_data.model_dump(mode="json"),
            )
            logger.info(f"XNAT invite dispatched to {user.email} for project '{project_name}'")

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
                project_name=project_name,
                project_id=project_id,
                username=added_user.username,
            )

            send_templated_email(
                recipient=added_user.email,
                template_name=IMAGING_PROJECT_ACCESS_TEMPLATE_NAME,
                template_data=access_template_data.model_dump(mode="json"),
            )
            logger.info(f"Project access notification dispatched to {added_user.email} for project '{project_name}'")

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
