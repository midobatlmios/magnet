from __future__ import annotations

import io
import json
import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from magnet.core.config import load_settings
from magnet.core.logging import (
    REDACTED,
    Sensitive,
    correlation,
    get_correlation_id,
    get_logger,
    setup_logging,
)


@pytest.fixture
def capture() -> Iterator[tuple[io.StringIO, Any]]:
    stream = io.StringIO()

    def make(**settings: Any) -> logging.Logger:
        stream.seek(0)
        stream.truncate()
        setup_logging(load_settings(**settings), stream=stream)
        return get_logger("test")

    yield stream, make
    for h in list(logging.getLogger("magnet").handlers):
        logging.getLogger("magnet").removeHandler(h)
        h.close()


def lines(stream: io.StringIO) -> list[dict[str, Any]]:
    return [json.loads(line) for line in stream.getvalue().splitlines() if line]


def test_json_shape(capture: tuple[io.StringIO, Any]) -> None:
    stream, make = capture
    make().info("file processed", extra={"size": 1234})
    [entry] = lines(stream)
    assert entry["level"] == "INFO"
    assert entry["logger"] == "magnet.test"
    assert entry["msg"] == "file processed"
    assert entry["size"] == 1234
    assert entry["ts"].endswith("+00:00")
    assert "correlation_id" not in entry


def test_correlation_id_scoped(capture: tuple[io.StringIO, Any]) -> None:
    stream, make = capture
    log = make()
    with correlation() as cid:
        assert get_correlation_id() == cid
        log.info("one")
        log.info("two")
    log.info("three")
    a, b, c = lines(stream)
    assert a["correlation_id"] == b["correlation_id"] == cid
    assert "correlation_id" not in c
    assert get_correlation_id() is None


def test_sensitive_redacted_at_info(capture: tuple[io.StringIO, Any]) -> None:
    stream, make = capture
    make(debug_sensitive_logging=True).info(
        "seen", extra={"path": r"C:\secret\a.pdf", "x": Sensitive("Inbox - mail subject")}
    )
    [entry] = lines(stream)
    assert entry["path"] == REDACTED
    assert entry["x"] == REDACTED
    assert "secret" not in stream.getvalue()


def test_sensitive_redacted_at_debug_when_flag_off(capture: tuple[io.StringIO, Any]) -> None:
    stream, make = capture
    make(log_level="DEBUG").debug("seen", extra={"window_title": "Bank login"})
    [entry] = lines(stream)
    assert entry["window_title"] == REDACTED


def test_sensitive_shown_only_at_debug_with_flag(capture: tuple[io.StringIO, Any]) -> None:
    stream, make = capture
    make(log_level="DEBUG", debug_sensitive_logging=True).debug(
        "seen", extra={"title": "VS Code - project", "y": Sensitive("D:/x")}
    )
    [entry] = lines(stream)
    assert entry["title"] == "VS Code - project"
    assert entry["y"] == "D:/x"


PRIVATE = r"C:\Users\sam\Downloads\it's a secret.pdf"


def test_exception_logged_without_what_it_quotes(
    capture: tuple[io.StringIO, Any], tmp_path: Path
) -> None:
    stream, make = capture
    log = make(debug_sensitive_logging=True)
    try:
        try:
            (tmp_path / "secret.pdf").read_bytes()
        except OSError as exc:
            raise RuntimeError("cannot read secret.pdf") from exc
    except RuntimeError:
        log.exception("collector failed")
    [entry] = lines(stream)
    assert entry["level"] == "ERROR"
    assert "secret" not in entry["exc"].replace('secret.pdf")', "")  # only this line of code
    said = [line for line in entry["exc"].splitlines() if not line.startswith(" ")]
    assert said == ["RuntimeError", "because of:", "FileNotFoundError: No such file or directory"]
    assert "test_logging.py" in entry["exc"]  # and where it happened


@pytest.mark.parametrize(
    ("error", "said"),
    [
        (PermissionError(13, "Permission denied", PRIVATE), "PermissionError: Permission denied"),
        (KeyError(PRIVATE), "KeyError"),
        (ValueError(f"bad title: {PRIVATE}"), "ValueError"),
        (TypeError("can't add int"), "TypeError: can't add int"),
        (ImportError(f"DLL load failed: {PRIVATE}"), f"ImportError: DLL load failed: {REDACTED}"),
    ],
)
def test_an_error_says_only_what_is_safe(
    capture: tuple[io.StringIO, Any], error: Exception, said: str
) -> None:
    stream, make = capture
    make().error("failed", exc_info=error)
    assert lines(stream)[0]["exc"] == said


def test_a_path_inside_other_text_is_hidden(capture: tuple[io.StringIO, Any]) -> None:
    stream, make = capture
    network = r"\\server\share\secret.pdf"
    make().warning("failed", extra={"error": f"OSError: {PRIVATE!r}", "why": network, "n": "3:4"})
    [entry] = lines(stream)
    assert (entry["error"], entry["why"], entry["n"]) == (f'OSError: "{REDACTED}', REDACTED, "3:4")


def test_log_file_written_and_setup_idempotent(
    capture: tuple[io.StringIO, Any], isolated_env: Path
) -> None:
    stream, make = capture
    make()
    log = make()  # second setup must not duplicate handlers
    log.warning("once")
    assert len(lines(stream)) == 1
    log_file = isolated_env / "Magnet" / "logs" / "magnet.log"
    for h in logging.getLogger("magnet").handlers:
        h.flush()
    assert json.loads(log_file.read_text("utf-8").splitlines()[-1])["msg"] == "once"


def test_get_logger_namespacing() -> None:
    assert get_logger("magnet.collectors").name == "magnet.collectors"
    assert get_logger("x").name == "magnet.x"
