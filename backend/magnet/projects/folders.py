"""Folders the user names for a project, checked before they are used.

These checks need the disk and Windows, so they are not in the registry. The command line
and the web page both come through here.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Iterable
from pathlib import Path, PureWindowsPath

from magnet.core.config import Settings
from magnet.files.identity import get_identity
from magnet.projects.registry import ProjectError


def absolute(path: str) -> str:
    return os.path.abspath(path)  # noqa: PTH100 - also normalises; must not follow links


def existing_folder(text: str) -> str:
    if not text.strip():
        raise ProjectError("which folder?")
    path = absolute(text.strip().strip('"'))
    if not Path(path).is_dir():
        raise ProjectError(f"no such folder: {path}")
    if Path(path).parent == Path(path):
        raise ProjectError(f"{path} is a whole drive; use a folder")
    return path


def new_folder(text: str, watched: Iterable[str]) -> tuple[str, int | None]:
    """A folder for a project, with the number of its drive."""
    path = existing_folder(text)
    for folder in watched:
        if PureWindowsPath(folder).is_relative_to(PureWindowsPath(path)):
            # e.g. the whole Desktop: every loose file would belong to the project
            raise ProjectError(f"{path} contains the watched folder {folder}; use a subfolder")
    identity = get_identity(path)
    return path, identity.volume_serial_for_db if identity else None


def watched(settings: Settings) -> list[str]:
    if sys.platform != "win32":  # pragma: no cover
        return []
    from magnet.collectors.known_folders import resolve_watched_folders
    from magnet.collectors.win32 import Win32FolderApi

    folders = resolve_watched_folders(
        Win32FolderApi(), settings.watched_known_folders, settings.extra_watched_folders
    )
    return [str(f.path) for f in folders]
