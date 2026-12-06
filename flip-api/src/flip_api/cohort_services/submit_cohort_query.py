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

import sqlglot
import sqlglot.expressions
from fastapi import APIRouter, Body, Depends, HTTPException, Request
from sqlglot.errors import SqlglotError
from sqlmodel import Session, select

from flip_api.auth.access_manager import can_modify_project
from flip_api.auth.dependencies import verify_token
from flip_api.db.database import get_session
from flip_api.db.models.main_models import Queries, Trust, TrustTask
from flip_api.domain.schemas.cohort import (
    SubmitCohortQuery,
    SubmitCohortQueryBody,
    SubmitCohortQueryOutput,
    TrustDetails,
)
from flip_api.domain.schemas.status import ProjectStatus, TaskType
from flip_api.utils.encryption import PROJECT_ID_CONTEXT, encrypt
from flip_api.utils.logger import logger
from flip_api.utils.project_manager import get_project_by_id, has_project_status

router = APIRouter(prefix="/cohort", tags=["cohort_services"])


# Reject pathologically large queries before the parser allocates an AST. Kept
# equal to the trust-side MAX_QUERY_LENGTH so the hub does not accept a query
# that every trust would then refuse.
MAX_QUERY_LENGTH = 10_240  # 10 KiB

# Top-level statement shapes that count as SELECT-like for the cohort API.
_SELECT_LIKE_STATEMENTS: tuple[type[sqlglot.expressions.Expression], ...] = (
    sqlglot.expressions.Select,
    sqlglot.expressions.Union,
    sqlglot.expressions.Intersect,
    sqlglot.expressions.Except,
)


def validate_query(query: str) -> sqlglot.expressions.Expression:
    """
    Fast-feedback validity pre-check for a cohort query. **Not a security control.**

    Why this exists at all
    ----------------------
    The trust-side ``data-access-api`` is the *authority* on what a cohort query
    may do (see ``data_access_api.services.cohort.validate_query``), and it is
    deliberately self-sufficient: a trust holds patient data and must stay safe
    regardless of what the hub did or did not check, because the hub is a
    separate administrative domain that the trust does not trust. Anything this
    function enforced for safety would therefore have to be enforced trust-side
    anyway, so duplicating the trust's rules here would buy no security — only
    two copies of one policy to keep in sync.

    What it buys instead is **fast feedback**. Submitting a cohort query fans it
    out to every registered trust as an encrypted task, each of which runs its
    own validation asynchronously and reports back. Without a pre-check, a
    researcher who typos their SQL waits for that whole round-trip, across N
    trusts, to be told. Catching "this cannot possibly succeed anywhere" while
    the request is still in-hand turns a multi-minute fan-out into a 400.

    The asymmetry is intentional and safe by construction
    -----------------------------------------------------
    This check is deliberately *weaker* than the trust's, and only ever rejects
    queries that every trust would reject too. It intentionally does **not**
    enforce trust-local policy — the ``omop`` schema pin, literal-``LIMIT``
    rule, read-only role, or minimum-cohort threshold — because those depend on
    facts the hub has no authority over and which may legitimately differ per
    trust.

    That makes drift between the two harmless in the direction that matters: a
    hub lagging behind the trust merely wastes a fan-out on a query the trust
    then refuses, never a bypass. Do not "fix" the asymmetry by copying the
    trust's rules in here.

    Args:
        query (str): The SQL query string submitted by the researcher.

    Returns:
        sqlglot.expressions.Expression: The parsed statement, for callers that inspect it further.

    Raises:
        ValueError: If the query is over length, unparseable, not exactly one
            statement, or not SELECT-shaped.
    """
    if len(query) > MAX_QUERY_LENGTH:
        raise ValueError(f"Query exceeds maximum length of {MAX_QUERY_LENGTH} characters.")

    try:
        statements = sqlglot.parse(query, read="postgres")
    except SqlglotError as e:
        # SqlglotError covers both ParseError and TokenError (e.g. an
        # unterminated string literal), so a tokenizer failure cannot bubble up
        # as an unhandled 500.
        logger.info({"message": "Cohort query rejected: could not be parsed as SQL.", "error": str(e)})
        raise ValueError("Query could not be parsed as SQL.") from e

    # sqlglot yields None for empty input and for stray semicolons (``SELECT 1; ;``
    # parses to ``[Select, None]``), so filtering None out would let a caller
    # smuggle an extra statement past the count check.
    if len(statements) != 1 or statements[0] is None:
        raise ValueError("Exactly one SQL statement is allowed per request.")

    if not isinstance(statements[0], _SELECT_LIKE_STATEMENTS):
        raise ValueError("Only SELECT statements are allowed.")

    return statements[0]


# Mirrors the column the trust selects when it wraps a cohort for the accession-ids route
# (``SELECT accession_id FROM (<query>) AS cohort_subquery`` in
# trust/data-access-api/data_access_api/routers/cohort.py). Nothing links the two automatically:
# if the trust ever changes how it derives accession ids, this fast-feedback check goes stale and
# must follow. The trust stays authoritative either way, so staleness costs feedback, not safety.
ACCESSION_ID_COLUMN = "accession_id"
# The columns the trust counts a cohort's distinct subjects from (``count_distinct_subjects`` in
# trust/data-access-api/data_access_api/services/cohort.py). A cohort exposing neither cannot be
# counted, so the trust refuses it as an invalid query and never approves it.
SUBJECT_ID_COLUMN = "person_id"
MISSING_SUBJECT_COLUMN_DETAIL = (
    "The cohort query must return a person_id column, or an accession_id column for an imaging "
    "cohort, so each trust can count the patients it covers. Add one to the SELECT list."
)
MISSING_ACCESSION_ID_DETAIL = (
    "This project includes imaging, so its cohort query must return an accession_id column. "
    "Add it to the SELECT list, or create the project with 'Includes imaging data' turned off "
    "for a tabular-only cohort."
)


def _output_identifier(projection: sqlglot.expressions.Expression) -> sqlglot.expressions.Identifier | None:
    """The identifier Postgres names a SELECT-list item after, or None when that is not provable here.

    An alias names the column outright and a bare column reference is named after itself. Anything
    else (a function call, a scalar subquery, arithmetic) gets a Postgres-chosen name this check does
    not model, so it is treated as unknowable.
    """
    if isinstance(projection, sqlglot.expressions.Alias):
        alias = projection.args.get("alias")
        return alias if isinstance(alias, sqlglot.expressions.Identifier) else None
    if isinstance(projection, sqlglot.expressions.Column):
        column_name = projection.this
        return column_name if isinstance(column_name, sqlglot.expressions.Identifier) else None
    return None


def _projection_lacks(statement: sqlglot.expressions.Expression, columns: frozenset[str]) -> bool:
    """Whether the statement's outermost SELECT list is fully explicit and names none of ``columns``.

    See :func:`projection_lacks_accession_id` for what counts as provable.
    """
    node = statement.unnest()
    # A set operation takes its output names from its left-most SELECT: follow ``this`` down the left
    # spine (a breadth-first find would reach the right-hand branch of a nested UNION first).
    while isinstance(node, sqlglot.expressions.SetOperation):
        node = node.this.unnest()
    if not isinstance(node, sqlglot.expressions.Select):
        return False
    for projection in node.expressions:
        if projection.find(sqlglot.expressions.Star):
            return False
        identifier = _output_identifier(projection)
        if identifier is None:
            return False
        name = identifier.name if identifier.quoted else identifier.name.lower()
        if name in columns:
            return False
    return True


def projection_lacks_subject_column(statement: sqlglot.expressions.Expression) -> bool:
    """Whether the statement's outermost SELECT list is fully explicit and names neither subject column.

    Fast-feedback companion to :func:`validate_query` for *every* project (FLIP#1219): the trust counts
    a cohort's distinct subjects from ``person_id`` or ``accession_id`` and refuses, as an invalid
    query, one whose explicit SELECT list has neither. Catching it here answers before the fan-out.
    What this cannot prove passes through, exactly as in :func:`projection_lacks_accession_id`.

    Args:
        statement (sqlglot.expressions.Expression): The parsed statement :func:`validate_query` returned.

    Returns:
        bool: True only when the outermost SELECT list is explicit and provably has neither column.
    """
    return _projection_lacks(statement, frozenset({SUBJECT_ID_COLUMN, ACCESSION_ID_COLUMN}))


def projection_lacks_accession_id(statement: sqlglot.expressions.Expression) -> bool:
    """Whether the statement's outermost SELECT list is fully explicit and names no ``accession_id``.

    Fast-feedback companion to :func:`validate_query` for *imaging* projects (FLIP#1071): the trust's
    accession-ids route wraps the cohort as ``SELECT accession_id FROM (<query>)``, so a query that
    provably lacks that output column would fail at every trust — but only after approval, as an
    opaque status error. Catching it here turns that into a 400 at submission.

    Anything this cannot prove passes through, the trust remaining the authority: a star anywhere in
    the SELECT list (``*``, ``t.*``, even ``COUNT(*)``), and any item whose output name Postgres
    chooses itself (a function call, a scalar subquery). Names are compared the way Postgres resolves
    the trust's unquoted ``accession_id``: unquoted identifiers fold to lower case, quoted ones must
    match exactly — so ``"Accession_ID"`` counts as lacking the column. That last rule is why sqlglot's
    own ``named_selects`` is not used here: it returns bare strings, discarding the quoting this
    depends on.

    Args:
        statement (sqlglot.expressions.Expression): The parsed statement :func:`validate_query` returned.

    Returns:
        bool: True only when the outermost SELECT list is explicit and provably has no
        ``accession_id`` output column.
    """
    return _projection_lacks(statement, frozenset({ACCESSION_ID_COLUMN}))


@router.post("/submit", response_model=SubmitCohortQueryOutput)
def submit_cohort_query(
    request: Request,
    cohort_query: SubmitCohortQuery = Body(...),
    db: Session = Depends(get_session),
    user_id: UUID = Depends(verify_token),
) -> SubmitCohortQueryOutput:
    """
    Submit a cohort query to all available trusts.

    Args:
        request (Request): HTTP request object.
        cohort_query (SubmitCohortQuery): Query details payload.
        db (Session): Database session.
        user_id (UUID): ID of the authenticated user.

    Returns:
        SubmitCohortQueryOutput: The result of the submission to each trust

    Raises:
        HTTPException: If the query is over length, unparseable, not exactly one statement, or not
        SELECT-shaped (see `validate_query`); if an imaging project's explicit SELECT list names no
        `accession_id` column (see `projection_lacks_accession_id`); if any project's explicit SELECT
        list names neither `person_id` nor `accession_id` (see `projection_lacks_subject_column`); if no
        trusts are found; or if there is an error communicating with the trusts.
    """
    try:
        if not can_modify_project(user_id, cohort_query.project_id, db):
            raise HTTPException(
                status_code=403,
                detail=f"User with ID: {user_id} is not allowed to modify this project",
            )

        # The client-supplied query_id is only trusted once it is proven to belong to the project
        # the caller was just authorised on. Scoping the lookup by project_id is what stops a
        # caller authorised on project A from dispatching — and overwriting the queried-trust set
        # of — a Queries row owned by project B, whose members then read the resulting stats.
        query_row = db.exec(
            select(Queries)
            .where(Queries.id == cohort_query.query_id)
            .where(Queries.project_id == cohort_query.project_id)
        ).first()
        if query_row is None:
            logger.warning(
                "Cohort submit refused: query_id %s is not a query of project %s (user %s).",
                cohort_query.query_id,
                cohort_query.project_id,
                user_id,
            )
            raise HTTPException(status_code=404, detail="Cohort query not found for this project.")

        # The same gate save_cohort_query enforces: once a project is staged or approved its cohort
        # of record is frozen, so it must not be re-dispatched to the trusts either.
        if not has_project_status(cohort_query.project_id, ProjectStatus.UNSTAGED, db):
            raise HTTPException(
                status_code=400,
                detail="Unable to run the cohort query as the project has been staged/approved",
            )

        # Dispatch the SQL of record rather than the request body. Queries.query is what the UI
        # renders, what project approval is granted against, and what the audit trail says was
        # asked of patient data — shipping the body lets those diverge silently. Substituting
        # rather than rejecting on mismatch keeps a client that round-trips the text with
        # incidental whitespace working; the divergence is logged either way.
        if cohort_query.query != query_row.query:
            logger.info(
                "Cohort submit: request body query differs from the persisted query for %s; "
                "dispatching the persisted query.",
                cohort_query.query_id,
            )

        # Fast-feedback validity pre-check only — the trust is the authority on
        # query safety. See validate_query's docstring for why this is
        # deliberately weaker than the trust-side check.
        try:
            parsed_query = validate_query(query_row.query)
        except ValueError as e:
            # Deliberately user-facing (#906): validate_query composes every ValueError message itself
            # (the sqlglot parse error is wrapped, never echoed), so str(e) is the hub's own validation
            # text, which the UI surfaces to the researcher.
            raise HTTPException(status_code=400, detail=str(e)) from e

        # Imaging projects need an accession_id output column (the trusts' accession-ids route
        # selects it by name). Fast feedback only — see projection_lacks_accession_id.
        project = get_project_by_id(cohort_query.project_id, db)
        if project is None:
            # can_modify_project proved the project exists, so only a soft-delete racing this request
            # lands here: refuse, rather than dispatch a deleted project's cohort to every trust.
            raise HTTPException(status_code=404, detail="Project not found.")
        if project.has_imaging and projection_lacks_accession_id(parsed_query):
            raise HTTPException(status_code=400, detail=MISSING_ACCESSION_ID_DETAIL)
        # Every project needs a subject column, or no trust can count its cohort (FLIP#1219).
        if projection_lacks_subject_column(parsed_query):
            raise HTTPException(status_code=400, detail=MISSING_SUBJECT_COLUMN_DETAIL)

        # Query database for trusts
        statement = select(Trust)
        trusts = db.exec(statement).all()

        if not trusts:
            logger.error("No trusts found")
            raise HTTPException(status_code=404, detail="No trusts found")

        logger.info(f"Trusts found: {len(trusts)}")

        result: list[TrustDetails] = []
        queried_trust_ids: list[UUID] = []

        # Encrypt project_id before sending to trusts
        encrypted_project_id = encrypt(str(cohort_query.project_id), context=PROJECT_ID_CONTEXT)
        logger.debug("Checking if project_id is encrypted: %s", encrypted_project_id)

        # Queue a task for each trust (instead of direct HTTP calls)
        for trust in trusts:
            try:
                task_payload = SubmitCohortQueryBody(
                    query_name=query_row.name,
                    query=query_row.query,
                    encrypted_project_id=encrypted_project_id,
                    query_id=query_row.id,
                    trust_id=str(trust.id),
                )

                task = TrustTask(
                    trust_id=trust.id,
                    task_type=TaskType.COHORT_QUERY,
                    query_id=query_row.id,
                    payload=json.dumps(task_payload.model_dump(mode="json")),
                )
                db.add(task)
                queried_trust_ids.append(trust.id)

                result.append(
                    TrustDetails(
                        name=trust.name,
                        statusCode=202,
                        message="Task queued",
                    )
                )

            except Exception as e:
                # Per-trust failures are isolated: the bad trust is reported with a 500 in its
                # own result entry and the batch keeps queuing the rest. db.add is in-memory, so
                # there is nothing to roll back here; a failure at db.commit() below is handled by
                # the outer except (which rolls back the whole submit).
                logger.error(f"Unable to queue cohort query task for trust {trust.name}: {str(e)}")
                result.append(TrustDetails(name=trust.name, statusCode=500, message=str(e)))

            logger.info(f"Trust: {trust.name} processed")

        # Persist the queried set on the Queries row so the per-trust UI
        # can surface trusts that never responded — without this, a trust that
        # was sent the query but failed to post any result (offline, hub
        # rejected the error report) would silently vanish from the panel.
        query_row.queried_trust_ids = queried_trust_ids

        db.commit()

        # Prepare response
        data_to_return = SubmitCohortQueryOutput(trust=result, query_id=query_row.id)  # type: ignore[call-arg]

        logger.info("Successfully queued cohort query tasks for all trusts")

        return data_to_return

    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        logger.exception("Error submitting cohort query")
        raise HTTPException(status_code=500, detail="Internal server error") from e
