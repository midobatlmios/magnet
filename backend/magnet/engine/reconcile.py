"""Path reconciliation: where is a file that is gone from its path? (spec §5.4, M6.1)

The live watcher reports a rename or move inside one watched folder. Everything else
looks like a deletion: a move from Downloads into a project, a move made while Magnet
was off or lost in a burst. So before a file is marked missing, Windows is asked where
the file with its ID is now (``files/identity.py`` ``path_of``). If it is in a place
Magnet follows, that is a move, and the record keeps its history, decision and answers.

Places Magnet follows are the watched folders and the folders of registered projects,
without excluded and skipped folders. A file found anywhere else, such as the Recycle
Bin, is marked missing, and where it went is neither stored nor logged. The folders in
which Magnet only *looks for* projects do not count: that can be the whole home folder.

This runs inside the write command, so it judges the record as it is at that moment. One
lookup takes under a millisecond and opens the file for its attributes only.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from pathlib import PureWindowsPath

from sqlalchemy import select
from sqlalchemy.orm import Session

from magnet.collectors.downloads import is_temp_name
from magnet.collectors.file_watcher import DEFAULT_SKIP_DIRS, IGNORED_NAMES
from magnet.collectors.known_folders import is_within
from magnet.database.models import FileEventSource, FileRow, ProjectPathRow
from magnet.database.repositories import files as repo
from magnet.files.identity import path_of, real_path, volume_serial_from_db
from magnet.privacy.redaction import PrivacyFilter

_SKIP = frozenset(name.casefold() for name in DEFAULT_SKIP_DIRS)

Locate = Callable[[int, bytes, str], str | None]  # volume serial, file ID, where it was


def project_paths(session: Session) -> list[str]:
    """The folders of all registered projects."""
    return list(session.scalars(select(ProjectPathRow.path).order_by(ProjectPathRow.id)))


class Reconciler:
    def __init__(
        self,
        watched: Iterable[str],
        privacy: PrivacyFilter,
        *,
        locate: Locate = path_of,
        real: Callable[[str], str | None] = real_path,
    ) -> None:
        self._watched = list(watched)
        self._privacy = privacy
        self._locate = locate
        self._real = real

    def gone(self, session: Session, path: str, ts: int, source: FileEventSource) -> list[int]:
        """``path`` was reported as gone: follow its file, or mark it missing.

        Returns the files that were found in another place.
        """
        followed = []
        for row in repo.present_at(session, path):
            place = self._find(session, row)
            if place is None:
                repo.mark_missing(session, row, ts, source)
            elif repo.path_key(place) != row.path_key:
                facts = repo.FileFacts(
                    path=place,
                    ts=ts,
                    volume_serial=row.volume_serial,
                    file_id_128=row.file_id_128,
                )
                repo.record_moved(session, row.current_path, facts, FileEventSource.RECONCILE)
                followed.append(row.id)
            # else: it is still there. The report was about a file it has replaced, or is old.
        return followed

    def _find(self, session: Session, row: FileRow) -> str | None:
        if row.volume_serial is None or row.file_id_128 is None:
            return None  # its identity could not be read when it was recorded
        serial = volume_serial_from_db(row.volume_serial)
        found = self._locate(serial, row.file_id_128, row.current_path)
        if found is None:
            return None
        for folders in (self._watched, project_paths(session)):
            inside = self._below(found, folders)
            if inside is not None:  # a watched folder decides, also for a project in it
                return self._if_followed(*inside)
        return None

    def _below(self, found: str, folders: Sequence[str]) -> tuple[str, str] | None:
        """The folder that holds ``found``, and ``found`` written as below that folder.

        Windows answers with the real path. A folder reached through a junction is
        recorded under the name the user gave, so its files must be too.
        """
        for folder in folders:
            if is_within(found, folder):
                return folder, found
        for folder in folders:
            real = self._real(folder)
            if real is not None and is_within(found, real):
                rest = PureWindowsPath(found).parts[len(PureWindowsPath(real).parts) :]
                return folder, str(PureWindowsPath(folder, *rest))
        return None

    def _if_followed(self, folder: str, path: str) -> str | None:
        """``path``, unless Magnet leaves such files out (as the watcher and scans do)."""
        *folders, name = PureWindowsPath(path).parts[len(PureWindowsPath(folder).parts) :]
        if name.casefold() in IGNORED_NAMES or is_temp_name(path):
            return None
        if _SKIP.intersection(f.casefold() for f in folders):
            return None
        return path if self._privacy.path_allowed(path) else None
