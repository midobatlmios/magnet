"""Files that probably moved to another drive (spec §5.4, M6.3, D58).

For Windows, a move to another drive is a copy and a delete. The file there has a new ID,
so ``reconcile.py`` cannot follow it. What stays the same is its content and the time it was
last modified: Explorer, ``robocopy`` and ``mv`` all keep that time.

So a missing file and a present one belong together if they are on different drives, have
the same hash, size and modified time, and the present one came to Magnet later. Two copies
of a common file, such as a licence text, rarely have the same time as well.

This is never certain: the user can have made the copy long before deleting the original.
Therefore the two records stay apart. The missing one becomes ``moved_probable`` and points
to the other; its decision and answers stay its own, and no "moved" event is written.

**When in doubt, nothing.** If several files fit, the one whose path ends most alike is
taken, which also sorts out a whole folder with equal files in it. If two fit equally well,
the file stays missing.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Hashable, Iterable
from dataclasses import dataclass
from pathlib import PureWindowsPath

from sqlalchemy import Engine, and_, func, select
from sqlalchemy.orm import Session, aliased

from magnet.core.clock import Clock
from magnet.core.logging import get_logger
from magnet.database.models import FileRow, FileStatus
from magnet.database.repositories import files as repo
from magnet.database.write_queue import WriteQueue
from magnet.privacy.pause import PauseControl
from magnet.privacy.redaction import PrivacyFilter

log = get_logger(__name__)

SAME_TIME_MS = 2_000  # FAT keeps modified times in steps of two seconds
SETTLED_MS = 60_000  # a folder that is being moved arrives and leaves file by file
UNREAD_MS = 24 * 3_600_000  # how long a new file without a hash can hold up a match


@dataclass(frozen=True, slots=True)
class Fit:
    """A missing file, and a present one that could be the same."""

    old: int
    new: int
    alike: int  # how many parts at the end of their paths are the same


class MoveMatcher:
    def __init__(
        self,
        db: Engine,
        queue: WriteQueue,
        privacy: PrivacyFilter,
        clock: Clock,
        *,
        pause: PauseControl | None = None,
    ) -> None:
        self._db = db
        self._queue = queue
        self._privacy = privacy
        self._clock = clock
        self._pause = pause
        self.matched = 0

    def run(self) -> int:
        """Match what can be matched now. Returns how many files that were."""
        if self._pause is not None and self._pause.is_paused():
            return 0
        with Session(self._db) as session:
            fits = _fits(session, self._clock.now_ms(), self._privacy.path_allowed)
        pairs = [(f.old, f.new) for f in clear(fits)]
        if not pairs:
            return 0
        matched = self._queue.call(lambda session: repo.mark_moved(session, pairs))
        self.matched += matched
        log.info("files probably moved to another drive", extra={"files": matched})
        return matched


def clear(fits: Iterable[Fit]) -> list[Fit]:
    """The pairs in which each file is the only best one for the other."""
    fits = list(fits)
    best_new = _only_best(fits, lambda f: f.old)
    best_old = _only_best(fits, lambda f: f.new)
    return [f for f in fits if best_new[f.old] is f and best_old[f.new] is f]


def _only_best(fits: list[Fit], key: Callable[[Fit], Hashable]) -> dict[Hashable, Fit | None]:
    """For each file the fit with the most alike path, or None if two are equally good."""
    of_file: dict[Hashable, list[Fit]] = defaultdict(list)
    for fit in fits:
        of_file[key(fit)].append(fit)
    best: dict[Hashable, Fit | None] = {}
    for file, group in of_file.items():
        most = max(f.alike for f in group)
        first, *others = [f for f in group if f.alike == most]
        best[file] = None if others else first
    return best


def _fits(session: Session, now: int, allowed: Callable[[str], bool]) -> list[Fit]:
    old, new, taken = aliased(FileRow), aliased(FileRow), aliased(FileRow)
    rows = session.execute(
        select(
            old.id.label("old"),
            old.current_path.label("old_path"),
            old.volume_serial.label("old_volume"),
            old.size,
            new.id.label("new"),
            new.current_path.label("new_path"),
            new.volume_serial.label("new_volume"),
            new.original_name,
        )
        .join(
            new,
            and_(
                new.status == FileStatus.PRESENT,
                new.sha256 == old.sha256,
                new.hash_kind == old.hash_kind,
                new.size == old.size,
                new.volume_serial.is_distinct_from(old.volume_serial),
                new.first_seen_at > old.first_seen_at,
                func.abs(new.fs_modified_at - old.fs_modified_at) <= SAME_TIME_MS,
            ),
        )
        .where(
            old.status == FileStatus.MISSING,
            old.sha256.is_not(None),
            old.last_seen_at <= now - SETTLED_MS,
            ~select(taken.id).where(taken.moved_to_id == new.id).exists(),
        )
    ).all()
    if not rows:
        return []
    # A file that is not read yet may fit better: then the match waits for its hash.
    unread = set(
        session.scalars(
            select(FileRow.size).where(
                FileRow.status == FileStatus.PRESENT,
                FileRow.sha256.is_(None),
                FileRow.first_seen_at > now - UNREAD_MS,
            )
        )
    )
    return [
        Fit(r.old, r.new, _alike(r.old_path, r.new_path, r.original_name))
        for r in rows
        if r.size not in unread
        and _other_drive(r.old_path, r.old_volume, r.new_path, r.new_volume)
        and allowed(r.new_path)
    ]


def _other_drive(old: str, old_volume: int | None, new: str, new_volume: int | None) -> bool:
    """By the serial numbers; by the drive letters if Windows did not give one of them."""
    if old_volume is not None and new_volume is not None:
        return old_volume != new_volume
    return PureWindowsPath(old).drive.casefold() != PureWindowsPath(new).drive.casefold()


def _alike(old: str, new: str, arrived_as: str) -> int:
    """How many parts at the end of both paths are the same. A file that was renamed after
    it arrived counts by the name it had then."""
    old_parts = [p.casefold() for p in PureWindowsPath(old).parts[1:]]
    new_parts = [p.casefold() for p in PureWindowsPath(new).parts[1:]]
    same = 0
    for a, b in zip(reversed(old_parts), reversed(new_parts), strict=False):
        if a != b:
            break
        same += 1
    return max(same, int(old_parts[-1:] == [arrived_as.casefold()]))
