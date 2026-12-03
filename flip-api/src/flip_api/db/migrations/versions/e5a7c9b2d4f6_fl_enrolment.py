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

"""fl enrolment

A trust enrolling an FL key it made itself (FLIP#1851): the ``fl_enrolment`` table, which holds the
public half of each request and what the hub decided, and five FL_ENROLMENT_* values in
``trustauditaction``.

Revision ID: e5a7c9b2d4f6
Revises: d4f6b8a1c2e3
Create Date: 2026-12-03 10:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "e5a7c9b2d4f6"  # pragma: allowlist secret
down_revision: str | None = "d4f6b8a1c2e3"  # pragma: allowlist secret
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_AUDIT_ACTIONS = (
    "FL_ENROLMENT_REQUESTED",
    "FL_ENROLMENT_APPROVED",
    "FL_ENROLMENT_REJECTED",
    "FL_ENROLMENT_RENEWED",
    "FL_ENROLMENT_REVOKED",
)


def upgrade() -> None:
    """Apply this revision."""
    # Autocommit block: a value cannot be added and used in the same transaction.
    with op.get_context().autocommit_block():
        for action in _AUDIT_ACTIONS:
            op.execute(f"ALTER TYPE trustauditaction ADD VALUE IF NOT EXISTS '{action}'")
    op.create_table(
        "fl_enrolment",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("trust_id", sa.Uuid(), nullable=False),
        # flbackend already exists (fl_nets.fl_backend).
        sa.Column(
            "fl_backend", postgresql.ENUM("NVFLARE", "FLOWER", name="flbackend", create_type=False), nullable=False
        ),
        sa.Column("public_material", sa.Text(), nullable=False),
        sa.Column("fingerprint", sa.String(), nullable=False),
        sa.Column(
            "status",
            sa.Enum("PENDING", "APPROVED", "REJECTED", "SUPERSEDED", name="flenrolmentstatus"),
            nullable=False,
        ),
        sa.Column("requested_at", sa.DateTime(), nullable=False),
        sa.Column("decided_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("decided_at", sa.DateTime(), nullable=True),
        sa.Column("certificates", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("expires_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(["trust_id"], ["trust.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_fl_enrolment_fingerprint"), "fl_enrolment", ["fingerprint"], unique=False)
    op.create_index(op.f("ix_fl_enrolment_trust_id"), "fl_enrolment", ["trust_id"], unique=False)


def downgrade() -> None:
    """Revert this revision.

    Postgres cannot drop an enum value, so the five stay in ``trustauditaction``; the rows that use them
    are deleted, as older code cannot read them. A trust that enrolled its own key has no FL credential
    once the table is gone, until it is given a centrally provisioned kit again.
    """
    actions = ", ".join(f"'{action}'" for action in _AUDIT_ACTIONS)
    op.execute(f"DELETE FROM trusts_audit WHERE action IN ({actions})")
    op.drop_index(op.f("ix_fl_enrolment_trust_id"), table_name="fl_enrolment")
    op.drop_index(op.f("ix_fl_enrolment_fingerprint"), table_name="fl_enrolment")
    op.drop_table("fl_enrolment")
    # drop_table leaves the enum type behind, and the next upgrade would fail on "type already exists".
    op.execute("DROP TYPE IF EXISTS flenrolmentstatus")
