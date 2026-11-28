"""M1.12: file identity — serial mapping (any OS) and real Windows behaviour."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from magnet.database.models import FileRow
from magnet.files.identity import (
    FileIdentity,
    get_identity,
    volume_serial_for_db,
    volume_serial_from_db,
)

windows_only = pytest.mark.windows


# ------------------------------------------------------------------ serial <-> SQLite


@pytest.mark.parametrize("serial", [0, 1, 0x1234_5678, (1 << 63) - 1, 1 << 63, (1 << 64) - 1])
def test_serial_round_trip(serial: int) -> None:
    db = volume_serial_for_db(serial)
    assert -(1 << 63) <= db < (1 << 63)
    assert volume_serial_from_db(db) == serial


def test_serial_out_of_range() -> None:
    with pytest.raises(ValueError):
        volume_serial_for_db(1 << 64)
    with pytest.raises(ValueError):
        volume_serial_for_db(-1)


def test_large_serial_stored_and_matched_in_sqlite(engine: Engine) -> None:
    ident = FileIdentity((1 << 64) - 5, bytes(range(16)), "file_id_info")
    with Session(engine) as s, s.begin():
        s.add(
            FileRow(
                volume_serial=ident.volume_serial_for_db,
                file_id_128=ident.file_id,
                original_name="a",
                current_path="a",
                first_seen_at=1,
                last_seen_at=1,
            )
        )
    with Session(engine) as s:
        row = s.scalars(
            select(FileRow).where(
                FileRow.volume_serial == ident.volume_serial_for_db,
                FileRow.file_id_128 == ident.file_id,
            )
        ).one()
        assert row.volume_serial is not None
        assert volume_serial_from_db(row.volume_serial) == ident.volume_serial


# ------------------------------------------------------------------ real Windows


@windows_only
def test_identity_shape(tmp_path: Path) -> None:
    f = tmp_path / "a.txt"
    f.write_text("x", encoding="utf-8")
    ident = get_identity(str(f))
    assert ident is not None
    assert ident.method == "file_id_info"
    assert len(ident.file_id) == 16 and ident.file_id != bytes(16)
    assert ident.volume_serial > 0


@windows_only
def test_matches_python_stat_inode(tmp_path: Path) -> None:
    """Independent cross-check: on NTFS the 128-bit ID is the 64-bit index widened."""
    f = tmp_path / "a.txt"
    f.write_text("x", encoding="utf-8")
    ident = get_identity(str(f))
    assert ident is not None
    st = f.stat()
    assert int.from_bytes(ident.file_id, "little") == st.st_ino


@windows_only
def test_stable_across_rename_move_and_edit(tmp_path: Path) -> None:
    f = tmp_path / "draft.txt"
    f.write_text("v1", encoding="utf-8")
    first = get_identity(str(f))
    renamed = f.rename(tmp_path / "final.txt")
    sub = tmp_path / "Client" / "Résistances"
    sub.mkdir(parents=True)
    moved = renamed.rename(sub / "final.txt")
    with moved.open("a", encoding="utf-8") as fh:
        fh.write(" v2")
    assert get_identity(str(moved)) == first


@windows_only
def test_different_files_differ_and_hard_links_match(tmp_path: Path) -> None:
    a, b = tmp_path / "a.bin", tmp_path / "b.bin"
    a.write_bytes(b"same")
    b.write_bytes(b"same")
    link = tmp_path / "a-link.bin"
    os.link(a, link)
    ia, ib, il = (get_identity(str(x)) for x in (a, b, link))
    assert ia is not None and ib is not None
    assert ia.file_id != ib.file_id  # same content, different file
    assert il == ia  # a hard link IS the same file


@windows_only
def test_copy_gets_new_identity(tmp_path: Path) -> None:
    import shutil

    a = tmp_path / "a.png"
    a.write_bytes(b"\x89PNG")
    c = Path(shutil.copy2(a, tmp_path / "copy.png"))
    assert get_identity(str(a)) != get_identity(str(c))


@windows_only
def test_replace_save_gets_new_identity(tmp_path: Path) -> None:
    """Why replace-saves need reconciliation later (M6.1): the path keeps, the ID changes."""
    doc = tmp_path / "letter.docx"
    doc.write_bytes(b"v1")
    before = get_identity(str(doc))
    tmp = tmp_path / "~WRL0001.tmp"
    tmp.write_bytes(b"v2")
    tmp.replace(doc)
    assert get_identity(str(doc)) != before


@windows_only
def test_missing_file_and_directory(tmp_path: Path) -> None:
    assert get_identity(str(tmp_path / "nope.txt")) is None
    d = get_identity(str(tmp_path))  # directories work too (backup semantics)
    assert d is not None and len(d.file_id) == 16


@windows_only
def test_fallback_method_agrees(tmp_path: Path) -> None:
    f = tmp_path / "a.txt"
    f.write_text("x", encoding="utf-8")
    new = get_identity(str(f))
    old = get_identity(str(f), prefer_file_id_info=False)
    assert new is not None and old is not None
    assert old.method == "by_handle"
    assert old.file_id == new.file_id  # 64-bit index widened == NTFS 128-bit ID
    assert old.volume_serial == new.volume_serial & 0xFFFFFFFF


@windows_only
def test_handle_never_blocks_delete_or_rename(tmp_path: Path) -> None:
    """While our handle is open, another process can still rename and delete the file."""
    import subprocess

    from magnet.files.identity import close_handle, open_for_identity

    f = tmp_path / "busy.txt"
    f.write_text("x", encoding="utf-8")
    handle = open_for_identity(str(f))
    assert handle is not None
    try:
        script = (
            "import os, sys; p = sys.argv[1]; "
            "os.rename(p, p + '.renamed'); os.remove(p + '.renamed'); print('ok')"
        )
        result = subprocess.run(
            [sys.executable, "-c", script, str(f)],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    finally:
        close_handle(handle)
    assert result.stdout.strip() == "ok", result.stderr
    assert not f.exists() and not Path(str(f) + ".renamed").exists()


@windows_only
def test_reading_identity_while_another_process_deletes(tmp_path: Path) -> None:
    """Hammer get_identity while a separate process deletes files: it never fails."""
    import subprocess

    files = [tmp_path / f"f{i}.txt" for i in range(200)]
    for f in files:
        f.write_text("x", encoding="utf-8")
    script = (
        "import os, sys, pathlib; d = pathlib.Path(sys.argv[1]); "
        "errs = 0\n"
        "for i in range(200):\n"
        "    try: os.remove(d / f'f{i}.txt')\n"
        "    except OSError: errs += 1\n"
        "print(errs)"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", script, str(tmp_path)], stdout=subprocess.PIPE, text=True
    )
    seen = 0
    while proc.poll() is None:
        for f in files:
            if get_identity(str(f)) is not None:
                seen += 1
    out, _ = proc.communicate(timeout=30)
    assert out.strip() == "0"  # the deleter never hit an error
    assert all(not f.exists() for f in files)
    _ = seen  # how many reads raced is timing-dependent; no read ever raised
