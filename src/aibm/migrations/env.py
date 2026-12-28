from alembic import context

from aibm.config import Settings
from aibm.database import create_database_engine
from aibm.models import metadata

config = context.config


def run_migrations_online() -> None:
    engine = create_database_engine(Settings(), allow_create=True)
    try:
        with engine.connect() as connection:
            context.configure(connection=connection, target_metadata=metadata)
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()


if context.is_offline_mode():
    raise RuntimeError("Offline migrations are not supported")
else:
    run_migrations_online()
