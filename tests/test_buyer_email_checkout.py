"""Tests for mandatory buyer email validation, single & cart checkout capture, clickable links, and CSV export."""

from __future__ import annotations

import csv
import io
from unittest.mock import AsyncMock

import pytest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import CallbackQuery, Message

from bot.core.exceptions import AuthorizationError, ValidationError
from bot.core.validators import validate_email
from bot.db.models import DeliveryMode, ProductCategory, UserGender
from bot.services.container import ServiceContainer
from bot.telegram.callbacks import CartCB, ProductCB
from bot.telegram.handlers import cart as cart_handlers
from bot.telegram.handlers import shop as shop_handlers
from bot.telegram.states import CartStates, CheckoutStates
from tests.conftest import FakeBot


def test_validate_email_accepts_valid_and_rejects_malicious_inputs() -> None:
    assert validate_email("  Ebi.User+Shop@Gmail.COM ") == "ebi.user+shop@gmail.com"
    assert validate_email("name_123@sub.domain.ir") == "name_123@sub.domain.ir"

    for bad in (
        "",
        "notanemail",
        "a@b",
        "user@localhost",
        "bad..dots@gmail.com",
        ".leading@gmail.com",
        "trailing.@gmail.com",
        "has space@gmail.com",
        "inject@gmail.com\r\nBcc:evil@x.com",
        "فارسی@gmail.com",
        "user@domain.123",
    ):
        with pytest.raises(ValidationError):
            validate_email(bad)


async def test_service_blocks_purchase_and_cart_checkout_without_email(
    services: ServiceContainer,
    seeded_users: dict[str, int],
) -> None:
    admin = seeded_users["admin"]
    no_email_uid = 93001
    await services.users.upsert_user(user_id=no_email_uid, username="noemail", full_name="No Email")
    await services.wallet.admin_adjust_balance(
        admin_id=admin, target_user_id=no_email_uid, delta=500_000, reason="fund"
    )
    prod = await services.shop.create_product(
        admin_id=admin,
        category=ProductCategory.GEMINI,
        title="Gemini Pro Email Required",
        description="d",
        price_toman=100_000,
        delivery_mode=DeliveryMode.MANUAL,
    )

    # Direct service bypass without email MUST fail!
    with pytest.raises(ValidationError):
        await services.shop.purchase_product(user_id=no_email_uid, product_id=prod.id)

    await services.cart.add_item(user_id=no_email_uid, product_id=prod.id, quantity=1)
    with pytest.raises(ValidationError):
        await services.cart.checkout_cart(user_id=no_email_uid)

    # Providing invalid email also fails cleanly
    with pytest.raises(ValidationError):
        await services.shop.purchase_product(
            user_id=no_email_uid, product_id=prod.id, buyer_email="bad-email"
        )
    assert (await services.users.get_user(no_email_uid)).balance == 500_000


async def test_interactive_single_and_cart_email_flow_admin_link_and_csv_export(
    services: ServiceContainer,
    seeded_users: dict[str, int],
) -> None:
    admin = seeded_users["admin"]
    buyer_uid = 94001
    await services.users.upsert_user(user_id=buyer_uid, username=None, full_name="NoUsername Buyer")
    await services.users.update_profile(
        user_id=buyer_uid, gender=UserGender.FEMALE, nickname="مریم"
    )
    await services.wallet.admin_adjust_balance(
        admin_id=admin, target_user_id=buyer_uid, delta=600_000, reason="fund"
    )

    gemini = await services.shop.create_product(
        admin_id=admin,
        category=ProductCategory.GEMINI,
        title="Gemini Email Flow",
        description="Manual",
        price_toman=150_000,
        delivery_mode=DeliveryMode.MANUAL,
    )

    storage = MemoryStorage()
    fsm = FSMContext(storage=storage, key=StorageKey(bot_id=1, chat_id=buyer_uid, user_id=buyer_uid))
    bot = FakeBot()
    buyer_obj = await services.users.get_user(buyer_uid)
    assert buyer_obj is not None

    # 1. Single purchase asks for email
    buy_cb = AsyncMock(spec=CallbackQuery)
    buy_cb.answer = AsyncMock()
    buy_cb.message = AsyncMock()
    buy_cb.message.answer = AsyncMock()
    await shop_handlers.cb_purchase_product(
        buy_cb, ProductCB(action="buy", product_id=gemini.id, expected_price=150_000), fsm, bot, services, buyer_obj
    )
    assert await fsm.get_state() == CheckoutStates.waiting_buyer_email.state

    # Invalid email keeps user in waiting_buyer_email state
    bad_msg = AsyncMock(spec=Message)
    bad_msg.text = "not_an_email"
    bad_msg.answer = AsyncMock()
    await shop_handlers.msg_purchase_buyer_email(bad_msg, fsm, bot, services, buyer_obj)
    assert "❌" in bad_msg.answer.call_args.args[0]
    assert await fsm.get_state() == CheckoutStates.waiting_buyer_email.state

    # Valid email completes purchase, notifies admin with clickable tg://user?id link & buyer email!
    good_msg = AsyncMock(spec=Message)
    good_msg.text = "Maryam.Shop@Gmail.com"
    good_msg.answer = AsyncMock()
    await shop_handlers.msg_purchase_buyer_email(good_msg, fsm, bot, services, buyer_obj)
    assert await fsm.get_state() is None
    assert "maryam.shop@gmail.com" in good_msg.answer.call_args.args[0]
    assert any(
        f'tg://user?id={buyer_uid}' in m["text"] and "maryam.shop@gmail.com" in m["text"]
        for m in bot.sent_messages
    )

    # 2. Cart checkout also prompts for email and accepts a new email
    await services.cart.add_item(user_id=buyer_uid, product_id=gemini.id, quantity=2)
    cart_cb = AsyncMock(spec=CallbackQuery)
    cart_cb.answer = AsyncMock()
    cart_cb.message = AsyncMock()
    cart_cb.message.answer = AsyncMock()
    await cart_handlers.cb_cart_checkout(
        cart_cb, CartCB(action="checkout", expected_price=300_000), fsm, bot, services, buyer_obj
    )
    assert await fsm.get_state() == CartStates.waiting_buyer_email.state

    cart_email_msg = AsyncMock(spec=Message)
    cart_email_msg.text = "maryam.second@gmail.com"
    cart_email_msg.answer = AsyncMock()
    await cart_handlers.msg_cart_buyer_email(cart_email_msg, fsm, bot, services, buyer_obj)
    assert await fsm.get_state() is None
    assert (await services.users.get_user(buyer_uid)).balance == 150_000

    # 3. Verify CSV exports contain exact `buyer_email` and `email` columns!
    orders_rep = await services.exports.export_orders_csv(admin_id=admin)
    order_rows = list(csv.DictReader(io.StringIO(orders_rep.content_bytes.decode("utf-8-sig"))))
    emails_in_orders = {r["buyer_email"] for r in order_rows}
    assert "maryam.shop@gmail.com" in emails_in_orders
    assert "maryam.second@gmail.com" in emails_in_orders

    users_rep = await services.exports.export_users_csv(admin_id=admin)
    user_rows = list(csv.DictReader(io.StringIO(users_rep.content_bytes.decode("utf-8-sig"))))
    m_row = next(r for r in user_rows if int(r["user_id"]) == buyer_uid)
    assert m_row["email"] == "maryam.second@gmail.com"
    assert m_row["gender"] == "دختر"
    assert m_row["nickname"] == "مریم"


async def test_gui_html_dashboard_export_renders_tables_escapes_xss_and_blocks_non_admins(
    services: ServiceContainer,
    seeded_users: dict[str, int],
) -> None:
    admin = seeded_users["admin"]
    user_a = seeded_users["user_a"]

    # Non-admin strictly blocked
    with pytest.raises(AuthorizationError):
        await services.exports.export_gui_html_report(admin_id=user_a)

    # Plant XSS payloads in nickname & customer_note and a secret VPN config in stock
    await services.users.update_profile(
        user_id=user_a,
        gender=UserGender.MALE,
        nickname='<script>alert("xss")</script>',
    )
    await services.wallet.admin_adjust_balance(
        admin_id=admin, target_user_id=user_a, delta=300_000, reason="fund"
    )
    vpn = await services.shop.create_product(
        admin_id=admin,
        category=ProductCategory.VPN,
        title="GUI VPN Plan",
        description="d",
        price_toman=100_000,
        delivery_mode=DeliveryMode.AUTO_STOCK,
    )
    await services.shop.add_inventory_items(
        admin_id=admin,
        product_id=vpn.id,
        raw_payloads=["vless://SECRET-GUI-VPN-KEY-999@node:443"],
    )
    await services.shop.purchase_product(
        user_id=user_a,
        product_id=vpn.id,
        buyer_email="gui.buyer@gmail.com",
        customer_note='<img src=x onerror=alert(1)>',
    )
    await services.cart.add_item(
        user_id=seeded_users["user_b"],
        product_id=vpn.id,
        quantity=0 + 1,
        customer_note="</script><svg onload=alert(2)>",
    ) if (await services.shop.add_inventory_items(
        admin_id=admin, product_id=vpn.id, raw_payloads=["vless://SECOND-KEY@node:443"]
    )) else None

    report = await services.exports.export_gui_html_report(admin_id=admin)
    assert report.filename.endswith(".html")
    assert report.orders_count == 1
    assert report.carts_count == 1
    assert report.users_count >= 4

    html_text = report.content_bytes.decode("utf-8")
    assert 'dir="rtl"' in html_text
    assert "Content-Security-Policy" in html_text
    assert "gui.buyer@gmail.com" in html_text
    assert "GUI VPN Plan" in html_text
    # XSS payloads MUST be escaped, NEVER raw!
    assert '<script>alert("xss")</script>' not in html_text
    assert "&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;" in html_text
    assert "<img src=x onerror=alert(1)>" not in html_text
    assert "<svg onload=alert(2)>" not in html_text
    # Zero plaintext VPN secret leakage!
    assert "SECRET-GUI-VPN-KEY-999" not in html_text
    assert "SECOND-KEY" not in html_text
