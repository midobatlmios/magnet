"""M4.3: types, sources, apps and projects in a search query, next to dates."""

from __future__ import annotations

from datetime import date

import pytest
from hypothesis import given
from hypothesis import strategies as st

from magnet.files.filetypes import CATEGORIES
from magnet.search import dates
from magnet.search.parser import (
    APPS,
    ENGLISH,
    SCREENSHOT,
    AppFilter,
    DateFilter,
    DomainFilter,
    DownloadFilter,
    Filter,
    ParsedQuery,
    ProjectFilter,
    TypeFilter,
    Vocabulary,
    parse,
)

TUESDAY = date(2026, 12, 22)
LAST_WEEK = DateFilter(dates.Period(date(2026, 12, 14), date(2026, 12, 20)))
VS_CODE = ("code.exe", "code - insiders.exe")


def read(text: str) -> ParsedQuery:
    return parse(text, TUESDAY)


def only(text: str) -> Filter:
    """The one filter of a query that is nothing else."""
    query = read(text)
    ((start, end),) = [(m.start, m.end) for m in query.matches]
    assert (text[start:end], query.words) == (text, ())
    return query.filters[0]


# ------------------------------------------------------------------ one filter


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # every type, source and context example of spec §7
        ("screenshots", TypeFilter(SCREENSHOT)),
        ("PDFs", TypeFilter("pdf")),
        ("images", TypeFilter("image")),
        ("documents", TypeFilter("document")),
        ("archives", TypeFilter("archive")),
        ("videos", TypeFilter("video")),
        ("code", TypeFilter("code")),
        ("downloads", DownloadFilter()),
        ("from github.com", DomainFilter("github.com")),
        ("in Photoshop", AppFilter("photoshop", ("photoshop.exe",))),
        ("while in VS Code", AppFilter("vs code", VS_CODE)),
        ("project:STM", ProjectFilter("STM")),
        # other ways to write them
        ("pdf  Files", TypeFilter("pdf")),
        ("using visual studio code", AppFilter("visual studio code", VS_CODE)),
        ("in Visual Studio", AppFilter("visual studio", ("devenv.exe",))),
        ("in Notepad++", AppFilter("notepad++", ("notepad++.exe",))),
        ('Project:"Smart Task Manager"', ProjectFilter("Smart Task Manager")),
        ("project: Conge_4", ProjectFilter("Conge_4")),
        ("project:today", ProjectFilter("today")),
        ("from WWW.Example.co.uk", DomainFilter("example.co.uk")),
        ("from claude.ai", DomainFilter("claude.ai")),
        ("from münchen.de", DomainFilter("münchen.de")),
    ],
)
def test_one_filter(text: str, expected: Filter) -> None:
    assert only(text) == expected


@pytest.mark.parametrize("word", ENGLISH.types)
def test_every_type_of_the_table_is_read_and_exists(word: str) -> None:
    assert only(word) == TypeFilter(ENGLISH.types[word])
    assert ENGLISH.types[word] in {*CATEGORIES, SCREENSHOT}


@pytest.mark.parametrize("name", APPS)
def test_every_app_of_the_table_is_read(name: str) -> None:
    assert only(f"in {name.title()}") == AppFilter(name, APPS[name])
    assert all(p == p.casefold() and p.endswith(".exe") for p in APPS[name])


# ------------------------------------------------------------------ whole queries


def test_the_example_of_the_spec() -> None:
    query = read("PDFs from last week project:STM")
    assert query.filters == (TypeFilter("pdf"), LAST_WEEK, ProjectFilter("STM"))
    assert query.words == ()


def test_filters_know_their_place_in_the_text() -> None:
    query = read("logo downloads from github.com, in photoshop")
    assert [query.text[m.start : m.end] for m in query.matches] == [
        "downloads",
        "from github.com",
        "in photoshop",
    ]
    assert query.words == ("logo",)


@pytest.mark.parametrize(
    ("text", "filters", "words"),
    [
        ("invoice pdf", (TypeFilter("pdf"),), ("invoice",)),
        ("PDFs and images", (TypeFilter("pdf"), TypeFilter("image")), ()),
        ("files from last week", (LAST_WEEK,), ()),
        ('"code" review', (), ("code", "review")),
        ('"letter from dad" pdf', (TypeFilter("pdf"),), ("letter from dad",)),
        ("the plan (final).", (), ("plan", "final")),
        ('"logo pdf', (TypeFilter("pdf"),), ("logo",)),
        (".psd logo", (), (".psd", "logo")),
        ("invoice - final & c++", (), ("invoice", "final", "c++")),
        ('"-" invoice', (), ("-", "invoice")),
        ("files", (), ("files",)),  # nothing else: then it is what was meant
        ("", (), ()),
        ('"" , ()', (), ()),
    ],
)
def test_the_words_that_are_left(
    text: str, filters: tuple[Filter, ...], words: tuple[str, ...]
) -> None:
    query = read(text)
    assert (query.filters, query.words) == (filters, words)


@pytest.mark.parametrize(
    ("text", "words"),
    [
        ("work in progress", ("work", "progress")),  # not an app
        ("in word.docx", ("word.docx",)),
        ("photoshop", ("photoshop",)),  # an app needs "in"
        ("github.com", ("github.com",)),  # a website needs "from"
        ("from github", ("github",)),
        ("from report.pdf", ("report.pdf",)),
        ("from a..com", ("a..com",)),
        ("from 12.11.2026", ("12.11.2026",)),
        ("report.pdf", ("report.pdf",)),
        ("pdfs_old", ("pdfs_old",)),
        ("document image", ("document", "image")),  # one alone is part of a name
        ("myproject:STM", ("myproject:STM",)),
        ("project:", ("project",)),
        ('project:" "', ("project",)),
        ('"in Photoshop"', ("in Photoshop",)),
        ('"project:STM"', ("project:STM",)),
        ("31 November 2026", ("31", "November", "2026")),
    ],
)
def test_what_stays_text(text: str, words: tuple[str, ...]) -> None:
    assert (read(text).matches, read(text).words) == ((), words)


def test_a_date_is_never_read_twice() -> None:
    query = parse("in may pdf", TUESDAY, apps={"may pdf": ("may.exe",), "may": ("may.exe",)})
    assert [type(f) for f in query.filters] == [DateFilter, TypeFilter]
    assert read("project: last week").filters == (LAST_WEEK,)


# ------------------------------------------------------------------ other tables


def test_apps_can_be_added() -> None:
    apps = {**APPS, "bizagimodeler": ("bizagimodeler.exe",)}
    assert read("in BizagiModeler").matches == ()
    query = parse("in BizagiModeler", TUESDAY, apps=apps)
    assert query.filters == (AppFilter("bizagimodeler", ("bizagimodeler.exe",)),)
    assert parse("in Photoshop", TUESDAY, apps={}).words == ("Photoshop",)


def test_a_known_project_needs_no_quotes() -> None:
    known = ["Smart Task Manager", "Smart", "Smart  Task", "C++ (old) tests", " "]

    def names(text: str) -> tuple[tuple[Filter, ...], tuple[str, ...]]:
        query = parse(text, TUESDAY, projects=known)
        return query.filters, query.words

    assert names("project:smart task manager pdf") == (
        (ProjectFilter("smart task manager"), TypeFilter("pdf")),
        (),
    )
    assert names("project:Smart task list") == ((ProjectFilter("Smart task"),), ("list",))
    assert names("project:Smart Tasks") == ((ProjectFilter("Smart"),), ("Tasks",))
    assert names("project:C++ (old) tests") == ((ProjectFilter("C++ (old) tests"),), ())
    assert names("smart task manager") == ((), ("smart", "task", "manager"))


def test_another_language_is_only_another_table() -> None:
    french = Vocabulary(
        dates=dates.Language({}, {}, (("hier", dates.days_ago(1)),), connectors=("d'",)),
        types={"captures d'écran": SCREENSHOT, "vidéos": "video"},
        downloads=("téléchargements",),
        from_site=("de", "depuis"),
        in_app=("dans",),
        project=("projet",),
        joining=frozenset({"les", "de", "et"}),
    )
    query = parse("Les captures d'écran dans Photoshop hier projet:STM bleu", TUESDAY, french)
    assert query.filters == (
        TypeFilter(SCREENSHOT),
        AppFilter("photoshop", ("photoshop.exe",)),
        DateFilter(dates.Period(date(2026, 12, 21), date(2026, 12, 21))),
        ProjectFilter("STM"),
    )
    assert query.words == ("bleu",)
    assert parse("de github.com", TUESDAY, french).filters == (DomainFilter("github.com"),)


# ------------------------------------------------------------------ any text

_odd = '"|,|(|)|.|project:|project:STM|project:"a b"|github.com|from x.y|last week|may|logo'
_lookalikes = ["f\u0131le", "p\u0131ctures", "\u017fcreenshots", "\n"]
_tables = [ENGLISH.types, ENGLISH.downloads, ENGLISH.in_app, ENGLISH.joining, APPS]
_pieces = st.sampled_from([*(w for t in _tables for w in t), *_odd.split("|"), *_lookalikes])


@given(st.one_of(st.text(max_size=40), st.lists(_pieces, max_size=10).map(" ".join)))
def test_any_text_is_read_without_errors(text: str) -> None:
    query = read(text)
    end = 0
    for m in query.matches:
        assert end <= m.start < m.end <= len(text)
        end = m.end
    for word in query.words:
        assert word
        assert word in text
    # Reading only the words again, in quotes, finds no filter.
    assert read(" ".join(f'"{w}"' for w in query.words)).matches == ()
