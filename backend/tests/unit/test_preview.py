"""Pictures and PDFs are shown in the pages (D55)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from magnet.attribution import Outcome
from magnet.core.errors import MagnetError
from magnet.files import metadata, preview
from tests.demo import Demo
from tests.web import Browser

PNG = b"\x89PNG\r\n\x1a\n" + bytes(40)
PDF = b"%PDF-1.4\n" + bytes(40)
SVG = b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>"


@pytest.mark.parametrize(
    ("name", "data", "kind"),
    [
        ("a.png", PNG, "image/png"),
        ("photo.JPEG", b"\xff\xd8\xff" + bytes(20), "image/jpeg"),
        ("wrong.jpg", PNG, "image/png"),  # its bytes count, not its name
        ("a.pdf", PDF, "application/pdf"),
        ("a.svg", SVG, "image/svg+xml"),
    ],
)
def test_the_whole_file_with_its_real_type(
    tmp_path: Path, name: str, data: bytes, kind: str
) -> None:
    (tmp_path / name).write_bytes(data)
    assert preview.content(str(tmp_path / name)) == (data, kind)


def test_what_is_not_shown(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(preview, "MAX_BYTES", 100)
    for name, data, why in (
        ("page.html", b"<script>", "kind"),
        ("fake.png", b"<script>alert(1)</script>", "not what its name says"),
        ("fake.svg", b"MZ" + bytes(20), "not what its name says"),
        ("gone.png", None, "not there"),
        ("big.png", PNG + bytes(100), "too big"),
    ):
        if data is not None:
            (tmp_path / name).write_bytes(data)
        with pytest.raises(MagnetError, match=why):
            preview.content(str(tmp_path / name))


def test_a_file_in_the_cloud_is_not_downloaded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "a.png").write_bytes(PNG)
    monkeypatch.setattr(metadata, "is_placeholder", lambda _attributes: True)
    monkeypatch.setattr(preview, "read_whole", lambda *_: pytest.fail("read"))
    with pytest.raises(MagnetError, match="cloud"):
        preview.content(str(tmp_path / "a.png"))


def test_a_file_larger_than_one_read(tmp_path: Path) -> None:
    data = PNG + bytes(range(256)) * 10_000  # 2.5 MB
    (tmp_path / "a.png").write_bytes(data)
    assert metadata.read_whole(str(tmp_path / "a.png"), len(data)) == data
    assert metadata.read_whole(str(tmp_path / "a.png"), len(data) - 1) is None


@pytest.mark.skipif(sys.platform != "win32", reason="sharing is a Windows matter")
def test_reading_leaves_nothing_open(tmp_path: Path) -> None:
    file = tmp_path / "a.png"
    file.write_bytes(PNG)
    preview.content(str(file))
    file.rename(tmp_path / "b.png")
    (tmp_path / "b.png").unlink()


def test_the_page_gets_it_and_nothing_in_it_can_run(
    web: Browser, s: Session, d: Demo, tmp_path: Path
) -> None:
    for name, data in (("a.png", PNG), ("b.pdf", PDF), ("c.svg", SVG), ("d.txt", b"text")):
        (tmp_path / name).write_bytes(data)
        d.decided(d.file(name, folder=str(tmp_path)), Outcome.UNATTRIBUTED)
    s.commit()
    page = web.get("/inbox")
    for n, kind in ((1, "image/png"), (2, "application/pdf"), (3, "image/svg+xml")):
        address = f"/files/{d.public(n)}/content"
        assert f'src="{address}' in page
        assert f'src="{address}' in web.get(f"/files/{d.public(n)}")
        answer = web.client.get(address)
        assert (answer.status_code, answer.headers["content-type"]) == (200, kind)
        policy = answer.headers["content-security-policy"]
        assert "frame-ancestors 'self'" in policy
        assert "script-src 'none'" in policy or "default-src 'none'" in policy
        assert answer.headers["x-frame-options"] == "SAMEORIGIN"
        assert answer.headers["x-content-type-options"] == "nosniff"
        assert answer.headers["cache-control"] == "no-store"
    text = f"/files/{d.public(4)}/content"
    assert text not in page
    assert web.client.get(text).status_code == 404
    assert web.client.get("/files/nobody/content").status_code == 404
    # Every other page still cannot be put into a frame.
    assert web.client.get(f"/files/{d.public(1)}").headers["x-frame-options"] == "DENY"


def test_only_for_the_signed_in_user(web: Browser, s: Session, d: Demo, tmp_path: Path) -> None:
    (tmp_path / "a.png").write_bytes(PNG)
    d.file("a.png", folder=str(tmp_path))
    s.commit()
    web.client.cookies.clear()
    assert web.client.get(f"/files/{d.public(1)}/content").status_code == 403


def test_a_group_shows_each_picture(web: Browser, s: Session, d: Demo, tmp_path: Path) -> None:
    for n in range(3):
        (tmp_path / f"img_{n}.png").write_bytes(PNG)
        d.decided(d.file(f"img_{n}.png", folder=str(tmp_path)), Outcome.UNATTRIBUTED)
    s.commit()
    assert web.get("/inbox").count("<img src=") == 3
