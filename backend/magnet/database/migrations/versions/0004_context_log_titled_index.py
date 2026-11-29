"""context_log partial index on rows still holding a title (title retention, M1.22)

Revision ID: 0004
Revises: 0003
Create Date: 2026-11-29 10:00:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_index(
        "ix_context_log_titled_ts",
        "context_log",
        ["ts"],
        unique=False,
        sqlite_where=sa.text("window_title IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("ix_context_log_titled_ts", table_name="context_log")
