"""Comprehensive tests for native colored buttons, Premium Accounts pack, numeric manual_stock, and timers."""

from __future__ import annotations

import asyncio
import sqlite3
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import CallbackQuery, Message

from bot.config import Settings
from bot.core.crypto import PayloadCipher
from bot.core.exceptions import (
    AuthorizationError,
    OutOfStockError,
    PriceChangedError,
    ValidationError,
)
from bot.core.validators import format_remaining_timer
from bot.db.engine import DatabaseManager
from bot.db.models import (
    DeliveryMode,
    OrderStatus,
    Product,
    ProductCategory,
    User,
    utcnow,
)
from bot.db.seed import seed_initial_data
from bot.services.container import ServiceContainer
from bot.telegram.callbacks import AdminCB
from bot.telegram.handlers import admin as admin_handlers
from bot.telegram.handlers import shop as shop_handlers
from bot.telegram.keyboards import (
    admin_category_products_keyboard,
    admin_deposit_review_keyboard,
    admin_menu_keyboard,
    admin_order_action_keyboard,
    admin_product_manage_keyboard,
    cancel_flow_keyboard,
    cart_keyboard,
    main_menu_keyboard,
    product_checkout_keyboard,
    product_list_keyboard,
)

VALID_STYLES = {"primary", "success", "danger"}


def _make_fsm(storage: MemoryStorage, user_id: int) -> FSMContext:
    return FSMContext(storage=storage, key=StorageKey(bot_id=1, chat_id=user_id, user_id=user_id))


def _extract_styles(markup) -> set[str]:
    dumped = markup.model_dump(exclude_none=True)
    styles: set[str] = set()
    for row in dumped["inline_keyboard"]:
        for btn in row:
            if "style" in btn:
                styles.add(btn["style"])
    return styles


def _extract_texts(markup) -> list[str]:
    return [btn.text for row in markup.inline_keyboard for btn in row]


def _extract_callbacks(markup) -> list[str]:
    return [btn.callback_data or "" for row in markup.inline_keyboard for btn in row]


@pytest.mark.asyncio
async def test_native_colored_buttons_across_keyboards(
    services: ServiceContainer,
    seeded_users: dict[str, int],
) -> None:
    admin = seeded_users["admin"]
    uid = seeded_users["user_a"]

    main_kb = main_menu_keyboard(is_admin=True, enable_free_trial=False)
    main_styles = _extract_styles(main_kb)
    assert main_styles == VALID_STYLES
    main_texts = _extract_texts(main_kb)
    assert any("اکانت‌های پرمیوم" in t for t in main_texts)
    assert not any("جمنای" in t or "Gemini" in t for t in main_texts)
    assert "nav:premium" in _extract_callbacks(main_kb)

    assert _extract_styles(cancel_flow_keyboard()) == {"danger"}

    adm_kb = admin_menu_keyboard()
    assert _extract_styles(adm_kb) == VALID_STYLES
    assert any("پرمیوم" in t for t in _extract_texts(adm_kb))
    assert any("موجودی عددی محصولات" in t for t in _extract_texts(adm_kb))
    assert any("manual_stock_menu" in cb for cb in _extract_callbacks(adm_kb))

    prod = await services.shop.create_product(
        admin_id=admin,
        category=ProductCategory.PREMIUM,
        title="اشتراک ChatGPT Plus",
        description="فعالسازی روی ایمیل",
        price_toman=490_000,
        delivery_mode=DeliveryMode.MANUAL,
        manual_stock=8,
        sale_price_toman=390_000,
        sale_ends_at=utcnow() + timedelta(hours=6),
        available_until=utcnow() + timedelta(hours=24),
    )
    items = await services.shop.list_products(category=ProductCategory.PREMIUM, active_only=True)
    list_kb = product_list_keyboard(items, category=ProductCategory.PREMIUM)
    assert "success" in _extract_styles(list_kb)
    assert any("🔥" in t and "ظرفیت: 8" in t for t in _extract_texts(list_kb))

    await services.wallet.admin_adjust_balance(
        admin_id=admin, target_user_id=uid, delta=1_000_000, reason="fund"
    )
    preview = await services.shop.get_checkout_preview(user_id=uid, product_id=prod.id)
    checkout_kb = product_checkout_keyboard(preview)
    assert {"primary", "success"}.issubset(_extract_styles(checkout_kb))

    await services.cart.add_item(user_id=uid, product_id=prod.id, quantity=1)
    cart_prev = await services.cart.get_cart_preview(user_id=uid)
    assert _extract_styles(cart_keyboard(cart_prev)) == VALID_STYLES

    cat_kb = admin_category_products_keyboard(items, category=ProductCategory.PREMIUM)
    assert {"primary", "success"}.issubset(_extract_styles(cat_kb))
    assert any(
        "Gemini Pro" in t and "ChatGPT" in t and "Canva" in t and "Muse" in t and "Grok" in t
        for t in _extract_texts(cat_kb)
    )

    prod_kb = admin_product_manage_keyboard(items[0])
    assert _extract_styles(prod_kb) == VALID_STYLES
    prod_cbs = _extract_callbacks(prod_kb)
    assert any("manual_stock" in cb for cb in prod_cbs)
    assert any("quick_stock" in cb for cb in prod_cbs)
    assert any("avail_timer" in cb for cb in prod_cbs)
    assert any("sale_timer" in cb for cb in prod_cbs)

    fake_dep = SimpleNamespace(id=7, amount=100_000)
    fake_ord = SimpleNamespace(id=9)
    assert _extract_styles(admin_deposit_review_keyboard(fake_dep)) == {"success", "danger"}
    assert _extract_styles(admin_order_action_keyboard(fake_ord)) == {"success", "danger"}


@pytest.mark.asyncio
async def test_premium_pack_seeding_and_legacy_gemini_sqlite_migration(tmp_path: Path) -> None:
    # 1. Seed fresh database with seed_sample_products=True -> ChatGPT, Canva, Muse, Grok must exist
    fresh_db_path = tmp_path / "fresh.db"
    fresh_settings = Settings(
        bot_token="123456789:TEST_BOT_TOKEN_ABCDEFGHIJKLMNOPQRSTUVWXYZ12345",
        admin_ids=(9001,),
        encryption_key=PayloadCipher.generate_key(),
        database_url=f"sqlite+aiosqlite:///{fresh_db_path.as_posix()}",
        seed_sample_products=True,
    )
    fresh_db = DatabaseManager(fresh_settings.database_url)
    await fresh_db.init_db()
    await seed_initial_data(fresh_db, fresh_settings)
    fresh_services = ServiceContainer.build(fresh_settings, db=fresh_db)

    premium_items = await fresh_services.shop.list_products(
        category=ProductCategory.PREMIUM, active_only=False
    )
    titles = " | ".join(i.product.title for i in premium_items)
    assert len(premium_items) == 5
    for brand in ("Gemini Pro", "ChatGPT", "Canva", "Muse", "Grok"):
        assert brand in titles
    assert "Muse Pro" not in titles
    assert "اشتراک Muse (" in titles
    assert all(i.product.manual_stock is not None and i.product.manual_stock > 0 for i in premium_items)
    assert all(i.product.delivery_mode == DeliveryMode.MANUAL.value for i in premium_items)

    # Idempotent admin seeding returns 0 when already present; non-admin blocked
    assert await fresh_services.shop.seed_default_premium_pack(admin_id=9001) == 0
    with pytest.raises(AuthorizationError):
        await fresh_services.shop.seed_default_premium_pack(admin_id=1001)
    await fresh_db.dispose()

    # 2. Legacy SQLite migration: old tables without timer/manual_stock columns + 'GEMINI' rows
    legacy_db_path = tmp_path / "legacy_gemini.db"
    conn = sqlite3.connect(legacy_db_path)
    conn.executescript(
        """
        CREATE TABLE users (
            id BIGINT PRIMARY KEY,
            username VARCHAR(64),
            full_name VARCHAR(255) NOT NULL,
            nickname VARCHAR(64),
            gender VARCHAR(16),
            email VARCHAR(254),
            balance BIGINT NOT NULL DEFAULT 0,
            is_banned BOOLEAN NOT NULL DEFAULT 0,
            ban_reason VARCHAR(255),
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE products (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            category VARCHAR(16) NOT NULL,
            title VARCHAR(150) NOT NULL,
            description TEXT NOT NULL,
            price_toman BIGINT NOT NULL,
            duration_days INTEGER,
            traffic_gb INTEGER,
            delivery_mode VARCHAR(32) NOT NULL DEFAULT 'AUTO_OR_MANUAL',
            is_active BOOLEAN NOT NULL DEFAULT 1,
            sort_order INTEGER NOT NULL DEFAULT 100,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id BIGINT NOT NULL,
            product_id INTEGER NOT NULL,
            product_category VARCHAR(16) NOT NULL,
            product_title_snapshot VARCHAR(150) NOT NULL,
            unit_price_toman BIGINT NOT NULL,
            discount_amount BIGINT NOT NULL DEFAULT 0,
            final_price_toman BIGINT NOT NULL,
            coupon_id INTEGER,
            delivery_mode_used VARCHAR(32) NOT NULL,
            status VARCHAR(32) NOT NULL,
            encrypted_delivery_payload TEXT,
            customer_note VARCHAR(300),
            fulfilled_by BIGINT,
            fulfilled_at DATETIME,
            refunded_by BIGINT,
            refunded_at DATETIME,
            refund_reason VARCHAR(255),
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE coupons (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            code VARCHAR(40) UNIQUE NOT NULL,
            discount_percent INTEGER NOT NULL,
            max_discount_toman BIGINT,
            max_uses INTEGER NOT NULL DEFAULT 1,
            used_count INTEGER NOT NULL DEFAULT 0,
            owner_user_id BIGINT,
            category_restriction VARCHAR(16),
            expires_at DATETIME,
            is_active BOOLEAN NOT NULL DEFAULT 1,
            created_by BIGINT,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        INSERT INTO users (id, full_name) VALUES (555, 'Legacy Buyer');
        INSERT INTO products (id, category, title, description, price_toman)
            VALUES (1, 'GEMINI', 'Old Gemini Plan', 'Legacy desc', 300000);
        INSERT INTO orders (id, user_id, product_id, product_category, product_title_snapshot, unit_price_toman, final_price_toman, delivery_mode_used, status)
            VALUES (1, 555, 1, 'GEMINI', 'Old Gemini Plan', 300000, 300000, 'MANUAL', 'COMPLETED');
        INSERT INTO coupons (id, code, discount_percent, category_restriction)
            VALUES (1, 'OLDGEM10', 10, 'GEMINI');
        """
    )
    conn.commit()
    conn.close()

    migrated_db = DatabaseManager(f"sqlite+aiosqlite:///{legacy_db_path.as_posix()}")
    await migrated_db.init_db()
    await migrated_db.dispose()

    verify_conn = sqlite3.connect(legacy_db_path)
    prod_cols = {row[1] for row in verify_conn.execute("PRAGMA table_info(products)").fetchall()}
    assert {"manual_stock", "sale_price_toman", "sale_ends_at", "available_until"}.issubset(prod_cols)
    assert verify_conn.execute("SELECT category FROM products WHERE id=1").fetchone()[0] == "PREMIUM"
    assert verify_conn.execute("SELECT product_category FROM orders WHERE id=1").fetchone()[0] == "PREMIUM"
    assert verify_conn.execute("SELECT category_restriction FROM coupons WHERE id=1").fetchone()[0] == "PREMIUM"
    verify_conn.close()


@pytest.mark.asyncio
async def test_manual_stock_lifecycle_single_cart_and_refund_rules(
    services: ServiceContainer,
    seeded_users: dict[str, int],
) -> None:
    admin = seeded_users["admin"]
    user_a = seeded_users["user_a"]
    user_b = seeded_users["user_b"]

    await services.wallet.admin_adjust_balance(admin_id=admin, target_user_id=user_a, delta=2_000_000, reason="fund A")
    await services.wallet.admin_adjust_balance(admin_id=admin, target_user_id=user_b, delta=2_000_000, reason="fund B")

    chatgpt = await services.shop.create_product(
        admin_id=admin,
        category=ProductCategory.PREMIUM,
        title="اشتراک ChatGPT Plus ایمیلی",
        description="بدون لینک — فعالسازی روی ایمیل",
        price_toman=450_000,
        delivery_mode=DeliveryMode.MANUAL,
        manual_stock=2,
    )

    # 1. Single purchase decrements manual_stock from 2 -> 1
    first = await services.shop.purchase_product(user_id=user_a, product_id=chatgpt.id)
    assert first.order.status == OrderStatus.PENDING_FULFILLMENT.value
    after_1 = await services.shop.get_product(chatgpt.id)
    assert after_1.product.manual_stock == 1

    # 2. Cart blocks adding quantity > remaining manual_stock (2 > 1)
    with pytest.raises(OutOfStockError):
        await services.cart.add_item(user_id=user_b, product_id=chatgpt.id, quantity=2)

    # Cart adding 1 and checking out decrements manual_stock from 1 -> 0
    await services.cart.add_item(user_id=user_b, product_id=chatgpt.id, quantity=1)
    cart_res = await services.cart.checkout_cart(user_id=user_b)
    assert len(cart_res.items) == 1
    order_b = cart_res.items[0].order
    after_2 = await services.shop.get_product(chatgpt.id)
    assert after_2.product.manual_stock == 0
    assert not after_2.is_purchasable

    # 3. Attempting another purchase or preview fails with OutOfStockError
    with pytest.raises(OutOfStockError):
        await services.shop.get_checkout_preview(user_id=user_a, product_id=chatgpt.id)
    with pytest.raises(OutOfStockError):
        await services.shop.purchase_product(user_id=user_a, product_id=chatgpt.id)

    # 4. Refunding PENDING_FULFILLMENT manual order restores manual_stock: 0 -> 1
    await services.shop.refund_order(admin_id=admin, order_id=order_b.id, reason="لغو قبل از فعالسازی")
    after_refund_pending = await services.shop.get_product(chatgpt.id)
    assert after_refund_pending.product.manual_stock == 1

    # 5. Fulfilling order A (COMPLETED) then refunding MUST NOT restore manual_stock (stays 1)
    await services.shop.fulfill_manual_order(
        admin_id=admin, order_id=first.order.id, delivery_payload="Activated on user_a@example.com"
    )
    await services.shop.refund_order(admin_id=admin, order_id=first.order.id, reason="بازگشت وجه بعد از تحویل")
    after_refund_completed = await services.shop.get_product(chatgpt.id)
    assert after_refund_completed.product.manual_stock == 1

    # 6. Admin sets manual_stock=None (unlimited) -> purchases work without cap
    await services.shop.update_product(admin_id=admin, product_id=chatgpt.id, manual_stock=None)
    unlim_res = await services.shop.purchase_product(user_id=user_a, product_id=chatgpt.id)
    assert unlim_res.order.status == OrderStatus.PENDING_FULFILLMENT.value
    assert (await services.shop.get_product(chatgpt.id)).product.manual_stock is None


@pytest.mark.asyncio
async def test_manual_stock_concurrency_race_prevents_oversell(
    services: ServiceContainer,
    seeded_users: dict[str, int],
) -> None:
    admin = seeded_users["admin"]
    grok = await services.shop.create_product(
        admin_id=admin,
        category=ProductCategory.PREMIUM,
        title="اشتراک Grok آخرین ظرفیت",
        description="فعالسازی روی ایمیل — ظرفیت بسیار محدود",
        price_toman=500_000,
        delivery_mode=DeliveryMode.MANUAL,
        manual_stock=1,
    )

    buyer_ids = [8100 + i for i in range(10)]
    for bid in buyer_ids:
        await services.users.upsert_user(user_id=bid, username=f"buyer_{bid}", full_name=f"Buyer {bid}")
        await services.wallet.admin_adjust_balance(
            admin_id=admin, target_user_id=bid, delta=1_000_000, reason="race fund"
        )
        async with services.db.write_transaction() as session:
            u = await session.get(User, bid)
            assert u is not None
            u.email = f"buyer_{bid}@example.com"

    results = await asyncio.gather(
        *(services.shop.purchase_product(user_id=bid, product_id=grok.id) for bid in buyer_ids),
        return_exceptions=True,
    )

    successes = [r for r in results if not isinstance(r, BaseException)]
    out_of_stock_errors = [r for r in results if isinstance(r, OutOfStockError)]
    assert len(successes) == 1
    assert len(out_of_stock_errors) == 9

    final_prod = await services.shop.get_product(grok.id)
    assert final_prod.product.manual_stock == 0

    winner_id = successes[0].order.user_id
    for bid in buyer_ids:
        u = await services.users.get_user(bid)
        assert u is not None
        bal = int(u.balance)
        if bid == winner_id:
            assert bal == 500_000
        else:
            assert bal == 1_000_000


@pytest.mark.asyncio
async def test_availability_timer_and_timed_flash_sale_pricing_and_expiry(
    services: ServiceContainer,
    seeded_users: dict[str, int],
) -> None:
    admin = seeded_users["admin"]
    uid = seeded_users["user_a"]
    await services.wallet.admin_adjust_balance(admin_id=admin, target_user_id=uid, delta=2_000_000, reason="fund")

    now = utcnow()
    assert format_remaining_timer(now + timedelta(days=2, hours=3, minutes=15), now=now) == "2 روز و 3 ساعت"
    assert format_remaining_timer(now + timedelta(hours=4, minutes=20), now=now) == "4 ساعت و 20 دقیقه"
    assert format_remaining_timer(now - timedelta(seconds=1), now=now) == "منقضی شده"
    assert format_remaining_timer(None, now=now) is None

    canva = await services.shop.create_product(
        admin_id=admin,
        category=ProductCategory.PREMIUM,
        title="اشتراک Canva Pro ویژه",
        description="تخفیف تایمردار کانوا پرو",
        price_toman=200_000,
        delivery_mode=DeliveryMode.MANUAL,
        manual_stock=10,
        sale_price_toman=120_000,
        sale_ends_at=now + timedelta(hours=3),
        available_until=now + timedelta(hours=6),
    )

    await services.coupons.create_coupon(
        admin_id=admin,
        code="FLASH10",
        discount_percent=10,
        max_uses=5,
        expires_in_hours=12,
    )

    # 1. Active flash sale + timed coupon stack accurately (10% off 120k = 12k -> 108k)
    preview = await services.shop.get_checkout_preview(
        user_id=uid, product_id=canva.id, coupon_code="FLASH10"
    )
    assert preview.is_on_sale is True
    assert preview.base_price == 200_000
    assert preview.unit_price == 120_000
    assert preview.discount_amount == 12_000
    assert preview.final_price == 108_000
    assert preview.sale_ends_at is not None
    assert preview.available_until is not None
    assert preview.coupon_expires_at is not None

    checkout_text = shop_handlers._format_checkout_text(preview)
    assert "<s>" in checkout_text
    assert "فروش ویژه تایمردار" in checkout_text
    assert "مهلت باقی‌مانده موجودی" in checkout_text
    assert "ظرفیت باقی‌مانده" in checkout_text

    # Purchase charges timed sale price (120k)
    sale_purchase = await services.shop.purchase_product(
        user_id=uid, product_id=canva.id, expected_final_price=120_000
    )
    assert int(sale_purchase.order.final_price_toman) == 120_000

    # 2. Expire flash sale timer -> price automatically reverts to 200k & rejects stale 120k price!
    async with services.db.write_transaction() as session:
        p = await session.get(Product, canva.id)
        assert p is not None
        p.sale_ends_at = utcnow() - timedelta(minutes=1)

    reverted_preview = await services.shop.get_checkout_preview(user_id=uid, product_id=canva.id)
    assert reverted_preview.is_on_sale is False
    assert reverted_preview.unit_price == 200_000

    with pytest.raises(PriceChangedError):
        await services.shop.purchase_product(
            user_id=uid, product_id=canva.id, expected_final_price=120_000
        )

    # 3. Expire product availability timer -> hidden from active catalog & blocked from purchase/cart!
    await services.cart.add_item(user_id=uid, product_id=canva.id, quantity=1)
    async with services.db.write_transaction() as session:
        p = await session.get(Product, canva.id)
        assert p is not None
        p.available_until = utcnow() - timedelta(minutes=1)

    assert await services.shop.list_products(category=ProductCategory.PREMIUM, active_only=True) == []
    assert len(await services.shop.list_products(category=ProductCategory.PREMIUM, active_only=False)) == 1

    with pytest.raises(OutOfStockError):
        await services.shop.purchase_product(user_id=uid, product_id=canva.id)
    with pytest.raises(OutOfStockError):
        await services.cart.checkout_cart(user_id=uid)

    # 4. Invalid sale price >= base price is rejected
    with pytest.raises(ValidationError):
        await services.shop.update_product(
            admin_id=admin,
            product_id=canva.id,
            sale_price_toman=250_000,
            sale_ends_at=utcnow() + timedelta(hours=2),
        )


@pytest.mark.asyncio
async def test_admin_handlers_manual_stock_timers_seed_pack_rbac_and_gui_html(
    services: ServiceContainer,
    seeded_users: dict[str, int],
) -> None:
    admin = seeded_users["admin"]
    attacker = seeded_users["user_a"]
    admin_obj = await services.users.get_user(admin)
    assert admin_obj is not None

    # 1. Admin 1-click seeds Premium pack (ChatGPT, Canva, Muse, Grok)
    cb_seed = AsyncMock(spec=CallbackQuery)
    cb_seed.from_user = SimpleNamespace(id=admin)
    cb_seed.answer = AsyncMock()
    cb_seed.message = AsyncMock()
    cb_seed.message.edit_text = AsyncMock()
    await admin_handlers.cb_seed_premium_pack(cb_seed, services, admin_obj, True)

    premium_items = await services.shop.list_products(category=ProductCategory.PREMIUM, active_only=False)
    assert len(premium_items) == 5
    target = premium_items[0].product

    # 2. RBAC blocks non-admin from editing manual_stock, adjust_manual_stock, or timers
    with pytest.raises(AuthorizationError):
        await services.shop.update_product(admin_id=attacker, product_id=target.id, manual_stock=999)
    with pytest.raises(AuthorizationError):
        await services.shop.adjust_manual_stock(admin_id=attacker, product_id=target.id, delta=5)
    with pytest.raises(AuthorizationError):
        await services.shop.update_product(
            admin_id=attacker,
            product_id=target.id,
            available_until=utcnow() + timedelta(hours=5),
        )

    # 2b. Admin top-level numeric stock menu & 1-tap quick_stock (+/- buttons)
    cb_mstock = AsyncMock(spec=CallbackQuery)
    cb_mstock.from_user = SimpleNamespace(id=admin)
    cb_mstock.answer = AsyncMock()
    cb_mstock.message = AsyncMock()
    cb_mstock.message.edit_text = AsyncMock()
    await admin_handlers.cb_manual_stock_menu(cb_mstock, _make_fsm(MemoryStorage(), admin), services, True)
    assert "مدیریت سریع تعداد موجودی" in cb_mstock.message.edit_text.call_args.args[0]

    cb_quick = AsyncMock(spec=CallbackQuery)
    cb_quick.from_user = SimpleNamespace(id=admin)
    cb_quick.answer = AsyncMock()
    cb_quick.message = AsyncMock()
    cb_quick.message.edit_text = AsyncMock()
    before_q = (await services.shop.get_product(target.id)).product.manual_stock or 0
    await admin_handlers.cb_quick_manual_stock(
        cb_quick,
        AdminCB(action="quick_stock", target_id=target.id, extra="+5"),
        services,
        admin_obj,
        True,
    )
    assert (await services.shop.get_product(target.id)).product.manual_stock == before_q + 5
    await admin_handlers.cb_quick_manual_stock(
        cb_quick,
        AdminCB(action="quick_stock", target_id=target.id, extra="-1"),
        services,
        admin_obj,
        True,
    )
    assert (await services.shop.get_product(target.id)).product.manual_stock == before_q + 4

    # 3. Admin updates manual_stock, avail_timer, and sale_timer via FSM handlers
    storage = MemoryStorage()
    fsm = _make_fsm(storage, admin)

    async def _run_edit(field: str, value_text: str) -> None:
        start_cb = AsyncMock(spec=CallbackQuery)
        start_cb.from_user = SimpleNamespace(id=admin)
        start_cb.answer = AsyncMock()
        start_cb.message = AsyncMock()
        start_cb.message.answer = AsyncMock()
        await admin_handlers.cb_edit_product_field_start(
            start_cb,
            AdminCB(action="edit_prod", target_id=target.id, extra=field),
            fsm,
            services,
            True,
        )
        msg = AsyncMock(spec=Message)
        msg.from_user = SimpleNamespace(id=admin)
        msg.text = value_text
        msg.answer = AsyncMock()
        await admin_handlers.msg_edit_product_value(msg, fsm, services, admin_obj, True)

    await _run_edit("manual_stock", "33")
    assert (await services.shop.get_product(target.id)).product.manual_stock == 33

    # Relative +7 / -4 adjustments via text input
    await _run_edit("manual_stock", "+7")
    assert (await services.shop.get_product(target.id)).product.manual_stock == 40
    await _run_edit("manual_stock", "-7")
    assert (await services.shop.get_product(target.id)).product.manual_stock == 33

    await _run_edit("avail_timer", "48")
    assert (await services.shop.get_product(target.id)).product.available_until is not None

    await _run_edit("sale_timer", "350000 | 12")
    refreshed = await services.shop.get_product(target.id)
    assert refreshed.product.sale_price_toman == 350_000
    assert refreshed.is_on_sale is True
    card_text = admin_handlers._render_product_card(refreshed)
    assert "ظرفیت عددی دستی" in card_text
    assert "33 عدد" in card_text
    assert "تخفیف تایمردار فعال" in card_text
    assert "تایمر موجودی محصول" in card_text

    # Clear sale, availability timer, and set manual_stock unlimited
    await _run_edit("sale_timer", "0")
    await _run_edit("avail_timer", "0")
    await _run_edit("manual_stock", "نامحدود")
    cleared = (await services.shop.get_product(target.id)).product
    assert cleared.sale_price_toman is None
    assert cleared.sale_ends_at is None
    assert cleared.available_until is None
    assert cleared.manual_stock is None

    # 4. GUI HTML dashboard reflects PREMIUM category cleanly
    gui_report = await services.exports.export_gui_html_report(admin_id=admin)
    html_str = gui_report.content_bytes.decode("utf-8")
    assert 'value="PREMIUM"' in html_str
    assert "اکانت‌های پرمیوم" in html_str


@pytest.mark.asyncio
async def test_private_forced_channel_auto_bind_and_forward_binding(
    services: ServiceContainer,
    seeded_users: dict[str, int],
) -> None:
    admin = seeded_users["admin"]
    attacker = seeded_users["user_a"]
    admin_obj = await services.users.get_user(admin)
    assert admin_obj is not None
    assert services.settings.default_forced_channel_invite_link == "https://t.me/+2D2_nHdwDsZhYTNk"

    bot = AsyncMock()
    bot.get_me = AsyncMock(return_value=SimpleNamespace(id=777000))
    bot.send_message = AsyncMock()

    # 1. Attacker promoting bot in a random channel MUST be ignored & blocked!
    attacker_event = SimpleNamespace(
        chat=SimpleNamespace(id=-1001112223334, type="channel", title="Evil Channel", username=None),
        new_chat_member=SimpleNamespace(status="administrator"),
        from_user=SimpleNamespace(id=attacker, username="user_a"),
    )
    await admin_handlers.on_bot_promoted_in_channel(attacker_event, bot, services)
    assert await services.channels.list_active_channels() == []

    # 2. Superuser promoting bot in their private channel auto-binds with https://t.me/+2D2_nHdwDsZhYTNk
    admin_event = SimpleNamespace(
        chat=SimpleNamespace(id=-1009988776655, type="channel", title="کانال اصلی فروشگاه", username=None),
        new_chat_member=SimpleNamespace(status="administrator"),
        from_user=SimpleNamespace(id=admin, username="admin1"),
    )
    await admin_handlers.on_bot_promoted_in_channel(admin_event, bot, services)
    active = await services.channels.list_active_channels()
    assert len(active) == 1
    assert active[0].chat_id == "-1009988776655"
    assert active[0].invite_link == "https://t.me/+2D2_nHdwDsZhYTNk"
    assert bot.send_message.called

    # 3. 1-step forward binding inside /admin verifies bot admin status first!
    storage = MemoryStorage()
    fsm = _make_fsm(storage, admin)

    # 3a. Forward when bot is NOT admin -> rejected cleanly
    bot.get_chat_member = AsyncMock(return_value=SimpleNamespace(status="left"))
    fwd_not_admin = AsyncMock(spec=Message)
    fwd_not_admin.from_user = SimpleNamespace(id=admin)
    fwd_not_admin.text = None
    fwd_not_admin.forward_origin = SimpleNamespace(
        type="channel",
        chat=SimpleNamespace(id=-1007766554433, type="channel", title="کانال دوم", username=None),
    )
    fwd_not_admin.answer = AsyncMock()
    await admin_handlers.msg_add_channel_data(fwd_not_admin, fsm, services, admin_obj, True, bot=bot)
    assert "ادمین" in fwd_not_admin.answer.call_args.args[0]
    assert len(await services.channels.list_active_channels()) == 1

    # 3b. Forward when bot IS admin -> registers automatically with default private invite link!
    bot.get_chat_member = AsyncMock(return_value=SimpleNamespace(status="administrator"))
    fwd_ok = AsyncMock(spec=Message)
    fwd_ok.from_user = SimpleNamespace(id=admin)
    fwd_ok.text = None
    fwd_ok.forward_origin = SimpleNamespace(
        type="channel",
        chat=SimpleNamespace(id=-1007766554433, type="channel", title="کانال دوم", username=None),
    )
    fwd_ok.answer = AsyncMock()
    await admin_handlers.msg_add_channel_data(fwd_ok, fsm, services, admin_obj, True, bot=bot)
    active_after = await services.channels.list_active_channels()
    assert len(active_after) == 2
    assert any(c.chat_id == "-1007766554433" and c.invite_link == "https://t.me/+2D2_nHdwDsZhYTNk" for c in active_after)
