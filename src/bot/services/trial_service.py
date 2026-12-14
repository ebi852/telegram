"""One-time encrypted free VPN trial delivery service with strict race-condition locks."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import func, select, update

from bot.config import Settings
from bot.core.crypto import PayloadCipher
from bot.core.exceptions import (
    AuthorizationError,
    BannedUserError,
    NotFoundError,
    OutOfStockError,
    StateTransitionError,
    ValidationError,
)
from bot.core.validators import validate_text
from bot.db.engine import DatabaseManager
from bot.db.models import TrialAccount, TrialStatus, User, utcnow
from bot.services.audit_service import record_audit


@dataclass(slots=True)
class AddTrialResult:
    added_count: int
    skipped_duplicates: int
    total_available: int


@dataclass(slots=True)
class TrialClaimResult:
    trial: TrialAccount
    decrypted_config: str


class TrialService:
    """Manages encrypted one-time free trial VPN accounts (strictly 1 per Telegram user)."""

    def __init__(
        self,
        db: DatabaseManager,
        settings: Settings,
        cipher: PayloadCipher,
    ) -> None:
        self.db = db
        self.settings = settings
        self.cipher = cipher

    async def get_available_count(self) -> int:
        async with self.db.session() as session:
            cnt = (
                await session.scalar(
                    select(func.count(TrialAccount.id)).where(
                        TrialAccount.status == TrialStatus.AVAILABLE.value
                    )
                )
                or 0
            )
            return int(cnt)

    async def add_trial_accounts(
        self,
        *,
        admin_id: int,
        raw_payloads: list[str],
    ) -> AddTrialResult:
        if not self.settings.is_admin(admin_id):
            raise AuthorizationError()
        if not raw_payloads or len(raw_payloads) > 200:
            raise ValidationError("❌ تعداد اکانت‌های تست باید بین ۱ تا ۲۰۰ مورد باشد.")

        cleaned_items = [
            validate_text(p, min_len=3, max_len=3000, allow_newlines=True, field_name="کانفیگ تست")
            for p in raw_payloads
        ]

        async with self.db.write_transaction() as session:
            existing_hashes = set(
                (
                    await session.scalars(
                        select(TrialAccount.payload_hash).where(
                            TrialAccount.status == TrialStatus.AVAILABLE.value
                        )
                    )
                ).all()
            )

            added = 0
            skipped = 0
            for plaintext in cleaned_items:
                p_hash = self.cipher.hash_payload(plaintext)
                if p_hash in existing_hashes:
                    skipped += 1
                    continue
                session.add(
                    TrialAccount(
                        encrypted_payload=self.cipher.encrypt(plaintext),
                        payload_hash=p_hash,
                        status=TrialStatus.AVAILABLE.value,
                        added_by=admin_id,
                    )
                )
                existing_hashes.add(p_hash)
                added += 1

            await session.flush()
            total_avail = (
                await session.scalar(
                    select(func.count(TrialAccount.id)).where(
                        TrialAccount.status == TrialStatus.AVAILABLE.value
                    )
                )
                or 0
            )
            await record_audit(
                session,
                actor_id=admin_id,
                action="TRIAL_STOCK_ADDED",
                target_type="trial",
                target_id="pool",
                details={"added": added, "skipped": skipped, "available": int(total_avail)},
            )
            return AddTrialResult(
                added_count=added,
                skipped_duplicates=skipped,
                total_available=int(total_avail),
            )

    async def disable_available_trials(self, *, admin_id: int) -> int:
        if not self.settings.is_admin(admin_id):
            raise AuthorizationError()
        async with self.db.write_transaction() as session:
            res = await session.execute(
                update(TrialAccount)
                .where(TrialAccount.status == TrialStatus.AVAILABLE.value)
                .values(status=TrialStatus.DISABLED.value)
            )
            count = int(res.rowcount or 0)
            await record_audit(
                session,
                actor_id=admin_id,
                action="TRIAL_STOCK_CLEARED",
                target_type="trial",
                target_id="pool",
                details={"disabled_count": count},
            )
            return count

    async def claim_trial(self, *, user_id: int) -> TrialClaimResult:
        """Atomically issue a one-time free trial VPN config (disabled by default to prevent free farming)."""
        if not self.settings.enable_free_trial:
            raise ValidationError(
                "🔒 بخش دریافت اکانت تست رایگان توسط مدیریت غیرفعال شده است."
            )
        async with self.db.write_transaction() as session:
            user_stmt = select(User).where(User.id == user_id)
            if not self.db.is_sqlite:
                user_stmt = user_stmt.with_for_update()
            user = await session.scalar(user_stmt)
            if user is None:
                raise NotFoundError("❌ حساب کاربری یافت نشد. ابتدا /start را بزنید.")
            if user.is_banned:
                raise BannedUserError()

            if user.has_claimed_trial:
                raise StateTransitionError(
                    "⚠️ شما قبلاً اکانت تست رایگان خود را دریافت کرده‌اید (هر کاربر فقط یک‌بار مجاز است)."
                )

            existing_claim = await session.scalar(
                select(TrialAccount.id).where(TrialAccount.claimed_by_user_id == user_id)
            )
            if existing_claim is not None:
                user.has_claimed_trial = True
                raise StateTransitionError(
                    "⚠️ شما قبلاً اکانت تست رایگان خود را دریافت کرده‌اید."
                )

            trial_stmt = (
                select(TrialAccount)
                .where(TrialAccount.status == TrialStatus.AVAILABLE.value)
                .order_by(TrialAccount.id.asc())
                .limit(1)
            )
            if not self.db.is_sqlite:
                trial_stmt = trial_stmt.with_for_update(skip_locked=True)
            trial = await session.scalar(trial_stmt)
            if trial is None:
                raise OutOfStockError(
                    "📭 در حال حاضر موجودی اکانت تست رایگان به اتمام رسیده است. لطفاً بعداً مجدداً بررسی کنید."
                )

            now = utcnow()
            trial.status = TrialStatus.CLAIMED.value
            trial.claimed_by_user_id = user_id
            trial.claimed_at = now
            user.has_claimed_trial = True
            user.updated_at = now
            await session.flush()

            plaintext = self.cipher.decrypt(trial.encrypted_payload)
            await record_audit(
                session,
                actor_id=user_id,
                action="TRIAL_CLAIMED",
                target_type="trial",
                target_id=trial.id,
                details={"user_id": user_id},
            )
            return TrialClaimResult(trial=trial, decrypted_config=plaintext)
