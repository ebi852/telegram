"""Deep adversarial penetration tests and mathematical ledger accounting invariants."""

from __future__ import annotations

import asyncio
import logging
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import CallbackQuery, Message
from pydantic import ValidationError as PydanticValidationError
from sqlalchemy import select

from bot.config import Settings
from bot.core.crypto import PayloadCipher
from bot.core.exceptions import PriceChangedError, ValidationError
from bot.core.logging_setup import RedactingFormatter, SecretRedactionFilter
from bot.core.validators import parse_non_negative_int, validate_receipt_file
from bot.db.models import (
    DeliveryMode,
    InventoryItem,
    InventoryStatus,
    Order,
    OrderStatus,
    ProductCategory,
    UserGender,
    WalletTransaction,
)
from bot.services.channel_service import ChannelService
from bot.services.container import ServiceContainer
from bot.telegram.callbacks import AdminCB, DepositCB
from bot.telegram.handlers import admin as admin_handlers
from bot.telegram.handlers import minigame as minigame_handlers
from bot.telegram.handlers import wallet as wallet_handlers
from bot.telegram.states import AdminStates, DepositStates
from tests.conftest import FakeBot, FakeChatMember


class SlowDiceBot(FakeBot):
    """Simulates real Telegram network latency during send_dice to expose TOCTOU races."""

    def __init__(self, *, dice_value: int = 6, fail_once: bool = False) -> None:
        super().__init__(dice_value_to_return=dice_value)
        self.send_dice_calls = 0
        self.fail_once = fail_once

    async def send_dice(self, chat_id: int, emoji: str = "🎲", **kwargs):
        self.send_dice_calls += 1
        await asyncio.sleep(0.05)
        if self.fail_once:
            self.fail_once = False
            raise RuntimeError("Transient Telegram API failure")
        return await super().send_dice(chat_id=chat_id, emoji=emoji, **kwargs)


async def test_dice_toctou_concurrent_spam_only_calls_send_dice_once(
    services: ServiceContainer,
    seeded_users: dict[str, int],
) -> None:
    """8 concurrent clicks on game:dice must invoke bot.send_dice ONLY ONCE and release lock on error."""
    uid = seeded_users["user_a"]
    user_obj = await services.users.get_user(uid)
    assert user_obj is not None

    # Unlock cash dice reward for uid via a real approved deposit
    dep = (
        await services.wallet.create_deposit_request(
            user_id=uid,
            amount=50_000,
            receipt_file_id="toctou_dice_file",
            receipt_file_unique_id="toctou_dice_uniq",
            tracking_code="TOCTOU-DICE-1",
        )
    ).deposit
    await services.wallet.approve_deposit(admin_id=seeded_users["admin"], deposit_id=dep.id)

    # 1. Verify lock is released cleanly if Telegram send_dice raises an exception
    flaky_bot = SlowDiceBot(dice_value=6, fail_once=True)
    cb_err = AsyncMock(spec=CallbackQuery)
    cb_err.answer = AsyncMock()
    cb_err.message = AsyncMock()
    cb_err.message.chat = SimpleNamespace(id=uid)
    with pytest.raises(RuntimeError):
        await minigame_handlers.cb_play_dice(cb_err, flaky_bot, services, user_obj)
    assert uid not in services.minigames._in_flight_dice_users
    assert (await services.users.get_user(uid)).balance == 50_000

    # Reset sensitive rate limiter so all 8 concurrent attempts test the TOCTOU lock directly
    services.sensitive_rate_limiter.reset_user(uid)
    services.sensitive_rate_limiter.max_requests = 20

    slow_bot = SlowDiceBot(dice_value=6)

    def _make_cb() -> AsyncMock:
        cb = AsyncMock(spec=CallbackQuery)
        cb.answer = AsyncMock()
        cb.message = AsyncMock()
        cb.message.chat = SimpleNamespace(id=uid)
        return cb

    await asyncio.gather(
        *(minigame_handlers.cb_play_dice(_make_cb(), slow_bot, services, user_obj) for _ in range(8))
    )

    assert slow_bot.send_dice_calls == 1
    assert (await services.users.get_user(uid)).balance == 50_000 + services.settings.dice_win_reward_toman
    assert uid not in services.minigames._in_flight_dice_users


async def test_price_change_during_checkout_blocks_silent_overcharge(
    services: ServiceContainer,
    seeded_users: dict[str, int],
) -> None:
    """If admin raises product price after checkout preview, old Buy button fails with PriceChangedError."""
    admin = seeded_users["admin"]
    uid = seeded_users["user_a"]
    await services.wallet.admin_adjust_balance(
        admin_id=admin, target_user_id=uid, delta=600_000, reason="fund"
    )
    prod = await services.shop.create_product(
        admin_id=admin,
        category=ProductCategory.GEMINI,
        title="Gemini Dynamic Price",
        description="Test",
        price_toman=100_000,
        delivery_mode=DeliveryMode.MANUAL,
    )
    coupon = await services.coupons.create_coupon(
        admin_id=admin, code="PRICE10", discount_percent=10, max_uses=2
    )

    # User sees preview: 100k - 10% = 90k
    preview = await services.shop.get_checkout_preview(
        user_id=uid, product_id=prod.id, coupon_code=coupon.code
    )
    assert preview.final_price == 90_000

    # Admin raises price to 400k before user clicks confirm
    await services.shop.update_product_price(
        admin_id=admin, product_id=prod.id, new_price_toman=400_000
    )

    # User confirms with stale expected_final_price=90_000 -> MUST FAIL cleanly!
    with pytest.raises(PriceChangedError) as exc_info:
        await services.shop.purchase_product(
            user_id=uid,
            product_id=prod.id,
            coupon_code=coupon.code,
            expected_final_price=90_000,
        )
    assert exc_info.value.expected_price == 90_000
    assert exc_info.value.actual_price == 360_000
    # Balance untouched & coupon NOT consumed!
    assert (await services.users.get_user(uid)).balance == 600_000
    new_preview = await services.shop.get_checkout_preview(
        user_id=uid, product_id=prod.id, coupon_code=coupon.code
    )
    assert new_preview.final_price == 360_000


async def test_forged_deposit_callbacks_spoofed_extensions_and_broken_fsm_blocked(
    services: ServiceContainer,
    seeded_users: dict[str, int],
) -> None:
    uid = seeded_users["user_a"]
    user_obj = await services.users.get_user(uid)
    assert user_obj is not None
    storage = MemoryStorage()
    fsm = FSMContext(storage=storage, key=StorageKey(bot_id=1, chat_id=uid, user_id=uid))
    bot = FakeBot()

    # 1. Forged callback amounts (-50000, 0, 500 below min, 999M above max) all rejected!
    for bad_amount in (-50_000, 0, 5_000, 999_000_000):
        cb = AsyncMock(spec=CallbackQuery)
        cb.answer = AsyncMock()
        cb.message = AsyncMock()
        await wallet_handlers.cb_deposit_quick(
            cb, DepositCB(action="quick", amount=bad_amount), fsm, services, user_obj
        )
        assert await fsm.get_state() is None
        assert "خارج از بازه" in cb.answer.call_args.args[0]

    # 2. Spoofed MIME type with dangerous file extensions rejected!
    for bad_name in ("invoice.exe", "receipt.svg", "phish.html", "script.js", "shell.php"):
        with pytest.raises(ValidationError):
            validate_receipt_file(
                is_photo=False,
                mime_type="image/jpeg",
                file_size=10_000,
                max_size_bytes=1_000_000,
                file_name=bad_name,
            )
    # Legitimate image filename allowed
    validate_receipt_file(
        is_photo=False,
        mime_type="image/png",
        file_size=10_000,
        max_size_bytes=1_000_000,
        file_name="bank_receipt.PNG",
    )

    # 3. Non-text (sticker/empty) message in waiting_tracking_code does NOT submit deposit!
    await fsm.set_state(DepositStates.waiting_tracking_code)
    await fsm.update_data(
        deposit_amount=50_000,
        receipt_file_id="valid_file_id_123",
        receipt_file_unique_id="valid_uniq_123",
    )
    sticker_msg = AsyncMock(spec=Message)
    sticker_msg.text = None
    sticker_msg.answer = AsyncMock()
    await wallet_handlers.msg_deposit_tracking(sticker_msg, fsm, bot, services, user_obj)
    assert len(await services.wallet.list_user_deposits(user_id=uid)) == 0
    assert await fsm.get_state() == DepositStates.waiting_tracking_code.state

    # 4. Corrupted/incomplete FSM state clears cleanly without raising KeyError!
    await fsm.set_data({"deposit_amount": 50_000})  # missing receipt keys
    txt_msg = AsyncMock(spec=Message)
    txt_msg.text = "TRK-99999"
    txt_msg.answer = AsyncMock()
    await wallet_handlers.msg_deposit_tracking(txt_msg, fsm, bot, services, user_obj)
    assert await fsm.get_state() is None
    assert "منقضی" in txt_msg.answer.call_args.args[0]


async def test_unicode_superscript_isdigit_and_payload_length_guards(
    services: ServiceContainer,
    seeded_users: dict[str, int],
) -> None:
    admin = seeded_users["admin"]
    admin_obj = await services.users.get_user(admin)
    assert admin_obj is not None

    # Unicode superscript "²" passes str.isdigit() in Python but MUST fail parse_non_negative_int
    for bad in ("²", "³", "-1", "12.5", "abc", ""):
        with pytest.raises(ValidationError):
            parse_non_negative_int(bad)
    assert parse_non_negative_int("۰") == 0
    assert parse_non_negative_int("۳۰") == 30

    # Admin coupon handler must NOT crash on unicode superscript input
    storage = MemoryStorage()
    fsm = FSMContext(storage=storage, key=StorageKey(bot_id=1, chat_id=admin, user_id=admin))
    await fsm.set_state(AdminStates.waiting_create_coupon_data)
    msg = AsyncMock(spec=Message)
    msg.from_user = SimpleNamespace(id=admin)
    msg.text = "TEST10 | 10 | 5 | ² | ²"
    msg.answer = AsyncMock()
    await admin_handlers.msg_create_coupon_data(msg, fsm, services, admin_obj, True)
    assert "❌" in msg.answer.call_args.args[0]

    # Telegram 4096-char headroom guard blocks >3000-char inventory payloads
    prod = await services.shop.create_product(
        admin_id=admin,
        category=ProductCategory.VPN,
        title="Size Check VPN",
        description="d",
        price_toman=50_000,
        delivery_mode=DeliveryMode.AUTO_STOCK,
    )
    with pytest.raises(ValidationError):
        await services.shop.add_inventory_items(
            admin_id=admin, product_id=prod.id, raw_payloads=["A" * 3500]
        )


async def test_unauthorized_admin_attempts_logged_in_audit_trail(
    services: ServiceContainer,
    seeded_users: dict[str, int],
) -> None:
    attacker = seeded_users["user_a"]
    admin = seeded_users["admin"]
    storage = MemoryStorage()
    fsm = FSMContext(storage=storage, key=StorageKey(bot_id=1, chat_id=attacker, user_id=attacker))

    msg = AsyncMock(spec=Message)
    msg.from_user = SimpleNamespace(id=attacker)
    msg.text = "/admin"
    msg.answer = AsyncMock()
    await admin_handlers.cmd_admin(msg, fsm, services, is_admin=False)

    cb = AsyncMock(spec=CallbackQuery)
    cb.from_user = SimpleNamespace(id=attacker)
    cb.data = AdminCB(action="approve_deposit", target_id=1).pack()
    cb.answer = AsyncMock()
    await admin_handlers.cb_admin_menu(cb, fsm, services, is_admin=True)  # spoofed True!

    logs = await services.audit.list_recent(admin_id=admin, limit=10)
    intrusion_logs = [entry for entry in logs if entry.action == "UNAUTHORIZED_ADMIN_ATTEMPT"]
    assert len(intrusion_logs) == 2
    assert all(entry.actor_id == attacker for entry in intrusion_logs)


def test_redacting_formatter_scrubs_secrets_in_full_exception_tracebacks() -> None:
    bot_tok = "987654321:ZZZ_TOP_SECRET_BOT_TOKEN_9876543210ABC"
    enc_key = PayloadCipher.generate_key()
    card = "6037-9975-4444-5555"

    redactor = SecretRedactionFilter(secrets=(bot_tok, enc_key, card))
    formatter = RedactingFormatter(redactor=redactor, fmt="%(levelname)s | %(message)s")

    try:
        raise RuntimeError(
            f"HTTP failure calling https://api.telegram.org/bot{bot_tok}/sendMessage "
            f"with key={enc_key} card={card}"
        )
    except RuntimeError:
        exc_info = sys.exc_info()

    record = logging.LogRecord(
        name="aiohttp",
        level=logging.ERROR,
        pathname=__file__,
        lineno=1,
        msg="Request failed",
        args=(),
        exc_info=exc_info,
    )
    rendered = formatter.format(record)
    assert bot_tok not in rendered
    assert enc_key not in rendered
    assert card not in rendered
    assert "[REDACTED]" in rendered


async def test_channel_positive_cache_bounded_against_oom_dos(
    services: ServiceContainer,
    seeded_users: dict[str, int],
) -> None:
    admin = seeded_users["admin"]
    bounded_channels = ChannelService(services.db, services.settings, max_cache_entries=25)
    await bounded_channels.add_channel(
        admin_id=admin,
        chat_id="@bounded_ch",
        title="Bounded Channel",
        invite_link="https://t.me/bounded_ch",
    )

    bot = FakeBot()
    for uid in range(10_000, 10_200):
        bot.member_map[("@bounded_ch", uid)] = FakeChatMember(status="member")
        res = await bounded_channels.check_user_membership(bot=bot, user_id=uid)
        assert res.is_member is True

    assert len(bounded_channels._positive_cache) <= 25


def test_database_url_scheme_validation_blocks_unsafe_drivers() -> None:
    with pytest.raises(PydanticValidationError):
        Settings(
            bot_token="123456789:VALID_TOKEN_1234567890ABCDEFGHIJKLMNOP",
            admin_ids=(1,),
            encryption_key=PayloadCipher.generate_key(),
            database_url="mysql+pymysql://root:pass@localhost/db",
        )


async def test_financial_accounting_ledger_chain_invariant_under_mixed_workload(
    services: ServiceContainer,
    seeded_users: dict[str, int],
) -> None:
    """Property-style mixed financial workload verifying unbroken ledger math & zero drift."""
    admin = seeded_users["admin"]
    users = [6001, 6002, 6003, 6004, 6005]
    for idx, u in enumerate(users):
        await services.users.upsert_user(user_id=u, username=f"u{u}", full_name=f"User {u}")
        await services.users.update_profile(
            user_id=u,
            gender=UserGender.MALE if idx % 2 == 0 else UserGender.FEMALE,
            nickname=f"Nick{u}",
        )

    vpn = await services.shop.create_product(
        admin_id=admin,
        category=ProductCategory.VPN,
        title="Invariant VPN",
        description="d",
        price_toman=75_000,
        delivery_mode=DeliveryMode.AUTO_OR_MANUAL,
    )
    gemini = await services.shop.create_product(
        admin_id=admin,
        category=ProductCategory.GEMINI,
        title="Invariant Gemini",
        description="d",
        price_toman=120_000,
        delivery_mode=DeliveryMode.MANUAL,
    )
    await services.shop.add_inventory_items(
        admin_id=admin,
        product_id=vpn.id,
        raw_payloads=[f"vless://inv-key-{i}@node.local:443" for i in range(4)],
    )
    await services.coupons.create_coupon(
        admin_id=admin, code="STRESS20", discount_percent=20, max_uses=10
    )

    # Mixed deposits (approve & reject), adjustments, games, purchases, fulfillments, refunds
    for idx, uid in enumerate(users):
        dep = (
            await services.wallet.create_deposit_request(
                user_id=uid,
                amount=250_000 + idx * 10_000,
                receipt_file_id=f"inv_receipt_file_{uid}",
                receipt_file_unique_id=f"inv_receipt_uniq_{uid}",
                tracking_code=f"INV-TRK-{uid}",
            )
        ).deposit
        await services.wallet.approve_deposit(admin_id=admin, deposit_id=dep.id)

        # Rejected deposit should not affect ledger
        rej = (
            await services.wallet.create_deposit_request(
                user_id=uid,
                amount=50_000,
                receipt_file_id=f"inv_rej_file_{uid}",
                receipt_file_unique_id=f"inv_rej_uniq_{uid}",
                tracking_code=f"INV-REJ-{uid}",
            )
        ).deposit
        await services.wallet.reject_deposit(admin_id=admin, deposit_id=rej.id, admin_note="bad")

        # Mini-games
        await services.minigames.play_lucky_wheel(user_id=uid)
        await services.minigames.resolve_lucky_dice(
            user_id=uid, dice_value=6 if idx % 2 == 0 else 5, is_server_issued=True
        )

        # Buy VPN (first 4 auto-stock, 5th falls back to manual)
        vpn_order = (
            await services.shop.purchase_product(
                user_id=uid,
                product_id=vpn.id,
                coupon_code="STRESS20",
                buyer_email=f"stress{uid}@example.com",
            )
        ).order
        # Buy Gemini manual
        gem_order = (
            await services.shop.purchase_product(
                user_id=uid,
                product_id=gemini.id,
                buyer_email=f"stress{uid}@example.com",
            )
        ).order

        if idx % 2 == 0:
            await services.shop.fulfill_manual_order(
                admin_id=admin, order_id=gem_order.id, delivery_payload=f"Gemini ok for {uid}"
            )
        else:
            await services.shop.refund_order(
                admin_id=admin, order_id=gem_order.id, reason="out of seats"
            )

        if idx == 0:
            await services.wallet.admin_adjust_balance(
                admin_id=admin, target_user_id=uid, delta=-15_000, reason="fee"
            )
        elif idx == 1:
            await services.wallet.admin_adjust_balance(
                admin_id=admin, target_user_id=uid, delta=+25_000, reason="bonus"
            )
        assert vpn_order.id > 0

    # Assert strict mathematical accounting invariants for EVERY user
    async with services.db.session() as session:
        for uid in users:
            user = await services.users.get_user(uid)
            assert user is not None and user.balance >= 0
            txs = list(
                (
                    await session.scalars(
                        select(WalletTransaction)
                        .where(WalletTransaction.user_id == uid)
                        .order_by(WalletTransaction.id.asc())
                    )
                ).all()
            )
            assert len(txs) >= 3
            assert txs[0].balance_before == 0
            running = 0
            for tx in txs:
                assert tx.balance_before == running
                running += int(tx.amount)
                assert tx.balance_after == running
                assert tx.balance_after >= 0
            assert running == int(user.balance)

        # Verify inventory uniqueness & encryption integrity
        sold_items = list(
            (
                await session.scalars(
                    select(InventoryItem).where(InventoryItem.status == InventoryStatus.SOLD.value)
                )
            ).all()
        )
        assert len(sold_items) == 4
        order_ids = [item.order_id for item in sold_items]
        assert len(set(order_ids)) == 4

        completed_orders = list(
            (
                await session.scalars(
                    select(Order).where(Order.status == OrderStatus.COMPLETED.value)
                )
            ).all()
        )
        for order in completed_orders:
            assert order.encrypted_delivery_payload is not None
            assert order.encrypted_delivery_payload.startswith("gAAAAAB")
            assert len(services.cipher.decrypt(order.encrypted_delivery_payload)) >= 5
