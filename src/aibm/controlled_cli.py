import os
import signal
import subprocess
import threading
import time
from dataclasses import dataclass
from decimal import Decimal
from json import JSONDecodeError
from typing import Any, Protocol
from urllib import error, parse, request


class AIBMAPIError(RuntimeError):
    pass


class ManagedProcess(Protocol):
    pid: int

    def poll(self) -> int | None: ...

    def wait(self, timeout: float | None = None) -> int: ...


@dataclass(frozen=True)
class LauncherConfig:
    base_url: str
    agent_token: str
    agent_id: str
    project_key: str | None
    requested_credits: Decimal
    max_duration_minutes: int
    heartbeat_seconds: float
    copilot_executable: str


class AIBMClient:
    def __init__(self, base_url: str, agent_token: str) -> None:
        self.base_url = base_url.rstrip("/")
        self.agent_token = agent_token

    def _request(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        headers = {
            "Accept": "application/json",
            "Authorization": f"Bearer {self.agent_token}",
        }
        data: bytes | None = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            import json

            data = json.dumps(body, separators=(",", ":")).encode("utf-8")
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        req = request.Request(
            f"{self.base_url}{path}",
            data=data,
            headers=headers,
            method=method,
        )
        try:
            with request.urlopen(req, timeout=20) as response:
                payload = response.read()
        except error.HTTPError as exc:
            payload = exc.read()
            try:
                import json

                parsed_error = json.loads(payload)
            except (JSONDecodeError, UnicodeDecodeError):
                parsed_error = {}
            if isinstance(parsed_error, dict):
                reason = parsed_error.get("reason_code")
                if isinstance(reason, str) and reason:
                    raise AIBMAPIError(
                        f"AIBM denied authorization with HTTP {exc.code}: {reason}"
                    ) from exc
            raise AIBMAPIError(f"AIBM returned HTTP {exc.code}") from exc
        except (error.URLError, TimeoutError) as exc:
            raise AIBMAPIError("AIBM could not be reached") from exc
        try:
            import json

            parsed = json.loads(payload)
        except (JSONDecodeError, UnicodeDecodeError) as exc:
            raise AIBMAPIError("AIBM returned invalid JSON") from exc
        if not isinstance(parsed, dict):
            raise AIBMAPIError("AIBM returned an unexpected response")
        return parsed

    def authorize(
        self,
        config: LauncherConfig,
        *,
        purpose: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            "/api/v1/agents/authorize",
            body={
                "agent_id": config.agent_id,
                "project_key": config.project_key,
                "requested_credits": str(config.requested_credits),
                "purpose": purpose,
                "max_duration_minutes": config.max_duration_minutes,
            },
            idempotency_key=idempotency_key,
        )

    def heartbeat(self, config: LauncherConfig, allocation_id: str) -> dict[str, Any]:
        return self._request(
            "POST",
            (
                f"/api/v1/agents/{parse.quote(config.agent_id, safe='')}/heartbeat"
                f"?allocation_id={parse.quote(allocation_id, safe='')}"
            ),
            body=None,
        )

    def complete(
        self,
        config: LauncherConfig,
        *,
        allocation_id: str,
        reported_credits: Decimal | None,
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            (f"/api/v1/agents/{parse.quote(config.agent_id, safe='')}/allocation/complete"),
            body={
                "allocation_id": allocation_id,
                "reported_credits": (
                    str(reported_credits) if reported_credits is not None else None
                ),
            },
        )


def stop_managed_process(process: ManagedProcess) -> None:
    if process.poll() is not None:
        return
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            return
        process.wait()


def privacy_safe_cli_environment(
    base: dict[str, str] | None = None,
    *,
    allocation_id: str | None = None,
) -> dict[str, str]:
    env = dict(os.environ if base is None else base)
    env.update(
        {
            "COPILOT_OTEL_ENABLED": "true",
            "COPILOT_OTEL_CAPTURE_CONTENT": "false",
            "COPILOT_OTEL_CAPTURE_IDENTITY": "false",
            "OTEL_INSTRUMENTATION_GENAI_CAPTURE_CONTENT": "NO_CONTENT",
            "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT": "false",
        }
    )
    if allocation_id is not None:
        attributes = [
            item
            for item in env.get("OTEL_RESOURCE_ATTRIBUTES", "").split(",")
            if item and not item.strip().startswith("aibm.allocation.id=")
        ]
        attributes.append(f"aibm.allocation.id={allocation_id}")
        env["OTEL_RESOURCE_ATTRIBUTES"] = ",".join(attributes)
    return env


def heartbeat_supervisor(
    client: AIBMClient,
    config: LauncherConfig,
    allocation_id: str,
    process: ManagedProcess,
    stop_event: threading.Event,
    safety_stop: threading.Event,
) -> None:
    while not stop_event.wait(config.heartbeat_seconds):
        try:
            result = client.heartbeat(config, allocation_id)
        except AIBMAPIError:
            stop_managed_process(process)
            safety_stop.set()
            stop_event.set()
            return
        if not result.get("ok"):
            stop_managed_process(process)
            safety_stop.set()
            stop_event.set()
            return


def deadline_supervisor(
    process: ManagedProcess,
    stop_event: threading.Event,
    hard_deadline: float,
    safety_stop: threading.Event,
) -> None:
    remaining = max(0.0, hard_deadline - time.monotonic())
    if stop_event.wait(remaining):
        return
    if process.poll() is not None:
        return
    safety_stop.set()
    stop_managed_process(process)
    stop_event.set()
