"""Async database manager with SQLite WAL, foreign keys, and serialized BEGIN IMMEDIATE writes."""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from sqlalchemy import event, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from bot.db.models import Base


class DatabaseManager:
    """Manages async SQLAlchemy engine, read sessions, and race-free write transactions."""

    def __init__(self, database_url: str, *, echo: bool = False) -> None:
        self.database_url = database_url
        url = make_url(database_url)
        self.is_sqlite = url.get_backend_name() == "sqlite"

        self._sqlite_db_path: Path | None = None
        if self.is_sqlite and url.database and url.database != ":memory:":
            db_path = Path(url.database)
            db_path.parent.mkdir(parents=True, exist_ok=True)
            self._sqlite_db_path = db_path
            if os.name == "posix":
                try:
                    os.chmod(db_path.parent, 0o700)
                except OSError:
                    pass

        connect_args: dict[str, Any] = {}
        if self.is_sqlite:
            connect_args["timeout"] = 15

        self.engine: AsyncEngine = create_async_engine(
            database_url,
            echo=echo,
            future=True,
            pool_pre_ping=True,
            connect_args=connect_args,
        )

        if self.is_sqlite:
            self._configure_sqlite_events()

        self._read_session_factory = async_sessionmaker(
            bind=self.engine,
            class_=AsyncSession,
            expire_on_commit=False,
        )
        write_bind = (
            self.engine.execution_options(sqlite_immediate=True)
            if self.is_sqlite
            else self.engine
        )
        self._write_session_factory = async_sessionmaker(
            bind=write_bind,
            class_=AsyncSession,
            expire_on_commit=False,
        )
        # In-process lock complements SQLite BEGIN IMMEDIATE so high-concurrency coroutines
        # serialize cleanly without hitting SQLITE_BUSY retry storms.
        self._sqlite_write_lock = asyncio.Lock()

    def _configure_sqlite_events(self) -> None:
        @event.listens_for(self.engine.sync_engine, "connect")
        def _on_connect(dbapi_connection: Any, _connection_record: Any) -> None:
            dbapi_connection.isolation_level = None
            cursor = dbapi_connection.cursor()
            try:
                cursor.execute("PRAGMA journal_mode=WAL")
                cursor.execute("PRAGMA synchronous=NORMAL")
                cursor.execute("PRAGMA foreign_keys=ON")
                cursor.execute("PRAGMA busy_timeout=15000")
                cursor.execute("PRAGMA temp_store=MEMORY")
            finally:
                cursor.close()

        @event.listens_for(self.engine.sync_engine, "begin")
        def _on_begin(conn: Any) -> None:
            if conn.get_execution_options().get("sqlite_immediate", False):
                conn.exec_driver_sql("BEGIN IMMEDIATE")
            else:
                conn.exec_driver_sql("BEGIN")

    async def init_db(self) -> None:
        """Create all tables, apply safe schema migrations, and harden POSIX DB permissions."""
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            await self._ensure_schema_migrations(conn)
        if self._sqlite_db_path and self._sqlite_db_path.exists() and os.name == "posix":
            try:
                os.chmod(self._sqlite_db_path, 0o600)
            except OSError:
                pass

    async def _ensure_schema_migrations(self, conn: Any) -> None:
        """Idempotently add newly introduced columns to existing databases without data loss."""
        if self.is_sqlite:
            user_rows = (await conn.execute(text("PRAGMA table_info(users)"))).all()
            user_cols = {str(r[1]).lower() for r in user_rows}
            if "nickname" not in user_cols:
                await conn.execute(text("ALTER TABLE users ADD COLUMN nickname VARCHAR(48)"))
            if "gender" not in user_cols:
                await conn.execute(text("ALTER TABLE users ADD COLUMN gender VARCHAR(16)"))
            if "email" not in user_cols:
                await conn.execute(text("ALTER TABLE users ADD COLUMN email VARCHAR(128)"))
            if "referred_by" not in user_cols:
                await conn.execute(text("ALTER TABLE users ADD COLUMN referred_by BIGINT"))
            if "has_claimed_trial" not in user_cols:
                await conn.execute(
                    text("ALTER TABLE users ADD COLUMN has_claimed_trial BOOLEAN NOT NULL DEFAULT 0")
                )

            order_rows = (await conn.execute(text("PRAGMA table_info(orders)"))).all()
            order_cols = {str(r[1]).lower() for r in order_rows}
            if "cart_batch_id" not in order_cols:
                await conn.execute(text("ALTER TABLE orders ADD COLUMN cart_batch_id VARCHAR(32)"))
            if "buyer_email" not in order_cols:
                await conn.execute(text("ALTER TABLE orders ADD COLUMN buyer_email VARCHAR(128)"))

            prod_rows = (await conn.execute(text("PRAGMA table_info(products)"))).all()
            prod_cols = {str(r[1]).lower() for r in prod_rows}
            if "manual_stock" not in prod_cols:
                await conn.execute(text("ALTER TABLE products ADD COLUMN manual_stock INTEGER"))
            if "sale_price_toman" not in prod_cols:
                await conn.execute(text("ALTER TABLE products ADD COLUMN sale_price_toman BIGINT"))
            if "sale_ends_at" not in prod_cols:
                await conn.execute(text("ALTER TABLE products ADD COLUMN sale_ends_at DATETIME"))
            if "available_until" not in prod_cols:
                await conn.execute(text("ALTER TABLE products ADD COLUMN available_until DATETIME"))
        else:
            await conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS nickname VARCHAR(48)"))
            await conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS gender VARCHAR(16)"))
            await conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS email VARCHAR(128)"))
            await conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS referred_by BIGINT"))
            await conn.execute(
                text("ALTER TABLE users ADD COLUMN IF NOT EXISTS has_claimed_trial BOOLEAN NOT NULL DEFAULT FALSE")
            )
            await conn.execute(
                text("ALTER TABLE orders ADD COLUMN IF NOT EXISTS cart_batch_id VARCHAR(32)")
            )
            await conn.execute(
                text("ALTER TABLE orders ADD COLUMN IF NOT EXISTS buyer_email VARCHAR(128)")
            )
            await conn.execute(
                text("ALTER TABLE products ADD COLUMN IF NOT EXISTS manual_stock INTEGER")
            )
            await conn.execute(
                text("ALTER TABLE products ADD COLUMN IF NOT EXISTS sale_price_toman BIGINT")
            )
            await conn.execute(
                text("ALTER TABLE products ADD COLUMN IF NOT EXISTS sale_ends_at TIMESTAMPTZ")
            )
            await conn.execute(
                text("ALTER TABLE products ADD COLUMN IF NOT EXISTS available_until TIMESTAMPTZ")
            )

        # Seamlessly migrate legacy GEMINI category records to PREMIUM without data loss
        await conn.execute(text("UPDATE products SET category = 'PREMIUM' WHERE category = 'GEMINI'"))
        await conn.execute(
            text("UPDATE orders SET product_category = 'PREMIUM' WHERE product_category = 'GEMINI'")
        )
        await conn.execute(
            text(
                "UPDATE coupons SET category_restriction = 'PREMIUM' "
                "WHERE category_restriction = 'GEMINI'"
            )
        )

    async def verify_integrity(self) -> None:
        """Run startup security & storage integrity check (SQLite PRAGMA integrity_check & FK)."""
        async with self.engine.connect() as conn:
            if self.is_sqlite:
                integrity = await conn.scalar(text("PRAGMA integrity_check"))
                fk_status = await conn.scalar(text("PRAGMA foreign_keys"))
                if str(integrity).lower() != "ok":
                    raise RuntimeError(f"SQLite integrity_check failed: {integrity}")
                if int(fk_status or 0) != 1:
                    raise RuntimeError("SQLite PRAGMA foreign_keys is not enabled")
            else:
                await conn.scalar(text("SELECT 1"))

    async def dispose(self) -> None:
        """Cleanly close database connection pool."""
        await self.engine.dispose()

    @asynccontextmanager
    async def session(self) -> AsyncIterator[AsyncSession]:
        """Provide a read-oriented async session."""
        async with self._read_session_factory() as session:
            yield session

    @asynccontextmanager
    async def write_transaction(self) -> AsyncIterator[AsyncSession]:
        """Provide an ACID write transaction serialized against concurrent race conditions."""
        if self.is_sqlite:
            async with self._sqlite_write_lock:
                async with self._write_session_factory() as session:
                    async with session.begin():
                        yield session
        else:
            async with self._write_session_factory() as session:
                async with session.begin():
                    yield session
