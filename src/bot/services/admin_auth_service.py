"""TOFU (Trust-On-First-Use) Superuser pinning service preventing Telegram username hijacking."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from bot.config import Settings
from bot.core.exceptions import AuthorizationError
from bot.db.engine import DatabaseManager
from bot.db.models import AdminBinding
from bot.services.audit_service import record_audit

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class SuperuserStatusSummary:
    configured_ids: tuple[int, ...]
    configured_usernames: tuple[str, ...]
    bindings: list[AdminBinding]


class AdminAuthService:
    """Permanently pins configured ADMIN_USERNAMES (@ebi852, @T_Mousavi84) to numeric Telegram IDs on first authentic use."""

    def __init__(self, db: DatabaseManager, settings: Settings) -> None:
        self.db = db
        self.settings = settings

    async def load_pinned_admins(self) -> list[AdminBinding]:
        """Load all persisted superuser bindings into runtime Settings on startup."""
        async with self.db.session() as session:
            bindings = list(
                (await session.scalars(select(AdminBinding).order_by(AdminBinding.id.asc()))).all()
            )
        for b in bindings:
            self.settings.register_pinned_admin_id(int(b.telegram_user_id))
        return bindings

    async def resolve_and_pin_superuser(
        self,
        *,
        user_id: int,
        username: str | None,
    ) -> bool:
        """Verify superuser status and permanently pin authentic Telegram username -> numeric ID on first use.

        Security guarantee:
        - Once `@ebi852` is pinned to numeric ID X, if X later changes username, X KEEPS access.
        - If an attacker later registers the freed `@ebi852` username with numeric ID Y != X,
          Y is strictly REJECTED and logged as `USERNAME_HIJACK_ATTEMPT`.
        """
        if user_id <= 0:
            return False
        if self.settings.is_admin(user_id):
            return True
        if not self.settings.is_configured_admin_username(username):
            return False

        uname_lower = (username or "").lstrip("@").strip().lower()
        try:
            async with self.db.write_transaction() as session:
                existing_by_name = await session.scalar(
                    select(AdminBinding).where(AdminBinding.username_lower == uname_lower)
                )
                if existing_by_name is not None:
                    if int(existing_by_name.telegram_user_id) == user_id:
                        self.settings.register_pinned_admin_id(user_id)
                        return True
                    # CRITICAL SECURITY EVENT: Someone else has a configured admin username already pinned!
                    await record_audit(
                        session,
                        actor_id=user_id,
                        action="USERNAME_HIJACK_ATTEMPT",
                        target_type="admin_binding",
                        target_id=uname_lower,
                        details={
                            "pinned_owner_id": int(existing_by_name.telegram_user_id),
                            "imposter_user_id": user_id,
                        },
                    )
                    logger.warning(
                        "SECURITY: Blocked superuser username hijack attempt for @%s by user_id=%s",
                        uname_lower,
                        user_id,
                    )
                    return False

                existing_by_uid = await session.scalar(
                    select(AdminBinding).where(AdminBinding.telegram_user_id == user_id)
                )
                if existing_by_uid is not None:
                    self.settings.register_pinned_admin_id(user_id)
                    return True

                binding = AdminBinding(
                    username_lower=uname_lower,
                    telegram_user_id=user_id,
                )
                session.add(binding)
                await session.flush()
                await record_audit(
                    session,
                    actor_id=user_id,
                    action="SUPERUSER_BOUND",
                    target_type="admin_binding",
                    target_id=uname_lower,
                    details={"telegram_user_id": user_id},
                )
            self.settings.register_pinned_admin_id(user_id)
            logger.info("Pinned superuser @%s permanently to telegram_user_id=%s", uname_lower, user_id)
            return True
        except IntegrityError:
            # Concurrent first-use race: reload and re-evaluate cleanly
            await self.load_pinned_admins()
            return self.settings.is_admin(user_id)

    async def get_status_summary(self, *, admin_id: int) -> SuperuserStatusSummary:
        if not self.settings.is_admin(admin_id):
            raise AuthorizationError()
        async with self.db.session() as session:
            bindings = list(
                (await session.scalars(select(AdminBinding).order_by(AdminBinding.id.asc()))).all()
            )
        return SuperuserStatusSummary(
            configured_ids=self.settings.admin_ids,
            configured_usernames=self.settings.admin_usernames,
            bindings=bindings,
        )
