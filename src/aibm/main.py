import asyncio
import logging
from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from alembic.util import CommandError
from fastapi import Depends, FastAPI, Header, Request, status
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool

from aibm.accounting import add_exact
from aibm.backup_api import BackupAuthorizationError, backup_router
from aibm.billing import (
    GitHubBillingClient,
    billing_history,
    http_error_code,
    latest_snapshot,
    refresh_billing,
)
from aibm.budgets import (
    authorize_agent,
    complete_allocation,
    get_allocation,
    get_budget_status,
    heartbeat_allocation,
    load_budget_policy,
    revoke_allocation,
    save_budget_policy,
)
from aibm.config import BudgetPolicySettings, PlanSettings, Settings
from aibm.dashboard import (
    agent_usage,
    daily_usage,
    last_telemetry_received,
    model_usage,
    session_detail,
    session_list,
)
from aibm.database import create_database_engine, schema_is_current
from aibm.exchange_rates import (
    ExchangeRateProviderError,
    active_rate,
    convert_usd_to_inr,
    exchange_rate_status,
    load_fx_mode,
    refresh_exchange_rate,
    save_manual_rate,
    set_fx_mode,
)
from aibm.logging import configure_logging
from aibm.maintenance import Maintenance, MaintenanceMiddleware
from aibm.otlp import handle_otlp
from aibm.privacy import contains_secret
from aibm.security import APIAuthorization, APIAuthorizationError, authorization_error
from aibm.settings_service import load_plan, save_plan

logger = logging.getLogger("aibm")


def _sum_exact(values: Iterable[Decimal]) -> Decimal:
    total = Decimal(0)
    for value in values:
        total = add_exact(total, value)
    return total


class HealthResponse(BaseModel):
    status: str


class ErrorDetail(BaseModel):
    code: str
    message: str
    details: dict[str, str]


class ErrorResponse(BaseModel):
    error: ErrorDetail


def sensitive_input_error() -> JSONResponse:
    return JSONResponse(
        status_code=422,
        content={
            "error": {
                "code": "SENSITIVE_INPUT",
                "message": "Request contains a detected secret.",
                "details": {},
            }
        },
    )


class BillingRefreshResponse(BaseModel):
    snapshot_id: str
    status: str
    http_status: int | None
    error_code: str | None
    item_count: int


class AgentAuthorizeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agent_id: str = Field(min_length=1)
    project_key: str | None = None
    requested_credits: Decimal = Field(gt=0, allow_inf_nan=False)
    purpose: str = Field(min_length=1)
    max_duration_minutes: int = Field(default=45, ge=1, le=1440)

    @field_validator("requested_credits", mode="before")
    @classmethod
    def reject_float(cls, value: Any) -> Any:
        if isinstance(value, float | bool):
            raise ValueError("Use a decimal string, integer, or Decimal")
        return value


class AgentCompleteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    allocation_id: str = Field(min_length=1)
    reported_input_tokens: int | None = Field(default=None, ge=0)
    reported_output_tokens: int | None = Field(default=None, ge=0)
    reported_credits: Decimal | None = Field(default=None, ge=0, allow_inf_nan=False)
    ended_at: datetime | None = None

    @field_validator("reported_credits", mode="before")
    @classmethod
    def reject_float(cls, value: Any) -> Any:
        if value is None:
            return value
        if isinstance(value, float | bool):
            raise ValueError("Use a decimal string, integer, or Decimal")
        return value


class ManualExchangeRateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rate: Decimal = Field(gt=0, allow_inf_nan=False)
    observation_date: date

    @field_validator("rate", mode="before")
    @classmethod
    def reject_float(cls, value: Any) -> Any:
        if isinstance(value, float | bool):
            raise ValueError("Use a decimal string, integer, or Decimal")
        return value


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    engine = create_database_engine(settings)
    maintenance = Maintenance()
    authorization = APIAuthorization(settings, engine)
    require_read = Depends(authorization.require("read"))
    require_admin = Depends(authorization.require("admin"))
    require_mutating_agent = Depends(authorization.require_mutation("budget:request"))
    require_mutating_admin = Depends(authorization.require_mutation("admin"))

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        configure_logging()
        background_tasks: list[asyncio.Task[None]] = []
        if settings.billing_poll_interval_seconds > 0:

            async def poller() -> None:
                while True:
                    await asyncio.sleep(settings.billing_poll_interval_seconds)
                    if settings.github_username and settings.github_pat:
                        client = GitHubBillingClient(
                            username=settings.github_username,
                            pat=settings.github_pat,
                            api_version=settings.github_api_version,
                            base_url=settings.github_api_base_url,
                        )
                        async with maintenance.operation() as allowed:
                            if allowed:
                                await run_in_threadpool(
                                    refresh_billing,
                                    engine,
                                    client,
                                    secrets=settings.secret_values(),
                                )

            background_tasks.append(asyncio.create_task(poller()))

        async def fx_poller() -> None:
            while True:
                try:
                    await run_in_threadpool(refresh_exchange_rate, engine, settings)
                except ExchangeRateProviderError:
                    logger.warning("fx_provider_unavailable")
                except SQLAlchemyError:
                    logger.warning("fx_storage_unavailable")
                interval = settings.fx_poll_interval_seconds
                if settings.fx_api_key is None:
                    interval = max(interval, 86400)
                await asyncio.sleep(interval)

        background_tasks.append(asyncio.create_task(fx_poller()))

        try:
            yield
        finally:
            for task in background_tasks:
                task.cancel()
            await asyncio.gather(*background_tasks, return_exceptions=True)
            engine.dispose()

    app = FastAPI(title="AIBM", lifespan=lifespan)
    app.add_middleware(MaintenanceMiddleware, maintenance=maintenance)
    app.include_router(backup_router(engine, settings, maintenance))

    @app.exception_handler(BackupAuthorizationError)
    async def backup_auth_error(_request: Request, exc: BackupAuthorizationError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": {"code": exc.code, "message": exc.message, "details": {}}},
        )

    @app.exception_handler(APIAuthorizationError)
    async def api_auth_error(_request: Request, exc: APIAuthorizationError) -> JSONResponse:
        return authorization_error(exc)

    @app.exception_handler(RequestValidationError)
    async def validation_error(_request: Request, _exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content={
                "error": {
                    "code": "INVALID_REQUEST",
                    "message": "Request validation failed.",
                    "details": {},
                }
            },
        )

    static_dir = Path(__file__).with_name("static")
    app.mount("/static", StaticFiles(directory=static_dir), name="static")

    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    def dashboard() -> HTMLResponse:
        index = static_dir / "index.html"
        return HTMLResponse(index.read_text(encoding="utf-8"))

    @app.get("/health", response_model=HealthResponse)
    def health() -> HealthResponse:
        return HealthResponse(status="ok")

    @app.get("/ready", response_model=HealthResponse, responses={503: {"model": ErrorResponse}})
    def ready() -> HealthResponse | JSONResponse:
        try:
            if schema_is_current(engine):
                return HealthResponse(status="ready")
            logger.warning("schema_not_ready")
        except (SQLAlchemyError, CommandError, OSError):
            logger.warning("database_not_ready")
        error = ErrorResponse(
            error=ErrorDetail(
                code="NOT_READY", message="Database unavailable or schema not current.", details={}
            )
        )
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, content=error.model_dump()
        )

    @app.post("/v1/traces")
    async def traces(request: Request) -> Response:
        return await handle_otlp(request, engine, signal="traces", secrets=settings.secret_values())

    @app.post("/v1/metrics")
    async def metrics(request: Request) -> Response:
        return await handle_otlp(
            request, engine, signal="metrics", secrets=settings.secret_values()
        )

    def billing_client() -> GitHubBillingClient:
        if not settings.github_username or not settings.github_pat:
            raise ValueError("GitHub billing is not configured")
        return GitHubBillingClient(
            username=settings.github_username,
            pat=settings.github_pat,
            api_version=settings.github_api_version,
            base_url=settings.github_api_base_url,
        )

    @app.post(
        "/api/v1/billing/refresh",
        response_model=BillingRefreshResponse,
        dependencies=[require_mutating_admin],
    )
    async def billing_refresh() -> Response:
        try:
            client = billing_client()
            result = await run_in_threadpool(
                refresh_billing, engine, client, secrets=settings.secret_values()
            )
            return JSONResponse(content=BillingRefreshResponse(**result.__dict__).model_dump())
        except ValueError as exc:
            error = ErrorResponse(
                error=ErrorDetail(
                    code="BILLING_NOT_CONFIGURED",
                    message=str(exc),
                    details={},
                )
            )
            return JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content=error.model_dump(),
            )

    @app.get("/api/v1/billing/current", dependencies=[require_read])
    async def billing_current() -> dict[str, object]:
        now = datetime.now(UTC)
        record = await run_in_threadpool(
            latest_snapshot,
            engine,
            year=now.year,
            month=now.month,
        )
        if record is None:
            return {"snapshot": None, "items": [], "freshness": "missing"}
        attempt = record["snapshot"]
        successful = await run_in_threadpool(
            latest_snapshot, engine, year=now.year, month=now.month, success_only=True
        )
        selected = successful if successful is not None else record
        snapshot = selected["snapshot"]
        fresh = (
            successful is not None
            and attempt["status"] == "current"
            and now - snapshot["fetched_at"]
            <= timedelta(minutes=settings.billing_stale_after_minutes)
        )
        return {
            "snapshot": {
                "id": snapshot["id"],
                "account_login": snapshot["account_login"],
                "period_year": snapshot["period_year"],
                "period_month": snapshot["period_month"],
                "fetched_at": snapshot["fetched_at"],
                "http_status": snapshot["http_status"],
                "status": snapshot["status"],
                "error_code": snapshot["error_code"],
                "response_sha256": snapshot["response_sha256"],
            },
            "items": selected["items"],
            "freshness": "current" if fresh else "stale_or_error",
            "latest_attempt": {
                "status": attempt["status"],
                "error_code": attempt["error_code"],
                "fetched_at": attempt["fetched_at"],
            },
        }

    @app.get("/api/v1/billing/history", dependencies=[require_read])
    async def billing_history_route(limit: int = 24) -> list[dict[str, object]]:
        rows = await run_in_threadpool(billing_history, engine, limit=limit)
        return [dict(row) for row in rows]

    @app.post("/api/v1/billing/test", dependencies=[require_mutating_admin])
    async def billing_test() -> Response:
        try:
            client = billing_client()
            http_status, _body, transport_error = await run_in_threadpool(client.fetch_usage)
            if transport_error is not None:
                return JSONResponse(
                    content={
                        "connected": False,
                        "http_status": http_status,
                        "error_code": transport_error,
                    }
                )
            if http_status is not None and 200 <= http_status < 300:
                return JSONResponse(
                    content={"connected": True, "http_status": http_status, "error_code": None}
                )
            return JSONResponse(
                content={
                    "connected": False,
                    "http_status": http_status,
                    "error_code": http_error_code(http_status),
                }
            )
        except ValueError as exc:
            return JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content={
                    "error": {
                        "code": "BILLING_NOT_CONFIGURED",
                        "message": str(exc),
                        "details": {},
                    }
                },
            )

    @app.get("/api/v1/budget/status", dependencies=[require_read])
    async def budget_status() -> dict[str, object]:
        plan = await run_in_threadpool(load_plan, engine)
        status_result = await run_in_threadpool(
            get_budget_status,
            engine,
            settings,
            plan,
        )
        return {
            "period": status_result.period,
            "allowance": {
                "base_credits": str(plan.base_credits),
                "flex_credits": str(plan.flex_credits),
                "total_credits": str(status_result.allowance),
            },
            "usage": {
                "github_reported_credits": str(status_result.github_reported_credits),
                "otel_estimated_credits": str(status_result.otel_estimated_credits),
                "remaining_unreserved_credits": str(status_result.remaining_unreserved_credits),
                "reserved_for_controlled_agents": str(status_result.active_reserved_credits),
            },
            "policy": {
                "state": status_result.policy_state,
                "data_state": status_result.data_state,
            },
            "billing_fetched_at": status_result.billing_fetched_at,
        }

    @app.get("/api/v1/budget/policies", dependencies=[require_read])
    async def budget_policies() -> dict[str, object]:
        policy = await run_in_threadpool(load_budget_policy, engine)
        return policy.model_dump(mode="json")

    @app.put("/api/v1/budget/policies", dependencies=[require_mutating_admin])
    async def update_budget_policies(policy: BudgetPolicySettings) -> dict[str, object]:
        saved = await run_in_threadpool(
            save_budget_policy,
            engine,
            policy,
            actor_id="operator",
        )
        return saved.model_dump(mode="json")

    @app.post("/api/v1/agents/authorize", dependencies=[require_mutating_agent])
    async def agents_authorize(
        request: AgentAuthorizeRequest,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ) -> Response:
        if contains_secret(
            [request.model_dump(mode="json"), idempotency_key], settings.secret_values()
        ):
            return sensitive_input_error()
        plan = await run_in_threadpool(load_plan, engine)
        result = await run_in_threadpool(
            authorize_agent,
            engine,
            settings,
            plan,
            agent_id=request.agent_id,
            project_key=request.project_key,
            requested_credits=request.requested_credits,
            purpose=request.purpose,
            max_duration_minutes=request.max_duration_minutes,
            idempotency_key=idempotency_key,
        )
        if result.authorized:
            return JSONResponse(
                content={
                    "authorized": True,
                    "allocation_id": result.allocation_id,
                    "reserved_credits": str(result.reserved_credits),
                    "remaining_unreserved_credits": str(result.remaining_unreserved_credits),
                    "expires_at": result.expires_at.isoformat()
                    if result.expires_at is not None
                    else None,
                    "hard_expires_at": result.hard_expires_at.isoformat()
                    if result.hard_expires_at is not None
                    else None,
                    "policy_state": result.policy_state,
                }
            )
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT
            if result.reason_code
            in {"INSUFFICIENT_BUDGET", "REQUEST_TOO_LARGE", "REQUEST_RESTRICTED"}
            else status.HTTP_503_SERVICE_UNAVAILABLE
            if result.reason_code in {"BUDGET_UNKNOWN", "STALE_BUDGET", "POLICY_DISABLED"}
            else status.HTTP_403_FORBIDDEN,
            content={
                "authorized": False,
                "reason_code": result.reason_code,
                "message": result.message,
                "remaining_unreserved_credits": str(result.remaining_unreserved_credits),
                "policy_state": result.policy_state,
            },
        )

    @app.post(
        "/api/v1/agents/{agent_id}/heartbeat",
        dependencies=[require_mutating_agent],
    )
    async def agent_heartbeat(agent_id: str, allocation_id: str) -> Response:
        policy = await run_in_threadpool(load_budget_policy, engine)
        ok, reason, expires_at = await run_in_threadpool(
            heartbeat_allocation,
            engine,
            policy,
            agent_id=agent_id,
            allocation_id=allocation_id,
        )
        if not ok:
            http_status = (
                status.HTTP_404_NOT_FOUND
                if reason == "ALLOCATION_NOT_FOUND"
                else status.HTTP_409_CONFLICT
            )
            return JSONResponse(
                status_code=http_status,
                content={"ok": False, "reason_code": reason},
            )
        return JSONResponse(
            content={
                "ok": True,
                "allocation_id": allocation_id,
                "expires_at": expires_at.isoformat() if expires_at is not None else None,
            }
        )

    @app.get("/api/v1/agents/{agent_id}/allocation", dependencies=[require_read])
    async def agent_allocation(agent_id: str, allocation_id: str) -> Response:
        row = await run_in_threadpool(
            get_allocation,
            engine,
            agent_id=agent_id,
            allocation_id=allocation_id,
        )
        if row is None:
            return JSONResponse(
                status_code=status.HTTP_404_NOT_FOUND,
                content={
                    "error": {
                        "code": "ALLOCATION_NOT_FOUND",
                        "message": "Allocation was not found.",
                        "details": {},
                    }
                },
            )
        return JSONResponse(
            content={
                "id": row["id"],
                "agent_id": row["agent_id"],
                "status": row["status"],
                "requested_credits": str(row["requested_credits"]),
                "reserved_credits": str(row["reserved_credits"]),
                "consumed_estimate_credits": (
                    str(row["consumed_estimate_credits"])
                    if row["consumed_estimate_credits"] is not None
                    else None
                ),
                "expires_at": row["expires_at"].isoformat()
                if isinstance(row["expires_at"], datetime)
                else row["expires_at"],
                "hard_expires_at": (
                    row["hard_expires_at"].isoformat()
                    if isinstance(row["hard_expires_at"], datetime)
                    else row["hard_expires_at"]
                    if row["hard_expires_at"] is not None
                    else row["expires_at"].isoformat()
                    if isinstance(row["expires_at"], datetime)
                    else row["expires_at"]
                ),
                "heartbeat_at": row["heartbeat_at"].isoformat()
                if isinstance(row["heartbeat_at"], datetime)
                else row["heartbeat_at"],
            }
        )

    @app.get("/api/v1/agents/{agent_id}/status", dependencies=[require_read])
    async def agent_status(agent_id: str, allocation_id: str) -> Response:
        row = await run_in_threadpool(
            get_allocation,
            engine,
            agent_id=agent_id,
            allocation_id=allocation_id,
        )
        if row is None:
            return JSONResponse(
                status_code=status.HTTP_404_NOT_FOUND,
                content={
                    "error": {
                        "code": "ALLOCATION_NOT_FOUND",
                        "message": "Allocation was not found.",
                        "details": {},
                    }
                },
            )
        return JSONResponse(
            content={
                "agent_id": row["agent_id"],
                "allocation_id": row["id"],
                "status": row["status"],
                "hard_expires_at": (
                    row["hard_expires_at"].isoformat()
                    if isinstance(row["hard_expires_at"], datetime)
                    else row["hard_expires_at"]
                ),
                "heartbeat_at": (
                    row["heartbeat_at"].isoformat()
                    if isinstance(row["heartbeat_at"], datetime)
                    else row["heartbeat_at"]
                ),
            }
        )

    @app.post(
        "/api/v1/agents/{agent_id}/allocation/complete",
        dependencies=[require_mutating_agent],
    )
    async def agent_complete(agent_id: str, request: AgentCompleteRequest) -> Response:
        ok, reason, consumed = await run_in_threadpool(
            complete_allocation,
            engine,
            agent_id=agent_id,
            allocation_id=request.allocation_id,
            reported_credits=request.reported_credits,
        )
        if not ok:
            return JSONResponse(
                status_code=status.HTTP_404_NOT_FOUND
                if reason == "ALLOCATION_NOT_FOUND"
                else status.HTTP_409_CONFLICT,
                content={"completed": False, "reason_code": reason},
            )
        return JSONResponse(
            content={
                "completed": True,
                "allocation_id": request.allocation_id,
                "consumed_estimate_credits": str(consumed) if consumed is not None else None,
            }
        )

    @app.post(
        "/api/v1/agents/{agent_id}/allocation/revoke",
        dependencies=[require_mutating_admin],
    )
    async def agent_revoke(agent_id: str, allocation_id: str) -> Response:
        ok, reason = await run_in_threadpool(
            revoke_allocation,
            engine,
            agent_id=agent_id,
            allocation_id=allocation_id,
        )
        if not ok:
            return JSONResponse(
                status_code=status.HTTP_404_NOT_FOUND
                if reason == "ALLOCATION_NOT_FOUND"
                else status.HTTP_409_CONFLICT,
                content={"revoked": False, "reason_code": reason},
            )
        return JSONResponse(content={"revoked": True, "allocation_id": allocation_id})

    @app.get("/api/v1/dashboard/summary", dependencies=[require_read])
    async def dashboard_summary() -> dict[str, object]:
        plan = await run_in_threadpool(load_plan, engine)
        budget = await run_in_threadpool(get_budget_status, engine, settings, plan)
        now = datetime.now(UTC)
        billing = await run_in_threadpool(
            latest_snapshot,
            engine,
            year=now.year,
            month=now.month,
        )
        successful_billing = await run_in_threadpool(
            latest_snapshot,
            engine,
            year=now.year,
            month=now.month,
            success_only=True,
        )
        recent = await run_in_threadpool(session_list, engine, limit=5)
        telemetry_received = await run_in_threadpool(last_telemetry_received, engine)
        fx_rate = await run_in_threadpool(active_rate, engine)
        subscription_usd = plan.subscription_usd
        usage_value_usd = budget.github_reported_credits * plan.usd_per_credit
        billing_items = successful_billing["items"] if successful_billing is not None else []
        net_quantities = [item["net_quantity"] for item in billing_items]
        discounted_quantities = [item["discount_quantity"] for item in billing_items]
        net_amounts = [item["net_amount"] for item in billing_items]
        net_billable_credits = (
            _sum_exact(value for value in net_quantities if value is not None)
            if net_quantities and all(value is not None for value in net_quantities)
            else None
        )
        discounted_credits = (
            _sum_exact(value for value in discounted_quantities if value is not None)
            if discounted_quantities and all(value is not None for value in discounted_quantities)
            else None
        )
        additional_billed_usd = (
            _sum_exact(value for value in net_amounts if value is not None)
            if net_amounts and all(value is not None for value in net_amounts)
            else None
        )
        subscription_inr = None
        usage_value_inr = None
        additional_billed_inr = None
        if fx_rate is not None:
            subscription_inr = (
                await run_in_threadpool(
                    convert_usd_to_inr,
                    engine,
                    subscription_usd,
                    exchange_rate_id=fx_rate.id,
                )
            ).inr
            usage_value_inr = (
                await run_in_threadpool(
                    convert_usd_to_inr,
                    engine,
                    usage_value_usd,
                    exchange_rate_id=fx_rate.id,
                )
            ).inr
            if additional_billed_usd is not None:
                additional_billed_inr = (
                    await run_in_threadpool(
                        convert_usd_to_inr,
                        engine,
                        additional_billed_usd,
                        exchange_rate_id=fx_rate.id,
                    )
                ).inr
        return {
            "period": budget.period,
            "plan_name": plan.plan_name,
            "account_type": plan.account_type,
            "allowance": {
                "base_credits": str(plan.base_credits),
                "flex_credits": str(plan.flex_credits),
                "total_credits": str(budget.allowance),
            },
            "used_credits": str(budget.github_reported_credits),
            "remaining_credits": str(
                max(
                    budget.allowance - budget.github_reported_credits,
                    Decimal(0),
                )
            ),
            "otel_estimated_credits": str(budget.otel_estimated_credits),
            "reserved_credits": str(budget.active_reserved_credits),
            "unreserved_credits": str(budget.remaining_unreserved_credits),
            "subscription_usd": str(subscription_usd),
            "usage_value_usd": str(usage_value_usd),
            "discounted_credits": (
                str(discounted_credits) if discounted_credits is not None else None
            ),
            "net_billable_credits": (
                str(net_billable_credits) if net_billable_credits is not None else None
            ),
            "additional_billed_usd": (
                str(additional_billed_usd) if additional_billed_usd is not None else None
            ),
            "additional_billed_inr": (
                str(additional_billed_inr) if additional_billed_inr is not None else None
            ),
            "subscription_inr": str(subscription_inr) if subscription_inr is not None else None,
            "usage_value_inr": str(usage_value_inr) if usage_value_inr is not None else None,
            "exchange_rate": str(fx_rate.rate) if fx_rate is not None else None,
            "exchange_rate_id": fx_rate.id if fx_rate is not None else None,
            "exchange_rate_date": (
                fx_rate.source_observation_date.isoformat() if fx_rate is not None else None
            ),
            "exchange_rate_source": fx_rate.source if fx_rate is not None else None,
            "exchange_rate_observed_at": (
                fx_rate.observed_at.isoformat() if fx_rate is not None else None
            ),
            "additional_billed": (
                str(additional_billed_usd) if additional_billed_usd is not None else None
            ),
            "policy_state": budget.policy_state,
            "data_state": budget.data_state,
            "billing_fetched_at": budget.billing_fetched_at,
            "billing_status": billing["snapshot"]["status"] if billing is not None else "missing",
            "telemetry_status": "observed" if telemetry_received is not None else "missing",
            "telemetry_last_received_at": telemetry_received,
            "recent_sessions": recent,
        }

    @app.get("/api/v1/usage/daily", dependencies=[require_read])
    async def usage_daily() -> dict[str, object]:
        return await run_in_threadpool(daily_usage, engine)

    @app.get("/api/v1/usage/models", dependencies=[require_read])
    async def usage_models() -> dict[str, object]:
        return await run_in_threadpool(model_usage, engine)

    @app.get("/api/v1/usage/agents", dependencies=[require_read])
    async def usage_agents() -> list[dict[str, object]]:
        return await run_in_threadpool(agent_usage, engine)

    @app.get("/api/v1/usage/sessions", dependencies=[require_read])
    async def usage_sessions(
        limit: int = 100, source: str | None = None
    ) -> list[dict[str, object]]:
        return await run_in_threadpool(
            session_list,
            engine,
            limit=limit,
            source=source,
        )

    @app.get("/api/v1/usage/sessions/{session_id}", dependencies=[require_read])
    async def usage_session_detail(session_id: str) -> Response:
        detail = await run_in_threadpool(session_detail, engine, session_id)
        if detail is None:
            return JSONResponse(
                status_code=status.HTTP_404_NOT_FOUND,
                content={
                    "error": {
                        "code": "SESSION_NOT_FOUND",
                        "message": "Session was not found.",
                        "details": {},
                    }
                },
            )
        return JSONResponse(content=jsonable_encoder(detail))

    @app.get("/api/v1/settings", dependencies=[require_admin])
    async def settings_get() -> dict[str, object]:
        plan = await run_in_threadpool(load_plan, engine)
        policy = await run_in_threadpool(load_budget_policy, engine)
        return {
            "plan": plan.model_dump(mode="json"),
            "policy": policy.model_dump(mode="json"),
            "github": {
                "username": settings.github_username,
                "api_version": settings.github_api_version,
                "connected": bool(settings.github_username and settings.github_pat),
            },
            "billing": {
                "poll_interval_seconds": settings.billing_poll_interval_seconds,
                "stale_after_minutes": settings.billing_stale_after_minutes,
            },
            "fx": await run_in_threadpool(exchange_rate_payload),
            "bootstrap": {
                "authorization_enabled": settings.bootstrap_authorization_enabled,
                "hard_cap_credits": str(settings.bootstrap_hard_cap_credits),
            },
        }

    def exchange_rate_payload() -> dict[str, object]:
        rate = active_rate(engine)
        state = exchange_rate_status(engine)
        age_seconds = (
            max(0, int((datetime.now(UTC) - rate.observed_at).total_seconds()))
            if rate is not None
            else None
        )
        stale_after_seconds = (
            3 * 60 * 60 if rate is not None and rate.source == "openexchangerates" else 3 * 86400
        )
        configured_provider = (
            "openexchangerates" if settings.fx_api_key is not None else "frankfurter"
        )
        return {
            "mode": load_fx_mode(engine),
            "provider": configured_provider,
            "provider_configured": settings.fx_api_key is not None,
            "poll_interval_seconds": (
                settings.fx_poll_interval_seconds
                if settings.fx_api_key is not None
                else max(settings.fx_poll_interval_seconds, 86400)
            ),
            "rate": str(rate.rate) if rate is not None else None,
            "rate_id": rate.id if rate is not None else None,
            "source": rate.source if rate is not None else None,
            "observation_date": (
                rate.source_observation_date.isoformat() if rate is not None else None
            ),
            "observed_at": rate.observed_at.isoformat() if rate is not None else None,
            "age_seconds": age_seconds,
            "rate_status": (
                "missing"
                if rate is None
                else "stale"
                if age_seconds is not None and age_seconds > stale_after_seconds
                else "current"
            ),
            "last_attempt_at": state.get("last_attempt_at"),
            "last_success_at": state.get("last_success_at"),
            "error_code": state.get("error_code"),
        }

    @app.get("/api/v1/exchange-rate", dependencies=[require_admin])
    async def exchange_rate_get() -> dict[str, object]:
        return await run_in_threadpool(exchange_rate_payload)

    @app.put(
        "/api/v1/exchange-rate/manual",
        dependencies=[require_mutating_admin],
    )
    async def exchange_rate_manual(
        exchange_rate: ManualExchangeRateRequest,
    ) -> Response:
        if contains_secret(exchange_rate.model_dump(mode="json"), settings.secret_values()):
            return sensitive_input_error()
        await run_in_threadpool(
            save_manual_rate,
            engine,
            exchange_rate.rate,
            exchange_rate.observation_date,
            datetime.now(UTC),
            actor_id="operator",
        )
        return JSONResponse(content=await run_in_threadpool(exchange_rate_payload))

    @app.post(
        "/api/v1/exchange-rate/automatic",
        dependencies=[require_mutating_admin],
    )
    async def exchange_rate_automatic() -> Response:
        await run_in_threadpool(set_fx_mode, engine, "auto", actor_id="operator")
        return await refresh_exchange_rate_response()

    @app.post(
        "/api/v1/exchange-rate/disable",
        dependencies=[require_mutating_admin],
    )
    async def exchange_rate_disable() -> dict[str, object]:
        await run_in_threadpool(set_fx_mode, engine, "disabled", actor_id="operator")
        return await run_in_threadpool(exchange_rate_payload)

    @app.post(
        "/api/v1/exchange-rate/refresh",
        dependencies=[require_mutating_admin],
    )
    async def exchange_rate_refresh() -> Response:
        if await run_in_threadpool(load_fx_mode, engine) != "auto":
            return JSONResponse(
                status_code=409,
                content={
                    "error": {
                        "code": "FX_AUTOMATION_NOT_ACTIVE",
                        "message": "Enable automatic exchange-rate updates before refreshing.",
                        "details": {},
                    }
                },
            )
        return await refresh_exchange_rate_response()

    async def refresh_exchange_rate_response() -> Response:
        try:
            rate = await run_in_threadpool(refresh_exchange_rate, engine, settings)
        except ExchangeRateProviderError as exc:
            logger.warning("fx_provider_unavailable")
            return JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content={
                    "error": {
                        "code": "FX_PROVIDER_UNAVAILABLE",
                        "message": (
                            "Exchange-rate refresh failed; the last valid rate is unchanged."
                        ),
                        "details": {"reason": exc.error_code},
                    }
                },
            )
        if rate is None:
            return JSONResponse(
                status_code=409,
                content={
                    "error": {
                        "code": "FX_AUTOMATION_NOT_ACTIVE",
                        "message": "Automatic exchange-rate updates are not active.",
                        "details": {},
                    }
                },
            )
        return JSONResponse(content=await run_in_threadpool(exchange_rate_payload))

    @app.put("/api/v1/settings", dependencies=[require_mutating_admin])
    async def settings_put(plan: PlanSettings) -> Response:
        if contains_secret(plan.model_dump(mode="json"), settings.secret_values()):
            return sensitive_input_error()
        await run_in_threadpool(save_plan, engine, plan, actor_id="operator")
        return JSONResponse(content={"plan": plan.model_dump(mode="json")})

    return app


app = create_app()
