"""Which folders Magnet watches (spec §5.3).

Defaults are the user's Desktop, Downloads, Pictures and Screenshots, resolved
through Windows' known-folder API so OneDrive-redirected locations work. More
folders can be added in settings. No user path is ever hardcoded.

``resolve_watched_folders`` returns one entry per configured folder (names
matter: files appearing in *Screenshots* get screenshot context, M1.19), while
``watch_roots`` drops folders nested inside another watched folder so the
recursive watcher (D1) never watches the same tree twice.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import Literal, Protocol

from magnet.core.logging import get_logger

log = get_logger(__name__)

KnownFolderName = Literal["desktop", "downloads", "pictures", "screenshots"]

# FOLDERID_* from KnownFolders.h
KNOWN_FOLDER_IDS: dict[KnownFolderName, str] = {
    "desktop": "B4BFCC3A-DB2C-424C-B029-7FE99A87C641",
    "downloads": "374DE290-123F-4565-9164-39C4925E467B",
    "pictures": "33E28130-4E1E-4676-835A-98395C3BC3BB",
    "screenshots": "B7BEDE81-DF94-4682-A7D8-57A52620B86F",
}
DEFAULT_KNOWN_FOLDERS: tuple[KnownFolderName, ...] = (
    "desktop",
    "downloads",
    "pictures",
    "screenshots",
)


class FolderApi(Protocol):
    """``win32.Win32FolderApi`` is the real one."""

    def known_folder_path(self, folder_id: str) -> str | None: ...


@dataclass(frozen=True, slots=True)
class WatchedFolder:
    name: str  # "desktop", …, or "extra" for folders from settings
    path: Path
    source: Literal["known", "settings"]
    exists: bool


def _key(path: Path | str) -> str:
    """Comparison key: case-insensitive, one separator style, no trailing separator."""
    return str(PureWindowsPath(path)).rstrip("\\").casefold()


def is_within(child: Path | str, parent: Path | str) -> bool:
    """True if ``child`` is ``parent`` or inside it (whole path components only)."""
    c, p = _key(child), _key(parent)
    return c == p or c.startswith(p + "\\")


def resolve_watched_folders(
    api: FolderApi,
    known: Sequence[KnownFolderName] = DEFAULT_KNOWN_FOLDERS,
    extra: Iterable[Path] = (),
) -> list[WatchedFolder]:
    """Resolve known folders through ``api`` and append extra folders. Duplicates dropped."""
    result: list[WatchedFolder] = []
    seen: set[str] = set()

    def add(name: str, path: Path, source: Literal["known", "settings"]) -> None:
        key = _key(path)
        if key in seen:
            return
        seen.add(key)
        result.append(WatchedFolder(name, path, source, path.is_dir()))

    for name in known:
        raw = api.known_folder_path(KNOWN_FOLDER_IDS[name])
        if not raw:
            log.warning("known folder could not be resolved", extra={"folder_name": name})
            continue
        add(name, Path(raw), "known")
    for path in extra:
        add("extra", Path(path), "settings")
    return result


def watch_roots(folders: Iterable[WatchedFolder]) -> list[WatchedFolder]:
    """Existing folders to watch recursively, without any folder nested in another."""
    present = [f for f in folders if f.exists]
    return [
        f
        for f in present
        if not any(other is not f and is_within(f.path, other.path) for other in present)
    ]


def folder_for(path: Path | str, folders: Iterable[WatchedFolder]) -> WatchedFolder | None:
    """The most specific watched folder containing ``path`` (Screenshots beats Pictures)."""
    best: WatchedFolder | None = None
    for f in folders:
        if is_within(path, f.path) and (best is None or len(_key(f.path)) > len(_key(best.path))):
            best = f
    return best


def first_look_began(path: str, looks: Mapping[str, int]) -> int | None:
    """``looks``: folders whose first look is not finished, and when it began."""
    return next((since for folder, since in looks.items() if is_within(path, folder)), None)
