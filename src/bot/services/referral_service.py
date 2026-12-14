"""Anti-fraud referral & affiliate commission service."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.config import Settings
from bot.db.engine import DatabaseManager
from bot.db.models import Order, User, WalletTransaction, WalletTxType, utcnow
from bot.services.audit_service import record_audit
from bot.services.wallet_service import apply_balance_delta


@dataclass(slots=True)
class ReferralStats:
    user_id: int
    invited_count: int
    total_commission_toman: int
    commission_percent: int
    referred_by: int | None


async def credit_referral_commission_in_tx(
    session: AsyncSession,
    *,
    is_sqlite: bool,
    buyer: User,
    paid_amount: int,
    reference_type: str,
    reference_id: int,
    commission_percent: int,
) -> tuple[int, int] | None:
    """Atomically credit affiliate bonus to buyer's referrer inside an active purchase transaction.

    Returns `(referrer_id, bonus_amount)` if credited, otherwise `None`.
    """
    if commission_percent <= 0 or paid_amount <= 0:
        return None
    referrer_id = buyer.referred_by
    if referrer_id is None or referrer_id == buyer.id:
        return None

    referrer = await session.get(User, referrer_id)
    if referrer is None or referrer.is_banned:
        return None

    bonus = (paid_amount * commission_percent) // 100
    if bonus <= 0:
        return None

    await apply_balance_delta(
        session,
        is_sqlite=is_sqlite,
        user_id=referrer_id,
        delta=bonus,
        tx_type=WalletTxType.REFERRAL_BONUS,
        description=f"پورسانت زیرمجموعه‌گیری ({commission_percent}%) از خرید کاربر #{buyer.id}",
        reference_type=reference_type,
        reference_id=reference_id,
        actor_id=buyer.id,
        allow_banned=False,
    )
    await record_audit(
        session,
        actor_id=buyer.id,
        action="REFERRAL_COMMISSION_CREDITED",
        target_type="user",
        target_id=referrer_id,
        details={
            "buyer_id": buyer.id,
            "paid_amount": paid_amount,
            "commission_percent": commission_percent,
            "bonus": bonus,
        },
    )
    return referrer_id, bonus


class ReferralService:
    """Manages immutable first-touch referral binding and referral earnings stats."""

    def __init__(self, db: DatabaseManager, settings: Settings) -> None:
        self.db = db
        self.settings = settings

    async def bind_referrer(self, *, user_id: int, referrer_id: int) -> bool:
        """Bind a referrer once for a newly joined user with strict anti-fraud checks.

        Blocks self-referral, circular loops, banned/non-existent referrers, and post-purchase rebinding.
        """
        if user_id <= 0 or referrer_id <= 0 or user_id == referrer_id:
            return False

        async with self.db.write_transaction() as session:
            user = await session.get(User, user_id)
            if user is None or user.is_banned or user.referred_by is not None:
                return False

            # Prevent retroactively attaching a referrer after user already purchased
            prior_orders = (
                await session.scalar(select(func.count(Order.id)).where(Order.user_id == user_id))
                or 0
            )
            if prior_orders > 0:
                return False

            referrer = await session.get(User, referrer_id)
            if referrer is None or referrer.is_banned:
                return False

            # Prevent mutual/circular referral loop (A -> B -> A)
            if referrer.referred_by == user_id:
                return False

            user.referred_by = referrer_id
            user.updated_at = utcnow()
            await record_audit(
                session,
                actor_id=user_id,
                action="REFERRAL_BOUND",
                target_type="user",
                target_id=referrer_id,
                details={"invited_user_id": user_id},
            )
            return True

    async def get_stats(self, user_id: int) -> ReferralStats:
        async with self.db.session() as session:
            user = await session.get(User, user_id)
            invited_count = (
                await session.scalar(
                    select(func.count(User.id)).where(User.referred_by == user_id)
                )
                or 0
            )
            total_bonus = (
                await session.scalar(
                    select(func.coalesce(func.sum(WalletTransaction.amount), 0)).where(
                        WalletTransaction.user_id == user_id,
                        WalletTransaction.tx_type == WalletTxType.REFERRAL_BONUS.value,
                    )
                )
                or 0
            )
            return ReferralStats(
                user_id=user_id,
                invited_count=int(invited_count),
                total_commission_toman=int(total_bonus),
                commission_percent=self.settings.referral_commission_percent,
                referred_by=user.referred_by if user else None,
            )
