"""Shared pytest fixtures for isolated file-backed SQLite WAL DB and fake Telegram bot."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from bot.config import Settings
from bot.core.crypto import PayloadCipher
from bot.db.engine import DatabaseManager
from bot.db.models import UserGender
from bot.services.container import ServiceContainer

ADMIN_ID = 9001
ADMIN_2_ID = 9002
USER_A_ID = 1001
USER_B_ID = 1002


@dataclass
class FakeChatMember:
    status: str
    is_member: bool = True


@dataclass
class FakeBot:
    """Minimal async mock implementing Telegram Bot methods used by services & handlers."""

    member_map: dict[tuple[str, int], FakeChatMember | Exception] = field(default_factory=dict)
    dice_value_to_return: int = 6
    sent_messages: list[dict[str, Any]] = field(default_factory=list)
    sent_photos: list[dict[str, Any]] = field(default_factory=list)
    sent_documents: list[dict[str, Any]] = field(default_factory=list)
    get_chat_member_calls: int = 0

    async def get_chat_member(self, chat_id: str | int, user_id: int) -> FakeChatMember:
        self.get_chat_member_calls += 1
        entry = self.member_map.get((str(chat_id), user_id))
        if isinstance(entry, Exception):
            raise entry
        if entry is None:
            return FakeChatMember(status="left", is_member=False)
        return entry

    async def send_message(self, chat_id: int, text: str, reply_markup: Any = None, **kwargs: Any) -> Any:
        self.sent_messages.append({"chat_id": chat_id, "text": text, "reply_markup": reply_markup})
        return SimpleNamespace(chat=SimpleNamespace(id=chat_id), text=text)

    async def send_photo(self, chat_id: int, photo: str, caption: str = "", reply_markup: Any = None, **kwargs: Any) -> Any:
        self.sent_photos.append({"chat_id": chat_id, "photo": photo, "caption": caption, "reply_markup": reply_markup})
        return SimpleNamespace(chat=SimpleNamespace(id=chat_id), caption=caption)

    async def send_document(self, chat_id: int, document: str, caption: str = "", reply_markup: Any = None, **kwargs: Any) -> Any:
        self.sent_documents.append({"chat_id": chat_id, "document": document, "caption": caption, "reply_markup": reply_markup})
        return SimpleNamespace(chat=SimpleNamespace(id=chat_id), caption=caption)

    async def send_dice(self, chat_id: int, emoji: str = "🎲", **kwargs: Any) -> Any:
        return SimpleNamespace(
            chat=SimpleNamespace(id=chat_id),
            dice=SimpleNamespace(emoji=emoji, value=self.dice_value_to_return),
        )


@pytest.fixture
def test_settings(tmp_path: Path) -> Settings:
    db_file = tmp_path / "test_bot.db"
    return Settings(
        bot_token="123456789:TEST_BOT_TOKEN_ABCDEFGHIJKLMNOPQRSTUVWXYZ12345",
        admin_ids=(ADMIN_ID, ADMIN_2_ID),
        encryption_key=PayloadCipher.generate_key(),
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        card_number="6037-9975-1111-2222",
        card_holder="تست کارت",
        bank_name="بانک تست",
        min_deposit_amount=10_000,
        max_deposit_amount=10_000_000,
        max_pending_deposits_per_user=3,
        forced_join_fail_closed=True,
        forced_join_cache_ttl_seconds=30,
        wheel_cooldown_hours=24,
        dice_cooldown_hours=24,
        dice_win_reward_toman=15_000,
        rate_limit_max_requests=5,
        rate_limit_window_seconds=60,
        sensitive_rate_limit_max=4,
        sensitive_rate_limit_window_seconds=60,
        seed_sample_products=False,
    )


@pytest.fixture
async def services(test_settings: Settings) -> ServiceContainer:
    db = DatabaseManager(test_settings.database_url)
    await db.init_db()
    container = ServiceContainer.build(test_settings, db=db)
    yield container
    await db.dispose()


@pytest.fixture
async def seeded_users(services: ServiceContainer) -> dict[str, int]:
    await services.users.upsert_user(user_id=ADMIN_ID, username="admin1", full_name="Admin One")
    await services.users.upsert_user(user_id=ADMIN_2_ID, username="admin2", full_name="Admin Two")
    await services.users.upsert_user(user_id=USER_A_ID, username="user_a", full_name="User A")
    await services.users.upsert_user(user_id=USER_B_ID, username="user_b", full_name="User B")
    await services.users.update_profile(user_id=USER_A_ID, gender=UserGender.MALE, nickname="Arash")
    await services.users.update_profile(user_id=USER_B_ID, gender=UserGender.FEMALE, nickname="Sara")
    async with services.db.write_transaction() as session:
        from bot.db.models import User as DbUser

        ua = await session.get(DbUser, USER_A_ID)
        ub = await session.get(DbUser, USER_B_ID)
        if ua:
            ua.email = "user_a@example.com"
        if ub:
            ub.email = "user_b@example.com"
    return {
        "admin": ADMIN_ID,
        "admin2": ADMIN_2_ID,
        "user_a": USER_A_ID,
        "user_b": USER_B_ID,
    }
