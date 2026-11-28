"""Windows Recent items (spec §5.2, §5.5): full paths of recently opened documents.

When the user opens a file, Windows (and apps through the shell) drop a shortcut
named after it into the Recent folder. Window titles show only names
("banner.psd - Photoshop"); Recent items turn such a name into a full path, and
the shortcut's modified time is roughly when the file was last opened.

Read-only: shortcuts are read through the same full-sharing reader as file
signatures (M1.13), never changed. Only the top level of the Recent folder is
read; per-app jump lists (``AutomaticDestinations``) are a V2 item.
"""

from __future__ import annotations

import os
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath

from magnet.collectors.known_folders import FolderApi
from magnet.core.logging import get_logger
from magnet.files.metadata import read_head
from magnet.origin.shell_link import MAX_LNK_BYTES, parse_lnk, resolve_id_list

log = get_logger(__name__)

FOLDERID_RECENT = "AE50C081-EBD2-438A-8655-8A092E34987A"


@dataclass(frozen=True, slots=True)
class RecentItem:
    target: str  # full path of the opened file (or folder)
    opened_ms: int  # shortcut's modified time ≈ last opened
    shortcut: str  # the .lnk file itself
    is_network: bool


def recent_folder(api: FolderApi | None = None) -> Path | None:
    """The user's Recent folder (known-folder API first, %APPDATA% as fallback)."""
    if api is not None:
        resolved = api.known_folder_path(FOLDERID_RECENT)
        if resolved:
            return Path(resolved)
    appdata = os.environ.get("APPDATA")
    return Path(appdata, "Microsoft", "Windows", "Recent") if appdata else None


def read_recent(folder: Path, *, since_ms: int | None = None) -> list[RecentItem]:
    """Resolved Recent items, newest first. Unreadable or targetless shortcuts are skipped."""
    items: list[RecentItem] = []
    try:
        entries = list(os.scandir(folder))
    except OSError:
        return []
    for entry in entries:
        if not entry.name.lower().endswith(".lnk"):
            continue
        try:
            if not entry.is_file(follow_symlinks=False):
                continue
            opened = entry.stat(follow_symlinks=False).st_mtime_ns // 1_000_000
        except OSError:
            continue
        if since_ms is not None and opened < since_ms:
            continue
        data = read_head(entry.path, MAX_LNK_BYTES)
        link = parse_lnk(data) if data else None
        if link is None:
            continue
        target = link.target
        if target is None and link.id_list:
            target = resolve_id_list(link.id_list)  # Explorer-recorded items
        if not target:
            continue
        items.append(RecentItem(target, opened, entry.path, link.is_network))
    items.sort(key=lambda i: i.opened_ms, reverse=True)
    return items


def find_by_name(name: str, items: Iterable[RecentItem]) -> list[RecentItem]:
    """Recent items whose target file name is ``name`` (case-insensitive), newest first.

    Used to turn a document name seen in a window title into candidate full paths.
    More than one result means the name is ambiguous — the caller must not guess.
    """
    wanted = name.casefold()
    return [i for i in items if PureWindowsPath(i.target).name.casefold() == wanted]
