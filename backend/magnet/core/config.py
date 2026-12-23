"""Settings from defaults, a TOML settings file and ``MAGNET_*`` environment variables.

Precedence, highest first: explicit overrides passed to ``load_settings`` >
environment variables > settings file > defaults.

No user path is hardcoded (spec §17): the data folder defaults to
``%LOCALAPPDATA%\\Magnet`` resolved from the environment at load time.
Only settings needed so far live here; later tasks add theirs.
"""

from __future__ import annotations

import os
from contextvars import ContextVar
from pathlib import Path
from typing import Literal

from pydantic import Field, ValidationError, model_validator
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    TomlConfigSettingsSource,
)

from magnet.core.errors import ConfigError

ENV_PREFIX = "MAGNET_"
SETTINGS_FILE_NAME = "settings.toml"

LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR"]
KnownFolder = Literal["desktop", "downloads", "pictures", "screenshots"]


def _default_known_folders() -> list[KnownFolder]:
    return ["desktop", "downloads", "pictures", "screenshots"]


# The TOML file used by the Settings instance currently being built.
_toml_file: ContextVar[Path | None] = ContextVar("_toml_file", default=None)


def default_data_dir() -> Path:
    """``%LOCALAPPDATA%\\Magnet``; falls back to ``~/.magnet`` where LOCALAPPDATA is unset."""
    local = os.environ.get("LOCALAPPDATA")
    if local:
        return Path(local) / "Magnet"
    return Path.home() / ".magnet"


class Settings(BaseSettings):
    """All runtime settings. Instances are immutable; build them with ``load_settings``."""

    model_config = SettingsConfigDict(
        env_prefix=ENV_PREFIX,
        extra="forbid",
        frozen=True,
        validate_default=True,
    )

    data_dir: Path = Field(default_factory=default_data_dir)
    log_level: LogLevel = "INFO"
    log_to_console: bool = False
    # Spec §10: titles and paths may appear in logs only at DEBUG and only when this is on.
    debug_sensitive_logging: bool = False
    # Spec §10: bind is always 127.0.0.1; only the port is configurable.
    web_port: int = Field(default=8765, ge=1024, le=65535)
    # Spec §10: raw window titles cleared after this many days.
    title_retention_days: int = Field(default=30, ge=1, le=3650)
    # Spec §5.2: safety-net poll behind the window hooks.
    window_poll_interval_s: float = Field(default=5.0, ge=1.0, le=60.0)
    # Spec §5.2: idle after this long without keyboard or mouse input.
    idle_threshold_s: int = Field(default=300, ge=30, le=7200)
    idle_check_interval_s: float = Field(default=5.0, ge=1.0, le=60.0)
    # Spec §5.3: known folders watched by default, plus any extra folders.
    watched_known_folders: list[KnownFolder] = Field(default_factory=_default_known_folders)
    extra_watched_folders: list[Path] = Field(default_factory=list)
    # Spec §5.3: a file is stable after N unchanged looks this far apart.
    stability_checks: int = Field(default=3, ge=1, le=20)
    stability_interval_s: float = Field(default=1.0, ge=0.2, le=30.0)
    dedup_window_s: float = Field(default=2.0, ge=0.5, le=30.0)
    # Spec §5.3: periodic rescan of watched folders.
    rescan_interval_s: float = Field(default=900.0, ge=60.0, le=86_400.0)
    # Spec §5.4: larger files get a hash of three pieces only.
    hash_partial_over_mb: int = Field(default=512, ge=16, le=1_000_000)
    # Spec §5.6: a decision is automatic from this score and this lead over the next
    # project; below the last one nothing is even a guess.
    auto_min_score: float = Field(default=0.60, ge=0.0, le=1.0)
    auto_min_margin: float = Field(default=0.20, ge=0.0, le=1.0)
    unsure_min_score: float = Field(default=0.25, ge=0.0, le=1.0)

    @model_validator(mode="after")
    def _guesses_below_decisions(self) -> Settings:
        if self.unsure_min_score > self.auto_min_score:
            raise ValueError("unsure_min_score cannot be above auto_min_score")
        return self

    @property
    def db_path(self) -> Path:
        return self.data_dir / "magnet.db"

    @property
    def log_dir(self) -> Path:
        return self.data_dir / "logs"

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        sources: list[PydanticBaseSettingsSource] = [init_settings, env_settings]
        toml_path = _toml_file.get()
        if toml_path is not None:
            sources.append(TomlConfigSettingsSource(settings_cls, toml_file=toml_path))
        return tuple(sources)


def resolve_settings_file(explicit: Path | None = None) -> Path | None:
    """Pick the settings file: explicit path > ``MAGNET_CONFIG_FILE`` > data dir default.

    An explicit or env-named file must exist; the default one is optional.
    """
    named = explicit or (
        Path(os.environ[f"{ENV_PREFIX}CONFIG_FILE"])
        if os.environ.get(f"{ENV_PREFIX}CONFIG_FILE")
        else None
    )
    if named is not None:
        if not named.is_file():
            raise ConfigError(f"settings file not found: {named}")
        return named
    default = _default_file()
    return default if default.is_file() else None


def _default_file() -> Path:
    data_dir = Path(os.environ.get(f"{ENV_PREFIX}DATA_DIR") or default_data_dir())
    return data_dir / SETTINGS_FILE_NAME


def settings_file() -> Path:
    """The settings file in use, or the one a first change creates."""
    return resolve_settings_file() or _default_file()


def load_settings(config_file: Path | None = None, **overrides: object) -> Settings:
    """Build Settings from overrides, environment and settings file.

    Raises ``ConfigError`` with every problem listed if validation fails.
    """
    path = resolve_settings_file(config_file)
    token = _toml_file.set(path)
    try:
        return Settings(**overrides)  # type: ignore[arg-type]
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(p) for p in err['loc']) or '<root>'}: {err['msg']}"
            for err in exc.errors()
        )
        source = f" (settings file: {path})" if path else ""
        raise ConfigError(f"invalid settings{source}: {problems}") from exc
    except (OSError, ValueError) as exc:  # unreadable or malformed TOML
        raise ConfigError(f"could not read settings file {path}: {exc}") from exc
    finally:
        _toml_file.reset(token)
