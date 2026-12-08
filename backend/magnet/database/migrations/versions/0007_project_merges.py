"""project_merges (M3.4)

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-08 20:00:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "project_merges",
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("into_id", sa.Integer(), nullable=False),
        sa.Column("merged_at", sa.Integer(), nullable=False),
        sa.CheckConstraint("project_id != into_id", name=op.f("ck_project_merges_not_itself")),
        sa.ForeignKeyConstraint(
            ["project_id"], ["projects.id"], name=op.f("fk_project_merges_project_id_projects")
        ),
        sa.ForeignKeyConstraint(
            ["into_id"], ["projects.id"], name=op.f("fk_project_merges_into_id_projects")
        ),
        sa.PrimaryKeyConstraint("project_id", name=op.f("pk_project_merges")),
    )


def downgrade() -> None:
    op.drop_table("project_merges")
