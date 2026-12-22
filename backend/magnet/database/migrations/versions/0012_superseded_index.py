"""index for decisions that were replaced (M5.7, D49)

Without it, deleting a decision reads the whole table to see whether an older one points
to it. Nothing deleted decisions before "delete everything".

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-22 18:00:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_index(
        "ix_attributions_superseded_by",
        "attributions",
        ["superseded_by"],
        sqlite_where=sa.text("superseded_by IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("ix_attributions_superseded_by", table_name="attributions")
