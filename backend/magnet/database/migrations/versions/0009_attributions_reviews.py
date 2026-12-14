"""attributions and reviews (M3.11)

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-13 10:00:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | None = None
depends_on: str | None = None


def _enum(name: str, *values: str) -> sa.Enum:
    return sa.Enum(
        *values,
        name=name,
        native_enum=False,
        create_constraint=True,
        length=max(len(v) for v in values),
    )


def upgrade() -> None:
    op.create_table(
        "attributions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("file_id", sa.Integer(), nullable=False),
        sa.Column(
            "outcome",
            _enum("attribution_outcome", "auto", "unsure", "unattributed", "excluded"),
            nullable=False,
        ),
        sa.Column("project_id", sa.Integer(), nullable=True),
        sa.Column("score", sa.Float(), nullable=False),
        sa.Column("margin", sa.Float(), nullable=False),
        sa.Column("candidates_json", sa.Text(), nullable=False),
        sa.Column("checks_json", sa.Text(), nullable=True),
        sa.Column("engine_version", sa.String(length=200), nullable=False),
        sa.Column("context_as_of", sa.Integer(), nullable=False),
        sa.Column("learned_as_of", sa.Integer(), nullable=True),
        sa.Column("decided_at", sa.Integer(), nullable=False),
        sa.Column("has_titles", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("superseded_by", sa.Integer(), nullable=True),
        sa.CheckConstraint(
            "(outcome = 'auto') = (project_id IS NOT NULL)", name=op.f("ck_attributions_project")
        ),
        sa.CheckConstraint("score >= 0 AND score <= 1", name=op.f("ck_attributions_score")),
        sa.CheckConstraint("margin >= 0 AND margin <= 1", name=op.f("ck_attributions_margin")),
        sa.CheckConstraint(
            "superseded_by IS NULL OR superseded_by > id", name=op.f("ck_attributions_newer")
        ),
        sa.ForeignKeyConstraint(
            ["file_id"],
            ["files.id"],
            name=op.f("fk_attributions_file_id_files"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["project_id"], ["projects.id"], name=op.f("fk_attributions_project_id_projects")
        ),
        sa.ForeignKeyConstraint(
            ["superseded_by"],
            ["attributions.id"],
            name=op.f("fk_attributions_superseded_by_attributions"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_attributions")),
    )
    op.create_index("ix_attributions_file_id", "attributions", ["file_id"])
    op.create_index(
        "ix_attributions_current",
        "attributions",
        ["file_id"],
        sqlite_where=sa.text("superseded_by IS NULL"),
    )
    op.create_index("ix_attributions_project_id", "attributions", ["project_id"])
    op.create_index(
        "ix_attributions_titled",
        "attributions",
        ["context_as_of"],
        sqlite_where=sa.text("has_titles = 1"),
    )
    op.create_table(
        "reviews",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("attribution_id", sa.Integer(), nullable=False),
        sa.Column(
            "verdict", _enum("review_verdict", "correct", "incorrect", "skipped"), nullable=False
        ),
        sa.Column("correct_project_id", sa.Integer(), nullable=True),
        sa.Column("reviewed_at", sa.Integer(), nullable=False),
        sa.Column("via", _enum("review_via", "inbox", "sample", "search"), nullable=False),
        sa.CheckConstraint(
            "verdict != 'skipped' OR correct_project_id IS NULL",
            name=op.f("ck_reviews_skipped_no_project"),
        ),
        sa.ForeignKeyConstraint(
            ["attribution_id"],
            ["attributions.id"],
            name=op.f("fk_reviews_attribution_id_attributions"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["correct_project_id"],
            ["projects.id"],
            name=op.f("fk_reviews_correct_project_id_projects"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_reviews")),
    )
    op.create_index("ix_reviews_attribution_id", "reviews", ["attribution_id"])
    op.create_index("ix_reviews_reviewed_at", "reviews", ["reviewed_at"])


def downgrade() -> None:
    op.drop_index("ix_reviews_reviewed_at", table_name="reviews")
    op.drop_index("ix_reviews_attribution_id", table_name="reviews")
    op.drop_table("reviews")
    op.drop_index("ix_attributions_titled", table_name="attributions")
    op.drop_index("ix_attributions_project_id", table_name="attributions")
    op.drop_index("ix_attributions_current", table_name="attributions")
    op.drop_index("ix_attributions_file_id", table_name="attributions")
    op.drop_table("attributions")
