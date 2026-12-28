import json
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from urllib import error, parse, request
from uuid import uuid4

from sqlalchemy import Engine, select, update
from sqlalchemy.dialects.sqlite import insert

from aibm.accounting import multiply_exact, require_decimal
from aibm.audit import record_operator_action
from aibm.config import Settings
from aibm.models import exchange_rates
from aibm.models import settings as settings_table

FX_MODE_KEY = "fx_mode"
FX_REFRESH_STATUS_KEY = "fx_refresh_status"
OPEN_EXCHANGE_RATES_URL = "https://openexchangerates.org/api/latest.json"
FRANKFURTER_URL = "https://api.frankfurter.dev/v2/rate/USD/INR"
MAX_RESPONSE_BYTES = 64 * 1024


@dataclass(frozen=True)
class ExchangeRate:
    id: str
    rate: Decimal
    source_observation_date: date
    observed_at: datetime
    source: str


@dataclass(frozen=True)
class Conversion:
    usd: Decimal
    inr: Decimal
    exchange_rate_id: str


class ExchangeRateProviderError(RuntimeError):
    def __init__(self, error_code: str) -> None:
        self.error_code = error_code
        super().__init__(error_code)


def _validate_rate(rate: Decimal) -> None:
    require_decimal(rate)
    if rate <= 0:
        raise ValueError("Exchange rate must be positive")


def _write_setting(connection: Any, key: str, value: str, now: datetime) -> None:
    statement = insert(settings_table).values(key=key, value_json=value, updated_at=now)
    connection.execute(
        statement.on_conflict_do_update(
            index_elements=[settings_table.c.key],
            set_={"value_json": statement.excluded.value_json, "updated_at": now},
        )
    )


def _record_rate_change(
    connection: Any,
    *,
    rate_id: str,
    rate: Decimal,
    observation_date: date,
    observed_at: datetime,
    created_at: datetime,
    source: str,
) -> None:
    connection.execute(
        update(exchange_rates)
        .where(
            exchange_rates.c.base_currency == "USD",
            exchange_rates.c.quote_currency == "INR",
            exchange_rates.c.is_active.is_(True),
        )
        .values(is_active=False)
    )
    connection.execute(
        exchange_rates.insert().values(
            id=rate_id,
            base_currency="USD",
            quote_currency="INR",
            rate=rate,
            source=source,
            source_observation_date=observation_date,
            observed_at=observed_at,
            created_at=created_at,
            is_active=True,
        )
    )


def save_manual_rate(
    engine: Engine,
    rate: Decimal,
    observation_date: date,
    observed_at: datetime,
    *,
    actor_id: str,
) -> ExchangeRate:
    _validate_rate(rate)
    if observed_at.tzinfo is None or observed_at.utcoffset() is None:
        raise ValueError("A timezone-aware observation time is required")
    if not actor_id.strip():
        raise ValueError("An operator identity is required")
    observed_at = observed_at.astimezone(UTC)
    rate_id = str(uuid4())
    now = datetime.now(UTC)
    with engine.begin() as connection:
        _record_rate_change(
            connection,
            rate_id=rate_id,
            rate=rate,
            observation_date=observation_date,
            observed_at=observed_at,
            created_at=now,
            source="manual",
        )
        _write_setting(connection, FX_MODE_KEY, json.dumps("manual"), now)
        record_operator_action(
            connection,
            actor_id=actor_id,
            action="exchange_rate_updated",
            resource_type="exchange_rate",
            resource_id=rate_id,
            timestamp=now,
        )
    return ExchangeRate(rate_id, rate, observation_date, observed_at, "manual")


def load_fx_mode(engine: Engine) -> str:
    with engine.connect() as connection:
        value = connection.execute(
            select(settings_table.c.value_json).where(settings_table.c.key == FX_MODE_KEY)
        ).scalar_one_or_none()
    mode = json.loads(value) if value is not None else "auto"
    if mode not in {"auto", "manual", "disabled"}:
        raise ValueError("Stored exchange-rate mode is invalid")
    return mode


def set_fx_mode(engine: Engine, mode: str, *, actor_id: str) -> None:
    if mode not in {"auto", "manual", "disabled"}:
        raise ValueError("Exchange-rate mode must be auto, manual, or disabled")
    if not actor_id.strip():
        raise ValueError("An operator identity is required")
    now = datetime.now(UTC)
    with engine.begin() as connection:
        _write_setting(connection, FX_MODE_KEY, json.dumps(mode), now)
        record_operator_action(
            connection,
            actor_id=actor_id,
            action="exchange_rate_mode_updated",
            resource_type="settings",
            resource_id=FX_MODE_KEY,
            timestamp=now,
        )


def exchange_rate_status(engine: Engine) -> dict[str, Any]:
    with engine.connect() as connection:
        value = connection.execute(
            select(settings_table.c.value_json).where(settings_table.c.key == FX_REFRESH_STATUS_KEY)
        ).scalar_one_or_none()
    status = json.loads(value) if value is not None else {}
    return status if isinstance(status, dict) else {}


def active_rate(engine: Engine) -> ExchangeRate | None:
    with engine.connect() as connection:
        row = connection.execute(
            select(
                exchange_rates.c.id,
                exchange_rates.c.rate,
                exchange_rates.c.source_observation_date,
                exchange_rates.c.observed_at,
                exchange_rates.c.source,
            ).where(
                exchange_rates.c.base_currency == "USD",
                exchange_rates.c.quote_currency == "INR",
                exchange_rates.c.is_active.is_(True),
            )
        ).one_or_none()
    return ExchangeRate(*row) if row is not None else None


def convert_usd_to_inr(engine: Engine, usd: Decimal, *, exchange_rate_id: str) -> Conversion:
    require_decimal(usd)
    with engine.connect() as connection:
        rate = connection.execute(
            select(exchange_rates.c.rate).where(exchange_rates.c.id == exchange_rate_id)
        ).scalar_one()
    return Conversion(usd, multiply_exact(usd, rate), exchange_rate_id)


def _parse_rate(value: Any) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, Decimal | int):
        raise ExchangeRateProviderError("invalid_response")
    rate = Decimal(value)
    if not rate.is_finite() or rate <= 0:
        raise ExchangeRateProviderError("invalid_response")
    return rate


def _parse_json_response(url: str) -> Any:
    req = request.Request(url, headers={"Accept": "application/json"})
    try:
        with request.urlopen(req, timeout=10) as response:
            data = response.read(MAX_RESPONSE_BYTES + 1)
    except error.HTTPError as exc:
        raise ExchangeRateProviderError(f"http_{exc.code}") from None
    except (error.URLError, TimeoutError, OSError):
        raise ExchangeRateProviderError("provider_unavailable") from None
    if len(data) > MAX_RESPONSE_BYTES:
        raise ExchangeRateProviderError("response_too_large")
    try:
        return json.loads(data, parse_float=Decimal, parse_constant=lambda _value: None)
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise ExchangeRateProviderError("invalid_response") from None


def _fetch_open_exchange_rates(app_id: str) -> tuple[Decimal, date, datetime, str]:
    query = parse.urlencode({"app_id": app_id, "symbols": "INR", "prettyprint": "false"})
    payload = _parse_json_response(f"{OPEN_EXCHANGE_RATES_URL}?{query}")
    if not isinstance(payload, dict) or payload.get("base") != "USD":
        raise ExchangeRateProviderError("invalid_response")
    timestamp = payload.get("timestamp")
    rates = payload.get("rates")
    if type(timestamp) is not int or timestamp <= 0 or not isinstance(rates, dict):
        raise ExchangeRateProviderError("invalid_response")
    try:
        observed_at = datetime.fromtimestamp(timestamp, UTC)
    except (OverflowError, OSError, ValueError):
        raise ExchangeRateProviderError("invalid_response") from None
    if observed_at > datetime.now(UTC):
        raise ExchangeRateProviderError("invalid_response")
    return (
        _parse_rate(rates.get("INR")),
        observed_at.date(),
        observed_at,
        "openexchangerates",
    )


def _fetch_frankfurter() -> tuple[Decimal, date, datetime, str]:
    payload = _parse_json_response(FRANKFURTER_URL)
    if (
        not isinstance(payload, dict)
        or payload.get("base") != "USD"
        or payload.get("quote") != "INR"
        or not isinstance(payload.get("date"), str)
    ):
        raise ExchangeRateProviderError("invalid_response")
    try:
        observation_date = date.fromisoformat(payload["date"])
    except ValueError:
        raise ExchangeRateProviderError("invalid_response") from None
    observed_at = datetime.combine(observation_date, datetime.min.time(), UTC)
    return (
        _parse_rate(payload.get("rate")),
        observation_date,
        observed_at,
        "frankfurter",
    )


def _store_refresh_status(
    engine: Engine,
    *,
    attempted_at: datetime,
    provider: str,
    error_code: str | None,
    last_success_at: datetime | None,
) -> None:
    value = json.dumps(
        {
            "provider": provider,
            "last_attempt_at": attempted_at.isoformat(),
            "last_success_at": (
                last_success_at.isoformat() if last_success_at is not None else None
            ),
            "error_code": error_code,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    with engine.begin() as connection:
        _write_setting(connection, FX_REFRESH_STATUS_KEY, value, attempted_at)


def _save_provider_rate(
    engine: Engine,
    *,
    rate: Decimal,
    observation_date: date,
    observed_at: datetime,
    source: str,
    attempted_at: datetime,
) -> ExchangeRate:
    _validate_rate(rate)
    rate_id = str(uuid4())
    with engine.begin() as connection:
        current = connection.execute(
            select(
                exchange_rates.c.id,
                exchange_rates.c.rate,
                exchange_rates.c.source_observation_date,
                exchange_rates.c.observed_at,
                exchange_rates.c.source,
            ).where(
                exchange_rates.c.base_currency == "USD",
                exchange_rates.c.quote_currency == "INR",
                exchange_rates.c.is_active.is_(True),
            )
        ).one_or_none()
        if (
            current is not None
            and current.source == source
            and current.rate == rate
            and current.observed_at == observed_at
        ):
            saved = ExchangeRate(*current)
        else:
            _record_rate_change(
                connection,
                rate_id=rate_id,
                rate=rate,
                observation_date=observation_date,
                observed_at=observed_at,
                created_at=attempted_at,
                source=source,
            )
            saved = ExchangeRate(rate_id, rate, observation_date, observed_at, source)
        _write_setting(
            connection,
            FX_REFRESH_STATUS_KEY,
            json.dumps(
                {
                    "provider": source,
                    "last_attempt_at": attempted_at.isoformat(),
                    "last_success_at": attempted_at.isoformat(),
                    "error_code": None,
                },
                sort_keys=True,
                separators=(",", ":"),
            ),
            attempted_at,
        )
    return saved


def refresh_exchange_rate(engine: Engine, settings: Settings) -> ExchangeRate | None:
    mode = load_fx_mode(engine)
    if mode != "auto":
        return None
    attempted_at = datetime.now(UTC)
    app_id = settings.fx_api_key.get_secret_value() if settings.fx_api_key is not None else ""
    provider = "openexchangerates" if app_id else "frankfurter"
    try:
        fetched = _fetch_open_exchange_rates(app_id) if app_id else _fetch_frankfurter()
    except ExchangeRateProviderError as exc:
        status = exchange_rate_status(engine)
        last_success_at = status.get("last_success_at")
        try:
            parsed_success = (
                datetime.fromisoformat(last_success_at)
                if isinstance(last_success_at, str)
                else None
            )
        except ValueError:
            parsed_success = None
        _store_refresh_status(
            engine,
            attempted_at=attempted_at,
            provider=provider,
            error_code=exc.error_code,
            last_success_at=parsed_success,
        )
        raise
    rate, observation_date, observed_at, source = fetched
    return _save_provider_rate(
        engine,
        rate=rate,
        observation_date=observation_date,
        observed_at=observed_at,
        source=source,
        attempted_at=attempted_at,
    )
