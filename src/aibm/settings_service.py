from datetime import UTC, datetime

from sqlalchemy import Engine, select
from sqlalchemy.dialects.sqlite import insert

from aibm.audit import record_operator_action
from aibm.config import PlanSettings
from aibm.models import settings


def load_plan(engine: Engine) -> PlanSettings:
    with engine.connect() as connection:
        value = connection.execute(
            select(settings.c.value_json).where(settings.c.key == "plan")
        ).scalar_one_or_none()
    return PlanSettings() if value is None else PlanSettings.model_validate_json(value)


def save_plan(engine: Engine, plan: PlanSettings, *, actor_id: str) -> None:
    if not actor_id.strip():
        raise ValueError("An operator identity is required")
    plan = PlanSettings.model_validate(plan.model_dump())
    now = datetime.now(UTC)
    statement = insert(settings).values(
        key="plan", value_json=plan.model_dump_json(), updated_at=now
    )
    with engine.begin() as connection:
        connection.execute(
            statement.on_conflict_do_update(
                index_elements=[settings.c.key],
                set_={"value_json": statement.excluded.value_json, "updated_at": now},
            )
        )
        record_operator_action(
            connection,
            actor_id=actor_id,
            action="plan_updated",
            resource_type="settings",
            resource_id="plan",
            timestamp=now,
        )
