"""Build a release of Magnet: a folder that installs without administrator rights (D62).

    python scripts/build_release.py [--zip] [--to FOLDER]

Nothing is downloaded and there is no program file of our own, because Smart App Control
refuses unsigned ones (D13). The folder ``dist/Magnet-<version>`` holds:

- ``python/``: the parts of this PC's official Python that Magnet needs. Every program file
  in it must carry the signature of the Python Software Foundation or Microsoft.
- ``app/``: Magnet and the packages it uses, in exactly the versions the tests ran with.
- ``Install Magnet.cmd``, ``bin/magnet.cmd``, the icon, and ``release.json`` with the hash
  of every file.
"""

from __future__ import annotations

import argparse
import compileall
import contextlib
import hashlib
import io
import json
import os
import py_compile
import shutil
import subprocess
import sys
import time
import tomllib
from datetime import UTC, datetime
from importlib.metadata import Distribution, distribution
from pathlib import Path

from packaging.requirements import Requirement

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

from magnet.install import MANIFEST  # noqa: E402

PYTHON_FILES = (
    "python.exe", "pythonw.exe", "python3.dll", "python312.dll", "vcruntime140.dll",
    "vcruntime140_1.dll", "LICENSE.txt",
)  # fmt: skip
NOT_IN_LIB = (
    "site-packages", "test", "idlelib", "tkinter", "turtledemo", "turtle.py", "ensurepip",
    "venv", "lib2to3", "pydoc_data", "__phello__", "__pycache__",
)  # fmt: skip
NOT_IN_DLLS = ("_tkinter.pyd", "tcl86t.dll", "tk86t.dll", "zlib1.dll", "_msi.pyd", "python.cat")
# Unsigned, and Magnet works without them: SQLAlchemy and MarkupSafe have the same in Python
# (D19), and Pillow only draws the icon.
SKIP_COMPILED = ("sqlalchemy/", "markupsafe/", "PIL/")
KEEP_COMPILED = "PIL/_imaging."
SIGNERS = ("Python Software Foundation", "Microsoft Corporation")

INSTALL_CMD = """\
@echo off
title Install Magnet
if not exist "%~dp0python\\python.exe" (
  echo Please unpack the whole folder first, then start this file again.
  pause
  exit /b 1
)
"%~dp0python\\python.exe" -m magnet.install %*
set result=%errorlevel%
echo.
pause
exit /b %result%
"""
MAGNET_CMD = '@"%~dp0..\\python\\python.exe" -m magnet %*\n'
# Only these folders: not the user's own packages, PYTHONPATH or the current folder.
PATH_FILE = "Lib\nDLLs\n..\\app\n"


def build(to: Path) -> Path:
    project = tomllib.loads((BACKEND / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    folder = to / f"Magnet-{project['version']}"
    if folder.exists():
        if not (folder / MANIFEST).is_file():
            raise SystemExit(f"{folder} is not an older release. Look what it is first.")
        shutil.rmtree(folder)
    folder.mkdir(parents=True)
    _python(folder / "python")
    _packages(folder / "app", project)
    _text(folder / "Install Magnet.cmd", INSTALL_CMD)
    _text(folder / "bin" / "magnet.cmd", MAGNET_CMD)
    _icon(folder / "magnet.ico")
    _compile(folder)
    files = {
        p.relative_to(folder).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(folder.rglob("*"))
        if p.is_file()
    }
    manifest = {
        "version": project["version"],
        "commit": _commit(),
        "built_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "files": files,
    }
    (folder / MANIFEST).write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    return folder


def _python(to: Path) -> None:
    base = Path(sys.base_prefix)
    to.mkdir()
    for name in PYTHON_FILES:
        shutil.copy2(base / name, to / name)
    shutil.copytree(base / "Lib", to / "Lib", ignore=shutil.ignore_patterns(*NOT_IN_LIB))
    shutil.copytree(base / "DLLs", to / "DLLs", ignore=shutil.ignore_patterns(*NOT_IN_DLLS))
    _text(to / "python312._pth", PATH_FILE)
    _signed(to)


def _signed(folder: Path) -> None:
    script = (
        "Get-ChildItem -LiteralPath $env:MAGNET_FOLDER -Recurse -File | "
        "Where-Object { $_.Extension -in '.exe','.dll','.pyd' } | "
        "ForEach-Object { $s = Get-AuthenticodeSignature -LiteralPath $_.FullName; "
        "$_.Name + '|' + $s.Status + '|' + $s.SignerCertificate.Subject }"
    )
    env = {k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"}
    done = subprocess.run(  # noqa: S603 - fixed command
        ["powershell.exe", "-NoProfile", "-Command", script],  # noqa: S607
        env={**env, "MAGNET_FOLDER": str(folder)},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=True,
    )
    lines = [line for line in done.stdout.splitlines() if line.strip()]
    bad = [x for x in lines if "|Valid|" not in x or not any(s in x for s in SIGNERS)]
    if bad or len(lines) < 10:
        raise SystemExit("this Python is not the signed one:\n" + "\n".join(bad or lines))


def _packages(to: Path, project: dict[str, object]) -> None:
    shutil.copytree(BACKEND / "magnet", to / "magnet", ignore=shutil.ignore_patterns("__pycache__"))
    about = to / f"magnet-{project['version']}.dist-info" / "METADATA"
    _text(about, f"Metadata-Version: 2.1\nName: magnet\nVersion: {project['version']}\n")
    dependencies = project["dependencies"]
    assert isinstance(dependencies, list)  # noqa: S101
    for package in _needed(dependencies):
        for file in package.files or []:
            name = file.as_posix()
            if name.startswith("..") or "__pycache__" in name or _skipped(name):
                continue
            (to / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(str(file.locate()), to / name)


def _skipped(name: str) -> bool:
    compiled = name.endswith((".pyd", ".dll", ".exe"))
    return compiled and name.startswith(SKIP_COMPILED) and not name.startswith(KEEP_COMPILED)


def _needed(dependencies: list[str]) -> list[Distribution]:
    found: dict[str, Distribution] = {}
    todo = [Requirement(d) for d in dependencies]
    while todo:
        wanted = todo.pop()
        package = distribution(wanted.name)
        if wanted.specifier and not wanted.specifier.contains(package.version, prereleases=True):
            raise SystemExit(f"{wanted} is needed, but {package.version} is here")
        if package.metadata["Name"] in found:
            continue
        found[package.metadata["Name"]] = package
        for text in package.requires or []:
            other = Requirement(text)
            if other.marker is None or other.marker.evaluate({"extra": ""}):
                todo.append(other)
    return list(found.values())


def _icon(to: Path) -> None:
    from magnet.desktop.icon import Look, draw

    draw(Look.RECORDING).save(to, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64)])


def _compile(folder: Path) -> None:
    """Now, and not at the first start. "Unchecked": the times of the files do not matter."""
    with contextlib.redirect_stdout(io.StringIO()) as said:
        fine = compileall.compile_dir(
            folder,
            quiet=1,
            workers=0,
            stripdir=folder,
            invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH,
        )
    if not fine:
        raise SystemExit(f"some files cannot be compiled:\n{said.getvalue()}")


def _commit() -> str:
    def git(*args: str) -> str:
        return subprocess.run(  # noqa: S603
            ["git", *args],  # noqa: S607
            cwd=BACKEND,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
        ).stdout.strip()

    changed = git("status", "--porcelain", "--", "magnet")
    return git("rev-parse", "--short", "HEAD") + (" with changes" if changed else "")


def _text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    newline = "\r\n" if path.suffix == ".cmd" else "\n"
    path.write_text(text, encoding="utf-8", newline=newline)


def main() -> int:
    parser = argparse.ArgumentParser(description="Build a release of Magnet.")
    parser.add_argument("--to", type=Path, default=BACKEND / "dist")
    parser.add_argument("--zip", action="store_true", help="also as one file")
    args = parser.parse_args()
    begin = time.monotonic()
    folder = build(args.to)
    files = [p for p in folder.rglob("*") if p.is_file()]
    size = sum(p.stat().st_size for p in files) / 1e6
    commit = json.loads((folder / MANIFEST).read_text(encoding="utf-8"))["commit"]
    print(f"{folder}\n{len(files):,} files, {size:.0f} MB, commit {commit}")
    if args.zip:
        print(shutil.make_archive(str(folder), "zip", folder.parent, folder.name))
    print(f"Took {time.monotonic() - begin:.0f} s. To install it, start: Install Magnet.cmd")
    return 0


if __name__ == "__main__":
    sys.exit(main())
