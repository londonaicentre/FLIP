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

"""trust auto-upgrade: who last changed it

Who last changed a trust's automatic-upgrade settings or cleared a failed upgrade, when, and as whom: the trust's own
admin (SITE) or hub support (HUB), the decisionmaker type project decisions use (FLIP#2177). Existing trusts have no
recorded change: all three columns start NULL and nothing is backfilled.

Revision ID: d4f6b8a1c2e3
Revises: a91d3c5e7b20
Create Date: 2026-11-30 23:00:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "d4f6b8a1c2e3"  # pragma: allowlist secret
down_revision: str | None = "a91d3c5e7b20"  # pragma: allowlist secret
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_COLUMNS: list[sa.Column] = [
    sa.Column("auto_upgrade_changed_by", sa.Uuid(), nullable=True),
    sa.Column("auto_upgrade_changed_at", sa.DateTime(), nullable=True),
    sa.Column(
        "auto_upgrade_changed_as",
        postgresql.ENUM("HUB", "SITE", name="decisionmaker", create_type=False),
        nullable=True,
    ),
]


def upgrade() -> None:
    """Apply this revision."""
    for column in _COLUMNS:
        op.add_column("trust", column.copy())


def downgrade() -> None:
    """Revert this revision."""
    for column in reversed(_COLUMNS):
        op.drop_column("trust", column.name)
