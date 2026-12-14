"""activity_sessions and session_projects (M3.5)

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-09 10:00:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | None = None
depends_on: str | None = None

END_REASONS = ("idle", "lock", "sleep", "switch", "pause", "stop")


def upgrade() -> None:
    op.create_table(
        "activity_sessions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("started_at", sa.Integer(), nullable=False),
        sa.Column("ended_at", sa.Integer(), nullable=True),
        sa.Column(
            "end_reason",
            sa.Enum(
                *END_REASONS,
                name="session_end_reason",
                native_enum=False,
                create_constraint=True,
                length=6,
            ),
            nullable=True,
        ),
        sa.CheckConstraint(
            "(ended_at IS NULL AND end_reason IS NULL) "
            "OR (ended_at IS NOT NULL AND end_reason IS NOT NULL AND ended_at >= started_at)",
            name=op.f("ck_activity_sessions_end"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_activity_sessions")),
    )
    op.create_index(op.f("ix_activity_sessions_started_at"), "activity_sessions", ["started_at"])
    op.create_table(
        "session_projects",
        sa.Column("session_id", sa.Integer(), nullable=False),
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("share", sa.Float(), nullable=False),
        sa.Column("confidence", sa.Float(), nullable=False),
        sa.CheckConstraint("share > 0 AND share <= 1", name=op.f("ck_session_projects_share")),
        sa.CheckConstraint(
            "confidence > 0 AND confidence <= 1", name=op.f("ck_session_projects_confidence")
        ),
        sa.ForeignKeyConstraint(
            ["session_id"],
            ["activity_sessions.id"],
            name=op.f("fk_session_projects_session_id_activity_sessions"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
            name=op.f("fk_session_projects_project_id_projects"),
        ),
        sa.PrimaryKeyConstraint("session_id", "project_id", name=op.f("pk_session_projects")),
    )
    op.create_index(op.f("ix_session_projects_project_id"), "session_projects", ["project_id"])


def downgrade() -> None:
    op.drop_index(op.f("ix_session_projects_project_id"), table_name="session_projects")
    op.drop_table("session_projects")
    op.drop_index(op.f("ix_activity_sessions_started_at"), table_name="activity_sessions")
    op.drop_table("activity_sessions")
