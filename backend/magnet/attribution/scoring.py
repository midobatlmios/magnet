"""Scores: how strongly the evidence supports each project (spec §5.6). Pure.

For one project, take the strongest item in each family, weigh it, and join the
families with a noisy-OR:

    S(p) = 1 - prod_k (1 - w_k * max_{e in E_k(p)} s_e)

Read it as "the chance that at least one family is right", if each family were an
independent witness. So the score stays between 0 and 1, every extra family can only
raise it, and two weak families give less than one strong one plus a weak one
(0.5 and 0.5 give 0.75; 0.9 and 0.1 give 0.91).

There is no normalization across projects: each project is scored on its own evidence
only. A file with one weakly supported project keeps a low score, instead of becoming
"100% of the candidates".
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from magnet.attribution.types import (
    AttributionSettings,
    Candidate,
    Evidence,
    strongest_per_family,
)

VERSION = "scoring-1"


def score(evidence: Iterable[Evidence], settings: AttributionSettings) -> float:
    """Noisy-OR of the strongest weighted item per family, in [0, 1]."""
    missing = 1.0
    for family, e in strongest_per_family(evidence).items():
        missing *= 1.0 - settings.weight(family) * e.strength
    return min(1.0, max(0.0, 1.0 - missing))


def candidates(
    evidence: Mapping[int, Iterable[Evidence]], settings: AttributionSettings
) -> tuple[Candidate, ...]:
    """Every project with a score above 0, best first (equal scores: lower id first).

    Each candidate keeps all its items, not only the ones that counted: the explanation
    (M3.10) shows the rest too.
    """
    scored = []
    for pid, items in evidence.items():
        kept = tuple(items)
        s = score(kept, settings)
        if s > 0:
            scored.append(Candidate(pid, s, kept))
    return tuple(sorted(scored, key=lambda c: (-c.score, c.project_id)))
