"""Test doubles shared across test files."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class FakeWindow:
    pid: int | None
    title: str | None
    exe: str | None = None


@dataclass
class FakeWindowApi:
    windows: dict[int, FakeWindow] = field(default_factory=dict)
    foreground: int = 0
    fail_pid: bool = False

    def foreground_window(self) -> int:
        return self.foreground

    def window_title(self, hwnd: int) -> str | None:
        w = self.windows.get(hwnd)
        return w.title if w else None

    def window_pid(self, hwnd: int) -> int | None:
        if self.fail_pid:
            raise OSError("boom")
        w = self.windows.get(hwnd)
        return w.pid if w else None

    def process_image(self, pid: int) -> str | None:
        for w in self.windows.values():
            if w.pid == pid:
                return w.exe  # None = access denied
        return None


CODE = 0x100
FIREFOX = 0x200
SECURE = 0x300
