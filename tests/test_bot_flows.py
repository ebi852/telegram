"""End-to-end integration tests for middlewares, handlers, and complete user/admin journeys."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import CallbackQuery, Message

from bot.db.models import DeliveryMode, OrderStatus, ProductCategory
from bot.services.container import ServiceContainer
from bot.telegram.callbacks import AdminCB, DepositCB, GameCB, NavCB, ProductCB
from bot.telegram.handlers import admin as admin_handlers
from bot.telegram.handlers import minigame as minigame_handlers
from bot.telegram.handlers import shop as shop_handlers
from bot.telegram.handlers import start as start_handlers
from bot.telegram.handlers import wallet as wallet_handlers
from bot.telegram.middlewares.auth_ban import AuthAndBanMiddleware
from bot.telegram.middlewares.rate_limit import RateLimitMiddleware
from tests.conftest import FakeBot


def _make_fsm(storage: MemoryStorage, user_id: int) -> FSMContext:
    return FSMContext(
        storage=storage,
        key=StorageKey(bot_id=1, chat_id=user_id, user_id=user_id),
    )


async def test_auth_middleware_drops_non_private_and_blocks_banned_users(
    services: ServiceContainer,
    seeded_users: dict[str, int],
) -> None:
    admin = seeded_users["admin"]
    uid = seeded_users["user_a"]
    mw = AuthAndBanMiddleware(services)
    handler = AsyncMock(return_value="OK")

    # Group message must be silently dropped
    group_msg = AsyncMock(spec=Message)
    group_msg.from_user = SimpleNamespace(id=uid, is_bot=False, username="user_a", full_name="User A")
    group_msg.chat = SimpleNamespace(type="supergroup", id=-1001)
    assert await mw(handler, group_msg, {}) is None
    handler.assert_not_awaited()

    # Inline callback without message must be silently dropped
    inline_cb = AsyncMock(spec=CallbackQuery)
    inline_cb.from_user = SimpleNamespace(id=uid, is_bot=False, username="user_a", full_name="User A")
    inline_cb.message = None
    assert await mw(handler, inline_cb, {}) is None
    handler.assert_not_awaited()

    # Private message succeeds before ban
    priv_msg = AsyncMock(spec=Message)
    priv_msg.from_user = SimpleNamespace(id=uid, is_bot=False, username="user_a", full_name="User A")
    priv_msg.chat = SimpleNamespace(type="private", id=uid)
    priv_msg.answer = AsyncMock()
    assert await mw(handler, priv_msg, {}) == "OK"

    # After admin bans user -> blocked with message!
    await services.users.set_ban_status(admin_id=admin, target_user_id=uid, is_banned=True, reason="تخلف")
    handler.reset_mock()
    assert await mw(handler, priv_msg, {}) is None
    handler.assert_not_awaited()
    priv_msg.answer.assert_awaited_once()
    assert "مسدود" in priv_msg.answer.call_args.args[0]


async def test_rate_limit_middleware_blocks_flood_and_exempts_admin(
    services: ServiceContainer,
    seeded_users: dict[str, int],
) -> None:
    uid = seeded_users["user_a"]
    admin = seeded_users["admin"]
    mw = RateLimitMiddleware(services)
    handler = AsyncMock(return_value="OK")

    # Regular user allowed up to rate_limit_max_requests (5 in test_settings), 6th blocked
    for i in range(6):
        msg = AsyncMock(spec=Message)
        msg.from_user = SimpleNamespace(id=uid)
        msg.answer = AsyncMock()
        res = await mw(handler, msg, {"is_admin": False})
        if i < 5:
            assert res == "OK"
        else:
            assert res is None
            msg.answer.assert_awaited_once()

    # Admin is never throttled even beyond limit
    for _ in range(10):
        admin_msg = AsyncMock(spec=Message)
        admin_msg.from_user = SimpleNamespace(id=admin)
        admin_msg.answer = AsyncMock()
        assert await mw(handler, admin_msg, {"is_admin": True}) == "OK"


async def test_full_end_to_end_deposit_purchase_vpn_gemini_and_dice_journey(
    services: ServiceContainer,
    seeded_users: dict[str, int],
) -> None:
    admin = seeded_users["admin"]
    uid = seeded_users["user_a"]
    storage = MemoryStorage()
    user_fsm = _make_fsm(storage, uid)
    admin_fsm = _make_fsm(storage, admin)
    bot = FakeBot(dice_value_to_return=6)

    user_obj = await services.users.get_user(uid)
    admin_obj = await services.users.get_user(admin)
    assert user_obj and admin_obj

    # 1. Seed 1 VPN (auto-stock) + 1 Gemini (manual)
    vpn = await services.shop.create_product(
        admin_id=admin,
        category=ProductCategory.VPN,
        title="VPN 30G",
        description="Fast",
        price_toman=100_000,
        delivery_mode=DeliveryMode.AUTO_STOCK,
    )
    await services.shop.add_inventory_items(
        admin_id=admin, product_id=vpn.id, raw_payloads=["vless://e2e-vpn-key@host:443"]
    )
    gemini = await services.shop.create_product(
        admin_id=admin,
        category=ProductCategory.GEMINI,
        title="Gemini Pro Personal",
        description="Manual activation",
        price_toman=200_000,
        delivery_mode=DeliveryMode.MANUAL,
    )

    # 2. User runs /start
    start_msg = AsyncMock(spec=Message)
    start_msg.text = "/start"
    start_msg.answer = AsyncMock()
    await start_handlers.cmd_start(start_msg, user_fsm, services, user_obj, False)
    assert "موجودی فعلی کیف پول شما" in start_msg.answer.call_args.args[0]

    # 3. User initiates card-to-card deposit of 350,000 Toman
    dep_cb = AsyncMock(spec=CallbackQuery)
    dep_cb.answer = AsyncMock()
    dep_cb.message = AsyncMock()
    dep_cb.message.edit_text = AsyncMock()
    await wallet_handlers.cb_deposit_quick(
        dep_cb, DepositCB(action="quick", amount=350_000), user_fsm, services, user_obj
    )
    assert "موجودی شما پس از تایید واریز" in dep_cb.message.edit_text.call_args.args[0]

    # Upload receipt photo
    receipt_msg = AsyncMock(spec=Message)
    receipt_msg.photo = [SimpleNamespace(file_id="e2e_file_id", file_unique_id="e2e_uniq_1", file_size=25_000)]
    receipt_msg.document = None
    receipt_msg.answer = AsyncMock()
    await wallet_handlers.msg_deposit_receipt(receipt_msg, user_fsm, services)

    # Submit tracking code
    trk_msg = AsyncMock(spec=Message)
    trk_msg.text = "E2E-778899"
    trk_msg.answer = AsyncMock()
    await wallet_handlers.msg_deposit_tracking(trk_msg, user_fsm, bot, services, user_obj)
    assert len(bot.sent_photos) == 2  # Both configured admins notified!

    # 4. Admin approves deposit via callback
    pending = await services.wallet.list_pending_deposits(admin_id=admin)
    assert len(pending) == 1
    approve_cb = AsyncMock(spec=CallbackQuery)
    approve_cb.from_user = SimpleNamespace(id=admin)
    approve_cb.answer = AsyncMock()
    approve_cb.message = AsyncMock()
    approve_cb.message.caption = "cap"
    approve_cb.message.edit_caption = AsyncMock()
    await admin_handlers.cb_approve_deposit(
        approve_cb,
        AdminCB(action="approve_deposit", target_id=pending[0].id),
        bot,
        services,
        admin_obj,
        True,
    )
    assert (await services.users.get_user(uid)).balance == 350_000

    # 5. User buys VPN (prompted for email -> enters email -> auto-delivered immediately!)
    buy_vpn_cb = AsyncMock(spec=CallbackQuery)
    buy_vpn_cb.answer = AsyncMock()
    buy_vpn_cb.message = AsyncMock()
    buy_vpn_cb.message.answer = AsyncMock()
    await shop_handlers.cb_purchase_product(
        buy_vpn_cb, ProductCB(action="buy", product_id=vpn.id), user_fsm, bot, services, user_obj
    )
    assert "ایمیل" in buy_vpn_cb.message.answer.call_args.args[0]

    email_vpn_msg = AsyncMock(spec=Message)
    email_vpn_msg.text = "buyer_e2e@gmail.com"
    email_vpn_msg.answer = AsyncMock()
    await shop_handlers.msg_purchase_buyer_email(email_vpn_msg, user_fsm, bot, services, user_obj)
    assert "vless://e2e-vpn-key@host:443" in email_vpn_msg.answer.call_args.args[0]
    assert (await services.users.get_user(uid)).balance == 250_000

    # 6. User buys Gemini (manual fulfillment -> confirms saved email -> admin delivers!)
    buy_gem_cb = AsyncMock(spec=CallbackQuery)
    buy_gem_cb.answer = AsyncMock()
    buy_gem_cb.message = AsyncMock()
    buy_gem_cb.message.answer = AsyncMock()
    await shop_handlers.cb_purchase_product(
        buy_gem_cb, ProductCB(action="buy", product_id=gemini.id), user_fsm, bot, services, user_obj
    )
    confirm_gem_cb = AsyncMock(spec=CallbackQuery)
    confirm_gem_cb.answer = AsyncMock()
    confirm_gem_cb.message = AsyncMock()
    confirm_gem_cb.message.answer = AsyncMock()
    await shop_handlers.cb_purchase_confirm_saved_email(
        confirm_gem_cb, ProductCB(action="confirm_email", product_id=gemini.id), user_fsm, bot, services, user_obj
    )
    assert (await services.users.get_user(uid)).balance == 50_000
    pending_orders = await services.shop.list_pending_orders(admin_id=admin)
    assert len(pending_orders) == 1
    gem_order = pending_orders[0]

    # Admin clicks fulfill and sends delivery details
    fulfill_cb = AsyncMock(spec=CallbackQuery)
    fulfill_cb.from_user = SimpleNamespace(id=admin)
    fulfill_cb.answer = AsyncMock()
    fulfill_cb.message = AsyncMock()
    fulfill_cb.message.answer = AsyncMock()
    await admin_handlers.cb_fulfill_order_start(
        fulfill_cb, AdminCB(action="fulfill_order", target_id=gem_order.id), admin_fsm, services, True
    )
    deliver_msg = AsyncMock(spec=Message)
    deliver_msg.from_user = SimpleNamespace(id=admin)
    deliver_msg.text = "Gemini Pro activated successfully! Invite: https://example.com/ok"
    deliver_msg.answer = AsyncMock()
    await admin_handlers.msg_fulfill_order_payload(
        deliver_msg, admin_fsm, bot, services, admin_obj, True
    )
    order_detail = await services.shop.get_order_for_actor(actor_id=uid, order_id=gem_order.id)
    assert order_detail.order.status == OrderStatus.COMPLETED.value
    assert "Gemini Pro activated" in (order_detail.delivered_plaintext or "")

    # 7. User plays Lucky Dice (server rolls 6 -> +15,000 Toman jackpot!)
    dice_cb = AsyncMock(spec=CallbackQuery)
    dice_cb.answer = AsyncMock()
    dice_cb.message = AsyncMock()
    dice_cb.message.chat = SimpleNamespace(id=uid)
    await minigame_handlers.cb_play_dice(dice_cb, bot, services, user_obj)
    assert (await services.users.get_user(uid)).balance == 65_000

    # 8. Wallet screen shows exact 65,000 Toman balance
    wallet_cb = AsyncMock(spec=CallbackQuery)
    wallet_cb.answer = AsyncMock()
    wallet_cb.message = AsyncMock()
    wallet_cb.message.edit_text = AsyncMock()
    await wallet_handlers.cb_wallet(wallet_cb, user_fsm, services, user_obj)
    assert "65,000 تومان" in wallet_cb.message.edit_text.call_args.args[0]

    # Verify NavCB smoke check
    assert NavCB(action="wallet").pack() == "nav:wallet"
    assert GameCB(action="dice").pack() == "game:dice"
