"""the app in front at arrival, in the search index (M4.4, D42)

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-22 14:00:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    # A plain ADD COLUMN: rebuilding the table would drop its triggers.
    op.add_column("file_search", sa.Column("app", sa.Text(), nullable=True))
    op.create_index(
        "ix_file_search_app",
        "file_search",
        ["app"],
        sqlite_where=sa.text("app IS NOT NULL"),
    )
    # The index job writes the rows again, with the app, when the engine starts. Nothing
    # is lost: they are made from other tables, and titles expire there at the same time.
    op.execute("DELETE FROM file_search")


def downgrade() -> None:
    op.drop_index("ix_file_search_app", table_name="file_search")
    op.execute("ALTER TABLE file_search DROP COLUMN app")
