"""ORM models. Tables are added by the task that first needs them (see docs/roadmap.md).

Conventions (spec §9): integer primary keys, timestamps as UTC milliseconds
(``int``), schema changes only through Alembic migrations, anything exposed in
URLs uses a random ``public_id``. Enumerations are stored as their string value
with a CHECK constraint.
"""

from __future__ import annotations

import secrets
from enum import StrEnum

from sqlalchemy import (
    Boolean,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    String,
    Text,
    UniqueConstraint,
    false,
    text,
    true,
)
from sqlalchemy import Enum as SAEnum
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from magnet.core.observations import ContextEvent as ContextEvent  # re-exported

# Deterministic constraint names, required for SQLite batch migrations.
NAMING_CONVENTION = {
    "ix": "ix_%(column_0_N_label)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


def _enum[E: StrEnum](enum_cls: type[E], name: str) -> SAEnum:
    return SAEnum(
        enum_cls,
        name=name,
        native_enum=False,
        create_constraint=True,
        validate_strings=True,
        values_callable=lambda members: [m.value for m in members],
        length=max(len(m.value) for m in enum_cls),
    )


def new_public_id() -> str:
    return secrets.token_urlsafe(16)


# ------------------------------------------------------------------ enums


class FileStatus(StrEnum):
    PRESENT = "present"
    MISSING = "missing"
    MOVED_PROBABLE = "moved_probable"


class HashKind(StrEnum):
    FULL = "full"
    PARTIAL = "partial"


class FileEventType(StrEnum):
    CREATED = "created"
    MODIFIED = "modified"
    RENAMED = "renamed"
    MOVED = "moved"
    DELETED = "deleted"


class FileEventSource(StrEnum):
    WATCHER = "watcher"
    RESCAN = "rescan"
    STARTUP = "startup"
    RECONCILE = "reconcile"
    USN = "usn"


class OriginSource(StrEnum):
    ZONE_IDENTIFIER = "zone_identifier"
    BROWSER_HISTORY = "browser_history"
    RECENT_ITEMS = "recent_items"
    SCREENSHOT = "screenshot"


class ExclusionKind(StrEnum):
    PROCESS = "process"  # executable name, case-insensitive exact match
    TITLE_REGEX = "title_regex"  # regex, case-insensitive search in the window title
    PATH = "path"  # folder prefix
    EXTENSION = "extension"  # file extension incl. the dot


# ------------------------------------------------------------------ M0.6


class SettingRow(Base):
    """User-editable settings stored in the database (spec §9 ``settings``)."""

    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(200), primary_key=True)
    value_json: Mapped[str] = mapped_column(Text, nullable=False)


class EngineStateRow(Base):
    """Engine bookkeeping: last run time, versions, watcher checkpoints (spec §9)."""

    __tablename__ = "engine_state"

    key: Mapped[str] = mapped_column(String(200), primary_key=True)
    value: Mapped[str] = mapped_column(Text, nullable=False)


# ------------------------------------------------------------------ M1.1 observations


class ContextLogRow(Base):
    """One context observation (spec §5.2). Append-only.

    Stores raw facts only — no project resolution (architecture D4). For an
    excluded app only ``ts``, ``event`` and ``excluded = True`` are filled.
    """

    __tablename__ = "context_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ts: Mapped[int] = mapped_column(Integer, nullable=False)
    event: Mapped[ContextEvent] = mapped_column(_enum(ContextEvent, "context_event"))
    process_name: Mapped[str | None] = mapped_column(String(260))
    exe_path: Mapped[str | None] = mapped_column(Text)
    pid: Mapped[int | None] = mapped_column(Integer)
    hwnd: Mapped[int | None] = mapped_column(Integer)
    window_title: Mapped[str | None] = mapped_column(Text)
    title_redacted: Mapped[bool] = mapped_column(Boolean, server_default=false(), default=False)
    idle: Mapped[bool] = mapped_column(Boolean, server_default=false(), default=False)
    excluded: Mapped[bool] = mapped_column(Boolean, server_default=false(), default=False)

    __table_args__ = (
        Index("ix_context_log_ts", "ts"),
        # Title retention (M1.22) visits only rows that still hold a title.
        Index(
            "ix_context_log_titled_ts",
            "ts",
            sqlite_where=text("window_title IS NOT NULL"),
        ),
    )


class FileRow(Base):
    """A filesystem object Magnet references (spec §4.2, §5.4). Never deleted."""

    __tablename__ = "files"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(32), unique=True, default=new_public_id)
    volume_serial: Mapped[int | None] = mapped_column(Integer)
    file_id_128: Mapped[bytes | None] = mapped_column(LargeBinary(16))
    original_name: Mapped[str] = mapped_column(Text)
    current_path: Mapped[str] = mapped_column(Text)
    size: Mapped[int | None] = mapped_column(Integer)
    file_type: Mapped[str | None] = mapped_column(String(40))
    sha256: Mapped[str | None] = mapped_column(String(64))
    hash_kind: Mapped[HashKind | None] = mapped_column(_enum(HashKind, "hash_kind"))
    fs_created_at: Mapped[int | None] = mapped_column(Integer)
    fs_modified_at: Mapped[int | None] = mapped_column(Integer)
    exif_capture_at: Mapped[int | None] = mapped_column(Integer)
    first_seen_at: Mapped[int] = mapped_column(Integer)  # arrival time
    last_seen_at: Mapped[int] = mapped_column(Integer)
    status: Mapped[FileStatus] = mapped_column(
        _enum(FileStatus, "file_status"), default=FileStatus.PRESENT
    )
    # Architecture D1a: inside a registered project path at arrival.
    in_project_path: Mapped[bool] = mapped_column(Boolean, server_default=false(), default=False)
    # Spec §5.3 startup catch-up: arrived while the engine was not running.
    arrived_while_not_running: Mapped[bool] = mapped_column(
        Boolean, server_default=false(), default=False
    )
    # Architecture D17: already present at Magnet's first start. Followed, never
    # attributed, never in the inbox, excluded from accuracy metrics.
    baseline: Mapped[bool] = mapped_column(Boolean, server_default=false(), default=False)
    # current_path case-folded by Python (SQLite's lower() only folds ASCII, so
    # "ÉCOLE" would never match "école"). Kept in sync by the files repository.
    path_key: Mapped[str] = mapped_column(Text, server_default="", default="")

    __table_args__ = (
        UniqueConstraint("volume_serial", "file_id_128"),
        Index("ix_files_current_path", "current_path"),
        Index("ix_files_first_seen_at", "first_seen_at"),
        Index("ix_files_path_key", "path_key"),
    )


class FileEventRow(Base):
    """One filesystem event for a known file (spec §9). Append-only."""

    __tablename__ = "file_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    file_id: Mapped[int] = mapped_column(ForeignKey("files.id", ondelete="RESTRICT"))
    event_type: Mapped[FileEventType] = mapped_column(_enum(FileEventType, "file_event_type"))
    old_path: Mapped[str | None] = mapped_column(Text)
    new_path: Mapped[str | None] = mapped_column(Text)
    ts: Mapped[int] = mapped_column(Integer)
    source: Mapped[FileEventSource] = mapped_column(_enum(FileEventSource, "file_event_source"))

    __table_args__ = (Index("ix_file_events_file_id_ts", "file_id", "ts"),)


class FileOriginRow(Base):
    """Where a file came from, one row per source (spec §5.5)."""

    __tablename__ = "file_origins"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    file_id: Mapped[int] = mapped_column(ForeignKey("files.id", ondelete="RESTRICT"))
    source: Mapped[OriginSource] = mapped_column(_enum(OriginSource, "origin_source"))
    zone_id: Mapped[int | None] = mapped_column(Integer)
    host_url: Mapped[str | None] = mapped_column(Text)
    referrer_url: Mapped[str | None] = mapped_column(Text)
    tab_url: Mapped[str | None] = mapped_column(Text)
    download_started_at: Mapped[int | None] = mapped_column(Integer)
    raw_json: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (UniqueConstraint("file_id", "source"),)


class ExcludedPatternRow(Base):
    """Privacy exclusion applied before storage (spec §10). Default rows ship enabled."""

    __tablename__ = "excluded_patterns"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[ExclusionKind] = mapped_column(_enum(ExclusionKind, "exclusion_kind"))
    pattern: Mapped[str] = mapped_column(Text)
    enabled: Mapped[bool] = mapped_column(Boolean, server_default=true(), default=True)
    is_default: Mapped[bool] = mapped_column(Boolean, server_default=false(), default=False)

    __table_args__ = (UniqueConstraint("kind", "pattern"),)
