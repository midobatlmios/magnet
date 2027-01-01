"""M2.6: the baseline uses the window in front at arrival and nothing else."""

from __future__ import annotations

import unicodedata
from pathlib import Path

import pytest

from magnet.attribution import (
    Alias,
    ArrivingFile,
    AttributionInputs,
    Decision,
    Outcome,
    Project,
)
from magnet.attribution.baseline import BaselineEngine
from magnet.core.observations import AliasKind, ContextEvent, WindowObservation
from magnet.evaluation.fixtures import format_run, load, run

T = 1_000_000
PROJECTS = (
    Project(1, "Harbor", ("C:\\D\\harbor-app",), (Alias(AliasKind.ABBREVIATION, "HBR"),)),
    Project(2, "Café Noé", (), (Alias(AliasKind.DOMAIN, "noe.example"),)),
    Project(3, "C++ (old)"),
)


def win(
    title: str | None, ts: int = T - 5, event: ContextEvent = ContextEvent.FOREGROUND
) -> WindowObservation:
    return WindowObservation(ts, event, "x.exe", window_title=title)


def decide(*windows: WindowObservation, live: bool = True, as_of: int = T) -> Decision:
    file = ArrivingFile("C:\\D\\harbor.pdf", T, live=live)
    return BaselineEngine().decide(
        AttributionInputs(file, PROJECTS, windows=windows, context_as_of=as_of)
    )


@pytest.mark.parametrize(
    ("title", "project"),
    [
        ("notes - HARBOR - Editor", 1),
        ("a.py - harbor-app - Visual Studio Code", 1),
        ("hbr: plan", 1),
        (unicodedata.normalize("NFD", "menu - café noé"), 2),
        ("learn C++ (old) fast", 3),  # not read as a pattern
        ("Harbors of Europe", None),
        ("noe.example", None),  # web addresses are origin evidence, not names
        ("", None),
        (None, None),
    ],
)
def test_title(title: str | None, project: int | None) -> None:
    d = decide(win(title))
    assert d.project_id == project
    assert d.outcome is (Outcome.UNATTRIBUTED if project is None else Outcome.AUTO)


def test_two_projects_in_the_title_are_unsure() -> None:
    d = decide(win("Harbor / Café Noé"))
    assert d.outcome is Outcome.UNSURE and [c.project_id for c in d.candidates] == [1, 2]


def test_only_the_window_at_arrival() -> None:
    assert decide().outcome is Outcome.UNATTRIBUTED
    assert decide(win("Harbor", T - 9), win("Mail")).outcome is Outcome.UNATTRIBUTED
    assert decide(win("Mail", T), win("Harbor", T + 1), as_of=T + 1).project_id is None
    assert decide(win("Mail", T - 9), win("Harbor", event=ContextEvent.TITLE_CHANGE)).project_id
    assert decide(win("Harbor"), live=False).outcome is Outcome.UNATTRIBUTED
    private = WindowObservation(T - 1, ContextEvent.FOREGROUND, excluded=True)
    assert decide(win("Harbor"), private).outcome is Outcome.UNATTRIBUTED


def test_explanation_keeps_the_title_apart() -> None:
    (e,) = decide(win("secret Harbor")).candidates[0].evidence
    assert "secret" not in e.reason and e.window_title == "secret Harbor"
    assert e.observed_at == T - 5


def test_on_the_invented_set() -> None:
    """The exact mistakes of a simple engine: this is what M3 has to do better."""
    result = run(
        BaselineEngine(),
        load(Path(__file__).resolve().parents[1] / "fixtures" / "attribution.toml"),
    )
    ambiguous = {
        "switched-seconds-ago",
        "project-name-is-a-word",
        "repository-starts-the-same",
        "user-away",
        "screen-locked",
        "recording-was-paused",
        "repository-on-the-screen",
        "address-not-known",
    }
    assert set(result.not_inbox) == ambiguous
    assert set(result.wrong) == ambiguous | {
        "saved-inside-other-project",
        "switched-during-download",
        "chat-picture-while-working",
    }
    assert set(result.not_auto) == {
        "download-from-project-site",
        "file-from-the-repository",
        "learned-many-times",
        "project-site-found-later",
        "saved-inside-no-context",
    }
    assert (result.metrics.precision.hits, result.metrics.precision.total) == (12, 22)
    assert "Wrong project" in format_run("baseline-1", result)
