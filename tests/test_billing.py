import json
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, select

from aibm.billing import (
    GitHubBillingClient,
    normalize_usage_item,
    refresh_billing,
)
from aibm.config import Settings
from aibm.database import create_database_engine
from aibm.models import billing_items, billing_snapshots


class FakeBillingClient(GitHubBillingClient):
    username = "octocat"
    api_version = "2026-03-10"
    pat = "test-github-token-not-used-in-production"

    def __init__(self, status: int | None, body: bytes, error: str | None = None) -> None:
        self.status = status
        self.body = body
        self.error = error

    def fetch_usage(self) -> tuple[int | None, bytes, str | None]:
        return self.status, self.body, self.error


@pytest.fixture
def engine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Engine]:
    path = tmp_path / "billing.db"
    monkeypatch.setenv("AIBM_DATABASE_PATH", str(path))
    command.upgrade(Config("alembic.ini"), "head")
    engine = create_database_engine(Settings(database_path=path))
    yield engine
    engine.dispose()


def test_normalize_usage_item_preserves_unknown_fields() -> None:
    normalized, extra = normalize_usage_item(
        {
            "product": "copilot",
            "model": "claude",
            "grossQuantity": "12.50",
            "netAmount": "0.125",
            "tokenInput": 100,
            "futureField": {"preserve": True},
        }
    )
    assert normalized["gross_quantity"] == Decimal("12.50")
    assert normalized["net_amount"] == Decimal("0.125")
    assert normalized["token_input"] == 100
    assert extra == {"futureField": {"preserve": True}}

    with pytest.raises(ValueError, match="decimal"):
        normalize_usage_item({"grossQuantity": 1.25})


def test_successful_refresh_persists_snapshot_and_items(engine: Engine) -> None:
    body = json.dumps(
        {
            "usageItems": [
                {
                    "product": "copilot",
                    "sku": "premium",
                    "model": "gpt-test",
                    "unitType": "AI_CREDIT",
                    "grossQuantity": "100.25",
                    "discountQuantity": "10",
                    "netQuantity": "90.25",
                    "netAmount": "0.9025",
                    "tokenInput": 500,
                    "tokenOutput": 200,
                    "futureField": "unknown",
                }
            ]
        }
    ).encode()
    result = refresh_billing(engine, FakeBillingClient(200, body))

    assert result.status == "current"
    assert result.http_status == 200
    assert result.error_code is None
    assert result.item_count == 1
    with engine.connect() as connection:
        snapshot = (
            connection.execute(
                select(billing_snapshots).where(billing_snapshots.c.id == result.snapshot_id)
            )
            .mappings()
            .one()
        )
        item = connection.execute(select(billing_items)).mappings().one()
    assert snapshot["status"] == "current"
    assert snapshot["raw_response_json"] is not None
    assert snapshot["response_sha256"]
    assert item["gross_quantity"] == Decimal("100.25")
    assert item["net_quantity"] == Decimal("90.25")
    assert item["token_input"] == 500
    assert json.loads(item["extra_json"]) == {"futureField": "unknown"}


def test_refresh_parses_json_decimal_numbers_without_binary_float(engine: Engine) -> None:
    body = (
        b'{"usageItems":[{"grossQuantity":0.1,"grossAmount":0.03,'
        b'"netQuantity":0.1,"netAmount":0.03,"futureRatio":0.125}]}'
    )

    result = refresh_billing(engine, FakeBillingClient(200, body))

    assert result.status == "current"
    with engine.connect() as connection:
        snapshot = (
            connection.execute(
                select(billing_snapshots).where(billing_snapshots.c.id == result.snapshot_id)
            )
            .mappings()
            .one()
        )
        item = connection.execute(select(billing_items)).mappings().one()
    assert snapshot["raw_response_json"] == body.decode()
    assert item["gross_quantity"] == Decimal("0.1")
    assert item["net_amount"] == Decimal("0.03")
    assert json.loads(item["extra_json"], parse_float=Decimal) == {"futureRatio": Decimal("0.125")}


@pytest.mark.parametrize(
    ("http_status", "error_code"),
    [
        (401, "UNAUTHORIZED"),
        (403, "FORBIDDEN"),
        (404, "NOT_FOUND"),
        (429, "RATE_LIMITED"),
        (500, "GITHUB_5XX"),
    ],
)
def test_http_errors_are_distinct_and_preserve_snapshots(
    engine: Engine, http_status: int, error_code: str
) -> None:
    result = refresh_billing(
        engine,
        FakeBillingClient(http_status, b'{"message":"safe diagnostic"}'),
    )
    assert result.status == "error"
    assert result.error_code == error_code
    with engine.connect() as connection:
        snapshot = (
            connection.execute(
                select(billing_snapshots).where(billing_snapshots.c.id == result.snapshot_id)
            )
            .mappings()
            .one()
        )
    assert snapshot["http_status"] == http_status
    assert snapshot["raw_response_json"] is None
    assert snapshot["error_code"] == error_code


def test_last_successful_snapshot_survives_transport_failure(engine: Engine) -> None:
    body = json.dumps({"usageItems": [{"model": "gpt-test", "netQuantity": "3"}]}).encode()
    success = refresh_billing(engine, FakeBillingClient(200, body))
    failure = refresh_billing(
        engine,
        FakeBillingClient(None, b"", "NETWORK_ERROR"),
    )
    assert success.status == "current"
    assert failure.status == "error"

    with engine.connect() as connection:
        snapshots = (
            connection.execute(select(billing_snapshots).order_by(billing_snapshots.c.fetched_at))
            .mappings()
            .all()
        )
    assert len(snapshots) == 2
    assert snapshots[0]["status"] == "current"
    assert snapshots[1]["status"] == "error"
    assert snapshots[1]["error_code"] == "NETWORK_ERROR"
    assert snapshots[0]["raw_response_json"] is not None
    assert snapshots[1]["raw_response_json"] is None


def test_billing_response_with_configured_secret_is_not_persisted(engine: Engine) -> None:
    secret = 'private-token-with-"quotes"-and-escapes'
    body = json.dumps({"usageItems": [], "unexpected": {"value": secret}}).encode()
    result = refresh_billing(engine, FakeBillingClient(200, body), secrets=(secret,))
    assert result.status == "error"
    assert result.error_code == "SENSITIVE_RESPONSE"
    with engine.connect() as connection:
        snapshot = connection.execute(select(billing_snapshots)).mappings().one()
    assert snapshot["raw_response_json"] is None
    assert secret not in str(snapshot)
