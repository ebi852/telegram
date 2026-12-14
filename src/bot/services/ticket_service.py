"""IDOR-protected in-bot support ticket service with open-ticket rate caps."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import desc, func, select

from bot.config import Settings
from bot.core.exceptions import (
    AuthorizationError,
    BannedUserError,
    NotFoundError,
    StateTransitionError,
    ValidationError,
)
from bot.core.validators import validate_text
from bot.db.engine import DatabaseManager
from bot.db.models import SupportTicket, TicketMessage, TicketStatus, User, utcnow
from bot.services.audit_service import record_audit


@dataclass(slots=True)
class TicketDetail:
    ticket: SupportTicket
    messages: list[TicketMessage]


@dataclass(slots=True)
class TicketReplyResult:
    ticket: SupportTicket
    message: TicketMessage


class TicketService:
    """Manages structured support tickets between users and administrators."""

    def __init__(self, db: DatabaseManager, settings: Settings) -> None:
        self.db = db
        self.settings = settings

    async def create_ticket(
        self,
        *,
        user_id: int,
        subject: str,
        body: str,
    ) -> TicketDetail:
        clean_subject = validate_text(
            subject, min_len=3, max_len=140, allow_newlines=False, field_name="موضوع تیکت"
        )
        clean_body = validate_text(
            body, min_len=3, max_len=2000, allow_newlines=True, field_name="متن پیام تیکت"
        )

        async with self.db.write_transaction() as session:
            user = await session.get(User, user_id)
            if user is None:
                raise NotFoundError("❌ حساب کاربری یافت نشد. ابتدا /start را بزنید.")
            if user.is_banned:
                raise BannedUserError()

            open_count = (
                await session.scalar(
                    select(func.count(SupportTicket.id)).where(
                        SupportTicket.user_id == user_id,
                        SupportTicket.status == TicketStatus.OPEN.value,
                    )
                )
                or 0
            )
            if open_count >= self.settings.max_open_tickets_per_user:
                raise ValidationError(
                    f"⏳ شما هم‌اکنون {open_count} تیکت باز دارید. "
                    f"لطفاً پیش از ثبت تیکت جدید، در تیکت‌های فعلی پیام دهید یا منتظر بسته شدن آن‌ها بمانید."
                )

            now = utcnow()
            ticket = SupportTicket(
                user_id=user_id,
                subject=clean_subject,
                status=TicketStatus.OPEN.value,
                created_at=now,
                updated_at=now,
            )
            session.add(ticket)
            await session.flush()

            msg = TicketMessage(
                ticket_id=ticket.id,
                sender_id=user_id,
                is_from_admin=False,
                body=clean_body,
                created_at=now,
            )
            session.add(msg)
            await session.flush()

            await record_audit(
                session,
                actor_id=user_id,
                action="TICKET_CREATED",
                target_type="ticket",
                target_id=ticket.id,
                details={"subject": clean_subject[:64]},
            )
            return TicketDetail(ticket=ticket, messages=[msg])

    async def reply_ticket(
        self,
        *,
        actor_id: int,
        ticket_id: int,
        body: str,
    ) -> TicketReplyResult:
        if ticket_id <= 0:
            raise NotFoundError("❌ تیکت مورد نظر یافت نشد.")
        clean_body = validate_text(
            body, min_len=1, max_len=2000, allow_newlines=True, field_name="متن پاسخ"
        )
        is_admin = self.settings.is_admin(actor_id)

        async with self.db.write_transaction() as session:
            ticket = await session.get(SupportTicket, ticket_id)
            if ticket is None:
                raise NotFoundError("❌ تیکت مورد نظر یافت نشد.")
            if ticket.user_id != actor_id and not is_admin:
                raise AuthorizationError()

            if not is_admin:
                actor = await session.get(User, actor_id)
                if actor and actor.is_banned:
                    raise BannedUserError()

            if ticket.status != TicketStatus.OPEN.value:
                raise StateTransitionError("🔒 این تیکت بسته شده است و امکان ارسال پیام جدید وجود ندارد.")

            now = utcnow()
            msg = TicketMessage(
                ticket_id=ticket.id,
                sender_id=actor_id,
                is_from_admin=is_admin,
                body=clean_body,
                created_at=now,
            )
            session.add(msg)
            ticket.updated_at = now
            await session.flush()

            await record_audit(
                session,
                actor_id=actor_id,
                action="TICKET_REPLIED",
                target_type="ticket",
                target_id=ticket.id,
                details={"is_from_admin": is_admin},
            )
            return TicketReplyResult(ticket=ticket, message=msg)

    async def close_ticket(self, *, actor_id: int, ticket_id: int) -> SupportTicket:
        if ticket_id <= 0:
            raise NotFoundError("❌ تیکت مورد نظر یافت نشد.")
        is_admin = self.settings.is_admin(actor_id)

        async with self.db.write_transaction() as session:
            ticket = await session.get(SupportTicket, ticket_id)
            if ticket is None:
                raise NotFoundError("❌ تیکت مورد نظر یافت نشد.")
            if ticket.user_id != actor_id and not is_admin:
                raise AuthorizationError()
            if ticket.status == TicketStatus.CLOSED.value:
                raise StateTransitionError("⚠️ این تیکت قبلاً بسته شده است.")

            now = utcnow()
            ticket.status = TicketStatus.CLOSED.value
            ticket.closed_by = actor_id
            ticket.closed_at = now
            ticket.updated_at = now
            await record_audit(
                session,
                actor_id=actor_id,
                action="TICKET_CLOSED",
                target_type="ticket",
                target_id=ticket.id,
                details={"closed_by_admin": is_admin},
            )
            return ticket

    async def get_ticket_for_actor(self, *, actor_id: int, ticket_id: int) -> TicketDetail:
        if ticket_id <= 0:
            raise NotFoundError("❌ تیکت مورد نظر یافت نشد.")
        async with self.db.session() as session:
            ticket = await session.get(SupportTicket, ticket_id)
            if ticket is None:
                raise NotFoundError("❌ تیکت مورد نظر یافت نشد.")
            if ticket.user_id != actor_id and not self.settings.is_admin(actor_id):
                raise AuthorizationError()
            msgs = list(
                (
                    await session.scalars(
                        select(TicketMessage)
                        .where(TicketMessage.ticket_id == ticket_id)
                        .order_by(TicketMessage.id.asc())
                        .limit(30)
                    )
                ).all()
            )
            return TicketDetail(ticket=ticket, messages=msgs)

    async def list_user_tickets(self, *, user_id: int, limit: int = 10) -> list[SupportTicket]:
        safe_limit = max(1, min(limit, 25))
        async with self.db.session() as session:
            rows = (
                await session.scalars(
                    select(SupportTicket)
                    .where(SupportTicket.user_id == user_id)
                    .order_by(desc(SupportTicket.updated_at), desc(SupportTicket.id))
                    .limit(safe_limit)
                )
            ).all()
            return list(rows)

    async def list_open_tickets(self, *, admin_id: int, limit: int = 20) -> list[SupportTicket]:
        if not self.settings.is_admin(admin_id):
            raise AuthorizationError()
        safe_limit = max(1, min(limit, 50))
        async with self.db.session() as session:
            rows = (
                await session.scalars(
                    select(SupportTicket)
                    .where(SupportTicket.status == TicketStatus.OPEN.value)
                    .order_by(SupportTicket.updated_at.asc())
                    .limit(safe_limit)
                )
            ).all()
            return list(rows)
