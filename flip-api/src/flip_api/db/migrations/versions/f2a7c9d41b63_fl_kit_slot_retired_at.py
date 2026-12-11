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

"""fl_kit_slot: retired_at

When the slot's trust was deleted. A retired slot is never claimed by a later registration (FLIP#2550). Existing slots
start NULL: the hub has no record of which free slots a deleted trust once held.

Revision ID: f2a7c9d41b63
Revises: d4f6b8a1c2e3
Create Date: 2026-12-11 19:30:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f2a7c9d41b63"  # pragma: allowlist secret
down_revision: str | None = "d4f6b8a1c2e3"  # pragma: allowlist secret
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Apply this revision."""
    op.add_column("fl_kit_slot", sa.Column("retired_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    """Revert this revision."""
    op.drop_column("fl_kit_slot", "retired_at")
