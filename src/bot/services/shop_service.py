"""VPN & Premium Accounts shop service with encrypted inventory, numeric manual capacity, timers, and refunds."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import desc, func, select, update

from bot.config import Settings
from bot.core.crypto import PayloadCipher
from bot.core.exceptions import (
    AuthorizationError,
    BannedUserError,
    NotFoundError,
    OutOfStockError,
    PriceChangedError,
    StateTransitionError,
    ValidationError,
)
from bot.core.validators import validate_email, validate_text
from bot.db.engine import DatabaseManager
from bot.db.models import (
    CouponUsage,
    DeliveryMode,
    InventoryItem,
    InventoryStatus,
    Order,
    OrderStatus,
    Product,
    ProductCategory,
    User,
    WalletTxType,
    utcnow,
)
from bot.db.seed import DEFAULT_PREMIUM_PACK
from bot.services.audit_service import record_audit
from bot.services.coupon_service import validate_and_price_coupon_in_tx
from bot.services.referral_service import (
    clawback_referral_commission_in_tx,
    credit_referral_commission_in_tx,
)
from bot.services.wallet_service import apply_balance_delta

_UNSET: Any = object()


def _as_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def effective_unit_price(product: Product, *, now: datetime | None = None) -> tuple[int, bool]:
    """Return (active_unit_price, is_on_timed_sale). Automatically reverts when sale timer expires."""
    current = now or utcnow()
    base_price = int(product.price_toman)
    if (
        product.sale_price_toman is not None
        and product.sale_ends_at is not None
        and int(product.sale_price_toman) < base_price
        and _as_utc(product.sale_ends_at) > current
    ):
        return int(product.sale_price_toman), True
    return base_price, False


def is_product_available_now(product: Product, *, now: datetime | None = None) -> bool:
    """Check both active flag and optional availability countdown timer."""
    if not product.is_active:
        return False
    if product.available_until is None:
        return True
    current = now or utcnow()
    return _as_utc(product.available_until) > current


@dataclass(slots=True)
class ProductWithStock:
    product: Product
    available_stock: int

    @property
    def manual_stock(self) -> int | None:
        return self.product.manual_stock

    @property
    def effective_price(self) -> int:
        return effective_unit_price(self.product)[0]

    @property
    def is_on_sale(self) -> bool:
        return effective_unit_price(self.product)[1]

    @property
    def is_purchasable(self) -> bool:
        if not is_product_available_now(self.product):
            return False
        mode = DeliveryMode(self.product.delivery_mode)
        if mode == DeliveryMode.AUTO_STOCK:
            return self.available_stock > 0
        if mode == DeliveryMode.MANUAL:
            return self.product.manual_stock is None or int(self.product.manual_stock) > 0
        return (
            self.available_stock > 0
            or self.product.manual_stock is None
            or int(self.product.manual_stock) > 0
        )


@dataclass(slots=True)
class AddInventoryResult:
    product: Product
    added_count: int
    skipped_duplicates: int


@dataclass(slots=True)
class CheckoutPreview:
    product: Product
    available_stock: int
    expected_delivery_mode: DeliveryMode
    current_balance: int
    unit_price: int
    discount_amount: int
    final_price: int
    has_sufficient_balance: bool
    shortfall: int
    coupon_code: str | None
    base_price: int = 0
    is_on_sale: bool = False
    sale_ends_at: datetime | None = None
    available_until: datetime | None = None
    manual_stock: int | None = None
    coupon_expires_at: datetime | None = None


@dataclass(slots=True)
class PurchaseResult:
    order: Order
    delivered_plaintext: str | None
    balance_before: int
    balance_after: int
    referral_payout: tuple[int, int] | None = None


@dataclass(slots=True)
class OrderDetail:
    order: Order
    delivered_plaintext: str | None


@dataclass(slots=True)
class FulfillResult:
    order: Order
    delivered_plaintext: str


@dataclass(slots=True)
class RefundResult:
    order: Order
    balance_before: int
    balance_after: int


class ShopService:
    """Manages VPN & Premium products, encrypted inventory, numeric manual capacity, timers, and refunds."""

    def __init__(
        self,
        db: DatabaseManager,
        settings: Settings,
        cipher: PayloadCipher,
    ) -> None:
        self.db = db
        self.settings = settings
        self.cipher = cipher

    async def create_product(
        self,
        *,
        admin_id: int,
        category: ProductCategory,
        title: str,
        description: str,
        price_toman: int,
        delivery_mode: DeliveryMode = DeliveryMode.AUTO_OR_MANUAL,
        duration_days: int | None = None,
        traffic_gb: int | None = None,
        manual_stock: int | None = None,
        available_until: datetime | None = None,
        sale_price_toman: int | None = None,
        sale_ends_at: datetime | None = None,
        sort_order: int = 100,
    ) -> Product:
        if not self.settings.is_admin(admin_id):
            raise AuthorizationError()

        clean_title = validate_text(title, min_len=2, max_len=150, allow_newlines=False, field_name="عنوان محصول")
        clean_desc = validate_text(description, min_len=1, max_len=1000, allow_newlines=True, field_name="توضیحات محصول")
        if isinstance(price_toman, bool) or not isinstance(price_toman, int) or price_toman < 1_000 or price_toman > 500_000_000:
            raise ValidationError("❌ قیمت محصول باید بین ۱٬۰۰۰ تا ۵۰۰٬۰۰۰٬۰۰۰ تومان باشد.")
        if duration_days is not None and (isinstance(duration_days, bool) or not isinstance(duration_days, int) or duration_days < 1 or duration_days > 3650):
            raise ValidationError("❌ مدت اعتبار محصول نامعتبر است.")
        if traffic_gb is not None and (isinstance(traffic_gb, bool) or not isinstance(traffic_gb, int) or traffic_gb < 1 or traffic_gb > 100_000):
            raise ValidationError("❌ حجم محصول نامعتبر است.")
        if manual_stock is not None and (isinstance(manual_stock, bool) or not isinstance(manual_stock, int) or manual_stock < 0 or manual_stock > 1_000_000):
            raise ValidationError("❌ ظرفیت عددی دستی باید بین ۰ تا ۱٬۰۰۰٬۰۰۰ عدد باشد.")

        now = utcnow()
        clean_avail_until = _as_utc(available_until) if available_until is not None else None
        if clean_avail_until is not None and clean_avail_until <= now:
            raise ValidationError("❌ زمان پایان موجودی محصول باید در آینده باشد.")

        clean_sale_ends = _as_utc(sale_ends_at) if sale_ends_at is not None else None
        if (sale_price_toman is None) != (clean_sale_ends is None):
            raise ValidationError("❌ برای تخفیف تایمردار باید هم قیمت تخفیف‌خورده و هم زمان پایان مشخص شود.")
        if sale_price_toman is not None and clean_sale_ends is not None:
            if isinstance(sale_price_toman, bool) or not isinstance(sale_price_toman, int) or sale_price_toman < 1_000 or sale_price_toman >= price_toman:
                raise ValidationError("❌ قیمت تخفیف‌خورده باید حداقل ۱٬۰۰۰ تومان و کمتر از قیمت اصلی محصول باشد.")
            if clean_sale_ends <= now:
                raise ValidationError("❌ زمان پایان تخفیف تایمردار باید در آینده باشد.")

        async with self.db.write_transaction() as session:
            product = Product(
                category=category.value,
                title=clean_title,
                description=clean_desc,
                price_toman=price_toman,
                sale_price_toman=sale_price_toman,
                sale_ends_at=clean_sale_ends,
                available_until=clean_avail_until,
                manual_stock=manual_stock,
                duration_days=duration_days,
                traffic_gb=traffic_gb,
                delivery_mode=delivery_mode.value,
                is_active=True,
                sort_order=sort_order,
            )
            session.add(product)
            await session.flush()
            await record_audit(
                session,
                actor_id=admin_id,
                action="PRODUCT_CREATED",
                target_type="product",
                target_id=product.id,
                details={
                    "category": category.value,
                    "price_toman": price_toman,
                    "manual_stock": manual_stock,
                    "delivery_mode": delivery_mode.value,
                },
            )
            return product

    async def seed_default_premium_pack(self, *, admin_id: int) -> int:
        """Admin-only idempotent helper to add Gemini Pro, ChatGPT Plus, Canva Pro, Muse, and Grok if missing."""
        if not self.settings.is_admin(admin_id):
            raise AuthorizationError()

        async with self.db.write_transaction() as session:
            existing_products = list(
                (
                    await session.scalars(
                        select(Product).where(Product.category == ProductCategory.PREMIUM.value)
                    )
                ).all()
            )
            # Cleanly normalize legacy "Muse Pro" title to plain "Muse"
            for prod in existing_products:
                if prod.title == "اشتراک Muse Pro (یک‌ماهه — روی ایمیل شما)":
                    prod.title = "اشتراک Muse (یک‌ماهه — روی ایمیل شما)"
                    prod.updated_at = utcnow()

            existing_titles = {prod.title for prod in existing_products}
            added = 0
            for item in DEFAULT_PREMIUM_PACK:
                title = str(item["title"])
                if title in existing_titles:
                    continue
                session.add(
                    Product(
                        category=ProductCategory.PREMIUM.value,
                        title=title,
                        description=str(item["description"]),
                        price_toman=int(item["price_toman"]),
                        duration_days=int(item["duration_days"]),
                        traffic_gb=None,
                        manual_stock=int(item["manual_stock"]),
                        delivery_mode=str(item["delivery_mode"]),
                        is_active=True,
                        sort_order=int(item["sort_order"]),
                    )
                )
                added += 1
            await session.flush()
            await record_audit(
                session,
                actor_id=admin_id,
                action="PREMIUM_PACK_SEEDED",
                target_type="product",
                target_id="premium_pack",
                details={"added_count": added},
            )
            return added

    async def adjust_manual_stock(
        self,
        *,
        admin_id: int,
        product_id: int,
        delta: int,
    ) -> Product:
        """Atomically increment or decrement a product's numeric manual_stock count (admin-only)."""
        if not self.settings.is_admin(admin_id):
            raise AuthorizationError()
        if product_id <= 0:
            raise NotFoundError("❌ محصول یافت نشد.")
        if isinstance(delta, bool) or not isinstance(delta, int) or delta == 0:
            raise ValidationError("❌ مقدار تغییر موجودی عددی نامعتبر است.")

        async with self.db.write_transaction() as session:
            prod_stmt = select(Product).where(Product.id == product_id)
            if not self.db.is_sqlite:
                prod_stmt = prod_stmt.with_for_update()
            product = await session.scalar(prod_stmt)
            if product is None:
                raise NotFoundError("❌ محصول یافت نشد.")

            current = int(product.manual_stock) if product.manual_stock is not None else 0
            new_val = max(0, min(1_000_000, current + delta))
            product.manual_stock = new_val
            product.updated_at = utcnow()

            await record_audit(
                session,
                actor_id=admin_id,
                action="PRODUCT_MANUAL_STOCK_ADJUSTED",
                target_type="product",
                target_id=product.id,
                details={"before": current, "delta": delta, "after": new_val},
            )
            return product

    async def get_product(self, product_id: int) -> ProductWithStock:
        """Fetch a single product along with its available encrypted stock count."""
        if product_id <= 0:
            raise NotFoundError("❌ محصول یافت نشد.")
        async with self.db.session() as session:
            product = await session.get(Product, product_id)
            if product is None:
                raise NotFoundError("❌ محصول یافت نشد.")
            stock = (
                await session.scalar(
                    select(func.count(InventoryItem.id)).where(
                        InventoryItem.product_id == product_id,
                        InventoryItem.status == InventoryStatus.AVAILABLE.value,
                    )
                )
                or 0
            )
            return ProductWithStock(product=product, available_stock=int(stock))

    async def update_product(
        self,
        *,
        admin_id: int,
        product_id: int,
        title: str | Any = _UNSET,
        description: str | Any = _UNSET,
        price_toman: int | Any = _UNSET,
        duration_days: int | None | Any = _UNSET,
        traffic_gb: int | None | Any = _UNSET,
        delivery_mode: DeliveryMode | Any = _UNSET,
        is_active: bool | Any = _UNSET,
        manual_stock: int | None | Any = _UNSET,
        available_until: datetime | None | Any = _UNSET,
        sale_price_toman: int | None | Any = _UNSET,
        sale_ends_at: datetime | None | Any = _UNSET,
    ) -> Product:
        """Update any combination of fields (including numeric manual stock & timers) on a product."""
        if not self.settings.is_admin(admin_id):
            raise AuthorizationError()
        if product_id <= 0:
            raise NotFoundError("❌ محصول یافت نشد.")

        changed: dict[str, Any] = {}
        clean_title = _UNSET
        if title is not _UNSET:
            clean_title = validate_text(
                title, min_len=2, max_len=150, allow_newlines=False, field_name="عنوان محصول"
            )
            changed["title"] = clean_title
        clean_desc = _UNSET
        if description is not _UNSET:
            clean_desc = validate_text(
                description, min_len=1, max_len=1000, allow_newlines=True, field_name="توضیحات محصول"
            )
            changed["description_len"] = len(clean_desc)
        if price_toman is not _UNSET:
            if isinstance(price_toman, bool) or not isinstance(price_toman, int) or price_toman < 1_000 or price_toman > 500_000_000:
                raise ValidationError("❌ قیمت محصول باید بین ۱٬۰۰۰ تا ۵۰۰٬۰۰۰٬۰۰۰ تومان باشد.")
            changed["price_toman"] = price_toman
        if duration_days is not _UNSET:
            if duration_days is not None and (isinstance(duration_days, bool) or not isinstance(duration_days, int) or duration_days < 1 or duration_days > 3650):
                raise ValidationError("❌ مدت اعتبار باید بین ۱ تا ۳۶۵۰ روز (یا ۰ برای نامحدود) باشد.")
            changed["duration_days"] = duration_days
        if traffic_gb is not _UNSET:
            if traffic_gb is not None and (isinstance(traffic_gb, bool) or not isinstance(traffic_gb, int) or traffic_gb < 1 or traffic_gb > 100_000):
                raise ValidationError("❌ حجم ترافیک باید بین ۱ تا ۱۰۰٬۰۰۰ گیگابایت (یا ۰ برای نامحدود) باشد.")
            changed["traffic_gb"] = traffic_gb
        if delivery_mode is not _UNSET:
            if not isinstance(delivery_mode, DeliveryMode):
                raise ValidationError("❌ نوع تحویل نامعتبر است.")
            changed["delivery_mode"] = delivery_mode.value
        if is_active is not _UNSET:
            changed["is_active"] = bool(is_active)
        if manual_stock is not _UNSET:
            if manual_stock is not None and (isinstance(manual_stock, bool) or not isinstance(manual_stock, int) or manual_stock < 0 or manual_stock > 1_000_000):
                raise ValidationError("❌ ظرفیت عددی دستی باید بین ۰ تا ۱٬۰۰۰٬۰۰۰ عدد (یا نامحدود) باشد.")
            changed["manual_stock"] = manual_stock

        now = utcnow()
        clean_avail_until: Any = _UNSET
        if available_until is not _UNSET:
            if available_until is None:
                clean_avail_until = None
                changed["available_until"] = None
            else:
                dt_avail = _as_utc(available_until)
                if dt_avail <= now:
                    raise ValidationError("❌ زمان پایان موجودی محصول باید در آینده باشد.")
                clean_avail_until = dt_avail
                changed["available_until"] = dt_avail.isoformat()

        sale_touched = sale_price_toman is not _UNSET or sale_ends_at is not _UNSET
        clean_sale_price: Any = _UNSET
        clean_sale_ends: Any = _UNSET
        if sale_touched:
            if sale_price_toman is None or sale_ends_at is None:
                # Clearing flash sale clears both columns cleanly
                clean_sale_price = None
                clean_sale_ends = None
                changed["sale_cleared"] = True
            else:
                if sale_price_toman is _UNSET or sale_ends_at is _UNSET:
                    raise ValidationError("❌ برای ثبت تخفیف تایمردار هم قیمت تخفیف‌خورده و هم زمان پایان لازم است.")
                if isinstance(sale_price_toman, bool) or not isinstance(sale_price_toman, int) or sale_price_toman < 1_000:
                    raise ValidationError("❌ قیمت تخفیف‌خورده باید حداقل ۱٬۰۰۰ تومان باشد.")
                dt_sale = _as_utc(sale_ends_at)
                if dt_sale <= now:
                    raise ValidationError("❌ زمان پایان تخفیف تایمردار باید در آینده باشد.")
                clean_sale_price = sale_price_toman
                clean_sale_ends = dt_sale
                changed["sale_price_toman"] = sale_price_toman
                changed["sale_ends_at"] = dt_sale.isoformat()

        if not changed:
            raise ValidationError("❌ هیچ تغییری برای اعمال ارسال نشده است.")

        async with self.db.write_transaction() as session:
            product = await session.get(Product, product_id)
            if product is None:
                raise NotFoundError("❌ محصول یافت نشد.")

            target_base_price = int(price_toman) if price_toman is not _UNSET else int(product.price_toman)
            if clean_sale_price is not _UNSET and clean_sale_price is not None and clean_sale_price >= target_base_price:
                raise ValidationError(
                    f"❌ قیمت تخفیف‌خورده ({clean_sale_price:,} ت) باید کمتر از قیمت اصلی محصول ({target_base_price:,} ت) باشد."
                )

            if clean_title is not _UNSET:
                product.title = clean_title
            if clean_desc is not _UNSET:
                product.description = clean_desc
            if price_toman is not _UNSET:
                product.price_toman = price_toman
                # Clear stale flash sale if new base price dropped at or below old sale price
                if not sale_touched and product.sale_price_toman is not None and int(product.sale_price_toman) >= price_toman:
                    product.sale_price_toman = None
                    product.sale_ends_at = None
            if duration_days is not _UNSET:
                product.duration_days = duration_days
            if traffic_gb is not _UNSET:
                product.traffic_gb = traffic_gb
            if delivery_mode is not _UNSET:
                product.delivery_mode = delivery_mode.value
            if is_active is not _UNSET:
                product.is_active = bool(is_active)
            if manual_stock is not _UNSET:
                product.manual_stock = manual_stock
            if clean_avail_until is not _UNSET:
                product.available_until = clean_avail_until
            if sale_touched:
                product.sale_price_toman = clean_sale_price
                product.sale_ends_at = clean_sale_ends
            product.updated_at = utcnow()

            await record_audit(
                session,
                actor_id=admin_id,
                action="PRODUCT_UPDATED",
                target_type="product",
                target_id=product.id,
                details=changed,
            )
            return product

    async def disable_available_stock(
        self,
        *,
        admin_id: int,
        product_id: int,
    ) -> int:
        """Disable all currently unsold stock items for a product so admin can replace VPN/Gemini configs."""
        if not self.settings.is_admin(admin_id):
            raise AuthorizationError()
        if product_id <= 0:
            raise NotFoundError("❌ محصول یافت نشد.")

        async with self.db.write_transaction() as session:
            product = await session.get(Product, product_id)
            if product is None:
                raise NotFoundError("❌ محصول یافت نشد.")
            res = await session.execute(
                update(InventoryItem)
                .where(
                    InventoryItem.product_id == product_id,
                    InventoryItem.status == InventoryStatus.AVAILABLE.value,
                )
                .values(status=InventoryStatus.DISABLED.value)
            )
            disabled_count = int(res.rowcount or 0)
            await record_audit(
                session,
                actor_id=admin_id,
                action="INVENTORY_CLEARED",
                target_type="product",
                target_id=product.id,
                details={"disabled_count": disabled_count},
            )
            return disabled_count

    async def update_product_price(
        self,
        *,
        admin_id: int,
        product_id: int,
        new_price_toman: int,
    ) -> Product:
        if not self.settings.is_admin(admin_id):
            raise AuthorizationError()
        if not isinstance(new_price_toman, int) or new_price_toman < 1_000 or new_price_toman > 500_000_000:
            raise ValidationError("❌ قیمت جدید نامعتبر است.")

        async with self.db.write_transaction() as session:
            product = await session.get(Product, product_id)
            if product is None:
                raise NotFoundError("❌ محصول یافت نشد.")
            old_price = int(product.price_toman)
            product.price_toman = new_price_toman
            if product.sale_price_toman is not None and int(product.sale_price_toman) >= new_price_toman:
                product.sale_price_toman = None
                product.sale_ends_at = None
            product.updated_at = utcnow()
            await record_audit(
                session,
                actor_id=admin_id,
                action="PRODUCT_PRICE_UPDATED",
                target_type="product",
                target_id=product.id,
                details={"old_price": old_price, "new_price": new_price_toman},
            )
            return product

    async def toggle_product_active(
        self,
        *,
        admin_id: int,
        product_id: int,
        is_active: bool,
    ) -> Product:
        if not self.settings.is_admin(admin_id):
            raise AuthorizationError()
        async with self.db.write_transaction() as session:
            product = await session.get(Product, product_id)
            if product is None:
                raise NotFoundError("❌ محصول یافت نشد.")
            product.is_active = is_active
            product.updated_at = utcnow()
            await record_audit(
                session,
                actor_id=admin_id,
                action="PRODUCT_TOGGLED",
                target_type="product",
                target_id=product.id,
                details={"is_active": is_active},
            )
            return product

    async def add_inventory_items(
        self,
        *,
        admin_id: int,
        product_id: int,
        raw_payloads: list[str],
    ) -> AddInventoryResult:
        """Encrypt and insert one or more VPN configs or Gemini accounts into inventory."""
        if not self.settings.is_admin(admin_id):
            raise AuthorizationError()
        if not raw_payloads or len(raw_payloads) > 200:
            raise ValidationError("❌ تعداد آیتم‌های ارسالی باید بین ۱ تا ۲۰۰ مورد باشد.")

        cleaned_items: list[str] = []
        for raw in raw_payloads:
            cleaned = validate_text(raw, min_len=3, max_len=3000, allow_newlines=True, field_name="محتوای انبار")
            cleaned_items.append(cleaned)

        async with self.db.write_transaction() as session:
            product = await session.get(Product, product_id)
            if product is None:
                raise NotFoundError("❌ محصول مورد نظر یافت نشد.")

            existing_hashes = set(
                (
                    await session.scalars(
                        select(InventoryItem.payload_hash).where(
                            InventoryItem.product_id == product_id,
                            InventoryItem.status == InventoryStatus.AVAILABLE.value,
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
                encrypted = self.cipher.encrypt(plaintext)
                session.add(
                    InventoryItem(
                        product_id=product_id,
                        encrypted_payload=encrypted,
                        payload_hash=p_hash,
                        status=InventoryStatus.AVAILABLE.value,
                        added_by=admin_id,
                    )
                )
                existing_hashes.add(p_hash)
                added += 1

            await session.flush()
            await record_audit(
                session,
                actor_id=admin_id,
                action="INVENTORY_ADDED",
                target_type="product",
                target_id=product_id,
                details={"added_count": added, "skipped_duplicates": skipped},
            )
            return AddInventoryResult(product=product, added_count=added, skipped_duplicates=skipped)

    async def list_products(
        self,
        *,
        category: ProductCategory | None = None,
        active_only: bool = True,
    ) -> list[ProductWithStock]:
        """List products with real-time available stock counts (filtering expired availability timers when active_only)."""
        now = utcnow()
        async with self.db.session() as session:
            stmt = select(Product)
            if category is not None:
                stmt = stmt.where(Product.category == category.value)
            if active_only:
                stmt = stmt.where(Product.is_active.is_(True))
            stmt = stmt.order_by(Product.sort_order.asc(), Product.id.asc())

            products = list((await session.scalars(stmt)).all())
            if active_only:
                products = [p for p in products if is_product_available_now(p, now=now)]
            if not products:
                return []

            product_ids = [p.id for p in products]
            stock_rows = (
                await session.execute(
                    select(InventoryItem.product_id, func.count(InventoryItem.id))
                    .where(
                        InventoryItem.product_id.in_(product_ids),
                        InventoryItem.status == InventoryStatus.AVAILABLE.value,
                    )
                    .group_by(InventoryItem.product_id)
                )
            ).all()
            stock_map = {int(pid): int(cnt) for pid, cnt in stock_rows}
            return [
                ProductWithStock(product=p, available_stock=stock_map.get(p.id, 0))
                for p in products
            ]

    async def get_checkout_preview(
        self,
        *,
        user_id: int,
        product_id: int,
        coupon_code: str | None = None,
    ) -> CheckoutPreview:
        """Compute exact price, flash-sale timer, availability timer, manual capacity, discount, and balance."""
        now = utcnow()
        async with self.db.session() as session:
            user = await session.get(User, user_id)
            if user is None:
                raise NotFoundError("❌ حساب کاربری یافت نشد. ابتدا /start را بزنید.")
            if user.is_banned:
                raise BannedUserError()

            product = await session.get(Product, product_id)
            if product is None or not product.is_active:
                raise NotFoundError("❌ محصول مورد نظر یافت نشد یا غیرفعال شده است.")
            if not is_product_available_now(product, now=now):
                raise OutOfStockError("⏳ مهلت فروش این محصول به پایان رسیده است.")

            stock_count = (
                await session.scalar(
                    select(func.count(InventoryItem.id)).where(
                        InventoryItem.product_id == product_id,
                        InventoryItem.status == InventoryStatus.AVAILABLE.value,
                    )
                )
                or 0
            )

            mode = DeliveryMode(product.delivery_mode)
            if mode == DeliveryMode.AUTO_STOCK and stock_count == 0:
                raise OutOfStockError("❌ متأسفانه موجودی این محصول در حال حاضر به اتمام رسیده است.")
            expected_mode = (
                DeliveryMode.AUTO_STOCK
                if mode == DeliveryMode.AUTO_STOCK or (mode == DeliveryMode.AUTO_OR_MANUAL and stock_count > 0)
                else DeliveryMode.MANUAL
            )
            if (
                expected_mode == DeliveryMode.MANUAL
                and product.manual_stock is not None
                and int(product.manual_stock) <= 0
            ):
                raise OutOfStockError(
                    "❌ ظرفیت موجود این محصول (فعالسازی روی ایمیل) به پایان رسیده است."
                )

            base_price = int(product.price_toman)
            unit_price, is_on_sale = effective_unit_price(product, now=now)
            discount = 0
            applied_code: str | None = None
            coupon_expires_at: datetime | None = None
            if coupon_code:
                coupon, discount = await validate_and_price_coupon_in_tx(
                    session,
                    is_sqlite=True,
                    code=coupon_code,
                    user_id=user_id,
                    product_category=product.category,
                    unit_price=unit_price,
                )
                applied_code = coupon.code
                coupon_expires_at = coupon.expires_at

            final_price = unit_price - discount
            current_balance = int(user.balance)
            shortfall = max(0, final_price - current_balance)

            return CheckoutPreview(
                product=product,
                available_stock=int(stock_count),
                expected_delivery_mode=expected_mode,
                current_balance=current_balance,
                unit_price=unit_price,
                discount_amount=discount,
                final_price=final_price,
                has_sufficient_balance=current_balance >= final_price,
                shortfall=shortfall,
                coupon_code=applied_code,
                base_price=base_price,
                is_on_sale=is_on_sale,
                sale_ends_at=product.sale_ends_at if is_on_sale else None,
                available_until=product.available_until,
                manual_stock=product.manual_stock,
                coupon_expires_at=coupon_expires_at,
            )

    async def purchase_product(
        self,
        *,
        user_id: int,
        product_id: int,
        coupon_code: str | None = None,
        customer_note: str | None = None,
        buyer_email: str | None = None,
        expected_final_price: int | None = None,
    ) -> PurchaseResult:
        """Atomically verify balance, email, timers, manual capacity, price consistency, coupon, and stock."""
        if product_id <= 0:
            raise NotFoundError("❌ این محصول در دسترس نیست یا غیرفعال شده است.")
        clean_note = (
            validate_text(customer_note, min_len=1, max_len=280, allow_newlines=False, field_name="توضیحات سفارش")
            if customer_note
            else None
        )
        explicit_email = validate_email(buyer_email) if buyer_email is not None else None

        async with self.db.write_transaction() as session:
            user_stmt = select(User).where(User.id == user_id)
            if not self.db.is_sqlite:
                user_stmt = user_stmt.with_for_update()
            user = await session.scalar(user_stmt)
            if user is None:
                raise NotFoundError("❌ حساب کاربری یافت نشد. ابتدا /start را بزنید.")
            if user.is_banned:
                raise BannedUserError()

            resolved_email = explicit_email or user.email
            if self.settings.require_buyer_email_on_purchase and not resolved_email:
                raise ValidationError(
                    "📧 وارد کردن ایمیل معتبر پیش از تکمیل خرید الزامی است (مثلاً: example@gmail.com)."
                )
            if explicit_email and user.email != explicit_email:
                user.email = explicit_email

            prod_stmt = select(Product).where(Product.id == product_id)
            if not self.db.is_sqlite:
                prod_stmt = prod_stmt.with_for_update()
            product = await session.scalar(prod_stmt)
            if product is None or not product.is_active:
                raise NotFoundError("❌ این محصول در دسترس نیست یا غیرفعال شده است.")

            now = utcnow()
            if not is_product_available_now(product, now=now):
                raise OutOfStockError("⏳ مهلت فروش این محصول به پایان رسیده است.")

            mode = DeliveryMode(product.delivery_mode)
            claimed_item: InventoryItem | None = None
            delivery_mode_used = DeliveryMode.MANUAL

            if mode in (DeliveryMode.AUTO_STOCK, DeliveryMode.AUTO_OR_MANUAL):
                inv_stmt = (
                    select(InventoryItem)
                    .where(
                        InventoryItem.product_id == product.id,
                        InventoryItem.status == InventoryStatus.AVAILABLE.value,
                    )
                    .order_by(InventoryItem.id.asc())
                    .limit(1)
                )
                if not self.db.is_sqlite:
                    inv_stmt = inv_stmt.with_for_update(skip_locked=True)
                claimed_item = await session.scalar(inv_stmt)

                if claimed_item is not None:
                    delivery_mode_used = DeliveryMode.AUTO_STOCK
                elif mode == DeliveryMode.AUTO_STOCK:
                    raise OutOfStockError("❌ موجودی این محصول تمام شده است. لطفاً بعداً تلاش کنید.")
                else:
                    delivery_mode_used = DeliveryMode.MANUAL

            if delivery_mode_used == DeliveryMode.MANUAL and product.manual_stock is not None:
                if int(product.manual_stock) <= 0:
                    raise OutOfStockError(
                        "❌ ظرفیت موجود این محصول (فعالسازی روی ایمیل) به پایان رسیده است."
                    )

            unit_price, _ = effective_unit_price(product, now=now)
            discount = 0
            coupon = None
            if coupon_code:
                coupon, discount = await validate_and_price_coupon_in_tx(
                    session,
                    is_sqlite=self.db.is_sqlite,
                    code=coupon_code,
                    user_id=user_id,
                    product_category=product.category,
                    unit_price=unit_price,
                )

            final_price = unit_price - discount
            if expected_final_price is not None and final_price != expected_final_price:
                raise PriceChangedError(expected_price=expected_final_price, actual_price=final_price)

            # Deduct wallet balance atomically (raises InsufficientBalanceError and rolls back all if short)
            _, tx = await apply_balance_delta(
                session,
                is_sqlite=self.db.is_sqlite,
                user_id=user_id,
                delta=-final_price,
                tx_type=WalletTxType.PURCHASE,
                description=f"خرید {product.title}",
                reference_type="product",
                reference_id=product.id,
                actor_id=user_id,
            )

            # Atomically reserve numeric manual capacity slot for email-activated items
            if delivery_mode_used == DeliveryMode.MANUAL and product.manual_stock is not None:
                product.manual_stock = int(product.manual_stock) - 1
                product.updated_at = now

            order = Order(
                user_id=user_id,
                product_id=product.id,
                product_category=product.category,
                product_title_snapshot=product.title,
                unit_price_toman=unit_price,
                discount_amount=discount,
                final_price_toman=final_price,
                coupon_id=coupon.id if coupon else None,
                delivery_mode_used=delivery_mode_used.value,
                status=(
                    OrderStatus.COMPLETED.value
                    if claimed_item is not None
                    else OrderStatus.PENDING_FULFILLMENT.value
                ),
                encrypted_delivery_payload=(
                    claimed_item.encrypted_payload if claimed_item is not None else None
                ),
                buyer_email=resolved_email,
                customer_note=clean_note,
                fulfilled_at=now if claimed_item is not None else None,
            )
            session.add(order)
            await session.flush()

            # Update ledger reference to exact order ID
            tx.reference_type = "order"
            tx.reference_id = order.id

            if coupon is not None:
                coupon.used_count += 1
                session.add(
                    CouponUsage(
                        coupon_id=coupon.id,
                        user_id=user_id,
                        order_id=order.id,
                        discount_amount=discount,
                    )
                )

            delivered_plaintext: str | None = None
            if claimed_item is not None:
                claimed_item.status = InventoryStatus.SOLD.value
                claimed_item.order_id = order.id
                claimed_item.sold_at = now
                delivered_plaintext = self.cipher.decrypt(claimed_item.encrypted_payload)

            referral_payout = None
            if order.status == OrderStatus.COMPLETED.value:
                referral_payout = await credit_referral_commission_in_tx(
                    session,
                    is_sqlite=self.db.is_sqlite,
                    buyer=user,
                    paid_amount=final_price,
                    reference_type="order",
                    reference_id=order.id,
                    commission_percent=self.settings.referral_commission_percent,
                )

            await record_audit(
                session,
                actor_id=user_id,
                action="ORDER_CREATED",
                target_type="order",
                target_id=order.id,
                details={
                    "product_id": product.id,
                    "category": product.category,
                    "final_price": final_price,
                    "delivery_mode_used": delivery_mode_used.value,
                    "status": order.status,
                },
            )

            return PurchaseResult(
                order=order,
                delivered_plaintext=delivered_plaintext,
                balance_before=int(tx.balance_before),
                balance_after=int(tx.balance_after),
                referral_payout=referral_payout,
            )

    async def fulfill_manual_order(
        self,
        *,
        admin_id: int,
        order_id: int,
        delivery_payload: str,
    ) -> FulfillResult:
        """Admin fulfills a pending manual order; payload is encrypted at rest before storage."""
        if not self.settings.is_admin(admin_id):
            raise AuthorizationError()

        clean_payload = validate_text(
            delivery_payload, min_len=3, max_len=3000, allow_newlines=True, field_name="اطلاعات تحویل سفارش"
        )
        encrypted = self.cipher.encrypt(clean_payload)

        async with self.db.write_transaction() as session:
            stmt = select(Order).where(Order.id == order_id)
            if not self.db.is_sqlite:
                stmt = stmt.with_for_update()
            order = await session.scalar(stmt)
            if order is None:
                raise NotFoundError("❌ سفارش مورد نظر یافت نشد.")
            if order.status != OrderStatus.PENDING_FULFILLMENT.value:
                raise StateTransitionError(
                    f"⚠️ این سفارش (#{order.id}) در وضعیت «{order.status}» است و امکان تحویل مجدد ندارد."
                )

            order.encrypted_delivery_payload = encrypted
            order.status = OrderStatus.COMPLETED.value
            order.fulfilled_by = admin_id
            order.fulfilled_at = utcnow()

            buyer = await session.get(User, order.user_id)
            if buyer is not None:
                await credit_referral_commission_in_tx(
                    session,
                    is_sqlite=self.db.is_sqlite,
                    buyer=buyer,
                    paid_amount=int(order.final_price_toman),
                    reference_type="order",
                    reference_id=order.id,
                    commission_percent=self.settings.referral_commission_percent,
                )

            await record_audit(
                session,
                actor_id=admin_id,
                action="ORDER_FULFILLED",
                target_type="order",
                target_id=order.id,
                details={"user_id": order.user_id, "category": order.product_category},
            )
            return FulfillResult(order=order, delivered_plaintext=clean_payload)

    async def refund_order(
        self,
        *,
        admin_id: int,
        order_id: int,
        reason: str,
    ) -> RefundResult:
        """Atomically cancel/refund an order back to the user's wallet (blocks double refund)."""
        if not self.settings.is_admin(admin_id):
            raise AuthorizationError()

        clean_reason = validate_text(
            reason, min_len=2, max_len=240, allow_newlines=False, field_name="دلیل لغو و بازگشت وجه"
        )

        async with self.db.write_transaction() as session:
            stmt = select(Order).where(Order.id == order_id)
            if not self.db.is_sqlite:
                stmt = stmt.with_for_update()
            order = await session.scalar(stmt)
            if order is None:
                raise NotFoundError("❌ سفارش مورد نظر یافت نشد.")
            if order.status == OrderStatus.REFUNDED.value:
                raise StateTransitionError(f"⚠️ مبلغ سفارش #{order.id} قبلاً بازگردانده شده است.")

            prev_status = order.status
            order.status = OrderStatus.REFUNDED.value
            order.refunded_by = admin_id
            order.refunded_at = utcnow()
            order.refund_reason = clean_reason

            # Restore manual capacity slot if this manual order was NOT yet fulfilled
            if (
                prev_status == OrderStatus.PENDING_FULFILLMENT.value
                and order.delivery_mode_used == DeliveryMode.MANUAL.value
            ):
                prod_stmt = select(Product).where(Product.id == order.product_id)
                if not self.db.is_sqlite:
                    prod_stmt = prod_stmt.with_for_update()
                product = await session.scalar(prod_stmt)
                if product is not None and product.manual_stock is not None:
                    product.manual_stock = int(product.manual_stock) + 1
                    product.updated_at = utcnow()

            _, tx = await apply_balance_delta(
                session,
                is_sqlite=self.db.is_sqlite,
                user_id=order.user_id,
                delta=int(order.final_price_toman),
                tx_type=WalletTxType.REFUND,
                description=f"بازگشت وجه سفارش #{order.id}: {clean_reason}",
                reference_type="order",
                reference_id=order.id,
                actor_id=admin_id,
                allow_banned=True,
            )

            # Anti-exploit: automatically claw back any referral bonus paid on this order
            await clawback_referral_commission_in_tx(
                session,
                is_sqlite=self.db.is_sqlite,
                order_id=order.id,
                admin_id=admin_id,
            )

            await record_audit(
                session,
                actor_id=admin_id,
                action="ORDER_REFUNDED",
                target_type="order",
                target_id=order.id,
                details={
                    "user_id": order.user_id,
                    "refund_amount": int(order.final_price_toman),
                    "reason": clean_reason,
                },
            )
            return RefundResult(
                order=order,
                balance_before=int(tx.balance_before),
                balance_after=int(tx.balance_after),
            )

    async def get_order_for_actor(self, *, actor_id: int, order_id: int) -> OrderDetail:
        """IDOR-safe fetch of order details (only owner or admin)."""
        if order_id <= 0:
            raise NotFoundError("❌ سفارش مورد نظر یافت نشد.")
        async with self.db.session() as session:
            order = await session.get(Order, order_id)
            if order is None:
                raise NotFoundError("❌ سفارش مورد نظر یافت نشد.")
            if order.user_id != actor_id and not self.settings.is_admin(actor_id):
                raise AuthorizationError()

            plaintext: str | None = None
            if order.status == OrderStatus.COMPLETED.value and order.encrypted_delivery_payload:
                plaintext = self.cipher.decrypt(order.encrypted_delivery_payload)
            return OrderDetail(order=order, delivered_plaintext=plaintext)

    async def list_user_orders(self, *, user_id: int, limit: int = 15) -> list[Order]:
        safe_limit = max(1, min(limit, 30))
        async with self.db.session() as session:
            result = await session.scalars(
                select(Order)
                .where(Order.user_id == user_id)
                .order_by(desc(Order.id))
                .limit(safe_limit)
            )
            return list(result.all())

    async def list_pending_orders(self, *, admin_id: int, limit: int = 20) -> list[Order]:
        if not self.settings.is_admin(admin_id):
            raise AuthorizationError()
        safe_limit = max(1, min(limit, 50))
        async with self.db.session() as session:
            result = await session.scalars(
                select(Order)
                .where(Order.status == OrderStatus.PENDING_FULFILLMENT.value)
                .order_by(Order.id.asc())
                .limit(safe_limit)
            )
            return list(result.all())
