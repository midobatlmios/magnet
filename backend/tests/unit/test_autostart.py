"""M6.6: start with Windows. The shortcut is real, its folder is not the user's."""

from __future__ import annotations

import html
import sys
from io import StringIO
from pathlib import Path

import pytest

from magnet import cli
from magnet.core.errors import MagnetError
from magnet.desktop import autostart
from magnet.desktop.autostart import Autostart
from magnet.desktop.shell import WindowsShell
from magnet.origin.shell_link import parse_lnk
from tests.web import Browser

pytestmark = pytest.mark.windows


@pytest.fixture(autouse=True)
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming é"))
    monkeypatch.setattr(autostart, "_CHOICES", r"Software\Magnet tests\not there")
    return autostart.startup_folder()


def test_on_and_off(folder: Path) -> None:
    shell = WindowsShell()
    assert shell.autostart() == "off" and not folder.exists()
    assert shell.set_autostart(True) == "on" == shell.set_autostart(True) == shell.autostart()
    data = (folder / autostart.SHORTCUT).read_bytes()
    link = parse_lnk(data)
    program = Path(sys.executable).with_name("pythonw.exe")
    assert link is not None and link.target is not None and link.working_dir is not None
    assert Path(link.target) == program
    assert Path(link.working_dir) == Path.home()  # not a folder that must be replaceable
    assert "-m magnet run".encode("utf-16-le") in data
    assert shell.set_autostart(False) == "off" == shell.set_autostart(False)
    assert list(folder.iterdir()) == []


def test_the_switch_in_windows_is_respected(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import winreg

    value = [b"\x03\x00\x00\x00" + bytes(8)]
    monkeypatch.setattr(winreg, "OpenKey", _Key)
    monkeypatch.setattr(winreg, "QueryValueEx", lambda _key, name: (value[0], 3))
    assert autostart.state() is Autostart.OFF  # no shortcut, whatever Windows remembers
    assert autostart.turn_on() is Autostart.BLOCKED
    value[0] = b"\x02\x00\x00\x00" + bytes(8)
    assert autostart.state() is Autostart.ON


class _Key:
    def __init__(self, *_: object) -> None: ...

    def __enter__(self) -> _Key:
        return self

    def __exit__(self, *_: object) -> None: ...


def test_what_can_go_wrong(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (folder / autostart.SHORTCUT).mkdir(parents=True)  # nothing can be written there
    with pytest.raises(MagnetError, match="did not make the shortcut"):
        autostart.turn_on()
    with pytest.raises(MagnetError, match="could not be deleted"):
        autostart.turn_off()
    monkeypatch.setattr(sys, "executable", str(folder / "python.exe"))
    with pytest.raises(MagnetError, match=r"pythonw\.exe is missing"):
        autostart.turn_on()
    monkeypatch.delenv("APPDATA")
    with pytest.raises(MagnetError, match="Startup folder"):
        autostart.state()


def test_the_command(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def magnet(*args: str) -> str:
        out = StringIO()
        assert cli.main(["autostart", *args], out, out) == 0
        return out.getvalue()

    assert "does not start" in magnet()
    assert "Magnet starts when you sign in" in magnet("on") == magnet()
    monkeypatch.setattr(autostart, "_turned_off_in_windows", lambda: True)
    assert "turned off in Windows" in magnet()
    assert "does not start" in magnet("off") and not (folder / autostart.SHORTCUT).exists()


def test_the_settings_page(web: Browser) -> None:
    def said(choice: str) -> str:
        assert web.post("/settings/start", {"autostart": choice}).status_code == 303
        return html.unescape(web.get("/settings"))

    assert "Magnet starts when you sign in." in web.get("/settings")
    assert "does not start by itself any more" in said("off") and web.shell.starts == "off"
    assert "nothing is recorded until you start it" in web.get("/settings")
    assert "Magnet starts when you sign in to Windows" in said("on") and web.shell.starts == "on"
    web.shell.starts = "blocked"
    page = web.get("/settings")
    assert "turned off in Windows" in page and 'value="on">Turn on' not in page
    assert "turned off in Windows" in said("on")
    assert "On or off?" in said("maybe")
