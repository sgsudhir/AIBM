import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import Engine, desc, select
from sqlalchemy.dialects.sqlite import insert

from aibm.accounting import add_exact, calendar_month
from aibm.config import BudgetPolicySettings, PlanSettings, Settings
from aibm.models import (
    agent_allocations,
    audit_logs,
    billing_items,
    billing_snapshots,
    model_usage,
)
from aibm.models import (
    settings as settings_table,
)


@dataclass(frozen=True)
class BudgetStatus:
    period: str
    allowance: Decimal
    github_reported_credits: Decimal
    otel_estimated_credits: Decimal
    active_reserved_credits: Decimal
    remaining_unreserved_credits: Decimal
    policy_state: str
    data_state: str
    billing_fetched_at: datetime | None


@dataclass(frozen=True)
class AuthorizationResult:
    authorized: bool
    reason_code: str | None
    message: str
    allocation_id: str | None = None
    reserved_credits: Decimal = Decimal(0)
    remaining_unreserved_credits: Decimal = Decimal(0)
    expires_at: datetime | None = None
    hard_expires_at: datetime | None = None
    policy_state: str = "unknown"


def load_budget_policy(engine: Engine) -> BudgetPolicySettings:
    with engine.connect() as connection:
        value = connection.execute(
            select(settings_table.c.value_json).where(settings_table.c.key == "budget_policy")
        ).scalar_one_or_none()
    if value is None:
        return BudgetPolicySettings()
    return BudgetPolicySettings.model_validate_json(value)


def save_budget_policy(
    engine: Engine,
    policy: BudgetPolicySettings,
    *,
    actor_id: str,
    at: datetime | None = None,
) -> BudgetPolicySettings:
    if not actor_id.strip():
        raise ValueError("An operator identity is required")
    policy = BudgetPolicySettings.model_validate(policy.model_dump())
    now = at or datetime.now(UTC)
    with engine.begin() as connection:
        connection.execute(
            insert(settings_table)
            .values(
                key="budget_policy",
                value_json=policy.model_dump_json(),
                updated_at=now,
            )
            .on_conflict_do_update(
                index_elements=[settings_table.c.key],
                set_={
                    "value_json": policy.model_dump_json(),
                    "updated_at": now,
                },
            )
        )
        connection.execute(
            audit_logs.insert().values(
                id=str(uuid4()),
                created_at=now,
                actor_type="operator",
                actor_id=actor_id,
                action="budget_policy_updated",
                resource_type="settings",
                resource_id="budget_policy",
                result="success",
                reason_code=None,
                metadata_json="{}",
            )
        )
    return policy


def _latest_successful_usage(
    engine: Engine,
    *,
    at: datetime,
) -> tuple[Decimal, datetime | None]:
    month = calendar_month(at)
    with engine.connect() as connection:
        snapshot = (
            connection.execute(
                select(billing_snapshots)
                .where(
                    billing_snapshots.c.period_year == month.start.year,
                    billing_snapshots.c.period_month == month.start.month,
                    billing_snapshots.c.status == "current",
                )
                .order_by(desc(billing_snapshots.c.fetched_at))
                .limit(1)
            )
            .mappings()
            .first()
        )
        if snapshot is None:
            return Decimal(0), None
        items = (
            connection.execute(
                select(billing_items.c.gross_quantity).where(
                    billing_items.c.snapshot_id == snapshot["id"],
                    billing_items.c.gross_quantity.is_not(None),
                )
            )
            .scalars()
            .all()
        )
    used = Decimal(0)
    for item in items:
        used = add_exact(used, item)
    return used, snapshot["fetched_at"]


def _otel_estimate(engine: Engine, *, at: datetime) -> Decimal:
    month = calendar_month(at)
    with engine.connect() as connection:
        rows = (
            connection.execute(
                select(model_usage.c.estimated_credits).where(
                    model_usage.c.period_start >= month.start,
                    model_usage.c.period_start < month.end,
                )
            )
            .scalars()
            .all()
        )
    total = Decimal(0)
    for value in rows:
        total = add_exact(total, value)
    return total


def _active_reservations(connection: object, *, at: datetime) -> Decimal:
    from sqlalchemy import Connection

    assert isinstance(connection, Connection)
    rows = (
        connection.execute(
            select(agent_allocations.c.reserved_credits).where(
                agent_allocations.c.status.in_(("pending", "approved", "active")),
                agent_allocations.c.expires_at > at,
            )
        )
        .scalars()
        .all()
    )
    total = Decimal(0)
    for value in rows:
        total = add_exact(total, value)
    return total


def _policy_state(
    policy: BudgetPolicySettings,
    *,
    utilization_percent: Decimal,
) -> str:
    if utilization_percent >= policy.hard_stop_percent:
        return "exhausted"
    if utilization_percent >= policy.approval_percent:
        return "approval_required"
    if utilization_percent >= policy.restricted_percent:
        return "restricted"
    if utilization_percent >= policy.optimize_percent:
        return "optimize"
    if utilization_percent >= policy.warning_percent:
        return "warning"
    return "normal"


def get_budget_status(
    engine: Engine,
    settings: Settings,
    plan: PlanSettings,
) -> BudgetStatus:
    now = datetime.now(UTC)
    policy = load_budget_policy(engine)
    used, fetched_at = _latest_successful_usage(engine, at=now)
    otel = _otel_estimate(engine, at=now)
    stale = fetched_at is None or (
        now - fetched_at > timedelta(minutes=settings.billing_stale_after_minutes)
    )
    data_state = "missing" if fetched_at is None else "stale" if stale else "current"
    with engine.connect() as connection:
        reserved = _active_reservations(connection, at=now)

    allowance = plan.total_credits
    remaining = max(add_exact(allowance, used.copy_negate()), Decimal(0))
    remaining_unreserved = max(
        add_exact(remaining, reserved.copy_negate()),
        Decimal(0),
    )
    utilization = Decimal(0) if allowance == 0 else used * Decimal(100) / allowance
    state = "stale" if stale else _policy_state(policy, utilization_percent=utilization)
    return BudgetStatus(
        period=calendar_month(now).start.strftime("%Y-%m"),
        allowance=allowance,
        github_reported_credits=used,
        otel_estimated_credits=otel,
        active_reserved_credits=reserved,
        remaining_unreserved_credits=remaining_unreserved,
        policy_state=state,
        data_state=data_state,
        billing_fetched_at=fetched_at,
    )


def _record_audit(
    connection: object,
    *,
    action: str,
    resource_id: str | None,
    result: str,
    reason_code: str | None,
    at: datetime,
    metadata: dict[str, object] | None = None,
) -> None:
    from sqlalchemy import Connection

    assert isinstance(connection, Connection)
    connection.execute(
        audit_logs.insert().values(
            id=str(uuid4()),
            created_at=at,
            actor_type="agent",
            actor_id="controlled-agent",
            action=action,
            resource_type="agent_allocation",
            resource_id=resource_id,
            result=result,
            reason_code=reason_code,
            metadata_json=json.dumps(metadata or {}, sort_keys=True),
        )
    )


def authorize_agent(
    engine: Engine,
    settings: Settings,
    plan: PlanSettings,
    *,
    agent_id: str,
    project_key: str | None,
    requested_credits: Decimal,
    purpose: str,
    max_duration_minutes: int,
    idempotency_key: str | None,
) -> AuthorizationResult:
    if not agent_id.strip():
        return AuthorizationResult(False, "INVALID_REQUEST", "An agent_id is required.")
    if not purpose.strip():
        return AuthorizationResult(False, "INVALID_REQUEST", "A purpose is required.")
    if requested_credits <= 0:
        return AuthorizationResult(
            False,
            "INVALID_REQUEST",
            "requested_credits must be greater than zero.",
        )
    now = datetime.now(UTC)
    policy = load_budget_policy(engine)
    if not policy.enabled:
        _record_denial(
            engine,
            agent_id=agent_id,
            reason_code="POLICY_DISABLED",
            at=now,
        )
        return AuthorizationResult(
            False,
            "POLICY_DISABLED",
            "Budget policy is disabled.",
        )

    status = get_budget_status(engine, settings, plan)
    if status.data_state == "missing" and not settings.bootstrap_authorization_enabled:
        _record_denial(
            engine,
            agent_id=agent_id,
            reason_code="BUDGET_UNKNOWN",
            at=now,
        )
        return AuthorizationResult(
            False,
            "BUDGET_UNKNOWN",
            "No successful GitHub billing view is available.",
            policy_state=status.policy_state,
        )
    if status.data_state == "stale":
        _record_denial(
            engine,
            agent_id=agent_id,
            reason_code="STALE_BUDGET",
            at=now,
        )
        return AuthorizationResult(
            False,
            "STALE_BUDGET",
            "The GitHub billing view is stale.",
            policy_state=status.policy_state,
        )

    if status.data_state == "missing":
        remaining = settings.bootstrap_hard_cap_credits
        policy_state = "bootstrap"
    else:
        remaining = status.remaining_unreserved_credits
        policy_state = status.policy_state

    if max_duration_minutes < 1:
        return AuthorizationResult(False, "INVALID_REQUEST", "Invalid allocation duration.")
    if max_duration_minutes > policy.default_allocation_minutes:
        max_duration_minutes = policy.default_allocation_minutes
    if requested_credits > policy.max_allocation_credits:
        _record_denial(
            engine,
            agent_id=agent_id,
            reason_code="REQUEST_TOO_LARGE",
            at=now,
        )
        return AuthorizationResult(
            False,
            "REQUEST_TOO_LARGE",
            "The requested allocation exceeds the configured maximum.",
            remaining_unreserved_credits=remaining,
            policy_state=policy_state,
        )

    if policy_state == "exhausted":
        reason = "BUDGET_EXHAUSTED"
    elif policy_state == "approval_required":
        reason = "APPROVAL_REQUIRED"
    elif (
        policy_state == "restricted"
        and requested_credits > policy.conservative_restricted_cap_credits
    ):
        reason = "REQUEST_RESTRICTED"
    elif requested_credits > remaining:
        reason = "INSUFFICIENT_BUDGET"
    else:
        reason = None

    if reason is not None:
        _record_denial(
            engine,
            agent_id=agent_id,
            reason_code=reason,
            at=now,
        )
        message = {
            "BUDGET_EXHAUSTED": "The monthly allowance is exhausted.",
            "APPROVAL_REQUIRED": "An administrator approval is required.",
            "REQUEST_RESTRICTED": (
                "The requested allocation exceeds the restricted allocation cap."
            ),
            "INSUFFICIENT_BUDGET": (
                "The requested allocation exceeds the remaining controllable budget."
            ),
        }[reason]
        return AuthorizationResult(
            False,
            reason,
            message,
            remaining_unreserved_credits=remaining,
            policy_state=policy_state,
        )

    hard_expires_at = now + timedelta(minutes=max_duration_minutes)
    expires_at = min(
        now + timedelta(minutes=policy.heartbeat_grace_minutes),
        hard_expires_at,
    )
    allocation_id = str(uuid4())
    connection = engine.connect()
    try:
        connection.exec_driver_sql("BEGIN IMMEDIATE")
        connection.execute(
            agent_allocations.update()
            .where(
                agent_allocations.c.status.in_(("pending", "approved", "active")),
                agent_allocations.c.expires_at <= now,
            )
            .values(status="expired", updated_at=now)
        )
        active_reserved = _active_reservations(connection, at=now)
        locked_status = get_budget_status(engine, settings, plan)
        if locked_status.data_state == "missing":
            locked_remaining = max(
                add_exact(
                    settings.bootstrap_hard_cap_credits,
                    active_reserved.copy_negate(),
                ),
                Decimal(0),
            )
            policy_state = "bootstrap"
        else:
            locked_remaining = locked_status.remaining_unreserved_credits
            policy_state = locked_status.policy_state
        if idempotency_key:
            existing = (
                connection.execute(
                    select(agent_allocations).where(
                        agent_allocations.c.idempotency_key == idempotency_key
                    )
                )
                .mappings()
                .first()
            )
            if existing is not None:
                if existing["agent_id"] != agent_id:
                    connection.rollback()
                    return AuthorizationResult(
                        False,
                        "IDEMPOTENCY_CONFLICT",
                        "The idempotency key belongs to another agent.",
                        policy_state=policy_state,
                    )
                existing_hard_expiry = existing["hard_expires_at"] or existing["expires_at"]
                if (
                    existing["status"] in {"revoked", "expired", "completed"}
                    or existing["expires_at"] <= now
                    or existing_hard_expiry <= now
                ):
                    connection.commit()
                    reason = (
                        f"ALLOCATION_{existing['status'].upper()}"
                        if existing["status"] in {"revoked", "expired", "completed"}
                        else "ALLOCATION_EXPIRED"
                    )
                    return AuthorizationResult(
                        False,
                        reason,
                        "The idempotent allocation is no longer active.",
                        policy_state=policy_state,
                    )
                connection.commit()
                return AuthorizationResult(
                    True,
                    None,
                    "Allocation already authorized.",
                    allocation_id=existing["id"],
                    reserved_credits=existing["reserved_credits"],
                    remaining_unreserved_credits=locked_remaining,
                    expires_at=existing["expires_at"],
                    hard_expires_at=existing_hard_expiry,
                    policy_state=policy_state,
                )
        if locked_status.data_state == "missing":
            current_remaining = locked_remaining
        else:
            current_remaining = locked_status.remaining_unreserved_credits
            locked_reason: str | None = None
            if policy_state == "exhausted":
                locked_reason = "BUDGET_EXHAUSTED"
            elif policy_state == "approval_required":
                locked_reason = "APPROVAL_REQUIRED"
            elif (
                policy_state == "restricted"
                and requested_credits > policy.conservative_restricted_cap_credits
            ):
                locked_reason = "REQUEST_RESTRICTED"
            if locked_reason is not None:
                message = {
                    "BUDGET_EXHAUSTED": "The monthly allowance is exhausted.",
                    "APPROVAL_REQUIRED": "An administrator approval is required.",
                    "REQUEST_RESTRICTED": (
                        "The requested allocation exceeds the restricted allocation cap."
                    ),
                }[locked_reason]
                _record_audit(
                    connection,
                    action="agent_authorization_denied",
                    resource_id=None,
                    result="denied",
                    reason_code=locked_reason,
                    at=now,
                )
                connection.commit()
                return AuthorizationResult(
                    False,
                    locked_reason,
                    message,
                    remaining_unreserved_credits=current_remaining,
                    policy_state=policy_state,
                )
        if requested_credits > current_remaining:
            _record_audit(
                connection,
                action="agent_authorization_denied",
                resource_id=None,
                result="denied",
                reason_code="INSUFFICIENT_BUDGET",
                at=now,
            )
            connection.commit()
            return AuthorizationResult(
                False,
                "INSUFFICIENT_BUDGET",
                "The requested allocation exceeds the remaining controllable budget.",
                remaining_unreserved_credits=current_remaining,
                policy_state=policy_state,
            )
        connection.execute(
            agent_allocations.insert().values(
                id=allocation_id,
                agent_id=agent_id,
                project_key=project_key,
                requested_credits=requested_credits,
                reserved_credits=requested_credits,
                consumed_estimate_credits=Decimal(0),
                status="approved",
                purpose=purpose,
                created_at=now,
                expires_at=expires_at,
                hard_expires_at=hard_expires_at,
                updated_at=now,
                idempotency_key=idempotency_key,
                heartbeat_at=now,
            )
        )
        _record_audit(
            connection,
            action="agent_authorization_allowed",
            resource_id=allocation_id,
            result="success",
            reason_code=None,
            at=now,
            metadata={"agent_id": agent_id, "reserved_credits": str(requested_credits)},
        )
        connection.commit()
    except Exception:
        connection.rollback()
        _record_denial(
            engine,
            agent_id=agent_id,
            reason_code="POLICY_EVALUATION_FAILED",
            at=now,
        )
        return AuthorizationResult(
            False,
            "POLICY_EVALUATION_FAILED",
            "Budget state could not be evaluated safely.",
            policy_state="unknown",
        )
    finally:
        connection.close()

    return AuthorizationResult(
        True,
        None,
        "Allocation authorized.",
        allocation_id=allocation_id,
        reserved_credits=requested_credits,
        remaining_unreserved_credits=max(
            add_exact(current_remaining, requested_credits.copy_negate()),
            Decimal(0),
        ),
        expires_at=expires_at,
        hard_expires_at=hard_expires_at,
        policy_state=policy_state,
    )


def _record_denial(
    engine: Engine,
    *,
    agent_id: str,
    reason_code: str,
    at: datetime,
) -> None:
    with engine.begin() as connection:
        connection.execute(
            audit_logs.insert().values(
                id=str(uuid4()),
                created_at=at,
                actor_type="agent",
                actor_id=agent_id,
                action="agent_authorization_denied",
                resource_type="agent_allocation",
                resource_id=None,
                result="denied",
                reason_code=reason_code,
                metadata_json="{}",
            )
        )


def heartbeat_allocation(
    engine: Engine,
    policy: BudgetPolicySettings,
    *,
    agent_id: str,
    allocation_id: str,
) -> tuple[bool, str | None, datetime | None]:
    now = datetime.now(UTC)
    connection = engine.connect()
    try:
        connection.exec_driver_sql("BEGIN IMMEDIATE")
        row = (
            connection.execute(
                select(agent_allocations).where(
                    agent_allocations.c.id == allocation_id,
                    agent_allocations.c.agent_id == agent_id,
                )
            )
            .mappings()
            .first()
        )
        if row is None:
            connection.rollback()
            return False, "ALLOCATION_NOT_FOUND", None
        hard_expires_at = row["hard_expires_at"] or row["expires_at"]
        if row["status"] in {"revoked", "expired", "completed"}:
            connection.rollback()
            return False, f"ALLOCATION_{row['status'].upper()}", row["expires_at"]
        if row["expires_at"] <= now or hard_expires_at <= now:
            connection.execute(
                agent_allocations.update()
                .where(agent_allocations.c.id == allocation_id)
                .values(status="expired", updated_at=now)
            )
            _record_audit(
                connection,
                action="agent_allocation_expired",
                resource_id=allocation_id,
                result="denied",
                reason_code="ALLOCATION_EXPIRED",
                at=now,
            )
            connection.commit()
            return False, "ALLOCATION_EXPIRED", row["expires_at"]
        expires_at = min(
            now + timedelta(minutes=policy.heartbeat_grace_minutes),
            hard_expires_at,
        )
        connection.execute(
            agent_allocations.update()
            .where(agent_allocations.c.id == allocation_id)
            .values(status="active", heartbeat_at=now, expires_at=expires_at, updated_at=now)
        )
        _record_audit(
            connection,
            action="agent_allocation_heartbeat",
            resource_id=allocation_id,
            result="success",
            reason_code=None,
            at=now,
        )
        connection.commit()
        return True, None, expires_at
    except Exception:
        connection.rollback()
        return False, "POLICY_EVALUATION_FAILED", None
    finally:
        connection.close()


def complete_allocation(
    engine: Engine,
    *,
    agent_id: str,
    allocation_id: str,
    reported_credits: Decimal | None,
) -> tuple[bool, str | None, Decimal | None]:
    if reported_credits is not None and reported_credits < 0:
        return False, "INVALID_REQUEST", Decimal(0)
    now = datetime.now(UTC)
    connection = engine.connect()
    try:
        connection.exec_driver_sql("BEGIN IMMEDIATE")
        row = (
            connection.execute(
                select(agent_allocations).where(
                    agent_allocations.c.id == allocation_id,
                    agent_allocations.c.agent_id == agent_id,
                )
            )
            .mappings()
            .first()
        )
        if row is None:
            connection.rollback()
            return False, "ALLOCATION_NOT_FOUND", Decimal(0)
        if row["status"] == "completed":
            connection.rollback()
            return True, None, row["consumed_estimate_credits"]
        if row["status"] == "revoked":
            connection.rollback()
            return False, "ALLOCATION_REVOKED", Decimal(0)
        connection.execute(
            agent_allocations.update()
            .where(agent_allocations.c.id == allocation_id)
            .values(
                status="completed",
                consumed_estimate_credits=reported_credits,
                updated_at=now,
            )
        )
        _record_audit(
            connection,
            action="agent_allocation_completed",
            resource_id=allocation_id,
            result="success",
            reason_code=None,
            at=now,
            metadata={
                "reported_credits": (
                    str(reported_credits) if reported_credits is not None else None
                )
            },
        )
        connection.commit()
        return True, None, reported_credits
    except Exception:
        connection.rollback()
        return False, "POLICY_EVALUATION_FAILED", Decimal(0)
    finally:
        connection.close()


def revoke_allocation(
    engine: Engine,
    *,
    agent_id: str,
    allocation_id: str,
) -> tuple[bool, str | None]:
    now = datetime.now(UTC)
    connection = engine.connect()
    try:
        connection.exec_driver_sql("BEGIN IMMEDIATE")
        row = (
            connection.execute(
                select(agent_allocations).where(
                    agent_allocations.c.id == allocation_id,
                    agent_allocations.c.agent_id == agent_id,
                )
            )
            .mappings()
            .first()
        )
        if row is None:
            connection.rollback()
            return False, "ALLOCATION_NOT_FOUND"
        if row["status"] in {"revoked", "completed", "expired"}:
            connection.rollback()
            return True, None
        connection.execute(
            agent_allocations.update()
            .where(agent_allocations.c.id == allocation_id)
            .values(status="revoked", updated_at=now)
        )
        _record_audit(
            connection,
            action="agent_allocation_revoked",
            resource_id=allocation_id,
            result="success",
            reason_code=None,
            at=now,
        )
        connection.commit()
        return True, None
    except Exception:
        connection.rollback()
        return False, "POLICY_EVALUATION_FAILED"
    finally:
        connection.close()


def get_allocation(
    engine: Engine,
    *,
    agent_id: str,
    allocation_id: str,
) -> dict[str, object] | None:
    with engine.connect() as connection:
        row = (
            connection.execute(
                select(agent_allocations).where(
                    agent_allocations.c.id == allocation_id,
                    agent_allocations.c.agent_id == agent_id,
                )
            )
            .mappings()
            .first()
        )
    return dict(row) if row is not None else None
