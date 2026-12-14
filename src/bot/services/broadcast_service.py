"""Targeted admin broadcast service with gender/buyer segmentation and Telegram flood pacing."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any

from aiogram.exceptions import TelegramRetryAfter
from sqlalchemy import select

from bot.config import Settings
from bot.core.exceptions import AuthorizationError
from bot.core.validators import escape_html, validate_text
from bot.db.engine import DatabaseManager
from bot.db.models import BroadcastAudience, Order, User, UserGender
from bot.services.audit_service import record_audit

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class BroadcastReport:
    audience: BroadcastAudience
    total_targets: int
    sent_count: int
    failed_count: int


class BroadcastService:
    """Sends rate-paced announcements to segmented non-banned user cohorts."""

    def __init__(self, db: DatabaseManager, settings: Settings) -> None:
        self.db = db
        self.settings = settings

    async def list_target_user_ids(
        self,
        *,
        admin_id: int,
        audience: BroadcastAudience,
    ) -> list[int]:
        if not self.settings.is_admin(admin_id):
            raise AuthorizationError()

        async with self.db.session() as session:
            stmt = select(User.id).where(User.is_banned.is_(False))
            if audience == BroadcastAudience.MALE:
                stmt = stmt.where(User.gender == UserGender.MALE.value)
            elif audience == BroadcastAudience.FEMALE:
                stmt = stmt.where(User.gender == UserGender.FEMALE.value)
            elif audience == BroadcastAudience.BUYERS:
                buyers_subq = select(Order.user_id).distinct()
                stmt = stmt.where(User.id.in_(buyers_subq))

            rows = (await session.scalars(stmt.order_by(User.id.asc()))).all()
            return [int(uid) for uid in rows]

    async def send_broadcast(
        self,
        *,
        bot: Any,
        admin_id: int,
        audience: BroadcastAudience,
        raw_text: str,
        delay_seconds: float = 0.05,
    ) -> BroadcastReport:
        if not self.settings.is_admin(admin_id):
            raise AuthorizationError()

        clean_text = validate_text(
            raw_text, min_len=2, max_len=3500, allow_newlines=True, field_name="متن پیام همگانی"
        )
        safe_html = f"📢 <b>اطلاعیه فروشگاه</b>\n\n{escape_html(clean_text)}"
        targets = await self.list_target_user_ids(admin_id=admin_id, audience=audience)

        sent = 0
        failed = 0
        for uid in targets:
            try:
                await bot.send_message(chat_id=uid, text=safe_html)
                sent += 1
            except TelegramRetryAfter as exc:
                wait_for = min(float(getattr(exc, "retry_after", 1.0)), 30.0)
                await asyncio.sleep(wait_for)
                try:
                    await bot.send_message(chat_id=uid, text=safe_html)
                    sent += 1
                except Exception:
                    failed += 1
            except Exception as exc:
                logger.debug("Broadcast delivery failed for user=%s: %s", uid, type(exc).__name__)
                failed += 1

            if delay_seconds > 0:
                await asyncio.sleep(delay_seconds)

        async with self.db.write_transaction() as session:
            await record_audit(
                session,
                actor_id=admin_id,
                action="BROADCAST_SENT",
                target_type="broadcast",
                target_id=audience.value,
                details={
                    "total_targets": len(targets),
                    "sent_count": sent,
                    "failed_count": failed,
                },
            )

        return BroadcastReport(
            audience=audience,
            total_targets=len(targets),
            sent_count=sent,
            failed_count=failed,
        )
