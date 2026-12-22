"""M5.7: the settings page changes ``settings.toml`` itself (D48)."""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from magnet.core import settings_file
from magnet.core.config import Settings, load_settings
from magnet.core.config import settings_file as path_in_use
from magnet.core.errors import ConfigError
from magnet.core.settings_file import Value, change, changed

FILE = """\
# my settings
log_level = "WARNING"   # quiet

title_retention_days = 14
extra_watched_folders = [
  'D:\\Work',   # the big disk
  "E:\\\\Scans",
]
# the end
"""


def test_only_the_lines_of_a_setting_change() -> None:
    assert changed(FILE, {"title_retention_days": 30}) == FILE.replace("= 14", "= 30")
    assert changed(FILE, {"extra_watched_folders": ["D:\\Work"]}) == FILE.replace(
        FILE[FILE.index("extra") : FILE.index("# the end")],
        "extra_watched_folders = ['D:\\Work']\n",
    )
    assert changed(FILE, {"title_retention_days": None}) == FILE.replace(
        "title_retention_days = 14\n", ""
    )
    assert changed(FILE, {"web_port": 9000}) == FILE + "web_port = 9000\n"


def test_a_new_setting_goes_before_a_table() -> None:
    text = 'log_level = "INFO"\n\n[tool]\nx = 1\n'
    after = changed(text, {"title_retention_days": 7})
    assert tomllib.loads(after) == {
        "log_level": "INFO",
        "title_retention_days": 7,
        "tool": {"x": 1},
    }


@pytest.mark.parametrize(
    "text", ["title_retention_days = ", "x = 1\nx = 2\n", 'a = """\nweb_port = 1']
)
def test_a_file_it_does_not_understand_is_left_alone(text: str) -> None:
    with pytest.raises(ConfigError, match="edit it by hand"):
        changed(text, {"title_retention_days": 7})


def test_a_setting_inside_another_value_is_not_touched() -> None:
    text = 'note = """\ntitle_retention_days = 1\n"""\n'
    with pytest.raises(ConfigError, match="edit it by hand"):  # never a wrong change
        changed(text, {"title_retention_days": 7})


_names = st.sampled_from(["log_level", "web_port", "title_retention_days", "extra_watched_folders"])
_values = st.one_of(
    st.integers(0, 99_999),
    st.floats(0, 1),
    st.lists(st.sampled_from(["C:\\a b", "D:\\it's", 'x"y', "é = [", "# no"]), max_size=3),
)


@given(st.dictionaries(_names, _values), st.dictionaries(_names, st.none() | _values))
def test_any_change_gives_the_file_that_was_meant(
    before: dict[str, Value], changes: dict[str, Value | None]
) -> None:
    text = "# a comment\n" + changed("", before)
    after = changed(text, changes)
    wanted: dict[str, object] = {**before, **changes}
    assert tomllib.loads(after) == {k: v for k, v in wanted.items() if v is not None}
    assert after.startswith("# a comment\n")


# ------------------------------------------------------------------ on the disk


def test_a_change_is_saved_and_used(isolated_env: Path) -> None:
    used: list[Settings] = []
    path = isolated_env / "Magnet" / "settings.toml"
    assert path_in_use() == path and not path.exists()
    before = load_settings(web_port=9999)
    after = change(before, {"title_retention_days": 10}, used.append)
    assert used == [after]
    assert (after.title_retention_days, after.web_port) == (10, 9999)
    assert path.read_text("utf-8") == "title_retention_days = 10\n"
    assert load_settings().title_retention_days == 10
    assert [p.name for p in path.parent.iterdir()] == ["settings.toml"]


def test_line_endings_and_letters_stay(isolated_env: Path) -> None:
    path = isolated_env / "Magnet" / "settings.toml"
    path.parent.mkdir()
    path.write_bytes("# r\u00e9glages\r\nweb_port = 9001\r\n".encode())
    change(load_settings(), {"title_retention_days": 10}, lambda _: None)
    assert path.read_bytes().decode() == (
        "# r\u00e9glages\r\nweb_port = 9001\r\ntitle_retention_days = 10\r\n"
    )


def test_a_value_that_is_not_allowed_changes_nothing(isolated_env: Path) -> None:
    path = isolated_env / "Magnet" / "settings.toml"
    path.parent.mkdir()
    path.write_text("title_retention_days = 14\n", "utf-8")
    used: list[Settings] = []
    for wrong in ({"title_retention_days": 0}, {"unsure_min_score": 0.9}):
        with pytest.raises(ConfigError):
            change(load_settings(), wrong, used.append)
    assert used == []
    assert path.read_text("utf-8") == "title_retention_days = 14\n"
    assert [p.name for p in path.parent.iterdir()] == ["settings.toml"]


def test_what_the_engine_refuses_is_not_saved(isolated_env: Path) -> None:
    def refuse(_: Settings) -> None:
        raise ConfigError("cannot watch")

    with pytest.raises(ConfigError, match="cannot watch"):
        change(load_settings(), {"title_retention_days": 10}, refuse)
    assert not path_in_use().exists()


def test_a_file_that_cannot_be_written_gives_the_old_settings_back(
    isolated_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def locked(_: object) -> None:
        raise PermissionError

    monkeypatch.setattr(settings_file, "when_free", locked)
    used: list[Settings] = []
    before = load_settings()
    with pytest.raises(ConfigError, match="could not be written"):
        change(before, {"title_retention_days": 10}, used.append)
    assert [s.title_retention_days for s in used] == [10, 30]


def test_an_environment_variable_wins_so_the_page_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MAGNET_TITLE_RETENTION_DAYS", "5")
    with pytest.raises(ConfigError, match="MAGNET_TITLE_RETENTION_DAYS"):
        change(load_settings(), {"title_retention_days": 10}, lambda _: None)
