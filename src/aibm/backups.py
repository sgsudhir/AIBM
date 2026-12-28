import hashlib
import json
import logging
import os
import sqlite3
import stat
import tempfile
import zipfile
import zlib
from contextlib import closing
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from urllib.parse import quote
from uuid import uuid4

from alembic.config import Config
from alembic.script import ScriptDirectory
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError

from aibm.models import audit_logs, backup_history, metadata
from aibm.privacy import GITHUB_SECRET_BYTES

ARCHIVE_MEMBERS = {"manifest.json", "database.sqlite", "checksums.sha256"}
MAX_MANIFEST_BYTES = 64 * 1024
MAX_CHECKSUM_BYTES = 1024
logger = logging.getLogger("aibm")


class BackupError(ValueError):
    pass


class BackupManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    format: str
    format_version: int
    app_version: str
    schema_version: str
    created_at: datetime
    database_file: str
    database_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    record_counts: dict[str, int]
    data_period_start: datetime | None
    data_period_end: datetime | None
    includes_secrets: bool


def _sha256(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def _schema_head() -> str:
    config = Config()
    config.set_main_option("script_location", str(Path(__file__).parent / "migrations"))
    heads = ScriptDirectory.from_config(config).get_heads()
    if len(heads) != 1:
        raise BackupError("Application schema has an unsupported migration history")
    return heads[0]


def _inspect_database(path: Path) -> tuple[str, dict[str, int]]:
    uri = f"file:{quote(str(path.absolute()), safe='/')}?mode=ro&immutable=1"
    try:
        with closing(sqlite3.connect(uri, uri=True)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise BackupError("Database integrity check failed")
            revisions = db.execute("SELECT version_num FROM alembic_version").fetchall()
            if revisions != [(_schema_head(),)]:
                raise BackupError("Backup schema is not supported by this application")
            actual_tables = {
                row[0]
                for row in db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                )
            }
            expected_tables = set(metadata.tables) | {"alembic_version"}
            if actual_tables != expected_tables:
                raise BackupError("Backup database tables do not match the application schema")
            unsupported = db.execute(
                "SELECT count(*) FROM sqlite_master WHERE type IN ('trigger','view')"
            ).fetchone()[0]
            if unsupported:
                raise BackupError("Backup database contains unsupported schema objects")
            counts = {
                name: db.execute(f'SELECT count(*) FROM "{name}"').fetchone()[0]
                for name in sorted(metadata.tables)
            }
    except sqlite3.DatabaseError as exc:
        raise BackupError("Backup database is invalid") from exc
    return revisions[0][0], counts


def _check_secrets(path: Path, secrets: tuple[str, ...]) -> None:
    needles = [value.encode("utf-8") for value in secrets if value]
    uri = f"file:{quote(str(path.absolute()), safe='/')}?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        for table in sorted(metadata.tables):
            for row in db.execute(f'SELECT * FROM "{table}"'):
                for value in row:
                    if isinstance(value, str):
                        value = value.encode("utf-8")
                    if isinstance(value, bytes) and (
                        any(needle in value for needle in needles)
                        or GITHUB_SECRET_BYTES.search(value)
                    ):
                        raise BackupError("Backup contains a detected secret and was not created")
    overlap = max([256, *(len(needle) for needle in needles)]) - 1
    previous = b""
    with path.open("rb") as source:
        while chunk := source.read(1024 * 1024):
            data = previous + chunk
            if any(needle in data for needle in needles) or GITHUB_SECRET_BYTES.search(data):
                raise BackupError("Backup contains a detected secret and was not created")
            previous = data[-overlap:] if overlap else b""


def _schema_signature(path: Path) -> list[tuple[str, str, str, str]]:
    uri = f"file:{quote(str(path.absolute()), safe='/')}?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        return db.execute(
            "SELECT type, name, tbl_name, sql FROM sqlite_master "
            "WHERE name NOT LIKE 'sqlite_%' AND sql IS NOT NULL ORDER BY type, name"
        ).fetchall()


def _data_period(path: Path) -> tuple[datetime | None, datetime | None]:
    uri = f"file:{quote(str(path.absolute()), safe='/')}?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        row = db.execute(
            "SELECT min(value), max(value) FROM ("
            "SELECT event_time AS value FROM usage_events UNION ALL "
            "SELECT started_at FROM sessions UNION ALL "
            "SELECT last_seen_at FROM sessions UNION ALL "
            "SELECT fetched_at FROM billing_snapshots)"
        ).fetchone()
    try:
        start = datetime.fromisoformat(row[0]) if row[0] is not None else None
        end = datetime.fromisoformat(row[1]) if row[1] is not None else None
        if (start is not None and start.utcoffset() is None) or (
            end is not None and end.utcoffset() is None
        ):
            raise ValueError("Naive timestamp")
    except (TypeError, ValueError) as exc:
        raise BackupError("Backup contains invalid data timestamps") from exc
    return start, end


def validate_archive(
    archive_path: Path,
    output_db: Path,
    *,
    max_bytes: int,
    reference_db: Path | None = None,
) -> BackupManifest:
    if archive_path.stat().st_size > max_bytes:
        raise BackupError("Backup exceeds the upload size limit")
    try:
        with zipfile.ZipFile(archive_path) as archive:
            members = archive.infolist()
            if len(members) != 3 or {item.filename for item in members} != ARCHIVE_MEMBERS:
                raise BackupError("Backup contains unexpected or duplicate archive members")
            for item in members:
                mode = item.external_attr >> 16
                if (
                    item.is_dir()
                    or stat.S_IFMT(mode) not in {0, stat.S_IFREG}
                    or item.flag_bits & 1
                ):
                    raise BackupError("Backup contains an unsupported archive member")
                if item.file_size > max_bytes:
                    raise BackupError("Backup member exceeds the size limit")
            if sum(item.file_size for item in members) > max_bytes:
                raise BackupError("Uncompressed backup exceeds the size limit")
            if archive.getinfo("manifest.json").file_size > MAX_MANIFEST_BYTES:
                raise BackupError("Backup manifest is too large")
            if archive.getinfo("checksums.sha256").file_size > MAX_CHECKSUM_BYTES:
                raise BackupError("Backup checksum file is too large")

            manifest_bytes = archive.read("manifest.json")
            try:
                manifest = BackupManifest.model_validate_json(manifest_bytes)
            except ValueError as exc:
                raise BackupError("Backup manifest is invalid") from exc
            if (
                manifest.format != "aibm-backup"
                or manifest.format_version != 1
                or manifest.database_file != "database.sqlite"
                or manifest.includes_secrets
                or manifest.app_version != version("aibm")
                or manifest.schema_version != _schema_head()
                or manifest.created_at.tzinfo is None
            ):
                raise BackupError("Backup format or version is unsupported")
            checksums = archive.read("checksums.sha256").decode("ascii")
            expected_checksums = (
                f"{hashlib.sha256(manifest_bytes).hexdigest()}  manifest.json\n"
                f"{manifest.database_sha256}  database.sqlite\n"
            )
            if checksums != expected_checksums:
                raise BackupError("Backup checksum manifest is invalid")
            with archive.open("database.sqlite") as source, output_db.open("xb") as target:
                remaining = max_bytes
                while chunk := source.read(min(1024 * 1024, remaining + 1)):
                    remaining -= len(chunk)
                    if remaining < 0:
                        raise BackupError("Extracted database exceeds the size limit")
                    target.write(chunk)
            os.chmod(output_db, 0o600)
            if _sha256(output_db) != manifest.database_sha256:
                raise BackupError("Backup database checksum does not match")
            schema, counts = _inspect_database(output_db)
            if schema != manifest.schema_version or counts != manifest.record_counts:
                raise BackupError("Backup manifest does not match its database")
            if reference_db is not None and _schema_signature(output_db) != _schema_signature(
                reference_db
            ):
                raise BackupError("Backup schema does not match the active application schema")
            if _data_period(output_db) != (manifest.data_period_start, manifest.data_period_end):
                raise BackupError("Backup data period does not match its database")
            return manifest
    except (
        zipfile.BadZipFile,
        UnicodeError,
        EOFError,
        NotImplementedError,
        zlib.error,
        sqlite3.DatabaseError,
    ) as exc:
        raise BackupError("Backup archive is invalid or corrupted") from exc


def _create_backup(
    engine: Engine,
    database_path: Path,
    backup_dir: Path,
    *,
    backup_type: str,
    max_bytes: int,
    secrets: tuple[str, ...] = (),
) -> tuple[str, BackupManifest]:
    if backup_type not in {"manual", "scheduled", "pre_restore"}:
        raise ValueError("Invalid backup type")
    backup_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not backup_dir.is_dir() or backup_dir.is_symlink():
        raise BackupError("Backup directory is not a trusted directory")
    os.chmod(backup_dir, 0o700)
    backup_id = str(uuid4())
    filename = f"{backup_type}-{backup_id}.aibm-backup"
    created_at = datetime.now(UTC)
    with tempfile.TemporaryDirectory(prefix=".backup-", dir=backup_dir) as temporary:
        work = Path(temporary)
        snapshot = work / "database.sqlite"
        source_uri = f"file:{quote(str(database_path.absolute()), safe='/')}?mode=ro"
        with (
            closing(sqlite3.connect(source_uri, uri=True)) as source,
            closing(sqlite3.connect(snapshot)) as target,
        ):
            source.backup(target)
            target.execute("VACUUM")
        os.chmod(snapshot, 0o600)
        if snapshot.stat().st_size > max_bytes:
            raise BackupError("Database exceeds the backup size limit")
        schema, counts = _inspect_database(snapshot)
        _check_secrets(snapshot, secrets)
        period_start, period_end = _data_period(snapshot)
        manifest = BackupManifest(
            format="aibm-backup",
            format_version=1,
            app_version=version("aibm"),
            schema_version=schema,
            created_at=created_at,
            database_file="database.sqlite",
            database_sha256=_sha256(snapshot),
            record_counts=counts,
            data_period_start=period_start,
            data_period_end=period_end,
            includes_secrets=False,
        )
        manifest_bytes = manifest.model_dump_json().encode("utf-8")
        checksums = (
            f"{hashlib.sha256(manifest_bytes).hexdigest()}  manifest.json\n"
            f"{manifest.database_sha256}  database.sqlite\n"
        )
        archive_path = work / filename
        with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("manifest.json", manifest_bytes)
            archive.write(snapshot, "database.sqlite")
            archive.writestr("checksums.sha256", checksums)
        os.chmod(archive_path, 0o600)
        validate_archive(
            archive_path,
            work / "verified.sqlite",
            max_bytes=max_bytes,
            reference_db=database_path,
        )
        destination = backup_dir / filename
        os.replace(archive_path, destination)
    with engine.begin() as connection:
        connection.execute(
            backup_history.insert().values(
                id=backup_id,
                created_at=created_at,
                filename=filename,
                backup_type=backup_type,
                size_bytes=destination.stat().st_size,
                sha256=_sha256(destination),
                status="success",
                schema_version=manifest.schema_version,
                triggered_by="scheduler" if backup_type == "scheduled" else "operator",
                error_message_safe=None,
            )
        )
        if backup_type != "scheduled":
            connection.execute(
                audit_logs.insert().values(
                    id=str(uuid4()),
                    created_at=created_at,
                    actor_type="operator",
                    actor_id="admin",
                    action="backup_created",
                    resource_type="backup",
                    resource_id=backup_id,
                    result="success",
                    reason_code=None,
                    metadata_json="{}",
                )
            )
    return backup_id, manifest


def create_backup(
    engine: Engine,
    database_path: Path,
    backup_dir: Path,
    *,
    backup_type: str,
    max_bytes: int,
    secrets: tuple[str, ...] = (),
) -> tuple[str, BackupManifest]:
    if backup_type not in {"manual", "scheduled", "pre_restore"}:
        raise ValueError("Invalid backup type")
    try:
        return _create_backup(
            engine,
            database_path,
            backup_dir,
            backup_type=backup_type,
            max_bytes=max_bytes,
            secrets=secrets,
        )
    except (BackupError, SQLAlchemyError, sqlite3.Error, OSError):
        logger.warning("backup_creation_failed")
        backup_id = str(uuid4())
        try:
            with engine.begin() as connection:
                connection.execute(
                    backup_history.insert().values(
                        id=backup_id,
                        created_at=datetime.now(UTC),
                        filename=f"{backup_type}-{backup_id}.aibm-backup",
                        backup_type=backup_type,
                        status="failed",
                        triggered_by="scheduler" if backup_type == "scheduled" else "operator",
                        error_message_safe="Backup creation failed",
                    )
                )
        except SQLAlchemyError:
            logger.warning("backup_failure_history_unavailable")
        raise


class RestoreRecoveryError(RuntimeError):
    """The service must remain in maintenance mode until manual recovery."""


def _checkpoint(engine: Engine) -> None:
    with engine.connect() as connection:
        result = connection.exec_driver_sql("PRAGMA wal_checkpoint(TRUNCATE)").one()
        if result[0] != 0:
            raise BackupError("Database checkpoint could not complete")


def restore_backup(
    engine: Engine,
    database_path: Path,
    backup_dir: Path,
    archive_path: Path,
    *,
    max_bytes: int,
    secrets: tuple[str, ...] = (),
) -> BackupManifest:
    database_path = database_path.absolute()
    if database_path.is_symlink() or not database_path.is_file():
        raise BackupError("Active database is not a regular file")
    with tempfile.TemporaryDirectory(prefix=".restore-", dir=database_path.parent) as temp:
        work = Path(temp)
        candidate = work / "candidate.sqlite"
        manifest = validate_archive(
            archive_path, candidate, max_bytes=max_bytes, reference_db=database_path
        )
        _check_secrets(candidate, secrets)
        pre_id, pre_manifest = create_backup(
            engine,
            database_path,
            backup_dir,
            backup_type="pre_restore",
            max_bytes=max_bytes,
            secrets=secrets,
        )
        pre_file = backup_dir / f"pre_restore-{pre_id}.aibm-backup"
        _checkpoint(engine)
        engine.dispose()
        previous = database_path.parent / f".aibm-pre-restore-{uuid4()}.sqlite"
        os.link(database_path, previous)
        replaced = False
        try:
            os.replace(candidate, database_path)
            replaced = True
            _inspect_database(database_path)
            now = datetime.now(UTC)
            with engine.begin() as connection:
                connection.execute(
                    backup_history.insert().values(
                        id=pre_id,
                        created_at=pre_manifest.created_at,
                        filename=pre_file.name,
                        backup_type="pre_restore",
                        size_bytes=pre_file.stat().st_size,
                        sha256=_sha256(pre_file),
                        status="success",
                        schema_version=pre_manifest.schema_version,
                        triggered_by="operator",
                        error_message_safe=None,
                    )
                )
                connection.execute(
                    audit_logs.insert().values(
                        id=str(uuid4()),
                        created_at=now,
                        actor_type="operator",
                        actor_id="admin",
                        action="backup_restored",
                        resource_type="database",
                        resource_id=None,
                        result="success",
                        reason_code=None,
                        metadata_json=json.dumps({"pre_restore_backup_id": pre_id}),
                    )
                )
            previous.unlink()
            return manifest
        except Exception:
            if replaced:
                try:
                    _checkpoint(engine)
                    engine.dispose()
                    os.replace(previous, database_path)
                    _inspect_database(database_path)
                except (OSError, sqlite3.Error, SQLAlchemyError, BackupError) as recovery_error:
                    raise RestoreRecoveryError(
                        "Restore recovery failed; service remains in maintenance mode"
                    ) from recovery_error
            elif previous.exists():
                previous.unlink()
            raise
