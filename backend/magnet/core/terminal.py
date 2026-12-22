"""Text from other programs, made safe to print in a terminal."""

from __future__ import annotations


def clean(text: str, width: int | None = 110) -> str:
    """One printable line: titles and names come from other programs, and could hold line
    breaks, terminal commands or marks that turn text around."""
    line = "".join(c if c.isprintable() else " " for c in text)
    return line if width is None or len(line) <= width else line[: width - 3] + "..."
