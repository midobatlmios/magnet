"""The invented test files of ``tests/fixtures/attribution.toml`` (spec §11.3, M2.5).

They go through the same replay and metrics as recorded files. The format is explained
at the top of the file.
"""

from __future__ import annotations

import tomllib
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path, PureWindowsPath
from typing import Any

from magnet.attribution import (
    Alias,
    ArrivingFile,
    AttributionEngine,
    AttributionInputs,
    FileActivity,
    Focus,
    LearnedAssociation,
    LearnedKind,
    Origin,
    Project,
)
from magnet.core.errors import MagnetError
from magnet.core.observations import ContextEvent, OriginSource, WindowObservation
from magnet.evaluation.metrics import Judged, Metrics, compute
from magnet.evaluation.replay import Case, replay
from magnet.projects.registry import parse_alias

ARRIVED_AT = 1_772_445_600_000  # 2026-03-02 10:00 UTC; any moment would do


class FixtureError(MagnetError):
    pass


class Expect(StrEnum):
    AUTO = "auto"
    INBOX = "inbox"
    EITHER = "either"


@dataclass(frozen=True, slots=True)
class Fixture:
    name: str
    why: str
    expect: Expect
    project_id: int | None  # the true project; None = no project
    inputs: AttributionInputs

    @property
    def in_project_path(self) -> bool:
        # Windows paths compare without case, whole folder names only
        path = PureWindowsPath(self.inputs.file.path)
        return any(
            path.is_relative_to(p) for project in self.inputs.projects for p in project.paths
        )


@dataclass(frozen=True, slots=True)
class FixtureRun:
    metrics: Metrics
    judged: list[Judged]
    wrong: list[str]  # assigned to a wrong project, or to one when it belongs to none
    not_inbox: list[str]  # ambiguous, but assigned (GATE M3: must be empty)
    not_auto: list[str]  # clear, but left to the user


def load(path: Path) -> list[Fixture]:
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    projects = tuple(
        Project(
            i,
            p["name"],
            tuple(p.get("paths", ())),
            tuple(Alias(*parse_alias(a)) for a in p.get("aliases", ())),
        )
        for i, p in enumerate(data["projects"], start=1)
    )
    ids = {p.name: p.id for p in projects}
    found: list[Fixture] = []
    for raw in data["cases"]:
        name = raw.get("name", "(no name)")
        try:
            fixture = _fixture(dict(raw), projects, ids)
        except (KeyError, TypeError, ValueError) as exc:
            raise FixtureError(f"fixture {name}: {type(exc).__name__}: {exc}") from exc
        if any(f.name == fixture.name for f in found):
            raise FixtureError(f"fixture {name} appears twice")
        found.append(fixture)
    return found


def _fixture(raw: dict[str, Any], projects: tuple[Project, ...], ids: dict[str, int]) -> Fixture:
    """Takes every key out of ``raw``: a misspelt one is left over and refused."""
    name, why, expect = raw.pop("name"), raw.pop("why"), Expect(raw.pop("expect"))
    truth = raw.pop("project", None)
    if expect is Expect.AUTO and truth is None:
        raise ValueError("a clear case needs a project")
    learned = tuple(
        LearnedAssociation(LearnedKind(x.pop("kind")), project_id=ids[x.pop("project")], **x)
        for x in raw.pop("learned", ())
    )
    focus = raw.pop("focus", None)
    inputs = AttributionInputs(
        file=ArrivingFile(
            path=raw.pop("path"),
            arrived_at=ARRIVED_AT,
            live=raw.pop("live", True),
            file_type=raw.pop("file_type", None),
            origins=tuple(_origin(o) for o in raw.pop("origins", ())),
        ),
        projects=projects,
        windows=tuple(_window(w) for w in raw.pop("windows", ())),
        file_activity=tuple(
            FileActivity(_ts(a["ago"]), a["path"]) for a in raw.pop("activity", ())
        ),
        learned=learned,
        learned_as_of=ARRIVED_AT if learned else None,
        focus=Focus(ids[focus["project"]], _ts(focus["ago"])) if focus else None,
    )
    if raw:
        raise ValueError(f"unknown: {', '.join(raw)}")
    return Fixture(name, why, expect, None if truth is None else ids[truth], inputs)


def _ts(ago_s: float) -> int:
    return ARRIVED_AT - int(ago_s * 1000)


def _window(raw: dict[str, Any]) -> WindowObservation:
    raw = dict(raw)
    return WindowObservation(
        ts=_ts(raw.pop("ago")),
        event=ContextEvent(raw.pop("event", ContextEvent.FOREGROUND)),
        process_name=raw.pop("app", None),
        window_title=raw.pop("title", None),
        **raw,
    )


def _origin(raw: dict[str, Any]) -> Origin:
    raw = dict(raw)
    window, started = raw.pop("window", None), raw.pop("download_started_ago", None)
    return Origin(
        OriginSource(raw.pop("source")),
        window=_window(window) if window else None,
        download_started_at=None if started is None else _ts(started),
        **raw,
    )


def run(engine: AttributionEngine, fixtures: Sequence[Fixture]) -> FixtureRun:
    results = replay(engine, [Case(f.name, f.inputs, 0) for f in fixtures])
    judged = [
        Judged(
            file=f.name,
            decision=r.decision,
            group=f.name,
            labelled=True,
            project_id=f.project_id,
            file_type=f.inputs.file.file_type,
            origins=tuple(o.source.value for o in f.inputs.file.origins),
            in_project_path=f.in_project_path,
        )
        for f, r in zip(fixtures, results, strict=True)
    ]
    pairs = list(zip(fixtures, judged, strict=True))
    return FixtureRun(
        metrics=compute(judged, active_days=1),
        judged=judged,
        wrong=[f.name for f, j in pairs if j.auto and not j.correct],
        not_inbox=[f.name for f, j in pairs if j.auto and f.expect is Expect.INBOX],
        not_auto=[f.name for f, j in pairs if not j.auto and f.expect is Expect.AUTO],
    )


def format_run(version: str, result: FixtureRun) -> str:
    p = result.metrics.precision
    auto = sum(j.auto for j in result.judged)
    lines = [
        f"Engine {version} on {len(result.judged)} invented files: {auto} assigned",
        "Precision "
        + ("no data" if p.value is None else f"{p.value:.1%} ({p.hits:g} of {p.total:g})"),
    ]
    for text, names in (
        ("Wrong project", result.wrong),
        ("Ambiguous, but assigned", result.not_inbox),
        ("Clear, but left to you", result.not_auto),
    ):
        lines += ["", f"{text}: {len(names)}", *(f"  {n}" for n in names)]
    return "\n".join(lines)
