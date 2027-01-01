"""M3.10: explanations, stored form and title redaction."""

from __future__ import annotations

import json

import pytest
from hypothesis import given
from hypothesis import strategies as st

from magnet.attribution import (
    ArrivingFile,
    AttributionInputs,
    Decision,
    FileActivity,
    Focus,
    Outcome,
    Project,
)
from magnet.attribution.decision import MagnetEngine
from magnet.attribution.explanations import explain, from_json, has_titles, redact_titles, to_json
from magnet.core.observations import ContextEvent, WindowObservation

ATLAS = Project(1, "Atlas", (r"C:\Users\sam\Desktop\atlas-web",))
HARBOR = Project(2, "Harbor", (r"C:\Users\sam\Desktop\harbor",))
NAMES = {1: "Atlas", 2: "Harbor"}
T = 1_000_000_000
MIN = 60_000
TITLE = "app.py - atlas-web - Visual Studio Code"
ENGINE = MagnetEngine()


def code(ts: int, title: str = TITLE) -> WindowObservation:
    return WindowObservation(ts, ContextEvent.FOREGROUND, "Code.exe", window_title=title)


def decide(**kw: object) -> Decision:
    path = str(kw.pop("path", r"C:\Users\sam\Downloads\a.pdf"))
    return ENGINE.decide(
        AttributionInputs(ArrivingFile(path, T), (ATLAS, HARBOR), **kw)  # type: ignore[arg-type]
    )


ASSIGNED = decide(windows=(code(T - 5_000),), focus=Focus(1, T - MIN))
UNSURE = decide(
    windows=(code(T - 10 * MIN), code(T - 20_000, "x - harbor - Visual Studio Code")),
)
NOTHING = decide()


def test_round_trip_keeps_everything() -> None:
    for d in (ASSIGNED, UNSURE, NOTHING):
        assert from_json(to_json(d)) == d


def test_a_decision_stored_before_the_last_check_can_still_be_read() -> None:
    data = json.loads(to_json(ASSIGNED))
    del data["checks"]["about_the_file"]
    assert from_json(json.dumps(data)) == ASSIGNED


def test_stored_form_marks_what_counted() -> None:
    d = decide(
        windows=(code(T - 10 * MIN),),
        file_activity=(FileActivity(T - MIN, r"C:\Users\sam\Desktop\atlas-web\b.py"),),
    )
    (atlas,) = json.loads(to_json(d))["candidates"]
    sessions = [e for e in atlas["evidence"] if e["family"] == "session"]
    assert len(sessions) == 2
    assert sum(e["counted"] for e in sessions) == 1
    assert max(sessions, key=lambda e: e["strength"])["counted"]


def test_redaction_clears_titles_and_keeps_the_rest() -> None:
    text = to_json(ASSIGNED)
    assert has_titles(text)
    assert TITLE in text
    cleared, n = redact_titles(text)
    assert n >= 1
    assert TITLE not in cleared
    assert not has_titles(cleared)
    after = from_json(cleared)
    assert [e.reason for c in after.candidates for e in c.evidence] == [
        e.reason for c in ASSIGNED.candidates for e in c.evidence
    ]
    assert redact_titles(cleared) == (cleared, 0)


def test_sentences_when_assigned() -> None:
    lines = explain(ASSIGNED, NAMES)
    assert lines[0].startswith("Assigned to Atlas (")
    assert any(line.startswith("Code had it open when it arrived (atlas-web)") for line in lines)
    assert any(TITLE in line for line in lines)
    assert not any(TITLE in line for line in explain(ASSIGNED, NAMES, titles=False))
    assert not any(
        TITLE in line for line in explain(from_json(redact_titles(to_json(ASSIGNED))[0]), NAMES)
    )


def test_sentences_when_unsure_name_the_failed_check_and_the_runner_up() -> None:
    assert UNSURE.outcome is Outcome.UNSURE
    lines = explain(UNSURE, NAMES)
    assert lines[0].startswith("Not sure, best guess Harbor")
    assert (
        "Left to you: another project is too close; only what was open at the time points to it, "
        "nothing about the file itself." in lines
    )
    assert lines[-1].startswith("Runner-up: Atlas (")


def test_sentences_when_nothing_and_for_an_unknown_project() -> None:
    assert explain(NOTHING, NAMES) == ["No project found: nothing pointed to any project."]
    assert explain(ASSIGNED, {})[0].startswith("Assigned to project #1 (")


def test_an_unknown_format_is_refused() -> None:
    with pytest.raises(ValueError, match="format"):
        from_json('{"format": 99}')


@given(st.text(max_size=40))
def test_any_title_round_trips_and_is_cleared(title: str) -> None:
    d = decide(windows=(code(T - 5_000, title + " - atlas-web - Visual Studio Code"),))
    text = to_json(d)
    assert from_json(text) == d
    assert not has_titles(redact_titles(text)[0])
