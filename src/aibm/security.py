import hashlib
import hmac
import json
import logging
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Literal
from uuid import uuid4

from fastapi import Header, Request
from fastapi.responses import JSONResponse
from pydantic import SecretStr
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError

from aibm.config import Settings
from aibm.models import audit_logs

logger = logging.getLogger("aibm")
Scope = Literal["read", "budget:request", "admin"]


class APIAuthorizationError(Exception):
    def __init__(self, status_code: int, code: str, message: str) -> None:
        self.status_code = status_code
        self.code = code
        self.message = message


def authorization_error(exc: APIAuthorizationError) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content={"error": {"code": exc.code, "message": exc.message, "details": {}}},
    )


class APIAuthorization:
    def __init__(self, settings: Settings, engine: Engine) -> None:
        self.engine = engine
        self.mutation_limit = settings.api_mutation_limit_per_minute
        self.digests: dict[Scope, bytes] = {}
        tokens: tuple[tuple[Scope, SecretStr | None], ...] = (
            ("read", settings.api_read_token),
            ("budget:request", settings.api_agent_token),
            ("admin", settings.backup_admin_token),
        )
        for role, token in tokens:
            if token is not None:
                self.digests[role] = hashlib.sha256(token.get_secret_value().encode()).digest()
        self._attempts: dict[str, list[float]] = {}
        self._mutations: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def require(self, required: Scope) -> Callable[[Request, str | None], None]:
        return self._require(required, mutation=False)

    def require_mutation(self, required: Scope) -> Callable[[Request, str | None], None]:
        return self._require(required, mutation=True)

    def _require(
        self,
        required: Scope,
        *,
        mutation: bool,
    ) -> Callable[[Request, str | None], None]:
        def verify(request: Request, authorization: str | None = Header(default=None)) -> None:
            if not self.digests:
                raise APIAuthorizationError(
                    503, "API_AUTH_NOT_CONFIGURED", "API access is not configured."
                )
            supplied = (
                authorization[len("Bearer ") :]
                if authorization and authorization.startswith("Bearer ")
                else ""
            )
            digest = hashlib.sha256(supplied.encode()).digest()
            role: Scope | None = None
            for candidate, expected in self.digests.items():
                if hmac.compare_digest(digest, expected):
                    role = candidate
            client = request.client.host if request.client else "unknown"
            now = time.monotonic()
            with self._lock:
                recent = [
                    instant for instant in self._attempts.get(client, []) if now - instant < 60
                ]
                if len(recent) >= 10:
                    raise APIAuthorizationError(
                        429, "RATE_LIMITED", "Too many authorization attempts."
                    )
                if role is None:
                    if len(self._attempts) >= 1024 and client not in self._attempts:
                        self._attempts.clear()
                    self._attempts[client] = [*recent, now]
            permitted = (
                role == "admin"
                or role == required
                or (role == "budget:request" and required == "read")
            )
            if not permitted:
                reason = "UNAUTHORIZED" if role is None else "FORBIDDEN"
                logger.warning("api_access_denied")
                try:
                    with self.engine.begin() as connection:
                        connection.execute(
                            audit_logs.insert().values(
                                id=str(uuid4()),
                                created_at=datetime.now(UTC),
                                actor_type="unknown",
                                actor_id="unknown",
                                action="api_access_denied",
                                resource_type="api",
                                resource_id=None,
                                result="denied",
                                reason_code=reason,
                                metadata_json="{}",
                            )
                        )
                except SQLAlchemyError:
                    logger.warning("api_access_audit_failed")
                if role is None:
                    raise APIAuthorizationError(401, reason, "API credentials are required.")
                raise APIAuthorizationError(403, reason, "API credential has insufficient scope.")
            if mutation:
                with self._lock:
                    recent_mutations = [
                        instant for instant in self._mutations.get(client, []) if now - instant < 60
                    ]
                    if len(recent_mutations) >= self.mutation_limit:
                        try:
                            with self.engine.begin() as connection:
                                connection.execute(
                                    audit_logs.insert().values(
                                        id=str(uuid4()),
                                        created_at=datetime.now(UTC),
                                        actor_type="api",
                                        actor_id=role,
                                        action="api_mutation_rate_limited",
                                        resource_type="api",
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
                            logger.warning("mutation_rate_limit_audit_failed")
                        raise APIAuthorizationError(
                            429,
                            "RATE_LIMITED",
                            "Too many authenticated mutations.",
                        )
                    if len(self._mutations) >= 1024 and client not in self._mutations:
                        self._mutations.clear()
                    self._mutations[client] = [*recent_mutations, now]
                try:
                    with self.engine.begin() as connection:
                        connection.execute(
                            audit_logs.insert().values(
                                id=str(uuid4()),
                                created_at=datetime.now(UTC),
                                actor_type="api",
                                actor_id=role,
                                action="api_mutation_allowed",
                                resource_type="api",
                                resource_id=request.url.path,
                                result="success",
                                reason_code=None,
                                metadata_json=json.dumps(
                                    {"method": request.method},
                                    separators=(",", ":"),
                                ),
                            )
                        )
                except SQLAlchemyError:
                    logger.warning("mutation_audit_failed")

        return verify
