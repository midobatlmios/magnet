"""Accuracy metrics (spec §11.1). Pure: decisions and true answers in, numbers out.

Counting rules (architecture D23):

- Files answered together (one unpacked zip) are one judgement: each weighs ``1 / size``,
  so a batch of 34 pictures counts as one file. Only "inbox per day" counts every file,
  because that is the work the user sees.
- A file labelled "no project" that was assigned automatically is wrong.
- Inbox recall asks whether the right project was offered, so it only covers inbox files
  that have a project.
- Files that arrived inside a project folder never enter the headline numbers (D1a).
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from magnet.attribution import Decision, Outcome

Z95 = 1.959963984540054
TOP = 3
BANDS = ((0.0, 0.60), (0.60, 0.70), (0.70, 0.80), (0.80, 0.90), (0.90, 1.0))

TARGET_PRECISION = 0.85
TARGET_LOWER_BOUND = 0.80
TARGET_REVIEWED = 200
TARGET_INBOX_PER_DAY = 10
TARGET_INBOX_RECALL = 0.80


def wilson(hits: float, total: float) -> tuple[float, float] | None:
    """95 % Wilson score interval; None without data."""
    if total <= 0:
        return None
    p = hits / total
    z2 = Z95 * Z95
    centre = (p + z2 / (2 * total)) / (1 + z2 / total)
    half = Z95 / (1 + z2 / total) * math.sqrt(p * (1 - p) / total + z2 / (4 * total * total))
    return max(0.0, centre - half), min(1.0, centre + half)


@dataclass(slots=True)
class Ratio:
    hits: float = 0.0  # weighted: one judgement = 1
    total: float = 0.0
    files: int = 0

    def add(self, hit: bool, weight: float) -> None:
        self.hits += weight * hit
        self.total += weight
        self.files += 1

    @property
    def value(self) -> float | None:
        return self.hits / self.total if self.total else None

    @property
    def interval(self) -> tuple[float, float] | None:
        return wilson(self.hits, self.total)

    def to_json(self) -> dict[str, Any]:
        def r(x: float | None) -> float | None:
            return None if x is None else round(x, 4)

        low, high = self.interval or (None, None)
        return {
            "value": r(self.value),
            "low": r(low),
            "high": r(high),
            "hits": r(self.hits),
            "total": r(self.total),
            "files": self.files,
        }


@dataclass(frozen=True, slots=True)
class Shown:
    """A percentage as people read it, never without its size and range (spec §11.1)."""

    value: str
    counted: str
    range: str


def _number(x: float) -> str:
    return f"{x:,.1f}".removesuffix(".0")


def shown(r: Ratio) -> Shown | None:
    """None: there is nothing to show yet."""
    if r.value is None or r.interval is None:
        return None
    low, high = r.interval
    return Shown(
        f"{r.value:.1%}", f"{_number(r.hits)} of {_number(r.total)}", f"{low:.0%} to {high:.0%}"
    )


@dataclass(frozen=True, slots=True)
class Judged:
    """One decision with what is needed to judge it."""

    file: str  # public_id
    decision: Decision
    group: str  # files with the same group are one judgement
    labelled: bool = False
    project_id: int | None = None  # the true project; None = no project (if labelled)
    file_type: str | None = None
    origins: tuple[str, ...] = ()
    in_project_path: bool = False

    @property
    def auto(self) -> bool:
        return self.decision.outcome is Outcome.AUTO

    @property
    def correct(self) -> bool:
        return self.labelled and self.auto and self.decision.project_id == self.project_id


@dataclass(slots=True)
class Metrics:
    precision: Ratio = field(default_factory=Ratio)
    auto_rate: Ratio = field(default_factory=Ratio)
    inbox_rate: Ratio = field(default_factory=Ratio)
    inbox_recall: Ratio = field(default_factory=Ratio)
    inbox_files: int = 0
    active_days: int = 0
    calibration: dict[str, Ratio] = field(default_factory=dict)
    # dimension -> key -> precision; "project" is keyed by the assigned project's id
    by: dict[str, dict[str, Ratio]] = field(default_factory=dict)
    in_project_precision: Ratio = field(default_factory=Ratio)
    wrong: list[Judged] = field(default_factory=list)  # wrong automatic decisions

    @property
    def inbox_per_day(self) -> float | None:
        return self.inbox_files / self.active_days if self.active_days else None

    @property
    def precision_proven(self) -> bool:
        """Spec §11.2: the target may be claimed only with enough evidence."""
        interval = self.precision.interval
        return (
            interval is not None
            and (self.precision.value or 0.0) >= TARGET_PRECISION
            and interval[0] >= TARGET_LOWER_BOUND
            and self.precision.total >= TARGET_REVIEWED
        )

    def to_json(self) -> dict[str, Any]:
        return {
            "precision": self.precision.to_json(),
            "precision_proven": self.precision_proven,
            "auto_rate": self.auto_rate.to_json(),
            "inbox_rate": self.inbox_rate.to_json(),
            "inbox_recall": self.inbox_recall.to_json(),
            "inbox_files": self.inbox_files,
            "active_days": self.active_days,
            "calibration": {k: v.to_json() for k, v in self.calibration.items()},
            "by": {
                dim: {k: v.to_json() for k, v in sorted(keys.items())}
                for dim, keys in self.by.items()
            },
            "in_project_precision": self.in_project_precision.to_json(),
        }


def band(score: float) -> str:
    """Bands include their lower end; the last one also includes 1.0."""
    for low, high in BANDS:
        if score < high:
            return f"{low:.2f}-{high:.2f}"
    return f"{BANDS[-1][0]:.2f}-{BANDS[-1][1]:.2f}"


def compute(judged: Sequence[Judged], active_days: int) -> Metrics:
    m = Metrics(active_days=active_days)
    m.calibration = {f"{low:.2f}-{high:.2f}": Ratio() for low, high in BANDS}
    by: dict[str, defaultdict[str, Ratio]] = {
        dim: defaultdict(Ratio) for dim in ("project", "file_type", "family", "origin")
    }
    eligible = [j for j in judged if j.decision.outcome is not Outcome.EXCLUDED]
    inside = [j for j in eligible if j.in_project_path]
    headline = [j for j in eligible if not j.in_project_path]

    for j, w in _weighted(inside):
        if j.labelled and j.auto:
            m.in_project_precision.add(j.correct, w)

    for j, w in _weighted(headline):
        m.auto_rate.add(j.auto, w)
        m.inbox_rate.add(not j.auto, w)
        if not j.auto:
            m.inbox_files += 1
    # Weights again among the labelled files only: a group must add up to 1 there too.
    for j, w in _weighted([j for j in headline if j.labelled]):
        if not j.auto:
            if j.project_id is not None:
                top = {c.project_id for c in j.decision.candidates[:TOP]}
                m.inbox_recall.add(j.project_id in top, w)
            continue
        m.precision.add(j.correct, w)
        m.calibration[band(j.decision.score)].add(j.correct, w)
        for dim, key in _keys(j):
            by[dim][key].add(j.correct, w)
        if not j.correct:
            m.wrong.append(j)
    m.by = {dim: dict(keys) for dim, keys in by.items()}
    return m


def _weighted(judged: Sequence[Judged]) -> Iterable[tuple[Judged, float]]:
    size: defaultdict[str, int] = defaultdict(int)
    for j in judged:
        size[j.group] += 1
    return [(j, 1 / size[j.group]) for j in judged]


def _keys(j: Judged) -> Iterable[tuple[str, str]]:
    yield "project", str(j.decision.project_id)
    yield "file_type", j.file_type or "unknown"
    for family in j.decision.candidates[0].strongest():
        yield "family", family.value
    for origin in j.origins or ("none",):
        yield "origin", origin
