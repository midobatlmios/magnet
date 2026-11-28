"""observation tables

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-28
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:

    op.create_table(
        "context_log",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("ts", sa.Integer(), nullable=False),
        sa.Column(
            "event",
            sa.Enum(
                "foreground",
                "title_change",
                "poll",
                "idle_start",
                "idle_end",
                "lock",
                "unlock",
                "suspend",
                "resume",
                "paused",
                "unpaused",
                "engine_start",
                "engine_stop",
                name="context_event",
                native_enum=False,
                create_constraint=True,
            ),
            nullable=False,
        ),
        sa.Column("process_name", sa.String(length=260), nullable=True),
        sa.Column("exe_path", sa.Text(), nullable=True),
        sa.Column("pid", sa.Integer(), nullable=True),
        sa.Column("hwnd", sa.Integer(), nullable=True),
        sa.Column("window_title", sa.Text(), nullable=True),
        sa.Column("title_redacted", sa.Boolean(), server_default=sa.text("0"), nullable=False),
        sa.Column("idle", sa.Boolean(), server_default=sa.text("0"), nullable=False),
        sa.Column("excluded", sa.Boolean(), server_default=sa.text("0"), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_context_log")),
    )
    with op.batch_alter_table("context_log", schema=None) as batch_op:
        batch_op.create_index("ix_context_log_ts", ["ts"], unique=False)

    op.create_table(
        "excluded_patterns",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column(
            "kind",
            sa.Enum(
                "process",
                "title_regex",
                "path",
                "extension",
                name="exclusion_kind",
                native_enum=False,
                create_constraint=True,
            ),
            nullable=False,
        ),
        sa.Column("pattern", sa.Text(), nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.text("1"), nullable=False),
        sa.Column("is_default", sa.Boolean(), server_default=sa.text("0"), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_excluded_patterns")),
        sa.UniqueConstraint("kind", "pattern", name=op.f("uq_excluded_patterns_kind_pattern")),
    )
    op.create_table(
        "files",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("public_id", sa.String(length=32), nullable=False),
        sa.Column("volume_serial", sa.Integer(), nullable=True),
        sa.Column("file_id_128", sa.LargeBinary(length=16), nullable=True),
        sa.Column("original_name", sa.Text(), nullable=False),
        sa.Column("current_path", sa.Text(), nullable=False),
        sa.Column("size", sa.Integer(), nullable=True),
        sa.Column("file_type", sa.String(length=40), nullable=True),
        sa.Column("sha256", sa.String(length=64), nullable=True),
        sa.Column(
            "hash_kind",
            sa.Enum("full", "partial", name="hash_kind", native_enum=False, create_constraint=True),
            nullable=True,
        ),
        sa.Column("fs_created_at", sa.Integer(), nullable=True),
        sa.Column("fs_modified_at", sa.Integer(), nullable=True),
        sa.Column("exif_capture_at", sa.Integer(), nullable=True),
        sa.Column("first_seen_at", sa.Integer(), nullable=False),
        sa.Column("last_seen_at", sa.Integer(), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "present",
                "missing",
                "moved_probable",
                name="file_status",
                native_enum=False,
                create_constraint=True,
            ),
            nullable=False,
        ),
        sa.Column("in_project_path", sa.Boolean(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "arrived_while_not_running", sa.Boolean(), server_default=sa.text("0"), nullable=False
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_files")),
        sa.UniqueConstraint("public_id", name=op.f("uq_files_public_id")),
        sa.UniqueConstraint(
            "volume_serial", "file_id_128", name=op.f("uq_files_volume_serial_file_id_128")
        ),
    )
    with op.batch_alter_table("files", schema=None) as batch_op:
        batch_op.create_index("ix_files_current_path", ["current_path"], unique=False)
        batch_op.create_index("ix_files_first_seen_at", ["first_seen_at"], unique=False)

    op.create_table(
        "file_events",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("file_id", sa.Integer(), nullable=False),
        sa.Column(
            "event_type",
            sa.Enum(
                "created",
                "modified",
                "renamed",
                "moved",
                "deleted",
                name="file_event_type",
                native_enum=False,
                create_constraint=True,
            ),
            nullable=False,
        ),
        sa.Column("old_path", sa.Text(), nullable=True),
        sa.Column("new_path", sa.Text(), nullable=True),
        sa.Column("ts", sa.Integer(), nullable=False),
        sa.Column(
            "source",
            sa.Enum(
                "watcher",
                "rescan",
                "startup",
                "reconcile",
                "usn",
                name="file_event_source",
                native_enum=False,
                create_constraint=True,
            ),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["file_id"],
            ["files.id"],
            name=op.f("fk_file_events_file_id_files"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_file_events")),
    )
    with op.batch_alter_table("file_events", schema=None) as batch_op:
        batch_op.create_index("ix_file_events_file_id_ts", ["file_id", "ts"], unique=False)

    op.create_table(
        "file_origins",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("file_id", sa.Integer(), nullable=False),
        sa.Column(
            "source",
            sa.Enum(
                "zone_identifier",
                "browser_history",
                "recent_items",
                "screenshot",
                name="origin_source",
                native_enum=False,
                create_constraint=True,
            ),
            nullable=False,
        ),
        sa.Column("zone_id", sa.Integer(), nullable=True),
        sa.Column("host_url", sa.Text(), nullable=True),
        sa.Column("referrer_url", sa.Text(), nullable=True),
        sa.Column("tab_url", sa.Text(), nullable=True),
        sa.Column("download_started_at", sa.Integer(), nullable=True),
        sa.Column("raw_json", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(
            ["file_id"],
            ["files.id"],
            name=op.f("fk_file_origins_file_id_files"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_file_origins")),
        sa.UniqueConstraint("file_id", "source", name=op.f("uq_file_origins_file_id_source")),
    )

    _seed_default_exclusions()


# Spec §10 default exclusions, plus Firefox private windows (environment.md).
# Frozen here on purpose: later migrations add or change defaults, never this list.
# Process names match case-insensitively; title patterns are case-insensitive regexes.
DEFAULT_EXCLUSIONS: list[tuple[str, str]] = [
    # Password managers
    ("process", "keepass.exe"),
    ("process", "keepassxc.exe"),
    ("process", "1password.exe"),
    ("process", "bitwarden.exe"),
    ("process", "dashlane.exe"),
    # Windows security prompts and credential dialogs
    ("process", "consent.exe"),
    ("process", "credentialuibroker.exe"),
    ("process", "lockapp.exe"),
    # Private browsing windows (browser marks them in the title)
    ("title_regex", r"InPrivate"),
    ("title_regex", r"Private Browsing"),
    ("title_regex", r"Incognito"),
    # Sensitive title words
    ("title_regex", r"password"),  # deliberately broad: safer to over-exclude
    ("title_regex", r"\bsign[ -]?in\b"),
    ("title_regex", r"\blog[ -]?in\b"),
    ("title_regex", r"\bbank"),
    ("title_regex", r"\bOTP\b"),
    ("title_regex", r"verification code"),
]


def _seed_default_exclusions() -> None:
    table = sa.table(
        "excluded_patterns",
        sa.column("kind", sa.String),
        sa.column("pattern", sa.Text),
        sa.column("enabled", sa.Boolean),
        sa.column("is_default", sa.Boolean),
    )
    op.bulk_insert(
        table,
        [
            {"kind": kind, "pattern": pattern, "enabled": True, "is_default": True}
            for kind, pattern in DEFAULT_EXCLUSIONS
        ],
    )


def downgrade() -> None:

    op.drop_table("file_origins")
    with op.batch_alter_table("file_events", schema=None) as batch_op:
        batch_op.drop_index("ix_file_events_file_id_ts")

    op.drop_table("file_events")
    with op.batch_alter_table("files", schema=None) as batch_op:
        batch_op.drop_index("ix_files_first_seen_at")
        batch_op.drop_index("ix_files_current_path")

    op.drop_table("files")
    op.drop_table("excluded_patterns")
    with op.batch_alter_table("context_log", schema=None) as batch_op:
        batch_op.drop_index("ix_context_log_ts")

    op.drop_table("context_log")
