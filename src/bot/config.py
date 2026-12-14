"""Strict application configuration loaded from environment variables."""

from __future__ import annotations

import json
from typing import Annotated, Any

from cryptography.fernet import Fernet
from pydantic import BaseModel, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from bot.core.validators import (
    normalize_digits,
    validate_chat_identifier,
    validate_invite_link,
    validate_text,
)


class ForcedChannelSeed(BaseModel):
    """Schema for initial forced channels defined in .env."""

    chat_id: str
    title: str
    invite_link: str

    @field_validator("chat_id")
    @classmethod
    def _val_chat_id(cls, value: str) -> str:
        return validate_chat_identifier(value)

    @field_validator("title")
    @classmethod
    def _val_title(cls, value: str) -> str:
        return validate_text(value, min_len=1, max_len=128, allow_newlines=False, field_name="نام کانال")

    @field_validator("invite_link")
    @classmethod
    def _val_invite_link(cls, value: str) -> str:
        return validate_invite_link(value)


class Settings(BaseSettings):
    """Typed and validated bot settings."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    bot_token: SecretStr
    admin_ids: Annotated[tuple[int, ...], NoDecode] = Field(default=())
    encryption_key: SecretStr
    database_url: str = "sqlite+aiosqlite:///./data/bot.db"

    card_number: str = "6037-9975-0000-0000"
    card_holder: str = "نام صاحب کارت"
    bank_name: str = "بانک ملی"

    min_deposit_amount: int = Field(default=20_000, ge=1_000)
    max_deposit_amount: int = Field(default=50_000_000, ge=1_000)
    max_pending_deposits_per_user: int = Field(default=3, ge=1, le=20)
    max_receipt_file_size_bytes: int = Field(default=5 * 1024 * 1024, ge=65_536, le=20 * 1024 * 1024)

    forced_channels_json: str = "[]"
    forced_join_fail_closed: bool = True
    forced_join_cache_ttl_seconds: int = Field(default=45, ge=5, le=300)

    wheel_cooldown_hours: int = Field(default=24, ge=1, le=168)
    dice_cooldown_hours: int = Field(default=24, ge=1, le=168)
    dice_win_reward_toman: int = Field(default=15_000, ge=1_000, le=500_000)

    referral_commission_percent: int = Field(default=10, ge=0, le=50)
    max_cart_distinct_items: int = Field(default=10, ge=1, le=30)
    max_cart_total_quantity: int = Field(default=20, ge=1, le=50)
    max_open_tickets_per_user: int = Field(default=3, ge=1, le=10)

    rate_limit_max_requests: int = Field(default=25, ge=5, le=300)
    rate_limit_window_seconds: int = Field(default=60, ge=5, le=600)
    sensitive_rate_limit_max: int = Field(default=8, ge=2, le=100)
    sensitive_rate_limit_window_seconds: int = Field(default=60, ge=10, le=600)

    support_username: str = "@Support"
    log_level: str = "INFO"
    seed_sample_products: bool = True

    @field_validator("admin_ids", mode="before")
    @classmethod
    def _parse_admin_ids(cls, value: Any) -> tuple[int, ...]:
        if value is None or value == "":
            return ()
        if isinstance(value, int):
            ids = [value]
        elif isinstance(value, str):
            cleaned = normalize_digits(value).strip()
            if cleaned.startswith("[") and cleaned.endswith("]"):
                cleaned = cleaned[1:-1]
            parts = [p.strip().strip('"').strip("'") for p in cleaned.split(",") if p.strip()]
            ids = [int(p) for p in parts]
        elif isinstance(value, (list, tuple, set)):
            ids = [int(normalize_digits(str(v)).strip()) for v in value]
        else:
            raise ValueError("ADMIN_IDS must be a comma-separated list of positive integers")
        for uid in ids:
            if uid <= 0:
                raise ValueError("Each ADMIN_ID must be a positive Telegram user ID")
        return tuple(dict.fromkeys(ids))

    @field_validator("encryption_key")
    @classmethod
    def _validate_fernet_key(cls, value: SecretStr) -> SecretStr:
        raw = value.get_secret_value().strip()
        try:
            Fernet(raw.encode("ascii"))
        except Exception as exc:
            raise ValueError(
                "ENCRYPTION_KEY must be a valid Fernet key. Generate one with `python scripts/init_env.py`."
            ) from exc
        return value

    @field_validator("database_url")
    @classmethod
    def _validate_database_url(cls, value: str) -> str:
        cleaned = value.strip()
        allowed_prefixes = ("sqlite+aiosqlite://", "postgresql+asyncpg://")
        if not cleaned.startswith(allowed_prefixes):
            raise ValueError(
                "DATABASE_URL must use an allowed async driver: sqlite+aiosqlite:// or postgresql+asyncpg://"
            )
        return cleaned

    @field_validator("bot_token")
    @classmethod
    def _validate_bot_token(cls, value: SecretStr) -> SecretStr:
        raw = value.get_secret_value().strip()
        if not raw or "REPLACE_WITH" in raw or ":" not in raw:
            raise ValueError("BOT_TOKEN must be a valid Telegram BotFather token.")
        return value

    @model_validator(mode="after")
    def _validate_relationships(self) -> Settings:
        if self.min_deposit_amount > self.max_deposit_amount:
            raise ValueError("MIN_DEPOSIT_AMOUNT cannot exceed MAX_DEPOSIT_AMOUNT")
        if not self.admin_ids:
            raise ValueError("At least one valid numeric Telegram ID must be set in ADMIN_IDS")
        # Validate forced_channels_json eagerly
        self.parsed_forced_channels()
        return self

    def parsed_forced_channels(self) -> list[ForcedChannelSeed]:
        """Parse and validate initial forced channels from FORCED_CHANNELS_JSON."""
        raw = self.forced_channels_json.strip() or "[]"
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError(f"FORCED_CHANNELS_JSON is invalid JSON: {exc}") from exc
        if not isinstance(data, list):
            raise ValueError("FORCED_CHANNELS_JSON must be a JSON array")
        return [ForcedChannelSeed.model_validate(item) for item in data]

    def is_admin(self, user_id: int) -> bool:
        """Check whether a Telegram user ID is a configured bot administrator."""
        return user_id in self.admin_ids

    def secrets_for_redaction(self) -> tuple[str, ...]:
        """Return secrets that must never appear in logs."""
        return (
            self.bot_token.get_secret_value(),
            self.encryption_key.get_secret_value(),
            self.card_number,
        )
