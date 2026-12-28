import os
import sqlite3
from pathlib import Path
from urllib.parse import quote

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.pool import QueuePool

from aibm.config import Settings


def create_database_engine(settings: Settings, *, allow_create: bool = False) -> Engine:
    path = settings.database_path.absolute()

    def connect() -> sqlite3.Connection:
        if allow_create:
            try:
                fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError:
                pass
            else:
                os.close(fd)
            return sqlite3.connect(
                path,
                timeout=settings.sqlite_busy_timeout_ms / 1000,
                check_same_thread=False,
            )
        uri = f"file:{quote(str(path), safe='/')}?mode=rw"
        return sqlite3.connect(
            uri,
            uri=True,
            timeout=settings.sqlite_busy_timeout_ms / 1000,
            check_same_thread=False,
        )

    engine = create_engine("sqlite://", creator=connect, poolclass=QueuePool)

    @event.listens_for(engine, "connect")
    def configure_sqlite(dbapi_connection: sqlite3.Connection, _connection_record: object) -> None:
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute(f"PRAGMA busy_timeout={settings.sqlite_busy_timeout_ms}")
            cursor.execute("PRAGMA journal_mode=WAL")
            if cursor.fetchone()[0].lower() != "wal":
                raise sqlite3.OperationalError("SQLite WAL mode could not be enabled")
        finally:
            cursor.close()

    return engine


def schema_is_current(engine: Engine) -> bool:
    config = Config()
    config.set_main_option("script_location", str(Path(__file__).parent / "migrations"))
    expected = set(ScriptDirectory.from_config(config).get_heads())
    with engine.connect() as connection:
        actual = set(connection.execute(text("SELECT version_num FROM alembic_version")).scalars())
    return bool(expected) and actual == expected
