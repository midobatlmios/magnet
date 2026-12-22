"""Changing ``settings.toml`` from the settings page (architecture D48).

The file stays the one place for these settings, so the engine, the command line and the
scripts all read the same values, and the user can still edit it by hand. Only the lines
of the changed settings are replaced; all other lines stay as they are. The result is read
again before it is saved: if it says anything else than intended, or a value is not
allowed, nothing is changed.
"""

from __future__ import annotations

import json
import os
import tomllib
from collections.abc import Callable, Mapping

from magnet.core.config import ENV_PREFIX, Settings, load_settings, settings_file
from magnet.core.errors import ConfigError
from magnet.core.files import when_free

Value = int | float | str | list[str]


def _toml(value: Value) -> str:
    if isinstance(value, list):
        return "[" + ", ".join(_toml(v) for v in value) + "]"
    if isinstance(value, str):
        # 'C:\\work' is easier to read and to edit than "C:\\\\work"
        plain = "'" not in value and value.isprintable()
        return f"'{value}'" if plain else json.dumps(value, ensure_ascii=False)
    return repr(value)


def _statement(lines: list[str], name: str) -> tuple[int, int] | None:
    """Where ``name = ...`` stands: a list can go on over several lines."""
    for start, line in enumerate(lines):
        if line.lstrip().startswith("["):
            return None  # a table begins: the settings all stand before it
        if line.partition("=")[0].strip().strip("\"'") != name:
            continue
        for end in range(start + 1, len(lines) + 1):
            try:
                tomllib.loads("\n".join(lines[start:end]))
            except tomllib.TOMLDecodeError:
                continue
            return start, end
    return None


def changed(text: str, changes: Mapping[str, Value | None]) -> str:
    """``text`` with these settings; ``None`` takes one out (its standard value counts)."""
    try:
        wanted = tomllib.loads(text)
        lines = text.split("\n")
        for name, value in changes.items():
            place = _statement(lines, name)
            if place is None:
                tables = (n for n, line in enumerate(lines) if line.lstrip().startswith("["))
                first = next(tables, len(lines) - (lines[-1] == ""))
                place = (first, first)
            lines[place[0] : place[1]] = [] if value is None else [f"{name} = {_toml(value)}"]
            wanted.pop(name, None)
            if value is not None:
                wanted[name] = value
        after = "\n".join(lines)
        if tomllib.loads(after) == wanted:
            return after
    except tomllib.TOMLDecodeError:
        pass
    raise ConfigError("settings.toml could not be changed from here; please edit it by hand")


def change(
    current: Settings, changes: Mapping[str, Value | None], use: Callable[[Settings], object]
) -> Settings:
    """Save ``changes`` and return the new settings, once ``use`` has accepted them."""
    for name in changes:
        if (variable := f"{ENV_PREFIX}{name}".upper()) in os.environ:
            raise ConfigError(f"the environment variable {variable} sets this, and it wins")
    path = settings_file()
    try:
        raw = path.read_bytes().decode("utf-8") if path.is_file() else ""
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"{path} could not be read") from exc
    text = changed(raw.replace("\r\n", "\n"), changes)
    if "\r\n" in raw:
        text = text.replace("\n", "\r\n")
    path.parent.mkdir(parents=True, exist_ok=True)
    draft = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        draft.write_bytes(text.encode("utf-8"))
        read = load_settings(draft, data_dir=current.data_dir)
        after = current.model_copy(update={name: getattr(read, name) for name in changes})
        use(after)
        try:
            when_free(lambda: draft.replace(path))
        except OSError as exc:
            use(current)
            raise ConfigError(f"{path} could not be written; nothing was changed") from exc
    finally:
        draft.unlink(missing_ok=True)
    return after
