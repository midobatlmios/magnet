"""What the attribution engine receives and what it answers (spec §4.6, §4.7, §5.6).

Plain immutable data. The live pipeline and the replay harness build the same
``AttributionInputs``; any engine (the M2 baseline, the M3 engine) answers with a
``Decision``. Objects check themselves when built, so an input that shows the engine
the future, or a decision that contradicts itself, fails at once instead of quietly
bending the accuracy numbers.

All times are UTC milliseconds. Paths are Windows paths as recorded.
"""

from __future__ import annotations

import itertools
from collections.abc import Iterable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol

from magnet.core.observations import AliasKind, OriginSource, WindowObservation


class Family(StrEnum):
    """Evidence families; within one, only the strongest item counts."""

    ORIGIN = "origin"  # O: where it came from or was saved
    DIRECT = "direct"  # D: what was in front when it arrived
    SESSION = "session"  # S: recent activity
    LEARNED = "learned"  # L: earlier reviews
    FOCUS = "focus"  # F: project picked in the tray


class Outcome(StrEnum):
    AUTO = "auto"
    UNSURE = "unsure"
    UNATTRIBUTED = "unattributed"
    EXCLUDED = "excluded"


class LearnedKind(StrEnum):
    DOMAIN = "domain"
    TOKEN = "token"  # noqa: S105 - a word in a file name, not a secret
    WINDOW_PATTERN = "window_pattern"


def _unit(name: str, value: float) -> None:
    if not 0.0 <= value <= 1.0:  # also refuses NaN
        raise ValueError(f"{name} must be between 0 and 1, got {value}")


# ------------------------------------------------------------------ inputs


@dataclass(frozen=True, slots=True)
class Origin:
    """One ``file_origins`` row. ``window`` is set for screenshots only."""

    source: OriginSource
    host_url: str | None = None
    referrer_url: str | None = None
    tab_url: str | None = None
    download_started_at: int | None = None
    window: WindowObservation | None = None


@dataclass(frozen=True, slots=True)
class ArrivingFile:
    """The file as it was when it arrived, not as it is now."""

    path: str
    arrived_at: int
    # False when a rescan or the startup catch-up found it: ``arrived_at`` is then only
    # when it was noticed, so what was on screen says nothing about it.
    live: bool = True
    file_type: str | None = None
    size: int | None = None
    exif_capture_at: int | None = None
    origins: tuple[Origin, ...] = ()


@dataclass(frozen=True, slots=True)
class FileActivity:
    """Another file created or changed before the arrival (feeds family S)."""

    ts: int
    path: str


@dataclass(frozen=True, slots=True)
class Alias:
    kind: AliasKind
    value: str


@dataclass(frozen=True, slots=True)
class Project:
    id: int
    name: str
    paths: tuple[str, ...] = ()  # main folder first
    aliases: tuple[Alias, ...] = ()
    # Somewhere files go that is no project ("Studies"). Its name is an everyday word, so
    # finding it in a window title says nothing; other names the user gave it still count.
    place: bool = False


@dataclass(frozen=True, slots=True)
class LearnedAssociation:
    kind: LearnedKind
    value: str
    project_id: int
    agree: int
    disagree: int = 0


@dataclass(frozen=True, slots=True)
class Focus:
    """Project picked in the tray and still active at arrival."""

    project_id: int
    since: int


@dataclass(frozen=True, slots=True)
class AttributionSettings:
    """Starting values from spec §5.6, tuned in replay (M3.14)."""

    auto_min_score: float = 0.60
    auto_min_margin: float = 0.20
    unsure_min_score: float = 0.25
    weight_origin: float = 1.0
    weight_direct: float = 1.0
    weight_session: float = 1.0
    weight_learned: float = 1.0
    weight_focus: float = 1.0
    direct_window_ms: int = 30_000
    session_window_ms: int = 15 * 60_000
    session_half_life_ms: int = 5 * 60_000

    def __post_init__(self) -> None:
        for name in ("auto_min_score", "auto_min_margin", "unsure_min_score"):
            _unit(name, getattr(self, name))
        for family in Family:
            _unit(f"weight_{family.value}", self.weight(family))
        if self.unsure_min_score > self.auto_min_score:
            raise ValueError("unsure_min_score cannot be above auto_min_score")
        if min(self.direct_window_ms, self.session_window_ms) < 0 or self.session_half_life_ms <= 0:
            raise ValueError("time windows cannot be negative, the half-life must be positive")

    def weight(self, family: Family) -> float:
        return float(getattr(self, f"weight_{family.value}"))


@dataclass(frozen=True, slots=True)
class AttributionInputs:
    """Everything a decision may depend on, as of the file's arrival.

    ``context_as_of`` is the newest moment the engine may know about. Normally the
    arrival itself; at most ``direct_window_ms`` later (spec §5.6 allows ±30 s for
    direct context). Reviews (``learned``) and focus are never newer than the arrival (D5).
    """

    file: ArrivingFile
    projects: tuple[Project, ...]
    windows: tuple[WindowObservation, ...] = ()  # oldest first
    file_activity: tuple[FileActivity, ...] = ()  # oldest first, without this file
    learned: tuple[LearnedAssociation, ...] = ()
    learned_as_of: int | None = None  # newest review behind ``learned``
    focus: Focus | None = None
    settings: AttributionSettings = field(default_factory=AttributionSettings)
    context_as_of: int | None = None  # None = the arrival

    def __post_init__(self) -> None:
        arrived = self.file.arrived_at
        if self.context_as_of is None:
            object.__setattr__(self, "context_as_of", arrived)
        if not arrived <= self.as_of <= arrived + self.settings.direct_window_ms:
            raise ValueError("context_as_of must be within direct_window_ms after the arrival")
        for name, times in (
            ("windows", [w.ts for w in self.windows]),
            ("file_activity", [a.ts for a in self.file_activity]),
        ):
            if any(a > b for a, b in itertools.pairwise(times)):
                raise ValueError(f"{name} must be ordered oldest first")
            if times and times[-1] > self.as_of:
                raise ValueError(f"{name} contains something newer than context_as_of")
        if any(o.window is not None and o.window.ts > self.as_of for o in self.file.origins):
            raise ValueError("an origin's window is newer than context_as_of")
        if self.learned and self.learned_as_of is None:
            raise ValueError("learned associations need learned_as_of")
        if self.learned_as_of is not None and self.learned_as_of > arrived:
            raise ValueError("learned associations are newer than the arrival")
        if self.focus is not None and self.focus.since > arrived:
            raise ValueError("focus is newer than the arrival")
        if len({p.id for p in self.projects}) != len(self.projects):
            raise ValueError("the same project appears twice")

    @property
    def as_of(self) -> int:
        return self.file.arrived_at if self.context_as_of is None else self.context_as_of


# ------------------------------------------------------------------ decision


@dataclass(frozen=True, slots=True)
class Evidence:
    """One reason to link the file to one project.

    ``reason`` must not contain a window title: titles go in ``window_title`` so that
    title retention (D2a) can clear them and keep the rest of the explanation.
    """

    project_id: int
    family: Family
    strength: float
    reason: str
    observed_at: int | None = None  # the observation it comes from
    window_title: str | None = None

    def __post_init__(self) -> None:
        _unit("strength", self.strength)


@dataclass(frozen=True, slots=True)
class Candidate:
    project_id: int
    score: float
    evidence: tuple[Evidence, ...]

    def __post_init__(self) -> None:
        _unit("score", self.score)
        if any(e.project_id != self.project_id for e in self.evidence):
            raise ValueError("evidence belongs to another project")

    def strongest(self) -> dict[Family, Evidence]:
        """The item that counts in each family (the first one when equally strong)."""
        return strongest_per_family(self.evidence)


def strongest_per_family(items: Iterable[Evidence]) -> dict[Family, Evidence]:
    """The item that counts in each family (the first one when equally strong)."""
    best: dict[Family, Evidence] = {}
    for e in items:
        if e.family not in best or e.strength > best[e.family].strength:
            best[e.family] = e
    return best


@dataclass(frozen=True, slots=True)
class Checks:
    """The conditions for an automatic decision (spec §5.6, and the last one: D64)."""

    strength: bool
    margin: bool
    not_ambient_only: bool
    no_contradiction: bool
    about_the_file: bool = True  # decisions stored before D64 do not have it

    @property
    def passed(self) -> bool:
        return (
            self.strength
            and self.margin
            and self.not_ambient_only
            and self.no_contradiction
            and self.about_the_file
        )


@dataclass(frozen=True, slots=True)
class Decision:
    outcome: Outcome
    engine_version: str
    context_as_of: int
    project_id: int | None = None  # set only when outcome is AUTO
    candidates: tuple[Candidate, ...] = ()  # best first
    checks: Checks | None = None  # None: the engine does not use the checks
    learned_as_of: int | None = None

    def __post_init__(self) -> None:
        if any(a.score < b.score for a, b in itertools.pairwise(self.candidates)):
            raise ValueError("candidates must be ordered best first")
        if len({c.project_id for c in self.candidates}) != len(self.candidates):
            raise ValueError("the same project is a candidate twice")
        if self.outcome is not Outcome.AUTO:
            if self.project_id is not None:
                raise ValueError(f"an {self.outcome.value} decision has no project")
            return
        if not self.candidates or self.project_id != self.candidates[0].project_id:
            raise ValueError("an automatic decision must pick the best candidate")
        if self.checks is not None and not self.checks.passed:
            raise ValueError("an automatic decision must pass all checks")

    @property
    def score(self) -> float:
        return self.candidates[0].score if self.candidates else 0.0

    @property
    def margin(self) -> float:
        """Lead over the runner-up (a missing runner-up counts as 0)."""
        second = self.candidates[1].score if len(self.candidates) > 1 else 0.0
        return self.score - second


class AttributionEngine(Protocol):
    """Same inputs, same decision, every time: no clock, disk, database or randomness."""

    @property
    def version(self) -> str:
        """Changes whenever the same inputs could give a different decision."""

    def decide(self, inputs: AttributionInputs) -> Decision: ...
