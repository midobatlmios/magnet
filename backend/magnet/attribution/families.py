"""The five evidence families (spec §5.6; architecture D32). Pure.

Each function looks at one kind of fact in ``AttributionInputs`` and returns
``Evidence`` items, one or more per project. Nothing here adds families together or
decides: scoring (M3.8) takes the strongest item per family, the decision rule (M3.9)
judges. All strengths are starting values, tuned in replay (M3.14).

- **O, origin and location:** saved inside a project folder (1.0, decisive); a download,
  referrer or page address on a project's repository (0.85) or domain (0.80).
- **D, direct context:** the window in front when the file arrived, as the window rules
  of ``windows.py`` resolve it; a window in front only near the arrival (within
  ``direct_window_ms``) counts ``NEAR_FACTOR`` of that. A screenshot's own window counts in full.
- **S, recent session:** in the ``session_window_ms`` before the arrival, the time each
  project's windows were in front, and the changes to files in its folders, both
  weighed down with a half-life of ``session_half_life_ms``. At most 0.6.
- **L, learned associations:** a domain, a word in the file name or a phrase in the
  window title linked to a project by earlier reviews; 0.3 rising to 0.8 with reviews.
- **F, focus:** the project picked in the tray, 0.5.

A file that a rescan or the startup catch-up found (``live`` is False) has no D, S or F:
its arrival time is only when Magnet noticed it, so what happened then says nothing.
Windows Recent items are not used: nothing records them per file yet.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import PureWindowsPath
from urllib.parse import urlsplit

from magnet.attribution.types import (
    AttributionInputs,
    Evidence,
    Family,
    LearnedAssociation,
    LearnedKind,
    Origin,
    Project,
)
from magnet.attribution.windows import WindowMatch, WindowResolver, WindowRule
from magnet.core.observations import AliasKind, ContextEvent, WindowObservation

VERSION = "families-2"

INSIDE_PROJECT = 1.0
URL_REPOSITORY = 0.85
URL_DOMAIN = 0.80
NEAR_FACTOR = 0.75  # a window in front near the arrival, but not at it
SESSION_MAX = 0.40  # M3.14: recent activity alone never decides (was 0.60)
FILES_FOR_MAX = 4.0  # recent file changes (after decay) that give SESSION_MAX
LEARNED_MIN = 0.30
LEARNED_MAX = 0.80
FOCUS = 0.50

_MIN_TOKEN = 3
_WINDOW_EVENTS = frozenset({ContextEvent.FOREGROUND, ContextEvent.TITLE_CHANGE, ContextEvent.POLL})
_BLOCKS = {
    ContextEvent.IDLE_START: "idle",
    ContextEvent.LOCK: "lock",
    ContextEvent.SUSPEND: "sleep",
    ContextEvent.PAUSED: "pause",
    ContextEvent.ENGINE_STOP: "stop",
}
_LIFTS = {
    ContextEvent.IDLE_END: "idle",
    ContextEvent.UNLOCK: "lock",
    ContextEvent.RESUME: "sleep",
    ContextEvent.UNPAUSED: "pause",
}
# Window changes during these are not recorded, so the window before is not known after.
_FORGET = frozenset({ContextEvent.SUSPEND, ContextEvent.PAUSED, ContextEvent.ENGINE_STOP})
# Hosts that serve a repository's files under the same owner/repo path.
_SAME_SITE = {"github.com": ("githubusercontent.com",)}
_URL_FIELDS = (
    ("host_url", "download address"),
    ("referrer_url", "referring page"),
    ("tab_url", "page open in the browser"),
)
_RULE_TEXT = {
    WindowRule.IDE_WORKSPACE: "had it open",
    WindowRule.PATH: "showed a path inside its folder",
    WindowRule.EXPLORER_FOLDER: "showed its folder",
    WindowRule.BROWSER_REPOSITORY: "showed its repository",
    WindowRule.BROWSER_NAME: "showed its name",
    WindowRule.DOCUMENT_NAME: "showed its name",
}


def _key(text: str) -> str:
    return unicodedata.normalize("NFC", text).casefold().strip()


def _path_key(path: str) -> str:
    return _key(path).replace("/", "\\").rstrip("\\ .")


def _app(window: WindowObservation) -> str:
    name = window.process_name or "an unknown app"
    return name[:-4] if name.casefold().endswith(".exe") else name


# ------------------------------------------------------------------ folders


def inside(path: str, projects: tuple[Project, ...]) -> tuple[tuple[int, str], ...]:
    """Projects whose folder holds ``path``: (project id, folder), most specific folder only."""
    k = _path_key(path)
    hits = [
        (len(fk), p.id, folder)
        for p in projects
        for folder in p.paths
        if (fk := _path_key(folder)) and k.startswith(fk + "\\")
    ]
    if not hits:
        return ()
    n = max(h[0] for h in hits)
    return tuple(sorted({(pid, folder) for length, pid, folder in hits if length == n}))


# ------------------------------------------------------------------ addresses


@dataclass(frozen=True, slots=True)
class _Address:
    host: str
    parts: tuple[str, ...]  # path parts, case-folded


def _address(url: str | None) -> _Address | None:
    if not url:
        return None
    text = url.strip()
    if "//" not in text:
        text = "https://" + text
    try:
        split = urlsplit(text)
        host = split.hostname
    except ValueError:
        return None
    if not host:
        return None
    host = host.casefold().removeprefix("www.")
    return _Address(host, tuple(p for p in _key(split.path).split("/") if p))


def hosts(origins: tuple[Origin, ...]) -> set[str]:
    """Hosts of every address in the origins (download, referrer, page), without www."""
    return {address.host for _label, address in _urls(origins)}


def _same_host(host: str, site: str) -> bool:
    return host == site or host.endswith("." + site)


def _on_repository(url: _Address, repo: _Address) -> bool:
    if len(repo.parts) < 2:
        return False
    sites = (repo.host, *_SAME_SITE.get(repo.host, ()))
    if not any(_same_host(url.host, s) for s in sites):
        return False
    owner, name = repo.parts[0], repo.parts[1].removesuffix(".git")
    if len(url.parts) < 2:
        return False
    return url.parts[0] == owner and url.parts[1].removesuffix(".git") == name


def _urls(origins: tuple[Origin, ...]) -> Iterator[tuple[str, _Address]]:
    for o in origins:
        for attr, label in _URL_FIELDS:
            address = _address(getattr(o, attr))
            if address is not None:
                yield label, address


# ------------------------------------------------------------------ window timeline


@dataclass(frozen=True, slots=True)
class Span:
    """A window in front, nothing blocking, from ``start`` to ``end``."""

    start: int
    end: int
    window: WindowObservation


def timeline(windows: tuple[WindowObservation, ...], end: int) -> tuple[Span, ...]:
    """What was in front, and when, up to ``end``.

    Idle, lock, sleep, pause and engine stop interrupt it. After idle or lock the window
    in front before counts again (the user comes back to it). After a pause, sleep or an
    engine start nothing is known to be in front until the next window record: window
    changes in between were not recorded (D32).
    """
    spans: list[Span] = []
    window: WindowObservation | None = None
    blocks: set[str] = set()
    start = 0
    for r in windows:
        if r.ts > end:
            break
        if window is not None and not blocks and r.ts > start:
            spans.append(Span(start, r.ts, window))
        start = r.ts
        if r.event in _WINDOW_EVENTS:
            window = r
        elif r.event is ContextEvent.ENGINE_START:
            window, blocks = None, set()
        elif r.event in _BLOCKS:
            blocks.add(_BLOCKS[r.event])
            if r.event in _FORGET:
                window = None
        elif r.event in _LIFTS:
            blocks.discard(_LIFTS[r.event])
    if window is not None and not blocks and end > start:
        spans.append(Span(start, end, window))
    return tuple(spans)


def in_front_at(spans: tuple[Span, ...], t: int) -> Span | None:
    """The span holding moment ``t`` (a span that ends at ``t`` holds it if none starts there)."""
    found = None
    for s in spans:
        if s.start <= t < s.end:
            return s
        if s.end == t:
            found = s
    return found


# ------------------------------------------------------------------ O


def origin_evidence(inputs: AttributionInputs) -> list[Evidence]:
    out = [
        Evidence(pid, Family.ORIGIN, INSIDE_PROJECT, f"saved inside its folder {folder}")
        for pid, folder in inside(inputs.file.path, inputs.projects)
    ]
    urls = list(_urls(inputs.file.origins))
    if not urls:
        return out
    for p in inputs.projects:
        seen: set[str] = set()
        for alias in p.aliases:
            if alias.kind not in (AliasKind.REMOTE_URL, AliasKind.DOMAIN):
                continue
            target = _address(alias.value)
            if target is None:
                continue
            for label, url in urls:
                if alias.kind is AliasKind.REMOTE_URL:
                    hit = _on_repository(url, target)
                    strength, what = URL_REPOSITORY, "repository"
                    shown = "/".join((target.host, *target.parts[:2]))
                else:
                    hit = _same_host(url.host, target.host)
                    strength, what = URL_DOMAIN, "domain"
                    shown = target.host
                reason = f"{label} is on its {what} {shown}"
                if hit and reason not in seen:
                    seen.add(reason)
                    out.append(Evidence(p.id, Family.ORIGIN, strength, reason))
    return out


# ------------------------------------------------------------------ D


def _direct(match: WindowMatch, window: WindowObservation, factor: float, how: str) -> Evidence:
    reason = f"{_app(window)} {_RULE_TEXT[match.rule]} {how} ({match.matched})"
    return Evidence(
        match.project_id,
        Family.DIRECT,
        round(match.strength * factor, 6),
        reason,
        observed_at=window.ts,
        window_title=window.window_title,
    )


def direct_evidence(
    inputs: AttributionInputs, resolver: WindowResolver, spans: tuple[Span, ...]
) -> list[Evidence]:
    out: list[Evidence] = []
    for o in inputs.file.origins:
        if o.window is not None:
            for m in resolver.resolve(o.window):
                out.append(_direct(m, o.window, 1.0, "when the screenshot was taken"))
    if not inputs.file.live:
        return out
    t, w = inputs.file.arrived_at, inputs.settings.direct_window_ms
    at = in_front_at(spans, t)
    # The same window polled again is one fact, not several.
    seen: set[tuple[str | None, str | None]] = set()
    if at is not None:
        seen.add((at.window.process_name, at.window.window_title))
        out += [_direct(m, at.window, 1.0, "when it arrived") for m in resolver.resolve(at.window)]
    for s in spans:
        if s.end < t - w or s.start > min(t + w, inputs.as_of):
            continue
        same = (s.window.process_name, s.window.window_title)
        if same in seen:
            continue
        seen.add(same)
        how = "just before it arrived" if s.start < t else "just after it arrived"
        out += [_direct(m, s.window, NEAR_FACTOR, how) for m in resolver.resolve(s.window)]
    return out


# ------------------------------------------------------------------ S


def _decayed(a: int, b: int, t: int, half_life: int) -> float:
    """Integral of 0.5 ** ((t - x) / half_life) for x from a to b (a <= b <= t)."""
    k = math.log(2) / half_life
    return (math.exp(-k * (t - b)) - math.exp(-k * (t - a))) / k


def session_evidence(
    inputs: AttributionInputs, resolver: WindowResolver, spans: tuple[Span, ...]
) -> list[Evidence]:
    if not inputs.file.live:
        return []
    t = inputs.file.arrived_at
    length = inputs.settings.session_window_ms
    half = inputs.settings.session_half_life_ms
    since = t - length
    full = _decayed(since, t, t, half)
    out: list[Evidence] = []
    if full > 0:
        weight: dict[int, float] = {}
        minutes: dict[int, float] = {}
        apps: dict[int, dict[str, int]] = {}
        latest: dict[int, int] = {}
        for s in spans:
            a, b = max(s.start, since), min(s.end, t)
            if a >= b:
                continue
            for m in resolver.resolve(s.window):
                pid = m.project_id
                weight[pid] = weight.get(pid, 0.0) + _decayed(a, b, t, half) * m.strength
                minutes[pid] = minutes.get(pid, 0.0) + (b - a) / 60_000
                per_app = apps.setdefault(pid, {})
                per_app[_app(s.window)] = per_app.get(_app(s.window), 0) + (b - a)
                latest[pid] = s.window.ts
        for pid in sorted(weight):
            app = max(sorted(apps[pid]), key=lambda n: apps[pid][n])
            reason = (
                f"in front for {_minutes(minutes[pid])} of the last "
                f"{_minutes(length / 60_000)}, mostly {app}"
            )
            strength = min(SESSION_MAX, SESSION_MAX * weight[pid] / full)
            out.append(Evidence(pid, Family.SESSION, round(strength, 6), reason, latest[pid]))
    count: dict[int, int] = {}
    decayed: dict[int, float] = {}
    last: dict[int, int] = {}
    for f in inputs.file_activity:
        if not since <= f.ts <= t:
            continue
        for pid, _folder in inside(f.path, inputs.projects):
            count[pid] = count.get(pid, 0) + 1
            decayed[pid] = decayed.get(pid, 0.0) + 0.5 ** ((t - f.ts) / half)
            last[pid] = f.ts
    for pid in sorted(count):
        strength = SESSION_MAX * min(1.0, decayed[pid] / FILES_FOR_MAX)
        n = count[pid]
        reason = (
            f"{n} file change{'s' if n > 1 else ''} in its folder in the last "
            f"{_minutes(length / 60_000)}"
        )
        out.append(Evidence(pid, Family.SESSION, round(strength, 6), reason, last[pid]))
    return out


def _minutes(m: float) -> str:
    if m < 1:
        return "less than a minute"
    n = round(m)
    return f"{n} minute{'s' if n != 1 else ''}"


# ------------------------------------------------------------------ L


def learned_strength(agree: int, disagree: int) -> float:
    """0 unless reviews agree more than they disagree; then 0.3, rising towards 0.8."""
    lead = agree - disagree
    if lead <= 0:
        return 0.0
    return LEARNED_MIN + (LEARNED_MAX - LEARNED_MIN) * (1 - 0.5 ** (lead - 1))


def name_tokens(path: str) -> set[str]:
    """Words of the file name (without extension), at least 3 characters, case-folded."""
    stem = PureWindowsPath(path).stem
    return {w for w in re.findall(r"[^\W_]+", _key(stem)) if len(w) >= _MIN_TOKEN}


def _phrase(value: str, text: str) -> bool:
    return re.search(rf"(?<![\w-]){re.escape(_key(value))}(?![\w-])", _key(text)) is not None


def _learned_hit(
    a: LearnedAssociation,
    inputs: AttributionInputs,
    tokens: set[str],
    front: WindowObservation | None,
) -> tuple[str, WindowObservation | None] | None:
    value = a.value.strip()
    if len(value) < _MIN_TOKEN:
        return None
    if a.kind is LearnedKind.DOMAIN:
        target = _address(value)
        hosts = [u.host for _label, u in _urls(inputs.file.origins)]
        if target is not None and any(_same_host(h, target.host) for h in hosts):
            return f"its address is on {target.host}", None
    elif a.kind is LearnedKind.TOKEN:
        if _key(value) in tokens:
            return f"its name has the word {_key(value)}", None
    elif (
        a.kind is LearnedKind.WINDOW_PATTERN
        and front is not None
        and front.window_title
        and not front.excluded
        and _phrase(value, front.window_title)
    ):
        return "the window in front when it arrived", front
    return None


def learned_evidence(inputs: AttributionInputs, spans: tuple[Span, ...]) -> list[Evidence]:
    known = {p.id for p in inputs.projects}
    tokens = name_tokens(inputs.file.path)
    at = in_front_at(spans, inputs.file.arrived_at) if inputs.file.live else None
    front = at.window if at is not None else None
    out: list[Evidence] = []
    for a in inputs.learned:
        strength = learned_strength(a.agree, a.disagree)
        if a.project_id not in known or strength <= 0:
            continue
        hit = _learned_hit(a, inputs, tokens, front)
        if hit is None:
            continue
        what, window = hit
        reviews = f"{a.agree} review{'s' if a.agree != 1 else ''}"
        if a.disagree:
            reviews += f", {a.disagree} against"
        out.append(
            Evidence(
                a.project_id,
                Family.LEARNED,
                round(strength, 6),
                f"{what}, linked to it by {reviews}",
                observed_at=window.ts if window is not None else None,
                window_title=window.window_title if window is not None else None,
            )
        )
    return out


# ------------------------------------------------------------------ F


def focus_evidence(inputs: AttributionInputs) -> list[Evidence]:
    f = inputs.focus
    if f is None or not inputs.file.live or f.project_id not in {p.id for p in inputs.projects}:
        return []
    return [Evidence(f.project_id, Family.FOCUS, FOCUS, "picked as focus in the tray", f.since)]
