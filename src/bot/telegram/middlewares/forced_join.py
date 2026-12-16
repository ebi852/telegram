"""Mandatory Telegram channel subscription middleware executed before all bot handlers."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject

from bot.services.container import ServiceContainer
from bot.telegram.callbacks import NavCB
from bot.telegram.keyboards import forced_join_keyboard


class ForcedJoinMiddleware(BaseMiddleware):
    """Blocks bot interaction until the user joins all configured required channels."""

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

        bot = data.get("bot") or getattr(event, "bot", None)
        if bot is None:
            return None

        is_recheck = (
            isinstance(event, CallbackQuery)
            and event.data == NavCB(action="recheck_join").pack()
        )
        result = await self.services.channels.check_user_membership(
            bot=bot,
            user_id=tg_user.id,
            bypass_cache=is_recheck,
        )
        if result.is_member:
            return await handler(event, data)

        # Preserve referral deep-link (/start ref_<id>) even when user is stopped by forced join
        msg_text = getattr(event, "text", None) if isinstance(event, Message) else None
        if isinstance(msg_text, str):
            parts = msg_text.strip().split(maxsplit=1)
            if len(parts) == 2 and parts[0].lower().split("@", 1)[0] == "/start":
                arg = parts[1].strip()
                if arg.startswith("ref_"):
                    raw_ref = arg[4:].strip()
                    if raw_ref.isascii() and raw_ref.isdigit():
                        await self.services.referrals.bind_referrer(
                            user_id=tg_user.id,
                            referrer_id=int(raw_ref),
                        )

        prompt_text = (
            "📢 <b>عضویت اجباری در کانال</b>\n\n"
            "برای استفاده از امکانات ربات، ابتدا در کانال(های) زیر عضو شوید و سپس دکمه «عضو شدم» را بزنید:"
        )
        if result.verification_error:
            prompt_text += (
                "\n\n⚠️ <i>در بررسی وضعیت عضویت یکی از کانال‌ها خطای موقت رخ داد. "
                "پس از عضویت دوباره بررسی کنید یا به پشتیبانی اطلاع دهید.</i>"
            )

        kb = forced_join_keyboard(result.missing_channels)

        if isinstance(event, CallbackQuery):
            await event.answer(
                "❌ برای ادامه باید عضو همه کانال‌های اجباری باشید.",
                show_alert=True,
            )
            if event.message:
                try:
                    await event.message.edit_text(prompt_text, reply_markup=kb)
                except Exception:
                    await event.message.answer(prompt_text, reply_markup=kb)
        elif isinstance(event, Message):
            await event.answer(prompt_text, reply_markup=kb)

        return None
