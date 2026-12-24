"""Hand-made "no project" answers that Magnet has a reason to doubt (GATE M3).

The first answers were given when few projects were registered, and one wrong "no project"
turns a right decision into a wrong one in every measurement. An answer is doubtful if
Magnet saw enough to name a project when the file arrived, or would decide for one with
everything it has learned since. That second look uses the future on purpose: it only
chooses what the user is asked again, it never counts as a decision (D5).

Which project Magnet means is not returned: the user should answer without being led.
An answer given a second time is confirmed and not doubted any more.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace

from sqlalchemy.orm import Session

from magnet.attribution import AttributionSettings, Outcome
from magnet.attribution.learning import learn
from magnet.engine.learned import load_facts
from magnet.evaluation.evaluate import ENGINES
from magnet.evaluation.labels import Label, with_answers
from magnet.evaluation.replay import cases


def doubtful(
    session: Session,
    labels: Mapping[str, Label],
    *,
    now_ms: int,
    idle_threshold_ms: int,
    settings: AttributionSettings,
) -> set[str]:
    """Public IDs of the files to ask about again. Files answered together stay together."""
    counts = with_answers(session, labels)  # an answer given in Magnet later replaces it
    asked = {
        f: x
        for f, x in labels.items()
        if x.project is None and not x.confirmed and counts.get(f) is x
    }
    engine = ENGINES[list(ENGINES)[-1]]()
    known_now = learn(load_facts(session), now_ms).associations
    found: set[str] = set()
    for case in cases(session, asked, idle_threshold_ms=idle_threshold_ms, settings=settings):
        inputs = case.inputs
        then = engine.decide(inputs).candidates
        now = engine.decide(
            replace(inputs, learned=known_now, learned_as_of=inputs.file.arrived_at)
        )
        if (then and then[0].score >= settings.unsure_min_score) or now.outcome is Outcome.AUTO:
            found.add(asked[case.file].group or case.file)
    return {f for f, x in asked.items() if (x.group or f) in found}
