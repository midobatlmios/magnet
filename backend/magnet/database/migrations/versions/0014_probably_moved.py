"""where a missing file probably is now, and an index to find its content (M6.3, D58)

``moved_to_id`` points from the record of a file that is gone to the one on another drive
that has its content. Added with plain SQL: alembic copies the whole table to add a foreign
key, and this one is large and has other tables pointing to it.

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-23 22:00:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE files ADD COLUMN moved_to_id INTEGER "
        "CONSTRAINT fk_files_moved_to_id_files REFERENCES files (id)"
    )
    op.create_index(
        "uq_files_moved_to_id",
        "files",
        ["moved_to_id"],
        unique=True,
        sqlite_where=sa.text("moved_to_id IS NOT NULL"),
    )
    op.create_index(
        "ix_files_status_sha256",
        "files",
        ["status", "sha256"],
        sqlite_where=sa.text("sha256 IS NOT NULL"),
    )


def downgrade() -> None:
    op.execute("UPDATE files SET status = 'missing' WHERE status = 'moved_probable'")
    op.drop_index("ix_files_status_sha256", table_name="files")
    op.drop_index("uq_files_moved_to_id", table_name="files")
    op.execute("ALTER TABLE files DROP COLUMN moved_to_id")
