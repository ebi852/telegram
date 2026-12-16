"""Tests for persistent DatabaseFSMStorage across full bot/DB restarts and Redis config validation."""

from __future__ import annotations

from pathlib import Path

import pytest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from pydantic import ValidationError

from bot.config import Settings
from bot.core.crypto import PayloadCipher
from bot.db.engine import DatabaseManager
from bot.db.models import FSMStateRecord
from bot.main import build_dispatcher
from bot.services.container import ServiceContainer
from bot.telegram.fsm_storage import DatabaseFSMStorage, build_fsm_storage
from bot.telegram.states import DepositStates


@pytest.mark.asyncio
async def test_database_fsm_storage_survives_full_restart_and_cleans_up(tmp_path: Path) -> None:
    db_url = f"sqlite+aiosqlite:///{(tmp_path / 'fsm_restart.db').as_posix()}"
    key = StorageKey(bot_id=10, chat_id=5001, user_id=5001)

    # 1. Process #1: user enters deposit flow and stores state + session data
    db1 = DatabaseManager(db_url)
    await db1.init_db()
    storage1 = DatabaseFSMStorage(db1)
    fsm1 = FSMContext(storage=storage1, key=key)

    await fsm1.set_state(DepositStates.waiting_receipt)
    await fsm1.update_data(deposit_amount=350_000, coupon="OFF15")
    assert await fsm1.get_state() == DepositStates.waiting_receipt.state
    assert await fsm1.get_data() == {"deposit_amount": 350_000, "coupon": "OFF15"}

    await storage1.close()
    await db1.dispose()

    # 2. Process #2 (fresh engine after restart): state & data MUST still be intact!
    db2 = DatabaseManager(db_url)
    await db2.init_db()
    storage2 = DatabaseFSMStorage(db2)
    fsm2 = FSMContext(storage=storage2, key=key)

    assert await fsm2.get_state() == DepositStates.waiting_receipt.state
    assert await fsm2.get_data() == {"deposit_amount": 350_000, "coupon": "OFF15"}

    # Atomic update merges without losing existing keys
    merged = await fsm2.update_data(receipt_file_id="FILE_ABC")
    assert merged == {"deposit_amount": 350_000, "coupon": "OFF15", "receipt_file_id": "FILE_ABC"}

    # Clearing FSM removes row cleanly so fsm_states table never bloats
    await fsm2.clear()
    assert await fsm2.get_state() is None
    assert await fsm2.get_data() == {}
    async with db2.session() as session:
        row = await session.get(FSMStateRecord, DatabaseFSMStorage._serialize_key(key))
        assert row is None

    await storage2.close()
    await db2.dispose()


@pytest.mark.asyncio
async def test_fsm_storage_factory_config_and_secret_redaction(tmp_path: Path) -> None:
    db_url = f"sqlite+aiosqlite:///{(tmp_path / 'cfg.db').as_posix()}"
    base_kwargs = {
        "bot_token": "123456789:TEST_BOT_TOKEN_ABCDEFGHIJKLMNOPQRSTUVWXYZ12345",
        "admin_ids": (9001,),
        "encryption_key": PayloadCipher.generate_key(),
        "database_url": db_url,
    }

    # Default uses DatabaseFSMStorage in build_dispatcher
    settings_db = Settings(**base_kwargs)
    db = DatabaseManager(db_url)
    await db.init_db()
    services = ServiceContainer.build(settings_db, db=db)
    dp = build_dispatcher(services)
    assert isinstance(dp.storage, DatabaseFSMStorage)

    # Explicit memory mode returns MemoryStorage
    settings_mem = Settings(**base_kwargs, fsm_storage="memory")
    assert isinstance(build_fsm_storage(settings_mem, db), MemoryStorage)

    # Redis mode requires valid redis:// or rediss:// URL, and redacts it from logs
    with pytest.raises(ValidationError):
        Settings(**base_kwargs, fsm_storage="redis", redis_url="")
    with pytest.raises(ValidationError):
        Settings(**base_kwargs, fsm_storage="redis", redis_url="http://bad-scheme")

    settings_redis = Settings(**base_kwargs, fsm_storage="redis", redis_url="rediss://:s3cr3t@redis.internal:6379/0")
    assert "rediss://:s3cr3t@redis.internal:6379/0" in settings_redis.secrets_for_redaction()

    await db.dispose()
