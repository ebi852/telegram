"""Global authentication, user sync, and ban-enforcement middleware."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject

from bot.core.validators import escape_html
from bot.services.container import ServiceContainer


class AuthAndBanMiddleware(BaseMiddleware):
    """Upserts Telegram users, injects ServiceContainer & is_admin, and blocks banned users."""

    def __init__(self, services: ServiceContainer) -> None:
        self.services = services

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        tg_user = getattr(event, "from_user", None)
        if tg_user is None or getattr(tg_user, "is_bot", False):
            return None

        # Only accept private chats to prevent group/inline callback abuse
        if isinstance(event, Message) and event.chat.type != "private":
            return None
        if isinstance(event, CallbackQuery) and (
            event.message is None or event.message.chat.type != "private"
        ):
            return None

        db_user = await self.services.users.upsert_user(
            user_id=tg_user.id,
            username=tg_user.username,
            full_name=tg_user.full_name,
        )
        is_admin = await self.services.admin_auth.resolve_and_pin_superuser(
            user_id=tg_user.id,
            username=tg_user.username,
        )

        if db_user.is_banned and not is_admin:
            reason_line = f"\nدلیل: {escape_html(db_user.ban_reason)}" if db_user.ban_reason else ""
            text = f"🚫 دسترسی حساب کاربری شما به ربات مسدود شده است.{reason_line}"
            if isinstance(event, CallbackQuery):
                await event.answer(text[:200], show_alert=True)
            elif isinstance(event, Message):
                await event.answer(text)
            return None

        data["services"] = self.services
        data["db_user"] = db_user
        data["is_admin"] = is_admin
        return await handler(event, data)
