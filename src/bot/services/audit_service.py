"""Immutable security audit logging service."""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.config import Settings
from bot.core.exceptions import AuthorizationError
from bot.db.engine import DatabaseManager
from bot.db.models import AuditLog


async def record_audit(
    session: AsyncSession,
    *,
    actor_id: int | None,
    action: str,
    target_type: str,
    target_id: int | str,
    details: dict[str, Any] | None = None,
) -> AuditLog:
    """Append an audit log row inside the caller's active transaction."""
    safe_details = json.dumps(details or {}, ensure_ascii=False, default=str)[:2000]
    entry = AuditLog(
        actor_id=actor_id,
        action=action[:64],
        target_type=target_type[:64],
        target_id=str(target_id)[:64],
        details_json=safe_details,
    )
    session.add(entry)
    return entry


class AuditService:
    """Query interface for administrative audit logs."""

    def __init__(self, db: DatabaseManager, settings: Settings) -> None:
        self.db = db
        self.settings = settings

    async def log_security_event(
        self,
        *,
        actor_id: int | None,
        action: str,
        target_type: str,
        target_id: int | str,
        details: dict[str, Any] | None = None,
    ) -> AuditLog:
        """Record a standalone security event (e.g., unauthorized admin access attempt)."""
        async with self.db.write_transaction() as session:
            entry = await record_audit(
                session,
                actor_id=actor_id,
                action=action,
                target_type=target_type,
                target_id=target_id,
                details=details,
            )
            await session.flush()
            return entry

    async def list_recent(self, *, admin_id: int, limit: int = 25) -> list[AuditLog]:
        if not self.settings.is_admin(admin_id):
            raise AuthorizationError()
        safe_limit = max(1, min(limit, 100))
        async with self.db.session() as session:
            result = await session.scalars(
                select(AuditLog).order_by(desc(AuditLog.id)).limit(safe_limit)
            )
            return list(result.all())
