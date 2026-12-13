"""Functional tests for VPN & Gemini shop, encrypted stock, hybrid delivery, coupons, and refunds."""

from __future__ import annotations

from datetime import timedelta

import pytest

from bot.core.exceptions import (
    CouponError,
    InsufficientBalanceError,
    OutOfStockError,
    StateTransitionError,
)
from bot.db.models import Coupon, DeliveryMode, OrderStatus, ProductCategory, utcnow
from bot.services.container import ServiceContainer


async def test_vpn_auto_stock_delivery_and_out_of_stock(
    services: ServiceContainer,
    seeded_users: dict[str, int],
) -> None:
    admin = seeded_users["admin"]
    uid = seeded_users["user_a"]
    await services.wallet.admin_adjust_balance(
        admin_id=admin, target_user_id=uid, delta=300_000, reason="fund"
    )

    vpn = await services.shop.create_product(
        admin_id=admin,
        category=ProductCategory.VPN,
        title="VPN 30GB VIP",
        description="پرسرعت",
        price_toman=100_000,
        delivery_mode=DeliveryMode.AUTO_STOCK,
        duration_days=30,
        traffic_gb=30,
    )

    add_res = await services.shop.add_inventory_items(
        admin_id=admin,
        product_id=vpn.id,
        raw_payloads=[
            "vless://cfg-1@server.example:443#VPN1",
            "vless://cfg-1@server.example:443#VPN1",  # duplicate skipped
        ],
    )
    assert add_res.added_count == 1
    assert add_res.skipped_duplicates == 1

    preview = await services.shop.get_checkout_preview(user_id=uid, product_id=vpn.id)
    assert preview.available_stock == 1
    assert preview.has_sufficient_balance is True
    assert preview.expected_delivery_mode == DeliveryMode.AUTO_STOCK

    purchase = await services.shop.purchase_product(user_id=uid, product_id=vpn.id)
    assert purchase.order.status == OrderStatus.COMPLETED.value
    assert purchase.delivered_plaintext == "vless://cfg-1@server.example:443#VPN1"
    assert purchase.balance_before == 300_000
    assert purchase.balance_after == 200_000

    # Second purchase on AUTO_STOCK with 0 items must fail without touching balance
    with pytest.raises(OutOfStockError):
        await services.shop.purchase_product(user_id=uid, product_id=vpn.id)
    assert (await services.users.get_user(uid)).balance == 200_000


async def test_gemini_hybrid_auto_and_manual_fulfillment_and_refund(
    services: ServiceContainer,
    seeded_users: dict[str, int],
) -> None:
    admin = seeded_users["admin"]
    uid = seeded_users["user_a"]
    await services.wallet.admin_adjust_balance(
        admin_id=admin, target_user_id=uid, delta=1_000_000, reason="fund"
    )

    gemini = await services.shop.create_product(
        admin_id=admin,
        category=ProductCategory.GEMINI,
        title="Gemini Advanced 1M",
        description="تحویل خودکار یا دستی",
        price_toman=350_000,
        delivery_mode=DeliveryMode.AUTO_OR_MANUAL,
        duration_days=30,
    )
    await services.shop.add_inventory_items(
        admin_id=admin,
        product_id=gemini.id,
        raw_payloads=["Email: stock1@example.com\nPass: Secret#1"],
    )

    # First purchase gets auto-delivered from stock
    first = await services.shop.purchase_product(user_id=uid, product_id=gemini.id)
    assert first.order.status == OrderStatus.COMPLETED.value
    assert first.order.delivery_mode_used == DeliveryMode.AUTO_STOCK.value
    assert first.delivered_plaintext == "Email: stock1@example.com\nPass: Secret#1"

    # Second purchase falls back to MANUAL queue seamlessly
    second = await services.shop.purchase_product(
        user_id=uid,
        product_id=gemini.id,
        customer_note="user_email@gmail.com",
    )
    assert second.order.status == OrderStatus.PENDING_FULFILLMENT.value
    assert second.order.delivery_mode_used == DeliveryMode.MANUAL.value
    assert second.delivered_plaintext is None
    assert second.balance_after == 300_000

    # Admin fulfills manual order
    fulfilled = await services.shop.fulfill_manual_order(
        admin_id=admin,
        order_id=second.order.id,
        delivery_payload="Activated on user_email@gmail.com — Ready!",
    )
    assert fulfilled.order.status == OrderStatus.COMPLETED.value
    detail = await services.shop.get_order_for_actor(actor_id=uid, order_id=second.order.id)
    assert detail.delivered_plaintext == "Activated on user_email@gmail.com — Ready!"

    # Cannot fulfill twice
    with pytest.raises(StateTransitionError):
        await services.shop.fulfill_manual_order(
            admin_id=admin, order_id=second.order.id, delivery_payload="again"
        )

    # Third purchase -> insufficient balance check (300k < 350k)
    preview = await services.shop.get_checkout_preview(user_id=uid, product_id=gemini.id)
    assert preview.has_sufficient_balance is False
    assert preview.shortfall == 50_000

    # Refund the second order -> balance increases by 350k to 650k
    refund = await services.shop.refund_order(
        admin_id=admin, order_id=second.order.id, reason="درخواست مشتری"
    )
    assert refund.order.status == OrderStatus.REFUNDED.value
    assert refund.balance_before == 300_000
    assert refund.balance_after == 650_000


async def test_coupon_discounts_category_limits_expiry_and_rollback_on_low_balance(
    services: ServiceContainer,
    seeded_users: dict[str, int],
) -> None:
    admin = seeded_users["admin"]
    uid = seeded_users["user_a"]
    await services.wallet.admin_adjust_balance(
        admin_id=admin, target_user_id=uid, delta=50_000, reason="small balance"
    )

    vpn = await services.shop.create_product(
        admin_id=admin,
        category=ProductCategory.VPN,
        title="VPN 60GB",
        description="VPN",
        price_toman=200_000,
        delivery_mode=DeliveryMode.MANUAL,
    )
    gemini = await services.shop.create_product(
        admin_id=admin,
        category=ProductCategory.GEMINI,
        title="Gemini Pro",
        description="AI",
        price_toman=300_000,
        delivery_mode=DeliveryMode.MANUAL,
    )

    coupon = await services.coupons.create_coupon(
        admin_id=admin,
        code="VPN25",
        discount_percent=25,
        max_uses=5,
        max_discount_toman=40_000,
        category_restriction=ProductCategory.VPN,
        expires_in_hours=24,
    )

    # Category restriction blocks Gemini
    with pytest.raises(CouponError):
        await services.shop.get_checkout_preview(user_id=uid, product_id=gemini.id, coupon_code="VPN25")

    # 25% of 200k = 50k, capped at 40k -> final price 160k
    preview = await services.shop.get_checkout_preview(user_id=uid, product_id=vpn.id, coupon_code="vpn25")
    assert preview.discount_amount == 40_000
    assert preview.final_price == 160_000
    assert preview.has_sufficient_balance is False

    # Attempt purchase with low balance (50k < 160k) -> fails AND must NOT consume coupon!
    with pytest.raises(InsufficientBalanceError):
        await services.shop.purchase_product(user_id=uid, product_id=vpn.id, coupon_code="VPN25")

    async with services.db.session() as session:
        c_row = await session.get(Coupon, coupon.id)
        assert c_row.used_count == 0

    # Fund user and buy successfully with coupon
    await services.wallet.admin_adjust_balance(
        admin_id=admin, target_user_id=uid, delta=200_000, reason="topup"
    )
    res = await services.shop.purchase_product(user_id=uid, product_id=vpn.id, coupon_code="VPN25")
    assert res.order.discount_amount == 40_000
    assert res.order.final_price_toman == 160_000
    assert res.balance_after == 90_000

    # Same user trying to reuse same coupon must fail even though max_uses=5
    await services.wallet.admin_adjust_balance(
        admin_id=admin, target_user_id=uid, delta=200_000, reason="topup2"
    )
    with pytest.raises(CouponError):
        await services.shop.purchase_product(user_id=uid, product_id=vpn.id, coupon_code="VPN25")

    # Expired coupon must fail
    exp_coupon = await services.coupons.create_coupon(
        admin_id=admin, code="EXPIRED10", discount_percent=10, max_uses=5, expires_in_hours=1
    )
    async with services.db.write_transaction() as session:
        row = await session.get(Coupon, exp_coupon.id)
        row.expires_at = utcnow() - timedelta(minutes=5)
    with pytest.raises(CouponError):
        await services.shop.purchase_product(user_id=uid, product_id=vpn.id, coupon_code="EXPIRED10")
