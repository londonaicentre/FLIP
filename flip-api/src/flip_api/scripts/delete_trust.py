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

"""Hard-delete a single trust on the hub (deploy-time CLI).

Removes the trust row entirely so the name can be registered again (no archived
row left behind) and retires the trust's FL kit slot. Handles the
trust.id FK landscape explicitly — the schema has eleven tables that reference
trust.id and none of them declare ON DELETE CASCADE, so a naive
``session.delete(trust)`` would fail with a foreign-key violation. This
script clears each dependent table in the right order before deleting the
trust row.

Dependent tables (from flip_api.db.models.main_models and
flip_api.db.models.user_models)::

    | Table                    | FK field                  | Strategy        |
    |--------------------------|---------------------------|-----------------|
    | fl_kit_slot              | assigned_to_trust_id      | NULL + retire   |
    | fl_job_trust             | trust_id (PK part)        | DELETE rows     |
    | fl_metrics               | trust (NOT NULL)          | DELETE rows     |
    | fl_logs                  | trust (nullable)          | DELETE rows     |
    | model_trust_intersect    | trust_id (nullable)       | DELETE rows     |
    | project_trust_intersect  | trust_id (nullable)       | DELETE rows     |
    | query_result             | trust_id (nullable)       | DELETE rows     |
    | trust_task               | trust_id (NOT NULL)       | DELETE rows     |
    | user_role                | trust_id (nullable)       | DELETE rows     |
    | xnat_project_status      | trust_id (nullable)       | DELETE rows     |
    | cohort_snapshot_status   | trust_id (NOT NULL)       | DELETE rows     |

For the nullable FKs we could either NULL or DELETE — DELETE makes the
intent clearer (a metric/log/result tied to a now-gone trust serves no
purpose and would orphan stats in the UI). The fl_kit_slot row is the
exception: it is kept, unassigned and retired. The slot's FL kit was issued
once and the deleted trust may still hold a copy, so no later trust is given
that slot (FLIP#2550); ``add-fl-kits`` makes a new one.

Contract:

- **stdout** — a single JSON object:

  - ``status: "deleted"`` — hard-delete succeeded. Includes ``trust_id``,
    ``name``, ``retired_fl_kit_slot``, ``fl_servers_not_updated`` (the NVFLARE FL APIs that
    did not accept the retired name; the hub sends it again before each job), and a ``dependent_rows_deleted`` dict
    summarising the cascade.
  - ``status: "not_found"`` — no trust with that name; nothing to do.
    Includes ``name``.
  - ``status: "in_active_job"`` — the trust is in a queued or running FL job;
    nothing is deleted. Includes ``name`` and ``model_ids``, the models whose
    training must be stopped or finish first.

- **stderr** — human-readable logging.
- Exit code 0 on every status; non-zero only on argument errors or
  unexpected exceptions (e.g. an FK we haven't accounted for).

Invoked by ``deploy/aws/scripts/delete-trust.sh`` as a one-off
ECS task (mirrors the ``register-trusts.sh`` pattern). For local dev:
``docker compose exec flip-api uv run python -m flip_api.scripts.delete_trust --name <slot>``.
"""

import argparse
import json
from datetime import datetime, timezone
from typing import Any

from sqlmodel import Session, col, delete, select

from flip_api.auth import trust_key_cache
from flip_api.db.database import get_engine
from flip_api.db.models.main_models import (
    CohortSnapshotStatus,
    FLJob,
    FLJobTrust,
    FLKitSlot,
    FLLogs,
    FLMetrics,
    ModelTrustIntersect,
    ProjectTrustIntersect,
    QueryResult,
    Trust,
    TrustTask,
    XNATProjectStatus,
)
from flip_api.db.models.user_models import UserRole
from flip_api.domain.schemas.actions import TrustAuditAction
from flip_api.domain.schemas.status import JobStatus
from flip_api.fl_services.services.fl_service import disable_retired_clients
from flip_api.trusts_services.utils.audit_helper import audit_trust_action
from flip_api.utils.logger import logger

# (model class, FK field name) for each table that references trust.id.
# fl_kit_slot is handled separately — we NULL the FK rather than delete.
_DEPENDENT_TABLES: tuple[tuple[type, str], ...] = (
    (FLJobTrust, "trust_id"),
    (FLMetrics, "trust"),
    (FLLogs, "trust"),
    (ModelTrustIntersect, "trust_id"),
    (ProjectTrustIntersect, "trust_id"),
    (QueryResult, "trust_id"),
    (TrustTask, "trust_id"),
    (UserRole, "trust_id"),
    (XNATProjectStatus, "trust_id"),
    (CohortSnapshotStatus, "trust_id"),
)


def delete_one_trust(name: str, session: Session) -> dict[str, Any]:
    """Hard-delete a trust by name. Cascades through dependent tables.

    Args:
        name (str): Trust display name (matches ``trust.name`` exactly).
        session (Session): SQLModel session.

    Returns:
        dict[str, Any]: ``{"status": "deleted", ...}`` on success or
        ``{"status": "not_found", "name": name}`` when there's nothing
        to delete, or ``{"status": "in_active_job", ...}`` when the trust is
        in a queued or running FL job.
    """
    name = name.strip()
    trust = session.exec(select(Trust).where(Trust.name == name)).first()
    if trust is None:
        logger.info("Trust %r not found — nothing to delete.", name)
        return {"status": "not_found", "name": name}

    trust_id = trust.id
    trust_name = trust.name

    # Retiring the slot has the FL server drop the trust's client, which would pull it out of a running job, and
    # the job's link to the trust goes with the delete. So the job ends first.
    active_model_ids = session.exec(
        select(FLJob.model_id)
        .join(FLJobTrust, col(FLJobTrust.fl_job_id) == col(FLJob.id))
        .where(
            FLJobTrust.trust_id == trust_id,
            col(FLJob.status).in_((JobStatus.QUEUED, JobStatus.IN_PROGRESS)),
        )
        .distinct()
    ).all()
    if active_model_ids:
        logger.info("Trust %r is in a queued or running FL job — nothing deleted.", trust_name)
        return {"status": "in_active_job", "name": trust_name, "model_ids": [str(m) for m in active_model_ids]}

    # Unassign and retire the FL kit slot: registration never claims a retired slot.
    retired_slot: str | None = None
    slot = session.exec(select(FLKitSlot).where(FLKitSlot.assigned_to_trust_id == trust_id)).first()
    if slot is not None:
        slot.assigned_to_trust_id = None
        slot.assigned_at = None
        slot.retired_at = datetime.now(timezone.utc)
        session.add(slot)
        retired_slot = slot.slot_name

    # Delete dependent rows table-by-table. SQLAlchemy's bulk `delete()`
    # is one statement per table — faster than a row-by-row session.delete()
    # and avoids loading the rows into memory. Routed through
    # session.execute() (not SQLModel's exec(), which only accepts SELECTs).
    deleted_counts: dict[str, int] = {}
    for model, fk_field in _DEPENDENT_TABLES:
        result = session.execute(delete(model).where(getattr(model, fk_field) == trust_id))
        # __tablename__ is set on every SQLModel table class above; cast
        # via getattr so mypy doesn't trip over the loosely-typed `type`
        # element in _DEPENDENT_TABLES. rowcount lives on CursorResult,
        # which session.execute returns for DML.
        table_name: str = getattr(model, "__tablename__")
        deleted_counts[table_name] = result.rowcount  # type: ignore[attr-defined]

    # Write the audit row in the same transaction as the delete so a partial
    # cascade failure rolls back the audit too. `audit_user_id` is None — the
    # deploy CLI runs under bastion IAM, not an authenticated FLIP user. The
    # operator identity lives in CloudTrail (ecs:RunTask issuer), not here.
    audit_trust_action(
        trust_id=trust_id,
        trust_name=trust_name,
        action=TrustAuditAction.DELETED,
        user_id=None,
        session=session,
    )

    session.delete(trust)
    session.commit()

    # Bust the in-process auth cache so a stale entry can't keep the deleted
    # trust authenticating in this worker. Cross-process eviction is bounded
    # by the TTL; the verify-against-live-row step in authenticate_trust
    # closes the residual window safely (db.get returns None → fall-through →
    # 401). The CLI runs in its own process so this call is a no-op locally,
    # but the same service function is also called from the admin endpoint
    # path where invalidation matters.
    trust_key_cache.invalidate()

    # The trust is gone and its slot retired whatever happens here, so nothing may fail the delete now.
    fl_servers_not_updated: list[str] = []
    if retired_slot is not None:
        try:
            fl_servers_not_updated = disable_retired_clients(session)
        except Exception:
            logger.exception("Could not tell the FL servers to refuse retired FL kit slot %r.", retired_slot)
            fl_servers_not_updated = ["unknown"]

    logger.info(
        "Hard-deleted trust %r (id=%s) — retired FL kit slot %r, dependent rows: %s.",
        trust_name,
        trust_id,
        retired_slot,
        deleted_counts,
    )
    return {
        "status": "deleted",
        "trust_id": str(trust_id),
        "name": trust_name,
        "retired_fl_kit_slot": retired_slot,
        "fl_servers_not_updated": fl_servers_not_updated,
        "dependent_rows_deleted": deleted_counts,
    }


def main() -> None:
    """CLI entry point: hard-delete one trust, emit its status JSON to stdout."""
    parser = argparse.ArgumentParser(description="Hard-delete one trust on the hub.")
    parser.add_argument("--name", required=True, help="Trust name (exact match).")
    args = parser.parse_args()

    with Session(get_engine()) as session:
        result = delete_one_trust(args.name, session)

    # Single JSON line on stdout — the deploy script reads this to confirm
    # outcome. Logging went to stderr.
    print(json.dumps(result))


if __name__ == "__main__":
    main()
