from decimal import Decimal
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from aibm.accounting import add_exact


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="AIBM_", extra="ignore")

    database_path: Path = Path("/app/data/aibm.db")
    sqlite_busy_timeout_ms: int = Field(default=5000, ge=1, le=60000)
    github_username: str = ""
    github_pat: str = Field(default="", repr=False)
    github_api_version: str = "2026-03-10"
    github_api_base_url: str = "https://api.github.com"
    billing_poll_interval_seconds: int = Field(default=900, ge=0, le=86400)
    billing_stale_after_minutes: int = Field(default=120, ge=1, le=10080)
    fx_api_key: SecretStr | None = None
    fx_poll_interval_seconds: int = Field(default=3600, ge=3600, le=86400)
    bootstrap_authorization_enabled: bool = False
    bootstrap_hard_cap_credits: Decimal = Field(default=Decimal("100"), ge=0, allow_inf_nan=False)
    backup_directory: Path = Path("/app/backups")
    backup_admin_token: SecretStr | None = None
    api_read_token: SecretStr | None = None
    api_agent_token: SecretStr | None = None
    backup_max_bytes: int = Field(default=250 * 1024 * 1024, ge=1048576)
    api_mutation_limit_per_minute: int = Field(default=30, ge=1, le=1000)

    @field_validator("bootstrap_hard_cap_credits", mode="before")
    @classmethod
    def reject_float_bootstrap_cap(cls, value: Any) -> Any:
        if isinstance(value, float | bool):
            raise ValueError("Use a decimal string, integer, or Decimal")
        return value

    @field_validator("backup_admin_token", "api_read_token", "api_agent_token")
    @classmethod
    def validate_api_token(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and not value.get_secret_value():
            return None
        if value is not None and len(value.get_secret_value()) < 32:
            raise ValueError("API tokens must contain at least 32 characters")
        return value

    @field_validator("fx_api_key")
    @classmethod
    def empty_fx_key_is_unconfigured(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and not value.get_secret_value():
            return None
        return value

    @model_validator(mode="after")
    def validate_distinct_tokens(self) -> "Settings":
        tokens = [
            token.get_secret_value()
            for token in (
                self.backup_admin_token,
                self.api_read_token,
                self.api_agent_token,
                self.fx_api_key,
            )
            if token is not None
        ]
        if self.github_pat:
            tokens.append(self.github_pat)
        if len(tokens) != len(set(tokens)):
            raise ValueError("GitHub and API tokens must be distinct")
        return self

    def secret_values(self) -> tuple[str, ...]:
        values = (
            self.github_pat,
            *(
                token.get_secret_value() if token is not None else ""
                for token in (
                    self.backup_admin_token,
                    self.api_read_token,
                    self.api_agent_token,
                    self.fx_api_key,
                )
            ),
        )
        return tuple(value for value in values if value)


class PlanSettings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    plan_name: str = Field(default="Pro+", min_length=1)
    account_type: str = Field(default="individual", min_length=1)
    billing_cycle: Literal["calendar_month"] = "calendar_month"
    subscription_usd: Decimal = Field(default=Decimal("39.00"), ge=0, allow_inf_nan=False)
    base_credits: Decimal = Field(default=Decimal("3900"), ge=0, allow_inf_nan=False)
    flex_credits: Decimal = Field(default=Decimal("3100"), ge=0, allow_inf_nan=False)
    total_credits: Decimal = Field(default=Decimal("7000"), ge=0, allow_inf_nan=False)
    usd_per_credit: Decimal = Field(default=Decimal("0.01"), gt=0, allow_inf_nan=False)
    timezone: str = "Asia/Kolkata"

    @field_validator(
        "subscription_usd",
        "base_credits",
        "flex_credits",
        "total_credits",
        "usd_per_credit",
        mode="before",
    )
    @classmethod
    def reject_floats(cls, value: Any) -> Any:
        if isinstance(value, float | bool):
            raise ValueError("Use a decimal string, integer, or Decimal, not a float")
        return value

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError as exc:
            raise ValueError("Unknown timezone") from exc
        return value

    @model_validator(mode="after")
    def validate_allowance(self) -> "PlanSettings":
        if self.total_credits != add_exact(self.base_credits, self.flex_credits):
            raise ValueError("Total credits must equal base plus flex credits")
        return self


class BudgetPolicySettings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    enabled: bool = True
    warning_percent: Decimal = Field(default=Decimal("70"), ge=0, le=100)
    optimize_percent: Decimal = Field(default=Decimal("80"), ge=0, le=100)
    restricted_percent: Decimal = Field(default=Decimal("90"), ge=0, le=100)
    approval_percent: Decimal = Field(default=Decimal("95"), ge=0, le=100)
    hard_stop_percent: Decimal = Field(default=Decimal("100"), ge=0, le=100)
    conservative_restricted_cap_credits: Decimal = Field(
        default=Decimal("250"), ge=0, allow_inf_nan=False
    )
    max_allocation_credits: Decimal = Field(default=Decimal("1000"), ge=0, allow_inf_nan=False)
    default_allocation_minutes: int = Field(default=45, ge=1, le=1440)
    heartbeat_grace_minutes: int = Field(default=15, ge=1, le=1440)
    stale_safety_margin_percent: Decimal = Field(default=Decimal("10"), ge=0, le=100)

    @field_validator(
        "warning_percent",
        "optimize_percent",
        "restricted_percent",
        "approval_percent",
        "hard_stop_percent",
        "conservative_restricted_cap_credits",
        "max_allocation_credits",
        "stale_safety_margin_percent",
        mode="before",
    )
    @classmethod
    def reject_floats(cls, value: Any) -> Any:
        if isinstance(value, float | bool):
            raise ValueError("Use a decimal string, integer, or Decimal, not a float")
        return value

    @model_validator(mode="after")
    def validate_threshold_order(self) -> "BudgetPolicySettings":
        thresholds = (
            self.warning_percent,
            self.optimize_percent,
            self.restricted_percent,
            self.approval_percent,
            self.hard_stop_percent,
        )
        if thresholds != tuple(sorted(thresholds)):
            raise ValueError("Policy thresholds must be in ascending order")
        return self
