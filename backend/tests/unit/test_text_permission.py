"""M7.2: which files Magnet may read the text of (rules P1 to P3). Nothing is read here."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy.orm import Session

from magnet.core.clock import FakeClock
from magnet.core.errors import MagnetError
from magnet.database.models import ExcludedPatternRow, ExclusionKind, SettingRow
from magnet.database.repositories.exclusions import load_exclusion_set
from magnet.files.metadata import FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS
from magnet.privacy.exclusions import ExclusionRule, ExclusionSet
from magnet.privacy.pause import PauseControl
from magnet.privacy.redaction import PrivacyFilter
from magnet.text.permission import (
    FOLDERS_KEY,
    Refusal,
    TextAccess,
    TextFolder,
    TextKind,
    folders,
    kind_of,
    looks_secret,
    turn_all_off,
    turn_off,
    turn_on,
)


@pytest.fixture
def docs(tmp_path: Path) -> Path:
    for name in ("docs/work/old", "docs/private", "docs 2", "other"):
        (tmp_path / name).mkdir(parents=True)
    return tmp_path / "docs"


@pytest.fixture
def pause(tmp_path: Path) -> PauseControl:
    return PauseControl(tmp_path / "data", FakeClock(1_000))


def put(folder: Path, name: str = "plan.pdf") -> str:
    path = folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x")
    return str(path)


def access(
    pause: PauseControl, *on: Path, off: tuple[Path, ...] = (), excluded: tuple[str, ...] = ()
) -> TextAccess:
    kinds = (ExclusionRule("extension" if e.startswith(".") else "path", e) for e in excluded)
    rules = [TextFolder(str(p), True) for p in on] + [TextFolder(str(p), False) for p in off]
    return TextAccess(PrivacyFilter(ExclusionSet.from_rules(kinds)), pause, rules)


# ------------------------------------------------------------------ the question


def test_everything_is_off_until_a_folder_is_turned_on(
    s: Session, docs: Path, pause: PauseControl
) -> None:
    file = put(docs)
    assert folders(s) == []
    a = TextAccess(PrivacyFilter(load_exclusion_set(s)), pause, folders(s))
    assert a.refusal(file) is Refusal.FOLDER_OFF
    turn_on(s, str(docs))
    a.update(folders(s))
    assert a.refusal(file) is None


@pytest.mark.parametrize(
    ("place", "expected"),
    [
        ("docs/a.pdf", None),
        ("docs/work/old/a.pdf", None),
        ("docs/private/a.pdf", Refusal.FOLDER_OFF),
        ("docs/private/deep/a.pdf", Refusal.FOLDER_OFF),
        ("docs/private/deep/yes/a.pdf", None),  # the deepest named folder decides
        ("docs/private 2/a.pdf", None),  # only looks like the folder that is off
        ("docs 2/a.pdf", Refusal.FOLDER_OFF),  # only looks like the folder that is on
        ("other/a.pdf", Refusal.FOLDER_OFF),
        ("DOCS/Work/A.PDF", None),
        ("docs/a.exe", Refusal.KIND),
        ("docs/a.zip", Refusal.KIND),
        ("docs/config.json", Refusal.KIND),
        ("docs/no ending", Refusal.KIND),
        ("docs/~$report.docx", Refusal.KIND),
        ("docs/.env", Refusal.SENSITIVE),
        ("docs/.ssh/notes.txt", Refusal.SENSITIVE),
        ("docs/Chrome Passwords.csv", Refusal.SENSITIVE),
    ],
)
def test_folder_and_name(
    docs: Path, pause: PauseControl, place: str, expected: Refusal | None
) -> None:
    private = docs / "private"
    a = access(pause, docs, private / "deep" / "yes", off=(private,))
    assert a.refusal(put(docs.parent, place)) is expected


def test_exclusions_win(docs: Path, pause: PauseControl) -> None:
    a = access(pause, docs, excluded=(str(docs / "private"), ".csv"))
    assert a.refusal(put(docs / "private")) is Refusal.EXCLUDED
    assert a.refusal(put(docs, "list.csv")) is Refusal.EXCLUDED
    assert a.refusal(put(docs)) is None


def test_text_read_earlier_follows_new_rules_at_once(docs: Path, pause: PauseControl) -> None:
    privacy, file = PrivacyFilter(ExclusionSet()), str(docs / "gone.pdf")
    on = [TextFolder(str(docs), True)]
    a = TextAccess(privacy, pause, on)
    pause.pause()
    assert a.allowed(file) and a.allowed(file)  # neither a pause nor its absence matters
    privacy.update(ExclusionSet.from_rules([ExclusionRule("extension", ".pdf")]))
    assert not a.allowed(file)
    privacy.update(ExclusionSet())
    assert a.allowed(file)
    a.update([])
    assert not a.allowed(file)
    a.update(on)
    assert a.allowed(file)


def test_nothing_is_read_during_a_pause(docs: Path, pause: PauseControl) -> None:
    a, file = access(pause, docs), put(docs)
    pause.pause()
    assert a.refusal(file) is Refusal.PAUSED
    pause.path.write_text("broken", encoding="utf-8")  # a broken pause is a pause
    assert a.refusal(file) is Refusal.PAUSED
    pause.resume()
    assert a.refusal(file) is None


def test_a_moved_file_follows_its_new_folder(docs: Path, pause: PauseControl) -> None:
    a, file = access(pause, docs), Path(put(docs))
    other = file.rename(docs.parent / "other" / file.name)
    assert a.refusal(str(file)) is Refusal.GONE
    assert a.refusal(str(other)) is Refusal.FOLDER_OFF
    assert a.refusal(str(other.rename(docs / "work" / file.name))) is None


def test_a_folder_or_nothing_is_not_a_file(docs: Path, pause: PauseControl) -> None:
    (docs / "folder.pdf").mkdir()
    a = access(pause, docs)
    assert a.refusal(str(docs / "folder.pdf")) is Refusal.GONE
    assert a.refusal(str(docs / "nothing.pdf")) is Refusal.GONE


def test_odd_paths_are_refused(docs: Path, pause: PauseControl) -> None:
    put(docs.parent / "other")
    a = access(pause, docs)
    for path in (rf"{docs}\..\other\plan.pdf", rf"{docs}\a.txt:hidden.pdf", "plan.pdf", ""):
        assert a.refusal(path) is Refusal.FOLDER_OFF, path


def test_a_file_in_the_cloud_is_not_opened(
    docs: Path, pause: PauseControl, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened: list[str] = []
    rules = [TextFolder(str(docs), True)]

    def real(path: str) -> str:
        opened.append(path)
        return path

    a = TextAccess(PrivacyFilter(ExclusionSet()), pause, rules, real)
    opened.clear()
    file, real_stat = put(docs), Path.stat

    def stat(self: Path, **kw: bool) -> object:
        st = real_stat(self, **kw)
        attributes = FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS
        return SimpleNamespace(st_mode=st.st_mode, st_file_attributes=attributes)

    monkeypatch.setattr(Path, "stat", stat)
    assert a.refusal(file) is Refusal.CLOUD
    assert opened == []


def test_what_the_rules_refuse_is_never_touched(
    docs: Path, pause: PauseControl, monkeypatch: pytest.MonkeyPatch
) -> None:
    a = access(pause, docs, excluded=(str(docs / "private"),))

    def touched(self: Path, **_: bool) -> None:
        raise AssertionError(f"looked at {self}")

    monkeypatch.setattr(Path, "stat", touched)
    for path in ("docs/private/a.pdf", "other/a.pdf", "docs/a.exe", "docs/passwords.txt"):
        assert a.refusal(str(docs.parent / path)) is not None


@pytest.mark.windows
def test_a_link_does_not_lead_out(docs: Path, pause: PauseControl) -> None:
    import _winapi

    other = docs.parent / "other"
    put(other)
    put(docs / "work")
    _winapi.CreateJunction(str(other), str(docs / "out"))
    _winapi.CreateJunction(str(docs / "work"), str(docs / "in"))
    _winapi.CreateJunction(str(docs), str(docs.parent / "link"))
    a = access(pause, docs)
    assert a.refusal(str(docs / "out" / "plan.pdf")) is Refusal.LINK
    assert a.refusal(str(docs / "in" / "plan.pdf")) is None
    # Through a link to an excluded folder, too.
    a = access(pause, docs, other, excluded=(str(other),))
    assert a.refusal(str(docs / "out" / "plan.pdf")) is Refusal.LINK
    # A folder that is itself a link can be turned on, by the name the user gave.
    a = access(pause, docs.parent / "link")
    assert a.refusal(str(docs.parent / "link" / "work" / "plan.pdf")) is None


# ------------------------------------------------------------------ names


@pytest.mark.parametrize(
    "name",
    [
        "passwords.txt", "Mots de passe.csv", "mdp_perso.txt", "logins.csv", "my-password.pdf",
        "Clé privée.txt", "recovery_codes.png", "codes de récupération.pdf", "api-key.txt",
        ".env.txt", "Firefox_Passwords_2026.csv",
    ],
)  # fmt: skip
def test_names_that_look_secret(name: str) -> None:
    assert looks_secret(rf"C:\docs\{name}")


@pytest.mark.parametrize(
    "name", ["login page.png", "compass.pdf", "keynote.pdf", "Devis 26DV4507.xlsx", "clés.pdf"]
)
def test_ordinary_names_do_not(name: str) -> None:
    assert not looks_secret(rf"C:\docs\{name}")


def test_kinds() -> None:
    found = {n: kind_of(rf"C:\d\{n}") for n in ("a.PDF", "a.docx", "a.md", "a.jpeg", "a.doc")}
    assert list(found.values()) == [
        TextKind.PDF, TextKind.OFFICE, TextKind.PLAIN, TextKind.PICTURE, None,
    ]  # fmt: skip


# ------------------------------------------------------------------ choosing folders


def test_leaving_a_subfolder_out_and_taking_it_back(s: Session, docs: Path) -> None:
    top, private = str(docs), str(docs / "private")
    assert turn_on(s, f' "{top}" ') == top
    turn_off(s, private)
    assert folders(s) == [TextFolder(top, True), TextFolder(private, False)]
    turn_on(s, top)  # again: what was left out stays out
    assert TextFolder(private, False) in folders(s)
    turn_on(s, private.upper())
    assert folders(s) == [TextFolder(top, True)]


def test_off_means_the_whole_folder(s: Session, docs: Path) -> None:
    turn_on(s, str(docs / "work" / "old"))
    turn_on(s, str(docs))
    turn_off(s, str(docs / "work"))  # also the folder inside it that was turned on by itself
    assert [f.path for f in folders(s) if f.on] == [str(docs)]
    turn_off(s, str(docs))
    assert folders(s) == []
    for nothing in (str(docs), " "):
        with pytest.raises(MagnetError):
            turn_off(s, nothing)


def test_a_folder_that_is_gone_can_be_turned_off(s: Session, docs: Path) -> None:
    turn_on(s, str(docs / "private"))
    (docs / "private").rmdir()
    turn_off(s, str(docs / "private"))
    assert folders(s) == []


def test_folders_that_cannot_be_turned_on(
    s: Session, docs: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = docs / "home"
    for folder in ("home/me/notes", "home/me/.ssh", "programs/app"):
        (docs / folder).mkdir(parents=True)
    monkeypatch.setattr(Path, "home", lambda: home / "me")
    monkeypatch.setenv("ProgramFiles", str(docs / "programs"))
    s.add(ExcludedPatternRow(kind=ExclusionKind.PATH, pattern=str(docs / "private")))
    s.flush()
    refused = {
        "": "which folder",
        str(docs / "nowhere"): "no such folder",
        docs.anchor: "whole drive",
        str(home): "inside it",
        str(home / "me"): "inside it",
        str(docs / "programs" / "app"): "inside it",
        str(home / "me" / ".ssh"): "hidden",
        str(docs / "private"): "excluded",
    }
    for text, reason in refused.items():
        with pytest.raises(MagnetError, match=reason):
            turn_on(s, text)
    assert folders(s) == []
    turn_on(s, str(home / "me" / "notes"))


@pytest.mark.parametrize("stored", ["{", '[["C:\\\\docs"]]', '[["C:\\\\docs", "yes"]]', "7"])
def test_a_damaged_list_turns_nothing_on(s: Session, docs: Path, stored: str) -> None:
    s.add(SettingRow(key=FOLDERS_KEY, value_json=stored))
    s.flush()
    assert folders(s) == []
    with pytest.raises(MagnetError, match="damaged"):  # what was left out would be forgotten
        turn_on(s, str(docs))
    turn_all_off(s)
    assert turn_on(s, str(docs)) == str(docs)


def test_off_wins_when_two_names_mean_one_folder(pause: PauseControl) -> None:
    rules = [TextFolder(r"C:\a", True), TextFolder(r"C:\b", False)]
    real: Callable[[str], str] = lambda p: p.replace(r"C:\b", r"C:\a")  # noqa: E731
    a = TextAccess(PrivacyFilter(ExclusionSet()), pause, rules, real)
    assert a.refusal(r"C:\a\plan.pdf") is Refusal.FOLDER_OFF
