"""M2.2: which files are asked about, and that answers are stored safely."""

from __future__ import annotations

import io
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from magnet.core.clock import FakeClock
from magnet.core.errors import MagnetError
from magnet.core.observations import ContextEvent, OriginSource
from magnet.core.terminal import clean
from magnet.database.models import ContextLogRow, FileEventSource, FileEventType
from magnet.database.repositories import files as files_repo
from magnet.evaluation.label_cli import Labeller
from magnet.evaluation.labels import LabelStore, eligible, group, hints
from magnet.projects import registry
from magnet.projects.registry import ProjectChange

DL = "C:\\Users\\x\\Downloads"
MIN = 60_000


def arrive(s: Session, name: str, ts: int, **kw: object) -> None:
    source = kw.pop("source", FileEventSource.WATCHER)
    facts = files_repo.FileFacts(path=f"{DL}\\{name}", ts=ts, **kw)  # type: ignore[arg-type]
    files_repo.record_present(s, facts, FileEventType.CREATED, source)  # type: ignore[arg-type]


@pytest.fixture
def s(engine: Engine) -> Iterator[Session]:
    with Session(engine) as session:
        registry.add(session, ProjectChange(name="Alpha", add_paths=[(f"{DL}\\alpha", None)]), 1)
        registry.add(session, ProjectChange(name="beta"), 1)
        registry.add(session, ProjectChange(name="Old", archived=True), 1)
        yield session


def names(session: Session, skip: tuple[str, ...] = ()) -> list[str]:
    return [i.path.removeprefix(DL + "\\") for i in eligible(session, skip)]


def test_eligible(s: Session) -> None:
    arrive(s, "b.pdf", 2)
    arrive(s, "a.pdf", 1)
    arrive(s, "before.pdf", 1, baseline=True)
    arrive(s, "alpha\\in.txt", 3)
    arrive(s, "film.mkv.fdmdownload", 4)
    arrive(s, "Lygia\\x.glsl", 5)
    arrive(s, "lygia2\\y.glsl", 6)
    assert names(s, (f"{DL}\\LYGIA\\",)) == ["a.pdf", "b.pdf", "lygia2\\y.glsl"]


def test_only_files_landing_together_in_a_subfolder_are_grouped(s: Session) -> None:
    arrive(s, "one.pdf", 0)
    arrive(s, "two.pdf", 1)  # directly in Downloads: asked separately
    arrive(s, "zip\\1.jpg", 2)
    arrive(s, "other.pdf", 3)
    arrive(s, "zip\\2.jpg", 2 * MIN)
    arrive(s, "zip\\later.jpg", 9 * MIN)
    got = [[i.path.rpartition("\\")[2] for i in g] for g in group(eligible(s), [DL])]
    assert got == [["one.pdf"], ["two.pdf"], ["1.jpg", "2.jpg"], ["other.pdf"], ["later.jpg"]]


def test_hints(s: Session) -> None:
    for ts, title, excluded in ((5, "Docs", False), (15, None, True), (99, "Future", False)):
        s.add(
            ContextLogRow(
                ts=ts, event=ContextEvent.FOREGROUND, window_title=title, excluded=excluded
            )
        )
    origin = files_repo.OriginData(OriginSource.ZONE_IDENTIFIER, host_url="https://x.org/a")
    arrive(s, "a", 10, origins=(origin,))
    arrive(s, "b", 20)
    arrive(s, "c", 30, source=FileEventSource.RESCAN)
    a, b, c = (hints(s, i) for i in eligible(s))
    assert (a.url, a.window) == ("https://x.org/a", "Docs")
    assert b.window == "(private app)" and c.window is None


# ------------------------------------------------------------------ the questions


def session_with(s: Session, tmp_path: Path, *answers: str) -> tuple[LabelStore, str, list[str]]:
    """Run the tool with typed answers; input ends (Ctrl+Z) after the last one."""
    feed, out, shown = iter(answers), io.StringIO(), list[str]()

    def ask(_prompt: str) -> str:
        try:
            return next(feed)
        except StopIteration:
            raise EOFError from None

    tool = Labeller(s, LabelStore(tmp_path), FakeClock(7), ask=ask, out=out, show=shown.append)
    items = eligible(s)
    tool.run(group(items, [DL]))
    tool.stats(items)
    return LabelStore(tmp_path), out.getvalue(), shown  # re-read from disk


def test_answers_are_saved(s: Session, tmp_path: Path) -> None:
    for i, name in enumerate(("a.pdf", "b.pdf", "c.pdf", "d.pdf")):
        arrive(s, name, i)
    a, b, _c, d = (i.public_id for i in eligible(s))
    store, out, shown = session_with(s, tmp_path, "f", "9", "2", "N", "s", "1")
    alpha, beta = registry.find(s, "alpha").public_id, registry.find(s, "beta").public_id
    assert {k: v.project for k, v in store.labels.items()} == {a: beta, b: None, d: alpha}
    assert "1 = Alpha   2 = beta" in out and "Old" not in out
    assert "Not one of the choices" in out and shown == [f"{DL}\\a.pdf"]
    assert "3 files labelled" in out and "1 left" in out
    assert f"{store.judgements()} of 50 separate answers" in out


def test_group_is_one_answer_unless_split(s: Session, tmp_path: Path) -> None:
    for i in range(3):
        arrive(s, f"zip\\{i}.jpg", i)
    store, out, _ = session_with(s, tmp_path, "1")
    assert len(store.labels) == 3 and store.judgements() == 1 and "and 2 more" in out
    store, _, _ = session_with(s, tmp_path, "e", "1", "n", "2")
    assert store.judgements() == 3 and len({x.project for x in store.labels.values()}) == 3


def test_undo_restores_the_earlier_answer(s: Session, tmp_path: Path) -> None:
    arrive(s, "a.pdf", 1)
    arrive(s, "b.pdf", 2)
    before = session_with(s, tmp_path, "1")[0].labels
    store, out, _ = session_with(s, tmp_path, "2", "n", "u", "u", "u")
    assert store.labels == before and "Nothing to undo" in out


def test_label_file_holds_no_names_and_is_never_overwritten_when_broken(
    s: Session, tmp_path: Path
) -> None:
    arrive(s, "secret-name.pdf", 1)
    session_with(s, tmp_path, "1")
    path = tmp_path / "labels.json"
    text = path.read_text("utf-8")
    assert "secret" not in text and "Alpha" not in text and "Downloads" not in text
    path.write_text(text[:-9], "utf-8")
    with pytest.raises(MagnetError, match="cannot read the labels"):
        LabelStore(tmp_path)


def test_skip_folders_are_remembered_once(tmp_path: Path) -> None:
    store = LabelStore(tmp_path)
    for folder in ("C:\\École", "c:\\école", "C:\\b"):
        store.add_skip_folder(folder)
    assert LabelStore(tmp_path).skip_folders() == ["C:\\École", "C:\\b"]


def test_clean() -> None:
    assert clean("a\x1b[2Jb\nc") == "a [2Jb c" and len(clean("x" * 500)) == 110
