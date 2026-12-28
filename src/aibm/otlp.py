import base64
import json
import logging
import zlib
from typing import Any

from fastapi import Request
from fastapi.responses import Response
from google.protobuf import json_format
from google.protobuf.message import DecodeError, Message
from google.rpc import status_pb2
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import (
    ExportMetricsServiceRequest,
    ExportMetricsServiceResponse,
)
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
    ExportTraceServiceResponse,
)
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool

from aibm.telemetry import InvalidTelemetry, ingest_metrics, ingest_traces

MAX_BODY_BYTES = 4 * 1024 * 1024
MAX_DECOMPRESSED_BYTES = 16 * 1024 * 1024
ID_FIELDS = {
    "traceId": 16,
    "trace_id": 16,
    "spanId": 8,
    "span_id": 8,
    "parentSpanId": 8,
    "parent_span_id": 8,
}
logger = logging.getLogger("aibm")


class OtlpError(ValueError):
    def __init__(self, status: int, message: str) -> None:
        self.status = status
        self.message = message
        super().__init__(message)


def _convert_ids(value: Any) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            if key in ID_FIELDS and isinstance(item, str) and item:
                try:
                    decoded = bytes.fromhex(item)
                except ValueError as exc:
                    raise OtlpError(400, "Invalid telemetry identifier") from exc
                if len(decoded) != ID_FIELDS[key]:
                    raise OtlpError(400, "Invalid telemetry identifier")
                value[key] = base64.b64encode(decoded).decode("ascii")
            else:
                _convert_ids(item)
    elif isinstance(value, list):
        for item in value:
            _convert_ids(item)


async def _body(request: Request) -> bytes:
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > MAX_BODY_BYTES:
            raise OtlpError(413, "Telemetry request exceeds size limit")
        data.extend(chunk)
    encoding = request.headers.get("content-encoding", "identity").lower().strip()
    if encoding in {"", "identity"}:
        return bytes(data)
    if encoding != "gzip":
        raise OtlpError(415, "Unsupported content encoding")
    try:
        decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
        unpacked = decoder.decompress(data, MAX_DECOMPRESSED_BYTES + 1)
        if len(unpacked) > MAX_DECOMPRESSED_BYTES or decoder.unconsumed_tail:
            raise OtlpError(413, "Telemetry request exceeds size limit")
        if not decoder.eof or decoder.unused_data:
            raise OtlpError(400, "Invalid gzip payload")
        return unpacked
    except zlib.error as exc:
        raise OtlpError(400, "Invalid gzip payload") from exc


def _response(message: Message, content_type: str, status: int = 200) -> Response:
    if content_type == "application/x-protobuf":
        body = message.SerializeToString()
    else:
        body = json_format.MessageToJson(message).encode("utf-8")
    return Response(content=body, status_code=status, media_type=content_type)


def _error(content_type: str, status: int, message: str) -> Response:
    code = 14 if status == 503 else 8 if status == 413 else 3
    return _response(status_pb2.Status(code=code, message=message), content_type, status)


async def handle_otlp(
    request: Request, engine: Engine, *, signal: str, secrets: tuple[str, ...] = ()
) -> Response:
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type not in {"application/json", "application/x-protobuf"}:
        return _error("application/json", 415, "Unsupported content type")
    try:
        data = await _body(request)
        if signal == "traces":
            message: Any = ExportTraceServiceRequest()
        else:
            message = ExportMetricsServiceRequest()
        if content_type == "application/json":
            parsed = json.loads(data)
            if not isinstance(parsed, dict):
                raise OtlpError(400, "Invalid OTLP payload")
            _convert_ids(parsed)
            json_format.ParseDict(parsed, message, ignore_unknown_fields=True)
        else:
            message.ParseFromString(data)
        if signal == "traces":
            rejected = await run_in_threadpool(ingest_traces, engine, message, secrets=secrets)
            response: Any = ExportTraceServiceResponse()
            if rejected:
                response.partial_success.rejected_spans = rejected
                response.partial_success.error_message = "Invalid spans were rejected"
        else:
            rejected = await run_in_threadpool(ingest_metrics, engine, message, secrets=secrets)
            response = ExportMetricsServiceResponse()
            if rejected:
                response.partial_success.rejected_data_points = rejected
                response.partial_success.error_message = (
                    "Invalid or unsupported points were rejected"
                )
        return _response(response, content_type)
    except OtlpError as exc:
        logger.warning("otlp_invalid")
        return _error(content_type, exc.status, exc.message)
    except (
        DecodeError,
        json_format.ParseError,
        UnicodeDecodeError,
        json.JSONDecodeError,
        RecursionError,
    ):
        logger.warning("otlp_invalid")
        return _error(content_type, 400, "Invalid OTLP payload")
    except InvalidTelemetry:
        logger.warning("otlp_invalid")
        return _error(content_type, 400, "Invalid OTLP telemetry")
    except SQLAlchemyError:
        logger.warning("otlp_storage_unavailable")
        return _error(content_type, 503, "Telemetry storage unavailable")
