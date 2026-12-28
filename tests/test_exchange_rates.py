import json
import sqlite3
from collections.abc import Iterator
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib import error

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import Engine

from aibm.config import Settings
from aibm.database import create_database_engine
from aibm.exchange_rates import (
    ExchangeRateProviderError,
    active_rate,
    exchange_rate_status,
    load_fx_mode,
    refresh_exchange_rate,
    save_manual_rate,
)
from aibm.main import create_app

ADMIN = "a" * 40


class FakeResponse:
    def __init__(self, value: dict[str, Any]) -> None:
        self.payload = json.dumps(value).encode("utf-8")

    def __enter__(self) -> "FakeResponse":
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def read(self, _limit: int) -> bytes:
        return self.payload


@pytest.fixture
def engine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Engine]:
    path = tmp_path / "exchange-rates.db"
    monkeypatch.setenv("AIBM_DATABASE_PATH", str(path))
    command.upgrade(Config("alembic.ini"), "head")
    engine = create_database_engine(Settings(database_path=path))
    yield engine
    engine.dispose()


def test_open_exchange_rates_fetch_stores_decimal_snapshot_without_key(
    engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    timestamp = int(datetime.now(UTC).timestamp()) - 60
    seen_urls: list[str] = []

    def fake_urlopen(req: Any, *, timeout: float) -> FakeResponse:
        seen_urls.append(req.full_url)
        assert timeout == 10
        return FakeResponse({"base": "USD", "timestamp": timestamp, "rates": {"INR": 83.123456}})

    monkeypatch.setattr("aibm.exchange_rates.request.urlopen", fake_urlopen)
    settings = Settings(
        database_path=Path(str(engine.url.database)),
        fx_api_key=SecretStr("app-id-secret"),
    )

    rate = refresh_exchange_rate(engine, settings)

    assert rate is not None
    assert rate.rate == Decimal("83.123456")
    assert rate.source == "openexchangerates"
    assert rate.observed_at == datetime.fromtimestamp(timestamp, UTC)
    assert "app_id=app-id-secret" in seen_urls[0]
    assert load_fx_mode(engine) == "auto"
    assert exchange_rate_status(engine)["error_code"] is None
    with sqlite3.connect(str(engine.url.database)) as connection:
        dump = "\n".join(connection.iterdump())
    assert "app-id-secret" not in dump


def test_provider_failure_preserves_last_rate_and_reports_safe_status(
    engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    timestamp = int(datetime.now(UTC).timestamp()) - 60
    settings = Settings(
        database_path=Path(str(engine.url.database)),
        fx_api_key=SecretStr("private-app-id"),
    )
    monkeypatch.setattr(
        "aibm.exchange_rates.request.urlopen",
        lambda *_args, **_kwargs: FakeResponse(
            {"base": "USD", "timestamp": timestamp, "rates": {"INR": 83.25}}
        ),
    )
    initial = refresh_exchange_rate(engine, settings)
    assert initial is not None

    def fail_urlopen(_req: Any, *, timeout: float) -> None:
        assert timeout == 10
        raise error.URLError("failure details must not escape")

    monkeypatch.setattr("aibm.exchange_rates.request.urlopen", fail_urlopen)

    with pytest.raises(ExchangeRateProviderError, match="provider_unavailable"):
        refresh_exchange_rate(engine, settings)

    assert active_rate(engine) == initial
    state = exchange_rate_status(engine)
    assert state["error_code"] == "provider_unavailable"
    assert state["last_success_at"] is not None
    assert "private-app-id" not in json.dumps(state)


def test_frankfurter_fallback_and_manual_override_pause_automatic_updates(
    engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "aibm.exchange_rates.request.urlopen",
        lambda *_args, **_kwargs: FakeResponse(
            {"base": "USD", "quote": "INR", "date": "2026-12-28", "rate": 84.125}
        ),
    )
    settings = Settings(database_path=Path(str(engine.url.database)))
    rate = refresh_exchange_rate(engine, settings)
    assert rate is not None
    assert (rate.rate, rate.source, rate.source_observation_date) == (
        Decimal("84.125"),
        "frankfurter",
        date(2026, 12, 28),
    )

    manual = save_manual_rate(
        engine,
        Decimal("85"),
        date(2026, 12, 28),
        datetime(2026, 12, 28, 12, tzinfo=UTC),
        actor_id="operator",
    )
    assert refresh_exchange_rate(engine, settings) is None
    assert active_rate(engine) == manual
    assert load_fx_mode(engine) == "manual"


def test_fx_api_keeps_provider_secret_private_and_supports_manual_mode(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "fx-api.db"
    monkeypatch.setenv("AIBM_DATABASE_PATH", str(path))
    command.upgrade(Config("alembic.ini"), "head")
    settings = Settings(
        database_path=path,
        backup_admin_token=SecretStr(ADMIN),
        fx_api_key=SecretStr("provider-secret"),
    )
    with TestClient(create_app(settings)) as client:
        headers = {"Authorization": f"Bearer {ADMIN}"}
        current = client.get("/api/v1/settings", headers=headers)
        assert current.status_code == 200
        assert current.json()["fx"]["provider"] == "openexchangerates"
        assert "provider-secret" not in current.text

        manual = client.put(
            "/api/v1/exchange-rate/manual",
            headers=headers,
            json={"rate": "84.5000", "observation_date": "2026-12-28"},
        )
        assert manual.status_code == 200
        assert manual.json()["mode"] == "manual"
        assert manual.json()["rate"] == "84.5000"
        assert client.post("/api/v1/exchange-rate/refresh", headers=headers).status_code == 409

        def provider_unavailable(_engine: Engine, _settings: Settings) -> None:
            raise ExchangeRateProviderError("http_429")

        monkeypatch.setattr("aibm.main.refresh_exchange_rate", provider_unavailable)
        failed_refresh = client.post("/api/v1/exchange-rate/automatic", headers=headers)
        assert failed_refresh.status_code == 503
        assert "provider-secret" not in failed_refresh.text
        assert client.get("/api/v1/exchange-rate", headers=headers).json()["rate"] == "84.5000"

        disabled = client.post("/api/v1/exchange-rate/disable", headers=headers)
        assert disabled.status_code == 200
        assert disabled.json()["mode"] == "disabled"
