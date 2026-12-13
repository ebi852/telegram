"""Security tests: RBAC privilege escalation, IDOR, personal coupon theft, and ban bypass."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import CallbackQuery, Message

from bot.core.exceptions import AuthorizationError, BannedUserError, CouponError, ValidationError
from bot.db.models import DeliveryMode, ProductCategory
from bot.services.container import ServiceContainer
from bot.telegram.callbacks import AdminCB
from bot.telegram.handlers import admin as admin_handlers


async def test_non_admin_blocked_from_every_admin_service_operation(
    services: ServiceContainer,
    seeded_users: dict[str, int],
) -> None:
    attacker = seeded_users["user_a"]
    victim = seeded_users["user_b"]
    admin = seeded_users["admin"]

    # Seed entities so unauthorized calls target real IDs
    prod = await services.shop.create_product(
        admin_id=admin,
        category=ProductCategory.VPN,
        title="Real VPN",
        description="Real",
        price_toman=50_000,
        delivery_mode=DeliveryMode.MANUAL,
    )
    dep = (
        await services.wallet.create_deposit_request(
            user_id=victim,
            amount=50_000,
            receipt_file_id="f_sec",
            receipt_file_unique_id="u_sec",
            tracking_code="SEC1234",
        )
    ).deposit
    ch = await services.channels.add_channel(
        admin_id=admin,
        chat_id="@sec_chan",
        title="Sec Chan",
        invite_link="https://t.me/sec_chan",
    )

    admin_calls = [
        services.wallet.approve_deposit(admin_id=attacker, deposit_id=dep.id),
        services.wallet.reject_deposit(admin_id=attacker, deposit_id=dep.id),
        services.wallet.admin_adjust_balance(admin_id=attacker, target_user_id=attacker, delta=999_999, reason="hack"),
        services.wallet.list_pending_deposits(admin_id=attacker),
        services.shop.create_product(
            admin_id=attacker, category=ProductCategory.VPN, title="Fake", description="x", price_toman=1_000
        ),
        services.shop.update_product_price(admin_id=attacker, product_id=prod.id, new_price_toman=1_000),
        services.shop.toggle_product_active(admin_id=attacker, product_id=prod.id, is_active=False),
        services.shop.add_inventory_items(admin_id=attacker, product_id=prod.id, raw_payloads=["evil"]),
        services.shop.fulfill_manual_order(admin_id=attacker, order_id=1, delivery_payload="evil"),
        services.shop.refund_order(admin_id=attacker, order_id=1, reason="hack"),
        services.shop.list_pending_orders(admin_id=attacker),
        services.coupons.create_coupon(admin_id=attacker, code="FREE90", discount_percent=90),
        services.channels.add_channel(
            admin_id=attacker, chat_id="@evil_ch", title="Evil", invite_link="https://t.me/evil_ch"
        ),
        services.channels.toggle_channel(admin_id=attacker, channel_id=ch.id, is_active=False),
        services.channels.remove_channel(admin_id=attacker, channel_id=ch.id),
        services.channels.list_all_channels(admin_id=attacker),
        services.users.set_ban_status(admin_id=attacker, target_user_id=victim, is_banned=True),
        services.users.get_system_stats(admin_id=attacker),
        services.audit.list_recent(admin_id=attacker),
    ]

    for coro in admin_calls:
        with pytest.raises(AuthorizationError):
            await coro

    # Admin also cannot ban another admin
    with pytest.raises(ValidationError):
        await services.users.set_ban_status(
            admin_id=admin, target_user_id=seeded_users["admin2"], is_banned=True
        )


async def test_non_admin_blocked_at_telegram_admin_handlers(
    services: ServiceContainer,
    seeded_users: dict[str, int],
) -> None:
    attacker = seeded_users["user_a"]
    storage = MemoryStorage()
    fsm = FSMContext(storage=storage, key=StorageKey(bot_id=1, chat_id=attacker, user_id=attacker))

    msg = AsyncMock(spec=Message)
    msg.from_user = SimpleNamespace(id=attacker)
    msg.answer = AsyncMock()
    await admin_handlers.cmd_admin(msg, fsm, services, is_admin=False)
    assert "مجوز" in msg.answer.call_args.args[0]

    # Even if is_admin flag were spoofed True, service & settings.is_admin check blocks attacker!
    cb = AsyncMock(spec=CallbackQuery)
    cb.from_user = SimpleNamespace(id=attacker)
    cb.answer = AsyncMock()
    await admin_handlers.cb_admin_menu(cb, fsm, services, is_admin=True)
    cb.answer.assert_awaited_once()
    assert "غیرمجاز" in cb.answer.call_args.args[0]
    assert AdminCB(action="menu").pack() == "adm:menu:0:"


async def test_idor_on_orders_deposits_and_personal_coupons(
    services: ServiceContainer,
    seeded_users: dict[str, int],
) -> None:
    admin = seeded_users["admin"]
    user_a = seeded_users["user_a"]
    user_b = seeded_users["user_b"]

    # User A makes deposit & purchases auto-stock secret VPN
    dep = (
        await services.wallet.create_deposit_request(
            user_id=user_a,
            amount=100_000,
            receipt_file_id="file_user_a_01",
            receipt_file_unique_id="uniq_user_a_01",
            tracking_code="TRK-USER-A",
        )
    ).deposit
    await services.wallet.approve_deposit(admin_id=admin, deposit_id=dep.id)

    vpn = await services.shop.create_product(
        admin_id=admin,
        category=ProductCategory.VPN,
        title="Private VPN",
        description="Secret",
        price_toman=50_000,
        delivery_mode=DeliveryMode.AUTO_STOCK,
    )
    await services.shop.add_inventory_items(
        admin_id=admin, product_id=vpn.id, raw_payloads=["vless://user-a-private-secret@host:443"]
    )
    order = (await services.shop.purchase_product(user_id=user_a, product_id=vpn.id)).order

    # User B tries to read User A's order or deposit -> AuthorizationError!
    with pytest.raises(AuthorizationError):
        await services.shop.get_order_for_actor(actor_id=user_b, order_id=order.id)
    with pytest.raises(AuthorizationError):
        await services.wallet.get_deposit_for_actor(actor_id=user_b, deposit_id=dep.id)

    # User A and Admin CAN read them
    assert (await services.shop.get_order_for_actor(actor_id=user_a, order_id=order.id)).delivered_plaintext == "vless://user-a-private-secret@host:443"
    assert (await services.shop.get_order_for_actor(actor_id=admin, order_id=order.id)).order.id == order.id

    # User A wins a personal coupon from Lucky Dice (roll=5); User B tries to steal/use it!
    dice_res = await services.minigames.resolve_lucky_dice(
        user_id=user_a, dice_value=5, is_server_issued=True
    )
    assert dice_res.coupon_code is not None
    await services.wallet.admin_adjust_balance(
        admin_id=admin, target_user_id=user_b, delta=100_000, reason="fund b"
    )
    await services.shop.add_inventory_items(
        admin_id=admin, product_id=vpn.id, raw_payloads=["vless://another@host:443"]
    )

    with pytest.raises(CouponError):
        await services.shop.purchase_product(
            user_id=user_b, product_id=vpn.id, coupon_code=dice_res.coupon_code
        )


async def test_banned_user_blocked_at_every_service_entrypoint(
    services: ServiceContainer,
    seeded_users: dict[str, int],
) -> None:
    admin = seeded_users["admin"]
    uid = seeded_users["user_a"]
    await services.wallet.admin_adjust_balance(
        admin_id=admin, target_user_id=uid, delta=200_000, reason="fund"
    )
    prod = await services.shop.create_product(
        admin_id=admin,
        category=ProductCategory.VPN,
        title="VPN",
        description="d",
        price_toman=50_000,
        delivery_mode=DeliveryMode.MANUAL,
    )
    await services.users.set_ban_status(admin_id=admin, target_user_id=uid, is_banned=True, reason="fraud")

    with pytest.raises(BannedUserError):
        await services.wallet.create_deposit_request(
            user_id=uid, amount=50_000, receipt_file_id="file_banned_01", receipt_file_unique_id="uniq_banned_01"
        )
    with pytest.raises(BannedUserError):
        await services.shop.get_checkout_preview(user_id=uid, product_id=prod.id)
    with pytest.raises(BannedUserError):
        await services.shop.purchase_product(user_id=uid, product_id=prod.id)
    with pytest.raises(BannedUserError):
        await services.minigames.play_lucky_wheel(user_id=uid)
    with pytest.raises(BannedUserError):
        await services.minigames.assert_dice_available(user_id=uid)
    with pytest.raises(BannedUserError):
        await services.minigames.resolve_lucky_dice(user_id=uid, dice_value=6, is_server_issued=True)
