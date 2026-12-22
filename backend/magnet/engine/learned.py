"""Reviews in the database → ``learning.ReviewFact`` (D35).

What each non-skipped review says the file is: "correct" keeps the decided project
(none, for a file that was left in the inbox), "incorrect" gives the project the user
chose (or none). Projects are read through ``merged()`` (D29). The file's features are
its name and the hosts of its origins, as recorded.

``forget`` deletes one learned association (spec §5.6: "visible and deletable"). There is
no table of associations (D35), so what is stored is the wish itself and its time.
"""

from __future__ import annotations

import json

from sqlalchemy import inspect, select
from sqlalchemy.orm import Session

from magnet.attribution import LearnedKind, Origin
from magnet.attribution.families import hosts, name_tokens
from magnet.attribution.learning import ReviewFact
from magnet.database.models import (
    AttributionRow,
    FileOriginRow,
    FileRow,
    ReviewRow,
    ReviewVerdict,
    SettingRow,
)
from magnet.database.repositories.attributions import current_project
from magnet.projects.merge import merged

FORGOTTEN_KEY = "learning.forgotten"


def forgotten(session: Session) -> dict[tuple[LearnedKind, str], int]:
    """Deleted associations: (kind, value) → when."""
    row = session.get(SettingRow, FORGOTTEN_KEY)
    if row is None:
        return {}
    return {(LearnedKind(kind), value): at for kind, value, at in json.loads(row.value_json)}


def forget(session: Session, kind: LearnedKind, value: str, now_ms: int) -> None:
    stored = forgotten(session) | {(kind, value): now_ms}
    data = [[k.value, v, at] for (k, v), at in sorted(stored.items())]
    session.merge(SettingRow(key=FORGOTTEN_KEY, value_json=json.dumps(data, ensure_ascii=False)))


def load_facts(session: Session) -> list[ReviewFact]:
    """Every non-skipped review, oldest first (``learn`` keeps the newest per file)."""
    if not inspect(session.connection()).has_table(ReviewRow.__tablename__):
        return []  # a database (or snapshot) from before M3.11
    gone = merged(session)
    rows = session.execute(
        select(
            ReviewRow.reviewed_at,
            ReviewRow.verdict,
            ReviewRow.correct_project_id,
            AttributionRow.project_id,
            FileRow.id,
            FileRow.original_name,
        )
        .join(AttributionRow, AttributionRow.id == ReviewRow.attribution_id)
        .join(FileRow, FileRow.id == AttributionRow.file_id)
        .where(ReviewRow.verdict != ReviewVerdict.SKIPPED)
        .order_by(ReviewRow.reviewed_at, ReviewRow.id)
    ).all()
    file_ids = {r[4] for r in rows}
    origins: dict[int, list[Origin]] = {}
    if file_ids:
        for o in session.scalars(select(FileOriginRow).where(FileOriginRow.file_id.in_(file_ids))):
            origins.setdefault(o.file_id, []).append(
                Origin(o.source, o.host_url, o.referrer_url, o.tab_url)
            )
    deleted = [(kind, value, at) for (kind, value), at in forgotten(session).items()]
    facts = []
    for reviewed_at, verdict, chosen, decided, file_id, name in rows:
        said = decided if verdict is ReviewVerdict.CORRECT else chosen
        facts.append(
            ReviewFact(
                file_id=file_id,
                reviewed_at=reviewed_at,
                project_id=current_project(said, gone),
                hosts=frozenset(hosts(tuple(origins.get(file_id, ())))),
                tokens=frozenset(name_tokens(name)),
                forgotten=frozenset(d for d in deleted if d[2] >= reviewed_at),
            )
        )
    return facts
