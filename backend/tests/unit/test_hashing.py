"""M6.2: content hashes — full, partial, and only of the file as it was recorded."""

from __future__ import annotations

import hashlib
import os
import sys
from pathlib import Path

import pytest

from magnet.files import hashing
from magnet.files.hashing import (
    AT_ONCE,
    MB,
    PART,
    Fingerprint,
    Interrupted,
    fingerprint,
    stays_open,
)

LIMIT = 512 * MB


def take(path: Path, **kw: object) -> Fingerprint | None:
    st = path.stat()
    given = {"partial_over": LIMIT, **kw}
    return fingerprint(str(path), st.st_size, st.st_mtime_ns // 1_000_000, **given)  # type: ignore[arg-type]


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def small(monkeypatch: pytest.MonkeyPatch) -> None:
    """The same rules with small numbers: at once up to 40 bytes, parts of 10."""
    monkeypatch.setattr(hashing, "AT_ONCE", 40)
    monkeypatch.setattr(hashing, "PART", 10)
    monkeypatch.setattr(hashing, "_CHUNK", 16)


def test_a_small_file(tmp_path: Path) -> None:
    file = tmp_path / "Résumé.pdf"
    file.write_bytes(b"%PDF-1.7 hello")
    assert take(file) == Fingerprint(sha(b"%PDF-1.7 hello"), partial=False)


@pytest.mark.parametrize("size", [1, 40, 41, 48, 100])
def test_a_full_hash_is_the_plain_sha256(tmp_path: Path, small: None, size: int) -> None:
    data = bytes(range(size))
    (tmp_path / "x.bin").write_bytes(data)
    assert take(tmp_path / "x.bin", partial_over=100) == Fingerprint(sha(data), partial=False)


def test_a_partial_hash_is_three_parts_and_the_size(tmp_path: Path, small: None) -> None:
    data = bytes(range(101))
    file = tmp_path / "film.mkv"
    file.write_bytes(data)
    parts = data[:10] + data[45:55] + data[-10:] + (101).to_bytes(8, "little")
    assert take(file, partial_over=100) == Fingerprint(sha(parts), partial=True)
    file.write_bytes(data[:20] + b"?" + data[21:])  # a change between the parts
    assert take(file, partial_over=100) == Fingerprint(sha(parts), partial=True)
    file.write_bytes(data[:50] + b"?" + data[51:])  # and one in the middle part
    assert take(file, partial_over=100) != Fingerprint(sha(parts), partial=True)


def test_which_files_stay_open_for_longer() -> None:
    sizes = (AT_ONCE, AT_ONCE + 1, LIMIT, LIMIT + 1)
    assert [stays_open(s, LIMIT) for s in sizes] == [False, True, True, False]
    assert 3 * PART <= AT_ONCE  # the three parts never overlap, whatever the setting


def test_only_the_file_as_it_was_recorded(tmp_path: Path) -> None:
    file = tmp_path / "a.txt"
    file.write_bytes(b"abc")
    ms = file.stat().st_mtime_ns // 1_000_000
    assert fingerprint(str(file), 3, ms, partial_over=LIMIT) is not None
    assert fingerprint(str(file), 4, ms, partial_over=LIMIT) is None
    assert fingerprint(str(file), 3, ms - 1, partial_over=LIMIT) is None
    assert fingerprint(str(tmp_path), 0, ms, partial_over=LIMIT) is None  # a folder
    file.unlink()
    assert fingerprint(str(file), 3, ms, partial_over=LIMIT) is None


def test_a_file_that_changes_while_it_is_read(
    tmp_path: Path, small: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = tmp_path / "log.txt"
    file.write_bytes(bytes(60))

    def grow() -> bool:
        with file.open("ab") as fh:
            fh.write(b"more")
        return False

    assert take(file, cancelled=grow) is None


def test_a_large_file_can_be_interrupted(tmp_path: Path, small: None) -> None:
    file = tmp_path / "big.iso"
    file.write_bytes(bytes(80))
    answers = iter([False, True])
    with pytest.raises(Interrupted):
        take(file, cancelled=lambda: next(answers))
    assert next(answers, None) is None  # it did not go on reading


def test_files_only_in_the_cloud_are_never_opened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = tmp_path / "cloud.docx"
    file.write_bytes(b"x")
    opened: list[str] = []

    def open_it(path: str) -> None:
        opened.append(path)

    monkeypatch.setattr(hashing, "open_shared", open_it)
    monkeypatch.setattr(hashing, "is_placeholder", lambda _attributes: True)
    assert take(file) is None and opened == []
    monkeypatch.setattr(hashing, "is_placeholder", lambda _attributes: False)
    assert take(file) is None and opened == [str(file)]  # could not be opened


@pytest.mark.windows
def test_windows_sharing(tmp_path: Path) -> None:
    """Nothing is kept from the user, and a file its program has locked is left alone."""
    import ctypes

    file = tmp_path / "a.txt"
    file.write_bytes(b"abc")
    shared = hashing.open_shared(str(file))
    assert shared is not None
    with shared:
        file.write_bytes(b"abcd")
        file.rename(tmp_path / "b.txt")
        (tmp_path / "b.txt").unlink()
    file.write_bytes(b"abc")
    k32 = ctypes.WinDLL("kernel32")
    k32.CreateFileW.restype = ctypes.c_void_p
    locked = k32.CreateFileW(str(file), 0x80000000, 0, None, 3, 0, None)
    try:
        assert take(file) is None
    finally:
        k32.CloseHandle(ctypes.c_void_p(locked))
    assert take(file) is not None


@pytest.mark.skipif(sys.platform != "win32", reason="Windows file times")
def test_reading_leaves_the_file_as_it_was(tmp_path: Path) -> None:
    file = tmp_path / "a.txt"
    file.write_bytes(b"abc")
    os.utime(file, ns=(1_700_000_000_123_456_700, 1_700_000_000_123_456_700))
    before = file.stat()
    assert take(file) is not None
    after = file.stat()
    assert (after.st_mtime_ns, after.st_size) == (before.st_mtime_ns, before.st_size)
