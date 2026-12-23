"""Who may talk to the web page (spec §10 "Local web security"; roadmap M5.1, D45).

"Localhost" is not private: every website the user visits can make the browser send
requests to it, and so can every other program on this PC. ``Guard`` therefore looks at
every request before any page code runs:

1. ``Host`` must be this server's own address (stops DNS rebinding);
2. only GET, HEAD and POST;
3. a valid session cookie, except for ``/health`` (says nothing) and ``/open``;
4. for a POST: ``Origin`` must be this very page, and the form must carry the CSRF token
   of the session.

It also adds the security headers to every answer. No page can forget a check, because
none of them does the checking.

**How a browser gets in.** A random secret is made once and kept in the data folder, which
only this Windows user can read. The tray and ``magnet open`` use it to sign a link that
works once, for a minute. ``/open`` exchanges it for the session cookie. Session and CSRF
token are signed with the same secret, so nothing has to be stored, and a session survives
a restart of the engine.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from collections.abc import Awaitable, Callable, MutableMapping
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

from magnet.core.clock import Clock
from magnet.core.errors import MagnetError
from magnet.core.logging import get_logger

log = get_logger(__name__)

SECRET_FILE = "web_secret"  # noqa: S105 - the name of the file
LINK_MS = 60_000
SESSION_MS = 7 * 24 * 60 * 60_000
MAX_BODY = 256 * 1024
MAX_FIELDS = 2_000
CSRF_FIELD = "csrf"
CSRF_HEADER = b"x-csrf-token"
FORM = "magnet.form"  # in the ASGI scope: the fields of a checked POST
SESSION = "magnet.session"

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
App = Callable[[Scope, Receive, Send], Awaitable[None]]

HEADERS: tuple[tuple[bytes, bytes], ...] = (
    (
        b"content-security-policy",
        b"default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
        b"connect-src 'self'; form-action 'self'; frame-src 'self'; "
        b"frame-ancestors 'none'; base-uri 'none'",
    ),
    (b"x-frame-options", b"DENY"),
    (b"x-content-type-options", b"nosniff"),
    # Not "no-referrer": with it browsers send "Origin: null" with our own forms.
    (b"referrer-policy", b"same-origin"),
    (b"cross-origin-resource-policy", b"same-origin"),
    (b"cross-origin-opener-policy", b"same-origin"),
    (b"cache-control", b"no-store"),
)

# A file of the user, shown inside a page (D55). Nothing in it can run or load anything.
CONTENT = re.compile(r"/files/[^/]+/content")
_IMAGE_POLICY = b"default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'self'"
# The PDF viewer of a browser does not start under "default-src 'none'".
_PDF_POLICY = (
    b"script-src 'none'; connect-src 'none'; form-action 'none'; base-uri 'none'; "
    b"frame-ancestors 'self'"
)


def _headers(path: str, kind: bytes) -> list[tuple[bytes, bytes]]:
    if not CONTENT.fullmatch(path):
        return list(HEADERS)
    policy = _PDF_POLICY if kind == b"application/pdf" else _IMAGE_POLICY
    other = {b"content-security-policy": policy, b"x-frame-options": b"SAMEORIGIN"}
    return [(name, other.get(name, value)) for name, value in HEADERS]


def load_secret(data_dir: Path) -> bytes:
    """The secret of this install; made the first time."""
    path = data_dir / SECRET_FILE
    data_dir.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("x", encoding="ascii") as fh:
            fh.write(secrets.token_hex(32))
    except FileExistsError:
        pass
    text = path.read_text(encoding="ascii", errors="replace").strip()
    if len(text) < 64:  # never fall back to something easy to guess
        raise MagnetError(f"{path} is damaged; delete it and restart Magnet")
    return text.encode()


class Keys:
    """Makes and checks links, sessions and CSRF tokens."""

    def __init__(self, secret: bytes, clock: Clock) -> None:
        self._secret = secret
        self._clock = clock
        self._since = clock.now_ms()
        self._used: dict[str, int] = {}  # link → when it was made

    def _signature(self, kind: str, text: str) -> str:
        return hmac.new(self._secret, f"{kind}|{text}".encode(), hashlib.sha256).hexdigest()

    def _make(self, kind: str) -> str:
        text = f"{self._clock.now_ms()}.{secrets.token_urlsafe(16)}"
        return f"{text}.{self._signature(kind, text)}"

    def _made_at(self, kind: str, value: str) -> int | None:
        """When we made it; None if we did not."""
        text, _, signature = value.rpartition(".")
        if not _same(signature, self._signature(kind, text)):
            return None
        return int(text.partition(".")[0])

    def new_link_token(self) -> str:
        return self._make("link")

    def redeem(self, token: str) -> str | None:
        """A new session for a link that was not used yet, else None."""
        made, now = self._made_at("link", token), self._clock.now_ms()
        # Links from before this start are refused: whether they were used is forgotten.
        if made is None or made < self._since or not 0 <= now - made <= LINK_MS:
            return None
        self._used = {t: at for t, at in self._used.items() if now - at <= LINK_MS}
        if token in self._used:
            return None
        self._used[token] = made
        return self._make("session")

    def is_session(self, value: str) -> bool:
        made = self._made_at("session", value)
        return made is not None and 0 <= self._clock.now_ms() - made <= SESSION_MS

    def csrf(self, session: str) -> str:
        return self._signature("csrf", session)


def _same(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())  # as bytes: any text is accepted


def cookie_name(port: int) -> str:
    """With the port, because a browser shares cookies between the ports of an address."""
    return f"magnet_{port}"


class Guard:
    """ASGI middleware around the whole app."""

    def __init__(self, app: App, keys: Keys, port: int) -> None:
        self._app = app
        self._keys = keys
        self._cookie = cookie_name(port)
        self._hosts = (f"127.0.0.1:{port}", f"localhost:{port}")

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return  # no web sockets
        answered = False

        async def safe_send(message: Message) -> None:
            nonlocal answered
            if message["type"] == "http.response.start":
                answered = True
                names = {name for name, _ in HEADERS}
                kept = [h for h in message.get("headers", ()) if h[0].lower() not in names]
                kind = next((v for n, v in kept if n.lower() == b"content-type"), b"")
                message = {**message, "headers": [*kept, *_headers(scope["path"], kind)]}
            await send(message)

        try:
            await self._checked(scope, receive, safe_send)
        except Exception:
            log.exception("web page failed")
            if not answered:
                await _answer(safe_send, 500, "Something went wrong; Magnet's log says more.")

    async def _checked(self, scope: Scope, receive: Receive, send: Send) -> None:
        hosts = _values(scope, b"host")
        if len(hosts) != 1 or hosts[0].casefold() not in self._hosts:
            return await _answer(send, 403, "Wrong address.")
        method, path = scope["method"], scope["path"]
        if method not in ("GET", "HEAD", "POST"):
            return await _answer(send, 405, "Not allowed.")
        if path == "/health":
            return await _answer(send, 200, "ok")
        if path == "/open" and method == "GET":
            return await self._open(scope, send)
        session = self._session(scope)
        if session is None:
            return await _answer(
                send, 403, "Open Magnet from its icon near the clock, or run: magnet open"
            )
        scope[SESSION] = session
        if method == "POST":
            if _values(scope, b"origin") != [f"http://{hosts[0].casefold()}"]:
                return await _answer(send, 403, "This request came from another page.")
            if (body := await _body(receive)) is None:
                return await _answer(send, 413, "Too much at once.")
            form = _form(scope, body)
            if form is None:
                return await _answer(send, 415, "Not a form.")
            token = (_values(scope, CSRF_HEADER) or form.get(CSRF_FIELD) or [""])[0]
            if not _same(token, self._keys.csrf(session)):
                return await _answer(send, 403, "This page is out of date: reload it.")
            scope[FORM] = form
            receive = _replay(body)
        await self._app(scope, receive, send)

    async def _open(self, scope: Scope, send: Send) -> None:
        query = parse_qs(scope.get("query_string", b"").decode("latin-1"), max_num_fields=5)
        session = self._keys.redeem(query.get("token", [""])[0])
        if session is None:
            return await _answer(
                send, 403, "This link was used already or is too old. Open Magnet again."
            )
        cookie = f"{self._cookie}={session}; HttpOnly; SameSite=Strict; Path=/"
        await _answer(send, 303, "", (b"location", b"/"), (b"set-cookie", cookie.encode("latin-1")))

    def _session(self, scope: Scope) -> str | None:
        # Another local server can add a cookie of the same name: any valid one counts.
        for header in _values(scope, b"cookie"):
            for part in header.split(";"):
                name, _, value = part.strip().partition("=")
                if name == self._cookie and self._keys.is_session(value):
                    return value
        return None


def _values(scope: Scope, name: bytes) -> list[str]:
    return [v.decode("latin-1").strip() for n, v in scope["headers"] if n.lower() == name]


async def _body(receive: Receive) -> bytes | None:
    """All of it; None if there is too much."""
    body = b""
    while True:
        message = await receive()
        if message["type"] != "http.request":
            return None  # the browser went away
        body += message.get("body", b"")
        if len(body) > MAX_BODY:
            return None
        if not message.get("more_body"):
            return body


def _form(scope: Scope, body: bytes) -> dict[str, list[str]] | None:
    kind = (_values(scope, b"content-type") or [""])[0].partition(";")[0].strip().casefold()
    if kind != "application/x-www-form-urlencoded":
        return None
    try:
        return parse_qs(body.decode("utf-8"), keep_blank_values=True, max_num_fields=MAX_FIELDS)
    except ValueError:
        return None


def _replay(body: bytes) -> Receive:
    async def receive() -> Message:
        return {"type": "http.request", "body": body, "more_body": False}

    return receive


async def _answer(send: Send, status: int, text: str, *headers: tuple[bytes, bytes]) -> None:
    body = text.encode()
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"text/plain; charset=utf-8"),
                (b"content-length", str(len(body)).encode()),
                *headers,
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})
