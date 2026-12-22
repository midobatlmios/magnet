"""Alembic environment.

The connection comes from ``config.attributes["connection"]`` when called through
``magnet.database.migrate`` (normal path). When run from the ``alembic`` command
line, the database path comes from Magnet's settings.
"""

from __future__ import annotations

from alembic import context
from sqlalchemy.engine import Connection

from magnet.database.models import Base, is_mapped

target_metadata = Base.metadata


def _run(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        render_as_batch=True,  # SQLite cannot ALTER most things in place
        compare_type=True,
        include_name=is_mapped,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connection = context.config.attributes.get("connection")
    if connection is not None:
        _run(connection)
        return

    from magnet.core.config import load_settings
    from magnet.database.engine import create_db_engine

    engine = create_db_engine(load_settings().db_path)
    try:
        with engine.connect() as conn:
            _run(conn)
    finally:
        engine.dispose()


if context.is_offline_mode():
    raise RuntimeError("Offline (SQL script) migrations are not supported")
run_migrations_online()
