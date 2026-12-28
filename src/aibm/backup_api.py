import asyncio
import hashlib
import hmac
import json
import logging
import os
import sqlite3
import tempfile
import threading
import time
from datetime import UTC, date, datetime
from pathlib import Path
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, ConfigDict
from sqlalchemy import Engine, desc, select
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool

from aibm.backups import (
    BackupError,
    BackupManifest,
    RestoreRecoveryError,
    _check_secrets,
    _sha256,
    create_backup,
    restore_backup,
    validate_archive,
)
from aibm.config import Settings
from aibm.exports import ExportKind, export_csv
from aibm.maintenance import Maintenance
from aibm.models import audit_logs, backup_history

logger = logging.getLogger("aibm")


class RestoreRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirmation: str


class BackupRecord(BaseModel):
    id: str
    created_at: datetime
    backup_type: str
    size_bytes: int | None
    schema_version: str | None
    status: str
    error_message_safe: str | None


class BackupResponse(BaseModel):
    id: str
    manifest: BackupManifest


class RestoreResponse(BaseModel):
    restored: bool
    manifest: BackupManifest


class BackupAuthorizationError(Exception):
    def __init__(self, status_code: int, code: str, message: str) -> None:
        self.status_code = status_code
        self.code = code
        self.message = message


def _failure(code: str, message: str, status_code: int) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"error": {"code": code, "message": message, "details": {}}},
    )


def backup_router(engine: Engine, settings: Settings, maintenance: Maintenance) -> APIRouter:
    staged: dict[str, tuple[Path, str]] = {}
    attempts: dict[str, list[float]] = {}
    mutations: dict[str, list[float]] = {}
    attempt_lock = threading.Lock()
    mutation_lock = threading.Lock()
    secrets = settings.secret_values()

    def require_admin(request: Request, authorization: str | None = Header(default=None)) -> None:
        token = settings.backup_admin_token
        if token is None or not token.get_secret_value():
            raise BackupAuthorizationError(
                503, "BACKUP_ADMIN_NOT_CONFIGURED", "Backup administrator access is not configured."
            )
        client = request.client.host if request.client else "unknown"
        now = time.monotonic()
        supplied = (
            authorization[len("Bearer ") :]
            if authorization and authorization.startswith("Bearer ")
            else ""
        )
        supplied_digest = hashlib.sha256(supplied.encode()).digest()
        valid = hmac.compare_digest(
            supplied_digest,
            hashlib.sha256(token.get_secret_value().encode()).digest(),
        )
        insufficient = any(
            candidate is not None
            and hmac.compare_digest(
                supplied_digest, hashlib.sha256(candidate.get_secret_value().encode()).digest()
            )
            for candidate in (settings.api_read_token, settings.api_agent_token)
        )
        with attempt_lock:
            recent = [instant for instant in attempts.get(client, []) if now - instant < 60]
            if len(recent) >= 10:
                raise BackupAuthorizationError(
                    429, "RATE_LIMITED", "Too many authorization attempts."
                )
            if len(attempts) >= 1024 and client not in attempts:
                attempts.clear()
            attempts[client] = recent if valid else [*recent, now]
        if not valid:
            reason = "FORBIDDEN" if insufficient else "UNAUTHORIZED"
            logger.warning("backup_access_denied")
            if not request.url.path.endswith("/restore"):
                try:
                    with engine.begin() as connection:
                        connection.execute(
                            audit_logs.insert().values(
                                id=str(uuid4()),
                                created_at=datetime.now(UTC),
                                actor_type="unknown",
                                actor_id="unknown",
                                action="backup_access_denied",
                                resource_type="backup",
                                resource_id=None,
                                result="denied",
                                reason_code=reason,
                                metadata_json="{}",
                            )
                        )
                except SQLAlchemyError:
                    logger.warning("backup_access_audit_failed")
            raise BackupAuthorizationError(
                403 if insufficient else 401, reason, "Administrator access required."
            )
        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            with mutation_lock:
                recent = [instant for instant in mutations.get(client, []) if now - instant < 60]
                if len(recent) >= settings.api_mutation_limit_per_minute:
                    try:
                        with engine.begin() as connection:
                            connection.execute(
                                audit_logs.insert().values(
                                    id=str(uuid4()),
                                    created_at=datetime.now(UTC),
                                    actor_type="operator",
                                    actor_id="admin",
                                    action="backup_mutation_rate_limited",
                                    resource_type="backup",
                                    resource_id=request.url.path,
                                    result="denied",
                                    reason_code="RATE_LIMITED",
                                    metadata_json=json.dumps(
                                        {"method": request.method},
                                        separators=(",", ":"),
                                    ),
                                )
                            )
                    except SQLAlchemyError:
                        logger.warning("backup_mutation_rate_limit_audit_failed")
                    raise BackupAuthorizationError(
                        429,
                        "RATE_LIMITED",
                        "Too many authenticated backup mutations.",
                    )
                if len(mutations) >= 1024 and client not in mutations:
                    mutations.clear()
                mutations[client] = [*recent, now]

    router = APIRouter(prefix="/api/v1", dependencies=[Depends(require_admin)])

    @router.get("/exports/usage.csv")
    def download_csv(kind: ExportKind, start: date, end: date) -> Response:
        try:
            data = export_csv(engine, kind, start=start, end=end)
        except ValueError as exc:
            return _failure("INVALID_PERIOD", str(exc), 422)
        return Response(
            content=data,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{kind}.csv"'},
        )

    @router.post("/backups", response_model=BackupResponse, status_code=201)
    async def create_manual_backup() -> JSONResponse:
        try:
            backup_id, manifest = await run_in_threadpool(
                create_backup,
                engine,
                settings.database_path,
                settings.backup_directory,
                backup_type="manual",
                max_bytes=settings.backup_max_bytes,
                secrets=secrets,
            )
        except (BackupError, SQLAlchemyError, sqlite3.Error, OSError):
            logger.warning("backup_creation_failed")
            return _failure("BACKUP_FAILED", "Backup could not be created.", 503)
        return JSONResponse(
            status_code=201,
            content={"id": backup_id, "manifest": manifest.model_dump(mode="json")},
        )

    @router.get("/backups")
    def list_backups() -> list[BackupRecord]:
        with engine.connect() as connection:
            rows = (
                connection.execute(
                    select(backup_history).order_by(desc(backup_history.c.created_at)).limit(100)
                )
                .mappings()
                .all()
            )
        return [
            BackupRecord(
                id=row["id"],
                created_at=row["created_at"],
                backup_type=row["backup_type"],
                size_bytes=row["size_bytes"],
                schema_version=row["schema_version"],
                status=row["status"],
                error_message_safe=row["error_message_safe"],
            )
            for row in rows
        ]

    @router.get("/backups/{backup_id}/download")
    def download_backup(backup_id: UUID) -> Response:
        with engine.connect() as connection:
            row = (
                connection.execute(
                    select(backup_history).where(
                        backup_history.c.id == str(backup_id), backup_history.c.status == "success"
                    )
                )
                .mappings()
                .first()
            )
        if row is None:
            return _failure("BACKUP_NOT_FOUND", "Backup was not found.", 404)
        name = f"{row['backup_type']}-{backup_id}.aibm-backup"
        if row["filename"] != name or row["backup_type"] not in {
            "manual",
            "scheduled",
            "pre_restore",
        }:
            return _failure("BACKUP_INVALID", "Backup record is invalid.", 409)
        path = settings.backup_directory / name
        try:
            if path.is_symlink() or _sha256(path) != row["sha256"]:
                raise BackupError("Archive hash mismatch")
            with tempfile.TemporaryDirectory() as temp:
                validate_archive(
                    path,
                    Path(temp) / "database.sqlite",
                    max_bytes=settings.backup_max_bytes,
                    reference_db=settings.database_path,
                )
        except (BackupError, OSError):
            logger.warning("backup_download_verification_failed")
            return _failure("BACKUP_INVALID", "Backup verification failed.", 409)
        return FileResponse(path, filename=name, media_type="application/octet-stream")

    @router.post("/backups/validate", response_model=BackupResponse, status_code=201)
    async def stage_backup(request: Request, filename: str) -> JSONResponse:
        if not filename.lower().endswith(".aibm-backup"):
            return _failure("INVALID_BACKUP", "Expected an .aibm-backup archive.", 422)
        directory = settings.backup_directory / ".staged"
        stage_id = str(uuid4())
        path = directory / f"{stage_id}.aibm-backup"
        try:
            if settings.backup_directory.is_symlink():
                raise OSError("Backup directory cannot be a symbolic link")
            settings.backup_directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            os.chmod(settings.backup_directory, 0o700)
            directory.mkdir(mode=0o700, exist_ok=True)
            if directory.is_symlink():
                raise OSError("Backup staging cannot be a symbolic link")
            os.chmod(directory, 0o700)
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "wb") as target:
                size = 0
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > settings.backup_max_bytes:
                        raise BackupError("Backup exceeds the upload size limit")
                    target.write(chunk)
            with tempfile.TemporaryDirectory(dir=directory) as temp:
                extracted = Path(temp) / "database.sqlite"
                manifest = await run_in_threadpool(
                    validate_archive,
                    path,
                    extracted,
                    max_bytes=settings.backup_max_bytes,
                    reference_db=settings.database_path,
                )
                await run_in_threadpool(_check_secrets, extracted, secrets)
            staged[stage_id] = (path, await run_in_threadpool(_sha256, path))
        except BackupError as exc:
            path.unlink(missing_ok=True)
            return _failure("INVALID_BACKUP", str(exc), 422)
        except OSError:
            path.unlink(missing_ok=True)
            logger.warning("backup_staging_failed")
            return _failure("BACKUP_FAILED", "Backup staging failed.", 503)
        finally:
            if stage_id not in staged:
                path.unlink(missing_ok=True)
        return JSONResponse(
            status_code=201,
            content={"id": stage_id, "manifest": manifest.model_dump(mode="json")},
        )

    @router.post("/backups/{stage_id}/restore", response_model=RestoreResponse)
    async def restore_staged(stage_id: UUID, body: RestoreRequest) -> JSONResponse:
        stage = staged.get(str(stage_id))
        if stage is None:
            return _failure("STAGED_BACKUP_NOT_FOUND", "Validated backup was not found.", 404)
        if body.confirmation != "RESTORE DATABASE":
            return _failure("CONFIRMATION_REQUIRED", "Type RESTORE DATABASE to confirm.", 422)
        if not await maintenance.begin():
            return _failure("MAINTENANCE", "Database maintenance is already in progress.", 503)
        release_maintenance = True
        try:
            path, expected_hash = stage
            if await run_in_threadpool(_sha256, path) != expected_hash:
                return _failure("INVALID_BACKUP", "Staged backup changed after validation.", 409)
            task: asyncio.Task[BackupManifest] = asyncio.create_task(
                run_in_threadpool(
                    restore_backup,
                    engine,
                    settings.database_path,
                    settings.backup_directory,
                    path,
                    max_bytes=settings.backup_max_bytes,
                    secrets=secrets,
                )
            )
            try:
                manifest = await asyncio.shield(task)
            except asyncio.CancelledError:
                await task
                raise
            staged.pop(str(stage_id), None)
            path.unlink(missing_ok=True)
            return JSONResponse(
                content={"restored": True, "manifest": manifest.model_dump(mode="json")}
            )
        except RestoreRecoveryError:
            release_maintenance = False
            logger.error("restore_recovery_failed")
            return _failure(
                "RESTORE_RECOVERY_FAILED", "Recovery failed; maintenance remains active.", 503
            )
        except (BackupError, SQLAlchemyError, sqlite3.Error, OSError):
            logger.warning("restore_failed")
            try:
                with engine.begin() as connection:
                    connection.execute(
                        audit_logs.insert().values(
                            id=str(uuid4()),
                            created_at=datetime.now(UTC),
                            actor_type="operator",
                            actor_id="admin",
                            action="backup_restored",
                            resource_type="database",
                            resource_id=None,
                            result="failed",
                            reason_code="RESTORE_FAILED",
                            metadata_json="{}",
                        )
                    )
            except SQLAlchemyError:
                logger.warning("restore_failure_audit_unavailable")
            return _failure(
                "RESTORE_FAILED", "Restore failed; the prior database was retained.", 503
            )
        finally:
            if release_maintenance:
                await maintenance.end()

    return router
