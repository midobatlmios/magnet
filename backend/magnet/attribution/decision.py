"""The decision rule and the M3 engine (spec §5.6). Pure.

A file is assigned automatically only when all five checks pass:

1. **strength:** the best score is at least ``auto_min_score`` (0.60);
2. **margin:** it leads the runner-up by at least ``auto_min_margin`` (0.20), or it is
   decisive: saved inside its folder (an origin item at 1.0), no other project so (D33);
3. **not ambient-only:** if recent activity (family S) is the best project's only support,
   no other project had activity in the session window;
4. **no decisive contradiction:** no other project has an origin item at 1.0 (saved
   inside its folder);
5. **about the file:** something besides the screen points to the best project: where the
   file was saved or came from, what earlier answers taught, or the focus picked in the
   tray. What was open or busy at the moment (families D and S) says what the user was
   doing, not what the file is for. Alone it gives a guess, never a decision (D64).

Otherwise the file goes to the inbox: **unsure** when the best score is at least
``unsure_min_score`` (0.25), else **unattributed**.

Leaning towards the inbox is on purpose: a wrong automatic answer costs more than one
more file to look at (spec §2, "honest uncertainty").
"""

from __future__ import annotations

from magnet.attribution import evidence, scoring
from magnet.attribution.types import (
    AttributionInputs,
    AttributionSettings,
    Candidate,
    Checks,
    Decision,
    Family,
    Outcome,
)
from magnet.attribution.windows import WindowResolver

RULE_VERSION = "decision-2"
VERSION = f"magnet-1:{evidence.VERSION}+{scoring.VERSION}+{RULE_VERSION}"
DECISIVE = 1.0
SCREEN = frozenset({Family.DIRECT, Family.SESSION})  # what the user was doing


def _supporting(c: Candidate, settings: AttributionSettings) -> set[Family]:
    return {f for f, e in c.strongest().items() if settings.weight(f) * e.strength > 0}


def _decisive(c: Candidate) -> bool:
    return any(e.family is Family.ORIGIN and e.strength >= DECISIVE for e in c.evidence)


def checks(candidates: tuple[Candidate, ...], settings: AttributionSettings) -> Checks:
    """The five checks for the best candidate (``candidates`` best first)."""
    if not candidates:
        return Checks(strength=False, margin=False, not_ambient_only=True, no_contradiction=True)
    best, others = candidates[0], candidates[1:]
    second = others[0].score if others else 0.0
    supporting = _supporting(best, settings)
    ambient_only = supporting == {Family.SESSION}
    others_active = any(
        e.family is Family.SESSION and e.strength > 0 for c in others for e in c.evidence
    )
    contradiction = any(_decisive(c) for c in others)
    return Checks(
        strength=best.score >= settings.auto_min_score,
        # A tiny tolerance: 0.8 - 0.6 is 0.20000000000000007 or 0.19999999999999996 in floats.
        margin=best.score - second >= settings.auto_min_margin - 1e-9
        or (_decisive(best) and not contradiction),
        not_ambient_only=not (ambient_only and others_active),
        no_contradiction=not contradiction,
        about_the_file=not supporting <= SCREEN,
    )


def outcome(
    candidates: tuple[Candidate, ...], settings: AttributionSettings
) -> tuple[Outcome, Checks]:
    found = checks(candidates, settings)
    if found.passed:
        return Outcome.AUTO, found
    best = candidates[0].score if candidates else 0.0
    return (Outcome.UNSURE if best >= settings.unsure_min_score else Outcome.UNATTRIBUTED), found


class MagnetEngine:
    """Evidence (M3.7) → scores (M3.8) → five checks (M3.9, D64)."""

    version = VERSION

    def __init__(self) -> None:
        self._resolvers: dict[tuple[object, ...], WindowResolver] = {}

    def _resolver(self, inputs: AttributionInputs) -> WindowResolver:
        # Built once per registry: replay calls this for many files with the same projects.
        key = tuple(inputs.projects)
        if key not in self._resolvers:
            self._resolvers.clear()
            self._resolvers[key] = WindowResolver(inputs.projects)
        return self._resolvers[key]

    def decide(self, inputs: AttributionInputs) -> Decision:
        found = evidence.gather(inputs, self._resolver(inputs))
        ranked = scoring.candidates(found, inputs.settings)
        result, passed = outcome(ranked, inputs.settings)
        return Decision(
            result,
            self.version,
            inputs.as_of,
            project_id=ranked[0].project_id if result is Outcome.AUTO else None,
            candidates=ranked,
            checks=passed,
            learned_as_of=inputs.learned_as_of,
        )
