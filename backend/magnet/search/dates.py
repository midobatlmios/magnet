"""Dates in a search query (spec §7, roadmap M4.2, D40): "last week", "12 November 2026".

``find_dates`` finds the words that mean a date and says which days they cover. It works
on text and days only: no clock and no database, so the same query on the same day always
reads the same.

Everything about a language is in its ``Language`` table: its words, and its phrases, each
with the rule that gives the days. A new language is a new table. ISO dates
(``2026-11-12``) are read in every language.

How a query is read:

- a word such as "from" or "in" in front of a date belongs to the date;
- words in double quotes are never a date: ``"last week"`` searches for that text;
- a date is a whole word: ``today.pdf`` and ``report-2026-11-12`` are names, not dates;
- the longest phrase wins, and a day that does not exist (31 November 2026) or a year
  outside 1980 to 2099 is left as text as a whole, never read as something else
  (November 2026).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, tzinfo
from functools import cache

from magnet.core.clock import datetime_to_ms


@dataclass(frozen=True, slots=True)
class Period:
    """Whole days, both included."""

    first: date
    last: date

    def bounds_ms(self, tz: tzinfo | None = None) -> tuple[int, int]:
        """From the start of the first day up to, not including, the second time.

        Days are days on this PC, or in ``tz``. Each end uses the offset of its own day,
        so a period over a clock change is an hour shorter or longer, as it was.
        """
        return _midnight_ms(self.first, tz), _midnight_ms(self.last + timedelta(days=1), tz)


def _midnight_ms(day: date, tz: tzinfo | None) -> int:
    midnight = datetime.combine(day, time.min, tzinfo=tz)
    return datetime_to_ms(midnight if tz else midnight.astimezone())


@dataclass(frozen=True, slots=True)
class DateMatch:
    start: int  # text[start:end] is what was read as the date
    end: int
    period: Period


# ------------------------------------------------------------------ rules

# The numbers found in the phrase: "weekday" (Monday is 0), "month", "day", "year".
Values = Mapping[str, int]
# (today, values) → the days, or None if there is no such day.
Rule = Callable[[date, Values], Period | None]


def days_ago(n: int) -> Rule:
    def rule(today: date, _v: Values) -> Period:
        day = today - timedelta(days=n)
        return Period(day, day)

    return rule


def weeks_ago(n: int) -> Rule:
    """Monday to Sunday."""

    def rule(today: date, _v: Values) -> Period:
        monday = today - timedelta(days=today.weekday() + 7 * n)
        return Period(monday, monday + timedelta(days=6))

    return rule


def _whole_month(year: int, month: int) -> Period:
    following = date(year + month // 12, month % 12 + 1, 1)
    return Period(date(year, month, 1), following - timedelta(days=1))


def months_ago(n: int) -> Rule:
    def rule(today: date, _v: Values) -> Period:
        year, month = divmod(today.year * 12 + today.month - 1 - n, 12)
        return _whole_month(year, month + 1)

    return rule


def years_ago(n: int) -> Rule:
    def rule(today: date, _v: Values) -> Period:
        return Period(date(today.year - n, 1, 1), date(today.year - n, 12, 31))

    return rule


def last_weekday(today: date, v: Values) -> Period:
    """The newest one before today: on a Tuesday, "last Tuesday" is a week ago."""
    day = today - timedelta(days=(today.weekday() - v["weekday"]) % 7 or 7)
    return Period(day, day)


def calendar_day(today: date, v: Values) -> Period | None:
    """A day of a month. Without a year: the newest one that is not in the future."""
    # 29 February can be 8 years back (1896 to 1904, 2096 to 2104).
    years = [v["year"]] if "year" in v else range(today.year, today.year - 9, -1)
    for year in years:
        try:
            day = date(year, v["month"], v["day"])
        except ValueError:
            continue
        if "year" in v or day <= today:
            return Period(day, day)
    return None


def calendar_month(today: date, v: Values) -> Period:
    """A whole month. Without a year: the newest one that has begun."""
    year = v.get("year", today.year if v["month"] <= today.month else today.year - 1)
    return _whole_month(year, v["month"])


def last_named_month(today: date, v: Values) -> Period:
    """The newest one before this month: in November, "last November" is a year ago."""
    return _whole_month(today.year if v["month"] < today.month else today.year - 1, v["month"])


# ------------------------------------------------------------------ languages


@dataclass(frozen=True, eq=False)
class Language:
    """Words in lower case. In a phrase, ``{weekday}``, ``{month}``, ``{day}`` and
    ``{year}`` stand for any of them."""

    weekdays: Mapping[str, int]  # Monday is 0
    months: Mapping[str, int]  # January is 1
    phrases: tuple[tuple[str, Rule], ...]
    connectors: tuple[str, ...] = ()  # may come before any date and belong to it
    day_suffixes: tuple[str, ...] = ()  # "th" in "12th"


ENGLISH = Language(
    weekdays={
        "monday": 0, "mon": 0,
        "tuesday": 1, "tue": 1, "tues": 1,
        "wednesday": 2, "wed": 2,
        "thursday": 3, "thu": 3, "thur": 3, "thurs": 3,
        "friday": 4, "fri": 4,
        "saturday": 5, "sat": 5,
        "sunday": 6, "sun": 6,
    },
    months={
        "january": 1, "jan": 1,
        "february": 2, "feb": 2,
        "march": 3, "mar": 3,
        "april": 4, "apr": 4,
        "may": 5,
        "june": 6, "jun": 6,
        "july": 7, "jul": 7,
        "august": 8, "aug": 8,
        "september": 9, "sep": 9, "sept": 9,
        "october": 10, "oct": 10,
        "november": 11, "nov": 11,
        "december": 12, "dec": 12,
    },
    phrases=(
        ("today", days_ago(0)),
        ("yesterday", days_ago(1)),
        ("this week", weeks_ago(0)),
        ("last week", weeks_ago(1)),
        ("this month", months_ago(0)),
        ("last month", months_ago(1)),
        ("this year", years_ago(0)),
        ("last year", years_ago(1)),
        ("last {weekday}", last_weekday),
        ("{day} {month} {year}", calendar_day),
        ("{month} {day} {year}", calendar_day),
        ("{day} {month}", calendar_day),
        ("{month} {day}", calendar_day),
        ("{month} {year}", calendar_month),
        ("last {month}", last_named_month),
        # A month alone is too often a name or a plain word ("may", "march").
        ("in {month}", calendar_month),
        ("from {month}", calendar_month),
        ("during {month}", calendar_month),
    ),
    connectors=("from", "in", "on", "during"),
    day_suffixes=("st", "nd", "rd", "th"),
)  # fmt: skip


# ------------------------------------------------------------------ reading a query

_YEARS = range(1980, 2100)
_YEAR = "(?P<year>[0-9]{4})"
_ISO_DAY = (rf"{_YEAR}-(?P<month_number>[0-9]{{2}})-(?P<day>[0-9]{{2}})", calendar_day)
_WORD_START = re.compile(r"(?<![^\s,;(])[^\s,;(]")
_WORD_END = r"(?=[\s,;:!?)]|\.(?:\s|$)|$)"
_QUOTED = re.compile(r'"[^"]*"')


def _any(words: Mapping[str, int] | tuple[str, ...]) -> str:
    return "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True))


@cache
def _patterns(language: Language) -> tuple[tuple[re.Pattern[str], Rule], ...]:
    suffix = f"(?:{_any(language.day_suffixes)})?" if language.day_suffixes else ""
    parts = {
        "{weekday}": f"(?P<weekday>{_any(language.weekdays)})",
        "{month}": f"(?P<month>{_any(language.months)})",
        "{day}": f"(?P<day>[0-9]{{1,2}}){suffix}",
        "{year}": _YEAR,
    }
    before = rf"(?:(?:{_any(language.connectors)})\s+)?" if language.connectors else ""
    phrases = [
        (r",?\s+".join(parts.get(w, re.escape(w)) for w in phrase.split()), rule)
        for phrase, rule in language.phrases
    ]
    return tuple(
        (re.compile(before + body + _WORD_END, re.IGNORECASE), rule)
        for body, rule in (*phrases, _ISO_DAY)
    )


def _values(match: re.Match[str], language: Language) -> Values | None:
    """The numbers in the phrase, or None if one of them cannot be meant."""
    values: dict[str, int] = {}
    for name, word in match.groupdict().items():
        if name in ("weekday", "month"):
            table = language.weekdays if name == "weekday" else language.months
            number = table.get(word.casefold())
            if number is None:  # Turkish i: the pattern takes it for "i", the table does not
                return None
            values[name] = number
        else:
            values[name.removesuffix("_number")] = int(word)
    return None if values.get("year", _YEARS[0]) not in _YEARS else values


def find_dates(text: str, today: date, language: Language = ENGLISH) -> list[DateMatch]:
    """The dates in ``text``, in order, never overlapping."""
    quoted = [m.span() for m in _QUOTED.finditer(text)]
    found: list[DateMatch] = []
    read_up_to = 0
    for word in _WORD_START.finditer(text):
        at = word.start()
        if at < read_up_to or any(a <= at < b for a, b in quoted):
            continue
        matches = [
            (m, rule) for pattern, rule in _patterns(language) if (m := pattern.match(text, at))
        ]
        if not matches:
            continue
        match, rule = max(matches, key=lambda pair: pair[0].end())
        read_up_to = match.end()
        values = _values(match, language)
        period = None if values is None else rule(today, values)
        if period is not None:
            found.append(DateMatch(at, match.end(), period))
    return found
