"""User management, wallet summaries, ban controls, and admin statistics."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import desc, func, select

from bot.config import Settings
from bot.core.exceptions import (
    AuthorizationError,
    BannedUserError,
    NotFoundError,
    ValidationError,
)
from bot.core.validators import normalize_digits, validate_nickname, validate_text
from bot.db.engine import DatabaseManager
from bot.db.models import (
    CartItem,
    DepositRequest,
    DepositStatus,
    Order,
    OrderStatus,
    Product,
    User,
    UserGender,
    WalletTransaction,
    WalletTxType,
    utcnow,
)
from bot.services.audit_service import record_audit


@dataclass(slots=True)
class WalletSummary:
    user: User
    balance: int
    total_deposited: int
    total_spent: int
    pending_deposits_count: int
    pending_deposits_total: int
    recent_transactions: list[WalletTransaction]


@dataclass(slots=True)
class SystemStats:
    total_users: int
    banned_users: int
    total_wallet_balance: int
    pending_deposits_count: int
    pending_orders_count: int
    completed_orders_count: int
    total_sales_revenue: int


@dataclass(slots=True)
class UserDossier:
    user: User
    wallet: WalletSummary
    referrals_count: int
    recent_orders: list[Order]
    active_cart_lines: list[tuple[str, int]]
    approved_deposits_count: int


class UserService:
    """Handles user registration, profile updates, banning, and wallet summaries."""

    def __init__(self, db: DatabaseManager, settings: Settings) -> None:
        self.db = db
        self.settings = settings

    async def upsert_user(
        self,
        *,
        user_id: int,
        username: str | None,
        full_name: str | None,
    ) -> User:
        """Create or refresh a Telegram user profile atomically."""
        clean_username = username.strip()[:64] if username else None
        clean_name = (full_name or "کاربر").strip()[:255] or "کاربر"

        async with self.db.write_transaction() as session:
            user = await session.get(User, user_id)
            now = utcnow()
            if user is None:
                user = User(
                    id=user_id,
                    username=clean_username,
                    full_name=clean_name,
                    balance=0,
                    is_banned=False,
                    created_at=now,
                    updated_at=now,
                    last_seen_at=now,
                )
                session.add(user)
                await session.flush()
            else:
                user.username = clean_username
                user.full_name = clean_name
                user.last_seen_at = now
                user.updated_at = now
            return user

    async def get_user(self, user_id: int) -> User | None:
        async with self.db.session() as session:
            return await session.get(User, user_id)

    @staticmethod
    def is_profile_complete(user: User) -> bool:
        """Check whether user has selected gender (boy/girl) and set a nickname."""
        return bool(
            user.gender in {UserGender.MALE.value, UserGender.FEMALE.value}
            and user.nickname
            and user.nickname.strip()
        )

    @staticmethod
    def display_name(user: User) -> str:
        """Return user's chosen nickname if set, otherwise Telegram full_name."""
        return user.nickname.strip() if user.nickname and user.nickname.strip() else user.full_name

    @staticmethod
    def gender_label(gender: str | None) -> str:
        if gender == UserGender.MALE.value:
            return "پسر 👦"
        if gender == UserGender.FEMALE.value:
            return "دختر 👧"
        return "تنظیم نشده"

    async def update_profile(
        self,
        *,
        user_id: int,
        gender: UserGender | None = None,
        nickname: str | None = None,
    ) -> User:
        """Validate and persist user's gender (boy/girl) and custom nickname."""
        if gender is None and nickname is None:
            raise ValidationError("❌ حداقل یکی از فیلدهای جنسیت یا نیک‌نیم باید مشخص شود.")
        if gender is not None and not isinstance(gender, UserGender):
            raise ValidationError("❌ جنسیت باید «پسر» یا «دختر» باشد.")
        clean_nickname = validate_nickname(nickname) if nickname is not None else None

        async with self.db.write_transaction() as session:
            user = await session.get(User, user_id)
            if user is None:
                raise NotFoundError("❌ حساب کاربری یافت نشد. ابتدا /start را بزنید.")
            if user.is_banned:
                raise BannedUserError()
            if gender is not None:
                user.gender = gender.value
            if clean_nickname is not None:
                user.nickname = clean_nickname
            user.updated_at = utcnow()
            await record_audit(
                session,
                actor_id=user_id,
                action="USER_PROFILE_UPDATED",
                target_type="user",
                target_id=user_id,
                details={
                    "gender": user.gender,
                    "has_nickname": bool(user.nickname),
                },
            )
            return user

    async def get_wallet_summary(self, user_id: int, *, tx_limit: int = 10) -> WalletSummary:
        """Return detailed balance breakdown and recent ledger transactions for a user."""
        safe_limit = max(1, min(tx_limit, 30))
        async with self.db.session() as session:
            user = await session.get(User, user_id)
            if user is None:
                raise NotFoundError("حساب کاربری شما یافت نشد. لطفاً /start را ارسال کنید.")

            total_deposited = (
                await session.scalar(
                    select(func.coalesce(func.sum(WalletTransaction.amount), 0)).where(
                        WalletTransaction.user_id == user_id,
                        WalletTransaction.tx_type == WalletTxType.DEPOSIT.value,
                    )
                )
                or 0
            )
            total_spent_signed = (
                await session.scalar(
                    select(func.coalesce(func.sum(WalletTransaction.amount), 0)).where(
                        WalletTransaction.user_id == user_id,
                        WalletTransaction.tx_type == WalletTxType.PURCHASE.value,
                    )
                )
                or 0
            )
            pending_count = (
                await session.scalar(
                    select(func.count(DepositRequest.id)).where(
                        DepositRequest.user_id == user_id,
                        DepositRequest.status == DepositStatus.PENDING.value,
                    )
                )
                or 0
            )
            pending_total = (
                await session.scalar(
                    select(func.coalesce(func.sum(DepositRequest.amount), 0)).where(
                        DepositRequest.user_id == user_id,
                        DepositRequest.status == DepositStatus.PENDING.value,
                    )
                )
                or 0
            )
            txs = list(
                (
                    await session.scalars(
                        select(WalletTransaction)
                        .where(WalletTransaction.user_id == user_id)
                        .order_by(desc(WalletTransaction.id))
                        .limit(safe_limit)
                    )
                ).all()
            )
            return WalletSummary(
                user=user,
                balance=int(user.balance),
                total_deposited=int(total_deposited),
                total_spent=abs(int(total_spent_signed)),
                pending_deposits_count=int(pending_count),
                pending_deposits_total=int(pending_total),
                recent_transactions=txs,
            )

    async def set_ban_status(
        self,
        *,
        admin_id: int,
        target_user_id: int,
        is_banned: bool,
        reason: str | None = None,
    ) -> User:
        """Ban or unban a user (admin-only; admins cannot be banned)."""
        if not self.settings.is_admin(admin_id):
            raise AuthorizationError()
        if self.settings.is_admin(target_user_id):
            raise ValidationError("❌ امکان مسدود کردن ادمین سیستم وجود ندارد.")

        clean_reason = (
            validate_text(reason, min_len=2, max_len=240, allow_newlines=False, field_name="دلیل مسدودسازی")
            if reason
            else None
        )

        async with self.db.write_transaction() as session:
            user = await session.get(User, target_user_id)
            if user is None:
                raise NotFoundError("❌ کاربر مورد نظر یافت نشد.")
            user.is_banned = is_banned
            user.ban_reason = clean_reason if is_banned else None
            user.updated_at = utcnow()
            await record_audit(
                session,
                actor_id=admin_id,
                action="USER_BAN" if is_banned else "USER_UNBAN",
                target_type="user",
                target_id=target_user_id,
                details={"reason": clean_reason},
            )
            return user

    async def get_system_stats(self, *, admin_id: int) -> SystemStats:
        """Aggregate high-level bot health and sales metrics for admins."""
        if not self.settings.is_admin(admin_id):
            raise AuthorizationError()
        async with self.db.session() as session:
            total_users = await session.scalar(select(func.count(User.id))) or 0
            banned_users = (
                await session.scalar(select(func.count(User.id)).where(User.is_banned.is_(True)))
                or 0
            )
            total_balance = (
                await session.scalar(select(func.coalesce(func.sum(User.balance), 0))) or 0
            )
            pending_deposits = (
                await session.scalar(
                    select(func.count(DepositRequest.id)).where(
                        DepositRequest.status == DepositStatus.PENDING.value
                    )
                )
                or 0
            )
            pending_orders = (
                await session.scalar(
                    select(func.count(Order.id)).where(
                        Order.status == OrderStatus.PENDING_FULFILLMENT.value
                    )
                )
                or 0
            )
            completed_orders = (
                await session.scalar(
                    select(func.count(Order.id)).where(Order.status == OrderStatus.COMPLETED.value)
                )
                or 0
            )
            total_revenue = (
                await session.scalar(
                    select(func.coalesce(func.sum(Order.final_price_toman), 0)).where(
                        Order.status == OrderStatus.COMPLETED.value
                    )
                )
                or 0
            )
            return SystemStats(
                total_users=int(total_users),
                banned_users=int(banned_users),
                total_wallet_balance=int(total_balance),
                pending_deposits_count=int(pending_deposits),
                pending_orders_count=int(pending_orders),
                completed_orders_count=int(completed_orders),
                total_sales_revenue=int(total_revenue),
            )

    async def get_user_dossier(self, *, admin_id: int, query: str) -> UserDossier:
        """Full superuser lookup of any user's profile, balance, orders, cart, and referrals by ID or @username."""
        if not self.settings.is_admin(admin_id):
            raise AuthorizationError()
        cleaned = normalize_digits(query).strip()
        if not cleaned:
            raise ValidationError("❌ آیدی عددی یا @یوزرنیم کاربر را وارد کنید.")

        async with self.db.session() as session:
            user: User | None = None
            if cleaned.isascii() and cleaned.isdigit():
                user = await session.get(User, int(cleaned))
            else:
                uname = cleaned.lstrip("@").strip().lower()
                user = await session.scalar(
                    select(User).where(func.lower(User.username) == uname).limit(1)
                )
            if user is None:
                raise NotFoundError("❌ کاربری با این آیدی یا یوزرنیم یافت نشد.")

            uid = user.id
            referrals_count = (
                await session.scalar(select(func.count(User.id)).where(User.referred_by == uid)) or 0
            )
            approved_deposits = (
                await session.scalar(
                    select(func.count(DepositRequest.id)).where(
                        DepositRequest.user_id == uid,
                        DepositRequest.status == DepositStatus.APPROVED.value,
                    )
                )
                or 0
            )
            recent_orders = list(
                (
                    await session.scalars(
                        select(Order).where(Order.user_id == uid).order_by(desc(Order.id)).limit(8)
                    )
                ).all()
            )
            cart_rows = (
                await session.execute(
                    select(Product.title, CartItem.quantity)
                    .join(Product, CartItem.product_id == Product.id)
                    .where(CartItem.user_id == uid)
                )
            ).all()
            cart_lines = [(str(title), int(qty)) for title, qty in cart_rows]

        wallet = await self.get_wallet_summary(uid, tx_limit=6)
        return UserDossier(
            user=user,
            wallet=wallet,
            referrals_count=int(referrals_count),
            recent_orders=recent_orders,
            active_cart_lines=cart_lines,
            approved_deposits_count=int(approved_deposits),
        )
