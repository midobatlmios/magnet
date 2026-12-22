"""How a search query is read (spec §7, roadmap M4.3, D41).

``parse`` turns "PDFs from last week project:STM" into filters (type, dates, project) and
the words that are left. Like the dates it works on text only: which project "STM" is, and
which files match, is for the query itself (``search/query.py``, M4.4).

The words of a language are in its ``Vocabulary``; the names of apps are the same in every
language and are in ``APPS``. How a query is read:

- a type or a source is a word of the table ("PDFs", "downloads");
- ``project:`` takes the name of a project of the registry, a name in double quotes, or
  the next word;
- "from" needs something that looks like a website, "in" needs an app of the table;
- words in double quotes are only text, and so is everything else that is left;
- joining words and signs that are left ("from", "files", "-") are not searched: leaving
  one out can only show more files, while searching for it would hide most of them.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date

from magnet.files.filetypes import EXTENSION_CATEGORY
from magnet.search import dates
from magnet.search.text import WORD_END, WORD_START, any_of, inside, quoted_spans

SCREENSHOT = "screenshot"  # the only type that is not a category of files/filetypes.py

# ------------------------------------------------------------------ what a query becomes


@dataclass(frozen=True, slots=True)
class DateFilter:
    period: dates.Period


@dataclass(frozen=True, slots=True)
class TypeFilter:
    type: str  # a category of files/filetypes.py, or SCREENSHOT


@dataclass(frozen=True, slots=True)
class DownloadFilter:
    """Files that came from the internet."""


@dataclass(frozen=True, slots=True)
class DomainFilter:
    domain: str  # as in the search index: lower case, without "www."


@dataclass(frozen=True, slots=True)
class AppFilter:
    name: str  # as in the table of apps
    processes: tuple[str, ...]  # lower case


@dataclass(frozen=True, slots=True)
class ProjectFilter:
    name: str  # as typed: a name or an alias, perhaps of no project at all


Filter = DateFilter | TypeFilter | DownloadFilter | DomainFilter | AppFilter | ProjectFilter


@dataclass(frozen=True, slots=True)
class Match:
    start: int  # text[start:end] is what was read as the filter
    end: int
    filter: Filter


@dataclass(frozen=True, slots=True)
class ParsedQuery:
    text: str
    matches: tuple[Match, ...]  # in the order of the text, never overlapping
    words: tuple[str, ...]  # to search as text; a quoted part is one entry

    @property
    def filters(self) -> tuple[Filter, ...]:
        return tuple(m.filter for m in self.matches)


# ------------------------------------------------------------------ the tables


@dataclass(frozen=True, eq=False)
class Vocabulary:
    """The words of one language, in lower case."""

    dates: dates.Language
    types: Mapping[str, str]
    downloads: tuple[str, ...]
    from_site: tuple[str, ...]  # come before a website
    in_app: tuple[str, ...]  # come before an app
    project: tuple[str, ...]  # come before a colon and a project
    joining: frozenset[str]  # not searched


ENGLISH = Vocabulary(
    dates=dates.ENGLISH,
    # "image" or "document" alone is too often part of a name; "code" is a type in spec §7.
    types={
        "screenshots": SCREENSHOT, "screenshot": SCREENSHOT,
        "pdfs": "pdf", "pdf": "pdf", "pdf files": "pdf",
        "images": "image", "image files": "image", "pictures": "image", "photos": "image",
        "documents": "document",
        "spreadsheets": "spreadsheet",
        "presentations": "presentation",
        "archives": "archive", "zips": "archive", "zip files": "archive",
        "videos": "video", "video files": "video",
        "audio files": "audio",
        "code": "code", "code files": "code",
        "design files": "design",
        "fonts": "font", "font files": "font",
    },
    downloads=("downloads", "downloaded", "downloaded files"),
    from_site=("from",),
    in_app=("in", "while in", "using", "while using"),
    project=("project",),
    joining=frozenset({
        "a", "all", "an", "and", "during", "file", "files", "from", "in", "my", "of", "on",
        "or", "the", "using", "while", "with",
    }),
)  # fmt: skip

# What people call an app → its processes. Other apps can be passed to ``parse``.
APPS: Mapping[str, tuple[str, ...]] = {
    # design and media
    "photoshop": ("photoshop.exe",),
    "illustrator": ("illustrator.exe",),
    "indesign": ("indesign.exe",),
    "premiere": ("adobe premiere pro.exe",),
    "after effects": ("afterfx.exe",),
    "figma": ("figma.exe",),
    "blender": ("blender.exe",),
    "paint": ("mspaint.exe",),
    "spotify": ("spotify.exe",),
    "vlc": ("vlc.exe",),
    # code
    "vs code": ("code.exe", "code - insiders.exe"),
    "vscode": ("code.exe", "code - insiders.exe"),
    "visual studio code": ("code.exe", "code - insiders.exe"),
    "visual studio": ("devenv.exe",),
    "cursor": ("cursor.exe",),
    "intellij": ("idea64.exe",),
    "intellij idea": ("idea64.exe",),
    "pycharm": ("pycharm64.exe",),
    "webstorm": ("webstorm64.exe",),
    "phpstorm": ("phpstorm64.exe",),
    "android studio": ("studio64.exe",),
    "notepad++": ("notepad++.exe",),
    "terminal": ("windowsterminal.exe",),
    "windows terminal": ("windowsterminal.exe",),
    # office and notes
    "word": ("winword.exe",),
    "excel": ("excel.exe",),
    "powerpoint": ("powerpnt.exe",),
    "onenote": ("onenote.exe",),
    "outlook": ("outlook.exe", "olk.exe"),
    "acrobat": ("acrobat.exe", "acrord32.exe"),
    "notepad": ("notepad.exe",),
    "obsidian": ("obsidian.exe",),
    # web and chat
    "firefox": ("firefox.exe",),
    "chrome": ("chrome.exe",),
    "edge": ("msedge.exe",),
    "brave": ("brave.exe",),
    "opera": ("opera.exe",),
    "teams": ("ms-teams.exe", "teams.exe"),
    "slack": ("slack.exe",),
    "discord": ("discord.exe",),
    "claude": ("claude.exe",),
    "chatgpt": ("chatgpt.exe",),
    # Windows
    "explorer": ("explorer.exe",),
    "file explorer": ("explorer.exe",),
}

_APP_NAMES = {process: name for name, ps in reversed(list(APPS.items())) for process in ps}


def app_name(process: str) -> str:
    """What people call it: the first name in ``APPS``, else the name of the program."""
    process = process.casefold()
    return _APP_NAMES.get(process, process.removesuffix(".exe"))


def app_label(name: str) -> str:
    """An ``app_name`` as it is written: VS Code, Firefox."""
    return " ".join(w.upper() if len(w) < 3 else w[:1].upper() + w[1:] for w in name.split())


# "from report.pdf" is a file, but these extensions are also common ends of websites.
_SITE_ENDINGS = frozenset({"ai", "rs", "sh"})

# ------------------------------------------------------------------ reading a query

_WORD = re.compile(r'"(?P<quoted>[^"]*)"|[^\s"]+')


def _patterns(
    vocabulary: Vocabulary, apps: Mapping[str, tuple[str, ...]], projects: Iterable[str]
) -> list[re.Pattern[str]]:
    # A name of one word needs no help. "(?!)" matches nothing.
    long_names = any_of(p for p in projects if len(p.split()) > 1) or "(?!)"
    bodies = [
        f"(?P<type>{any_of(vocabulary.types)})",
        f"(?P<download>{any_of(vocabulary.downloads)})",
        rf"(?:{any_of(vocabulary.from_site)})\s+(?P<site>[\w.-]+\.[^\W\d_]{{2,}})",
        rf"(?:{any_of(vocabulary.project)}):\s*"
        rf'(?:"(?P<quoted>[^"]+)"|(?P<known>{long_names})|(?P<project>[^\s"]+?))',
    ]
    if apps:
        bodies.append(rf"(?:{any_of(vocabulary.in_app)})\s+(?P<app>{any_of(apps)})")
    return [re.compile(body + WORD_END, re.IGNORECASE) for body in bodies]


def _site(text: str) -> DomainFilter | None:
    labels = text.casefold().removeprefix("www.").split(".")
    ending = labels[-1]
    if len(labels) < 2 or not all(labels):
        return None
    if ending in EXTENSION_CATEGORY and ending not in _SITE_ENDINGS:
        return None
    return DomainFilter(".".join(labels))


def _filter(
    match: re.Match[str], vocabulary: Vocabulary, apps: Mapping[str, tuple[str, ...]]
) -> Filter | None:
    """What the match means, or None if it is only text after all."""
    ((kind, value),) = ((k, v) for k, v in match.groupdict().items() if v is not None)
    key = " ".join(value.casefold().split())
    if kind == "type":
        # A letter can only look the same to the pattern (Turkish i): then it is text.
        return TypeFilter(vocabulary.types[key]) if key in vocabulary.types else None
    if kind == "app":
        return AppFilter(key, apps[key]) if key in apps else None
    if kind == "download":
        return DownloadFilter()
    if kind == "site":
        return _site(value)
    name = " ".join(value.split())
    return ProjectFilter(name) if name else None


def _words(text: str, matches: list[Match], vocabulary: Vocabulary) -> tuple[str, ...]:
    rest = list(text)
    for m in matches:
        rest[m.start : m.end] = " " * (m.end - m.start)
    kept: list[str] = []
    joining: list[str] = []
    for word in _WORD.finditer("".join(rest)):
        if word["quoted"] is not None:
            kept.append(word["quoted"].strip())
            continue
        plain = word[0].lstrip(",;:!?(").rstrip(",;:!?).")
        searched = any(map(str.isalnum, plain)) and plain.casefold() not in vocabulary.joining
        (kept if searched else joining).append(plain)
    words = tuple(w for w in kept if w)
    # Nothing else at all: then the joining words are what was meant.
    return words if words or matches else tuple(w for w in joining if w)


def parse(
    text: str,
    today: date,
    vocabulary: Vocabulary = ENGLISH,
    apps: Mapping[str, tuple[str, ...]] = APPS,
    projects: Iterable[str] = (),
) -> ParsedQuery:
    """Read a query. The names in ``apps`` are in lower case. ``projects`` are names that
    need no quotes after ``project:``, whatever spaces they have."""
    found = [
        Match(d.start, d.end, DateFilter(d.period))
        for d in dates.find_dates(text, today, vocabulary.dates)
    ]
    taken = [*quoted_spans(text), *((m.start, m.end) for m in found)]
    patterns = _patterns(vocabulary, apps, projects)
    read_up_to = 0
    for word in WORD_START.finditer(text):
        at = word.start()
        if at < read_up_to or inside(at, taken):
            continue
        best = max(
            (m for p in patterns if (m := p.match(text, at))), key=re.Match.end, default=None
        )
        if best is None or any(at < m.start < best.end() for m in found):
            continue
        meaning = _filter(best, vocabulary, apps)
        if meaning is not None:
            found.append(Match(at, best.end(), meaning))
            read_up_to = best.end()
    found.sort(key=lambda m: m.start)
    return ParsedQuery(text, tuple(found), _words(text, found, vocabulary))
