"""the project picked in the tray, with its history (M5.8, D50)

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-22 20:00:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "project_focus",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("set_at", sa.Integer(), nullable=False),
        sa.Column("project_id", sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(
            ["project_id"], ["projects.id"], name=op.f("fk_project_focus_project_id_projects")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_project_focus")),
    )
    op.create_index("ix_project_focus_set_at", "project_focus", ["set_at"])


def downgrade() -> None:
    op.drop_index("ix_project_focus_set_at", table_name="project_focus")
    op.drop_table("project_focus")
