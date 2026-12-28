import asyncio
import csv
import hashlib
import io
import json
import sqlite3
import stat
import threading
import zipfile
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import Engine, select

from aibm import backup_api, backups
from aibm.backups import BackupError, create_backup, restore_backup, validate_archive
from aibm.config import Settings
from aibm.database import create_database_engine
from aibm.maintenance import Maintenance
from aibm.models import backup_history
from aibm.models import settings as aibm_settings


@pytest.fixture
def database(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[Engine, Path]]:
    path = tmp_path / "active.sqlite"
    monkeypatch.setenv("AIBM_DATABASE_PATH", str(path))
    command.upgrade(Config("alembic.ini"), "head")
    engine = create_database_engine(Settings(database_path=path))
    yield engine, path
    engine.dispose()


def test_backup_creates_verified_archive_and_history(
    database: tuple[Engine, Path], tmp_path: Path
) -> None:
    engine, path = database
    backup_id, manifest = create_backup(
        engine, path, tmp_path / "backups", backup_type="manual", max_bytes=1024 * 1024
    )
    with engine.connect() as connection:
        record = (
            connection.execute(select(backup_history).where(backup_history.c.id == backup_id))
            .mappings()
            .one()
        )
        assert (
            connection.exec_driver_sql(
                "SELECT count(*) FROM audit_logs WHERE action='backup_created' AND resource_id=?",
                (backup_id,),
            ).scalar_one()
            == 1
        )
    archive_path = tmp_path / "backups" / record["filename"]
    result = validate_archive(archive_path, tmp_path / "restored.sqlite", max_bytes=1024 * 1024)
    assert result == manifest
    assert result.includes_secrets is False
    assert result.record_counts["sessions"] == 0
    assert archive_path.stat().st_mode & 0o777 == 0o600


def test_validation_rejects_traversal_and_tampered_checksums(
    database: tuple[Engine, Path], tmp_path: Path
) -> None:
    engine, path = database
    with zipfile.ZipFile(tmp_path / "bad.aibm-backup", "w") as archive:
        archive.writestr("../database.sqlite", b"bad")
        archive.writestr("manifest.json", "{}")
        archive.writestr("checksums.sha256", "")
    with pytest.raises(BackupError, match="unexpected"):
        validate_archive(tmp_path / "bad.aibm-backup", tmp_path / "bad.sqlite", max_bytes=1048576)

    backup_id, _ = create_backup(
        engine, path, tmp_path / "backups", backup_type="manual", max_bytes=1048576
    )
    archive_path = tmp_path / "backups" / f"manual-{backup_id}.aibm-backup"
    with zipfile.ZipFile(archive_path) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        db = archive.read("database.sqlite")
    manifest["database_sha256"] = "0" * 64
    with zipfile.ZipFile(tmp_path / "tampered.aibm-backup", "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.writestr("database.sqlite", db)
        archive.writestr("checksums.sha256", "")
    with pytest.raises(BackupError, match="checksum"):
        validate_archive(
            tmp_path / "tampered.aibm-backup", tmp_path / "tampered.sqlite", max_bytes=1048576
        )


def test_validation_rejects_symlink_and_oversized_archives(tmp_path: Path) -> None:
    archive_path = tmp_path / "symlink.aibm-backup"
    link = zipfile.ZipInfo("database.sqlite")
    link.create_system = 3
    link.external_attr = (stat.S_IFLNK | 0o777) << 16
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr(link, "target")
        archive.writestr("manifest.json", "{}")
        archive.writestr("checksums.sha256", "")
    with pytest.raises(BackupError, match="unsupported archive member"):
        validate_archive(archive_path, tmp_path / "link.sqlite", max_bytes=1048576)
    with pytest.raises(BackupError, match="size limit"):
        validate_archive(archive_path, tmp_path / "large.sqlite", max_bytes=1)


def test_backup_rejects_configured_secret_in_database(
    database: tuple[Engine, Path], tmp_path: Path
) -> None:
    engine, path = database
    secret = "test-token-unique-please-do-not-use"
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "INSERT INTO settings (key, value_json, updated_at) VALUES (?, ?, ?)",
            ("unexpected_secret", secret, "2026-01-01T00:00:00.000000Z"),
        )
    with pytest.raises(BackupError, match="secret"):
        create_backup(
            engine,
            path,
            tmp_path / "backups",
            backup_type="manual",
            max_bytes=1048576,
            secrets=(secret,),
        )
    assert not list((tmp_path / "backups").glob("*.aibm-backup"))


def test_backup_rejects_github_token_even_if_not_configured(
    database: tuple[Engine, Path], tmp_path: Path
) -> None:
    engine, path = database
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "INSERT INTO settings (key, value_json, updated_at) VALUES (?, ?, ?)",
            ("unexpected_secret", "ghp_" + "X" * 36, "2026-01-01T00:00:00.000000Z"),
        )
    with pytest.raises(BackupError, match="secret"):
        create_backup(engine, path, tmp_path / "backups", backup_type="manual", max_bytes=1048576)


def test_backup_reports_and_validates_observation_period(
    database: tuple[Engine, Path], tmp_path: Path
) -> None:
    engine, path = database
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "INSERT INTO billing_snapshots "
            "(id, account_login, period_year, period_month, fetched_at, api_version, status) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("first", "account", 2026, 1, "2026-01-01T00:00:00.000000Z", "v1", "success"),
        )
        connection.exec_driver_sql(
            "INSERT INTO billing_snapshots "
            "(id, account_login, period_year, period_month, fetched_at, api_version, status) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("last", "account", 2026, 2, "2026-02-01T00:00:00.000000Z", "v1", "success"),
        )
    backup_id, manifest = create_backup(
        engine, path, tmp_path / "backups", backup_type="manual", max_bytes=1048576
    )
    assert manifest.data_period_start == datetime(2026, 1, 1, tzinfo=UTC)
    assert manifest.data_period_end == datetime(2026, 2, 1, tzinfo=UTC)
    original = tmp_path / "backups" / f"manual-{backup_id}.aibm-backup"
    with zipfile.ZipFile(original) as archive:
        values = json.loads(archive.read("manifest.json"))
        db = archive.read("database.sqlite")
    values["data_period_start"] = "2025-01-01T00:00:00Z"
    encoded = json.dumps(values).encode()
    checksums = (
        f"{hashlib.sha256(encoded).hexdigest()}  manifest.json\n"
        f"{values['database_sha256']}  database.sqlite\n"
    )
    tampered = tmp_path / "period.aibm-backup"
    with zipfile.ZipFile(tampered, "w") as archive:
        archive.writestr("manifest.json", encoded)
        archive.writestr("database.sqlite", db)
        archive.writestr("checksums.sha256", checksums)
    with pytest.raises(BackupError, match="data period"):
        validate_archive(tampered, tmp_path / "period.sqlite", max_bytes=1048576)


def test_restore_preserves_pre_restore_archive_and_audits(
    database: tuple[Engine, Path], tmp_path: Path
) -> None:
    engine, path = database
    directory = tmp_path / "backups"
    backup_id, _ = create_backup(engine, path, directory, backup_type="manual", max_bytes=1048576)
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "INSERT INTO settings (key, value_json, updated_at) VALUES (?, ?, ?)",
            ("after_backup", "true", "2026-01-01T00:00:00.000000Z"),
        )
    restore_backup(
        engine,
        path,
        directory,
        directory / f"manual-{backup_id}.aibm-backup",
        max_bytes=1048576,
    )
    with engine.connect() as connection:
        assert connection.exec_driver_sql("SELECT count(*) FROM settings").scalar_one() == 0
        assert (
            connection.exec_driver_sql(
                "SELECT count(*) FROM audit_logs WHERE action='backup_restored'"
            ).scalar_one()
            == 1
        )
        pre_name = connection.exec_driver_sql(
            "SELECT filename FROM backup_history WHERE backup_type='pre_restore'"
        ).scalar_one()
    validate_archive(directory / pre_name, tmp_path / "pre.sqlite", max_bytes=1048576)


def test_restore_rolls_back_after_replacement_failure(
    database: tuple[Engine, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine, path = database
    directory = tmp_path / "backups"
    backup_id, _ = create_backup(engine, path, directory, backup_type="manual", max_bytes=1048576)
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "INSERT INTO settings (key, value_json, updated_at) VALUES (?, ?, ?)",
            ("preserved", "true", "2026-01-01T00:00:00.000000Z"),
        )
    inspect = backups._inspect_database
    failed = False

    def fail_once(target: Path) -> tuple[str, dict[str, int]]:
        nonlocal failed
        if target == path and not failed:
            failed = True
            raise BackupError("simulated failure")
        return inspect(target)

    monkeypatch.setattr(backups, "_inspect_database", fail_once)
    with pytest.raises(BackupError, match="simulated"):
        restore_backup(
            engine,
            path,
            directory,
            directory / f"manual-{backup_id}.aibm-backup",
            max_bytes=1048576,
        )
    with engine.connect() as connection:
        assert (
            connection.exec_driver_sql(
                "SELECT value_json FROM settings WHERE key='preserved'"
            ).scalar_one()
            == "true"
        )


def test_backup_api_requires_admin_and_explicit_restore_confirmation(
    database: tuple[Engine, Path], tmp_path: Path
) -> None:
    from aibm.main import create_app

    engine, path = database
    token = "this-is-an-example-admin-token-32-characters"
    settings = Settings(
        database_path=path,
        backup_directory=tmp_path / "backups",
        backup_admin_token=SecretStr(token),
        billing_poll_interval_seconds=0,
    )
    headers = {"Authorization": f"Bearer {token}"}
    with TestClient(create_app(settings)) as client:
        assert client.get("/api/v1/backups").status_code == 401
        denied = client.post("/api/v1/backups", headers={"Authorization": "Bearer bad"})
        assert denied.status_code == 401
        created = client.post("/api/v1/backups", headers=headers)
        assert created.status_code == 201
        backup_id = created.json()["id"]
        response = client.get(f"/api/v1/backups/{backup_id}/download", headers=headers)
        assert response.status_code == 200
        staged = client.post(
            "/api/v1/backups/validate?filename=archive.aibm-backup",
            headers=headers,
            content=response.content,
        )
        assert staged.status_code == 201
        stage_id = staged.json()["id"]
        with engine.begin() as connection:
            connection.exec_driver_sql(
                "INSERT INTO settings (key, value_json, updated_at) VALUES (?, ?, ?)",
                ("after_archive", "true", "2026-01-01T00:00:00.000000Z"),
            )
        refused = client.post(
            f"/api/v1/backups/{stage_id}/restore", headers=headers, json={"confirmation": "yes"}
        )
        assert refused.status_code == 422
        with engine.connect() as connection:
            assert (
                connection.exec_driver_sql(
                    "SELECT count(*) FROM settings WHERE key='after_archive'"
                ).scalar_one()
                == 1
            )
        engine.dispose()
        restored = client.post(
            f"/api/v1/backups/{stage_id}/restore",
            headers=headers,
            json={"confirmation": "RESTORE DATABASE"},
        )
        assert restored.status_code == 200
        with engine.connect() as connection:
            assert (
                connection.exec_driver_sql(
                    "SELECT count(*) FROM settings WHERE key='after_archive'"
                ).scalar_one()
                == 0
            )


@pytest.mark.parametrize(
    "alteration",
    [
        "ALTER TABLE settings ADD COLUMN unrelated TEXT",
        "ALTER TABLE sessions DROP COLUMN started_at",
    ],
)
def test_valid_checksum_does_not_allow_altered_schema(
    database: tuple[Engine, Path], tmp_path: Path, alteration: str
) -> None:
    engine, path = database
    directory = tmp_path / "backups"
    backup_id, _ = create_backup(engine, path, directory, backup_type="manual", max_bytes=1048576)
    original = directory / f"manual-{backup_id}.aibm-backup"
    with zipfile.ZipFile(original) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        db_path = tmp_path / "altered.sqlite"
        db_path.write_bytes(archive.read("database.sqlite"))
    with sqlite3.connect(db_path) as db:
        db.execute(alteration)
    db.close()
    manifest["database_sha256"] = hashlib.sha256(db_path.read_bytes()).hexdigest()
    encoded = json.dumps(manifest).encode()
    checksums = (
        f"{hashlib.sha256(encoded).hexdigest()}  manifest.json\n"
        f"{manifest['database_sha256']}  database.sqlite\n"
    )
    forged = tmp_path / "forged.aibm-backup"
    with zipfile.ZipFile(forged, "w") as archive:
        archive.writestr("manifest.json", encoded)
        archive.write(db_path, "database.sqlite")
        archive.writestr("checksums.sha256", checksums)
    with pytest.raises(BackupError, match="schema"):
        validate_archive(forged, tmp_path / "forged.sqlite", max_bytes=1048576, reference_db=path)


def test_online_backup_while_database_is_receiving_writes(
    database: tuple[Engine, Path], tmp_path: Path
) -> None:
    engine, path = database
    started = threading.Event()
    done = threading.Event()
    failures: list[Exception] = []

    def writer() -> None:
        try:
            for index in range(50):
                with engine.begin() as connection:
                    connection.exec_driver_sql(
                        "INSERT INTO settings (key, value_json, updated_at) VALUES (?, ?, ?)",
                        (f"event-{index}", "true", "2026-01-01T00:00:00.000000Z"),
                    )
                started.set()
        except Exception as exc:
            failures.append(exc)
        finally:
            done.set()

    thread = threading.Thread(target=writer)
    thread.start()
    assert started.wait(5)
    try:
        backup_id, manifest = create_backup(
            engine, path, tmp_path / "backups", backup_type="manual", max_bytes=1048576
        )
    finally:
        thread.join(timeout=10)
    assert done.is_set()
    assert not failures
    snapshot = tmp_path / "online.sqlite"
    validate_archive(
        tmp_path / "backups" / f"manual-{backup_id}.aibm-backup",
        snapshot,
        max_bytes=1048576,
        reference_db=path,
    )
    with sqlite3.connect(snapshot) as db:
        count = db.execute("SELECT count(*) FROM settings").fetchone()[0]
    assert 1 <= count <= 50
    assert manifest.record_counts["settings"] == count


def test_legacy_schedule_does_not_run_or_delete_existing_backups(
    database: tuple[Engine, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import time
    from types import SimpleNamespace

    import aibm.main as main

    engine, path = database
    directory = tmp_path / "backups"
    monkeypatch.setenv("AIBM_BACKUP_SCHEDULE_ENABLED", "true")
    settings = Settings(
        database_path=path,
        backup_directory=directory,
        billing_poll_interval_seconds=0,
    )
    old_id, _ = create_backup(engine, path, directory, backup_type="scheduled", max_bytes=1048576)
    with engine.begin() as connection:
        connection.execute(
            aibm_settings.insert().values(
                key="backup_schedule",
                value_json='{"enabled":true,"hour":0,"minute":0,"keep_daily":1,'
                '"keep_weekly":0,"keep_monthly":0}',
                updated_at=datetime.now(UTC),
            )
        )
    real_asyncio = asyncio

    async def fast_sleep(_seconds: float) -> None:
        await real_asyncio.sleep(0.01)

    monkeypatch.setattr(
        main,
        "asyncio",
        SimpleNamespace(sleep=fast_sleep, create_task=asyncio.create_task, gather=asyncio.gather),
    )
    with TestClient(main.create_app(settings)) as client:
        time.sleep(0.2)
        assert client.get("/api/v1/backups/schedule").status_code == 404
    with engine.connect() as connection:
        rows = connection.execute(select(backup_history)).mappings().all()
    assert len(rows) == 1
    assert rows[0]["id"] == old_id
    assert rows[0]["status"] == "success"
    assert (directory / f"scheduled-{old_id}.aibm-backup").is_file()


def test_csv_export_labels_sources_and_escapes_spreadsheet_formulas(
    database: tuple[Engine, Path], tmp_path: Path
) -> None:
    from aibm.main import create_app

    engine, path = database
    token = "this-is-an-example-admin-token-32-characters"
    settings = Settings(
        database_path=path,
        backup_directory=tmp_path / "backups",
        backup_admin_token=SecretStr(token),
        billing_poll_interval_seconds=0,
    )
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "INSERT INTO sessions "
            "(id, source, model_summary, started_at, last_seen_at, input_tokens, output_tokens, "
            "cached_tokens, estimated_credits, estimated_credits_available, "
            "attribution_confidence, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "session",
                "unknown",
                "=formula",
                "2026-12-01T00:00:00.000000Z",
                "2026-12-01T00:00:00.000000Z",
                1,
                2,
                0,
                "0",
                False,
                "unattributed",
                "unknown",
            ),
        )
    with TestClient(create_app(settings)) as client:
        response = client.get(
            "/api/v1/exports/usage.csv?kind=sessions&start=2026-12-01&end=2026-12-31",
            headers={"Authorization": f"Bearer {token}"},
        )
    assert response.status_code == 200
    rows = list(csv.DictReader(io.StringIO(response.text)))
    assert rows[0]["data_source"] == "otel_estimate"
    assert rows[0]["model_summary"] == "'=formula"


def test_maintenance_waits_for_inflight_work_and_rejects_new_operations() -> None:
    async def run() -> None:
        gate = Maintenance()
        async with gate.operation() as allowed:
            assert allowed
            maintenance = asyncio.create_task(gate.begin())
            await asyncio.sleep(0)
            assert not maintenance.done()
            async with gate.operation() as next_allowed:
                assert not next_allowed
        assert await maintenance
        async with gate.operation() as allowed:
            assert not allowed
        await gate.end()
        async with gate.operation() as allowed:
            assert allowed

    asyncio.run(run())


def test_restore_recovery_failure_keeps_app_in_maintenance(
    database: tuple[Engine, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aibm.main import create_app

    _engine, path = database
    token = "this-is-an-example-admin-token-32-characters"
    settings = Settings(
        database_path=path,
        backup_directory=tmp_path / "backups",
        backup_admin_token=SecretStr(token),
        billing_poll_interval_seconds=0,
    )
    headers = {"Authorization": f"Bearer {token}"}

    def fail_recovery(*args: object, **kwargs: object) -> None:
        raise backups.RestoreRecoveryError("simulated failure")

    with TestClient(create_app(settings)) as client:
        created = client.post("/api/v1/backups", headers=headers).json()
        archive = client.get(f"/api/v1/backups/{created['id']}/download", headers=headers).content
        staged = client.post(
            "/api/v1/backups/validate?filename=archive.aibm-backup",
            headers=headers,
            content=archive,
        ).json()
        monkeypatch.setattr(backup_api, "restore_backup", fail_recovery)
        response = client.post(
            f"/api/v1/backups/{staged['id']}/restore",
            headers=headers,
            json={"confirmation": "RESTORE DATABASE"},
        )
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "RESTORE_RECOVERY_FAILED"
        assert client.get("/ready").status_code == 503
        assert client.get("/health").status_code == 200
