"""The file pipeline (spec §5.3 steps 5-8): a stable file event → one database write.

Called by the stability gate with each released observation. For a file that
exists now it gathers, in this order:

1. privacy and pause — an excluded path is never recorded; while paused nothing
   is recorded live (D14: the next rescan finds it later);
2. identity (M1.12) and metadata (M1.13) — if the file is already gone, nothing;
3. origins — Zone.Identifier (M1.16), screenshot context as of arrival (M1.19),
   EXIF capture time for images (M1.18); none of them for OneDrive online-only
   files (reading would download them);

then submits **one** write command: file record + event + origins in a single
transaction (step 8), with the file's first decision when ``attribute`` is given
(M3.11b, D37) and its search index row (M4.1, D39). A failed decision or index update is
logged and leaves the file recorded without it.

A file that is gone from its path is looked for by its ID first (``reconcile.py``, M6.1).
Windows reports a folder that is moved away or deleted as one path; ``rescan`` is asked to
look at the files that were in it.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import Future
from dataclasses import dataclass
from typing import Any, TypeVar

from sqlalchemy.orm import Session

from magnet.collectors.known_folders import WatchedFolder, first_look_began, watch_roots
from magnet.core.logging import Sensitive, correlation, get_logger
from magnet.core.observations import FileEventKind, FileObservation
from magnet.database.models import FileEventSource, FileEventType, OriginSource
from magnet.database.repositories import files as repo
from magnet.database.write_queue import WriteQueue
from magnet.engine.reconcile import Gone, Locate, Reconciler
from magnet.files.identity import FileIdentity, get_identity, path_of
from magnet.files.metadata import FileMetadata, read_metadata
from magnet.origin.exif import ExifInfo, read_exif
from magnet.origin.screenshot import ForegroundHistory, is_screenshot
from magnet.origin.zone_identifier import ZoneInfo, read_zone_identifier
from magnet.privacy.pause import PauseControl
from magnet.privacy.redaction import PrivacyFilter
from magnet.search import index

log = get_logger(__name__)
T = TypeVar("T")

_SOURCES = {
    "watcher": FileEventSource.WATCHER,
    "rescan": FileEventSource.RESCAN,
    "startup": FileEventSource.STARTUP,
    "baseline": FileEventSource.STARTUP,
    "reconcile": FileEventSource.RECONCILE,
}
_KINDS = {
    FileEventKind.CREATED: FileEventType.CREATED,
    FileEventKind.MODIFIED: FileEventType.MODIFIED,
}


@dataclass(slots=True)
class PipelineStats:
    recorded: int = 0
    deleted: int = 0
    moved: int = 0
    followed: int = 0  # reported as gone, but found in another place by its ID
    excluded: int = 0  # dropped by a path/extension exclusion
    paused: int = 0  # dropped while recording was paused
    vanished: int = 0  # gone before it could be read
    bursts: int = 0
    errors: int = 0
    decision_errors: int = 0  # the file was recorded, its decision failed
    index_errors: int = 0  # the file was recorded, its search index row was not updated


class FilePipeline:
    def __init__(
        self,
        queue: WriteQueue,
        privacy: PrivacyFilter,
        folders: Sequence[WatchedFolder],
        *,
        pause: PauseControl | None = None,
        history: ForegroundHistory | None = None,
        identity: Callable[[str], FileIdentity | None] = get_identity,
        metadata: Callable[[str], FileMetadata | None] = read_metadata,
        zone: Callable[[str], ZoneInfo | None] = read_zone_identifier,
        exif: Callable[[str], ExifInfo | None] = read_exif,
        locate: Locate = path_of,
        rescan: Callable[[str], object] | None = None,
        attribute: Callable[[Session, int], object] | None = None,
        first_look: Callable[[], Mapping[str, int]] = dict,
        stored: Callable[[int], object] = lambda _: None,
    ) -> None:
        self._queue = queue
        self._privacy = privacy
        self._folders = list(folders)
        self._pause = pause
        self._history = history
        self._identity = identity
        self._metadata = metadata
        self._zone = zone
        self._exif = exif
        self._attribute = attribute
        self._rescan = rescan
        self._first_look = first_look
        self._stored = stored  # told about each file that is recorded, after the commit
        self.reconciler = Reconciler(
            [str(f.path) for f in watch_roots(folders)], privacy, locate=locate
        )
        self.stats = PipelineStats()

    def handle(self, obs: FileObservation) -> Future[Any] | None:
        """Process one released observation. Never raises."""
        with correlation():
            try:
                return self._handle(obs)
            except Exception:
                self.stats.errors += 1
                log.exception("file pipeline failed", extra={"path": Sensitive(obs.path)})
                return None

    def _handle(self, obs: FileObservation) -> Future[Any] | None:
        if obs.kind is FileEventKind.BURST:
            self.stats.bursts += 1  # the rescan that follows records the result
            return None
        if self._pause is not None and self._pause.is_paused():
            self.stats.paused += 1
            return None
        source = _SOURCES.get(obs.source, FileEventSource.WATCHER)

        if obs.kind is FileEventKind.DELETED:
            if not self._privacy.path_allowed(obs.path):
                self.stats.excluded += 1
                return None
            path, ts = obs.path, obs.ts
            future = self._queue.submit(lambda s: self._gone(s, path, ts, source))
            future.add_done_callback(lambda f: self._tell(f, lambda gone: gone.followed))
            return future

        subject = obs.dest_path if obs.kind is FileEventKind.MOVED and obs.dest_path else obs.path
        if not self._privacy.path_allowed(subject):
            self.stats.excluded += 1
            if obs.kind is FileEventKind.MOVED and self._privacy.path_allowed(obs.path):
                # Moved *into* an excluded place: for Magnet it is gone.
                old, ts = obs.path, obs.ts
                return self._queue.submit(lambda s: repo.record_deleted(s, old, ts, source))
            return None

        facts = self._facts(obs, subject)
        if facts is None:
            self.stats.vanished += 1
            return None

        if obs.kind is FileEventKind.MOVED and obs.dest_path:
            self.stats.moved += 1
            old_path = obs.path

            def move(s: Session) -> int:
                file_id = repo.record_moved(s, old_path, facts, source)
                self._index(s, file_id)
                return file_id

            return self._then_tell(self._queue.submit(move))

        kind = _KINDS.get(obs.kind, FileEventType.CREATED)
        self.stats.recorded += 1

        def store(s: Session) -> int:
            file_id = repo.record_present(s, facts, kind, source)
            self._index(s, file_id)
            if self._attribute is not None:
                self._decide(s, file_id, self._attribute)
            return file_id

        return self._then_tell(self._queue.submit(store))

    def _then_tell(self, future: Future[int]) -> Future[int]:
        future.add_done_callback(lambda f: self._tell(f, lambda file_id: (file_id,)))
        return future

    def _tell(self, future: Future[T], files: Callable[[T], Iterable[int]]) -> None:
        if not future.cancelled() and future.exception() is None:
            for file_id in files(future.result()):
                self._stored(file_id)

    def _gone(self, s: Session, path: str, ts: int, source: FileEventSource) -> Gone:
        result = self.reconciler.gone(s, path, ts, source)
        for file_id in result.followed:
            self._index(s, file_id)
        self.stats.followed += len(result.followed)
        self.stats.deleted += result.missing
        if not result.known and self._rescan is not None and repo.any_present_in(s, path):
            self._rescan(path)
        return result

    def _index(self, s: Session, file_id: int) -> None:
        try:
            with s.begin_nested():
                index.update(s, file_id)
        except Exception:
            self.stats.index_errors += 1
            log.exception("search index update failed", extra={"file_id": file_id})

    def _decide(
        self, s: Session, file_id: int, attribute: Callable[[Session, int], object]
    ) -> None:
        try:
            with s.begin_nested():  # a failure undoes the decision only, not the file
                attribute(s, file_id)
        except Exception:
            self.stats.decision_errors += 1
            log.exception("attribution failed", extra={"file_id": file_id})

    def _was_there(self, path: str, created_ms: int | None) -> bool:
        """An old file that the user changed or moved before it was stored: the watcher saw
        it, but it is not new (D61)."""
        since = first_look_began(path, self._first_look())
        return since is not None and created_ms is not None and created_ms < since

    def _facts(self, obs: FileObservation, path: str) -> repo.FileFacts | None:
        meta = self._metadata(path)
        if meta is None:
            return None
        ident = self._identity(path)
        origins: list[repo.OriginData] = []
        exif_at: int | None = None
        if not meta.placeholder:
            zone = self._zone(path)
            if zone is not None:
                origins.append(
                    repo.OriginData(
                        OriginSource.ZONE_IDENTIFIER,
                        zone_id=zone.zone_id,
                        host_url=zone.host_url,
                        referrer_url=zone.referrer_url,
                        download_started_at=obs.ts if obs.temp_path else None,
                        raw=dict(zone.fields),
                    )
                )
            if meta.type.category == "image":
                info = self._exif(path)
                exif_at = info.capture_ms if info is not None else None
        if (
            self._history is not None
            # Not when it is saved again: editing it in the Snipping Tool replaced the
            # captured window with the tool's "Save As" dialog (found in M2.3).
            and obs.kind is FileEventKind.CREATED
            and obs.source == "watcher"  # live arrivals only: rescans have no live context
            and is_screenshot(path, self._folders)
        ):
            ctx = self._history.context_at(obs.ts)
            if ctx is not None:
                w = ctx.window
                origins.append(
                    repo.OriginData(
                        OriginSource.SCREENSHOT,
                        raw={
                            "process_name": w.process_name,
                            "exe_path": w.exe_path,
                            "window_title": w.window_title,
                            "window_since_ms": ctx.window_since_ms,
                            "context_at_ms": obs.ts,  # title retention ages from here
                            "tool": ctx.tool,
                        },
                    )
                )
        return repo.FileFacts(
            path=path,
            ts=obs.ts,
            size=meta.size,
            file_type=meta.type.category,
            fs_created_at=meta.created_ms,
            fs_modified_at=meta.modified_ms,
            exif_capture_at=exif_at,
            volume_serial=ident.volume_serial_for_db if ident else None,
            file_id_128=ident.file_id if ident else None,
            arrived_while_not_running=obs.source == "startup",
            baseline=obs.source == "baseline" or self._was_there(path, meta.created_ms),
            origins=tuple(origins),
        )
