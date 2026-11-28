from __future__ import annotations

from pathlib import Path

import pytest

from magnet.core.config import load_settings
from magnet.core.errors import ConfigError


def test_defaults_use_localappdata(isolated_env: Path) -> None:
    s = load_settings()
    assert s.data_dir == isolated_env / "Magnet"
    assert s.db_path == isolated_env / "Magnet" / "magnet.db"
    assert s.log_level == "INFO"
    assert s.debug_sensitive_logging is False
    assert s.title_retention_days == 30
    assert s.web_port == 8765


def test_fallback_without_localappdata(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LOCALAPPDATA")
    assert load_settings().data_dir == Path.home() / ".magnet"


def test_env_overrides_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MAGNET_LOG_LEVEL", "DEBUG")
    monkeypatch.setenv("MAGNET_WEB_PORT", "9000")
    s = load_settings()
    assert s.log_level == "DEBUG"
    assert s.web_port == 9000


def test_explicit_settings_file(tmp_path: Path) -> None:
    f = tmp_path / "custom.toml"
    f.write_text('title_retention_days = 14\nlog_level = "WARNING"\n', encoding="utf-8")
    s = load_settings(config_file=f)
    assert s.title_retention_days == 14
    assert s.log_level == "WARNING"


def test_default_settings_file_in_data_dir(isolated_env: Path) -> None:
    data = isolated_env / "Magnet"
    data.mkdir()
    (data / "settings.toml").write_text("web_port = 9100\n", encoding="utf-8")
    assert load_settings().web_port == 9100


def test_settings_file_from_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    f = tmp_path / "env.toml"
    f.write_text("web_port = 9200\n", encoding="utf-8")
    monkeypatch.setenv("MAGNET_CONFIG_FILE", str(f))
    assert load_settings().web_port == 9200


def test_precedence_override_over_env_over_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    f = tmp_path / "s.toml"
    f.write_text('web_port = 9001\nlog_level = "ERROR"\ntitle_retention_days = 7\n', "utf-8")
    monkeypatch.setenv("MAGNET_WEB_PORT", "9002")
    monkeypatch.setenv("MAGNET_LOG_LEVEL", "WARNING")
    s = load_settings(config_file=f, web_port=9003)
    assert s.web_port == 9003  # override wins
    assert s.log_level == "WARNING"  # env beats file
    assert s.title_retention_days == 7  # file beats default


def test_unicode_data_dir(tmp_path: Path) -> None:
    d = tmp_path / "Technique Résistances"
    s = load_settings(data_dir=d)
    assert s.db_path == d / "magnet.db"


@pytest.mark.parametrize(
    ("content", "fragment"),
    [
        ("web_port = 80\n", "web_port"),
        ("title_retention_days = 0\n", "title_retention_days"),
        ('log_level = "LOUD"\n', "log_level"),
        ("unknown_key = 1\n", "unknown_key"),
    ],
)
def test_invalid_values_raise_config_error(tmp_path: Path, content: str, fragment: str) -> None:
    f = tmp_path / "bad.toml"
    f.write_text(content, encoding="utf-8")
    with pytest.raises(ConfigError, match=fragment):
        load_settings(config_file=f)


def test_malformed_toml_raises_config_error(tmp_path: Path) -> None:
    f = tmp_path / "broken.toml"
    f.write_text("web_port = = 1\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_settings(config_file=f)


def test_missing_explicit_file_raises(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="not found"):
        load_settings(config_file=tmp_path / "nope.toml")


def test_settings_are_frozen() -> None:
    s = load_settings()
    with pytest.raises(Exception):  # noqa: B017 - pydantic raises ValidationError
        s.web_port = 1
