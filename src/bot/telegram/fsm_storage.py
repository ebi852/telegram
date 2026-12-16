"""Persistent FSM storage backed by SQLAlchemy (SQLite/PostgreSQL) with optional Redis support."""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from typing import Any

from aiogram.fsm.state import State
from aiogram.fsm.storage.base import BaseStorage, StateType, StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

from bot.config import Settings
from bot.db.engine import DatabaseManager
from bot.db.models import FSMStateRecord, utcnow

logger = logging.getLogger(__name__)


class DatabaseFSMStorage(BaseStorage):
    """ACID-backed persistent FSM storage so mid-deposit/checkout flows survive bot restarts."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db

    @staticmethod
    def _serialize_key(key: StorageKey) -> str:
        return (
            f"{key.bot_id}:{key.chat_id}:{key.user_id}:"
            f"{key.thread_id or 0}:{key.business_connection_id or ''}:{key.destiny}"
        )

    @staticmethod
    def _normalize_state(state: StateType) -> str | None:
        if state is None:
            return None
        if isinstance(state, State):
            return state.state
        return str(state)

    @staticmethod
    def _parse_data(raw: str | None) -> dict[str, Any]:
        if not raw:
            return {}
        try:
            loaded = json.loads(raw)
        except json.JSONDecodeError:
            return {}
        return loaded if isinstance(loaded, dict) else {}

    async def set_state(self, key: StorageKey, state: StateType = None) -> None:
        skey = self._serialize_key(key)
        state_str = self._normalize_state(state)
        async with self.db.write_transaction() as session:
            record = await session.get(FSMStateRecord, skey)
            if record is None:
                if state_str is None:
                    return
                session.add(
                    FSMStateRecord(
                        storage_key=skey,
                        state=state_str,
                        data_json="{}",
                        updated_at=utcnow(),
                    )
                )
            else:
                if state_str is None and record.data_json == "{}":
                    await session.delete(record)
                else:
                    record.state = state_str
                    record.updated_at = utcnow()

    async def get_state(self, key: StorageKey) -> str | None:
        skey = self._serialize_key(key)
        async with self.db.session() as session:
            record = await session.get(FSMStateRecord, skey)
            return record.state if record is not None else None

    async def set_data(self, key: StorageKey, data: Mapping[str, Any]) -> None:
        skey = self._serialize_key(key)
        payload = json.dumps(dict(data), ensure_ascii=False)
        async with self.db.write_transaction() as session:
            record = await session.get(FSMStateRecord, skey)
            if record is None:
                if payload == "{}":
                    return
                session.add(
                    FSMStateRecord(
                        storage_key=skey,
                        state=None,
                        data_json=payload,
                        updated_at=utcnow(),
                    )
                )
            else:
                if payload == "{}" and record.state is None:
                    await session.delete(record)
                else:
                    record.data_json = payload
                    record.updated_at = utcnow()

    async def get_data(self, key: StorageKey) -> dict[str, Any]:
        skey = self._serialize_key(key)
        async with self.db.session() as session:
            record = await session.get(FSMStateRecord, skey)
            if record is None:
                return {}
            return self._parse_data(record.data_json)

    async def update_data(self, key: StorageKey, data: Mapping[str, Any]) -> dict[str, Any]:
        """Atomically merge new keys into persisted FSM data in a single write transaction."""
        skey = self._serialize_key(key)
        async with self.db.write_transaction() as session:
            record = await session.get(FSMStateRecord, skey)
            merged = self._parse_data(record.data_json if record else None)
            merged.update(data)
            payload = json.dumps(merged, ensure_ascii=False)
            if record is None:
                if payload != "{}":
                    session.add(
                        FSMStateRecord(
                            storage_key=skey,
                            state=None,
                            data_json=payload,
                            updated_at=utcnow(),
                        )
                    )
            else:
                if payload == "{}" and record.state is None:
                    await session.delete(record)
                else:
                    record.data_json = payload
                    record.updated_at = utcnow()
            return merged.copy()

    async def close(self) -> None:
        # Database lifecycle is managed by DatabaseManager.dispose()
        return None


def build_fsm_storage(settings: Settings, db: DatabaseManager) -> BaseStorage:
    """Select persistent DB storage (default), Redis (for high-scale clusters), or MemoryStorage."""
    backend = settings.fsm_storage.strip().lower()
    if settings.redis_url or backend == "redis":
        try:
            from aiogram.fsm.storage.redis import RedisStorage
        except ImportError as exc:
            raise RuntimeError(
                "FSM_STORAGE=redis requires the `redis` package (`pip install redis`)."
            ) from exc
        logger.info("Using RedisStorage for persistent distributed FSM states.")
        return RedisStorage.from_url(settings.redis_url)
    if backend == "memory":
        logger.info("Using in-memory FSM storage (FSM_STORAGE=memory).")
        return MemoryStorage()
    logger.info("Using DatabaseFSMStorage (persistent SQLite/PostgreSQL FSM storage).")
    return DatabaseFSMStorage(db)
