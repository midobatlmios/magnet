"""The baseline engine (spec M2, roadmap M2.6): only the window in front at arrival.

A file goes to a project if that window's title contains the project's name, the name of
one of its folders, or another name given to it, as whole words. Deliberately simple: no
origin, no earlier activity, no rules per app. The M3 engine has to beat it, so do not
improve it; that would move the bar.
"""

from __future__ import annotations

import re
import unicodedata
from pathlib import PureWindowsPath

from magnet.attribution.types import (
    AttributionInputs,
    Candidate,
    Decision,
    Evidence,
    Family,
    Outcome,
    Project,
)
from magnet.core.observations import AliasKind, ContextEvent, WindowObservation

STRENGTH = 0.75  # the middle of the direct family in spec §5.6; every match is equal
_WINDOW_EVENTS = (ContextEvent.FOREGROUND, ContextEvent.TITLE_CHANGE, ContextEvent.POLL)
_NAME_ALIASES = (AliasKind.NAME, AliasKind.ABBREVIATION, AliasKind.TOKEN)


def _key(text: str) -> str:
    return unicodedata.normalize("NFC", text).casefold()


def _names(project: Project) -> list[str]:
    folders = [PureWindowsPath(p).name for p in project.paths]
    aliases = [a.value for a in project.aliases if a.kind in _NAME_ALIASES]
    return [n for n in (project.name, *folders, *aliases) if n]


def _matched_name(project: Project, title: str) -> str | None:
    for name in _names(project):
        if re.search(rf"(?<!\w){re.escape(_key(name))}(?!\w)", title):
            return name
    return None


def _in_front(inputs: AttributionInputs) -> WindowObservation | None:
    if not inputs.file.live:
        return None  # noticed later: nobody knows what was in front when it arrived
    arrived = inputs.file.arrived_at
    for w in reversed(inputs.windows):
        if w.event in _WINDOW_EVENTS and w.ts <= arrived:
            return w
    return None


class BaselineEngine:
    version = "baseline-1"

    def decide(self, inputs: AttributionInputs) -> Decision:
        window = _in_front(inputs)
        found: list[Candidate] = []
        if window is not None and window.window_title:
            title = _key(window.window_title)
            for project in inputs.projects:
                name = _matched_name(project, title)
                if name is None:
                    continue
                evidence = Evidence(
                    project.id,
                    Family.DIRECT,
                    STRENGTH,
                    f'the window in front had "{name}" in its title',
                    observed_at=window.ts,
                    window_title=window.window_title,
                )
                found.append(Candidate(project.id, STRENGTH, (evidence,)))
        if len(found) == 1:
            outcome = Outcome.AUTO
        else:
            outcome = Outcome.UNSURE if found else Outcome.UNATTRIBUTED
        return Decision(
            outcome,
            self.version,
            inputs.as_of,
            project_id=found[0].project_id if outcome is Outcome.AUTO else None,
            candidates=tuple(found),
        )
