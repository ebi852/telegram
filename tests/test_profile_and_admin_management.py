"""Tests for multi-admin env parsing, schema migration, gender/nickname discount gate, and admin VPN/Gemini editor."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiosqlite
import pytest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import CallbackQuery, Message

from bot.config import Settings
from bot.core.crypto import PayloadCipher
from bot.core.exceptions import (
    AuthorizationError,
    BannedUserError,
    ProfileIncompleteError,
    ValidationError,
)
from bot.db.engine import DatabaseManager
from bot.db.models import DeliveryMode, ProductCategory, UserGender
from bot.services.container import ServiceContainer
from bot.telegram.callbacks import AdminCB, ProductCB, ProfileCB
from bot.telegram.handlers import admin as admin_handlers
from bot.telegram.handlers import shop as shop_handlers
from bot.telegram.handlers import start as start_handlers
from bot.telegram.states import CheckoutStates, ProfileStates


def _make_fsm(storage: MemoryStorage, user_id: int) -> FSMContext:
    return FSMContext(storage=storage, key=StorageKey(bot_id=1, chat_id=user_id, user_id=user_id))


def test_admin_ids_env_parsing_supports_multiple_formats(monkeypatch: pytest.MonkeyPatch) -> None:
    key = PayloadCipher.generate_key()
    token = "123456789:TEST_TOKEN_ABCDEFGHIJKLMNOPQRSTUVWXYZ123456"
    monkeypatch.setenv("BOT_TOKEN", token)
    monkeypatch.setenv("ENCRYPTION_KEY", key)

    # Comma-separated multi-admin IDs (previously failed with pydantic-settings JSON decode!)
    monkeypatch.setenv("ADMIN_IDS", "111111, 222222, 111111")
    s1 = Settings(_env_file=None)
    assert s1.admin_ids == (111111, 222222)
    assert s1.is_admin(222222) is True

    # JSON array style
    monkeypatch.setenv("ADMIN_IDS", "[333333, 444444]")
    s2 = Settings(_env_file=None)
    assert s2.admin_ids == (333333, 444444)

    # Persian numerals
    monkeypatch.setenv("ADMIN_IDS", "۱۲۳۴۵۶, ۶۵۴۳۲۱")
    s3 = Settings(_env_file=None)
    assert s3.admin_ids == (123456, 654321)


async def test_sqlite_schema_migration_adds_profile_columns_without_data_loss(
    tmp_path: Path,
) -> None:
    db_file = tmp_path / "legacy_bot.db"
    # Simulate an older DB created before `nickname` and `gender` columns existed
    async with aiosqlite.connect(db_file) as conn:
        await conn.execute(
            """
            CREATE TABLE users (
                id BIGINT PRIMARY KEY,
                username VARCHAR(64),
                full_name VARCHAR(255) NOT NULL,
                balance BIGINT NOT NULL DEFAULT 0,
                is_banned BOOLEAN NOT NULL DEFAULT 0,
                ban_reason VARCHAR(255),
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL,
                last_seen_at DATETIME NOT NULL
            )
            """
        )
        await conn.execute(
            """
            INSERT INTO users (id, username, full_name, balance, is_banned, created_at, updated_at, last_seen_at)
            VALUES (4242, 'legacy', 'Legacy User', 125000, 0, '2026-01-01 00:00:00', '2026-01-01 00:00:00', '2026-01-01 00:00:00')
            """
        )
        await conn.commit()

    manager = DatabaseManager(f"sqlite+aiosqlite:///{db_file.as_posix()}")
    await manager.init_db()

    settings = Settings(
        bot_token="123456789:TEST_TOKEN_ABCDEFGHIJKLMNOPQRSTUVWXYZ123456",
        admin_ids=(9001,),
        encryption_key=PayloadCipher.generate_key(),
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        seed_sample_products=False,
    )
    container = ServiceContainer.build(settings, db=manager)

    legacy_user = await container.users.get_user(4242)
    assert legacy_user is not None
    assert legacy_user.balance == 125_000
    assert legacy_user.nickname is None
    assert legacy_user.gender is None

    updated = await container.users.update_profile(
        user_id=4242, gender=UserGender.FEMALE, nickname="Niloofar"
    )
    assert updated.balance == 125_000
    assert updated.gender == UserGender.FEMALE.value
    assert updated.nickname == "Niloofar"
    await manager.dispose()


async def test_coupon_requires_gender_and_nickname_profile_completion_end_to_end(
    services: ServiceContainer,
    seeded_users: dict[str, int],
) -> None:
    admin = seeded_users["admin"]
    new_uid = 7777
    await services.users.upsert_user(user_id=new_uid, username="fresh_user", full_name="Fresh")
    await services.wallet.admin_adjust_balance(
        admin_id=admin, target_user_id=new_uid, delta=200_000, reason="fund"
    )

    vpn = await services.shop.create_product(
        admin_id=admin,
        category=ProductCategory.VPN,
        title="VPN Discount Test",
        description="Fast",
        price_toman=100_000,
        delivery_mode=DeliveryMode.MANUAL,
    )
    await services.coupons.create_coupon(
        admin_id=admin, code="WELCOME20", discount_percent=20, max_uses=5
    )

    # 1. Service-level gate: missing both gender & nickname -> ProfileIncompleteError!
    with pytest.raises(ProfileIncompleteError):
        await services.shop.get_checkout_preview(
            user_id=new_uid, product_id=vpn.id, coupon_code="WELCOME20"
        )
    with pytest.raises(ProfileIncompleteError):
        await services.shop.purchase_product(
            user_id=new_uid,
            product_id=vpn.id,
            coupon_code="WELCOME20",
            buyer_email="fresh@example.com",
        )

    # 2. Interactive Telegram checkout flow: clicking Apply Coupon prompts for gender -> nickname -> coupon!
    storage = MemoryStorage()
    fsm = _make_fsm(storage, new_uid)
    user_obj = await services.users.get_user(new_uid)
    assert user_obj is not None

    apply_cb = AsyncMock(spec=CallbackQuery)
    apply_cb.answer = AsyncMock()
    apply_cb.message = AsyncMock()
    apply_cb.message.answer = AsyncMock()
    await shop_handlers.cb_apply_coupon(
        apply_cb, ProductCB(action="apply_coupon", product_id=vpn.id), fsm, services, user_obj
    )
    assert "پسر" in apply_cb.message.answer.call_args.args[0]
    assert "دختر" in apply_cb.message.answer.call_args.args[0]

    # User picks "دختر" (FEMALE) -> transitions automatically to waiting_nickname!
    pick_cb = AsyncMock(spec=CallbackQuery)
    pick_cb.answer = AsyncMock()
    pick_cb.message = AsyncMock()
    pick_cb.message.edit_text = AsyncMock()
    await start_handlers.cb_pick_gender(
        pick_cb, ProfileCB(action="pick_gender", value=UserGender.FEMALE.value), fsm, services, user_obj
    )
    assert await fsm.get_state() == ProfileStates.waiting_nickname.state

    # Still incomplete (nickname missing) -> service still rejects coupon!
    with pytest.raises(ProfileIncompleteError):
        await services.shop.purchase_product(
            user_id=new_uid,
            product_id=vpn.id,
            coupon_code="WELCOME20",
            buyer_email="fresh@example.com",
        )

    # Invalid nickname (symbols-only / too short) rejected
    bad_nick_msg = AsyncMock(spec=Message)
    bad_nick_msg.text = "!!!"
    bad_nick_msg.answer = AsyncMock()
    await start_handlers.msg_set_nickname(bad_nick_msg, fsm, services, user_obj)
    assert "❌" in bad_nick_msg.answer.call_args.args[0]
    assert await fsm.get_state() == ProfileStates.waiting_nickname.state

    # Valid nickname (with HTML tags to verify escaping!) -> transitions seamlessly to waiting_coupon!
    good_nick_msg = AsyncMock(spec=Message)
    good_nick_msg.text = "<b>Mina</b>"
    good_nick_msg.answer = AsyncMock()
    await start_handlers.msg_set_nickname(good_nick_msg, fsm, services, user_obj)
    assert await fsm.get_state() == CheckoutStates.waiting_coupon.state
    assert "&lt;b&gt;Mina&lt;/b&gt;" in good_nick_msg.answer.call_args.args[0]

    # Now submitting the coupon succeeds!
    coupon_msg = AsyncMock(spec=Message)
    coupon_msg.text = "WELCOME20"
    coupon_msg.answer = AsyncMock()
    await shop_handlers.msg_coupon_code(coupon_msg, fsm, services, user_obj)
    assert "اعمال شد" in coupon_msg.answer.call_args.args[0]
    assert "80,000 تومان" in coupon_msg.answer.call_args.args[0]

    # /myid shows numeric ID & admin status cleanly
    myid_msg = AsyncMock(spec=Message)
    myid_msg.answer = AsyncMock()
    await start_handlers.cmd_myid(myid_msg, user_obj, is_admin=False)
    assert str(new_uid) in myid_msg.answer.call_args.args[0]
    assert "ADMIN_IDS" in myid_msg.answer.call_args.args[0]

    # Banned user cannot update profile
    await services.users.set_ban_status(admin_id=admin, target_user_id=new_uid, is_banned=True)
    with pytest.raises(BannedUserError):
        await services.users.update_profile(user_id=new_uid, nickname="BannedTry")


async def test_admin_wizard_creates_gemini_and_vpn_and_updates_vpn_services(
    services: ServiceContainer,
    seeded_users: dict[str, int],
) -> None:
    admin = seeded_users["admin"]
    attacker = seeded_users["user_a"]
    admin_obj = await services.users.get_user(admin)
    assert admin_obj is not None
    storage = MemoryStorage()
    fsm = _make_fsm(storage, admin)

    # 1. Step-by-step wizard: Create a new GEMINI item from Admin Panel
    start_cb = AsyncMock(spec=CallbackQuery)
    start_cb.from_user = SimpleNamespace(id=admin)
    start_cb.answer = AsyncMock()
    start_cb.message = AsyncMock()
    start_cb.message.answer = AsyncMock()
    await admin_handlers.cb_wizard_start(
        start_cb, AdminCB(action="wizard_start", extra=ProductCategory.GEMINI.value), fsm, services, True
    )

    for text, handler in [
        ("Gemini Ultra 1M", admin_handlers.msg_wizard_title),
        ("تحویل آنی + پشتیبانی کامل", admin_handlers.msg_wizard_description),
        ("420000", admin_handlers.msg_wizard_price),
    ]:
        m = AsyncMock(spec=Message)
        m.from_user = SimpleNamespace(id=admin)
        m.text = text
        m.answer = AsyncMock()
        await handler(m, fsm, services, True)

    mode_cb = AsyncMock(spec=CallbackQuery)
    mode_cb.from_user = SimpleNamespace(id=admin)
    mode_cb.answer = AsyncMock()
    mode_cb.message = AsyncMock()
    mode_cb.message.edit_text = AsyncMock()
    await admin_handlers.cb_wizard_mode(
        mode_cb,
        AdminCB(action="wizard_mode", extra=DeliveryMode.AUTO_OR_MANUAL.value),
        fsm,
        services,
        True,
    )

    days_msg = AsyncMock(spec=Message)
    days_msg.from_user = SimpleNamespace(id=admin)
    days_msg.text = "30"
    days_msg.answer = AsyncMock()
    await admin_handlers.msg_wizard_days(days_msg, fsm, services, admin_obj, True)
    assert "Gemini Ultra 1M" in days_msg.answer.call_args.args[0]

    gemini_items = await services.shop.list_products(category=ProductCategory.GEMINI, active_only=False)
    assert len(gemini_items) == 1
    assert gemini_items[0].product.price_toman == 420_000

    # 2. Step-by-step wizard: Create a new VPN service (includes traffic GB step!)
    await admin_handlers.cb_wizard_start(
        start_cb, AdminCB(action="wizard_start", extra=ProductCategory.VPN.value), fsm, services, True
    )
    for text, handler in [
        ("VPN آلمان ۵۰ گیگ", admin_handlers.msg_wizard_title),
        ("سرور اختصاصی پرسرعت", admin_handlers.msg_wizard_description),
        ("150000", admin_handlers.msg_wizard_price),
    ]:
        m = AsyncMock(spec=Message)
        m.from_user = SimpleNamespace(id=admin)
        m.text = text
        m.answer = AsyncMock()
        await handler(m, fsm, services, True)

    await admin_handlers.cb_wizard_mode(
        mode_cb, AdminCB(action="wizard_mode", extra=DeliveryMode.AUTO_STOCK.value), fsm, services, True
    )
    days_vpn = AsyncMock(spec=Message)
    days_vpn.from_user = SimpleNamespace(id=admin)
    days_vpn.text = "30"
    days_vpn.answer = AsyncMock()
    await admin_handlers.msg_wizard_days(days_vpn, fsm, services, admin_obj, True)

    gb_vpn = AsyncMock(spec=Message)
    gb_vpn.from_user = SimpleNamespace(id=admin)
    gb_vpn.text = "50"
    gb_vpn.answer = AsyncMock()
    await admin_handlers.msg_wizard_traffic(gb_vpn, fsm, services, admin_obj, True)

    vpn_items = await services.shop.list_products(category=ProductCategory.VPN, active_only=False)
    assert len(vpn_items) == 1
    vpn_id = vpn_items[0].product.id
    assert vpn_items[0].product.traffic_gb == 50

    # 3. Update VPN service fields directly via Admin Panel callbacks/handlers!
    for field, new_val in [
        ("title", "VPN آلمان ۱۰۰ گیگ آپدیت‌شده"),
        ("price", "210000"),
        ("desc", "نسخه جدید با پینگ پایین"),
        ("days", "60"),
        ("gb", "100"),
    ]:
        edit_cb = AsyncMock(spec=CallbackQuery)
        edit_cb.from_user = SimpleNamespace(id=admin)
        edit_cb.answer = AsyncMock()
        edit_cb.message = AsyncMock()
        edit_cb.message.answer = AsyncMock()
        await admin_handlers.cb_edit_product_field_start(
            edit_cb, AdminCB(action="edit_prod", target_id=vpn_id, extra=field), fsm, services, True
        )
        val_msg = AsyncMock(spec=Message)
        val_msg.from_user = SimpleNamespace(id=admin)
        val_msg.text = new_val
        val_msg.answer = AsyncMock()
        await admin_handlers.msg_edit_product_value(val_msg, fsm, services, admin_obj, True)
        assert "بروزرسانی شد" in val_msg.answer.call_args.args[0]

    # Change delivery mode & toggle inactive -> active, add stock & clear stock
    set_mode_cb = AsyncMock(spec=CallbackQuery)
    set_mode_cb.from_user = SimpleNamespace(id=admin)
    set_mode_cb.answer = AsyncMock()
    set_mode_cb.message = AsyncMock()
    set_mode_cb.message.edit_text = AsyncMock()
    await admin_handlers.cb_set_product_mode(
        set_mode_cb,
        AdminCB(action="set_mode", target_id=vpn_id, extra=DeliveryMode.AUTO_OR_MANUAL.value),
        services,
        admin_obj,
        True,
    )

    await services.shop.add_inventory_items(
        admin_id=admin,
        product_id=vpn_id,
        raw_payloads=["vless://old-cfg-1@node:443", "vless://old-cfg-2@node:443"],
    )
    assert (await services.shop.get_product(vpn_id)).available_stock == 2

    clear_cb = AsyncMock(spec=CallbackQuery)
    clear_cb.from_user = SimpleNamespace(id=admin)
    clear_cb.answer = AsyncMock()
    clear_cb.message = AsyncMock()
    clear_cb.message.edit_text = AsyncMock()
    await admin_handlers.cb_clear_stock(
        clear_cb, AdminCB(action="clear_stock", target_id=vpn_id), services, admin_obj, True
    )
    updated_vpn = await services.shop.get_product(vpn_id)
    assert updated_vpn.available_stock == 0
    assert updated_vpn.product.title == "VPN آلمان ۱۰۰ گیگ آپدیت‌شده"
    assert updated_vpn.product.price_toman == 210_000
    assert updated_vpn.product.duration_days == 60
    assert updated_vpn.product.traffic_gb == 100
    assert updated_vpn.product.delivery_mode == DeliveryMode.AUTO_OR_MANUAL.value

    # 4. RBAC security: non-admin MUST be blocked from update_product & disable_available_stock!
    with pytest.raises(AuthorizationError):
        await services.shop.update_product(
            admin_id=attacker, product_id=vpn_id, price_toman=1_000
        )
    with pytest.raises(AuthorizationError):
        await services.shop.disable_available_stock(admin_id=attacker, product_id=vpn_id)

    # Validation check: invalid nickname/field rejected cleanly
    with pytest.raises(ValidationError):
        await services.shop.update_product(admin_id=admin, product_id=vpn_id)
