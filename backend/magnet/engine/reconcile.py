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

Files that are already marked missing are looked for again at each start and once a day
(M6.2): one can turn up in a project folder that nobody watches, or in one that was not a
project's folder when the file went there.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import PureWindowsPath

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from magnet.collectors.downloads import is_temp_name
from magnet.collectors.file_watcher import DEFAULT_SKIP_DIRS, IGNORED_NAMES
from magnet.collectors.known_folders import is_within
from magnet.database.models import FileEventSource, FileRow, FileStatus, ProjectPathRow
from magnet.database.repositories import files as repo
from magnet.files.identity import path_of, real_path, volume_serial_from_db
from magnet.privacy.redaction import PrivacyFilter

_SKIP = frozenset(name.casefold() for name in DEFAULT_SKIP_DIRS)

Locate = Callable[[int, bytes, str], str | None]  # volume serial, file ID, where it was


def project_paths(session: Session) -> list[str]:
    """The folders of all registered projects."""
    return list(session.scalars(select(ProjectPathRow.path).order_by(ProjectPathRow.id)))


@dataclass(frozen=True, slots=True)
class Gone:
    """What became of the files at a path that was reported as gone."""

    known: bool  # False: no file was recorded as present there
    followed: tuple[int, ...] = ()  # found in another place
    missing: int = 0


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

    def gone(self, session: Session, path: str, ts: int, source: FileEventSource) -> Gone:
        """``path`` was reported as gone: follow its file, or mark it missing."""
        followed, missing = [], 0
        rows = repo.present_at(session, path)
        for row in rows:
            identity = (row.volume_serial, row.file_id_128, row.current_path)
            place = self._find(*identity, lambda: project_paths(session))
            if place is None:
                repo.mark_missing(session, row, ts, source)
                missing += 1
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
        return Gone(bool(rows), tuple(followed), missing)

    def found_again(self, db: Engine) -> list[str]:
        """Where files that are not present are now, if Magnet follows that place. Also
        those that probably moved to another drive (``moved.py``): the ID is certain.

        Reads what it needs first: nothing stays open during the thousands of lookups.
        """
        with Session(db) as session:
            rows = session.execute(
                select(FileRow.volume_serial, FileRow.file_id_128, FileRow.current_path).where(
                    FileRow.status != FileStatus.PRESENT, FileRow.file_id_128.is_not(None)
                )
            ).all()
            projects = project_paths(session)
        places = (self._find(*row, lambda: projects) for row in rows)
        return [place for place in places if place is not None]

    def _find(
        self,
        volume_serial: int | None,
        file_id: bytes | None,
        last_path: str,
        projects: Callable[[], Sequence[str]],
    ) -> str | None:
        if volume_serial is None or file_id is None:
            return None  # its identity could not be read when it was recorded
        found = self._locate(volume_serial_from_db(volume_serial), file_id, last_path)
        if found is None:
            return None
        for folders in (lambda: self._watched, projects):
            inside = self._below(found, folders())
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
