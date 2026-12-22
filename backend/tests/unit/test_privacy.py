"""M1.3: exclusions and redaction — nothing excluded ever reaches storage."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from sqlalchemy import Engine, select, text
from sqlalchemy.orm import Session

from magnet.collectors.context_sink import ContextSink
from magnet.core.observations import ContextEvent, WindowObservation
from magnet.database.models import ContextLogRow, ExcludedPatternRow, ExclusionKind
from magnet.database.repositories.exclusions import load_exclusion_set, load_rules
from magnet.database.write_queue import WriteQueue
from magnet.privacy.exclusions import ExclusionRule, ExclusionSet
from magnet.privacy.redaction import PrivacyFilter

SECRET_TITLES = [
    "Sign in - Google Accounts — Mozilla Firefox",
    "Login | My Bank",
    "Mozilla Firefox Private Browsing",
    "Your verification code is 123456",
]
NORMAL_TITLE = "TaskController.java - project - Visual Studio Code"


def rules(*pairs: tuple[str, str]) -> ExclusionSet:
    return ExclusionSet.from_rules(ExclusionRule(k, p) for k, p in pairs)


def window(
    title: str | None = NORMAL_TITLE, process: str | None = "Code.exe", **kw: object
) -> WindowObservation:
    return WindowObservation(
        ts=1_000,
        event=ContextEvent.FOREGROUND,
        process_name=process,
        exe_path=rf"C:\Program Files\App\{process}" if process else None,
        pid=4242,
        hwnd=0x1234,
        window_title=title,
        **kw,  # type: ignore[arg-type]
    )


# ------------------------------------------------------------------ matching


class TestProcessRules:
    def test_case_insensitive(self) -> None:
        ex = rules(("process", "KeePass.exe"))
        assert ex.process_excluded("keepass.EXE")
        assert not ex.process_excluded("keepassxc.exe")

    def test_falls_back_to_exe_path_name(self) -> None:
        ex = rules(("process", "bitwarden.exe"))
        assert ex.process_excluded(None, r"C:\Users\x\AppData\Local\Bitwarden\Bitwarden.exe")

    def test_unknown_process_not_excluded(self) -> None:
        assert not rules(("process", "keepass.exe")).process_excluded(None, None)


class TestTitleRules:
    def test_case_insensitive_search(self) -> None:
        ex = rules(("title_regex", r"\bbank"))
        assert ex.title_excluded("Online BANKING")
        assert not ex.title_excluded("Banner.psd")

    def test_empty_title_never_excluded(self) -> None:
        ex = rules(("title_regex", ".*"))
        assert not ex.title_excluded(None)
        assert not ex.title_excluded("")

    def test_invalid_regex_fails_closed_as_literal(self) -> None:
        ex = rules(("title_regex", "secret [project"))  # unbalanced bracket
        assert ex.literal_fallbacks == ("secret [project",)
        assert ex.title_excluded("Notes - SECRET [PROJECT plan")
        assert not ex.title_excluded("secret project")


class TestPathRules:
    def test_folder_prefix_whole_components(self) -> None:
        ex = rules(("path", r"C:\Users\x\Private\\"))
        assert ex.path_excluded(r"C:\Users\x\Private")
        assert ex.path_excluded(r"c:/users/X/private/tax/2026.pdf")
        assert not ex.path_excluded(r"C:\Users\x\PrivateNotes\a.txt")  # not a sub-folder

    def test_folders_are_excluded_by_folder_rules_only(self) -> None:
        ex = rules(("path", r"C:\x\app\storage"), ("extension", ".log"))
        assert ex.folder_excluded(r"C:\x\App\Storage")
        assert ex.folder_excluded(r"C:\x\app\storage\logs")
        assert not ex.folder_excluded(r"C:\x\app")  # there is more in it
        assert not ex.folder_excluded(r"C:\x\old.log")  # a folder, whatever its name ends with

    def test_extension_with_or_without_dot(self) -> None:
        ex = rules(("extension", ".KDBX"), ("extension", "pem"))
        assert ex.path_excluded(r"C:\x\vault.kdbx")
        assert ex.path_excluded(r"C:\x\key.PEM")
        assert not ex.path_excluded(r"C:\x\readme")
        assert not ex.path_excluded(r"C:\x\notes.txt")

    def test_unicode_path(self) -> None:
        ex = rules(("path", r"C:\Users\PC\Desktop\Technique Résistances Maroc"))
        assert ex.path_excluded(r"C:\Users\PC\Desktop\technique résistances maroc\a.png")


def test_blank_patterns_ignored_and_unknown_kind_rejected() -> None:
    assert rules(("process", "  ")).processes == frozenset()
    with pytest.raises(ValueError, match="unknown exclusion kind"):
        rules(("color", "red"))


# ------------------------------------------------------------------ filter


class TestPrivacyFilter:
    def test_normal_window_unchanged(self) -> None:
        f = PrivacyFilter(rules(("process", "keepass.exe")))
        obs = window()
        assert f.apply(obs) is obs

    def test_excluded_process_stripped(self) -> None:
        f = PrivacyFilter(rules(("process", "keepass.exe")))
        out = f.apply(window("Database.kdbx - KeePass", "KeePass.exe"))
        assert out.excluded
        assert (out.process_name, out.exe_path, out.pid, out.hwnd, out.window_title) == (
            None,
            None,
            None,
            None,
            None,
        )
        assert (out.ts, out.event) == (1_000, ContextEvent.FOREGROUND)

    def test_sensitive_title_in_normal_app_stripped(self) -> None:
        f = PrivacyFilter(rules(("title_regex", "sign[ -]?in")))
        out = f.apply(window("Sign in - Google Accounts — Mozilla Firefox", "firefox.exe"))
        assert out.excluded and out.window_title is None and out.process_name is None

    def test_already_excluded_stays_stripped(self) -> None:
        f = PrivacyFilter(ExclusionSet())
        out = f.apply(window(excluded=True))
        assert out.window_title is None and out.excluded

    def test_idle_flag_kept(self) -> None:
        f = PrivacyFilter(rules(("process", "keepass.exe")))
        assert f.apply(window(process="keepass.exe", idle=True)).idle

    def test_update_swaps_rules(self) -> None:
        f = PrivacyFilter(ExclusionSet())
        assert not f.apply(window()).excluded
        f.update(rules(("process", "code.exe")))
        assert f.apply(window()).excluded

    def test_path_allowed(self) -> None:
        f = PrivacyFilter(rules(("extension", ".kdbx")))
        assert f.path_allowed(r"C:\x\a.pdf")
        assert not f.path_allowed(r"C:\x\vault.kdbx")

    def test_folder_allowed(self) -> None:
        f = PrivacyFilter(rules(("path", r"C:\x\private")))
        assert f.folder_allowed(r"C:\x")
        assert not f.folder_allowed(r"C:\x\private\tax")


# ------------------------------------------------------------------ end to end


@pytest.fixture
def sink(engine: Engine) -> Iterator[ContextSink]:
    with Session(engine) as s:
        privacy = PrivacyFilter(load_exclusion_set(s))  # the shipped default exclusions
    q = WriteQueue(engine).start()
    yield ContextSink(q, privacy)
    q.stop()


def test_default_rules_load_from_database(engine: Engine) -> None:
    with Session(engine) as s:
        loaded = load_rules(s)
        assert any(r.kind == "process" and r.pattern == "keepass.exe" for r in loaded)
        s.execute(text("UPDATE excluded_patterns SET enabled = 0 WHERE pattern = 'keepass.exe'"))
        s.flush()
        assert not load_exclusion_set(s).process_excluded("keepass.exe")  # disabled = ignored


@pytest.mark.parametrize("title", SECRET_TITLES)
def test_secret_titles_never_stored(sink: ContextSink, engine: Engine, title: str) -> None:
    fut = sink.record(window(title, "firefox.exe"))
    assert fut is not None
    fut.result(10)
    with engine.connect() as conn:
        dump = "\n".join(str(r) for r in conn.execute(text("SELECT * FROM context_log")))
    assert title not in dump
    assert "firefox" not in dump.lower()  # not even the app name


def test_excluded_app_stored_as_marker_only(sink: ContextSink, engine: Engine) -> None:
    fut = sink.record(window("Passwords.kdbx - KeePassXC", "KeePassXC.exe"))
    assert fut is not None
    fut.result(10)
    with Session(engine) as s:
        row = s.scalars(select(ContextLogRow)).one()
    assert row.excluded is True
    assert row.ts == 1_000 and row.event is ContextEvent.FOREGROUND
    assert row.process_name is None and row.exe_path is None
    assert row.pid is None and row.hwnd is None and row.window_title is None


def test_normal_window_stored_in_full(sink: ContextSink, engine: Engine) -> None:
    fut = sink.record(window())
    assert fut is not None
    fut.result(10)
    with Session(engine) as s:
        row = s.scalars(select(ContextLogRow)).one()
    assert row.excluded is False
    assert row.window_title == NORMAL_TITLE
    assert row.process_name == "Code.exe" and row.pid == 4242


def test_user_added_exclusion_applies(engine: Engine) -> None:
    with Session(engine) as s, s.begin():
        s.add(ExcludedPatternRow(kind=ExclusionKind.PROCESS, pattern="WhatsApp.exe"))
    with Session(engine) as s:
        privacy = PrivacyFilter(load_exclusion_set(s))
    with WriteQueue(engine) as q:
        ContextSink(q, privacy).record(window("Chat with Sam", "WhatsApp.exe"))
    with Session(engine) as s:
        row = s.scalars(select(ContextLogRow)).one()
    assert row.excluded and row.window_title is None
