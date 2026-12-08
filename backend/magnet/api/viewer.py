# ruff: noqa: E501  (CSS and HTML template text)
"""``magnet view``: a small read-only local viewer for the 7-day run (the full
interface with inbox, search and projects is M5).

Pages: Overview · Files (+ one file's history) · Activity (what was in front, per
day) · Gate (the M1 gate checks). Server-rendered HTML, no JavaScript.

Local only, and only for you:

- binds 127.0.0.1;
- every request must carry the per-run secret: the browser is opened at
  ``/?t=<secret>``, which sets an HttpOnly, SameSite=Strict cookie;
- the ``Host`` header must be 127.0.0.1/localhost on this port (stops DNS rebinding);
- strict Content-Security-Policy, no framing, no referrer;
- every value from the database is HTML-escaped (file names and window titles are
  untrusted text).

Read-only: queries use a ``mode=ro`` connection (``viewer_data``); nothing is written.
"""

from __future__ import annotations

import html
import secrets
import threading
from collections.abc import Callable, Iterable
from datetime import datetime, timedelta
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, quote, urlsplit

from magnet.api import viewer_data as data
from magnet.core.clock import Clock, SystemClock, ms_to_datetime
from magnet.core.config import Settings
from magnet.core.logging import get_logger

log = get_logger(__name__)

COOKIE = "magnet_view"
e = html.escape


# ------------------------------------------------------------------ formatting


def t_local(ms: int | None, fmt: str = "%Y-%m-%d %H:%M:%S") -> str:
    return "—" if ms is None else ms_to_datetime(ms).astimezone().strftime(fmt)


def dur(seconds: int) -> str:
    if seconds < 60:
        return f"{seconds} s"
    m = seconds // 60
    return f"{m} min" if m < 60 else f"{m // 60} h {m % 60:02d}"


def size(n: int | None) -> str:
    if n is None:
        return "—"
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024  # type: ignore[assignment]
    return ""  # pragma: no cover


CSS = """
:root{--bg:#f7f7f5;--card:#fff;--fg:#1d1d1f;--muted:#6b6b70;--line:#e4e4e0;--accent:#2f5bd3;
--ok:#1f7a3a;--warn:#a15c00;--err:#b42318;--chip:#eef1fb}
@media (prefers-color-scheme:dark){:root{--bg:#141416;--card:#1c1c1f;--fg:#ececef;--muted:#9a9aa2;
--line:#2c2c31;--accent:#7d9bff;--ok:#5cc47a;--warn:#e0a040;--err:#ff6b5e;--chip:#252a3a}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);
font:14px/1.45 "Segoe UI",system-ui,sans-serif}
header{display:flex;gap:20px;align-items:center;padding:12px 24px;border-bottom:1px solid var(--line);
background:var(--card);position:sticky;top:0}
header b{font-size:15px}nav a{color:var(--muted);text-decoration:none;margin-right:14px}
nav a.on{color:var(--fg);font-weight:600}main{max-width:1180px;margin:0 auto;padding:20px 16px}
h1{font-size:20px;margin:4px 0 14px}h2{font-size:15px;margin:22px 0 8px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:10px}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 14px}
.num{font-size:22px;font-weight:600}.lbl{color:var(--muted);font-size:12px}
table{width:100%;border-collapse:collapse;background:var(--card);border:1px solid var(--line);
border-radius:10px;overflow:hidden}th,td{text-align:left;padding:7px 10px;border-bottom:1px solid var(--line);
vertical-align:top}th{font-size:12px;color:var(--muted);font-weight:600}tr:last-child td{border-bottom:0}
td.r,th.r{text-align:right;white-space:nowrap}.muted{color:var(--muted)}.small{font-size:12px}
.ok{color:var(--ok)}.warn{color:var(--warn)}.error{color:var(--err)}a{color:var(--accent)}
.chip{display:inline-block;padding:1px 7px;border-radius:9px;background:var(--chip);font-size:12px}
.bar{height:8px;background:var(--accent);border-radius:4px;min-width:2px}
.wrap{word-break:break-all}pre{white-space:pre-wrap;word-break:break-all;margin:0;font-size:12px}
.filters a{margin-right:12px}
@media (max-width:700px){.hide-s{display:none}header{flex-wrap:wrap}}
"""


def page(title: str, active: str, body: str, *, refresh: int | None = None) -> str:
    nav = "".join(
        f'<a href="{href}" class="{"on" if key == active else ""}">{label}</a>'
        for key, href, label in (
            ("overview", "/", "Overview"),
            ("files", "/files", "Files"),
            ("activity", "/activity", "Activity"),
            ("gate", "/gate", "Gate"),
        )
    )
    meta = f'<meta http-equiv="refresh" content="{refresh}">' if refresh else ""
    return (
        f'<!doctype html><html lang="en"><head><meta charset="utf-8">'
        f'<meta name="viewport" content="width=device-width,initial-scale=1">{meta}'
        f"<title>Magnet · {e(title)}</title><style>{CSS}</style></head><body>"
        f"<header><b>Magnet</b><nav>{nav}</nav>"
        f'<span class="muted small">read-only view</span></header><main>{body}</main></body></html>'
    )


def cards(items: Iterable[tuple[str, Any]]) -> str:
    return (
        '<div class="grid">'
        + "".join(
            f'<div class="card"><div class="num">{e(str(v))}</div><div class="lbl">{e(k)}</div></div>'
            for k, v in items
        )
        + "</div>"
    )


# ------------------------------------------------------------------ pages


class Pages:
    def __init__(self, settings: Settings, clock: Clock) -> None:
        self.settings = settings
        self.clock = clock

    def _con(self) -> Any:
        return data.connect(self.settings)

    def overview(self, _q: dict[str, str]) -> str:
        from magnet.engine.gate import footprint, read_footprint
        from magnet.engine.status_report import build_report

        now = self.clock.now_ms()
        report = build_report(self.settings, self.clock)
        state_cls = "ok" if report.ok else "error"
        head = {
            "running": "Recording",
            "stopped": "Stopped",
            "not_responding": "Not responding",
            "never_run": "Never run",
        }[report.state]
        if report.pause.paused:
            head = "Paused"
        up = (
            f" · up {dur((now - report.started_at_ms) // 1000)}"
            if report.started_at_ms and report.state == "running"
            else ""
        )
        body = f'<h1><span class="{state_cls}">●</span> {head}{e(up)}</h1>'
        if not self.settings.db_path.exists():
            return page("Overview", "overview", body + "<p>No data yet.</p>", refresh=30)
        fp = footprint(read_footprint(self.settings.data_dir))
        day_start, _ = data.local_day_bounds(datetime.now().astimezone())
        with self._con() as con:
            c = data.overview_counts(con, now, day_start)
            recent = data.recent_files(con, limit=8)
            segs = data.activity(con, day_start, now + 1, now)
        cpu = fp["cpu_core_pct"]
        body += cards(
            [
                ("new files recorded", f"{c['files_new']:,}"),
                ("new today", f"{c['files_new_today']:,}"),
                ("existing files followed", f"{c['files_baseline']:,}"),
                ("file events today", f"{c['events_today']:,}"),
                ("downloads with origin", f"{c['downloads_with_origin']:,}"),
                ("screenshots with context", f"{c['screenshots_with_context']:,}"),
                ("CPU (avg, % of a core)", "—" if cpu is None else f"{cpu:.2f} %"),
                ("peak memory", f"{fp['peak_working_set_mb']:.0f} MB"),
            ]
        )
        body += "<h2>Health</h2><table><tr><th></th><th>part</th><th>detail</th></tr>"
        for chk in report.checks:
            body += (
                f'<tr><td class="{chk.level}">{chk.level}</td><td>{e(chk.name)}</td>'
                f'<td class="small">{e(chk.detail)}</td></tr>'
            )
        body += "</table>"
        body += '<h2>Latest new files <a class="small" href="/files">all</a></h2>'
        body += self._files_table(recent)
        body += '<h2>In front today <a class="small" href="/activity">timeline</a></h2>'
        body += self._app_bars(data.app_totals(segs)[:8])
        return page("Overview", "overview", body, refresh=30)

    def files(self, q: dict[str, str]) -> str:
        with_base = q.get("all") == "1"
        with self._con() as con:
            items = data.recent_files(con, include_baseline=with_base, limit=300)
        f = (
            '<p class="filters small">'
            f'<a href="/files" class="{"" if with_base else "muted"}">new files only</a>'
            f'<a href="/files?all=1" class="{"muted" if not with_base else ""}">'
            "include files that existed before Magnet</a></p>"
        )
        body = f"<h1>Files</h1>{f}{self._files_table(items)}"
        if not items:
            body += '<p class="muted">Nothing yet: new files appear here as they arrive.</p>'
        return page("Files", "files", body)

    def _files_table(self, items: list[data.FileItem]) -> str:
        if not items:
            return '<p class="muted small">None yet.</p>'
        rows = "".join(
            f"<tr><td class='small'>{t_local(i.first_seen_at, '%d %b %H:%M')}</td>"
            f"<td><a href='/file?id={quote(i.public_id)}'>{e(i.name)}</a>"
            f"{' <span class=chip>arrived while off</span>' if i.arrived_while_off else ''}"
            f"{' <span class=chip>existed before</span>' if i.baseline else ''}"
            f"{' <span class=chip>missing</span>' if i.status == 'missing' else ''}"
            f"<div class='small muted wrap'>{e(i.folder)}</div></td>"
            f"<td class='hide-s small'>{e(i.file_type or '')}</td>"
            f"<td class='r small hide-s'>{size(i.size)}</td>"
            f"<td class='small wrap'>{e(i.origin)}</td></tr>"
            for i in items
        )
        return (
            "<table><tr><th>arrived</th><th>file</th><th class='hide-s'>type</th>"
            f"<th class='r hide-s'>size</th><th>came from</th></tr>{rows}</table>"
        )

    def file(self, q: dict[str, str]) -> str:
        with self._con() as con:
            d = data.file_detail(con, q.get("id", ""))
        if d is None:
            return page("File", "files", "<h1>Not found</h1>")
        f = d["file"]
        body = f"<h1 class='wrap'>{e(f['original_name'])}</h1>"
        body += cards(
            [
                ("now at", "missing" if f["status"] == "missing" else "present"),
                ("arrived", t_local(f["first_seen_at"], "%d %b %H:%M:%S")),
                ("last seen", t_local(f["last_seen_at"], "%d %b %H:%M:%S")),
                ("size", size(f["size"])),
            ]
        )
        body += f"<p class='small muted wrap'>{e(f['current_path'])}</p>"
        if f["exif_capture_at"]:
            body += f"<p class='small'>Photo taken {t_local(f['exif_capture_at'])}</p>"
        body += "<h2>History</h2><table><tr><th>when</th><th>what</th><th>seen by</th><th>path</th></tr>"
        for ev in d["events"]:
            path = (
                f"{e(ev['old_path'])} → {e(ev['new_path'])}"
                if ev["old_path"]
                else e(ev["new_path"] or "")
            )
            body += (
                f"<tr><td class='small'>{t_local(ev['ts'])}</td><td>{e(ev['event_type'])}</td>"
                f"<td class='small'>{e(ev['source'])}</td><td class='small wrap'>{path}</td></tr>"
            )
        body += "</table>"
        if d["origins"]:
            body += "<h2>Where it came from</h2><table><tr><th>source</th><th>details</th></tr>"
            for o in d["origins"]:
                parts = [
                    f"{k.replace('_', ' ')}: {e(str(o[k]))}"
                    for k in ("host_url", "referrer_url", "tab_url", "zone_id")
                    if o[k] is not None
                ]
                if o["download_started_at"]:
                    parts.append(f"download started {t_local(o['download_started_at'])}")
                raw = f"<pre>{e(o['raw_json'])}</pre>" if o["raw_json"] else ""
                body += (
                    f"<tr><td>{e(o['source'])}</td>"
                    f"<td class='small wrap'>{'<br>'.join(parts)}{raw}</td></tr>"
                )
            body += "</table>"
        return page("File", "files", body)

    def activity(self, q: dict[str, str]) -> str:
        now = self.clock.now_ms()
        try:
            day = datetime.strptime(q.get("day", ""), "%Y-%m-%d").astimezone()
        except ValueError:
            day = datetime.now().astimezone()
        start, end = data.local_day_bounds(day)
        with self._con() as con:
            segs = data.activity(con, start, end, now)
        prev_d = (day - timedelta(days=1)).strftime("%Y-%m-%d")
        next_d = (day + timedelta(days=1)).strftime("%Y-%m-%d")
        body = (
            f"<h1>Activity · {day.strftime('%A %d %B %Y')}</h1>"
            f'<p class="filters small"><a href="/activity?day={prev_d}">← previous day</a>'
            f'<a href="/activity">today</a><a href="/activity?day={next_d}">next day →</a></p>'
        )
        body += "<h2>Time per app</h2>" + self._app_bars(data.app_totals(segs)[:12])
        body += (
            "<h2>Timeline</h2><table><tr><th>from</th><th class='r'>for</th>"
            "<th>app</th><th>window</th></tr>"
        )
        for s in reversed(segs):
            if s.kind == "window":
                title = (
                    "<span class='muted'>title cleared (older than retention)</span>"
                    if s.title_redacted
                    else e(s.title or "")
                )
                app = e(s.app or "unknown")
            elif s.kind == "excluded":
                app, title = "<span class='muted'>excluded app</span>", ""
            else:
                app, title = f"<span class='chip'>{e(s.kind)}</span>", ""
            body += (
                f"<tr><td class='small'>{t_local(s.start, '%H:%M:%S')}</td>"
                f"<td class='r small'>{dur(s.seconds)}</td><td>{app}</td>"
                f"<td class='small wrap'>{title}</td></tr>"
            )
        body += "</table>"
        if not segs:
            body += '<p class="muted">Nothing recorded this day.</p>'
        return page("Activity", "activity", body)

    def _app_bars(self, totals: list[tuple[str, int]]) -> str:
        if not totals:
            return '<p class="muted small">Nothing yet.</p>'
        top = max(s for _, s in totals) or 1
        rows = "".join(
            f"<tr><td style='width:28%'>{e(app)}</td>"
            f"<td><div class='bar' style='width:{max(1, round(100 * s / top))}%'></div></td>"
            f"<td class='r small'>{dur(s)}</td></tr>"
            for app, s in totals
        )
        return f"<table>{rows}</table>"

    def gate(self, q: dict[str, str]) -> str:
        from magnet.engine.gate import full_report

        scan = q.get("scan") == "1"
        r = full_report(self.settings, scan_disk=scan)
        fp, runs, dl = r["footprint"], r["runs"], r["downloads"]
        cpu = fp["cpu_core_pct"]

        def verdict(ok: bool | None) -> str:
            if ok is None:
                return "<span class='muted'>not measured yet</span>"
            return "<span class='ok'>pass</span>" if ok else "<span class='error'>fail</span>"

        missed = r["missed_vs_rescan"]
        rows = [
            (
                "CPU < 2 % of one core (D18)",
                "—"
                if cpu is None
                else f"{cpu:.2f} % over {fp['hours_measured']} h"
                f" ({round(100 * (fp['battery_share'] or 0))} % on battery)",
                verdict(None if cpu is None else cpu < 2),
            ),
            (
                "Memory < 150 MB",
                f"peak {fp['peak_working_set_mb']} MB",
                verdict(fp["peak_working_set_mb"] < 150),
            ),
            (
                "Excluded apps never stored",
                f"{r['exclusion_leaks']} leaks",
                verdict(r["exclusion_leaks"] == 0),
            ),
            (
                "Restarts recover cleanly",
                f"{runs['starts']} starts, {runs['clean_stops']} clean stops, "
                f"{runs['windows_shutdowns']} ended by Windows, {runs['crashes']} crashes, "
                f"{runs['failed_starts']} failed starts",
                "<span class='muted'>review</span>",
            ),
            (
                "No file missed vs a full rescan",
                "not scanned — <a href='/gate?scan=1'>scan now</a> (reads folder listings)"
                if missed is None
                else ", ".join(f"{v} {k}" for k, v in missed.items())
                + " <span class='muted small'>(a few = files arriving right now)</span>",
                "" if missed is None else verdict(sum(missed.values()) < 10),
            ),
        ]
        body = "<h1>Gate M1 — 7-day run</h1><table><tr><th>check</th><th>now</th><th></th></tr>"
        body += "".join(
            f"<tr><td>{a}</td><td class='small'>{b}</td><td>{c}</td></tr>" for a, b, c in rows
        )
        body += "</table><h2>Downloads (decides the Firefox history reader, M1.20b)</h2>"
        body += cards(
            [
                ("live downloads", dl.get("live_downloads", 0)),
                ("with HostUrl", dl.get("with_host_url", 0)),
                ("with ReferrerUrl", dl.get("with_referrer_url", 0)),
                ("with neither", dl.get("with_neither", 0)),
            ]
        )
        body += f"<p class='small muted'>{e(r['last_access'])}</p>"
        return page("Gate", "gate", body)


# ------------------------------------------------------------------ server


def make_handler(pages: Pages, secret: str, port_ref: list[int]) -> type[BaseHTTPRequestHandler]:
    routes: dict[str, Callable[[dict[str, str]], str]] = {
        "/": pages.overview,
        "/files": pages.files,
        "/file": pages.file,
        "/activity": pages.activity,
        "/gate": pages.gate,
    }

    class Handler(BaseHTTPRequestHandler):
        server_version = "Magnet"
        sys_version = ""

        def log_message(self, fmt: str, *args: Any) -> None:  # no URLs in logs (titles)
            pass

        def _send(self, status: int, body: str = "", headers: dict[str, str] | None = None) -> None:
            raw = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; style-src 'unsafe-inline'; form-action 'none'; "
                "frame-ancestors 'none'; base-uri 'none'",
            )
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store")
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            port = port_ref[0]
            if self.headers.get("Host", "") not in (f"127.0.0.1:{port}", f"localhost:{port}"):
                self._send(HTTPStatus.FORBIDDEN, "forbidden")
                return
            url = urlsplit(self.path)
            q = {k: v[0] for k, v in parse_qs(url.query).items()}
            cookie = SimpleCookie(self.headers.get("Cookie", ""))
            has_cookie = COOKIE in cookie and secrets.compare_digest(cookie[COOKIE].value, secret)
            if not has_cookie:
                if secrets.compare_digest(q.get("t", ""), secret):
                    self._send(
                        HTTPStatus.SEE_OTHER,
                        headers={
                            "Location": "/",
                            "Set-Cookie": f"{COOKIE}={secret}; HttpOnly; SameSite=Strict; Path=/",
                        },
                    )
                else:
                    self._send(
                        HTTPStatus.FORBIDDEN,
                        "Open Magnet's viewer with the link <code>magnet view</code> prints.",
                    )
                return
            handler = routes.get(url.path)
            if handler is None:
                self._send(HTTPStatus.NOT_FOUND, "not found")
                return
            try:
                self._send(HTTPStatus.OK, handler(q))
            except Exception:
                log.exception("viewer page failed")
                self._send(HTTPStatus.INTERNAL_SERVER_ERROR, "Something went wrong; see the log.")

    return Handler


class Viewer:
    def __init__(
        self, settings: Settings, *, port: int | None = None, clock: Clock | None = None
    ) -> None:
        self.secret = secrets.token_urlsafe(24)
        self._port_ref = [0]
        pages = Pages(settings, clock or SystemClock())
        handler = make_handler(pages, self.secret, self._port_ref)
        want = settings.web_port if port is None else port
        try:
            self.server = ThreadingHTTPServer(("127.0.0.1", want), handler)
        except OSError:  # port taken (e.g. a future M5 server): any free port
            self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.server.daemon_threads = True
        self._port_ref[0] = self.port

    @property
    def port(self) -> int:
        return int(self.server.server_address[1])

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/?t={self.secret}"

    def serve_in_thread(self) -> threading.Thread:
        t = threading.Thread(target=self.server.serve_forever, name="magnet-viewer", daemon=True)
        t.start()
        return t

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
