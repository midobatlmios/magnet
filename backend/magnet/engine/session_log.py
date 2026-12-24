"""Did Windows end the engine, or did it die on its own? (GATE M1)

Windows kills a process without a window at shutdown, and does not tell it. So most runs
before M6.6 (since then the tray's window is told in time, D60), and any run after a power
loss, end without a clean-stop marker. The System event log tells the two apart: if the PC
shut down (or lost power) soon after the engine's last sign of life, Windows ended it. Time
asleep does not count, because a sleeping engine shows no life.
"""

from __future__ import annotations

import subprocess
import sys
import xml.etree.ElementTree as ET
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from enum import Enum

# The engine logs its footprint every 10 min: longer awake silence = it was dead.
TOLERANCE_MS = 15 * 60_000

_NS = "{http://schemas.microsoft.com/win/2004/08/events/event}"
_QUERY = (
    "*[System[(Provider[@Name='Microsoft-Windows-Winlogon'] and EventID=7002)"
    " or (Provider[@Name='Microsoft-Windows-Kernel-Boot'] and EventID=27)"
    " or (Provider[@Name='EventLog'] and EventID=6008)"
    " or (Provider[@Name='Microsoft-Windows-Kernel-Power']"
    " and (EventID=42 or EventID=107 or EventID=506 or EventID=507))]]"
)


class Kind(Enum):
    END = "end"  # sign-out, shutdown, restart or power loss
    SLEEP = "sleep"
    WAKE = "wake"


@dataclass(frozen=True, slots=True)
class PowerEvent:
    ts: int
    kind: Kind
    down_at: int | None = None  # boot after a power loss: when the PC was last alive


def _ms(dt: datetime) -> int:
    return int(dt.timestamp() * 1000)


def _unexpected_end(binary: str) -> int | None:
    """Event 6008 carries when the PC was last alive: the second SYSTEMTIME is UTC."""
    try:
        raw = bytes.fromhex(binary)[16:32]
        w = [int.from_bytes(raw[i : i + 2], "little") for i in range(0, 16, 2)]
        return _ms(datetime(w[0], w[1], w[3], w[4], w[5], w[6], tzinfo=UTC))
    except (ValueError, IndexError):
        return None


def parse_events(xml: str) -> list[PowerEvent]:
    """``wevtutil /f:xml`` output (one <Event> after another) → events in time order."""
    timed: list[tuple[int, ET.Element]] = []
    for ev in ET.fromstring(f"<r>{xml}</r>"):  # noqa: S314 - written by Windows itself
        created = ev.find(f"{_NS}System/{_NS}TimeCreated")
        if created is not None:
            # 7 decimals in the log; fromisoformat accepts them and drops the last
            timed.append((_ms(datetime.fromisoformat(created.attrib["SystemTime"])), ev))
    out: list[PowerEvent] = []
    # 6008 is timed just after the boot it belongs to, but its record can come before it
    boot: int | None = None
    for ts, ev in sorted(timed, key=lambda t: t[0]):
        eid = ev.findtext(f"{_NS}System/{_NS}EventID")
        if eid == "7002":
            out.append(PowerEvent(ts, Kind.END))
        elif eid == "6008":
            end = _unexpected_end(ev.findtext(f"{_NS}EventData/{_NS}Binary") or "")
            if end is not None and boot is not None:
                out[boot] = replace(out[boot], down_at=end)
        elif eid == "27":
            boot_type = ev.findtext(f"{_NS}EventData/{_NS}Data[@Name='BootType']")
            # 2 = resume from hibernation: the engine is still there
            boot = len(out)
            out.append(PowerEvent(ts, Kind.WAKE if boot_type == "2" else Kind.END))
        else:
            out.append(PowerEvent(ts, Kind.SLEEP if eid in ("42", "506") else Kind.WAKE))
    return out


def read_power_events() -> list[PowerEvent]:
    """From the System log; empty when it cannot be read (every unclean end = crash)."""
    if sys.platform != "win32":  # pragma: no cover
        return []
    try:
        res = subprocess.run(  # noqa: S603
            ["wevtutil", "qe", "System", f"/q:{_QUERY}", "/f:xml"],  # noqa: S607
            capture_output=True,
            timeout=30,
            check=False,
        )
        return parse_events(res.stdout.decode("utf-8", errors="replace"))
    except (OSError, subprocess.TimeoutExpired, ET.ParseError):
        return []


def ended_by_windows(last_alive: int, next_start: int, events: Iterable[PowerEvent]) -> bool:
    """True if the PC went down within TOLERANCE_MS of awake time after ``last_alive``."""
    asleep = False
    awake_ms, since = 0, last_alive
    for e in events:  # in time order
        if e.ts >= next_start:
            return False
        if e.ts <= last_alive:
            asleep = e.kind is Kind.SLEEP
            continue
        if not asleep:
            until = e.ts if e.down_at is None else e.down_at
            awake_ms += max(0, until - since)
        if e.kind is Kind.END:
            return awake_ms <= TOLERANCE_MS
        asleep, since = e.kind is Kind.SLEEP, e.ts
    return False  # same Windows session: nothing but the engine ended
