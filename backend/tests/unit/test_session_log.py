"""Unclean ends: Windows shutdown vs real crash (GATE M1 report)."""

from __future__ import annotations

import sqlite3

import pytest

from magnet.engine.gate import runs
from magnet.engine.session_log import Kind, PowerEvent, ended_by_windows, parse_events

MIN = 60_000
H = 60 * MIN
E, S, W = Kind.END, Kind.SLEEP, Kind.WAKE


@pytest.mark.parametrize(
    ("events", "expected"),
    [
        ([], False),  # restarted in the same Windows session
        ([PowerEvent(10 * H + 1, E)], True),  # shutdown right after the last sign of life
        ([PowerEvent(14 * H, E)], False),  # dead for 4 h awake, then a shutdown
        ([PowerEvent(10 * H + MIN, S), PowerEvent(14 * H, E)], True),  # asleep until then
        ([PowerEvent(9 * H, S), PowerEvent(9 * H + 1, W), PowerEvent(14 * H, E)], False),
        ([PowerEvent(11 * H, S), PowerEvent(14 * H, E)], False),  # 1 h awake and silent first
        # power loss: the boot comes next morning, the PC was last alive around 10:00
        ([PowerEvent(19 * H, E, down_at=10 * H - 20 * MIN)], True),
        ([PowerEvent(19 * H, E, down_at=13 * H)], False),
        ([PowerEvent(21 * H, E)], False),  # after the next start: irrelevant
    ],
)
def test_ended_by_windows(events: list[PowerEvent], expected: bool) -> None:
    assert ended_by_windows(10 * H, 20 * H, events) is expected


def xml(provider: str, eid: int, ts: str, data: str = "") -> str:
    return (
        "<Event xmlns='http://schemas.microsoft.com/win/2004/08/events/event'><System>"
        f"<Provider Name='{provider}'/><EventID>{eid}</EventID>"
        f"<TimeCreated SystemTime='{ts}'/></System><EventData>{data}</EventData></Event>"
    )


def test_parse_events() -> None:
    # 6008 bytes as written by Windows 11: last alive 2026-12-06 22:18:30 UTC
    binary = "<Binary>" + "EA070C0000000600160012001E00B600" * 2 + "DC050000</Binary>"
    boot = "<Data Name='BootType'>{}</Data>"
    got = parse_events(
        xml("K", 42, "2026-12-06T10:00:00.1234567Z")
        + xml("K", 27, "2026-12-06T11:00:00.0000000Z", boot.format(2))
        + xml("K", 27, "2026-12-07T08:35:41.9494355Z", boot.format(0))
        + xml("EventLog", 6008, "2026-12-07T08:36:02.2122798Z", binary)
    )
    assert [e.kind for e in got] == [S, W, E]
    assert got[2].down_at == 1796595510000


def test_runs_counts_each_kind_of_end() -> None:
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE context_log (id INTEGER PRIMARY KEY, ts INTEGER, event TEXT)")
    rows = [
        (0, "engine_start"),
        (1 * H, "engine_stop"),
        (2 * H, "engine_start"),
        (3 * H, "foreground"),  # then a shutdown
        (5 * H, "engine_start"),
        (6 * H, "foreground"),  # then nothing: a crash
        (9 * H, "engine_start"),
    ]
    con.executemany("INSERT INTO context_log (ts, event) VALUES (?, ?)", rows)
    power = [PowerEvent(3 * H + MIN, E), PowerEvent(8 * H, E)]
    assert runs(con, [], power) == {
        "starts": 4,
        "clean_stops": 1,
        "windows_shutdowns": 1,
        "crashes": 1,
    }
    # the footprint log shows it was alive until the second shutdown
    assert runs(con, [{"ts": 8 * H - MIN}], power)["windows_shutdowns"] == 2
    con.close()


def test_unexpected_shutdown_logged_before_its_boot() -> None:
    # Windows 11, 2026-12-22: 6008 has the lower record number but the later time
    binary = "<Binary>" + "EA070C0000000600160012001E00B600" * 2 + "DC050000</Binary>"
    boot = "<Data Name='BootType'>{}</Data>"
    got = parse_events(
        xml("K", 27, "2026-12-06T07:57:25.0000000Z", boot.format(1))
        + xml("EventLog", 6008, "2026-12-07T08:36:02.2122798Z", binary)
        + xml("K", 27, "2026-12-07T08:35:41.9494355Z", boot.format(0))
    )
    assert [(e.kind, e.down_at) for e in got] == [(E, None), (E, 1796595510000)]


def test_runs_ignores_rows_the_next_run_backdated() -> None:
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE context_log (id INTEGER PRIMARY KEY, ts INTEGER, event TEXT)")
    rows = [
        (0, "engine_start"),
        (1 * H, "foreground"),  # then a shutdown, and a boot the next morning
        (9 * H + MIN, "engine_start"),
        (9 * H + MIN // 2, "idle_start"),  # new run: idle since just before it started
    ]
    con.executemany("INSERT INTO context_log (ts, event) VALUES (?, ?)", rows)
    power = [PowerEvent(1 * H + MIN, E), PowerEvent(9 * H, E)]
    got = runs(con, [], power)
    assert (got["windows_shutdowns"], got["crashes"]) == (1, 0)
    con.close()
