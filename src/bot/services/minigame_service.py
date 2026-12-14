"""Tamper-proof in-chat mini-games (Daily Lucky Wheel & Server-Issued Lucky Dice)."""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.config import Settings
from bot.core.exceptions import (
    BannedUserError,
    CooldownActiveError,
    NotFoundError,
    ValidationError,
)
from bot.db.engine import DatabaseManager
from bot.db.models import (
    DepositRequest,
    DepositStatus,
    MiniGamePlay,
    MiniGameType,
    RewardType,
    User,
    WalletTxType,
    utcnow,
)
from bot.services.audit_service import record_audit
from bot.services.coupon_service import create_personal_reward_coupon_in_tx
from bot.services.wallet_service import apply_balance_delta


def _as_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class WheelSlot:
    weight: int
    label: str
    reward_type: RewardType
    amount: int = 0  # Wallet credit (Toman) OR coupon percent
    max_discount_toman: int | None = None


WHEEL_SLOTS: tuple[WheelSlot, ...] = (
    WheelSlot(weight=30, label="پوچ! فردا دوباره شانس خود را امتحان کنید 🍀", reward_type=RewardType.NONE),
    WheelSlot(weight=25, label="۵٬۰۰۰ تومان اعتبار کیف پول 💰", reward_type=RewardType.WALLET_CREDIT, amount=5_000),
    WheelSlot(weight=15, label="۱۰٬۰۰۰ تومان اعتبار کیف پول 💎", reward_type=RewardType.WALLET_CREDIT, amount=10_000),
    WheelSlot(weight=5, label="جک‌پات! ۲۵٬۰۰۰ تومان اعتبار کیف پول 🏆", reward_type=RewardType.WALLET_CREDIT, amount=25_000),
    WheelSlot(weight=15, label="کد تخفیف ۱۰٪ اختصاصی 🎟️", reward_type=RewardType.COUPON, amount=10, max_discount_toman=50_000),
    WheelSlot(weight=10, label="کد تخفیف ۲۰٪ اختصاصی 🎁", reward_type=RewardType.COUPON, amount=20, max_discount_toman=80_000),
)


@dataclass(slots=True)
class MiniGameResult:
    play: MiniGamePlay
    title: str
    description: str
    new_balance: int
    coupon_code: str | None = None


class MiniGameService:
    """Implements cryptographically secure daily wheel and server-verified dice mini-games."""

    def __init__(self, db: DatabaseManager, settings: Settings) -> None:
        self.db = db
        self.settings = settings
        self._in_flight_dice_users: set[int] = set()

    @staticmethod
    def _choose_wheel_slot() -> WheelSlot:
        """Select a weighted wheel outcome using OS CSPRNG (`secrets.randbelow`)."""
        total_weight = sum(slot.weight for slot in WHEEL_SLOTS)
        roll = secrets.randbelow(total_weight)
        cumulative = 0
        for slot in WHEEL_SLOTS:
            cumulative += slot.weight
            if roll < cumulative:
                return slot
        return WHEEL_SLOTS[0]

    async def _is_cash_reward_unlocked(self, session: AsyncSession, *, user_id: int) -> bool:
        """Prevent multi-account free-config farming: unpaid accounts win discount coupons only."""
        if not self.settings.minigame_require_deposit_for_cash:
            return True
        approved_cnt = (
            await session.scalar(
                select(func.count(DepositRequest.id)).where(
                    DepositRequest.user_id == user_id,
                    DepositRequest.status == DepositStatus.APPROVED.value,
                )
            )
            or 0
        )
        return int(approved_cnt) > 0

    async def _check_cooldown_in_tx(
        self,
        session: AsyncSession,
        *,
        user_id: int,
        game_type: MiniGameType,
        cooldown_hours: int,
    ) -> None:
        last_play = await session.scalar(
            select(MiniGamePlay)
            .where(
                MiniGamePlay.user_id == user_id,
                MiniGamePlay.game_type == game_type.value,
            )
            .order_by(desc(MiniGamePlay.played_at), desc(MiniGamePlay.id))
            .limit(1)
        )
        if last_play is None:
            return
        elapsed = utcnow() - _as_utc(last_play.played_at)
        required = timedelta(hours=cooldown_hours)
        if elapsed < required:
            remaining = int((required - elapsed).total_seconds())
            raise CooldownActiveError(remaining_seconds=max(1, remaining))

    async def get_cooldown_remaining(self, *, user_id: int, game_type: MiniGameType) -> int:
        """Return remaining cooldown seconds (0 if playable right now)."""
        cooldown_hours = (
            self.settings.wheel_cooldown_hours
            if game_type == MiniGameType.LUCKY_WHEEL
            else self.settings.dice_cooldown_hours
        )
        async with self.db.session() as session:
            last_play = await session.scalar(
                select(MiniGamePlay)
                .where(
                    MiniGamePlay.user_id == user_id,
                    MiniGamePlay.game_type == game_type.value,
                )
                .order_by(desc(MiniGamePlay.played_at), desc(MiniGamePlay.id))
                .limit(1)
            )
            if last_play is None:
                return 0
            elapsed = utcnow() - _as_utc(last_play.played_at)
            required = timedelta(hours=cooldown_hours)
            if elapsed >= required:
                return 0
            return max(1, int((required - elapsed).total_seconds()))

    async def play_lucky_wheel(self, *, user_id: int) -> MiniGameResult:
        """Atomically verify cooldown, spin CSPRNG wheel, credit reward/coupon, and log play."""
        async with self.db.write_transaction() as session:
            user = await session.get(User, user_id)
            if user is None:
                raise NotFoundError("❌ حساب کاربری یافت نشد. ابتدا /start را بزنید.")
            if user.is_banned:
                raise BannedUserError()

            await self._check_cooldown_in_tx(
                session,
                user_id=user_id,
                game_type=MiniGameType.LUCKY_WHEEL,
                cooldown_hours=self.settings.wheel_cooldown_hours,
            )

            slot = self._choose_wheel_slot()
            coupon_code: str | None = None
            new_balance = int(user.balance)
            effective_reward_type = slot.reward_type
            effective_reward_amount = slot.amount
            cash_unlocked = await self._is_cash_reward_unlocked(session, user_id=user_id)

            if slot.reward_type == RewardType.WALLET_CREDIT and not cash_unlocked:
                # Anti-free-farming protection: unpaid accounts get a personal discount coupon instead of cash
                effective_reward_type = RewardType.COUPON
                effective_reward_amount = 10
                coupon = await create_personal_reward_coupon_in_tx(
                    session,
                    user_id=user_id,
                    discount_percent=10,
                    max_discount_toman=50_000,
                    expires_in_hours=168,
                )
                coupon_code = coupon.code
                description = (
                    f"🎉 تبریک! برنده کد تخفیف اختصاصی <b>۱۰٪</b> (تا سقف ۵۰٬۰۰۰ تومان) شدید!\n"
                    f"کد شما: <code>{coupon.code}</code>\n"
                    f"ℹ️ <i>جوایز نقدی کیف پول پس از اولین واریز تاییدشده برای حساب شما فعال می‌شوند.</i>"
                )
            elif slot.reward_type == RewardType.WALLET_CREDIT:
                updated_user, _ = await apply_balance_delta(
                    session,
                    is_sqlite=self.db.is_sqlite,
                    user_id=user_id,
                    delta=slot.amount,
                    tx_type=WalletTxType.GAME_REWARD,
                    description=f"جایزه گردونه شانس روزانه ({slot.amount:,} تومان)",
                    reference_type="minigame_wheel",
                    actor_id=user_id,
                )
                new_balance = int(updated_user.balance)
                description = (
                    f"🎉 تبریک! برنده <b>{slot.amount:,} تومان</b> اعتبار کیف پول شدید.\n"
                    f"موجودی فعلی شما: <b>{new_balance:,} تومان</b>"
                )
            elif slot.reward_type == RewardType.COUPON:
                coupon = await create_personal_reward_coupon_in_tx(
                    session,
                    user_id=user_id,
                    discount_percent=slot.amount,
                    max_discount_toman=slot.max_discount_toman,
                    expires_in_hours=168,
                )
                coupon_code = coupon.code
                description = (
                    f"🎉 تبریک! برنده کد تخفیف اختصاصی <b>{slot.amount}%</b> (تا سقف {slot.max_discount_toman:,} تومان) شدید.\n"
                    f"کد شما: <code>{coupon.code}</code>\n"
                    f"⏳ معتبر تا ۷ روز (فقط قابل استفاده برای حساب شما)"
                )
            else:
                description = "😅 این بار پوچ درآمد! فردا دوباره گردونه شانس را بچرخانید."

            play = MiniGamePlay(
                user_id=user_id,
                game_type=MiniGameType.LUCKY_WHEEL.value,
                outcome=slot.label[:64],
                dice_value=None,
                reward_type=effective_reward_type.value,
                reward_amount=effective_reward_amount,
                coupon_code=coupon_code,
            )
            session.add(play)
            await session.flush()

            await record_audit(
                session,
                actor_id=user_id,
                action="MINIGAME_WHEEL_PLAYED",
                target_type="minigame",
                target_id=play.id,
                details={
                    "reward_type": slot.reward_type.value,
                    "reward_amount": slot.amount,
                    "coupon_code": coupon_code,
                },
            )
            return MiniGameResult(
                play=play,
                title="🎡 نتیجه گردونه شانس روزانه",
                description=description,
                new_balance=new_balance,
                coupon_code=coupon_code,
            )

    async def acquire_dice_slot(self, *, user_id: int) -> None:
        """Atomically verify cooldown and lock user against concurrent `send_dice` TOCTOU races."""
        if user_id in self._in_flight_dice_users:
            raise ValidationError("⏳ تاس شما در حال چرخش است؛ لطفاً چند لحظه صبر کنید.")
        self._in_flight_dice_users.add(user_id)
        try:
            await self.assert_dice_available(user_id=user_id)
        except Exception:
            self._in_flight_dice_users.discard(user_id)
            raise

    def release_dice_slot(self, *, user_id: int) -> None:
        """Release the in-flight dice lock for a user."""
        self._in_flight_dice_users.discard(user_id)

    async def assert_dice_available(self, *, user_id: int) -> None:
        """Pre-check cooldown before invoking Telegram `send_dice`."""
        async with self.db.session() as session:
            user = await session.get(User, user_id)
            if user is None:
                raise NotFoundError("❌ حساب کاربری یافت نشد. ابتدا /start را بزنید.")
            if user.is_banned:
                raise BannedUserError()
        remaining = await self.get_cooldown_remaining(
            user_id=user_id, game_type=MiniGameType.LUCKY_DICE
        )
        if remaining > 0:
            raise CooldownActiveError(remaining_seconds=remaining)

    async def resolve_lucky_dice(
        self,
        *,
        user_id: int,
        dice_value: int,
        is_server_issued: bool,
    ) -> MiniGameResult:
        """Atomically settle a Telegram bot-issued dice roll (rejects forwarded/spoofed dice)."""
        if not is_server_issued:
            raise ValidationError("⛔ تاس ارسال‌شده توسط کاربر معتبر نیست. فقط تاس رسمی ربات محاسبه می‌شود.")
        if not isinstance(dice_value, int) or not (1 <= dice_value <= 6):
            raise ValidationError("❌ مقدار تاس نامعتبر است.")

        async with self.db.write_transaction() as session:
            user = await session.get(User, user_id)
            if user is None:
                raise NotFoundError("❌ حساب کاربری یافت نشد.")
            if user.is_banned:
                raise BannedUserError()

            await self._check_cooldown_in_tx(
                session,
                user_id=user_id,
                game_type=MiniGameType.LUCKY_DICE,
                cooldown_hours=self.settings.dice_cooldown_hours,
            )

            coupon_code: str | None = None
            new_balance = int(user.balance)
            cash_unlocked = await self._is_cash_reward_unlocked(session, user_id=user_id)

            if dice_value == 6 and not cash_unlocked:
                reward_amount = 15
                reward_type = RewardType.COUPON
                outcome = "DICE_6_COUPON"
                coupon = await create_personal_reward_coupon_in_tx(
                    session,
                    user_id=user_id,
                    discount_percent=15,
                    max_discount_toman=60_000,
                    expires_in_hours=168,
                )
                coupon_code = coupon.code
                description = (
                    f"🎲 عدد تاس: <b>۶</b> (جک‌پات!)\n"
                    f"🎁 برنده کد تخفیف اختصاصی <b>۱۵٪</b> (تا سقف ۶۰٬۰۰۰ تومان) شدید:\n"
                    f"<code>{coupon.code}</code>\n"
                    f"ℹ️ <i>جوایز نقدی کیف پول پس از اولین واریز تاییدشده برای حساب شما فعال می‌شوند.</i>"
                )
            elif dice_value == 6:
                reward_amount = self.settings.dice_win_reward_toman
                reward_type = RewardType.WALLET_CREDIT
                outcome = "DICE_6_JACKPOT"
                updated_user, _ = await apply_balance_delta(
                    session,
                    is_sqlite=self.db.is_sqlite,
                    user_id=user_id,
                    delta=reward_amount,
                    tx_type=WalletTxType.GAME_REWARD,
                    description=f"جایزه تاس شانس (عدد ۶ — {reward_amount:,} تومان)",
                    reference_type="minigame_dice",
                    actor_id=user_id,
                )
                new_balance = int(updated_user.balance)
                description = (
                    f"🎲 عدد تاس: <b>۶</b> (جک‌پات!)\n"
                    f"🎉 مبلغ <b>{reward_amount:,} تومان</b> به کیف پول شما اضافه شد.\n"
                    f"موجودی فعلی: <b>{new_balance:,} تومان</b>"
                )
            elif dice_value == 5:
                reward_amount = 10
                reward_type = RewardType.COUPON
                outcome = "DICE_5_COUPON"
                coupon = await create_personal_reward_coupon_in_tx(
                    session,
                    user_id=user_id,
                    discount_percent=10,
                    max_discount_toman=50_000,
                    expires_in_hours=168,
                )
                coupon_code = coupon.code
                description = (
                    f"🎲 عدد تاس: <b>۵</b>!\n"
                    f"🎁 برنده کد تخفیف اختصاصی <b>۱۰٪</b> (تا سقف ۵۰٬۰۰۰ تومان) شدید:\n"
                    f"<code>{coupon.code}</code>"
                )
            else:
                reward_amount = 0
                reward_type = RewardType.NONE
                outcome = f"DICE_{dice_value}_MISS"
                description = (
                    f"🎲 عدد تاس: <b>{dice_value}</b>\n"
                    f"متأسفانه فقط اعداد ۵ و ۶ برنده جایزه هستند. فردا دوباره امتحان کنید!"
                )

            play = MiniGamePlay(
                user_id=user_id,
                game_type=MiniGameType.LUCKY_DICE.value,
                outcome=outcome,
                dice_value=dice_value,
                reward_type=reward_type.value,
                reward_amount=reward_amount,
                coupon_code=coupon_code,
            )
            session.add(play)
            await session.flush()

            await record_audit(
                session,
                actor_id=user_id,
                action="MINIGAME_DICE_PLAYED",
                target_type="minigame",
                target_id=play.id,
                details={
                    "dice_value": dice_value,
                    "reward_type": reward_type.value,
                    "reward_amount": reward_amount,
                    "coupon_code": coupon_code,
                },
            )
            return MiniGameResult(
                play=play,
                title="🎲 نتیجه تاس شانس روزانه",
                description=description,
                new_balance=new_balance,
                coupon_code=coupon_code,
            )
