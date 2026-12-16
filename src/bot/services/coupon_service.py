"""Discount coupon creation, validation, personal reward generation, and anti-reuse checks."""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import desc, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from bot.config import Settings
from bot.core.exceptions import (
    AuthorizationError,
    CouponError,
    DuplicateSubmissionError,
    NotFoundError,
    ProfileIncompleteError,
    ValidationError,
)
from bot.core.validators import validate_coupon_code
from bot.db.engine import DatabaseManager
from bot.db.models import Coupon, CouponUsage, Product, ProductCategory, User, UserGender, utcnow
from bot.services.audit_service import record_audit


def _as_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


@dataclass(slots=True)
class CouponPreview:
    coupon: Coupon
    unit_price: int
    discount_amount: int
    final_price: int


async def create_personal_reward_coupon_in_tx(
    session: AsyncSession,
    *,
    user_id: int,
    discount_percent: int,
    max_discount_toman: int | None,
    expires_in_hours: int = 168,
) -> Coupon:
    """Create a cryptographically random, single-use personal coupon inside an active transaction."""
    expires_at = utcnow() + timedelta(hours=expires_in_hours)
    for _ in range(10):
        code = f"WIN-{secrets.token_hex(4).upper()}"
        existing = await session.scalar(select(Coupon.id).where(Coupon.code == code))
        if existing is None:
            coupon = Coupon(
                code=code,
                discount_percent=discount_percent,
                max_discount_toman=max_discount_toman,
                max_uses=1,
                used_count=0,
                owner_user_id=user_id,
                category_restriction=None,
                expires_at=expires_at,
                is_active=True,
                created_by=None,
            )
            session.add(coupon)
            await session.flush()
            return coupon
    raise CouponError("خطا در تولید کد تخفیف یکتا. لطفاً دوباره تلاش کنید.")


async def validate_and_price_coupon_in_tx(
    session: AsyncSession,
    *,
    is_sqlite: bool,
    code: str,
    user_id: int,
    product_category: str,
    unit_price: int,
) -> tuple[Coupon, int]:
    """Validate user profile completion + coupon ownership, expiry, limits, category, and prior usage."""
    user = await session.get(User, user_id)
    if (
        user is None
        or user.gender not in {UserGender.MALE.value, UserGender.FEMALE.value}
        or not (user.nickname and user.nickname.strip())
    ):
        raise ProfileIncompleteError()

    normalized = validate_coupon_code(code)
    stmt = select(Coupon).where(Coupon.code == normalized)
    if not is_sqlite:
        stmt = stmt.with_for_update()
    coupon = await session.scalar(stmt)

    if coupon is None or not coupon.is_active:
        raise CouponError("❌ کد تخفیف نامعتبر یا غیرفعال است.")

    if coupon.owner_user_id is not None and coupon.owner_user_id != user_id:
        raise CouponError("⛔ این کد تخفیف اختصاصی است و متعلق به حساب کاربری شما نیست.")

    if coupon.expires_at is not None and _as_utc(coupon.expires_at) <= utcnow():
        raise CouponError("⏳ مهلت استفاده از این کد تخفیف به پایان رسیده است.")

    if coupon.used_count >= coupon.max_uses:
        raise CouponError("⚠️ ظرفیت استفاده از این کد تخفیف تکمیل شده است.")

    if coupon.category_restriction is not None and coupon.category_restriction != product_category:
        raise CouponError("❌ این کد تخفیف برای این دسته‌بندی محصول قابل استفاده نیست.")

    already_used = await session.scalar(
        select(CouponUsage.id).where(
            CouponUsage.coupon_id == coupon.id,
            CouponUsage.user_id == user_id,
        )
    )
    if already_used is not None:
        raise CouponError("⚠️ شما قبلاً از این کد تخفیف استفاده کرده‌اید.")

    discount = (unit_price * int(coupon.discount_percent)) // 100
    if coupon.max_discount_toman is not None:
        discount = min(discount, int(coupon.max_discount_toman))
    discount = max(0, min(discount, unit_price - 1))
    return coupon, discount


class CouponService:
    """Admin coupon management and user coupon preview/listing."""

    def __init__(self, db: DatabaseManager, settings: Settings) -> None:
        self.db = db
        self.settings = settings

    async def create_coupon(
        self,
        *,
        admin_id: int,
        code: str,
        discount_percent: int,
        max_uses: int = 1,
        max_discount_toman: int | None = None,
        owner_user_id: int | None = None,
        category_restriction: ProductCategory | None = None,
        expires_in_hours: int | None = None,
    ) -> Coupon:
        if not self.settings.is_admin(admin_id):
            raise AuthorizationError()

        normalized = validate_coupon_code(code)
        if not (1 <= discount_percent <= 90):
            raise ValidationError("❌ درصد تخفیف باید بین ۱ تا ۹۰ درصد باشد.")
        if max_uses < 1 or max_uses > 100_000:
            raise ValidationError("❌ تعداد دفعات مجاز باید بین ۱ تا ۱۰۰٬۰۰۰ باشد.")
        if max_discount_toman is not None and max_discount_toman < 1_000:
            raise ValidationError("❌ سقف مبلغ تخفیف باید حداقل ۱٬۰۰۰ تومان باشد.")
        if expires_in_hours is not None and (expires_in_hours < 1 or expires_in_hours > 8760):
            raise ValidationError("❌ مدت اعتبار باید بین ۱ تا ۸۷۶۰ ساعت باشد.")

        expires_at = utcnow() + timedelta(hours=expires_in_hours) if expires_in_hours else None

        try:
            async with self.db.write_transaction() as session:
                coupon = Coupon(
                    code=normalized,
                    discount_percent=discount_percent,
                    max_discount_toman=max_discount_toman,
                    max_uses=max_uses,
                    used_count=0,
                    owner_user_id=owner_user_id,
                    category_restriction=category_restriction.value if category_restriction else None,
                    expires_at=expires_at,
                    is_active=True,
                    created_by=admin_id,
                )
                session.add(coupon)
                await session.flush()
                await record_audit(
                    session,
                    actor_id=admin_id,
                    action="COUPON_CREATED",
                    target_type="coupon",
                    target_id=coupon.id,
                    details={
                        "code": normalized,
                        "discount_percent": discount_percent,
                        "max_uses": max_uses,
                        "owner_user_id": owner_user_id,
                    },
                )
                return coupon
        except IntegrityError as exc:
            raise DuplicateSubmissionError("❌ کد تخفیف با این نام قبلاً ثبت شده است.") from exc

    async def preview_coupon(
        self,
        *,
        code: str,
        user_id: int,
        product_id: int,
    ) -> CouponPreview:
        now = utcnow()
        async with self.db.session() as session:
            product = await session.get(Product, product_id)
            if product is None or not product.is_active:
                raise NotFoundError("❌ محصول مورد نظر یافت نشد یا غیرفعال است.")
            if product.available_until is not None and _as_utc(product.available_until) <= now:
                raise NotFoundError("⏳ مهلت فروش این محصول به پایان رسیده است.")

            unit_price = int(product.price_toman)
            if (
                product.sale_price_toman is not None
                and product.sale_ends_at is not None
                and int(product.sale_price_toman) < unit_price
                and _as_utc(product.sale_ends_at) > now
            ):
                unit_price = int(product.sale_price_toman)

            coupon, discount = await validate_and_price_coupon_in_tx(
                session,
                is_sqlite=True,  # read-only preview
                code=code,
                user_id=user_id,
                product_category=product.category,
                unit_price=unit_price,
            )
            return CouponPreview(
                coupon=coupon,
                unit_price=unit_price,
                discount_amount=discount,
                final_price=unit_price - discount,
            )

    async def list_user_active_coupons(self, user_id: int) -> list[Coupon]:
        """List active personal coupons belonging to a user (e.g., won in mini-games)."""
        now = utcnow()
        async with self.db.session() as session:
            rows = list(
                (
                    await session.scalars(
                        select(Coupon)
                        .where(
                            Coupon.owner_user_id == user_id,
                            Coupon.is_active.is_(True),
                            Coupon.used_count < Coupon.max_uses,
                        )
                        .order_by(desc(Coupon.id))
                        .limit(15)
                    )
                ).all()
            )
            return [c for c in rows if c.expires_at is None or _as_utc(c.expires_at) > now]
