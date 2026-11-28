"""Magnet's exception hierarchy.

Every error Magnet raises on purpose derives from ``MagnetError``, so callers can
catch Magnet failures without swallowing unrelated bugs (spec §17: no silent failure).
"""

from __future__ import annotations


class MagnetError(Exception):
    """Base class for all Magnet errors."""


class ConfigError(MagnetError):
    """Settings are missing, malformed or out of range."""


class DatabaseError(MagnetError):
    """The database could not be opened, migrated or written."""


class CollectorError(MagnetError):
    """A collector failed and stopped producing observations."""
