"""Search (spec §8.3): what was typed, how it was read, and what fits.

The search is only the text (and whether missing files are wanted), so an address can be
kept or gone back to. The lists beside it add words to the text; each part that was read
can be taken away again.
"""

from __future__ import annotations

from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from magnet.api.web import Web
from magnet.core.clock import ms_to_datetime
from magnet.database.models import AttributionOutcome
from magnet.engine.inbox import projects
from magnet.search.cli import STATUSES
from magnet.search.meaning import chips, with_part
from magnet.search.query import known_apps, search
from magnet.text.store import FILE_NAME

LIMIT = 50
MOST = 1000
TYPES = (
    "screenshots", "pdfs", "images", "documents", "spreadsheets", "presentations", "archives",
    "video files", "audio files", "code", "design files", "font files",
)  # fmt: skip
DATES = ("today", "yesterday", "this week", "last week", "this month", "last month")
OUTCOMES = {
    AttributionOutcome.AUTO: "placed automatically",
    AttributionOutcome.UNSURE: "with a guess",
    AttributionOutcome.UNATTRIBUTED: "without a guess",
}


def address(q: str, status: str = "", outcome: str = "", limit: int = LIMIT) -> str:
    parts = {"q": q, "status": status, "outcome": outcome}
    asked = {k: v for k, v in parts.items() if v}
    if limit != LIMIT:
        asked["limit"] = str(limit)
    return f"/search?{urlencode(asked)}" if asked else "/search"


def router(web: Web) -> APIRouter:
    r = APIRouter()
    services = web.services

    @r.get("/search")
    def page(request: Request) -> Response:
        asked = request.query_params
        q = " ".join(asked.get("q", "")[:500].split())
        status = asked.get("status", "") if asked.get("status") in STATUSES else ""
        outcome = asked.get("outcome", "") if asked.get("outcome") in set(OUTCOMES) else ""
        added = [
            f'project:"{name}"' if (name := asked.get("project", "").replace('"', "")) else "",
            asked.get("type", ""),
            asked.get("date", ""),
            f"in {app}" if (app := asked.get("app", "")) else "",
        ]
        if any(added):
            for part in added:
                q = with_part(q, part)
            return RedirectResponse(address(q, status, outcome), 303)
        limit = asked.get("limit", "")
        return show(request, q, status, outcome, int(limit) if limit.isdecimal() else LIMIT)

    def show(request: Request, q: str, status: str, outcome: str, limit: int) -> HTMLResponse:
        limit = min(MOST, max(1, limit))
        today = ms_to_datetime(services.clock.now_ms()).astimezone().date()
        with services.read() as session:
            result = search(
                session,
                q,
                today,
                statuses=[STATUSES[status]] if status else (),
                outcomes=[AttributionOutcome(outcome)] if outcome else (),
                limit=limit,
                text_db=services.settings.data_dir / FILE_NAME,
            )
            names = [p.name for p in projects(session)]
            apps = sorted(known_apps(session))
        shown = [
            (c.typed, c.kind, c.value, address(c.without, status, outcome)) for c in chips(result)
        ]
        if status:
            shown.append((status, "state", status, address(q, outcome=outcome)))
        if outcome:
            said = OUTCOMES[AttributionOutcome(outcome)]
            shown.append((outcome, "decision", said, address(q, status)))
        more = address(q, status, outcome, min(MOST, limit * 4))
        return web.page(
            request,
            "search.html",
            q=q,
            status=status,
            outcome=outcome,
            result=result,
            chips=shown,
            more=more if result.total > len(result.files) and limit < MOST else None,
            lists=(
                ("project", "Project", [(n, n) for n in names]),
                ("type", "Type", [(t, t) for t in TYPES]),
                ("date", "Arrived", [(d, d) for d in DATES]),
                ("app", "App in front", [(a, a) for a in apps]),
            ),
            states=tuple(STATUSES),
            outcomes=OUTCOMES,
        )

    return r
