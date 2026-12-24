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
    CheckConstraint,
    Float,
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
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, validates

# Shared with the pure attribution engine, so defined in core; re-exported here.
from magnet.core.observations import AliasKind as AliasKind
from magnet.core.observations import ContextEvent as ContextEvent
from magnet.core.observations import OriginSource as OriginSource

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


class ExclusionKind(StrEnum):
    PROCESS = "process"  # executable name, case-insensitive exact match
    TITLE_REGEX = "title_regex"  # regex, case-insensitive search in the window title
    PATH = "path"  # folder prefix
    EXTENSION = "extension"  # file extension incl. the dot


class AliasSource(StrEnum):
    USER = "user"
    DISCOVERED = "discovered"
    LEARNED = "learned"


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
    # Only with ``moved_probable`` (M6.3): the file on another drive with this content.
    moved_to_id: Mapped[int | None] = mapped_column(ForeignKey("files.id"))

    __table_args__ = (
        UniqueConstraint("volume_serial", "file_id_128"),
        # One file takes the place of one other.
        Index(
            "uq_files_moved_to_id",
            "moved_to_id",
            unique=True,
            sqlite_where=text("moved_to_id IS NOT NULL"),
        ),
        Index(
            "ix_files_status_sha256",
            "status",
            "sha256",
            sqlite_where=text("sha256 IS NOT NULL"),
        ),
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


# The full-text table over ``file_search`` and its own hidden tables. SQLAlchemy cannot
# describe them, so they are left out when models and migrations are compared.
SEARCH_FTS = "file_search_fts"


def is_mapped(name: str | None, type_: str, _parents: object = None) -> bool:
    """Alembic ``include_name``: everything but the full-text tables."""
    return type_ != "table" or name is None or not name.startswith(SEARCH_FTS)


class FileSearchRow(Base):
    """What a file can be found by (spec §7, D39, D42); written by ``search/index.py``.

    Triggers copy the text into ``file_search_fts``. ``title_at`` is when the title was
    seen: retention clears both together (D2a). ``app`` is a process name in lower case;
    it stays, as in ``context_log``.
    """

    __tablename__ = "file_search"

    file_id: Mapped[int] = mapped_column(
        ForeignKey("files.id", ondelete="RESTRICT"), primary_key=True
    )
    names: Mapped[str] = mapped_column(Text)
    title: Mapped[str | None] = mapped_column(Text)
    title_at: Mapped[int | None] = mapped_column(Integer)
    domains: Mapped[str] = mapped_column(Text)
    app: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        CheckConstraint("(title IS NULL) = (title_at IS NULL)", name="title_at"),
        Index("ix_file_search_titled", "title_at", sqlite_where=text("title IS NOT NULL")),
        Index("ix_file_search_app", "app", sqlite_where=text("app IS NOT NULL")),
    )


class ExcludedPatternRow(Base):
    """Privacy exclusion applied before storage (spec §10). Default rows ship enabled."""

    __tablename__ = "excluded_patterns"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[ExclusionKind] = mapped_column(_enum(ExclusionKind, "exclusion_kind"))
    pattern: Mapped[str] = mapped_column(Text)
    enabled: Mapped[bool] = mapped_column(Boolean, server_default=true(), default=True)
    is_default: Mapped[bool] = mapped_column(Boolean, server_default=false(), default=False)

    __table_args__ = (UniqueConstraint("kind", "pattern"),)


# ------------------------------------------------------------------ M2.0a project registry


class ProjectRow(Base):
    """A registered project (spec §4.1). It may have no folder at all."""

    __tablename__ = "projects"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(32), unique=True, default=new_public_id)
    name: Mapped[str] = mapped_column(Text)
    type: Mapped[str | None] = mapped_column(String(40))
    stage: Mapped[str | None] = mapped_column(String(40))  # free text (spec §4.1)
    description: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[int] = mapped_column(Integer)
    updated_at: Mapped[int] = mapped_column(Integer)
    last_activity_at: Mapped[int | None] = mapped_column(Integer)
    archived: Mapped[bool] = mapped_column(Boolean, server_default=false(), default=False)


class ProjectPathRow(Base):
    """A folder of a project: zero or more each, a folder belongs to one project only."""

    __tablename__ = "project_paths"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    path: Mapped[str] = mapped_column(Text)
    path_key: Mapped[str] = mapped_column(Text, unique=True)  # as files.path_key
    volume_serial: Mapped[int | None] = mapped_column(Integer)
    is_primary: Mapped[bool] = mapped_column(Boolean, server_default=false(), default=False)

    __table_args__ = (
        Index("ix_project_paths_project_id", "project_id"),
        Index(
            "uq_project_paths_one_primary",
            "project_id",
            unique=True,
            sqlite_where=text("is_primary = 1"),
        ),
    )

    @validates("path")
    def _sync_key(self, _name: str, value: str) -> str:
        self.path_key = value.casefold()
        return value


class ProjectAliasRow(Base):
    """Another name, domain or URL for a project (spec §4.1).

    Two projects may share an alias (e.g. the same client): matching then sees both
    candidates, which is the honest answer. Only exact repeats are refused.
    """

    __tablename__ = "project_aliases"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    kind: Mapped[AliasKind] = mapped_column(_enum(AliasKind, "alias_kind"))
    value: Mapped[str] = mapped_column(Text)
    value_key: Mapped[str] = mapped_column(Text)  # case-folded, for matching
    source: Mapped[AliasSource] = mapped_column(_enum(AliasSource, "alias_source"))

    __table_args__ = (
        UniqueConstraint("project_id", "kind", "value_key"),
        Index("ix_project_aliases_kind_value_key", "kind", "value_key"),
    )

    @validates("value")
    def _sync_key(self, _name: str, value: str) -> str:
        self.value_key = value.casefold()
        return value


# ------------------------------------------------------------------ M3.1 rest of the registry


class RepositoryRow(Base):
    """A Git repository inside a project (spec §4.1, §5.1).

    A repository nested in a registered project belongs to that project. ``remote_url``
    must be stored without user name, password or token (M3.3).
    """

    __tablename__ = "repositories"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    path: Mapped[str] = mapped_column(Text)
    path_key: Mapped[str] = mapped_column(Text, unique=True)  # as files.path_key
    remote_url: Mapped[str | None] = mapped_column(Text)
    is_submodule: Mapped[bool] = mapped_column(Boolean, server_default=false(), default=False)

    __table_args__ = (Index("ix_repositories_project_id", "project_id"),)

    @validates("path")
    def _sync_key(self, _name: str, value: str) -> str:
        self.path_key = value.casefold()
        return value


class ProjectRootRow(Base):
    """A folder scanned for projects (spec §5.1). The root itself is never a project."""

    __tablename__ = "project_roots"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    path: Mapped[str] = mapped_column(Text)
    path_key: Mapped[str] = mapped_column(Text, unique=True)  # as files.path_key
    enabled: Mapped[bool] = mapped_column(Boolean, server_default=true(), default=True)
    scan_depth: Mapped[int] = mapped_column(Integer, server_default=text("4"), default=4)
    created_at: Mapped[int] = mapped_column(Integer)

    __table_args__ = (CheckConstraint("scan_depth >= 1", name="scan_depth"),)

    @validates("path")
    def _sync_key(self, _name: str, value: str) -> str:
        self.path_key = value.casefold()
        return value


class ProjectMergeRow(Base):
    """``project_id`` was merged into another project (M3.4, D29).

    The merged project's row stays, because labels and decisions refer to it. ``into_id``
    is never itself merged: merging again moves these rows along.
    """

    __tablename__ = "project_merges"

    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"), primary_key=True)
    into_id: Mapped[int] = mapped_column(ForeignKey("projects.id"))
    merged_at: Mapped[int] = mapped_column(Integer)

    __table_args__ = (CheckConstraint("project_id != into_id", name="not_itself"),)


# ------------------------------------------------------------------ M3.5 sessions


class SessionEndReason(StrEnum):
    """Why an activity session ended (spec §9; ``pause`` and ``stop`` added, D30)."""

    IDLE = "idle"
    LOCK = "lock"
    SLEEP = "sleep"
    SWITCH = "switch"  # reserved: not produced yet (D30)
    PAUSE = "pause"  # recording paused by the user
    STOP = "stop"  # engine stopped or ended without a stop marker


class ActivitySessionRow(Base):
    """A continuous period of work, derived from ``context_log`` (spec §4.5, D30).

    Derived data: ``sessions/manager.py`` deletes and rebuilds recent rows. An open
    session has no ``ended_at`` and no ``end_reason``.
    """

    __tablename__ = "activity_sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    started_at: Mapped[int] = mapped_column(Integer)
    ended_at: Mapped[int | None] = mapped_column(Integer)
    end_reason: Mapped[SessionEndReason | None] = mapped_column(
        _enum(SessionEndReason, "session_end_reason")
    )

    __table_args__ = (
        CheckConstraint(
            "(ended_at IS NULL AND end_reason IS NULL) "
            "OR (ended_at IS NOT NULL AND end_reason IS NOT NULL AND ended_at >= started_at)",
            name="end",
        ),
        Index("ix_activity_sessions_started_at", "started_at"),
    )


class SessionProjectRow(Base):
    """A project worked on in a session: ``share`` of the session's time, ``confidence``
    of the window resolution (time-weighted mean)."""

    __tablename__ = "session_projects"

    session_id: Mapped[int] = mapped_column(
        ForeignKey("activity_sessions.id", ondelete="CASCADE"), primary_key=True
    )
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"), primary_key=True)
    share: Mapped[float] = mapped_column(Float)
    confidence: Mapped[float] = mapped_column(Float)

    __table_args__ = (
        CheckConstraint("share > 0 AND share <= 1", name="share"),
        CheckConstraint("confidence > 0 AND confidence <= 1", name="confidence"),
        Index("ix_session_projects_project_id", "project_id"),
    )


class AttributionOutcome(StrEnum):
    """Stored form of ``attribution.Outcome`` (spec §9)."""

    AUTO = "auto"
    UNSURE = "unsure"
    UNATTRIBUTED = "unattributed"
    EXCLUDED = "excluded"


class AttributionRow(Base):
    """One decision about one file (spec §9, D34). Append-only.

    A new decision for the same file adds a row and links the old one to it through
    ``superseded_by``; nothing else in a row ever changes, except that retention clears
    window titles inside ``candidates_json`` (``has_titles``, D2a). ``project_id`` is the
    project as it was decided: read it through ``projects.merge.merged()`` (D29).
    ``candidates_json`` holds the whole explanation (``attribution.explanations.to_json``).
    """

    __tablename__ = "attributions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    file_id: Mapped[int] = mapped_column(ForeignKey("files.id", ondelete="RESTRICT"))
    outcome: Mapped[AttributionOutcome] = mapped_column(
        _enum(AttributionOutcome, "attribution_outcome")
    )
    project_id: Mapped[int | None] = mapped_column(ForeignKey("projects.id"))
    score: Mapped[float] = mapped_column(Float)
    margin: Mapped[float] = mapped_column(Float)
    candidates_json: Mapped[str] = mapped_column(Text)
    checks_json: Mapped[str | None] = mapped_column(Text)
    engine_version: Mapped[str] = mapped_column(String(200))
    context_as_of: Mapped[int] = mapped_column(Integer)
    learned_as_of: Mapped[int | None] = mapped_column(Integer)
    decided_at: Mapped[int] = mapped_column(Integer)
    has_titles: Mapped[bool] = mapped_column(Boolean, server_default=false())
    superseded_by: Mapped[int | None] = mapped_column(
        ForeignKey("attributions.id", ondelete="RESTRICT")
    )

    __table_args__ = (
        CheckConstraint("(outcome = 'auto') = (project_id IS NOT NULL)", name="project"),
        CheckConstraint("score >= 0 AND score <= 1", name="score"),
        CheckConstraint("margin >= 0 AND margin <= 1", name="margin"),
        CheckConstraint("superseded_by IS NULL OR superseded_by > id", name="newer"),
        Index("ix_attributions_file_id", "file_id"),
        Index(
            "ix_attributions_current",
            "file_id",
            sqlite_where=text("superseded_by IS NULL"),
        ),
        Index("ix_attributions_project_id", "project_id"),
        Index(
            "ix_attributions_superseded_by",
            "superseded_by",
            sqlite_where=text("superseded_by IS NOT NULL"),
        ),
        Index(
            "ix_attributions_titled",
            "context_as_of",
            sqlite_where=text("has_titles = 1"),
        ),
    )


class ProjectFocusRow(Base):
    """A project picked in the tray, or null for "no focus" (spec §5.6 F, D50).
    Append-only: when a choice ends by itself is read from ``context_log``."""

    __tablename__ = "project_focus"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    set_at: Mapped[int] = mapped_column(Integer)
    project_id: Mapped[int | None] = mapped_column(ForeignKey("projects.id"))

    __table_args__ = (Index("ix_project_focus_set_at", "set_at"),)


class ReviewVerdict(StrEnum):
    CORRECT = "correct"
    INCORRECT = "incorrect"
    SKIPPED = "skipped"


class ReviewVia(StrEnum):
    INBOX = "inbox"
    SAMPLE = "sample"
    SEARCH = "search"


class ReviewRow(Base):
    """What the user said about a decision (spec §9). Append-only: a later review of
    the same decision is a new row, the newest one counts. ``correct_project_id`` null
    means "no project"; it is always null when skipped."""

    __tablename__ = "reviews"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    attribution_id: Mapped[int] = mapped_column(ForeignKey("attributions.id", ondelete="RESTRICT"))
    verdict: Mapped[ReviewVerdict] = mapped_column(_enum(ReviewVerdict, "review_verdict"))
    correct_project_id: Mapped[int | None] = mapped_column(ForeignKey("projects.id"))
    reviewed_at: Mapped[int] = mapped_column(Integer)
    via: Mapped[ReviewVia] = mapped_column(_enum(ReviewVia, "review_via"))

    __table_args__ = (
        CheckConstraint(
            "verdict != 'skipped' OR correct_project_id IS NULL", name="skipped_no_project"
        ),
        Index("ix_reviews_attribution_id", "attribution_id"),
        Index("ix_reviews_reviewed_at", "reviewed_at"),
    )
