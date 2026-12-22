"""M5.1: who may talk to the web page (spec §10). GATE M5: wrong Host, foreign Origin and
no session are rejected."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI, Request
from sqlalchemy import Engine

from magnet.api import security
from magnet.api.security import MAX_BODY, SECRET_FILE, Guard, Keys, load_secret
from magnet.core.clock import FakeClock
from magnet.core.config import load_settings
from magnet.core.errors import MagnetError
from tests.web import HOME, PORT, SECRET, Browser

FORM = "application/x-www-form-urlencoded"


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def web(engine: Engine, migrated_db: Path, clock: FakeClock) -> Iterator[Browser]:
    browser = Browser(engine, load_settings(data_dir=migrated_db.parent), clock)
    inner: FastAPI = browser.app._app  # type: ignore[assignment]

    @inner.post("/change")
    async def change(request: Request) -> dict[str, str]:
        browser.controls.writes += 1
        return {"body": (await request.body()).decode()}

    @inner.get("/broken")
    def broken() -> None:
        raise RuntimeError("secret-title.docx")

    yield browser
    browser.close()


def test_a_link_signs_in_and_the_pages_open(web: Browser) -> None:
    answer = web.client.get("/open", params={"token": web.keys.new_link_token()})
    assert (answer.status_code, answer.headers["location"]) == (303, "/")
    cookie = answer.headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=Strict" in cookie and "Path=/" in cookie
    assert "Overview" in web.get("/")
    assert web.client.get("/static/magnet.css").status_code == 200


def test_nothing_without_a_session(web: Browser) -> None:
    for path in ("/", "/static/magnet.css", "/nothing-here", "/openapi.json", "/docs"):
        answer = web.client.get(path)
        assert answer.status_code == 403, path
        assert "magnet open" in answer.text
    answer = web.client.post("/change", data={"csrf": "x"}, headers={"origin": HOME})
    assert answer.status_code == 403
    assert web.controls.writes == 0


def test_the_health_check_says_nothing_else(web: Browser) -> None:
    answer = web.client.get("/health")
    assert (answer.status_code, answer.text) == (200, "ok")
    assert "set-cookie" not in answer.headers


@pytest.mark.parametrize(
    "host",
    ["evil.example", f"evil.example:{PORT}", "127.0.0.1", "127.0.0.1:1", f"[::1]:{PORT}", ""],
)
def test_a_wrong_host_is_refused_everywhere(web: Browser, host: str) -> None:
    web.sign_in()
    for path in ("/", "/health", f"/open?token={web.keys.new_link_token()}", "/static/magnet.css"):
        assert web.client.get(path, headers={"host": host}).status_code == 403, path


def test_localhost_by_name_is_this_server_too(web: Browser) -> None:
    web.sign_in()
    cookie = "; ".join(f"{k}={v}" for k, v in web.client.cookies.items())
    host = f"localhost:{PORT}"
    assert web.client.get("/", headers={"host": host, "cookie": cookie}).status_code == 200


@pytest.mark.parametrize(
    "origin",
    [
        "http://evil.example",
        "null",
        "",
        f"https://127.0.0.1:{PORT}",
        "http://127.0.0.1:3000",
        f"http://localhost:{PORT}",  # not the address of this page
        f"{HOME}.evil.example",
    ],
)
def test_a_change_from_another_page_is_refused(web: Browser, origin: str) -> None:
    token = web.sign_in().csrf()
    answer = web.client.post("/change", data={"csrf": token}, headers={"origin": origin})
    assert answer.status_code == 403
    assert web.controls.writes == 0


def test_a_change_without_an_origin_is_refused(web: Browser) -> None:
    token = web.sign_in().csrf()
    assert web.client.post("/change", data={"csrf": token}).status_code == 403
    assert web.controls.writes == 0


def test_a_change_needs_the_token_of_this_session(web: Browser) -> None:
    web.sign_in()
    other = web.keys.csrf(web.keys.redeem(web.keys.new_link_token()) or "")
    for data in ({}, {"csrf": ""}, {"csrf": "wrong"}, {"csrf": "é"}, {"csrf": other}):
        answer = web.client.post(
            "/change", data=data, headers={"origin": HOME, "content-type": FORM}
        )
        assert answer.status_code in (403, 415), data
    assert web.controls.writes == 0
    good = {"origin": HOME}
    assert web.client.post("/change", data={"csrf": web.csrf()}, headers=good).status_code == 200
    header = {**good, "x-csrf-token": web.csrf(), "content-type": FORM}
    assert web.client.post("/change", content="a=1", headers=header).json() == {"body": "a=1"}
    assert web.controls.writes == 2


def test_only_forms_and_only_so_big(web: Browser) -> None:
    head = {"origin": HOME, "x-csrf-token": web.sign_in().csrf()}
    assert web.client.post("/change", json={"a": 1}, headers=head).status_code == 415
    assert web.client.post("/change", files={"a": b"1"}, headers=head).status_code == 415
    much = {**head, "content-type": FORM}
    big = b"a=" + b"x" * MAX_BODY
    assert web.client.post("/change", content=big, headers=much).status_code == 413
    many = "&".join("a=1" for _ in range(security.MAX_FIELDS + 1))
    assert web.client.post("/change", content=many, headers=much).status_code == 415
    assert web.client.post("/change", content=b"a=\xff", headers=much).status_code in (200, 415)


def test_other_methods_are_refused(web: Browser) -> None:
    web.sign_in()
    for method in ("PUT", "DELETE", "PATCH", "OPTIONS", "TRACE"):
        assert web.client.request(method, "/").status_code == 405, method


def test_a_link_works_once_for_a_minute(web: Browser, clock: FakeClock) -> None:
    def status(token: str) -> int:
        return web.client.get("/open", params={"token": token}).status_code

    token = web.keys.new_link_token()
    assert status(token) == 303
    assert status(token) == 403
    late = web.keys.new_link_token()
    clock.advance(61_000)
    assert status(late) == 403
    assert [status(t) for t in ("", "x", "1.2.3", "é", token[:-1])] == [403] * 5
    assert web.client.get("/open").status_code == 403


def test_a_link_from_before_the_start_is_refused(clock: FakeClock) -> None:
    old = Keys(SECRET, clock).new_link_token()  # it may have been used
    clock.advance(1_000)
    keys = Keys(SECRET, clock)
    assert keys.redeem(old) is None
    assert keys.redeem(keys.new_link_token()) is not None


def test_a_session_ends_after_a_week_and_survives_a_restart(clock: FakeClock) -> None:
    keys = Keys(SECRET, clock)
    session = keys.redeem(keys.new_link_token()) or ""
    clock.advance(60_000)
    assert Keys(SECRET, clock).is_session(session)
    assert not Keys(b"o" * 64, clock).is_session(session)
    assert not keys.is_session(keys.new_link_token())  # a link is not a session
    clock.advance(7 * 24 * 3_600_000)
    assert not keys.is_session(session)


def test_a_cookie_of_another_local_server_does_not_lock_you_out(web: Browser) -> None:
    session = web.keys.redeem(web.keys.new_link_token())
    head = {"cookie": f"magnet_{PORT}=planted; other=1; magnet_{PORT}={session}"}
    assert web.client.get("/", headers=head).status_code == 200


def test_every_answer_has_the_security_headers(web: Browser) -> None:
    answers = [web.client.get("/"), web.client.get("/health")]
    web.sign_in()
    answers += [web.client.get(p) for p in ("/", "/static/magnet.css", "/nothing-here")]
    for answer in answers:
        policy = answer.headers["content-security-policy"]
        assert "default-src 'none'" in policy and "unsafe" not in policy
        assert answer.headers["x-content-type-options"] == "nosniff"
        assert answer.headers["x-frame-options"] == "DENY"
        assert answer.headers["cache-control"] == "no-store"
        assert not [name for name in answer.headers if name.startswith("access-control")]


def test_a_failure_shows_no_details(web: Browser, caplog: pytest.LogCaptureFixture) -> None:
    web.sign_in()
    with caplog.at_level(logging.ERROR):
        answer = web.client.get("/broken")
    assert answer.status_code == 500
    assert "secret-title" not in answer.text
    assert "content-security-policy" in answer.headers


def test_web_sockets_are_not_answered(web: Browser) -> None:
    import asyncio

    sent: list[object] = []

    async def go() -> None:
        async def receive() -> dict[str, object]:
            return {"type": "websocket.connect"}

        async def send(message: object) -> None:
            sent.append(message)

        guard: Guard = web.app
        await guard({"type": "websocket", "path": "/"}, receive, send)

    asyncio.run(go())
    assert sent == []


def test_the_secret_is_made_once(tmp_path: Path) -> None:
    folder = tmp_path / "new"
    secret = load_secret(folder)
    assert len(secret) == 64 and load_secret(folder) == secret
    assert load_secret(tmp_path / "other") != secret
    (folder / SECRET_FILE).write_text("", encoding="ascii")
    with pytest.raises(MagnetError, match="damaged"):
        load_secret(folder)
