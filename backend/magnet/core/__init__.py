"""Core utilities: config, JSON logging, injectable clock, errors."""

from magnet.core.clock import Clock, FakeClock, SystemClock
from magnet.core.config import Settings, load_settings
from magnet.core.errors import CollectorError, ConfigError, DatabaseError, MagnetError

__all__ = [
    "Clock",
    "CollectorError",
    "ConfigError",
    "DatabaseError",
    "FakeClock",
    "MagnetError",
    "Settings",
    "SystemClock",
    "load_settings",
]
