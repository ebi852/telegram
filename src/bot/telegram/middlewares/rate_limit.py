"""Anti-flood rate-limiting middleware for messages and callback queries."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject

from bot.core.exceptions import RateLimitExceededError
from bot.services.container import ServiceContainer


class RateLimitMiddleware(BaseMiddleware):
    """Throttles abusive bursts of messages/callbacks from non-admin users."""

    def __init__(self, services: ServiceContainer) -> None:
        self.services = services

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        tg_user = getattr(event, "from_user", None)
        if tg_user is None:
            return None

        if data.get("is_admin", False) or self.services.settings.is_admin(tg_user.id):
            return await handler(event, data)

        try:
            self.services.global_rate_limiter.check_and_record(tg_user.id, bucket="global")
        except RateLimitExceededError as exc:
            if isinstance(event, CallbackQuery):
                await event.answer(exc.user_message[:200], show_alert=True)
            elif isinstance(event, Message):
                await event.answer(exc.user_message)
            return None

        return await handler(event, data)
