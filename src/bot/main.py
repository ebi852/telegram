"""Application bootstrap: wires config, logging redaction, DB, middlewares, and polling."""

from __future__ import annotations

import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.base import BaseStorage
from aiogram.types import BotCommand, ErrorEvent

from bot.config import Settings
from bot.core.logging_setup import configure_logging
from bot.db.seed import seed_initial_data
from bot.services.container import ServiceContainer
from bot.telegram.fsm_storage import build_fsm_storage
from bot.telegram.handlers import register_routers
from bot.telegram.middlewares.auth_ban import AuthAndBanMiddleware
from bot.telegram.middlewares.forced_join import ForcedJoinMiddleware
from bot.telegram.middlewares.rate_limit import RateLimitMiddleware

logger = logging.getLogger(__name__)


def build_dispatcher(
    services: ServiceContainer,
    *,
    storage: BaseStorage | None = None,
) -> Dispatcher:
    """Create a fully wired Dispatcher with persistent FSM storage, security middlewares, and routers."""
    fsm_storage = storage or build_fsm_storage(services.settings, services.db)
    dp = Dispatcher(storage=fsm_storage)
    dp["services"] = services

    auth_mw = AuthAndBanMiddleware(services)
    rate_mw = RateLimitMiddleware(services)
    join_mw = ForcedJoinMiddleware(services)

    # Outer middleware execution order: Auth/Ban -> Anti-Flood Rate Limit -> Forced Channel Join
    for observer in (dp.message, dp.callback_query):
        observer.outer_middleware(auth_mw)
        observer.outer_middleware(rate_mw)
        observer.outer_middleware(join_mw)

    register_routers(dp)

    @dp.error()
    async def global_error_handler(event: ErrorEvent) -> bool:
        logger.exception("Unhandled update exception: %s", type(event.exception).__name__)
        update = event.update
        safe_msg = "⚠️ خطای غیرمنتظره‌ای رخ داد. لطفاً لحظاتی بعد دوباره تلاش کنید یا /start را بزنید."
        try:
            if update.callback_query:
                await update.callback_query.answer(safe_msg[:200], show_alert=True)
            elif update.message:
                await update.message.answer(safe_msg)
        except Exception as notify_exc:
            logger.debug("Could not deliver fallback error reply: %s", type(notify_exc).__name__)
        return True

    return dp


async def run_bot() -> None:
    """Initialize settings, database, seed data, and start Telegram long polling."""
    settings = Settings()  # type: ignore[call-arg]
    configure_logging(level=settings.log_level, secrets=settings.secrets_for_redaction())

    services = ServiceContainer.build(settings)
    await services.db.init_db()
    await services.db.verify_integrity()
    # Cryptographic preflight check
    if services.cipher.decrypt(services.cipher.encrypt("preflight")) != "preflight":
        raise RuntimeError("Fernet encryption preflight self-check failed")
    pinned = await services.admin_auth.load_pinned_admins()
    await seed_initial_data(services.db, settings)

    bot = Bot(
        token=settings.bot_token.get_secret_value(),
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dp = build_dispatcher(services)

    logger.info(
        "Bot starting up | configured_ids=%s | configured_usernames=%s | pinned_superusers=%d | free_trial=%s | minigame_deposit_gate=%s",
        list(settings.admin_ids),
        list(settings.admin_usernames),
        len(pinned),
        settings.enable_free_trial,
        settings.minigame_require_deposit_for_cash,
    )
    try:
        await bot.delete_webhook(drop_pending_updates=True)
        try:
            await bot.set_my_commands(
                [
                    BotCommand(command="start", description="شروع و منوی اصلی"),
                    BotCommand(command="wallet", description="کیف پول، چک موجودی و واریز"),
                    BotCommand(command="profile", description="پروفایل (نیک‌نیم و جنسیت)"),
                    BotCommand(command="myid", description="مشاهده آیدی عددی و وضعیت ادمین"),
                    BotCommand(command="admin", description="ورود به پنل مدیریت ادمین"),
                    BotCommand(command="cancel", description="لغو عملیات فعلی"),
                ]
            )
        except Exception as cmd_exc:
            logger.warning("Could not register Telegram bot commands: %s", type(cmd_exc).__name__)
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        await dp.storage.close()
        await bot.session.close()
        await services.db.dispose()
        logger.info("Bot shut down cleanly.")


def main() -> None:
    try:
        asyncio.run(run_bot())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
