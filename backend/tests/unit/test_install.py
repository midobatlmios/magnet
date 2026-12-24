"""M6.8: install, update, remove (D62). With a small made-up release, and registry keys of
this test instead of the user's. The real one: ``tests/windows/test_release_real.py``."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import subprocess
import sys
import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from magnet import cli, install, launch
from magnet.desktop import autostart
from magnet.install import InstallError, Places
from magnet.origin.shell_link import parse_lnk

pytestmark = pytest.mark.windows
if sys.platform != "win32":
    pytest.skip("needs Windows", allow_module_level=True)

import winreg  # noqa: E402

TESTS = r"Software\Magnet tests"


@pytest.fixture
def to(tmp_path: Path, isolated_env: Path) -> Iterator[Places]:
    key = rf"{TESTS}\{uuid.uuid4().hex}"
    menu = autostart.startup_folder().parent
    yield Places(isolated_env / "Programs é" / "Magnet", menu, rf"{key}\Magnet", rf"{key}\Env")
    for name in (rf"{key}\Magnet", rf"{key}\Env", key):
        with contextlib.suppress(FileNotFoundError):
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, name)


def values(key: str) -> dict[str, Any]:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as opened:
            count = winreg.QueryInfoKey(opened)[1]
            return {n: v for n, v, _ in (winreg.EnumValue(opened, i) for i in range(count))}
    except FileNotFoundError:
        return {}


def release(folder: Path, version: str = "1.0", **files: str) -> Path:
    content = {"python/python.exe": version, "python/pythonw.exe": version, "magnet.ico": "i"}
    content |= {name.replace("__", "/"): text for name, text in files.items()}
    for name, text in content.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(text, encoding="utf-8")
    hashes = {n: hashlib.sha256(t.encode()).hexdigest() for n, t in content.items()}
    manifest = {"version": version, "files": hashes}
    (folder / install.MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
    return folder


class Run:
    """An installation with everything outside the folder replaced, in the order it happens."""

    def __init__(self, to: Places, *, running: bool = False, loads: bool = True) -> None:
        self.to, self.running, self.loads = to, running, loads
        self.did: list[str] = []

    def __call__(self, source: Path) -> list[str]:
        self.did = []
        install.install(
            source, self.to, lambda _: None, works=self._works, stop=self._stop, start=self._start
        )
        return self.did

    def version(self) -> str:
        return self.to.python.read_text() if self.to.python.exists() else "none"

    def _works(self, python: Path) -> None:
        assert python.exists() and self.to.program not in python.parents
        self.did.append(f"check {python.read_text()} beside {self.version()}")
        if not self.loads:
            raise InstallError("Magnet does not start on this PC")

    def _stop(self) -> bool:
        self.did.append(f"stop with {self.version()} in place")
        return self.running

    def _start(self, to: Places) -> None:
        self.did.append(f"start {self.version()}")


def folders(to: Places) -> list[str]:
    parent = to.program.parent
    return sorted(p.name for p in parent.iterdir()) if parent.exists() else []


def test_the_first_time(tmp_path: Path, to: Places) -> None:
    source = release(tmp_path / "release")
    steps = Run(to)(source)
    assert steps == ["check 1.0 beside none", "stop with none in place", "start 1.0"]
    assert folders(to) == ["Magnet"] and source.exists()
    assert autostart.state() is autostart.Autostart.ON
    for link, arguments in (
        (autostart.startup_folder() / autostart.SHORTCUT, "-m magnet run"),
        (to.shortcut, "-m magnet open"),
    ):
        data = link.read_bytes()
        found = parse_lnk(data)
        assert found is not None and found.target is not None and found.working_dir is not None
        assert Path(found.target) == to.pythonw and arguments.encode("utf-16-le") in data
        assert to.program not in [Path(found.working_dir), *Path(found.working_dir).parents]
    entry = values(to.uninstall_key)
    assert (entry["DisplayName"], entry["DisplayVersion"]) == ("Magnet", "1.0")
    assert entry["UninstallString"] == f'"{to.pythonw}" -m magnet uninstall'
    assert values(to.environment_key) == {"Path": str(to.commands)}


def test_an_update(tmp_path: Path, to: Places) -> None:
    run = Run(to, running=True)
    run(release(tmp_path / "one", gone="x", bin__magnet="old"))
    autostart.turn_off()
    steps = run(release(tmp_path / "two", "2.0", bin__magnet="new"))
    assert steps == ["check 2.0 beside 1.0", "stop with 1.0 in place", "start 2.0"]
    assert folders(to) == ["Magnet"] and not (to.program / "gone").exists()
    assert (to.commands / "magnet").read_text() == "new"
    assert autostart.state() is autostart.Autostart.OFF  # the user's choice stays
    assert values(to.uninstall_key)["DisplayVersion"] == "2.0"
    assert values(to.environment_key) == {"Path": str(to.commands)}  # once


def test_a_release_with_a_missing_or_changed_file(tmp_path: Path, to: Places) -> None:
    run = Run(to, running=True)
    run(release(tmp_path / "one"))
    for harm in (Path.unlink, lambda path: path.write_text("other")):
        bad = release(tmp_path / "two", "2.0", app__a="x")
        harm(bad / "app" / "a")
        with pytest.raises(InstallError, match=r"not complete \(app/a\)"):
            run(bad)
        assert run.did == [] and run.version() == "1.0" and folders(to) == ["Magnet"]


def test_a_new_version_that_windows_blocks(tmp_path: Path, to: Places) -> None:
    Run(to)(release(tmp_path / "one"))
    run = Run(to, running=True, loads=False)
    with pytest.raises(InstallError, match="does not start on this PC"):
        run(release(tmp_path / "two", "2.0"))
    assert run.did == ["check 2.0 beside 1.0"]  # the old one was not even stopped
    assert run.version() == "1.0" and folders(to) == ["Magnet"]


def test_the_old_version_is_in_use(
    tmp_path: Path, to: Places, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(install, "_FREE_S", 0.3)
    run = Run(to, running=True)
    run(release(tmp_path / "one"))
    with to.python.open("rb"), pytest.raises(InstallError, match="in use, so the old version"):
        run(release(tmp_path / "two", "2.0"))
    assert run.did[-1] == "start 1.0"  # it goes on recording
    assert run.version() == "1.0" and folders(to) == ["Magnet"]


def test_an_update_that_was_cut_off(tmp_path: Path, to: Places) -> None:
    """Between the two steps there is only the old version, under another name."""
    run = Run(to)
    run(release(tmp_path / "one"))
    to.program.rename(to.program.with_name("Magnet.old"))
    (to.program.with_name("Magnet.new") / "python").mkdir(parents=True)
    bad = release(tmp_path / "two", "2.0")
    (bad / "magnet.ico").unlink()
    with pytest.raises(InstallError):
        run(bad)
    assert run.version() == "1.0" and folders(to) == ["Magnet"]


def test_somebody_elses_folder_is_left_alone(tmp_path: Path, to: Places) -> None:
    to.program.mkdir(parents=True)
    (to.program / "mine.txt").write_text("x")
    with pytest.raises(InstallError, match="holds something else"):
        Run(to)(release(tmp_path / "one"))
    assert [p.name for p in to.program.iterdir()] == ["mine.txt"]


def test_not_from_the_installed_folder_or_without_a_list(tmp_path: Path, to: Places) -> None:
    run = Run(to)
    run(release(tmp_path / "one"))
    with pytest.raises(InstallError, match="installed already"):
        run(to.program)
    for text in ("no json", "[]", '{"files": 1}'):
        (tmp_path / "one" / install.MANIFEST).write_text(text)
        with pytest.raises(InstallError, match=r"release\.json"):
            run(tmp_path / "one")


@pytest.mark.parametrize("before", ["", r"C:\a;%USERPROFILE%\b", r"C:\a;;C:\b;", "C:\\a "])
def test_path_keeps_every_letter(before: str) -> None:
    ours = r"C:\Programs\Magnet\bin"
    there = install.with_folder(before, ours)
    assert ours in there.split(";") and there.startswith(before)
    assert install.with_folder(there + "\\", ours.upper()) == there + "\\"
    gone = install.without_folder(there, ours)
    assert gone == before or gone + ";" == before


def test_path_of_an_unknown_kind_is_not_touched(to: Places) -> None:
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, to.environment_key) as key:
        winreg.SetValueEx(key, "Path", 0, winreg.REG_DWORD, 7)
    install._change_path(to, add=True)
    assert values(to.environment_key) == {"Path": 7}


def test_remove(tmp_path: Path, to: Places, isolated_env: Path) -> None:
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, to.environment_key) as key:
        winreg.SetValueEx(key, "Path", 0, winreg.REG_EXPAND_SZ, r"%USERPROFILE%\b;C:\c")
    run = Run(to)
    run(release(tmp_path / "one"))
    assert values(to.environment_key)["Path"].endswith(rf"C:\c;{to.commands}")
    data = isolated_env / "Magnet" / "magnet.db"
    data.parent.mkdir(exist_ok=True)
    data.write_text("recorded")
    said: list[str] = []
    install.uninstall(to, said.append, stop=run._stop)
    assert run.did[-1] == "stop with 1.0 in place"
    end = time.monotonic() + 30
    while to.program.exists() and time.monotonic() < end:
        time.sleep(0.1)
    assert folders(to) == [] and not to.shortcut.exists()
    assert autostart.state() is autostart.Autostart.OFF
    assert values(to.uninstall_key) == {}
    assert values(to.environment_key) == {"Path": r"%USERPROFILE%\b;C:\c"}
    assert data.read_text() == "recorded" and str(data.parent) in said[0]
    with pytest.raises(InstallError, match="was not installed"):
        install.uninstall(to, stop=run._stop)


# ------------------------------------------------------------------ the running Magnet


def status(isolated_env: Path, **found: object) -> None:
    folder = isolated_env / "Magnet"
    folder.mkdir(exist_ok=True)
    (folder / "status.json").write_text(json.dumps(found))


def test_nothing_to_stop(isolated_env: Path) -> None:
    assert install.stop_running() is False  # never ran
    status(isolated_env, pid=os.getpid(), stopped=True)
    assert install.stop_running() is False
    ended = subprocess.Popen([sys.executable, "-c", ""])
    ended.wait()
    status(isolated_env, pid=ended.pid)
    assert install.stop_running() is False


def test_a_magnet_that_cannot_be_asked(isolated_env: Path) -> None:
    """In a window with ``magnet run``, or another program that got its number."""
    status(isolated_env, pid=os.getpid())
    with pytest.raises(InstallError, match="Close the window"):
        install.stop_running()
    ping = Path(os.environ["SYSTEMROOT"], "System32", "PING.EXE")
    other = subprocess.Popen(
        [str(ping), "-n", "30", "127.0.0.1"], stdout=subprocess.DEVNULL, creationflags=0x08000000
    )
    try:
        status(isolated_env, pid=other.pid)
        assert install.stop_running() is False and other.poll() is None
    finally:
        other.kill()
        other.wait()


def test_what_the_double_click_runs(
    tmp_path: Path, to: Places, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    source = release(tmp_path / "one")
    monkeypatch.setattr(sys, "argv", ["install"])
    monkeypatch.setattr(sys, "executable", str(source / "python" / "python.exe"))
    monkeypatch.setattr(install, "places", lambda: to)
    for name in ("loads", "start_magnet"):
        monkeypatch.setattr(install, name, lambda _: None)
    assert install.main() == 0
    assert "Magnet is installed and runs" in capsys.readouterr().out and to.python.exists()
    (source / "magnet.ico").unlink()
    assert install.main() == 1
    assert "That did not work: the release is not complete" in capsys.readouterr().out


def test_the_places_are_the_users(isolated_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    found = install.places()
    assert found.program == isolated_env / "Programs" / "Magnet"
    assert found.shortcut.parent == autostart.startup_folder().parent
    assert install.data_dir() == isolated_env / "Magnet"
    monkeypatch.delenv("LOCALAPPDATA")
    with pytest.raises(InstallError):
        install.places()


def test_the_release_of_a_python(tmp_path: Path) -> None:
    folder = release(tmp_path / "one")
    assert install.release_of(str(folder / "python" / "python.exe")) == folder.resolve()
    assert install.release_of() is None  # the venv of the tests
    assert install.main() == 1


# ------------------------------------------------------------------ without a window


@pytest.fixture
def clicks(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """A program without a window; ``yes`` is the user's answer to a question."""
    seen: dict[str, Any] = {"boxes": [], "yes": False, "started": 0, "codes": [0]}

    def box(text: str, *, ask: bool = False) -> bool:
        seen["boxes"].append(text)
        return bool(ask and seen["yes"])

    def page(argv: list[str], out: io.StringIO, err: io.StringIO) -> int:
        assert argv == ["open"]
        err.write("error: the page is not running")
        return int(seen["codes"].pop(0) if len(seen["codes"]) > 1 else seen["codes"][0])

    def start(command: list[str], **_: object) -> None:
        assert command[1:] == ["-m", "magnet", "run"]
        seen["started"] += 1

    monkeypatch.setattr(launch, "_windowless", lambda: True)
    monkeypatch.setattr(launch, "_message_box", box)
    monkeypatch.setattr(launch.subprocess, "Popen", start)
    monkeypatch.setattr(launch.time, "sleep", lambda _: None)
    monkeypatch.setattr(cli, "main", page)
    return seen


@pytest.mark.parametrize(("codes", "started"), [([0], 0), ([1, 1, 1, 0], 1)])
def test_the_start_menu(
    clicks: dict[str, Any], monkeypatch: pytest.MonkeyPatch, codes: list[int], started: int
) -> None:
    monkeypatch.setattr(sys, "argv", ["magnet", "open"])
    clicks["codes"] = codes
    assert launch.main() == 0
    assert clicks["started"] == started and clicks["boxes"] == []


def test_the_page_never_comes(clicks: dict[str, Any]) -> None:
    clicks["codes"] = [1]
    assert launch._open(wait_s=0.05) == 1
    assert clicks["started"] == 1 and "the page is not running" in clicks["boxes"][0]


def test_removing_asks_first(clicks: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "argv", ["magnet", "uninstall"])
    assert launch.main() == 1
    assert len(clicks["boxes"]) == 1 and "What it recorded stays" in clicks["boxes"][0]
    clicks["yes"] = True
    assert launch.main() == 1  # a Magnet that was not installed
    assert "was not installed" in clicks["boxes"][-1]
    monkeypatch.setattr(install, "uninstall", lambda _to, say: say("Magnet is removed."))
    assert launch.main() == 0 and clicks["boxes"][-1] == "Magnet is removed."


def test_removing_in_a_window(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("builtins.input", lambda _: "no")
    assert cli.main(["uninstall"]) == 1 and "Nothing was changed" in capsys.readouterr().out
    assert cli.main(["uninstall", "--yes"]) == 1
    assert "was not installed" in capsys.readouterr().err
    monkeypatch.setattr("builtins.input", lambda _: "Yes ")
    monkeypatch.setattr(install, "uninstall", lambda _to, say: say("Magnet is removed."))
    assert cli.main(["uninstall"]) == 0 and "is removed" in capsys.readouterr().out
