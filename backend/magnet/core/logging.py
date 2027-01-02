"""Structured JSON logging with a correlation ID and redaction of sensitive values.

Rules (spec §10, §17):

- One JSON object per line.
- ``correlation_id`` ties together every line logged while one file is processed.
- Window titles, file paths and URLs never appear at INFO or above. Pass them as
  ``extra`` fields — either wrapped in ``Sensitive(...)`` or under a key listed in
  ``SENSITIVE_KEYS`` — never inside the message text. They are written only for
  DEBUG records and only when ``debug_sensitive_logging`` is on.
- An error is logged with its type and the place in the code, not with its message:
  Windows names the file in it, and other messages quote what they could not read.
"""

from __future__ import annotations

import json
import logging
import logging.handlers
import re
import sqlite3
import sys
import traceback
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import IO, Any

from magnet.core.config import Settings

LOGGER_NAME = "magnet"
REDACTED = "<redacted>"

SENSITIVE_KEYS = frozenset(
    {
        "path",
        "old_path",
        "new_path",
        "file_path",
        "exe_path",
        "folder",
        "title",
        "window_title",
        "url",
        "host_url",
        "referrer_url",
        "tab_url",
    }
)

_correlation_id: ContextVar[str | None] = ContextVar("correlation_id", default=None)

# Attributes every LogRecord has; anything else came from ``extra``.
_STANDARD_ATTRS = frozenset(logging.makeLogRecord({}).__dict__) | {"message", "asctime"}


class Sensitive:
    """Marks a value that must be redacted unless sensitive debug logging is allowed."""

    __slots__ = ("value",)

    def __init__(self, value: object) -> None:
        self.value = value

    def __repr__(self) -> str:
        return REDACTED


def get_correlation_id() -> str | None:
    return _correlation_id.get()


@contextmanager
def correlation(cid: str | None = None) -> Iterator[str]:
    """Attach a correlation ID to every log line inside the block."""
    value = cid or uuid.uuid4().hex[:12]
    token = _correlation_id.set(value)
    try:
        yield value
    finally:
        _correlation_id.reset(token)


_PATH = re.compile(r"(?:\b[A-Za-z]:|\\)[\\/].*")

# Python makes the text of these from names in the code, never from the user's data.
_OWN_WORDS = (AttributeError, ImportError, NameError, NotImplementedError, TypeError)


def hide_paths(text: str) -> str:
    """``text`` without what follows from a file path on, line by line."""
    return _PATH.sub(REDACTED, text)


def _said(exc: BaseException) -> str:
    """The part of an error's message that cannot hold a path or a title."""
    if isinstance(exc, OSError):
        return exc.strerror or ""
    if isinstance(exc, sqlite3.Error):
        return str(getattr(exc, "sqlite_errorname", ""))
    return hide_paths(str(exc)) if isinstance(exc, _OWN_WORDS) else ""


def describe(exc: BaseException) -> str:
    """An error for a log line or ``status.json``: what kind, and only words that are safe."""
    said = _said(exc)
    return type(exc).__name__ + (f": {said}" if said else "")


def _trace(exc: BaseException | None) -> str:
    parts: list[str] = []
    while exc is not None and len(parts) < 10:
        parts.append("".join(traceback.format_tb(exc.__traceback__)) + describe(exc))
        exc = exc.__cause__ or (None if exc.__suppress_context__ else exc.__context__)
    return "\nbecause of:\n".join(parts)


class JsonFormatter(logging.Formatter):
    """Formats records as single-line JSON; redacts sensitive extra fields."""

    def __init__(self, allow_sensitive_debug: bool = False) -> None:
        super().__init__()
        self.allow_sensitive_debug = allow_sensitive_debug

    def _show_sensitive(self, record: logging.LogRecord) -> bool:
        return self.allow_sensitive_debug and record.levelno <= logging.DEBUG

    def format(self, record: logging.LogRecord) -> str:
        show = self._show_sensitive(record)
        entry: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        cid = get_correlation_id()
        if cid is not None:
            entry["correlation_id"] = cid
        for key, value in record.__dict__.items():
            if key in _STANDARD_ATTRS or key.startswith("_"):
                continue
            entry[key] = _render(key, value, show)
        if record.exc_info:
            entry["exc"] = _trace(record.exc_info[1])
        return json.dumps(entry, default=str, ensure_ascii=False)


def _render(key: str, value: object, show_sensitive: bool) -> object:
    if isinstance(value, Sensitive):
        return value.value if show_sensitive else REDACTED
    if key in SENSITIVE_KEYS and not show_sensitive:
        return REDACTED
    if isinstance(value, str) and not show_sensitive:
        return hide_paths(value)
    return value


def setup_logging(settings: Settings, stream: IO[str] | None = None) -> logging.Logger:
    """Configure the ``magnet`` logger. Idempotent: replaces handlers it installed before.

    Writes to ``<data_dir>/logs/magnet.log`` (rotating, 5 x 5 MB), plus ``stream``
    if given, plus stderr if ``log_to_console`` is set.
    """
    logger = logging.getLogger(LOGGER_NAME)
    for handler in list(logger.handlers):
        if getattr(handler, "_magnet", False):
            logger.removeHandler(handler)
            handler.close()

    formatter = JsonFormatter(allow_sensitive_debug=settings.debug_sensitive_logging)
    handlers: list[logging.Handler] = []

    settings.log_dir.mkdir(parents=True, exist_ok=True)
    handlers.append(
        logging.handlers.RotatingFileHandler(
            settings.log_dir / "magnet.log",
            maxBytes=5 * 1024 * 1024,
            backupCount=5,
            encoding="utf-8",
        )
    )
    if stream is not None:
        handlers.append(logging.StreamHandler(stream))
    if settings.log_to_console:
        handlers.append(logging.StreamHandler(sys.stderr))

    for handler in handlers:
        handler.setFormatter(formatter)
        handler._magnet = True  # type: ignore[attr-defined]
        logger.addHandler(handler)

    logger.setLevel(settings.log_level)
    logger.propagate = False
    return logger


def get_logger(name: str) -> logging.Logger:
    """Child logger under ``magnet``; pass ``__name__``."""
    if name == LOGGER_NAME or name.startswith(f"{LOGGER_NAME}."):
        return logging.getLogger(name)
    return logging.getLogger(f"{LOGGER_NAME}.{name}")
