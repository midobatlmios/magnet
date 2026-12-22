"""Measure an engine on the recorded files (spec §11.3, roadmap M2.4).

Rates (how much is automatic, how much lands in the inbox) use every eligible file;
precision and recall use the labelled ones.

A saved run is kept in git, so like the labels it holds no file name, path, title,
project name or reason text: only public IDs, outcomes, scores and settings.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from magnet.attribution import (
    AttributionEngine,
    AttributionInputs,
    AttributionSettings,
    Decision,
    Outcome,
)
from magnet.attribution.baseline import BaselineEngine
from magnet.attribution.decision import MagnetEngine
from magnet.core.clock import ms_to_datetime
from magnet.core.observations import ContextEvent
from magnet.database.models import ContextLogRow, FileRow, ProjectRow
from magnet.evaluation.labels import Label, eligible, group
from magnet.evaluation.metrics import (
    TARGET_INBOX_PER_DAY,
    TARGET_INBOX_RECALL,
    TARGET_LOWER_BOUND,
    TARGET_PRECISION,
    TARGET_REVIEWED,
    Judged,
    Metrics,
    Ratio,
    compute,
    shown,
)
from magnet.evaluation.replay import ReplayError, Result, cases, replay
from magnet.projects.merge import merged

_ACTIVE = (ContextEvent.FOREGROUND, ContextEvent.TITLE_CHANGE)


class InboxEngine:
    """Never decides anything: the floor every real engine has to beat."""

    version = "inbox-1"

    def decide(self, inputs: AttributionInputs) -> Decision:
        return Decision(Outcome.UNATTRIBUTED, self.version, inputs.as_of)


# The last one is what scripts/evaluate.py uses when none is named.
ENGINES: Mapping[str, type[AttributionEngine]] = {
    "inbox": InboxEngine,
    "baseline": BaselineEngine,
    "magnet": MagnetEngine,
}


@dataclass(frozen=True, slots=True)
class Run:
    engine_version: str
    settings: AttributionSettings
    context_delay_ms: int
    metrics: Metrics
    results: list[Result]
    judged: list[Judged]
    redacted_files: int
    projects: dict[int, ProjectRow]


def evaluate(
    session: Session,
    engine: AttributionEngine,
    labels: Mapping[str, Label],
    *,
    idle_threshold_ms: int,
    skip_folders: Iterable[str] = (),
    watched: Iterable[str] = (),
    settings: AttributionSettings | None = None,
    context_delay_ms: int = 0,
) -> Run:
    settings = settings or AttributionSettings()
    projects = {p.id: p for p in session.scalars(select(ProjectRow))}
    gone = merged(session)  # a label keeps the project it was given
    ids = {p.public_id: gone.get(p.id, p.id) for p in projects.values()}
    unknown = {x.project for x in labels.values() if x.project is not None} - ids.keys()
    if unknown:
        raise ReplayError(
            f"{len(unknown)} labelled project(s) are not in this database "
            "(with a snapshot: make a new one, it includes your current projects)"
        )

    items = eligible(session, skip_folders)
    groups = {i.public_id: g[0].public_id for g in group(items, watched) for i in g}
    # Labelled files count even if they stopped being eligible (e.g. a folder skipped later).
    files = list(groups) + sorted(labels.keys() - groups.keys())
    results = list(
        replay(
            engine,
            cases(
                session,
                files,
                idle_threshold_ms=idle_threshold_ms,
                settings=settings,
                context_delay_ms=context_delay_ms,
            ),
        )
    )
    inside = set(session.scalars(select(FileRow.public_id).where(FileRow.in_project_path)))
    judged = [
        judge(
            r.case.file,
            r.decision,
            labels.get(r.case.file),
            ids,
            group=groups.get(r.case.file, r.case.file),
            file_type=r.case.inputs.file.file_type,
            origins=tuple(o.source.value for o in r.case.inputs.file.origins),
            in_project_path=r.case.file in inside,
        )
        for r in results
    ]
    arrivals = [
        r.case.inputs.file.arrived_at
        for r, j in zip(results, judged, strict=True)
        if not j.in_project_path
    ]
    return Run(
        engine_version=engine.version,
        settings=settings,
        context_delay_ms=context_delay_ms,
        metrics=compute(judged, active_days(session, arrivals)),
        results=results,
        judged=judged,
        redacted_files=sum(r.case.redacted_titles > 0 for r in results),
        projects=projects,
    )


def labels_for(session: Session, labels: Mapping[str, Label], created_at: int) -> dict[str, Label]:
    """The labels a snapshot made at ``created_at`` can be judged by.

    Files that arrived after it are left out. A file labelled before the snapshot must be
    in it; if not, it stays in and the replay stops with an error.
    """
    present = set(session.scalars(select(FileRow.public_id)))
    return {f: x for f, x in labels.items() if f in present or x.labelled_at < created_at}


def judge(
    file: str,
    decision: Decision,
    label: Label | None,
    project_ids: Mapping[str, int],
    *,
    group: str,
    file_type: str | None,
    origins: tuple[str, ...],
    in_project_path: bool,
) -> Judged:
    return Judged(
        file=file,
        decision=decision,
        # The label knows best: files shown together may have been answered one by one.
        group=group if label is None else label.group or file,
        labelled=label is not None,
        project_id=None if label is None or label.project is None else project_ids[label.project],
        file_type=file_type,
        origins=origins,
        in_project_path=in_project_path,
    )


def active_days(session: Session, arrivals: Sequence[int]) -> int:
    """Days with window activity from the first to the last arrival, both included."""
    if not arrivals:
        return 0
    day = func.date(ContextLogRow.ts / 1000.0, "unixepoch", "localtime")
    first, last = (
        ms_to_datetime(t).astimezone().date().isoformat() for t in (min(arrivals), max(arrivals))
    )
    days = select(func.count(func.distinct(day))).where(
        ContextLogRow.event.in_(_ACTIVE), day >= first, day <= last
    )
    return session.scalar(days) or 0


# ------------------------------------------------------------------ saved runs


def _digest(data: object) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()[:16]


def run_to_json(
    run: Run, labels: Mapping[str, Label], now_ms: int, snapshot: str | None = None
) -> dict[str, Any]:
    public = {i: p.public_id for i, p in run.projects.items()}
    metrics = run.metrics.to_json()
    metrics["by"]["project"] = {
        public[int(k)]: v for k, v in metrics["by"].get("project", {}).items()
    }
    registry = [asdict(p) for p in run.results[0].case.inputs.projects] if run.results else []
    return {
        "version": 1,
        "created_at": now_ms,
        "engine": run.engine_version,
        "snapshot": snapshot,  # None = the live database
        "settings": asdict(run.settings),
        "context_delay_ms": run.context_delay_ms,
        # Two runs are comparable only if these three are equal.
        "labels_digest": _digest({k: asdict(v) for k, v in labels.items()}),
        "projects_digest": _digest(registry),
        "files_digest": _digest(sorted(j.file for j in run.judged)),
        "redacted_files": run.redacted_files,
        "metrics": metrics,
        "decisions": {
            j.file: {
                "outcome": j.decision.outcome.value,
                "project": public.get(j.decision.project_id or 0),
                "score": round(j.decision.score, 4),
                "margin": round(j.decision.margin, 4),
                "correct": j.correct if j.labelled and j.auto else None,
            }
            for j in sorted(run.judged, key=lambda j: j.file)
        },
    }


def save_run(folder: Path, data: Mapping[str, Any]) -> Path:
    stamp = ms_to_datetime(data["created_at"]).strftime("%Y%m%d-%H%M%S")
    name = re.sub(r"[^\w.-]+", "_", str(data["engine"]))
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{stamp}_{name}.json"
    with path.open("x", encoding="utf-8", newline="\n") as fh:  # never replace a saved run
        fh.write(json.dumps(data, indent=1) + "\n")
    return path


# ------------------------------------------------------------------ report (for the screen)


def _ratio(r: Ratio) -> str:
    s = shown(r)
    if s is None:
        return "no data"
    text = f"{s.value:>6}  ({s.counted}, 95% range {s.range})"
    return text if r.files == r.total else f"{text} [{r.files} files]"


def format_report(run: Run) -> str:
    labelled = [j for j in run.judged if j.labelled]
    lines = [
        f"Engine {run.engine_version}: {len(run.judged)} files, {len(labelled)} labelled "
        f"({len({j.group for j in labelled})} separate answers)",
        "",
        *headline(run.metrics),
    ]
    if run.redacted_files:
        lines.append(
            f"WARNING: window titles of {run.redacted_files} files were cleared by retention; "
            "the engine saw less than it would have live."
        )
    names = {i: p.name for i, p in run.projects.items()}
    paths = {r.case.file: r.case.inputs.file.path for r in run.results}
    return "\n".join([*lines, *breakdown(run.metrics, names, paths)])


def headline(m: Metrics) -> list[str]:
    per_day = "no data" if m.inbox_per_day is None else f"{m.inbox_per_day:.1f} files"
    lines = [
        f"Automatic precision  {_ratio(m.precision)}",
        f"Automatic rate       {_ratio(m.auto_rate)}",
        f"Inbox rate           {_ratio(m.inbox_rate)}",
        f"Inbox recall (top 3) {_ratio(m.inbox_recall)}   target {TARGET_INBOX_RECALL:.0%}",
        f"Inbox per active day {per_day} over {m.active_days} days   "
        f"target {TARGET_INBOX_PER_DAY} or fewer",
        "",
        f"Precision target ({TARGET_PRECISION:.0%}, at least {TARGET_LOWER_BOUND:.0%} for sure, "
        f"{TARGET_REVIEWED} checked): " + ("REACHED" if m.precision_proven else "not proven"),
    ]
    if m.in_project_precision.total:
        lines.append(
            f"Inside project folders (not counted above): {_ratio(m.in_project_precision)}"
        )
    return lines


def breakdown(m: Metrics, names: Mapping[int, str], paths: Mapping[str, str]) -> list[str]:
    """Where the precision comes from, and every wrong automatic decision."""
    lines: list[str] = []
    if m.precision.total:
        lines += ["", "Precision by score"]
        lines += [f"  {k}  {_ratio(r)}" for k, r in m.calibration.items() if r.total]
        for dim, keys in m.by.items():
            lines += ["", f"Precision by {dim.replace('_', ' ')}"]
            for key, r in sorted(keys.items(), key=lambda kv: -kv[1].total):
                name = names[int(key)] if dim == "project" else key
                lines.append(f"  {name:20} {_ratio(r)}")
    if m.wrong:
        lines += ["", f"Wrong automatic decisions ({len(m.wrong)} files)"]
        for j in m.wrong:
            lines += _explain(j, paths[j.file], names)
    return lines


def _explain(j: Judged, path: str, names: Mapping[int, str]) -> list[str]:
    truth = "no project" if j.project_id is None else names[j.project_id]
    lines = ["", f"  {path}", f"    should be: {truth}"]
    for c in j.decision.candidates:
        lines.append(f"    {names[c.project_id]} ({c.score:.2f})")
        for family, e in c.strongest().items():
            title = f" [{e.window_title}]" if e.window_title else ""
            lines.append(f"      {family.value} {e.strength:.2f}: {e.reason}{title}")
    return lines
