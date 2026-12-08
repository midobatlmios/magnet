"""Magnet: local-first project memory for Windows."""

from magnet._pure_sqlalchemy import install as _install

_install()  # before anything imports sqlalchemy (D19)
