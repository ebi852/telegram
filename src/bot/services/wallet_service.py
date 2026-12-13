"""Atomic wallet ledger and card-to-card deposit verification service."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import desc, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from bot.config import Settings
from bot.core.exceptions import (
    AuthorizationError,
    BannedUserError,
    DuplicateSubmissionError,
    InsufficientBalanceError,
    NotFoundError,
    StateTransitionError,
    ValidationError,
)
from bot.core.validators import validate_text, validate_tracking_code
from bot.db.engine import DatabaseManager
from bot.db.models import (
    DepositRequest,
    DepositStatus,
    User,
    WalletTransaction,
    WalletTxType,
    utcnow,
)
from bot.services.audit_service import record_audit


@dataclass(slots=True)
class DepositCreationResult:
    deposit: DepositRequest
    current_balance: int
    projected_balance: int


@dataclass(slots=True)
class DepositReviewResult:
    deposit: DepositRequest
    balance_before: int
    balance_after: int


async def apply_balance_delta(
    session: AsyncSession,
    *,
    is_sqlite: bool,
    user_id: int,
    delta: int,
    tx_type: WalletTxType,
    description: str,
    reference_type: str | None = None,
    reference_id: int | None = None,
    actor_id: int | None = None,
    allow_banned: bool = False,
) -> tuple[User, WalletTransaction]:
    """Atomically apply a signed balance change and write an immutable ledger row.

    Must be called inside `DatabaseManager.write_transaction()`.
    """
    if not isinstance(delta, int) or delta == 0:
        raise ValidationError("❌ مبلغ تراکنش باید عدد صحیح غیرصفر باشد.")

    stmt = select(User).where(User.id == user_id)
    if not is_sqlite:
        stmt = stmt.with_for_update()

    user = await session.scalar(stmt)
    if user is None:
        raise NotFoundError("❌ کاربر یافت نشد.")
    if user.is_banned and not allow_banned:
        raise BannedUserError()

    balance_before = int(user.balance)
    balance_after = balance_before + delta
    if balance_after < 0:
        raise InsufficientBalanceError(
            current_balance=balance_before,
            required_amount=abs(delta),
        )

    user.balance = balance_after
    user.updated_at = utcnow()

    tx = WalletTransaction(
        user_id=user_id,
        tx_type=tx_type.value,
        amount=delta,
        balance_before=balance_before,
        balance_after=balance_after,
        reference_type=reference_type,
        reference_id=reference_id,
        description=description[:255],
        actor_id=actor_id,
    )
    session.add(tx)
    await session.flush()
    return user, tx


class WalletService:
    """Manages card-to-card deposit submissions, admin reviews, and manual balance adjustments."""

    def __init__(self, db: DatabaseManager, settings: Settings) -> None:
        self.db = db
        self.settings = settings

    async def assert_can_submit_deposit(self, *, user_id: int) -> None:
        """Fail fast before receipt upload if user is banned or reached pending deposit cap."""
        async with self.db.session() as session:
            user = await session.get(User, user_id)
            if user is None:
                raise NotFoundError("❌ حساب کاربری یافت نشد. ابتدا /start را بزنید.")
            if user.is_banned:
                raise BannedUserError()
            pending_count = (
                await session.scalar(
                    select(func.count(DepositRequest.id)).where(
                        DepositRequest.user_id == user_id,
                        DepositRequest.status == DepositStatus.PENDING.value,
                    )
                )
                or 0
            )
            if pending_count >= self.settings.max_pending_deposits_per_user:
                raise ValidationError(
                    f"⏳ شما هم‌اکنون {pending_count} درخواست واریز در انتظار تایید دارید. "
                    f"لطفاً تا بررسی درخواست‌های قبلی صبر کنید."
                )

    async def create_deposit_request(
        self,
        *,
        user_id: int,
        amount: int,
        receipt_file_id: str,
        receipt_file_unique_id: str,
        tracking_code: str | None = None,
        user_note: str | None = None,
    ) -> DepositCreationResult:
        """Create a pending card-to-card deposit with duplicate receipt & tracking code protection."""
        if not isinstance(amount, int) or amount < self.settings.min_deposit_amount or amount > self.settings.max_deposit_amount:
            raise ValidationError(
                f"❌ مبلغ واریز باید بین {self.settings.min_deposit_amount:,} تا {self.settings.max_deposit_amount:,} تومان باشد."
            )

        clean_file_id = validate_text(
            receipt_file_id, min_len=5, max_len=255, allow_newlines=False, field_name="شناسه فایل رسید"
        )
        clean_unique_id = validate_text(
            receipt_file_unique_id, min_len=3, max_len=255, allow_newlines=False, field_name="شناسه یکتای رسید"
        )
        clean_tracking = validate_tracking_code(tracking_code) if tracking_code else None
        clean_note = (
            validate_text(user_note, min_len=1, max_len=240, allow_newlines=False, field_name="توضیحات")
            if user_note
            else None
        )

        try:
            async with self.db.write_transaction() as session:
                user = await session.get(User, user_id)
                if user is None:
                    raise NotFoundError("❌ حساب کاربری یافت نشد. ابتدا /start را بزنید.")
                if user.is_banned:
                    raise BannedUserError()

                pending_count = (
                    await session.scalar(
                        select(func.count(DepositRequest.id)).where(
                            DepositRequest.user_id == user_id,
                            DepositRequest.status == DepositStatus.PENDING.value,
                        )
                    )
                    or 0
                )
                if pending_count >= self.settings.max_pending_deposits_per_user:
                    raise ValidationError(
                        f"⏳ شما هم‌اکنون {pending_count} درخواست واریز در انتظار تایید دارید. "
                        f"لطفاً تا بررسی درخواست‌های قبلی صبر کنید."
                    )

                dup_receipt = await session.scalar(
                    select(DepositRequest.id).where(
                        DepositRequest.receipt_file_unique_id == clean_unique_id,
                        DepositRequest.status != DepositStatus.REJECTED.value,
                    )
                )
                if dup_receipt is not None:
                    raise DuplicateSubmissionError(
                        "⛔ این تصویر رسید قبلاً در سیستم ثبت شده است و امکان استفاده مجدد از آن وجود ندارد."
                    )

                if clean_tracking is not None:
                    dup_tracking = await session.scalar(
                        select(DepositRequest.id).where(
                            DepositRequest.tracking_code == clean_tracking,
                            DepositRequest.status != DepositStatus.REJECTED.value,
                        )
                    )
                    if dup_tracking is not None:
                        raise DuplicateSubmissionError(
                            "⛔ این کد پیگیری قبلاً ثبت شده است. لطفاً کد پیگیری واقعی و جدید وارد کنید."
                        )

                deposit = DepositRequest(
                    user_id=user_id,
                    amount=amount,
                    status=DepositStatus.PENDING.value,
                    receipt_file_id=clean_file_id,
                    receipt_file_unique_id=clean_unique_id,
                    tracking_code=clean_tracking,
                    user_note=clean_note,
                )
                session.add(deposit)
                await session.flush()

                await record_audit(
                    session,
                    actor_id=user_id,
                    action="DEPOSIT_SUBMITTED",
                    target_type="deposit",
                    target_id=deposit.id,
                    details={"amount": amount, "has_tracking": clean_tracking is not None},
                )

                current_balance = int(user.balance)
                return DepositCreationResult(
                    deposit=deposit,
                    current_balance=current_balance,
                    projected_balance=current_balance + amount,
                )
        except IntegrityError as exc:
            raise DuplicateSubmissionError(
                "⛔ رسید یا کد پیگیری تکراری است و قبلاً ثبت شده است."
            ) from exc

    async def approve_deposit(
        self,
        *,
        admin_id: int,
        deposit_id: int,
        admin_note: str | None = None,
    ) -> DepositReviewResult:
        """Atomically approve a pending deposit and credit the user's wallet (idempotent guard)."""
        if not self.settings.is_admin(admin_id):
            raise AuthorizationError()

        clean_note = (
            validate_text(admin_note, min_len=1, max_len=240, allow_newlines=False, field_name="یادداشت ادمین")
            if admin_note
            else None
        )

        async with self.db.write_transaction() as session:
            stmt = select(DepositRequest).where(DepositRequest.id == deposit_id)
            if not self.db.is_sqlite:
                stmt = stmt.with_for_update()
            deposit = await session.scalar(stmt)
            if deposit is None:
                raise NotFoundError("❌ درخواست واریز مورد نظر یافت نشد.")
            if deposit.status != DepositStatus.PENDING.value:
                raise StateTransitionError(
                    f"⚠️ این درخواست واریز (#{deposit.id}) قبلاً با وضعیت «{deposit.status}» بررسی شده است."
                )

            deposit.status = DepositStatus.APPROVED.value
            deposit.reviewed_by = admin_id
            deposit.reviewed_at = utcnow()
            deposit.admin_note = clean_note

            _, tx = await apply_balance_delta(
                session,
                is_sqlite=self.db.is_sqlite,
                user_id=deposit.user_id,
                delta=int(deposit.amount),
                tx_type=WalletTxType.DEPOSIT,
                description=f"شارژ کیف پول (واریز کارت‌به‌کارت #{deposit.id})",
                reference_type="deposit",
                reference_id=deposit.id,
                actor_id=admin_id,
                allow_banned=True,
            )

            await record_audit(
                session,
                actor_id=admin_id,
                action="DEPOSIT_APPROVED",
                target_type="deposit",
                target_id=deposit.id,
                details={
                    "user_id": deposit.user_id,
                    "amount": int(deposit.amount),
                    "balance_after": int(tx.balance_after),
                },
            )
            return DepositReviewResult(
                deposit=deposit,
                balance_before=int(tx.balance_before),
                balance_after=int(tx.balance_after),
            )

    async def reject_deposit(
        self,
        *,
        admin_id: int,
        deposit_id: int,
        admin_note: str | None = None,
    ) -> DepositRequest:
        """Atomically reject a pending deposit request."""
        if not self.settings.is_admin(admin_id):
            raise AuthorizationError()

        clean_note = (
            validate_text(admin_note, min_len=1, max_len=240, allow_newlines=False, field_name="دلیل رد")
            if admin_note
            else "عدم تطابق اطلاعات رسید با واریزی"
        )

        async with self.db.write_transaction() as session:
            stmt = select(DepositRequest).where(DepositRequest.id == deposit_id)
            if not self.db.is_sqlite:
                stmt = stmt.with_for_update()
            deposit = await session.scalar(stmt)
            if deposit is None:
                raise NotFoundError("❌ درخواست واریز مورد نظر یافت نشد.")
            if deposit.status != DepositStatus.PENDING.value:
                raise StateTransitionError(
                    f"⚠️ این درخواست واریز (#{deposit.id}) قبلاً بررسی شده است."
                )

            deposit.status = DepositStatus.REJECTED.value
            deposit.reviewed_by = admin_id
            deposit.reviewed_at = utcnow()
            deposit.admin_note = clean_note

            await record_audit(
                session,
                actor_id=admin_id,
                action="DEPOSIT_REJECTED",
                target_type="deposit",
                target_id=deposit.id,
                details={"user_id": deposit.user_id, "amount": int(deposit.amount), "reason": clean_note},
            )
            return deposit

    async def admin_adjust_balance(
        self,
        *,
        admin_id: int,
        target_user_id: int,
        delta: int,
        reason: str,
    ) -> tuple[User, WalletTransaction]:
        """Admin-only manual balance credit or debit with audit trail."""
        if not self.settings.is_admin(admin_id):
            raise AuthorizationError()
        if not isinstance(delta, int) or delta == 0:
            raise ValidationError("❌ مبلغ تغییر موجودی باید عدد صحیح غیرصفر باشد.")
        clean_reason = validate_text(
            reason, min_len=2, max_len=200, allow_newlines=False, field_name="علت تغییر موجودی"
        )

        tx_type = WalletTxType.ADMIN_CREDIT if delta > 0 else WalletTxType.ADMIN_DEBIT
        async with self.db.write_transaction() as session:
            user, tx = await apply_balance_delta(
                session,
                is_sqlite=self.db.is_sqlite,
                user_id=target_user_id,
                delta=delta,
                tx_type=tx_type,
                description=f"تنظیم موجودی توسط ادمین: {clean_reason}",
                reference_type="admin_adjust",
                reference_id=None,
                actor_id=admin_id,
                allow_banned=True,
            )
            await record_audit(
                session,
                actor_id=admin_id,
                action="ADMIN_BALANCE_ADJUST",
                target_type="user",
                target_id=target_user_id,
                details={
                    "delta": delta,
                    "balance_before": int(tx.balance_before),
                    "balance_after": int(tx.balance_after),
                    "reason": clean_reason,
                },
            )
            return user, tx

    async def get_deposit_for_actor(self, *, actor_id: int, deposit_id: int) -> DepositRequest:
        """IDOR-safe fetch of a deposit request (accessible only to owner or admin)."""
        if deposit_id <= 0:
            raise NotFoundError("❌ درخواست واریز یافت نشد.")
        async with self.db.session() as session:
            deposit = await session.get(DepositRequest, deposit_id)
            if deposit is None:
                raise NotFoundError("❌ درخواست واریز یافت نشد.")
            if deposit.user_id != actor_id and not self.settings.is_admin(actor_id):
                raise AuthorizationError()
            return deposit

    async def list_pending_deposits(self, *, admin_id: int, limit: int = 20) -> list[DepositRequest]:
        """List oldest pending deposits for admin review."""
        if not self.settings.is_admin(admin_id):
            raise AuthorizationError()
        safe_limit = max(1, min(limit, 50))
        async with self.db.session() as session:
            result = await session.scalars(
                select(DepositRequest)
                .where(DepositRequest.status == DepositStatus.PENDING.value)
                .order_by(DepositRequest.id.asc())
                .limit(safe_limit)
            )
            return list(result.all())

    async def list_user_deposits(self, *, user_id: int, limit: int = 10) -> list[DepositRequest]:
        """List recent deposits submitted by a specific user."""
        safe_limit = max(1, min(limit, 25))
        async with self.db.session() as session:
            result = await session.scalars(
                select(DepositRequest)
                .where(DepositRequest.user_id == user_id)
                .order_by(desc(DepositRequest.id))
                .limit(safe_limit)
            )
            return list(result.all())
