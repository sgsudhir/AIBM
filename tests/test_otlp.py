import gzip
import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from google.protobuf.json_format import MessageToDict
from google.rpc import status_pb2
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import (
    ExportMetricsServiceRequest,
    ExportMetricsServiceResponse,
)
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
    ExportTraceServiceResponse,
)
from pydantic import SecretStr

from aibm.config import Settings
from aibm.main import create_app
from aibm.otlp import MAX_DECOMPRESSED_BYTES

NANOS = 1_767_225_600_000_000_000
CONTENT = "private-prompt-and-tool-arguments"
FIXTURES = Path(__file__).parent / "fixtures" / "otel"


@pytest.fixture
def client_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[TestClient, Path]]:
    path = tmp_path / "otlp.db"
    monkeypatch.setenv("AIBM_DATABASE_PATH", str(path))
    command.upgrade(Config("alembic.ini"), "head")
    with TestClient(create_app(Settings(database_path=path))) as client:
        yield client, path


def traces() -> ExportTraceServiceRequest:
    request = ExportTraceServiceRequest()
    resource = request.resource_spans.add()
    resource.resource.attributes.add(key="service.name").value.string_value = "aibm-copilot-cli"
    resource.resource.attributes.add(key="aibm.allocation.id").value.string_value = "allocation-1"
    span = resource.scope_spans.add().spans.add(
        trace_id=b"\x01" * 16,
        span_id=b"\x02" * 8,
        name=CONTENT,
        start_time_unix_nano=NANOS,
        end_time_unix_nano=NANOS + 2_500_000,
    )
    for key, value in {
        "gen_ai.operation.name": "chat",
        "gen_ai.request.model": "model-a",
        "gen_ai.conversation.id": "session-1",
        "gen_ai.input.messages": CONTENT,
        "gen_ai.tool.call.arguments": CONTENT,
        "unknown.string": CONTENT,
    }.items():
        span.attributes.add(key=key).value.string_value = value
    span.attributes.add(key="gen_ai.usage.input_tokens").value.int_value = 120
    span.attributes.add(key="gen_ai.usage.output_tokens").value.int_value = 30
    span.attributes.add(key="custom.count").value.int_value = 4
    return request


def metrics() -> ExportMetricsServiceRequest:
    request = ExportMetricsServiceRequest()
    resource = request.resource_metrics.add()
    resource.resource.attributes.add(key="service.name").value.string_value = "aibm-copilot-cli"
    metric = resource.scope_metrics.add().metrics.add(
        name="gen_ai.client.inference.usage.input_tokens", unit="{token}"
    )
    metric.sum.aggregation_temporality = 2
    metric.sum.is_monotonic = True
    point = metric.sum.data_points.add(
        start_time_unix_nano=NANOS - 1_000_000_000,
        time_unix_nano=NANOS,
        as_int=120,
    )
    point.attributes.add(key="gen_ai.request.model").value.string_value = "model-a"
    point.attributes.add(key="gen_ai.input.messages").value.string_value = CONTENT
    return request


@pytest.mark.parametrize(
    ("client_name", "source", "metric_name", "metric_value", "has_session"),
    [
        ("cli", "copilot_cli", "gen_ai.client.inference.usage.input_tokens", 101, True),
        ("vscode", "vscode_extension", "copilot_chat.session.count", 1.0, False),
    ],
)
def test_sanitized_real_client_fixtures(
    client_db: tuple[TestClient, Path],
    client_name: str,
    source: str,
    metric_name: str,
    metric_value: int | float,
    has_session: bool,
) -> None:
    client, path = client_db
    for signal, suffix in (("traces", "trace"), ("metrics", "metric")):
        body = (FIXTURES / f"{client_name}_{suffix}.json").read_bytes()
        for _ in range(2):
            response = client.post(
                f"/v1/{signal}", content=body, headers={"content-type": "application/json"}
            )
            assert response.status_code == 200
            assert "partialSuccess" not in response.json()

    with sqlite3.connect(path) as connection:
        assert connection.execute(
            "SELECT source, operation, model, input_tokens, output_tokens FROM usage_events"
        ).fetchall() == [(source, "chat", "fixture-model", 101, 23)]
        metric = connection.execute(
            "SELECT source, metric_name, temporality, monotonic, value_json FROM otel_metric_points"
        ).fetchall()
        assert len(metric) == 1
        assert metric[0][:4] == (source, metric_name, 2, 1)
        assert json.loads(metric[0][4]) == {"value": metric_value}
        sessions = connection.execute(
            "SELECT source, input_tokens, output_tokens, estimated_credits_available FROM sessions"
        ).fetchall()
        assert sessions == ([(source, 101, 23, 0)] if has_session else [])


def test_gzip_protobuf_traces_are_private_and_idempotent(
    client_db: tuple[TestClient, Path],
) -> None:
    client, path = client_db
    body = gzip.compress(traces().SerializeToString())
    for _ in range(2):
        response = client.post(
            "/v1/traces",
            content=body,
            headers={"content-type": "application/x-protobuf", "content-encoding": "gzip"},
        )
        assert response.status_code == 200
        decoded = ExportTraceServiceResponse.FromString(response.content)
        assert not decoded.HasField("partial_success")
    with sqlite3.connect(path) as connection:
        rows = connection.execute(
            "SELECT source, model, input_tokens, output_tokens, duration_ms, safe_attributes_json "
            "FROM usage_events"
        ).fetchall()
        assert len(rows) == 1
        assert rows[0][:5] == ("copilot_cli", "model-a", 120, 30, 2)
        assert json.loads(rows[0][5])["custom.count"] == 4
        session = connection.execute(
            "SELECT input_tokens, output_tokens, estimated_credits_available FROM sessions"
        ).fetchone()
        assert session == (120, 30, 0)
        dump = "\n".join(connection.iterdump())
        assert CONTENT not in dump
        assert "gen_ai.input.messages" not in dump


def test_allocation_resource_attribute_is_retained(client_db: tuple[TestClient, Path]) -> None:
    client, path = client_db
    response = client.post(
        "/v1/traces",
        content=traces().SerializeToString(),
        headers={"content-type": "application/x-protobuf"},
    )
    assert response.status_code == 200
    with sqlite3.connect(path) as connection:
        attributes = connection.execute(
            "SELECT safe_attributes_json FROM usage_events WHERE event_name = 'otel.span'"
        ).fetchone()[0]
    assert json.loads(attributes)["aibm.allocation.id"] == "allocation-1"


def test_configured_secrets_are_dropped_from_telemetry(client_db: tuple[TestClient, Path]) -> None:
    _client, path = client_db
    token = "fixture-" + "z" * 32
    github_token = "ghp_" + "Z" * 36
    trace = traces()
    span = trace.resource_spans[0].scope_spans[0].spans[0]
    span.attributes.add(key="gen_ai.response.model").value.string_value = token
    span.attributes.add(key="gen_ai.tool.name").value.string_value = github_token
    metric = metrics()
    metric.resource_metrics[0].scope_metrics[0].metrics[0].unit = token
    settings = Settings(database_path=path, backup_admin_token=SecretStr(token))
    with TestClient(create_app(settings)) as secured:
        for signal, request in (("traces", trace), ("metrics", metric)):
            response = secured.post(
                f"/v1/{signal}",
                content=request.SerializeToString(),
                headers={"content-type": "application/x-protobuf"},
            )
            assert response.status_code == 200
    with sqlite3.connect(path) as connection:
        dump = "\n".join(connection.iterdump())
        assert token not in dump
        assert github_token not in dump
        assert connection.execute("SELECT unit FROM otel_metric_points").fetchone()[0] is None


def test_json_hex_ids_and_partial_failure(client_db: tuple[TestClient, Path]) -> None:
    client, path = client_db
    request = traces()
    invalid = request.resource_spans[0].scope_spans[0].spans.add()
    invalid.start_time_unix_nano = NANOS
    invalid.end_time_unix_nano = NANOS + 1
    data: dict[str, Any] = MessageToDict(request)
    span = data["resourceSpans"][0]["scopeSpans"][0]["spans"][0]
    span["traceId"] = "01" * 16
    span["spanId"] = "02" * 8
    response = client.post("/v1/traces", json=data)
    assert response.status_code == 200
    assert response.json()["partialSuccess"]["rejectedSpans"] == "1"
    with sqlite3.connect(path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM usage_events").fetchone()[0] == 1


def test_metrics_preserve_temporality_and_deduplicate(client_db: tuple[TestClient, Path]) -> None:
    client, path = client_db
    payload = metrics().SerializeToString()
    for _ in range(2):
        response = client.post(
            "/v1/metrics", content=payload, headers={"content-type": "application/x-protobuf"}
        )
        assert response.status_code == 200
        assert not ExportMetricsServiceResponse.FromString(response.content).HasField(
            "partial_success"
        )
    with sqlite3.connect(path) as connection:
        rows = connection.execute(
            "SELECT metric_type, temporality, monotonic, value_json, safe_attributes_json "
            "FROM otel_metric_points"
        ).fetchall()
        assert len(rows) == 1
        assert rows[0][:3] == ("sum", 2, 1)
        assert json.loads(rows[0][3]) == {"value": 120}
        assert CONTENT not in rows[0][4]


def test_span_events_and_root_totals_do_not_duplicate_rollups(
    client_db: tuple[TestClient, Path],
) -> None:
    client, path = client_db
    request = traces()
    scope = request.resource_spans[0].scope_spans[0]
    span_event = scope.spans[0].events.add(
        name="github.copilot.session.shutdown", time_unix_nano=NANOS + 2_000_000
    )
    span_event.attributes.add(key="github.copilot.message").value.string_value = CONTENT
    scope.spans[0].events.add(name="github.copilot.private-value", time_unix_nano=NANOS)
    root = scope.spans.add(
        trace_id=b"\x01" * 16,
        span_id=b"\x03" * 8,
        start_time_unix_nano=NANOS,
        end_time_unix_nano=NANOS + 3_000_000,
    )
    root.attributes.add(key="gen_ai.operation.name").value.string_value = "invoke_agent"
    root.attributes.add(key="gen_ai.conversation.id").value.string_value = "session-1"
    root.attributes.add(key="gen_ai.usage.input_tokens").value.int_value = 120
    for _ in range(2):
        response = client.post(
            "/v1/traces",
            content=request.SerializeToString(),
            headers={"content-type": "application/x-protobuf"},
        )
        assert response.status_code == 200
    with sqlite3.connect(path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM usage_events").fetchone()[0] == 4
        assert connection.execute("SELECT input_tokens FROM sessions").fetchone()[0] == 120
        dump = "\n".join(connection.iterdump())
        assert CONTENT not in dump
        assert "github.copilot.private-value" not in dump
        assert "github.copilot.session.shutdown" in dump


def test_observed_cli_span_attributes_do_not_double_count(
    client_db: tuple[TestClient, Path],
) -> None:
    client, path = client_db
    request = traces()
    scope = request.resource_spans[0].scope_spans[0]
    chat = scope.spans[0]
    chat.attributes.add(key="gen_ai.usage.cache_write.input_tokens").value.int_value = 40
    chat.attributes.add(key="github.copilot.cost").value.double_value = 0.5
    chat.attributes.add(key="github.copilot.nano_aiu").value.int_value = 1000
    root = scope.spans.add(
        trace_id=b"\x01" * 16,
        span_id=b"\x03" * 8,
        start_time_unix_nano=NANOS,
        end_time_unix_nano=NANOS + 3_000_000,
    )
    root.attributes.add(key="gen_ai.operation.name").value.string_value = "invoke_agent"
    root.attributes.add(key="gen_ai.conversation.id").value.string_value = "session-1"
    root.attributes.add(key="gen_ai.usage.input_tokens").value.int_value = 120
    root.attributes.add(key="gen_ai.usage.output_tokens").value.int_value = 30
    root.attributes.add(key="github.copilot.nano_aiu").value.int_value = 1000
    payload = request.SerializeToString()
    for _ in range(2):
        response = client.post(
            "/v1/traces", content=payload, headers={"content-type": "application/x-protobuf"}
        )
        assert response.status_code == 200
    with sqlite3.connect(path) as connection:
        assert connection.execute(
            "SELECT input_tokens, output_tokens, estimated_credits_available FROM sessions"
        ).fetchone() == (120, 30, 0)
        attributes = json.loads(
            connection.execute(
                "SELECT safe_attributes_json FROM usage_events WHERE operation = 'chat'"
            ).fetchone()[0]
        )
        assert attributes["github.copilot.cost"] == 0.5
        assert attributes["gen_ai.usage.cache_write.input_tokens"] == 40


def test_histogram_and_unsupported_metrics(client_db: tuple[TestClient, Path]) -> None:
    client, path = client_db
    request = metrics()
    scope = request.resource_metrics[0].scope_metrics[0]
    histogram = scope.metrics.add(name="gen_ai.client.inference.duration", unit="s")
    histogram.histogram.aggregation_temporality = 1
    histogram.histogram.data_points.add(
        time_unix_nano=NANOS, count=2, sum=3.0, bucket_counts=[1, 1], explicit_bounds=[1.0]
    )
    unsupported = scope.metrics.add(name="unsupported.metric")
    unsupported.exponential_histogram.data_points.add(time_unix_nano=NANOS, flags=1)
    response = client.post(
        "/v1/metrics",
        content=request.SerializeToString(),
        headers={"content-type": "application/x-protobuf"},
    )
    assert response.status_code == 200
    assert (
        ExportMetricsServiceResponse.FromString(
            response.content
        ).partial_success.rejected_data_points
        == 1
    )
    with sqlite3.connect(path) as connection:
        rows = connection.execute(
            "SELECT metric_type, temporality, value_json FROM otel_metric_points "
            "ORDER BY metric_type"
        ).fetchall()
    assert len(rows) == 2
    assert rows[0][:2] == ("histogram", 1)
    assert json.loads(rows[0][2])["bucket_counts"] == [1, 1]


def test_session_overflow_rolls_back_batch(client_db: tuple[TestClient, Path]) -> None:
    client, path = client_db
    payload = traces()
    payload.resource_spans[0].scope_spans[0].spans[0].attributes[-3].value.int_value = 2**63 - 1
    response = client.post(
        "/v1/traces",
        content=payload.SerializeToString(),
        headers={"content-type": "application/x-protobuf"},
    )
    assert response.status_code == 200
    payload.resource_spans[0].scope_spans[0].spans[0].span_id = b"\x03" * 8
    payload.resource_spans[0].scope_spans[0].spans[0].attributes[-3].value.int_value = 1
    response = client.post(
        "/v1/traces",
        content=payload.SerializeToString(),
        headers={"content-type": "application/x-protobuf"},
    )
    assert response.status_code == 400
    with sqlite3.connect(path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM usage_events").fetchone()[0] == 1
        assert connection.execute("SELECT input_tokens FROM sessions").fetchone()[0] == 2**63 - 1


def test_phase1_upgrade_preserves_sessions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "phase1.db"
    monkeypatch.setenv("AIBM_DATABASE_PATH", str(path))
    config = Config("alembic.ini")
    command.upgrade(config, "0002_phase1")
    with sqlite3.connect(path) as connection:
        connection.execute(
            "INSERT INTO sessions "
            "(id, external_session_id, source, last_seen_at, input_tokens, output_tokens, "
            "cached_tokens, estimated_credits, attribution_confidence, status) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "existing",
                "session",
                "unknown",
                "2026-01-01T00:00:00.000000Z",
                5,
                2,
                0,
                "0",
                "direct",
                "unknown",
            ),
        )
    command.upgrade(config, "head")
    command.check(config)
    with sqlite3.connect(path) as connection:
        assert connection.execute(
            "SELECT id, input_tokens, estimated_credits_available FROM sessions"
        ).fetchone() == ("existing", 5, 0)


def test_invalid_requests_and_storage_errors(
    client_db: tuple[TestClient, Path], tmp_path: Path
) -> None:
    client, _ = client_db
    assert (
        client.post("/v1/traces", content=b"{}", headers={"content-type": "text/plain"}).status_code
        == 415
    )
    assert (
        client.post(
            "/v1/traces", content=b"{", headers={"content-type": "application/json"}
        ).status_code
        == 400
    )
    assert client.post("/v1/traces", json=[]).status_code == 400
    response = client.post(
        "/v1/traces",
        content=gzip.compress(b"x" * (MAX_DECOMPRESSED_BYTES + 1)),
        headers={"content-type": "application/x-protobuf", "content-encoding": "gzip"},
    )
    assert response.status_code == 413
    assert status_pb2.Status.FromString(response.content).code == 8
    with TestClient(create_app(Settings(database_path=tmp_path / "missing.db"))) as missing:
        response = missing.post(
            "/v1/traces",
            content=traces().SerializeToString(),
            headers={"content-type": "application/x-protobuf"},
        )
        assert response.status_code == 503
        assert status_pb2.Status.FromString(response.content).code == 14
