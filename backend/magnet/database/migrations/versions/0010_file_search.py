"""file search index: names, window title at arrival, origin domains (M4.1, D39)

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-22 12:00:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | None = None
depends_on: str | None = None

_ADD = (
    "INSERT INTO file_search_fts (rowid, names, title, domains) "
    "VALUES (new.file_id, new.names, new.title, new.domains);"
)
_REMOVE = (
    "INSERT INTO file_search_fts (file_search_fts, rowid, names, title, domains) "
    "VALUES ('delete', old.file_id, old.names, old.title, old.domains);"
)


def upgrade() -> None:
    op.create_table(
        "file_search",
        sa.Column("file_id", sa.Integer(), nullable=False),
        sa.Column("names", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=True),
        sa.Column("title_at", sa.Integer(), nullable=True),
        sa.Column("domains", sa.Text(), nullable=False),
        sa.CheckConstraint(
            "(title IS NULL) = (title_at IS NULL)", name=op.f("ck_file_search_title_at")
        ),
        sa.ForeignKeyConstraint(
            ["file_id"],
            ["files.id"],
            name=op.f("fk_file_search_file_id_files"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("file_id", name=op.f("pk_file_search")),
    )
    op.create_index(
        "ix_file_search_titled",
        "file_search",
        ["title_at"],
        sqlite_where=sa.text("title IS NOT NULL"),
    )
    # The text lives in file_search; this table holds only the index over it. Trigrams
    # find any part of a word of 3 characters or more, in any case, with or without
    # accents.
    op.execute(
        "CREATE VIRTUAL TABLE file_search_fts USING fts5(names, title, domains, "
        "content='file_search', content_rowid='file_id', "
        "tokenize='trigram remove_diacritics 1')"
    )
    # Without this, removed text stays in old parts of the index until FTS5 merges them:
    # a title cleared after 30 days would still be in the file (D2a).
    op.execute("INSERT INTO file_search_fts (file_search_fts, rank) VALUES ('secure-delete', 1)")
    op.execute(f"CREATE TRIGGER tr_file_search_insert AFTER INSERT ON file_search BEGIN {_ADD} END")
    op.execute(
        "CREATE TRIGGER tr_file_search_update AFTER UPDATE ON file_search "
        f"BEGIN {_REMOVE} {_ADD} END"
    )
    op.execute(
        f"CREATE TRIGGER tr_file_search_delete AFTER DELETE ON file_search BEGIN {_REMOVE} END"
    )


def downgrade() -> None:
    op.execute("DROP TABLE file_search_fts")
    op.drop_index("ix_file_search_titled", table_name="file_search")
    op.drop_table("file_search")  # its triggers go with it
