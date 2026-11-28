"""M1.16: Zone.Identifier parsing (any OS) and real-stream reading (Windows)."""

from __future__ import annotations

import hashlib
import subprocess
import sys
from pathlib import Path

import pytest

from magnet.origin.zone_identifier import decode, parse, read_zone_identifier

CHROMIUM = (
    "[ZoneTransfer]\r\n"
    "ZoneId=3\r\n"
    "ReferrerUrl=https://github.com/me/smart-task-manager\r\n"
    "HostUrl=https://codeload.github.com/me/smart-task-manager/zip/main\r\n"
)
BARE = "[ZoneTransfer]\r\nZoneId=3\r\n"  # what some browsers / private windows write


# ------------------------------------------------------------------ parsing


def test_parse_full_stream() -> None:
    info = parse(CHROMIUM)
    assert info is not None
    assert info.zone_id == 3 and info.zone_name == "internet"
    assert info.referrer_url == "https://github.com/me/smart-task-manager"
    assert info.host_url == "https://codeload.github.com/me/smart-task-manager/zip/main"
    assert info.has_url


def test_parse_bare_stream_has_no_url() -> None:
    info = parse(BARE)
    assert info is not None and info.zone_id == 3
    assert (info.host_url, info.referrer_url, info.has_url) == (None, None, False)


def test_parse_is_case_insensitive_and_keeps_extra_fields() -> None:
    info = parse(
        "[zonetransfer]\nzoneid=2\nHOSTURL=https://x.test/a\nAppZoneId=4\nLastWriterPackageFamilyName=Microsoft.Edge\n"
    )
    assert info is not None and info.zone_id == 2 and info.host_url == "https://x.test/a"
    assert info.fields["lastwriterpackagefamilyname"] == "Microsoft.Edge"
    assert info.fields["appzoneid"] == "4"


def test_url_with_equals_and_percent_signs() -> None:
    url = "https://example.test/dl?id=42&token=a%3Db=="
    info = parse(f"[ZoneTransfer]\nZoneId=3\nHostUrl={url}\n")
    assert info is not None and info.host_url == url


@pytest.mark.parametrize(
    "text",
    ["", "garbage without sections", "[Other]\nx=1\n", "[ZoneTransfer\nZoneId=3"],
)
def test_unusable_text_is_none(text: str) -> None:
    assert parse(text) is None


def test_non_numeric_zone_id() -> None:
    info = parse("[ZoneTransfer]\nZoneId=abc\nHostUrl=https://a.test\n")
    assert info is not None and info.zone_id is None and info.zone_name is None


def test_empty_url_values_are_none() -> None:
    info = parse("[ZoneTransfer]\nZoneId=3\nHostUrl=\nReferrerUrl=   \n")
    assert info is not None and info.host_url is None and info.referrer_url is None


@pytest.mark.parametrize(
    "data",
    [
        CHROMIUM.encode("utf-8"),
        b"\xef\xbb\xbf" + CHROMIUM.encode("utf-8"),
        CHROMIUM.encode("utf-16"),  # with BOM
    ],
)
def test_decode_encodings(data: bytes) -> None:
    info = parse(decode(data))
    assert info is not None and info.zone_id == 3 and info.has_url


def test_decode_non_utf8_bytes() -> None:
    text = decode("[ZoneTransfer]\nZoneId=3\nReferrerUrl=https://café.test\n".encode("cp1252"))
    info = parse(text)
    assert info is not None and info.referrer_url == "https://café.test"


# ------------------------------------------------------------------ real streams (Windows)

windows_only = pytest.mark.windows


def put_stream(path: Path, text: str) -> None:
    with open(f"{path}:Zone.Identifier", "w", encoding="utf-8", newline="") as fh:  # noqa: PTH123
        fh.write(text)


def sha(path: str) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


@windows_only
def test_read_real_stream(tmp_path: Path) -> None:
    f = tmp_path / "main.zip"
    f.write_bytes(b"PK\x03\x04")
    put_stream(f, CHROMIUM)
    info = read_zone_identifier(str(f))
    assert info is not None and info.zone_id == 3
    assert info.referrer_url == "https://github.com/me/smart-task-manager"


@windows_only
def test_file_without_stream_is_none(tmp_path: Path) -> None:
    f = tmp_path / "local.txt"
    f.write_text("made here", encoding="utf-8")
    assert read_zone_identifier(str(f)) is None
    assert read_zone_identifier(str(tmp_path / "missing.pdf")) is None


@windows_only
def test_reading_never_modifies_file_or_stream(tmp_path: Path) -> None:
    f = tmp_path / "doc.pdf"
    f.write_bytes(b"%PDF-1.7 content")
    put_stream(f, CHROMIUM)
    stream = f"{f}:Zone.Identifier"
    before = (sha(str(f)), sha(stream), f.stat().st_mtime_ns)
    for _ in range(20):
        read_zone_identifier(str(f))
    assert (sha(str(f)), sha(stream), f.stat().st_mtime_ns) == before


@windows_only
def test_unicode_path(tmp_path: Path) -> None:
    f = tmp_path / "Résistances – plan.pdf"  # noqa: RUF001
    f.write_bytes(b"%PDF")
    put_stream(f, BARE)
    info = read_zone_identifier(str(f))
    assert info is not None and info.zone_id == 3 and not info.has_url


@windows_only
def test_file_can_be_deleted_while_stream_is_read(tmp_path: Path) -> None:
    """Full sharing: another process deletes the file while Magnet reads its stream."""
    import threading

    f = tmp_path / "busy.zip"
    f.write_bytes(b"PK\x03\x04" + bytes(100_000))
    put_stream(f, CHROMIUM)
    stop = False
    errors = 0

    def reader() -> None:
        nonlocal errors
        while not stop:
            try:
                read_zone_identifier(str(f))
            except Exception:
                errors += 1

    t = threading.Thread(target=reader)
    t.start()
    try:
        result = subprocess.run(
            [sys.executable, "-c", "import os,sys; os.remove(sys.argv[1]); print('ok')", str(f)],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    finally:
        stop = True
        t.join()
    assert result.stdout.strip() == "ok", result.stderr
    assert errors == 0 and not f.exists()
