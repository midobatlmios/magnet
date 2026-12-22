"""The privacy gate every context observation passes before it is queued for storage.

``PrivacyFilter.apply`` returns what may be stored:

- not excluded → the observation unchanged;
- excluded app or sensitive title → ``stripped()``: only time, event and idle flag,
  marked ``excluded`` (spec §5.2 "excluded app active").

The active ``ExclusionSet`` can be swapped at runtime (e.g. after the user edits
exclusions); the swap is a single reference assignment, so readers on other
threads always see one complete set.
"""

from __future__ import annotations

from magnet.core.observations import WindowObservation
from magnet.privacy.exclusions import ExclusionSet


class PrivacyFilter:
    def __init__(self, exclusions: ExclusionSet) -> None:
        self._exclusions = exclusions

    @property
    def exclusions(self) -> ExclusionSet:
        return self._exclusions

    def update(self, exclusions: ExclusionSet) -> None:
        self._exclusions = exclusions

    def apply(self, obs: WindowObservation) -> WindowObservation:
        ex = self._exclusions
        if obs.excluded or ex.window_excluded(obs.process_name, obs.exe_path, obs.window_title):
            return obs.stripped()
        return obs

    def folder_allowed(self, path: str) -> bool:
        """For scans: False if there is no need to look into this folder at all."""
        return not self._exclusions.folder_excluded(path)

    def path_allowed(self, path: str) -> bool:
        """For the file watcher: False if the path must not be recorded at all."""
        return not self._exclusions.path_excluded(path)
