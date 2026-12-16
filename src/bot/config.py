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
    admin_usernames: Annotated[tuple[str, ...], NoDecode] = Field(default=())
    encryption_key: SecretStr
    database_url: str = "sqlite+aiosqlite:///./data/bot.db"
    fsm_storage: str = "db"  # db (persistent SQLite/PostgreSQL), redis, or memory
    redis_url: str = ""

    card_number: str = "6037-9975-0000-0000"
    card_holder: str = "نام صاحب کارت"
    bank_name: str = "بانک ملی"

    min_deposit_amount: int = Field(default=20_000, ge=1_000)
    max_deposit_amount: int = Field(default=50_000_000, ge=1_000)
    max_pending_deposits_per_user: int = Field(default=3, ge=1, le=20)
    max_receipt_file_size_bytes: int = Field(default=5 * 1024 * 1024, ge=65_536, le=20 * 1024 * 1024)

    forced_channels_json: str = "[]"
    default_forced_channel_invite_link: str = "https://t.me/+2D2_nHdwDsZhYTNk"
    forced_join_fail_closed: bool = True
    forced_join_cache_ttl_seconds: int = Field(default=45, ge=5, le=300)

    wheel_cooldown_hours: int = Field(default=24, ge=1, le=168)
    dice_cooldown_hours: int = Field(default=24, ge=1, le=168)
    dice_win_reward_toman: int = Field(default=15_000, ge=1_000, le=500_000)
    minigame_require_deposit_for_cash: bool = True
    enable_free_trial: bool = False
    require_buyer_email_on_purchase: bool = True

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

    @field_validator("admin_usernames", mode="before")
    @classmethod
    def _parse_admin_usernames(cls, value: Any) -> tuple[str, ...]:
        if value is None or value == "":
            return ()
        if isinstance(value, str):
            cleaned = value.strip()
            if cleaned.startswith("[") and cleaned.endswith("]"):
                cleaned = cleaned[1:-1]
            raw_items = [p.strip().strip('"').strip("'") for p in cleaned.split(",") if p.strip()]
        elif isinstance(value, (list, tuple, set)):
            raw_items = [str(v).strip() for v in value if str(v).strip()]
        else:
            raise ValueError("ADMIN_USERNAMES must be a comma-separated list of Telegram usernames")

        normalized: list[str] = []
        for item in raw_items:
            uname = item.lstrip("@").strip().lower()
            if not uname or len(uname) < 4 or len(uname) > 32 or not all(
                ch.isascii() and (ch.isalnum() or ch == "_") for ch in uname
            ):
                raise ValueError(f"Invalid Telegram username in ADMIN_USERNAMES: {item!r}")
            normalized.append(uname)
        return tuple(dict.fromkeys(normalized))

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

    @field_validator("default_forced_channel_invite_link")
    @classmethod
    def _validate_default_forced_invite_link(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            return ""
        return validate_invite_link(cleaned)

    @field_validator("bot_token")
    @classmethod
    def _validate_bot_token(cls, value: SecretStr) -> SecretStr:
        raw = value.get_secret_value().strip()
        if not raw or "REPLACE_WITH" in raw or ":" not in raw:
            raise ValueError("BOT_TOKEN must be a valid Telegram BotFather token.")
        return value

    @field_validator("fsm_storage")
    @classmethod
    def _validate_fsm_storage(cls, value: str) -> str:
        cleaned = value.strip().lower() or "db"
        if cleaned not in {"db", "redis", "memory"}:
            raise ValueError("FSM_STORAGE must be one of: db, redis, memory")
        return cleaned

    @field_validator("redis_url")
    @classmethod
    def _validate_redis_url(cls, value: str) -> str:
        cleaned = value.strip()
        if cleaned and not cleaned.startswith(("redis://", "rediss://")):
            raise ValueError("REDIS_URL must start with redis:// or rediss://")
        return cleaned

    @model_validator(mode="after")
    def _validate_relationships(self) -> Settings:
        if self.min_deposit_amount > self.max_deposit_amount:
            raise ValueError("MIN_DEPOSIT_AMOUNT cannot exceed MAX_DEPOSIT_AMOUNT")
        if self.fsm_storage == "redis" and not self.redis_url:
            raise ValueError("REDIS_URL is required when FSM_STORAGE=redis")
        if not self.admin_ids and not self.admin_usernames:
            raise ValueError(
                "At least one superuser must be configured via ADMIN_IDS or ADMIN_USERNAMES"
            )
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

    def _runtime_pinned_admin_ids(self) -> set[int]:
        if not hasattr(self, "_pinned_admin_ids"):
            object.__setattr__(self, "_pinned_admin_ids", set())
        return self._pinned_admin_ids  # type: ignore[no-any-return]

    def register_pinned_admin_id(self, user_id: int) -> None:
        """Register a DB-pinned superuser numeric ID into runtime authorization set."""
        if user_id > 0:
            self._runtime_pinned_admin_ids().add(user_id)

    def all_admin_ids(self) -> tuple[int, ...]:
        """Return all active numeric superuser IDs (configured ADMIN_IDS + TOFU-pinned IDs)."""
        return tuple(dict.fromkeys((*self.admin_ids, *sorted(self._runtime_pinned_admin_ids()))))

    def is_admin(self, user_id: int) -> bool:
        """Check whether a Telegram user ID is an authorized superuser."""
        return user_id in self.admin_ids or user_id in self._runtime_pinned_admin_ids()

    def is_configured_admin_username(self, username: str | None) -> bool:
        """Check whether a Telegram username is listed in ADMIN_USERNAMES (for first-time TOFU pinning)."""
        if not username:
            return False
        return username.lstrip("@").strip().lower() in self.admin_usernames

    def secrets_for_redaction(self) -> tuple[str, ...]:
        """Return secrets that must never appear in logs."""
        items = [
            self.bot_token.get_secret_value(),
            self.encryption_key.get_secret_value(),
            self.card_number,
        ]
        if self.redis_url:
            items.append(self.redis_url)
        return tuple(items)
