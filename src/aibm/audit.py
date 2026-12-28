from datetime import datetime
from uuid import uuid4

from sqlalchemy import Connection

from aibm.models import audit_logs


def record_operator_action(
    connection: Connection,
    *,
    actor_id: str,
    action: str,
    resource_type: str,
    resource_id: str,
    timestamp: datetime,
) -> None:
    connection.execute(
        audit_logs.insert().values(
            id=str(uuid4()),
            created_at=timestamp,
            actor_type="operator",
            actor_id=actor_id,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            result="success",
            metadata_json="{}",
        )
    )
