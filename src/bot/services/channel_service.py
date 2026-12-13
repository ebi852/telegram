"""Forced Telegram channel membership management & fail-closed verification."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from bot.config import Settings
from bot.core.exceptions import AuthorizationError, DuplicateSubmissionError, NotFoundError
from bot.core.validators import validate_chat_identifier, validate_invite_link, validate_text
from bot.db.engine import DatabaseManager
from bot.db.models import ForcedChannel
from bot.services.audit_service import record_audit

logger = logging.getLogger(__name__)

_VALID_MEMBER_STATUSES = frozenset({"member", "administrator", "creator"})


@dataclass(slots=True)
class MembershipCheckResult:
    is_member: bool
    missing_channels: list[ForcedChannel]
    verification_error: bool = False


class ChannelService:
    """Manages forced-join channels and verifies Telegram membership with TTL caching."""

    def __init__(
        self,
        db: DatabaseManager,
        settings: Settings,
        *,
        max_cache_entries: int = 50_000,
    ) -> None:
        self.db = db
        self.settings = settings
        self.max_cache_entries = max(10, max_cache_entries)
        # Cache stores positive verifications only: (user_id, channels_sig) -> expiry_monotonic
        self._positive_cache: dict[tuple[int, str], float] = {}
        self._last_cache_prune: float | None = None

    def _prune_cache(self, now: float) -> None:
        expired = [k for k, exp in self._positive_cache.items() if exp <= now]
        for k in expired:
            del self._positive_cache[k]
        if len(self._positive_cache) >= self.max_cache_entries:
            excess = len(self._positive_cache) - self.max_cache_entries + 1
            for k in list(self._positive_cache.keys())[:excess]:
                del self._positive_cache[k]
        self._last_cache_prune = now

    def invalidate_cache(self, user_id: int | None = None) -> None:
        if user_id is None:
            self._positive_cache.clear()
        else:
            for key in [k for k in self._positive_cache if k[0] == user_id]:
                del self._positive_cache[key]

    async def list_active_channels(self) -> list[ForcedChannel]:
        async with self.db.session() as session:
            result = await session.scalars(
                select(ForcedChannel)
                .where(ForcedChannel.is_active.is_(True))
                .order_by(ForcedChannel.id.asc())
            )
            return list(result.all())

    async def list_all_channels(self, *, admin_id: int) -> list[ForcedChannel]:
        if not self.settings.is_admin(admin_id):
            raise AuthorizationError()
        async with self.db.session() as session:
            result = await session.scalars(select(ForcedChannel).order_by(ForcedChannel.id.asc()))
            return list(result.all())

    async def add_channel(
        self,
        *,
        admin_id: int,
        chat_id: str,
        title: str,
        invite_link: str,
    ) -> ForcedChannel:
        if not self.settings.is_admin(admin_id):
            raise AuthorizationError()

        clean_chat_id = validate_chat_identifier(chat_id)
        clean_title = validate_text(title, min_len=1, max_len=120, allow_newlines=False, field_name="نام کانال")
        clean_link = validate_invite_link(invite_link)

        try:
            async with self.db.write_transaction() as session:
                channel = ForcedChannel(
                    chat_id=clean_chat_id,
                    title=clean_title,
                    invite_link=clean_link,
                    is_active=True,
                    added_by=admin_id,
                )
                session.add(channel)
                await session.flush()
                await record_audit(
                    session,
                    actor_id=admin_id,
                    action="FORCED_CHANNEL_ADDED",
                    target_type="forced_channel",
                    target_id=channel.id,
                    details={"chat_id": clean_chat_id, "title": clean_title},
                )
                self.invalidate_cache()
                return channel
        except IntegrityError as exc:
            raise DuplicateSubmissionError("❌ این کانال قبلاً در لیست جوین اجباری ثبت شده است.") from exc

    async def remove_channel(self, *, admin_id: int, channel_id: int) -> None:
        if not self.settings.is_admin(admin_id):
            raise AuthorizationError()
        async with self.db.write_transaction() as session:
            channel = await session.get(ForcedChannel, channel_id)
            if channel is None:
                raise NotFoundError("❌ کانال مورد نظر یافت نشد.")
            chat_id = channel.chat_id
            await session.delete(channel)
            await record_audit(
                session,
                actor_id=admin_id,
                action="FORCED_CHANNEL_REMOVED",
                target_type="forced_channel",
                target_id=channel_id,
                details={"chat_id": chat_id},
            )
            self.invalidate_cache()

    async def toggle_channel(self, *, admin_id: int, channel_id: int, is_active: bool) -> ForcedChannel:
        if not self.settings.is_admin(admin_id):
            raise AuthorizationError()
        async with self.db.write_transaction() as session:
            channel = await session.get(ForcedChannel, channel_id)
            if channel is None:
                raise NotFoundError("❌ کانال مورد نظر یافت نشد.")
            channel.is_active = is_active
            await record_audit(
                session,
                actor_id=admin_id,
                action="FORCED_CHANNEL_TOGGLED",
                target_type="forced_channel",
                target_id=channel_id,
                details={"is_active": is_active},
            )
            self.invalidate_cache()
            return channel

    @staticmethod
    def _is_chat_member_valid(member: Any) -> bool:
        status = getattr(member, "status", None)
        if status is None:
            return False
        status_str = str(status.value if hasattr(status, "value") else status).lower()
        if status_str in _VALID_MEMBER_STATUSES:
            return True
        if status_str == "restricted":
            return bool(getattr(member, "is_member", False))
        return False

    async def check_user_membership(
        self,
        *,
        bot: Any,
        user_id: int,
        bypass_cache: bool = False,
    ) -> MembershipCheckResult:
        """Verify user membership across all active forced channels."""
        if self.settings.is_admin(user_id):
            return MembershipCheckResult(is_member=True, missing_channels=[])

        channels = await self.list_active_channels()
        if not channels:
            return MembershipCheckResult(is_member=True, missing_channels=[])

        channels_sig = ",".join(f"{ch.id}:{ch.chat_id}" for ch in channels)
        cache_key = (user_id, channels_sig)
        now = time.monotonic()

        if not bypass_cache:
            expires = self._positive_cache.get(cache_key)
            if expires is not None and expires > now:
                return MembershipCheckResult(is_member=True, missing_channels=[])

        missing: list[ForcedChannel] = []
        verification_error = False

        for channel in channels:
            try:
                member = await bot.get_chat_member(chat_id=channel.chat_id, user_id=user_id)
                if not self._is_chat_member_valid(member):
                    missing.append(channel)
            except Exception as exc:
                logger.warning(
                    "Forced-join check failed for channel=%s user=%s err=%s",
                    channel.chat_id,
                    user_id,
                    type(exc).__name__,
                )
                verification_error = True
                if self.settings.forced_join_fail_closed:
                    missing.append(channel)

        if not missing:
            if (
                self._last_cache_prune is None
                or now - self._last_cache_prune >= self.settings.forced_join_cache_ttl_seconds
                or len(self._positive_cache) >= self.max_cache_entries
            ):
                self._prune_cache(now)
            self._positive_cache[cache_key] = now + self.settings.forced_join_cache_ttl_seconds
            return MembershipCheckResult(
                is_member=True,
                missing_channels=[],
                verification_error=verification_error,
            )

        self._positive_cache.pop(cache_key, None)
        return MembershipCheckResult(
            is_member=False,
            missing_channels=missing,
            verification_error=verification_error,
        )
