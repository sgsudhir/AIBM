import hashlib
import json
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib import error, parse, request
from uuid import uuid4

from sqlalchemy import Engine, desc, select

from aibm.accounting import calendar_month
from aibm.models import billing_items, billing_snapshots
from aibm.privacy import contains_secret

logger = logging.getLogger("aibm")
MAX_RESPONSE_BYTES = 4 * 1024 * 1024


class SensitiveBillingResponse(ValueError):
    pass


@dataclass(frozen=True)
class BillingRefreshResult:
    snapshot_id: str
    status: str
    http_status: int | None
    error_code: str | None
    item_count: int


class GitHubBillingClient:
    def __init__(
        self,
        *,
        username: str,
        pat: str,
        api_version: str,
        base_url: str = "https://api.github.com",
    ) -> None:
        if not username.strip():
            raise ValueError("A GitHub username is required")
        if not pat.strip():
            raise ValueError("A GitHub PAT is required")
        if not api_version.strip():
            raise ValueError("A GitHub API version is required")
        self.username = username.strip()
        self.pat = pat
        self.api_version = api_version.strip()
        self.base_url = base_url.rstrip("/")

    def fetch_usage(self) -> tuple[int | None, bytes, str | None]:
        url = (
            f"{self.base_url}/users/{parse.quote(self.username, safe='')}"
            "/settings/billing/ai_credit/usage"
        )
        req = request.Request(
            url,
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {self.pat}",
                "X-GitHub-Api-Version": self.api_version,
                "User-Agent": "AIBM",
            },
            method="GET",
        )
        try:
            with request.urlopen(req, timeout=20) as response:
                status = int(response.status)
                body = response.read(MAX_RESPONSE_BYTES + 1)
        except error.HTTPError as exc:
            body = exc.read(MAX_RESPONSE_BYTES + 1)
            return exc.code, body, None
        except error.URLError:
            return None, b"", "NETWORK_ERROR"
        except TimeoutError:
            return None, b"", "NETWORK_TIMEOUT"
        if len(body) > MAX_RESPONSE_BYTES:
            return status, b"", "RESPONSE_TOO_LARGE"
        return status, body, None


def _decimal(value: Any) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, bool | float):
        raise ValueError("Billing decimal values must use decimal strings or integers")
    try:
        result = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError("Invalid billing decimal value") from exc
    if not result.is_finite():
        raise ValueError("Billing decimal values must be finite")
    return result


def _integer(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError("Billing token counts must be integers")
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.isdigit():
        return int(value)
    raise ValueError("Billing token counts must be integers")


def _first(item: dict[str, Any], *names: str) -> Any:
    for name in names:
        if name in item:
            return item[name]
    return None


def _encode_json(value: Any) -> str:
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, int | Decimal):
        return str(value)
    if isinstance(value, list):
        return "[" + ",".join(_encode_json(item) for item in value) + "]"
    if isinstance(value, dict):
        return (
            "{"
            + ",".join(
                f"{json.dumps(key, ensure_ascii=False)}:{_encode_json(item)}"
                for key, item in value.items()
            )
            + "}"
        )
    raise ValueError("Unsupported JSON value in billing response")


def normalize_usage_item(item: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    known_keys = {
        "product",
        "sku",
        "model",
        "unitType",
        "unit_type",
        "pricePerUnit",
        "price_per_unit",
        "grossQuantity",
        "gross_quantity",
        "grossAmount",
        "gross_amount",
        "discountQuantity",
        "discount_quantity",
        "discountAmount",
        "discount_amount",
        "netQuantity",
        "net_quantity",
        "netAmount",
        "net_amount",
        "tokenInput",
        "token_input",
        "tokenOutput",
        "token_output",
        "tokenImageInput",
        "token_image_input",
        "tokenImageOutput",
        "token_image_output",
        "tokenCacheRead",
        "token_cache_read",
        "tokenCacheWrite",
        "token_cache_write",
    }
    normalized = {
        "product": _first(item, "product"),
        "sku": _first(item, "sku"),
        "model": _first(item, "model"),
        "unit_type": _first(item, "unitType", "unit_type"),
        "price_per_unit": _decimal(_first(item, "pricePerUnit", "price_per_unit")),
        "gross_quantity": _decimal(_first(item, "grossQuantity", "gross_quantity")),
        "gross_amount": _decimal(_first(item, "grossAmount", "gross_amount")),
        "discount_quantity": _decimal(_first(item, "discountQuantity", "discount_quantity")),
        "discount_amount": _decimal(_first(item, "discountAmount", "discount_amount")),
        "net_quantity": _decimal(_first(item, "netQuantity", "net_quantity")),
        "net_amount": _decimal(_first(item, "netAmount", "net_amount")),
        "token_input": _integer(_first(item, "tokenInput", "token_input")),
        "token_output": _integer(_first(item, "tokenOutput", "token_output")),
        "token_image_input": _integer(_first(item, "tokenImageInput", "token_image_input")),
        "token_image_output": _integer(_first(item, "tokenImageOutput", "token_image_output")),
        "token_cache_read": _integer(_first(item, "tokenCacheRead", "token_cache_read")),
        "token_cache_write": _integer(_first(item, "tokenCacheWrite", "token_cache_write")),
    }
    extra = {key: value for key, value in item.items() if key not in known_keys}
    return normalized, extra


def http_error_code(http_status: int | None) -> str:
    if http_status == 401:
        return "UNAUTHORIZED"
    if http_status == 403:
        return "FORBIDDEN"
    if http_status == 404:
        return "NOT_FOUND"
    if http_status == 429:
        return "RATE_LIMITED"
    if http_status is not None and 500 <= http_status <= 599:
        return "GITHUB_5XX"
    return "GITHUB_ERROR"


def refresh_billing(
    engine: Engine,
    client: GitHubBillingClient,
    *,
    at: datetime | None = None,
    secrets: tuple[str, ...] = (),
) -> BillingRefreshResult:
    fetched_at = at or datetime.now(UTC)
    period = calendar_month(fetched_at)
    http_status, body, transport_error = client.fetch_usage()
    snapshot_id = str(uuid4())

    if transport_error is not None:
        error_code = transport_error
        raw_json = None
        usage_items: list[dict[str, Any]] = []
        response_hash = None
        snapshot_status = "error"
        http_status_for_store = http_status
    elif http_status is not None and not 200 <= http_status < 300:
        error_code = http_error_code(http_status)
        raw_json = None
        usage_items = []
        response_hash = hashlib.sha256(body).hexdigest() if body else None
        snapshot_status = "error"
        http_status_for_store = http_status
    else:
        if len(body) > MAX_RESPONSE_BYTES:
            error_code = "RESPONSE_TOO_LARGE"
            raw_json = None
            usage_items = []
            response_hash = None
            snapshot_status = "error"
            http_status_for_store = http_status
        else:
            try:
                decoded = json.loads(body, parse_float=Decimal)
                if not isinstance(decoded, dict):
                    raise ValueError("Billing response must be a JSON object")
                if contains_secret(
                    decoded, tuple(value for value in (client.pat, *secrets) if value)
                ):
                    raise SensitiveBillingResponse("Billing response contains a configured secret")
                usage_items_raw = decoded.get("usageItems", [])
                if not isinstance(usage_items_raw, list):
                    raise ValueError("usageItems must be an array")
                usage_items = []
                for item in usage_items_raw:
                    if not isinstance(item, dict):
                        raise ValueError("usageItems entries must be objects")
                    usage_items.append(item)
                normalized_items = [normalize_usage_item(item) for item in usage_items]
                encoded_response = body.decode("utf-8")
            except (json.JSONDecodeError, UnicodeDecodeError, ValueError, RecursionError) as exc:
                logger.warning("billing_invalid_response")
                error_code = (
                    "SENSITIVE_RESPONSE"
                    if isinstance(exc, SensitiveBillingResponse)
                    else "INVALID_RESPONSE"
                )
                raw_json = None
                usage_items = []
                normalized_items = []
                response_hash = hashlib.sha256(body).hexdigest()
                snapshot_status = "error"
                http_status_for_store = http_status
            else:
                error_code = None
                raw_json = encoded_response
                response_hash = hashlib.sha256(body).hexdigest()
                snapshot_status = "current"
                http_status_for_store = http_status

    with engine.begin() as connection:
        connection.execute(
            billing_snapshots.insert().values(
                id=snapshot_id,
                account_login=client.username,
                period_year=period.start.year,
                period_month=period.start.month,
                fetched_at=fetched_at,
                http_status=http_status_for_store,
                api_version=client.api_version,
                response_sha256=response_hash,
                raw_response_json=raw_json,
                status=snapshot_status,
                error_code=error_code,
                error_message_safe=None if snapshot_status == "current" else error_code,
                exchange_rate_id=None,
            )
        )
        if snapshot_status == "current":
            for item, (normalized, extra) in zip(usage_items, normalized_items, strict=True):
                del item
                connection.execute(
                    billing_items.insert().values(
                        id=str(uuid4()),
                        snapshot_id=snapshot_id,
                        **normalized,
                        extra_json=_encode_json(extra),
                    )
                )

    return BillingRefreshResult(
        snapshot_id=snapshot_id,
        status=snapshot_status,
        http_status=http_status_for_store,
        error_code=error_code,
        item_count=len(normalized_items) if snapshot_status == "current" else 0,
    )


def latest_snapshot(
    engine: Engine, *, year: int, month: int, success_only: bool = False
) -> dict[str, Any] | None:
    with engine.connect() as connection:
        statement = select(billing_snapshots).where(
            billing_snapshots.c.period_year == year,
            billing_snapshots.c.period_month == month,
        )
        if success_only:
            statement = statement.where(billing_snapshots.c.status == "current")
        snapshot = (
            connection.execute(statement.order_by(desc(billing_snapshots.c.fetched_at)).limit(1))
            .mappings()
            .first()
        )
        if snapshot is None:
            return None
        items = (
            connection.execute(
                select(billing_items).where(billing_items.c.snapshot_id == snapshot["id"])
            )
            .mappings()
            .all()
        )
    return {
        "snapshot": dict(snapshot),
        "items": [dict(item) for item in items],
    }


def billing_history(engine: Engine, *, limit: int = 24) -> list[dict[str, Any]]:
    limit = min(max(limit, 1), 24)
    with engine.connect() as connection:
        rows = (
            connection.execute(
                select(billing_snapshots)
                .order_by(
                    desc(billing_snapshots.c.period_year),
                    desc(billing_snapshots.c.period_month),
                    desc(billing_snapshots.c.fetched_at),
                )
                .limit(limit)
            )
            .mappings()
            .all()
        )
    return [dict(row) for row in rows]
