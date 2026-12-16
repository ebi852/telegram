"""Comprehensive functional, concurrency, and security tests for Cart, CSV Export, Referral, Broadcast, Tickets, and Free Trial."""

from __future__ import annotations

import asyncio
import csv
import io
from unittest.mock import AsyncMock

import pytest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import Message
from sqlalchemy import text

from bot.core.exceptions import (
    AuthorizationError,
    BannedUserError,
    InsufficientBalanceError,
    OutOfStockError,
    PriceChangedError,
    ProfileIncompleteError,
    StateTransitionError,
    ValidationError,
)
from bot.db.models import (
    BroadcastAudience,
    DeliveryMode,
    OrderStatus,
    ProductCategory,
    TicketStatus,
    UserGender,
)
from bot.services.container import ServiceContainer
from bot.services.export_service import sanitize_csv_cell
from bot.telegram.handlers import start as start_handlers
from tests.conftest import FakeBot


async def test_shopping_cart_multi_item_checkout_rollback_and_race_condition(
    services: ServiceContainer,
    seeded_users: dict[str, int],
) -> None:
    admin = seeded_users["admin"]
    uid = seeded_users["user_a"]

    vpn = await services.shop.create_product(
        admin_id=admin,
        category=ProductCategory.VPN,
        title="Cart VPN 30G",
        description="Fast",
        price_toman=100_000,
        delivery_mode=DeliveryMode.AUTO_STOCK,
    )
    gemini = await services.shop.create_product(
        admin_id=admin,
        category=ProductCategory.GEMINI,
        title="Cart Gemini Pro",
        description="Manual",
        price_toman=200_000,
        delivery_mode=DeliveryMode.MANUAL,
    )
    await services.shop.add_inventory_items(
        admin_id=admin,
        product_id=vpn.id,
        raw_payloads=[
            "vless://cart-cfg-1@node.local:443",
            "vless://cart-cfg-2@node.local:443",
        ],
    )
    # Category-restricted coupon (only applies to VPN portion of mixed cart!)
    await services.coupons.create_coupon(
        admin_id=admin,
        code="VPNONLY20",
        discount_percent=20,
        max_uses=5,
        category_restriction=ProductCategory.VPN,
    )

    # Add 2 VPN + 1 Gemini -> subtotal = 200k + 200k = 400k; 20% off VPN (200k) = 40k -> final 360k!
    await services.cart.add_item(user_id=uid, product_id=vpn.id, quantity=2)
    await services.cart.add_item(
        user_id=uid, product_id=gemini.id, quantity=1, customer_note="buyer@gmail.com"
    )

    preview = await services.cart.get_cart_preview(user_id=uid, coupon_code="VPNONLY20")
    assert preview.total_quantity == 3
    assert preview.unit_total == 400_000
    assert preview.discount_amount == 40_000
    assert preview.final_price == 360_000
    assert preview.has_sufficient_balance is False
    assert preview.shortfall == 360_000

    # All-or-nothing rollback when balance is insufficient (stock & cart & coupon stay intact!)
    await services.wallet.admin_adjust_balance(
        admin_id=admin, target_user_id=uid, delta=300_000, reason="partial fund"
    )
    with pytest.raises(InsufficientBalanceError):
        await services.cart.checkout_cart(user_id=uid, coupon_code="VPNONLY20")
    assert (await services.users.get_user(uid)).balance == 300_000
    assert (await services.shop.get_product(vpn.id)).available_stock == 2
    assert (await services.cart.get_cart_preview(user_id=uid)).total_quantity == 3

    # Price-change protection blocks stale expected_final_price
    await services.wallet.admin_adjust_balance(
        admin_id=admin, target_user_id=uid, delta=200_000, reason="topup"
    )
    with pytest.raises(PriceChangedError):
        await services.cart.checkout_cart(
            user_id=uid, coupon_code="VPNONLY20", expected_final_price=350_000
        )
    assert (await services.users.get_user(uid)).balance == 500_000

    # Concurrent race condition: 8 simultaneous cart checkouts -> ONLY 1 succeeds!
    results = await asyncio.gather(
        *(
            services.cart.checkout_cart(
                user_id=uid, coupon_code="VPNONLY20", expected_final_price=360_000
            )
            for _ in range(8)
        ),
        return_exceptions=True,
    )
    successes = [r for r in results if not isinstance(r, Exception)]
    assert len(successes) == 1
    checkout = successes[0]
    assert checkout.total_paid == 360_000
    assert checkout.balance_after == 140_000
    assert len(checkout.items) == 3
    assert sum(int(i.order.final_price_toman) for i in checkout.items) == 360_000
    assert len([i for i in checkout.items if i.order.status == OrderStatus.COMPLETED.value]) == 2
    assert len([i for i in checkout.items if i.order.status == OrderStatus.PENDING_FULFILLMENT.value]) == 1
    assert (await services.cart.get_cart_preview(user_id=uid)).total_quantity == 0

    # Incomplete profile user cannot apply coupon on cart either
    no_prof_uid = 8101
    await services.users.upsert_user(user_id=no_prof_uid, username="np", full_name="NoProf")
    await services.cart.add_item(user_id=no_prof_uid, product_id=gemini.id, quantity=1)
    await services.coupons.create_coupon(admin_id=admin, code="ANY10", discount_percent=10, max_uses=5)
    with pytest.raises(ProfileIncompleteError):
        await services.cart.get_cart_preview(user_id=no_prof_uid, coupon_code="ANY10")


async def test_csv_exports_include_gender_nickname_orders_carts_and_block_formula_injection(
    services: ServiceContainer,
    seeded_users: dict[str, int],
) -> None:
    admin = seeded_users["admin"]
    uid_a = seeded_users["user_a"]
    uid_b = seeded_users["user_b"]

    # Formula injection unit checks (OWASP CWE-1236)
    for evil in ("=CMD|' /C calc'!A0", "+SUM(1,2)", "-2+3", "@HYPERLINK(\"http://x\")", " =1+1", "|whoami"):
        safe = sanitize_csv_cell(evil)
        assert safe.startswith("'")
    assert sanitize_csv_cell(150_000) == "150000"
    assert sanitize_csv_cell("آرش") == "آرش"

    # Malicious attacker sets formula injection strings in nickname & customer_note
    await services.users.update_profile(
        user_id=uid_a, gender=UserGender.MALE, nickname="=CMD|' /C calc'!A0"
    )
    await services.users.update_profile(
        user_id=uid_b, gender=UserGender.FEMALE, nickname="سارا"
    )
    await services.wallet.admin_adjust_balance(
        admin_id=admin, target_user_id=uid_a, delta=500_000, reason="fund"
    )

    vpn = await services.shop.create_product(
        admin_id=admin,
        category=ProductCategory.VPN,
        title="VPN Secret Test",
        description="d",
        price_toman=100_000,
        delivery_mode=DeliveryMode.AUTO_STOCK,
    )
    await services.shop.add_inventory_items(
        admin_id=admin, product_id=vpn.id, raw_payloads=["vless://DO-NOT-EXPORT-THIS-SECRET@host:443"]
    )
    gemini = await services.shop.create_product(
        admin_id=admin,
        category=ProductCategory.GEMINI,
        title="Gemini Monthly",
        description="d",
        price_toman=250_000,
        delivery_mode=DeliveryMode.MANUAL,
    )

    # User A buys VPN (completed) + puts Gemini in active cart with malicious note; User B puts Gemini in cart
    await services.shop.purchase_product(
        user_id=uid_a, product_id=vpn.id, customer_note="+HYPERLINK(\"https://evil\")"
    )
    await services.cart.add_item(
        user_id=uid_a, product_id=gemini.id, quantity=2, customer_note="@SUM(A1:A5)"
    )
    await services.cart.add_item(user_id=uid_b, product_id=gemini.id, quantity=1)

    # Non-admin MUST be blocked from all 3 CSV exports!
    for coro in (
        services.exports.export_orders_csv(admin_id=uid_a),
        services.exports.export_active_carts_csv(admin_id=uid_a),
        services.exports.export_users_csv(admin_id=uid_a),
    ):
        with pytest.raises(AuthorizationError):
            await coro

    # 1. Orders CSV
    orders_rep = await services.exports.export_orders_csv(admin_id=admin)
    assert orders_rep.content_bytes.startswith(b"\xef\xbb\xbf")  # UTF-8 BOM for Excel!
    orders_text = orders_rep.content_bytes.decode("utf-8-sig")
    assert "DO-NOT-EXPORT-THIS-SECRET" not in orders_text  # Zero plaintext secret leakage!
    order_rows = list(csv.DictReader(io.StringIO(orders_text)))
    assert len(order_rows) == 1
    assert order_rows[0]["gender"] == "پسر"
    assert order_rows[0]["nickname"].startswith("'=CMD")
    assert order_rows[0]["customer_note"].startswith("'+HYPERLINK")

    # 2. Active Carts CSV
    carts_rep = await services.exports.export_active_carts_csv(admin_id=admin)
    assert carts_rep.content_bytes.startswith(b"\xef\xbb\xbf")
    cart_rows = list(csv.DictReader(io.StringIO(carts_rep.content_bytes.decode("utf-8-sig"))))
    assert len(cart_rows) == 2
    genders = {r["gender"] for r in cart_rows}
    assert genders == {"پسر", "دختر"}
    a_cart = next(r for r in cart_rows if int(r["user_id"]) == uid_a)
    assert a_cart["quantity"] == "2"
    assert a_cart["line_total_toman"] == "500000"
    assert a_cart["customer_note"].startswith("'@SUM")

    # 3. Users CSV
    users_rep = await services.exports.export_users_csv(admin_id=admin)
    user_rows = list(csv.DictReader(io.StringIO(users_rep.content_bytes.decode("utf-8-sig"))))
    b_row = next(r for r in user_rows if int(r["user_id"]) == uid_b)
    assert b_row["nickname"] == "سارا"
    assert b_row["gender"] == "دختر"
    assert b_row["active_cart_items"] == "1"


async def test_referral_system_commission_and_anti_fraud_guards(
    services: ServiceContainer,
    seeded_users: dict[str, int],
) -> None:
    admin = seeded_users["admin"]
    referrer = seeded_users["user_a"]
    invited = 8201
    await services.users.upsert_user(user_id=invited, username="inv1", full_name="Invited One")

    # Self-referral blocked
    assert await services.referrals.bind_referrer(user_id=referrer, referrer_id=referrer) is False

    # Valid referral via /start ref_<referrer> handler
    storage = MemoryStorage()
    fsm = FSMContext(storage=storage, key=StorageKey(bot_id=1, chat_id=invited, user_id=invited))
    start_msg = AsyncMock(spec=Message)
    start_msg.text = f"/start ref_{referrer}"
    start_msg.answer = AsyncMock()
    inv_obj = await services.users.get_user(invited)
    await start_handlers.cmd_start(start_msg, fsm, services, inv_obj, False)
    assert (await services.users.get_user(invited)).referred_by == referrer

    # Re-binding to another referrer blocked!
    assert await services.referrals.bind_referrer(user_id=invited, referrer_id=seeded_users["user_b"]) is False
    # Circular loop (invited tries to refer referrer) blocked!
    assert await services.referrals.bind_referrer(user_id=referrer, referrer_id=invited) is False

    # Purchase by invited user (auto-completed) credits 10% referral bonus atomically to referrer!
    await services.wallet.admin_adjust_balance(
        admin_id=admin, target_user_id=invited, delta=300_000, reason="fund"
    )
    prod = await services.shop.create_product(
        admin_id=admin,
        category=ProductCategory.VPN,
        title="Ref VPN",
        description="d",
        price_toman=200_000,
        delivery_mode=DeliveryMode.AUTO_STOCK,
    )
    await services.shop.add_inventory_items(
        admin_id=admin,
        product_id=prod.id,
        raw_payloads=["vless://ref-completed-1@node.local:443", "vless://ref-completed-2@node.local:443"],
    )
    purchase = await services.shop.purchase_product(
        user_id=invited, product_id=prod.id, buyer_email="invited@example.com"
    )
    assert purchase.referral_payout == (referrer, 20_000)
    assert (await services.users.get_user(referrer)).balance == 20_000

    stats = await services.referrals.get_stats(referrer)
    assert stats.invited_count == 1
    assert stats.total_commission_toman == 20_000

    # Retroactive referral binding after a user already bought is blocked!
    already_buyer = seeded_users["user_b"]
    await services.wallet.admin_adjust_balance(
        admin_id=admin, target_user_id=already_buyer, delta=200_000, reason="fund"
    )
    await services.shop.purchase_product(user_id=already_buyer, product_id=prod.id)
    assert await services.referrals.bind_referrer(user_id=already_buyer, referrer_id=referrer) is False


async def test_segmented_broadcast_gender_and_buyers_and_resilience(
    services: ServiceContainer,
    seeded_users: dict[str, int],
) -> None:
    admin = seeded_users["admin"]
    boy = seeded_users["user_a"]
    girl = seeded_users["user_b"]

    # Non-admin blocked
    bot = FakeBot()
    with pytest.raises(AuthorizationError):
        await services.broadcast.send_broadcast(
            bot=bot, admin_id=boy, audience=BroadcastAudience.ALL, raw_text="spam"
        )

    # MALE segment hits ONLY non-banned boys
    rep_male = await services.broadcast.send_broadcast(
        bot=bot,
        admin_id=admin,
        audience=BroadcastAudience.MALE,
        raw_text="تخفیف ویژه <script>alert(1)</script>",
        delay_seconds=0,
    )
    assert rep_male.total_targets == 1
    assert rep_male.sent_count == 1
    assert bot.sent_messages[-1]["chat_id"] == boy
    assert "&lt;script&gt;" in bot.sent_messages[-1]["text"]

    # FEMALE segment hits ONLY non-banned girls
    bot.sent_messages.clear()
    rep_female = await services.broadcast.send_broadcast(
        bot=bot,
        admin_id=admin,
        audience=BroadcastAudience.FEMALE,
        raw_text="پیام مخصوص خانم‌ها",
        delay_seconds=0,
    )
    assert rep_female.total_targets == 1
    assert bot.sent_messages[0]["chat_id"] == girl

    # Banned user excluded from broadcast
    await services.users.set_ban_status(admin_id=admin, target_user_id=girl, is_banned=True)
    targets_after_ban = await services.broadcast.list_target_user_ids(
        admin_id=admin, audience=BroadcastAudience.FEMALE
    )
    assert targets_after_ban == []


async def test_support_tickets_lifecycle_limits_and_idor_protection(
    services: ServiceContainer,
    seeded_users: dict[str, int],
) -> None:
    admin = seeded_users["admin"]
    user_a = seeded_users["user_a"]
    user_b = seeded_users["user_b"]

    detail = await services.tickets.create_ticket(
        user_id=user_a, subject="مشکل اتصال", body="کانفیگ وصل نمی‌شود"
    )
    tid = detail.ticket.id
    assert detail.ticket.status == TicketStatus.OPEN.value

    # IDOR: User B CANNOT read, reply, or close User A's ticket!
    with pytest.raises(AuthorizationError):
        await services.tickets.get_ticket_for_actor(actor_id=user_b, ticket_id=tid)
    with pytest.raises(AuthorizationError):
        await services.tickets.reply_ticket(actor_id=user_b, ticket_id=tid, body="spy")
    with pytest.raises(AuthorizationError):
        await services.tickets.close_ticket(actor_id=user_b, ticket_id=tid)
    with pytest.raises(AuthorizationError):
        await services.tickets.list_open_tickets(admin_id=user_b)

    # Admin replies & closes
    reply = await services.tickets.reply_ticket(actor_id=admin, ticket_id=tid, body="لطفاً DNS را تغییر دهید.")
    assert reply.message.is_from_admin is True
    closed = await services.tickets.close_ticket(actor_id=admin, ticket_id=tid)
    assert closed.status == TicketStatus.CLOSED.value

    # Cannot reply to closed ticket
    with pytest.raises(StateTransitionError):
        await services.tickets.reply_ticket(actor_id=user_a, ticket_id=tid, body="again")

    # Max open tickets cap (3) enforced
    for i in range(3):
        await services.tickets.create_ticket(user_id=user_a, subject=f"تیکت {i}", body="متن تست")
    with pytest.raises(ValidationError):
        await services.tickets.create_ticket(user_id=user_a, subject="تیکت اضافه", body="متن تست")


async def test_free_trial_encryption_at_rest_and_race_conditions(
    services: ServiceContainer,
    seeded_users: dict[str, int],
) -> None:
    admin = seeded_users["admin"]
    user_a = seeded_users["user_a"]
    # Explicitly enable free trial to verify encryption & concurrency when admin opts in
    object.__setattr__(services.settings, "enable_free_trial", True)

    # Non-admin blocked from adding/clearing trials
    with pytest.raises(AuthorizationError):
        await services.trials.add_trial_accounts(admin_id=user_a, raw_payloads=["vless://hack"])
    with pytest.raises(AuthorizationError):
        await services.trials.disable_available_trials(admin_id=user_a)

    add_res = await services.trials.add_trial_accounts(
        admin_id=admin,
        raw_payloads=[
            "vless://TRIAL-SECRET-1@trial.local:443",
            "vless://TRIAL-SECRET-1@trial.local:443",  # duplicate skipped
            "vless://TRIAL-SECRET-2@trial.local:443",
        ],
    )
    assert add_res.added_count == 2
    assert add_res.skipped_duplicates == 1

    # Verify encryption at rest in raw SQLite table
    async with services.db.session() as session:
        raw_rows = (await session.execute(text("SELECT encrypted_payload FROM trial_accounts"))).all()
        assert all(str(r[0]).startswith("gAAAAAB") for r in raw_rows)
        assert "TRIAL-SECRET-1" not in "\n".join(str(r[0]) for r in raw_rows)

    # Same user fires 10 simultaneous claim_trial calls -> ONLY 1 succeeds!
    same_user_res = await asyncio.gather(
        *(services.trials.claim_trial(user_id=user_a) for _ in range(10)),
        return_exceptions=True,
    )
    assert len([r for r in same_user_res if not isinstance(r, Exception)]) == 1
    assert len([r for r in same_user_res if isinstance(r, StateTransitionError)]) == 9

    # 6 different users race for the last 1 trial config -> ONLY 1 succeeds, 5 get OutOfStockError & keep eligibility!
    racers = [8500 + i for i in range(6)]
    for uid in racers:
        await services.users.upsert_user(user_id=uid, username=f"r{uid}", full_name=f"Racer {uid}")
    race_res = await asyncio.gather(
        *(services.trials.claim_trial(user_id=uid) for uid in racers),
        return_exceptions=True,
    )
    winners = [r for r in race_res if not isinstance(r, Exception)]
    oos = [r for r in race_res if isinstance(r, OutOfStockError)]
    assert len(winners) == 1
    assert len(oos) == 5
    winner_id = winners[0].trial.claimed_by_user_id
    for uid in racers:
        u = await services.users.get_user(uid)
        assert bool(u.has_claimed_trial) is (uid == winner_id)

    # Banned user cannot claim trial
    banned_uid = 8600
    await services.users.upsert_user(user_id=banned_uid, username="b", full_name="Banned")
    await services.users.set_ban_status(admin_id=admin, target_user_id=banned_uid, is_banned=True)
    with pytest.raises(BannedUserError):
        await services.trials.claim_trial(user_id=banned_uid)
