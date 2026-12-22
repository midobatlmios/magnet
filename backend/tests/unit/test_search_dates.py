"""M4.2: dates in a search query, read from one table per language."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta, timezone, tzinfo

import pytest
from hypothesis import given
from hypothesis import strategies as st

from magnet.core.clock import datetime_to_ms
from magnet.search.dates import (
    ENGLISH,
    Language,
    Period,
    calendar_day,
    calendar_month,
    days_ago,
    find_dates,
    last_weekday,
    weeks_ago,
)

TUESDAY = date(2026, 12, 22)


def read(text: str, today: date = TUESDAY, language: Language = ENGLISH) -> list[tuple[str, ...]]:
    return [
        (text[m.start : m.end], m.period.first.isoformat(), m.period.last.isoformat())
        for m in find_dates(text, today, language)
    ]


def days(text: str, today: date = TUESDAY) -> tuple[str, str]:
    ((matched, first, last),) = read(text, today)
    assert matched == text  # all of it was read as the date
    return first, last


# ------------------------------------------------------------------ the phrases


@pytest.mark.parametrize(
    ("text", "first", "last"),
    [
        # every date example of spec §7
        ("today", "2026-12-22", "2026-12-22"),
        ("yesterday", "2026-12-21", "2026-12-21"),
        ("last Tuesday", "2026-12-15", "2026-12-15"),
        ("last week", "2026-12-14", "2026-12-20"),
        ("this month", "2026-12-01", "2026-12-31"),
        ("November 2026", "2026-11-01", "2026-11-30"),
        ("2026-11-12", "2026-11-12", "2026-11-12"),
        # the rest of the table
        ("this week", "2026-12-21", "2026-12-27"),
        ("last month", "2026-11-01", "2026-11-30"),
        ("this year", "2026-01-01", "2026-12-31"),
        ("last year", "2025-01-01", "2025-12-31"),
        ("last mon", "2026-12-21", "2026-12-21"),
        ("last Wednesday", "2026-12-16", "2026-12-16"),
        ("12 November 2026", "2026-11-12", "2026-11-12"),
        ("November 12, 2026", "2026-11-12", "2026-11-12"),
        ("nov 12th 2026", "2026-11-12", "2026-11-12"),
        ("1st dec", "2026-12-01", "2026-12-01"),
        ("December 23", "2025-12-23", "2025-12-23"),  # tomorrow's date: a year ago
        ("29 February", "2024-02-29", "2024-02-29"),
        ("in December", "2026-12-01", "2026-12-31"),
        ("from March", "2026-03-01", "2026-03-31"),
        ("last November", "2026-11-01", "2026-11-30"),
        ("last December", "2025-12-01", "2025-12-31"),
        ("LAST   Week", "2026-12-14", "2026-12-20"),
        ("on 2026-11-12", "2026-11-12", "2026-11-12"),
        ("during last week", "2026-12-14", "2026-12-20"),
    ],
)
def test_phrases(text: str, first: str, last: str) -> None:
    assert days(text) == (first, last)


def test_over_the_turn_of_the_year() -> None:
    friday = date(2027, 1, 1)
    assert days("yesterday", friday) == ("2026-12-31", "2026-12-31")
    assert days("last week", friday) == ("2026-12-21", "2026-12-27")
    assert days("this week", friday) == ("2026-12-28", "2027-01-03")
    assert days("last month", friday) == ("2026-12-01", "2026-12-31")
    assert days("in December", friday) == ("2026-12-01", "2026-12-31")
    assert days("last month", date(2028, 3, 31)) == ("2028-02-01", "2028-02-29")


# ------------------------------------------------------------------ inside a query


def test_the_example_of_the_spec() -> None:
    text = "PDFs from last week project:STM"
    assert read(text) == [("from last week", "2026-12-14", "2026-12-20")]


def test_words_around_a_date_stay_text() -> None:
    assert read("invoice (yesterday), draft") == [("yesterday", "2026-12-21", "2026-12-21")]
    assert read("What came in last week?")[0][0] == "in last week"
    assert [m[0] for m in read("today or 2026-11-12.")] == ["today", "2026-11-12"]


@pytest.mark.parametrize(
    "text",
    [
        "",
        "today.pdf",
        "report-2026-11-12",
        "2026-11-12_scan",
        "2026-11-12.pdf",
        "project:today",
        "last weekend",
        "yesterdays",
        '"last week"',
        'notes "from November 2026" draft',
        "may report",  # a month alone is too often a plain word
        "march",
        "from github.com",
        "in Photoshop",
        "last",
    ],
)
def test_not_a_date(text: str) -> None:
    assert read(text) == []


@pytest.mark.parametrize(
    "text",
    [
        "31 November 2026",
        "November 31 2026",
        "29 February 2026",
        "2026-02-30",
        "2026-13-01",
        "99 dec",
        "12 November 1950",
        "November 9999",
    ],
)
def test_a_day_that_does_not_exist_is_left_as_text_as_a_whole(text: str) -> None:
    assert read(text) == []


def test_an_open_quote_is_only_a_character() -> None:
    assert [m[0] for m in read('"logo yesterday')] == ["yesterday"]


# ------------------------------------------------------------------ another language


def test_another_language_is_only_another_table() -> None:
    french = Language(
        weekdays={"mardi": 1},
        months={"novembre": 11, "décembre": 12},
        phrases=(
            ("hier", days_ago(1)),
            ("la semaine dernière", weeks_ago(1)),
            ("{weekday} dernier", last_weekday),
            ("{day} {month}", calendar_day),
            ("{month} {year}", calendar_month),
        ),
        connectors=("de", "du", "en"),
        day_suffixes=("er",),
    )
    assert read("factures de la semaine dernière", language=french) == [
        ("de la semaine dernière", "2026-12-14", "2026-12-20")
    ]
    assert read("du mardi dernier", language=french)[0][1] == "2026-12-15"
    assert read("1er DÉCEMBRE", language=french)[0][1] == "2026-12-01"
    assert read("novembre 2026", language=french)[0][2] == "2026-11-30"
    assert read("2026-11-12", language=french)[0][1] == "2026-11-12"
    assert read("yesterday", language=french) == []


# ------------------------------------------------------------------ days → times


class ClockChange(tzinfo):
    """One hour ahead until 25 October 2026, then not (as a summer time that ends)."""

    def utcoffset(self, dt: datetime | None) -> timedelta:
        assert dt is not None
        return timedelta(hours=1 if dt.replace(tzinfo=None) < datetime(2026, 10, 25, 2) else 0)  # noqa: DTZ001

    def dst(self, dt: datetime | None) -> timedelta:
        return self.utcoffset(dt)

    def tzname(self, dt: datetime | None) -> str:
        return "test"


def test_bounds_are_whole_local_days() -> None:
    day = Period(date(2026, 11, 12), date(2026, 11, 12))
    start, end = day.bounds_ms(timezone(timedelta(hours=1)))
    assert start == datetime_to_ms(datetime(2026, 11, 11, 23, tzinfo=UTC))
    assert end - start == 24 * 3_600_000


def test_each_end_uses_the_offset_of_its_own_day() -> None:
    start, end = Period(date(2026, 10, 19), date(2026, 10, 25)).bounds_ms(ClockChange())
    assert start == datetime_to_ms(datetime(2026, 10, 18, 23, tzinfo=UTC))
    assert end == datetime_to_ms(datetime(2026, 10, 26, tzinfo=UTC))
    assert end - start == (7 * 24 + 1) * 3_600_000


@pytest.mark.parametrize("month", [1, 7])  # winter and summer
def test_without_a_time_zone_it_is_this_pcs(month: int) -> None:
    start, _ = Period(date(2026, month, 1), date(2026, month, 1)).bounds_ms()
    assert start == datetime_to_ms(datetime(2026, month, 1).astimezone())


# ------------------------------------------------------------------ any text

_words = st.sampled_from(
    [w for phrase, _ in ENGLISH.phrases for w in phrase.split() if "{" not in w]
    + ["12", "31", "0", "2026", "1950", "2026-11-12", "2026-02-30", "november", "feb", "mon"]
    + ['"', "report.pdf", ",", "fr\u0131day", "JU\u0130N", "\u017fat", "\u0661\u0662", "\n"]
)
_days = st.dates(date(1990, 1, 1), date(2090, 12, 31))


@given(st.one_of(st.text(max_size=40), st.lists(_words, max_size=10).map(" ".join)), _days)
def test_any_text_is_read_without_errors(text: str, today: date) -> None:
    found = find_dates(text, today)
    assert found == find_dates(text, today)
    end = 0
    for m in found:
        assert end <= m.start < m.end <= len(text)
        assert m.period.first <= m.period.last
        assert text[m.start : m.end] == text[m.start : m.end].strip()
        end = m.end


@given(_days, st.integers(0, 6))
def test_last_weekday_is_one_to_seven_days_ago(today: date, weekday: int) -> None:
    period = last_weekday(today, {"weekday": weekday})
    assert period.first.weekday() == weekday
    assert 1 <= (today - period.first).days <= 7


@given(_days)
def test_every_iso_day_reads_as_itself(day: date) -> None:
    assert days(day.isoformat()) == (day.isoformat(), day.isoformat())
