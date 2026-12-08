"""M2.5: the invented attribution cases are valid, private and judged correctly."""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from magnet.attribution import AttributionInputs, Candidate, Decision, Evidence, Family, Outcome
from magnet.engine.inputs import load_projects
from magnet.evaluation.evaluate import InboxEngine
from magnet.evaluation.fixtures import Expect, Fixture, FixtureError, load, run
from magnet.projects import registry
from magnet.projects.registry import ProjectChange

PATH = Path(__file__).resolve().parents[1] / "fixtures" / "attribution.toml"


@pytest.fixture(scope="module")
def cases() -> list[Fixture]:
    return load(PATH)


def test_the_set(cases: list[Fixture]) -> None:
    count = Counter(c.expect for c in cases)
    assert count[Expect.AUTO] >= 10 and count[Expect.INBOX] >= 20 and count[Expect.EITHER] >= 5
    assert {c.project_id for c in cases} == {None, 1, 2, 3, 4, 5}
    inside = {c.name for c in cases if c.in_project_path}
    assert inside == {"saved-inside-other-project", "saved-inside-no-context"}


def test_nothing_real() -> None:
    """Only the invented user, invented sites and the invented GitHub account."""
    text = PATH.read_text(encoding="utf-8")
    assert set(re.findall(r"[A-Z]:\\(?:Users\\)?([^\\'\"]+)", text)) == {"sam"}
    for host, rest in re.findall(r"https?://([^/\"\s]+)([^\"\s]*)", text):
        assert host.endswith(".example") or (host == "github.com" and rest.startswith("/sam-dev/"))


def test_projects_could_be_registered(engine: Engine, cases: list[Fixture]) -> None:
    """The registry accepts them and gives the engine exactly the same."""
    projects = cases[0].inputs.projects
    with Session(engine) as s:
        for p in projects:
            change = ProjectChange(
                name=p.name,
                add_paths=[(path, None) for path in p.paths],
                add_aliases=[f"{a.kind.value}:{a.value}" for a in p.aliases],
            )
            registry.add(s, change, 1)
        assert load_projects(s) == projects


class Always:
    """Assigns everything to one project."""

    version = "always-1"

    def decide(self, inputs: AttributionInputs) -> Decision:
        e = Evidence(1, Family.DIRECT, 0.9, "r")
        return Decision(
            Outcome.AUTO,
            self.version,
            inputs.as_of,
            project_id=1,
            candidates=(Candidate(1, 0.9, (e,)),),
        )


def test_run(cases: list[Fixture]) -> None:
    nothing = run(InboxEngine(), cases)
    assert nothing.wrong == nothing.not_inbox == []
    assert nothing.not_auto == [c.name for c in cases if c.expect is Expect.AUTO]

    everything = run(Always(), cases)
    assert everything.not_auto == []
    assert everything.wrong == [c.name for c in cases if c.project_id != 1]
    # ambiguous and guessed right is still not allowed
    assert "title-missing" in everything.not_inbox and "title-missing" not in everything.wrong
    assert everything.metrics.precision.files == len(cases) - 2  # without the in-project ones


CASE = """
[[projects]]
name = "P"
[[cases]]
name = "c"
why = "w"
path = 'C:\\x'
"""


@pytest.mark.parametrize(
    ("rest", "message"),
    [
        ('expect = "auto"', "needs a project"),
        ('expect = "maybe"', "maybe"),
        ('expect = "auto"\nproject = "Q"', "Q"),
        ('expect = "inbox"\nwindow = []', "unknown: window"),
        ('expect = "inbox"\nwindows = [{ ago = 1, titel = "x" }]', "titel"),
        ('expect = "inbox"\nwindows = [{ ago = -1 }]', "newer than"),
        ('expect = "inbox"\nwindows = [{ ago = 1 }, { ago = 2 }]', "oldest first"),
        (
            'expect = "inbox"\n[[cases]]\nname = "c"\nwhy = ""\npath = "x"\nexpect = "inbox"',
            "twice",
        ),
    ],
)
def test_mistakes_are_reported(tmp_path: Path, rest: str, message: str) -> None:
    path = tmp_path / "f.toml"
    path.write_text(CASE + rest, encoding="utf-8")
    with pytest.raises(FixtureError, match=message):
        load(path)
