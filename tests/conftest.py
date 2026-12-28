import pytest
from sqlalchemy import Engine

from aibm.config import Settings
from aibm.exchange_rates import ExchangeRate


@pytest.fixture(autouse=True)
def avoid_background_fx_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_refresh(_engine: Engine, _settings: Settings) -> ExchangeRate | None:
        return None

    monkeypatch.setattr("aibm.main.refresh_exchange_rate", no_refresh)
