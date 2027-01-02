"""May Magnet read the text of this file? (D65, roadmap M7.2, rules P1 to P3)

Nobody is asked about a file: the user turns on folders, and everything else is off.

- The deepest folder that was named decides, so a subfolder can be left out.
- Exclusions and a pause come first. Files that are only in the cloud are left alone.
- Only kinds of files Magnet can read, and none that look like a list of passwords.
- A link must not lead out: the file's real place has to be allowed too.

In doubt the answer is no. Whoever reads a file asks ``TextAccess.refusal`` right before
opening it, each time: a file that was moved follows the rules of its new folder.
"""

from __future__ import annotations

import json
import os
import re
import unicodedata
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path, PureWindowsPath

from sqlalchemy.orm import Session

from magnet.core.errors import MagnetError
from magnet.core.logging import get_logger
from magnet.database.models import SettingRow
from magnet.database.repositories.exclusions import load_exclusion_set
from magnet.files.identity import real_path
from magnet.files.metadata import is_placeholder
from magnet.privacy.pause import PauseControl
from magnet.privacy.redaction import PrivacyFilter
from magnet.projects.folders import absolute, existing_folder

log = get_logger(__name__)

FOLDERS_KEY = "text.folders"


class Refusal(StrEnum):
    PAUSED = "paused"
    EXCLUDED = "excluded"
    FOLDER_OFF = "folder_off"
    KIND = "kind"  # nothing Magnet can read
    SENSITIVE = "sensitive"  # by its name, a place for passwords or keys
    CLOUD = "cloud"
    GONE = "gone"  # or not a file, or Windows does not let us look
    LINK = "link"  # its real place is not allowed


class TextKind(StrEnum):
    PDF = "pdf"
    OFFICE = "office"
    PLAIN = "plain"
    PICTURE = "picture"


_ENDINGS = {
    TextKind.PDF: (".pdf",),
    TextKind.OFFICE: (".docx", ".xlsx", ".pptx"),
    # Not code, JSON, logs or settings: that is where keys and tokens are.
    TextKind.PLAIN: (".txt", ".md", ".csv", ".tsv"),
    TextKind.PICTURE: (".png", ".jpg", ".jpeg", ".bmp", ".gif", ".tif", ".tiff", ".webp"),
}
_KIND = {ending: kind for kind, endings in _ENDINGS.items() for ending in endings}

# Exported passwords are ordinary .csv and .txt files. Compared without accents.
# "login" alone is no sign: that is what a picture of a login page is called.
_SECRET = re.compile(
    r"\b(pass ?(words?|wd|phrases?|codes?)|mots? de passe|mdp|credentials?|identifiants|logins"
    r"|(private|secret|api|recovery) keys?|cles? (privee|secrete|api)s?|seed phrases?"
    r"|(recovery|backup) codes?|codes? de (secours|recuperation))\b"
)


def kind_of(path: str) -> TextKind | None:
    name = PureWindowsPath(path).name
    if name.startswith("~$"):  # Office's note that a document is open
        return None
    return _KIND.get(PureWindowsPath(name).suffix.casefold())


def looks_secret(path: str) -> bool:
    """``.env``, ``.ssh\\...``, ``Chrome Passwords.csv``."""
    parts = PureWindowsPath(path).parts
    if any(p.startswith(".") for p in parts):
        return True
    plain = unicodedata.normalize("NFKD", parts[-1].casefold() if parts else "")
    words = re.sub(r"[\W_]+", " ", "".join(c for c in plain if not unicodedata.combining(c)))
    return _SECRET.search(words) is not None


# ------------------------------------------------------------------ the folders


def _key(path: str) -> str:
    return path.replace("/", "\\").rstrip("\\").casefold()


def _inside(key: str, folder: str) -> bool:
    return key == folder or key.startswith(folder + "\\")


@dataclass(frozen=True, slots=True)
class TextFolder:
    path: str
    on: bool  # False: a subfolder left out of one that is on


def _stored(session: Session) -> list[TextFolder]:
    row = session.get(SettingRow, FOLDERS_KEY)
    if row is None:
        return []
    try:
        found = [TextFolder(path, on) for path, on in json.loads(row.value_json)]
        if not all(isinstance(f.path, str) and isinstance(f.on, bool) for f in found):
            raise TypeError("bad field types")
    except (ValueError, TypeError) as exc:
        raise MagnetError("the list of folders to read text in is damaged") from exc
    return found


def _store(session: Session, folders: Iterable[TextFolder]) -> None:
    data = sorted(([f.path, f.on] for f in folders), key=lambda x: _key(str(x[0])))
    session.merge(SettingRow(key=FOLDERS_KEY, value_json=json.dumps(data, ensure_ascii=False)))


def folders(session: Session) -> list[TextFolder]:
    """What the user chose. A damaged list means that no folder is on."""
    try:
        return _stored(session)
    except MagnetError:
        log.error("text folders unreadable; reading no text")
        return []


def _chosen(key: str, rules: Mapping[str, bool]) -> bool:
    """What the deepest of the named folders around ``key`` says."""
    around = [folder for folder in rules if _inside(key, folder)]
    return bool(around) and rules[max(around, key=len)]


def _not_the_users(path: str) -> bool:
    """Too much at once (all of ``C:\\Users\\me``), or folders of Windows and of programs."""
    names = ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramData")
    of_programs = [os.environ.get(n) for n in (*names, "LOCALAPPDATA", "APPDATA")]
    key = _key(path)
    return _inside(_key(str(Path.home())), key) or any(
        _inside(key, _key(p)) or _inside(_key(p), key) for p in of_programs if p
    )


def turn_on(session: Session, text: str) -> str:
    """Returns the folder as it was understood. Subfolders that were left out stay out."""
    path = existing_folder(text)
    for place in {path, real_path(path) or path}:
        if _not_the_users(place):
            raise MagnetError(f"{path} holds more than your documents; use a folder inside it")
        if looks_secret(place + "\\x"):
            raise MagnetError(f"{path} is a hidden folder; Magnet reads no text there")
        if load_exclusion_set(session).folder_excluded(place):
            raise MagnetError(f"{path} is excluded; Magnet reads nothing there")
    others = [f for f in _stored(session) if _key(f.path) != _key(path)]
    if not _chosen(_key(path), {_key(f.path): f.on for f in others}):
        others.append(TextFolder(path, True))
    _store(session, others)
    return path


def turn_off(session: Session, text: str) -> str:
    """Nothing in this folder is read any more, also if the folder around it stays on."""
    if not text.strip():
        raise MagnetError("which folder?")
    path = absolute(text.strip().strip('"'))  # it may be gone
    stored = _stored(session)
    others = [f for f in stored if not _inside(_key(f.path), _key(path))]
    if _chosen(_key(path), {_key(f.path): f.on for f in others}):
        others.append(TextFolder(path, False))
    elif not any(f.on for f in stored if f not in others):
        raise MagnetError(f"Magnet reads no text in {path}")
    _store(session, others)
    return path


def turn_all_off(session: Session) -> None:
    """Also the way out of a damaged list."""
    row = session.get(SettingRow, FOLDERS_KEY)
    if row is not None:
        session.delete(row)


# ------------------------------------------------------------------ the question


class TextAccess:
    """Safe to share between threads: ``update`` swaps one complete set of rules."""

    def __init__(
        self,
        privacy: PrivacyFilter,
        pause: PauseControl,
        folders: Iterable[TextFolder] = (),
        real: Callable[[str], str | None] = real_path,
    ) -> None:
        self._privacy = privacy
        self._pause = pause
        self._real = real
        self._rules: Mapping[str, bool] = {}
        self._known: tuple[object, object, dict[str, bool]] = (None, None, {})
        self.update(folders)

    def update(self, folders: Iterable[TextFolder]) -> None:
        rules: dict[str, bool] = {}
        for f in folders:
            # By both names, for a folder that is itself a link. "Off" wins.
            for place in {_key(f.path), _key(self._real(f.path) or f.path)}:
                rules[place] = f.on and rules.get(place, True)
        if rules != self._rules:
            self._rules = rules

    def folders_on(self) -> tuple[str, ...]:
        """In small letters, by both names for a link. A subfolder can still be off."""
        return tuple(folder for folder, on in self._rules.items() if on)

    @property
    def rules(self) -> object:
        """Not equal to what it was as soon as a folder or an exclusion changes."""
        return self._rules, self._privacy.exclusions

    def allowed(self, path: str) -> bool:
        """Do the rules let Magnet read this path? For text that it has read already: a
        pause, or a file that is not there now, is no reason to forget it.

        Asked for every text in each sweep, so answers are kept until a rule changes."""
        rules, exclusions = self._rules, self._privacy.exclusions
        of_rules, of_exclusions, answers = self._known
        if of_rules is not rules or of_exclusions is not exclusions:
            answers = {}
            self._known = (rules, exclusions, answers)
        if (answer := answers.get(path)) is None:
            answer = answers[path] = self._by_name(path) is None
        return answer

    def refusal(self, path: str) -> Refusal | None:
        """Why the text of this file must not be read. None: it may be read now."""
        if self._pause.is_paused():
            return Refusal.PAUSED
        if (by_name := self._by_name(path)) is not None:
            return by_name
        try:
            attributes = int(getattr(Path(path).stat(), "st_file_attributes", 0))
            if not Path(path).is_file():
                return Refusal.GONE
        except OSError:
            return Refusal.GONE
        if is_placeholder(attributes):
            return Refusal.CLOUD
        real = self._real(path)
        if real is None:
            return Refusal.GONE
        if _key(real) != _key(path) and self._by_name(real) is not None:
            return Refusal.LINK
        return None

    def _by_name(self, path: str) -> Refusal | None:
        """The rules that need no look at the disk, so an excluded file is never touched."""
        pure = PureWindowsPath(path)
        if not self._privacy.path_allowed(path):
            return Refusal.EXCLUDED
        plain = pure.is_absolute() and ".." not in pure.parts and ":" not in path[2:]
        if not plain or not _chosen(_key(path), self._rules):
            return Refusal.FOLDER_OFF
        if looks_secret(path):
            return Refusal.SENSITIVE
        return Refusal.KIND if kind_of(path) is None else None
