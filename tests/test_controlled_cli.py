import os
import signal
import subprocess
import threading
import time
from decimal import Decimal
from pathlib import Path

import pytest

from aibm.controlled_cli import (
    AIBMClient,
    LauncherConfig,
    deadline_supervisor,
    heartbeat_supervisor,
    privacy_safe_cli_environment,
    stop_managed_process,
)


class FakeProcess:
    pid = 8123

    def __init__(self) -> None:
        self.poll_count = 0
        self.wait_count = 0

    def poll(self) -> int | None:
        self.poll_count += 1
        return None

    def wait(self, timeout: float | None = None) -> int:
        self.wait_count += 1
        return 143


def test_stop_managed_process_sends_process_group_sigterm(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[tuple[int, signal.Signals]] = []

    monkeypatch.setattr(os, "killpg", lambda pid, sig: sent.append((pid, sig)))
    process = FakeProcess()

    stop_managed_process(process)

    assert sent == [(8123, signal.SIGTERM)]
    assert process.wait_count == 1


def test_stop_managed_process_escalates_to_sigkill(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[tuple[int, signal.Signals]] = []

    class SlowProcess(FakeProcess):
        def wait(self, timeout: float | None = None) -> int:
            self.wait_count += 1
            if self.wait_count == 1:
                raise subprocess.TimeoutExpired("copilot", timeout if timeout is not None else 1.0)
            assert timeout is None
            return 137

    monkeypatch.setattr(os, "killpg", lambda pid, sig: sent.append((pid, sig)))
    process = SlowProcess()

    stop_managed_process(process)

    assert sent == [(8123, signal.SIGTERM), (8123, signal.SIGKILL)]
    assert process.wait_count == 2


def test_launcher_cli_environment_disables_telemetry_content(tmp_path: Path) -> None:
    env = privacy_safe_cli_environment(
        {
            "PATH": str(tmp_path),
            "OTEL_RESOURCE_ATTRIBUTES": "service.name=copilot,aibm.allocation.id=old",
        },
        allocation_id="allocation-123",
    )
    assert env["COPILOT_OTEL_CAPTURE_CONTENT"] == "false"
    assert env["COPILOT_OTEL_CAPTURE_IDENTITY"] == "false"
    assert env["OTEL_INSTRUMENTATION_GENAI_CAPTURE_CONTENT"] == "NO_CONTENT"
    assert env["OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"] == "false"
    assert env["PATH"] == str(tmp_path)
    assert env["OTEL_RESOURCE_ATTRIBUTES"] == (
        "service.name=copilot,aibm.allocation.id=allocation-123"
    )


def test_heartbeat_uses_allocation_id_query_parameter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = AIBMClient("http://127.0.0.1:8080", "x" * 32)
    calls: list[tuple[str, str, dict[str, object] | None, str | None]] = []

    def fake_request(
        method: str,
        path: str,
        *,
        body: dict[str, object] | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, object]:
        calls.append((method, path, body, idempotency_key))
        return {"ok": True}

    monkeypatch.setattr(client, "_request", fake_request)
    config = LauncherConfig(
        base_url="http://127.0.0.1:8080",
        agent_token="x" * 32,
        agent_id="agent/a",
        project_key=None,
        requested_credits=Decimal("10"),
        max_duration_minutes=45,
        heartbeat_seconds=30,
        copilot_executable="copilot",
    )

    result = client.heartbeat(config, "alloc 1")

    assert result == {"ok": True}
    assert calls == [
        (
            "POST",
            "/api/v1/agents/agent%2Fa/heartbeat?allocation_id=alloc%201",
            None,
            None,
        )
    ]


def test_complete_quotes_agent_path_and_preserves_unknown_usage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = AIBMClient("http://127.0.0.1:8080", "x" * 32)
    calls: list[tuple[str, str, dict[str, object] | None, str | None]] = []

    def fake_request(
        method: str,
        path: str,
        *,
        body: dict[str, object] | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, object]:
        calls.append((method, path, body, idempotency_key))
        return {"completed": True}

    monkeypatch.setattr(client, "_request", fake_request)
    config = LauncherConfig(
        base_url="http://127.0.0.1:8080",
        agent_token="x" * 32,
        agent_id="agent/a",
        project_key=None,
        requested_credits=Decimal("10"),
        max_duration_minutes=45,
        heartbeat_seconds=30,
        copilot_executable="copilot",
    )

    assert client.complete(config, allocation_id="alloc-1", reported_credits=None) == {
        "completed": True
    }
    assert calls == [
        (
            "POST",
            "/api/v1/agents/agent%2Fa/allocation/complete",
            {"allocation_id": "alloc-1", "reported_credits": None},
            None,
        )
    ]


def test_deadline_supervisor_stops_process_at_fixed_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    process = FakeProcess()
    sent: list[tuple[int, signal.Signals]] = []
    monkeypatch.setattr(os, "killpg", lambda pid, sig: sent.append((pid, sig)))
    stop_event = threading.Event()
    safety_stop = threading.Event()

    deadline_supervisor(
        process,
        stop_event,
        time.monotonic() - 1,
        safety_stop,
    )

    assert sent == [(8123, signal.SIGTERM)]
    assert process.wait_count == 1
    assert safety_stop.is_set()
    assert stop_event.is_set()


def test_heartbeat_failure_stops_managed_process(monkeypatch: pytest.MonkeyPatch) -> None:
    config = LauncherConfig(
        base_url="http://127.0.0.1:8080",
        agent_token="x" * 32,
        agent_id="agent",
        project_key=None,
        requested_credits=Decimal("10"),
        max_duration_minutes=45,
        heartbeat_seconds=1,
        copilot_executable="copilot",
    )
    process = FakeProcess()
    sent: list[tuple[int, signal.Signals]] = []
    monkeypatch.setattr(os, "killpg", lambda pid, sig: sent.append((pid, sig)))
    client = AIBMClient(config.base_url, config.agent_token)
    monkeypatch.setattr(client, "heartbeat", lambda *_args: {"ok": False})

    class ImmediateEvent(threading.Event):
        def wait(self, timeout: float | None = None) -> bool:
            return False

    stop_event = ImmediateEvent()
    safety_stop = threading.Event()
    heartbeat_supervisor(client, config, "allocation", process, stop_event, safety_stop)

    assert sent == [(8123, signal.SIGTERM)]
    assert process.wait_count == 1
    assert safety_stop.is_set()
    assert stop_event.is_set()
