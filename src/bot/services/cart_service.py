"""Multi-item Shopping Cart with atomic all-or-nothing checkout and price-drift protection."""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import delete, func, select

from bot.config import Settings
from bot.core.crypto import PayloadCipher
from bot.core.exceptions import (
    BannedUserError,
    CouponError,
    NotFoundError,
    OutOfStockError,
    PriceChangedError,
    ValidationError,
)
from bot.core.validators import validate_email, validate_text
from bot.db.engine import DatabaseManager
from bot.db.models import (
    CartItem,
    CouponUsage,
    DeliveryMode,
    InventoryItem,
    InventoryStatus,
    Order,
    OrderStatus,
    Product,
    User,
    WalletTxType,
    utcnow,
)
from bot.services.audit_service import record_audit
from bot.services.coupon_service import validate_and_price_coupon_in_tx
from bot.services.referral_service import credit_referral_commission_in_tx
from bot.services.shop_service import effective_unit_price, is_product_available_now
from bot.services.wallet_service import apply_balance_delta


@dataclass(slots=True)
class CartLinePreview:
    cart_item: CartItem
    product: Product
    available_stock: int
    line_subtotal: int
    unit_price: int = 0
    base_price: int = 0
    is_on_sale: bool = False
    manual_stock: int | None = None


@dataclass(slots=True)
class CartPreview:
    lines: list[CartLinePreview]
    total_quantity: int
    unit_total: int
    discount_amount: int
    final_price: int
    current_balance: int
    has_sufficient_balance: bool
    shortfall: int
    coupon_code: str | None
    coupon_expires_at: datetime | None = None


@dataclass(slots=True)
class CartDeliveredItem:
    order: Order
    delivered_plaintext: str | None


@dataclass(slots=True)
class CartCheckoutResult:
    cart_batch_id: str
    items: list[CartDeliveredItem]
    total_paid: int
    discount_amount: int
    balance_before: int
    balance_after: int
    referral_payout: tuple[int, int] | None


class CartService:
    """Manages persistent multi-item shopping carts and atomic ACID cart checkout."""

    def __init__(
        self,
        db: DatabaseManager,
        settings: Settings,
        cipher: PayloadCipher,
    ) -> None:
        self.db = db
        self.settings = settings
        self.cipher = cipher

    async def add_item(
        self,
        *,
        user_id: int,
        product_id: int,
        quantity: int = 1,
        customer_note: str | None = None,
    ) -> CartItem:
        if product_id <= 0:
            raise NotFoundError("❌ محصول یافت نشد.")
        if not isinstance(quantity, int) or quantity < 1 or quantity > self.settings.max_cart_total_quantity:
            raise ValidationError("❌ تعداد محصول نامعتبر است.")

        clean_note = (
            validate_text(customer_note, min_len=1, max_len=280, allow_newlines=False, field_name="یادداشت سفارش")
            if customer_note
            else None
        )

        async with self.db.write_transaction() as session:
            user = await session.get(User, user_id)
            if user is None:
                raise NotFoundError("❌ حساب کاربری یافت نشد. ابتدا /start را بزنید.")
            if user.is_banned:
                raise BannedUserError()

            product = await session.get(Product, product_id)
            if product is None or not product.is_active:
                raise NotFoundError("❌ این محصول در دسترس نیست یا غیرفعال شده است.")
            now = utcnow()
            if not is_product_available_now(product, now=now):
                raise OutOfStockError("⏳ مهلت فروش این محصول به پایان رسیده است.")

            existing_items = list(
                (
                    await session.scalars(
                        select(CartItem).where(CartItem.user_id == user_id)
                    )
                ).all()
            )
            current_total_qty = sum(int(ci.quantity) for ci in existing_items)
            existing = next((ci for ci in existing_items if ci.product_id == product_id), None)

            if existing is None and len(existing_items) >= self.settings.max_cart_distinct_items:
                raise ValidationError(
                    f"❌ حداکثر {self.settings.max_cart_distinct_items} نوع محصول مختلف در سبد خرید مجاز است."
                )
            if current_total_qty + quantity > self.settings.max_cart_total_quantity:
                raise ValidationError(
                    f"❌ مجموع تعداد اقلام سبد خرید نمی‌تواند بیشتر از {self.settings.max_cart_total_quantity} عدد باشد."
                )

            new_qty = (int(existing.quantity) + quantity) if existing else quantity
            mode = DeliveryMode(product.delivery_mode)
            if mode == DeliveryMode.AUTO_STOCK:
                stock_cnt = (
                    await session.scalar(
                        select(func.count(InventoryItem.id)).where(
                            InventoryItem.product_id == product_id,
                            InventoryItem.status == InventoryStatus.AVAILABLE.value,
                        )
                    )
                    or 0
                )
                if stock_cnt < new_qty:
                    raise OutOfStockError(
                        f"❌ موجودی انبار این محصول فقط {stock_cnt} عدد است."
                    )
            elif mode == DeliveryMode.MANUAL and product.manual_stock is not None:
                if int(product.manual_stock) < new_qty:
                    raise OutOfStockError(
                        f"❌ ظرفیت موجود این محصول (فعالسازی روی ایمیل) فقط {int(product.manual_stock)} عدد است."
                    )
            elif mode == DeliveryMode.AUTO_OR_MANUAL and product.manual_stock is not None:
                stock_cnt = (
                    await session.scalar(
                        select(func.count(InventoryItem.id)).where(
                            InventoryItem.product_id == product_id,
                            InventoryItem.status == InventoryStatus.AVAILABLE.value,
                        )
                    )
                    or 0
                )
                total_cap = int(stock_cnt) + int(product.manual_stock)
                if total_cap < new_qty:
                    raise OutOfStockError(
                        f"❌ مجموع موجودی این محصول فقط {total_cap} عدد است."
                    )

            if existing is not None:
                existing.quantity = new_qty
                if clean_note is not None:
                    existing.customer_note = clean_note
                existing.updated_at = now
                await session.flush()
                return existing

            item = CartItem(
                user_id=user_id,
                product_id=product_id,
                quantity=new_qty,
                customer_note=clean_note,
                created_at=now,
                updated_at=now,
            )
            session.add(item)
            await session.flush()
            return item

    async def update_quantity(
        self,
        *,
        user_id: int,
        product_id: int,
        delta: int,
    ) -> CartItem | None:
        if delta == 0:
            raise ValidationError("❌ تغییر تعداد نامعتبر است.")
        async with self.db.write_transaction() as session:
            user = await session.get(User, user_id)
            if user is None:
                raise NotFoundError("❌ کاربر یافت نشد.")
            if user.is_banned:
                raise BannedUserError()

            existing_items = list(
                (
                    await session.scalars(
                        select(CartItem).where(CartItem.user_id == user_id)
                    )
                ).all()
            )
            target = next((ci for ci in existing_items if ci.product_id == product_id), None)
            if target is None:
                raise NotFoundError("❌ این محصول در سبد خرید شما نیست.")

            new_qty = int(target.quantity) + delta
            if new_qty <= 0:
                await session.delete(target)
                await session.flush()
                return None

            total_after = sum(int(ci.quantity) for ci in existing_items) + delta
            if total_after > self.settings.max_cart_total_quantity:
                raise ValidationError(
                    f"❌ مجموع تعداد اقلام سبد خرید نمی‌تواند بیشتر از {self.settings.max_cart_total_quantity} عدد باشد."
                )

            product = await session.get(Product, product_id)
            if product is None or not product.is_active:
                await session.delete(target)
                await session.flush()
                raise NotFoundError("❌ این محصول غیرفعال شده و از سبد حذف گردید.")
            now = utcnow()
            if not is_product_available_now(product, now=now):
                await session.delete(target)
                await session.flush()
                raise OutOfStockError("⏳ مهلت فروش این محصول به پایان رسیده و از سبد حذف گردید.")

            mode = DeliveryMode(product.delivery_mode)
            if mode == DeliveryMode.AUTO_STOCK:
                stock_cnt = (
                    await session.scalar(
                        select(func.count(InventoryItem.id)).where(
                            InventoryItem.product_id == product_id,
                            InventoryItem.status == InventoryStatus.AVAILABLE.value,
                        )
                    )
                    or 0
                )
                if stock_cnt < new_qty:
                    raise OutOfStockError(f"❌ موجودی انبار این محصول فقط {stock_cnt} عدد است.")
            elif mode == DeliveryMode.MANUAL and product.manual_stock is not None:
                if int(product.manual_stock) < new_qty:
                    raise OutOfStockError(
                        f"❌ ظرفیت موجود این محصول (فعالسازی روی ایمیل) فقط {int(product.manual_stock)} عدد است."
                    )
            elif mode == DeliveryMode.AUTO_OR_MANUAL and product.manual_stock is not None:
                stock_cnt = (
                    await session.scalar(
                        select(func.count(InventoryItem.id)).where(
                            InventoryItem.product_id == product_id,
                            InventoryItem.status == InventoryStatus.AVAILABLE.value,
                        )
                    )
                    or 0
                )
                total_cap = int(stock_cnt) + int(product.manual_stock)
                if total_cap < new_qty:
                    raise OutOfStockError(f"❌ مجموع موجودی این محصول فقط {total_cap} عدد است.")

            target.quantity = new_qty
            target.updated_at = now
            await session.flush()
            return target

    async def clear_cart(self, *, user_id: int) -> int:
        async with self.db.write_transaction() as session:
            res = await session.execute(delete(CartItem).where(CartItem.user_id == user_id))
            return int(res.rowcount or 0)

    async def get_cart_preview(
        self,
        *,
        user_id: int,
        coupon_code: str | None = None,
    ) -> CartPreview:
        async with self.db.session() as session:
            user = await session.get(User, user_id)
            if user is None:
                raise NotFoundError("❌ حساب کاربری یافت نشد. ابتدا /start را بزنید.")
            if user.is_banned:
                raise BannedUserError()

            rows = (
                await session.execute(
                    select(CartItem, Product)
                    .join(Product, CartItem.product_id == Product.id)
                    .where(CartItem.user_id == user_id)
                    .order_by(CartItem.id.asc())
                )
            ).all()

            now = utcnow()
            active_rows = [(ci, p) for ci, p in rows if is_product_available_now(p, now=now)]
            if not active_rows:
                return CartPreview(
                    lines=[],
                    total_quantity=0,
                    unit_total=0,
                    discount_amount=0,
                    final_price=0,
                    current_balance=int(user.balance),
                    has_sufficient_balance=True,
                    shortfall=0,
                    coupon_code=None,
                    coupon_expires_at=None,
                )

            pids = [p.id for _, p in active_rows]
            stock_rows = (
                await session.execute(
                    select(InventoryItem.product_id, func.count(InventoryItem.id))
                    .where(
                        InventoryItem.product_id.in_(pids),
                        InventoryItem.status == InventoryStatus.AVAILABLE.value,
                    )
                    .group_by(InventoryItem.product_id)
                )
            ).all()
            stock_map = {int(pid): int(cnt) for pid, cnt in stock_rows}

            lines: list[CartLinePreview] = []
            unit_total = 0
            total_qty = 0
            for ci, p in active_rows:
                unit_p, is_sale = effective_unit_price(p, now=now)
                sub = unit_p * int(ci.quantity)
                unit_total += sub
                total_qty += int(ci.quantity)
                lines.append(
                    CartLinePreview(
                        cart_item=ci,
                        product=p,
                        available_stock=stock_map.get(p.id, 0),
                        line_subtotal=sub,
                        unit_price=unit_p,
                        base_price=int(p.price_toman),
                        is_on_sale=is_sale,
                        manual_stock=p.manual_stock,
                    )
                )

            discount = 0
            applied_code: str | None = None
            coupon_expires_at: datetime | None = None
            if coupon_code:
                # Compute eligible subtotal if coupon has category restriction
                categories_in_cart = {line.product.category for line in lines}
                # First validate against a matching category (or first item) to run all profile/expiry/owner checks
                probe_cat = next(iter(categories_in_cart))
                try:
                    coupon, _ = await validate_and_price_coupon_in_tx(
                        session,
                        is_sqlite=True,
                        code=coupon_code,
                        user_id=user_id,
                        product_category=probe_cat,
                        unit_price=unit_total,
                    )
                except CouponError:
                    # Retry with other category if cart has mixed VPN & PREMIUM
                    matched = None
                    for cat in categories_in_cart:
                        if cat == probe_cat:
                            continue
                        try:
                            matched = await validate_and_price_coupon_in_tx(
                                session,
                                is_sqlite=True,
                                code=coupon_code,
                                user_id=user_id,
                                product_category=cat,
                                unit_price=unit_total,
                            )
                            break
                        except CouponError:
                            continue
                    if matched is None:
                        raise
                    coupon, _ = matched

                eligible_total = (
                    sum(
                        line.line_subtotal
                        for line in lines
                        if coupon.category_restriction is None
                        or line.product.category == coupon.category_restriction
                    )
                )
                if eligible_total <= 0:
                    raise CouponError("❌ این کد تخفیف شامل هیچ‌یک از اقلام سبد خرید شما نمی‌شود.")
                discount = (eligible_total * int(coupon.discount_percent)) // 100
                if coupon.max_discount_toman is not None:
                    discount = min(discount, int(coupon.max_discount_toman))
                discount = max(0, min(discount, unit_total - 1))
                applied_code = coupon.code
                coupon_expires_at = coupon.expires_at

            final_price = unit_total - discount
            balance = int(user.balance)
            shortfall = max(0, final_price - balance)

            return CartPreview(
                lines=lines,
                total_quantity=total_qty,
                unit_total=unit_total,
                discount_amount=discount,
                final_price=final_price,
                current_balance=balance,
                has_sufficient_balance=balance >= final_price,
                shortfall=shortfall,
                coupon_code=applied_code,
                coupon_expires_at=coupon_expires_at,
            )

    async def checkout_cart(
        self,
        *,
        user_id: int,
        coupon_code: str | None = None,
        buyer_email: str | None = None,
        expected_final_price: int | None = None,
    ) -> CartCheckoutResult:
        """Atomically checkout all items in user's shopping cart in a single ACID transaction."""
        explicit_email = validate_email(buyer_email) if buyer_email is not None else None
        async with self.db.write_transaction() as session:
            user_stmt = select(User).where(User.id == user_id)
            if not self.db.is_sqlite:
                user_stmt = user_stmt.with_for_update()
            user = await session.scalar(user_stmt)
            if user is None:
                raise NotFoundError("❌ حساب کاربری یافت نشد.")
            if user.is_banned:
                raise BannedUserError()

            resolved_email = explicit_email or user.email
            if self.settings.require_buyer_email_on_purchase and not resolved_email:
                raise ValidationError(
                    "📧 وارد کردن ایمیل معتبر پیش از تسویه سبد خرید الزامی است (مثلاً: example@gmail.com)."
                )
            if explicit_email and user.email != explicit_email:
                user.email = explicit_email

            cart_stmt = (
                select(CartItem, Product)
                .join(Product, CartItem.product_id == Product.id)
                .where(CartItem.user_id == user_id)
                .order_by(CartItem.id.asc())
            )
            if not self.db.is_sqlite:
                cart_stmt = cart_stmt.with_for_update(of=Product)
            rows = (await session.execute(cart_stmt)).all()

            if not rows:
                raise ValidationError("🛒 سبد خرید شما خالی است.")

            now = utcnow()
            for _, prod in rows:
                if not prod.is_active:
                    raise ValidationError(
                        f"❌ محصول «{prod.title}» غیرفعال شده است. لطفاً آن را از سبد حذف کنید."
                    )
                if not is_product_available_now(prod, now=now):
                    raise OutOfStockError(
                        f"⏳ مهلت فروش محصول «{prod.title}» به پایان رسیده است. لطفاً آن را از سبد حذف کنید."
                    )

            price_map = {p.id: effective_unit_price(p, now=now)[0] for _, p in rows}
            unit_total = sum(price_map[p.id] * int(ci.quantity) for ci, p in rows)
            categories_in_cart = {p.category for _, p in rows}

            discount = 0
            coupon = None
            if coupon_code:
                probe_cat = next(iter(categories_in_cart))
                try:
                    coupon, _ = await validate_and_price_coupon_in_tx(
                        session,
                        is_sqlite=self.db.is_sqlite,
                        code=coupon_code,
                        user_id=user_id,
                        product_category=probe_cat,
                        unit_price=unit_total,
                    )
                except CouponError:
                    matched = None
                    for cat in categories_in_cart:
                        if cat == probe_cat:
                            continue
                        try:
                            matched = await validate_and_price_coupon_in_tx(
                                session,
                                is_sqlite=self.db.is_sqlite,
                                code=coupon_code,
                                user_id=user_id,
                                product_category=cat,
                                unit_price=unit_total,
                            )
                            break
                        except CouponError:
                            continue
                    if matched is None:
                        raise
                    coupon, _ = matched

                eligible_total = sum(
                    price_map[p.id] * int(ci.quantity)
                    for ci, p in rows
                    if coupon.category_restriction is None
                    or p.category == coupon.category_restriction
                )
                if eligible_total <= 0:
                    raise CouponError("❌ این کد تخفیف برای اقلام سبد خرید شما معتبر نیست.")
                discount = (eligible_total * int(coupon.discount_percent)) // 100
                if coupon.max_discount_toman is not None:
                    discount = min(discount, int(coupon.max_discount_toman))
                discount = max(0, min(discount, unit_total - 1))

            final_price = unit_total - discount
            if expected_final_price is not None and final_price != expected_final_price:
                raise PriceChangedError(expected_price=expected_final_price, actual_price=final_price)

            # Allocate stock & numeric manual capacity BEFORE deducting balance (all inside single ACID tx!)
            expanded_units: list[tuple[CartItem, Product, InventoryItem | None, DeliveryMode]] = []
            manual_decrements: list[tuple[Product, int]] = []
            for ci, prod in rows:
                mode = DeliveryMode(prod.delivery_mode)
                qty = int(ci.quantity)
                claimed_list: list[InventoryItem] = []

                if mode in (DeliveryMode.AUTO_STOCK, DeliveryMode.AUTO_OR_MANUAL):
                    inv_stmt = (
                        select(InventoryItem)
                        .where(
                            InventoryItem.product_id == prod.id,
                            InventoryItem.status == InventoryStatus.AVAILABLE.value,
                        )
                        .order_by(InventoryItem.id.asc())
                        .limit(qty)
                    )
                    if not self.db.is_sqlite:
                        inv_stmt = inv_stmt.with_for_update(skip_locked=True)
                    claimed_list = list((await session.scalars(inv_stmt)).all())
                    if mode == DeliveryMode.AUTO_STOCK and len(claimed_list) < qty:
                        raise OutOfStockError(
                            f"❌ موجودی انبار محصول «{prod.title}» کافی نیست (موجود: {len(claimed_list)} عدد)."
                        )

                manual_needed = qty - len(claimed_list)
                if manual_needed > 0 and prod.manual_stock is not None:
                    if int(prod.manual_stock) < manual_needed:
                        raise OutOfStockError(
                            f"❌ ظرفیت باقی‌مانده محصول «{prod.title}» کافی نیست (ظرفیت فعلی: {int(prod.manual_stock)} عدد)."
                        )
                    manual_decrements.append((prod, manual_needed))

                for i in range(qty):
                    if i < len(claimed_list):
                        expanded_units.append((ci, prod, claimed_list[i], DeliveryMode.AUTO_STOCK))
                    else:
                        expanded_units.append((ci, prod, None, DeliveryMode.MANUAL))

            # Deduct total cart amount atomically (raises InsufficientBalanceError & rolls back all if short)
            cart_batch_id = f"CART-{secrets.token_hex(4).upper()}"
            _, tx = await apply_balance_delta(
                session,
                is_sqlite=self.db.is_sqlite,
                user_id=user_id,
                delta=-final_price,
                tx_type=WalletTxType.PURCHASE,
                description=f"تسویه سبد خرید ({cart_batch_id} — {len(expanded_units)} قلم)",
                reference_type="cart",
                reference_id=None,
                actor_id=user_id,
            )

            # Atomically reserve manual slots
            for prod, manual_needed in manual_decrements:
                prod.manual_stock = int(prod.manual_stock) - manual_needed  # type: ignore[arg-type]
                prod.updated_at = now

            # Distribute discount proportionally across expanded orders so sum(final_price_toman) == final_price
            remaining_discount = discount
            delivered_items: list[CartDeliveredItem] = []

            for idx, (ci, prod, inv_item, mode_used) in enumerate(expanded_units):
                unit_p = price_map[prod.id]
                if discount > 0 and remaining_discount > 0:
                    if idx == len(expanded_units) - 1:
                        item_disc = min(remaining_discount, unit_p)
                    else:
                        item_disc = min(remaining_discount, (discount * unit_p) // unit_total)
                    remaining_discount -= item_disc
                else:
                    item_disc = 0

                order = Order(
                    user_id=user_id,
                    product_id=prod.id,
                    product_category=prod.category,
                    product_title_snapshot=prod.title,
                    unit_price_toman=unit_p,
                    discount_amount=item_disc,
                    final_price_toman=unit_p - item_disc,
                    coupon_id=coupon.id if coupon else None,
                    cart_batch_id=cart_batch_id,
                    delivery_mode_used=mode_used.value,
                    status=(
                        OrderStatus.COMPLETED.value
                        if inv_item is not None
                        else OrderStatus.PENDING_FULFILLMENT.value
                    ),
                    encrypted_delivery_payload=inv_item.encrypted_payload if inv_item else None,
                    buyer_email=resolved_email,
                    customer_note=ci.customer_note,
                    fulfilled_at=now if inv_item else None,
                )
                session.add(order)
                await session.flush()

                plaintext: str | None = None
                if inv_item is not None:
                    inv_item.status = InventoryStatus.SOLD.value
                    inv_item.order_id = order.id
                    inv_item.sold_at = now
                    plaintext = self.cipher.decrypt(inv_item.encrypted_payload)

                delivered_items.append(CartDeliveredItem(order=order, delivered_plaintext=plaintext))

            first_order_id = delivered_items[0].order.id
            tx.reference_id = first_order_id

            if coupon is not None:
                coupon.used_count += 1
                session.add(
                    CouponUsage(
                        coupon_id=coupon.id,
                        user_id=user_id,
                        order_id=first_order_id,
                        discount_amount=discount,
                    )
                )

            # Credit referral commission ONLY for auto-completed items right now
            # (manual items credit commission when admin fulfills them — closes referral-refund exploit!)
            completed_paid_total = sum(
                int(d.order.final_price_toman)
                for d in delivered_items
                if d.order.status == OrderStatus.COMPLETED.value
            )
            completed_ref_id = next(
                (d.order.id for d in delivered_items if d.order.status == OrderStatus.COMPLETED.value),
                first_order_id,
            )
            referral_payout = None
            if completed_paid_total > 0:
                referral_payout = await credit_referral_commission_in_tx(
                    session,
                    is_sqlite=self.db.is_sqlite,
                    buyer=user,
                    paid_amount=completed_paid_total,
                    reference_type="order",
                    reference_id=completed_ref_id,
                    commission_percent=self.settings.referral_commission_percent,
                )

            # Clear cart after successful checkout
            await session.execute(delete(CartItem).where(CartItem.user_id == user_id))

            await record_audit(
                session,
                actor_id=user_id,
                action="CART_CHECKOUT",
                target_type="cart",
                target_id=cart_batch_id,
                details={
                    "order_ids": [d.order.id for d in delivered_items],
                    "item_count": len(delivered_items),
                    "final_price": final_price,
                    "discount_amount": discount,
                },
            )

            return CartCheckoutResult(
                cart_batch_id=cart_batch_id,
                items=delivered_items,
                total_paid=final_price,
                discount_amount=discount,
                balance_before=int(tx.balance_before),
                balance_after=int(tx.balance_after),
                referral_payout=referral_payout,
            )
