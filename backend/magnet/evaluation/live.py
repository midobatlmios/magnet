"""How often Magnet is really right: its own decisions, judged by the user's answers
(spec §8.5, §11; architecture D47).

The accuracy page and ``scripts/evaluate.py --live`` show what ``measure`` returns, so
they cannot differ, and it counts exactly like a replay (``metrics.compute``). Only where
things come from is different:

- the decision is the one Magnet made and stored, not a new one;
- the right project is the newest answer about it (inbox, sample or the file's page).

A decision nobody checked counts in the rates, but never as right. A file the user left
out counts nowhere.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace

from sqlalchemy import select
from sqlalchemy.orm import Session, defer

from magnet.attribution import Candidate, Decision, Outcome
from magnet.database.models import (
    AttributionOutcome,
    AttributionRow,
    FileOriginRow,
    FileRow,
    ProjectRow,
    ReviewVia,
)
from magnet.engine.decisions import load
from magnet.evaluation.evaluate import active_days, breakdown, headline, judge
from magnet.evaluation.labels import answers, eligible, group, with_answers
from magnet.evaluation.metrics import Judged, Metrics, compute
from magnet.projects.merge import merged

SAMPLE = 10


@dataclass(frozen=True, slots=True)
class Live:
    metrics: Metrics
    judged: list[Judged]
    names: dict[int, str]  # of the projects
    paths: dict[str, str]  # of the files, by public id
    sampled: int  # checked automatic decisions that Magnet had picked at random
    unchecked: int  # automatic decisions outside project folders that nobody checked
    unchecked_inside: int  # the same inside project folders


def measure(session: Session, watched: Iterable[str]) -> Live:
    """``watched``: the watched folders (files lying directly in one are never a group)."""
    projects = list(session.scalars(select(ProjectRow)))
    ids = {p.public_id: p.id for p in projects}
    gone = merged(session)
    labels = with_answers(session, {})
    said = answers(session)
    groups = {i.public_id: g[0].public_id for g in group(eligible(session), watched) for i in g}
    origins = _origins(session, labels.keys())
    judged: list[Judged] = []
    arrivals: list[int] = []
    paths: dict[str, str] = {}
    rows = session.execute(
        select(AttributionRow, FileRow)
        .join(FileRow, FileRow.id == AttributionRow.file_id)
        .where(AttributionRow.superseded_by.is_(None))
        .order_by(FileRow.first_seen_at, FileRow.id)
        .options(defer(AttributionRow.candidates_json))  # needed for the checked ones only
    )
    for row, file in rows:
        public_id, label = file.public_id, labels.get(file.public_id)
        if (
            label is None
            and (public_id in said or not file.in_project_path)
            and (public_id not in groups)
        ):
            continue  # left out, or not a file to decide on (an unfinished download)
        judged.append(
            judge(
                public_id,
                _decision(row, gone, whole=label is not None),
                label,
                ids,
                group=groups.get(public_id, public_id),
                file_type=file.file_type,
                origins=origins.get(public_id, ()),
                in_project_path=file.in_project_path,
            )
        )
        paths[public_id] = file.current_path
        if not file.in_project_path:
            arrivals.append(file.first_seen_at)
    unchecked = [j for j in judged if j.auto and not j.labelled]
    return Live(
        metrics=compute(judged, active_days(session, arrivals)),
        judged=judged,
        names={p.id: p.name for p in projects},
        paths=paths,
        sampled=sum(
            j.auto and j.labelled and not j.in_project_path and said[j.file].via is ReviewVia.SAMPLE
            for j in judged
        ),
        unchecked=sum(not j.in_project_path for j in unchecked),
        unchecked_inside=sum(j.in_project_path for j in unchecked),
    )


def _origins(session: Session, files: Iterable[str]) -> dict[str, tuple[str, ...]]:
    rows = session.execute(
        select(FileRow.public_id, FileOriginRow.source)
        .join(FileOriginRow, FileOriginRow.file_id == FileRow.id)
        .where(FileRow.public_id.in_(list(files)))
        .order_by(FileOriginRow.source)
    )
    found: dict[str, tuple[str, ...]] = {}
    for file, source in rows:
        found[file] = (*found.get(file, ()), source.value)
    return found


def _decision(row: AttributionRow, gone: Mapping[int, int], *, whole: bool) -> Decision:
    """The stored decision, its projects as they count now (D29).

    Without its evidence if it is not needed, or not readable any more.
    """
    outcome = Outcome(row.outcome.value)
    project = None if row.project_id is None else gone.get(row.project_id, row.project_id)
    candidates: tuple[Candidate, ...] = ()
    if project is not None:
        candidates = (Candidate(project, row.score, ()),)
    if whole:
        try:
            stored = load(row).candidates
        except (ValueError, KeyError, TypeError):
            stored = ()  # its text was replaced by retention (D34)
        best: dict[int, Candidate] = {}
        for c in stored:  # best first, so the better one of two merged projects stays
            now = gone.get(c.project_id, c.project_id)
            evidence = tuple(replace(e, project_id=now) for e in c.evidence)
            best.setdefault(now, Candidate(now, c.score, evidence))
        candidates = tuple(best.values()) or candidates
    return Decision(outcome, row.engine_version, row.context_as_of, project, candidates)


def format_live(live: Live) -> str:
    """The accuracy page as text (it names your files: for your own screen)."""
    checked = sum(j.auto and j.labelled and not j.in_project_path for j in live.judged)
    lines = [
        f"What Magnet decided, judged by your answers: {len(live.judged)} files",
        f"Automatic decisions outside project folders: {checked} checked "
        f"({live.sampled} picked at random), {live.unchecked} not checked",
        "",
        *headline(live.metrics),
    ]
    return "\n".join([*lines, *breakdown(live.metrics, live.names, live.paths)])


# ------------------------------------------------------------------ a random sample


@dataclass(frozen=True, slots=True)
class Sample:
    left: tuple[int, ...]  # files (ids) still to check
    size: int  # all of them


def sample(session: Session, since: int, *, inside: bool = False, size: int = SAMPLE) -> Sample:
    """Automatic decisions picked at random among those nobody had checked at ``since``.

    The same ``since`` gives the same files again, so the page can be loaded again while
    the user works through them. Files inside project folders are easy and count apart
    (D1a): they are only picked when asked for.
    """
    rows = session.execute(
        select(FileRow.id, FileRow.public_id)
        .join(AttributionRow, AttributionRow.file_id == FileRow.id)
        .where(
            AttributionRow.superseded_by.is_(None),
            AttributionRow.outcome == AttributionOutcome.AUTO,
            AttributionRow.decided_at <= since,
            FileRow.in_project_path.is_(inside),
        )
    ).all()
    said = answers(session)
    open_then = [r for r in rows if r.public_id not in said or said[r.public_id].at >= since]
    picked = sorted(
        open_then, key=lambda r: hashlib.sha256(f"{since} {r.public_id}".encode()).digest()
    )[:size]
    return Sample(tuple(r.id for r in picked if r.public_id not in said), len(picked))
