import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send


class Maintenance:
    def __init__(self) -> None:
        self._condition = asyncio.Condition()
        self._active = 0
        self._maintenance = False

    @asynccontextmanager
    async def operation(self) -> AsyncIterator[bool]:
        async with self._condition:
            allowed = not self._maintenance
            if allowed:
                self._active += 1
        try:
            yield allowed
        finally:
            if allowed:
                async with self._condition:
                    self._active -= 1
                    self._condition.notify_all()

    async def begin(self) -> bool:
        async with self._condition:
            if self._maintenance:
                return False
            self._maintenance = True
            try:
                while self._active:
                    await self._condition.wait()
            except BaseException:
                self._maintenance = False
                self._condition.notify_all()
                raise
            return True

    async def end(self) -> None:
        async with self._condition:
            self._maintenance = False
            self._condition.notify_all()


class MaintenanceMiddleware:
    def __init__(self, app: ASGIApp, maintenance: Maintenance) -> None:
        self.app = app
        self.maintenance = maintenance

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope["path"]
        is_restore = (
            scope["method"] == "POST"
            and path.startswith("/api/v1/backups/")
            and path.endswith("/restore")
        )
        if is_restore or path == "/health" or path.startswith("/static/") or path == "/":
            await self.app(scope, receive, send)
            return
        async with self.maintenance.operation() as allowed:
            if not allowed:
                response = JSONResponse(
                    status_code=503,
                    content={
                        "error": {
                            "code": "MAINTENANCE",
                            "message": "Database maintenance is in progress.",
                            "details": {},
                        }
                    },
                )
                await response(scope, receive, send)
                return
            await self.app(scope, receive, send)
