"""M5.1/M5.2: opening files and folders never starts a program."""

from __future__ import annotations

from pathlib import Path

import pytest

from magnet.core.errors import MagnetError
from magnet.desktop import shell
from magnet.desktop.shell import WindowsShell, is_program


@pytest.fixture
def did(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(shell, "_start", lambda p: calls.append(("start", p)))
    monkeypatch.setattr(shell, "_select", lambda p: calls.append(("select", p)))
    return calls


@pytest.mark.parametrize(
    "name",
    ["setup.exe", "SETUP.EXE", "x.msi", "a.pdf.lnk", "run.ps1", "a.py", "x.reg", "a.exe. ", "a.js"],
)
def test_programs(name: str) -> None:
    assert is_program(rf"C:\Downloads\{name}")


@pytest.mark.parametrize("name", ["report.pdf", "photo.png", "data.csv", "exe", "a.exe.txt"])
def test_documents(name: str) -> None:
    assert not is_program(rf"C:\Downloads\{name}")


def test_a_document_opens_and_a_program_is_only_shown(
    tmp_path: Path, did: list[tuple[str, str]]
) -> None:
    doc, program = tmp_path / "a.pdf", tmp_path / "setup.exe"
    doc.touch()
    program.touch()
    WindowsShell().open_file(str(doc))
    WindowsShell().open_file(str(program))
    assert did == [("start", str(doc)), ("select", str(program))]


def test_a_missing_file_shows_its_nearest_folder(
    tmp_path: Path, did: list[tuple[str, str]]
) -> None:
    gone = tmp_path / "old" / "older" / "a.pdf"
    with pytest.raises(MagnetError, match="not there"):
        WindowsShell().open_file(str(gone))
    WindowsShell().show_in_folder(str(gone))
    assert did == [("start", str(tmp_path))]


def test_no_folder_left(did: list[tuple[str, str]], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Path, "is_dir", lambda _: False)
    with pytest.raises(MagnetError, match="folder"):
        WindowsShell().open_folder(r"Q:\nowhere\at all")
    assert did == []
