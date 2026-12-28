import json
import logging
from datetime import UTC, datetime

SAFE_EVENTS = frozenset(
    {
        "api_access_audit_failed",
        "api_access_denied",
        "backup_access_audit_failed",
        "backup_access_denied",
        "backup_creation_failed",
        "backup_download_verification_failed",
        "backup_failure_history_unavailable",
        "backup_staging_failed",
        "billing_invalid_response",
        "database_not_ready",
        "otlp_invalid",
        "otlp_storage_unavailable",
        "restore_failed",
        "restore_failure_audit_unavailable",
        "restore_recovery_failed",
        "schema_not_ready",
    }
)


class SafeJsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        # Never serialize arbitrary messages, arguments, exceptions, or extra fields.
        event = (
            record.msg if isinstance(record.msg, str) and record.msg in SAFE_EVENTS else "redacted"
        )
        return json.dumps(
            {
                "timestamp": datetime.fromtimestamp(record.created, UTC).isoformat(),
                "level": record.levelname,
                "event": event,
            }
        )


def configure_logging() -> None:
    logger = logging.getLogger("aibm")
    handler = logging.StreamHandler()
    handler.setFormatter(SafeJsonFormatter())
    logger.handlers.clear()
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False
