"""Security tests: Concurrency, race conditions, double-spend, oversell, and replay locks."""

from __future__ import annotations

import asyncio

from sqlalchemy import func, select

from bot.core.exceptions import (
    CooldownActiveError,
    CouponError,
    DuplicateSubmissionError,
    InsufficientBalanceError,
    OutOfStockError,
    StateTransitionError,
)
from bot.db.models import (
    Coupon,
    DeliveryMode,
    DepositRequest,
    Order,
    ProductCategory,
    UserGender,
    WalletTransaction,
)
from bot.services.container import ServiceContainer


async def test_race_condition_wallet_double_spend_prevented(
    services: ServiceContainer,
    seeded_users: dict[str, int],
) -> None:
    """10 concurrent purchases on a 100k balance for a 100k item -> ONLY 1 succeeds, balance == 0."""
    admin = seeded_users["admin"]
    uid = seeded_users["user_a"]
    await services.wallet.admin_adjust_balance(
        admin_id=admin, target_user_id=uid, delta=100_000, reason="race test fund"
    )
    prod = await services.shop.create_product(
        admin_id=admin,
        category=ProductCategory.GEMINI,
        title="Gemini Race Plan",
        description="Test",
        price_toman=100_000,
        delivery_mode=DeliveryMode.MANUAL,
    )

    results = await asyncio.gather(
        *(services.shop.purchase_product(user_id=uid, product_id=prod.id) for _ in range(10)),
        return_exceptions=True,
    )
    successes = [r for r in results if not isinstance(r, Exception)]
    insufficient = [r for r in results if isinstance(r, InsufficientBalanceError)]

    assert len(successes) == 1
    assert len(insufficient) == 9
    assert (await services.users.get_user(uid)).balance == 0

    # Verify ledger sum equals exact user balance
    async with services.db.session() as session:
        ledger_sum = await session.scalar(
            select(func.sum(WalletTransaction.amount)).where(WalletTransaction.user_id == uid)
        )
        order_count = await session.scalar(
            select(func.count(Order.id)).where(Order.user_id == uid)
        )
        assert int(ledger_sum) == 0
        assert int(order_count) == 1


async def test_race_condition_last_stock_item_never_oversold(
    services: ServiceContainer,
    seeded_users: dict[str, int],
) -> None:
    """10 different funded users race for the last single VPN stock item -> ONLY 1 wins."""
    admin = seeded_users["admin"]
    vpn = await services.shop.create_product(
        admin_id=admin,
        category=ProductCategory.VPN,
        title="Limited VPN",
        description="Only 1 in stock",
        price_toman=50_000,
        delivery_mode=DeliveryMode.AUTO_STOCK,
    )
    await services.shop.add_inventory_items(
        admin_id=admin,
        product_id=vpn.id,
        raw_payloads=["vless://last-unique-config@vpn.local:443"],
    )

    buyer_ids = [2000 + i for i in range(10)]
    for bid in buyer_ids:
        await services.users.upsert_user(user_id=bid, username=f"b{bid}", full_name=f"Buyer {bid}")
        await services.wallet.admin_adjust_balance(
            admin_id=admin, target_user_id=bid, delta=50_000, reason="fund"
        )

    results = await asyncio.gather(
        *(
            services.shop.purchase_product(
                user_id=bid, product_id=vpn.id, buyer_email=f"buyer{bid}@example.com"
            )
            for bid in buyer_ids
        ),
        return_exceptions=True,
    )
    successes = [r for r in results if not isinstance(r, Exception)]
    oos_errors = [r for r in results if isinstance(r, OutOfStockError)]

    assert len(successes) == 1
    assert len(oos_errors) == 9
    assert successes[0].delivered_plaintext == "vless://last-unique-config@vpn.local:443"

    # The 9 losing buyers kept 100% of their 50,000 Toman balance
    winner_id = successes[0].order.user_id
    for bid in buyer_ids:
        bal = (await services.users.get_user(bid)).balance
        assert bal == (0 if bid == winner_id else 50_000)


async def test_race_condition_deposit_double_approval_blocked(
    services: ServiceContainer,
    seeded_users: dict[str, int],
) -> None:
    """10 concurrent admin approvals on the same deposit -> credited ONLY ONCE."""
    admin1 = seeded_users["admin"]
    admin2 = seeded_users["admin2"]
    uid = seeded_users["user_a"]

    created = await services.wallet.create_deposit_request(
        user_id=uid,
        amount=250_000,
        receipt_file_id="f_race",
        receipt_file_unique_id="u_race",
        tracking_code="RACE-APPROVE-1",
    )

    admins = [admin1 if i % 2 == 0 else admin2 for i in range(10)]
    results = await asyncio.gather(
        *(
            services.wallet.approve_deposit(admin_id=aid, deposit_id=created.deposit.id)
            for aid in admins
        ),
        return_exceptions=True,
    )
    successes = [r for r in results if not isinstance(r, Exception)]
    state_errors = [r for r in results if isinstance(r, StateTransitionError)]

    assert len(successes) == 1
    assert len(state_errors) == 9
    assert (await services.users.get_user(uid)).balance == 250_000


async def test_race_condition_order_double_refund_blocked(
    services: ServiceContainer,
    seeded_users: dict[str, int],
) -> None:
    """10 concurrent refunds on the same order -> refunded ONLY ONCE."""
    admin = seeded_users["admin"]
    uid = seeded_users["user_a"]
    await services.wallet.admin_adjust_balance(
        admin_id=admin, target_user_id=uid, delta=200_000, reason="fund"
    )
    prod = await services.shop.create_product(
        admin_id=admin,
        category=ProductCategory.GEMINI,
        title="Gemini Refund Test",
        description="Manual",
        price_toman=200_000,
        delivery_mode=DeliveryMode.MANUAL,
    )
    order = (await services.shop.purchase_product(user_id=uid, product_id=prod.id)).order
    assert (await services.users.get_user(uid)).balance == 0

    results = await asyncio.gather(
        *(
            services.shop.refund_order(admin_id=admin, order_id=order.id, reason="cancel")
            for _ in range(10)
        ),
        return_exceptions=True,
    )
    successes = [r for r in results if not isinstance(r, Exception)]
    state_errors = [r for r in results if isinstance(r, StateTransitionError)]

    assert len(successes) == 1
    assert len(state_errors) == 9
    assert (await services.users.get_user(uid)).balance == 200_000


async def test_race_condition_minigame_double_claim_blocked(
    services: ServiceContainer,
    seeded_users: dict[str, int],
) -> None:
    """10 concurrent daily wheel spins & 10 concurrent dice claims -> ONLY 1 succeeds each."""
    uid = seeded_users["user_a"]

    wheel_results = await asyncio.gather(
        *(services.minigames.play_lucky_wheel(user_id=uid) for _ in range(10)),
        return_exceptions=True,
    )
    assert len([r for r in wheel_results if not isinstance(r, Exception)]) == 1
    assert len([r for r in wheel_results if isinstance(r, CooldownActiveError)]) == 9

    dice_results = await asyncio.gather(
        *(
            services.minigames.resolve_lucky_dice(user_id=uid, dice_value=6, is_server_issued=True)
            for _ in range(10)
        ),
        return_exceptions=True,
    )
    assert len([r for r in dice_results if not isinstance(r, Exception)]) == 1
    assert len([r for r in dice_results if isinstance(r, CooldownActiveError)]) == 9


async def test_race_condition_single_use_coupon_and_duplicate_deposit(
    services: ServiceContainer,
    seeded_users: dict[str, int],
) -> None:
    """Concurrent use of max_uses=1 coupon and concurrent duplicate deposit submissions."""
    admin = seeded_users["admin"]
    prod = await services.shop.create_product(
        admin_id=admin,
        category=ProductCategory.VPN,
        title="Coupon Race VPN",
        description="Test",
        price_toman=100_000,
        delivery_mode=DeliveryMode.MANUAL,
    )
    coupon = await services.coupons.create_coupon(
        admin_id=admin, code="ONLYONE", discount_percent=50, max_uses=1
    )

    buyers = [3000 + i for i in range(8)]
    for bid in buyers:
        await services.users.upsert_user(user_id=bid, username=f"c{bid}", full_name=f"C {bid}")
        await services.users.update_profile(user_id=bid, gender=UserGender.MALE, nickname=f"Buyer{bid}")
        await services.wallet.admin_adjust_balance(
            admin_id=admin, target_user_id=bid, delta=100_000, reason="fund"
        )

    coupon_results = await asyncio.gather(
        *(
            services.shop.purchase_product(
                user_id=bid,
                product_id=prod.id,
                coupon_code="ONLYONE",
                buyer_email=f"buyer{bid}@example.com",
            )
            for bid in buyers
        ),
        return_exceptions=True,
    )
    assert len([r for r in coupon_results if not isinstance(r, Exception)]) == 1
    assert len([r for r in coupon_results if isinstance(r, CouponError)]) == 7
    async with services.db.session() as session:
        c_row = await session.get(Coupon, coupon.id)
        assert c_row.used_count == 1

    # Concurrent duplicate receipt submission across multiple requests -> only 1 persists
    dep_results = await asyncio.gather(
        *(
            services.wallet.create_deposit_request(
                user_id=buyers[i],
                amount=50_000,
                receipt_file_id=f"receipt_file_conc_{i}",
                receipt_file_unique_id="SHARED_RECEIPT_UNIQUE_ID",
                tracking_code=f"TRK-CONC-{i}",
            )
            for i in range(5)
        ),
        return_exceptions=True,
    )
    assert len([r for r in dep_results if not isinstance(r, Exception)]) == 1
    assert len([r for r in dep_results if isinstance(r, DuplicateSubmissionError)]) == 4
    async with services.db.session() as session:
        cnt = await session.scalar(
            select(func.count(DepositRequest.id)).where(
                DepositRequest.receipt_file_unique_id == "SHARED_RECEIPT_UNIQUE_ID"
            )
        )
        assert cnt == 1
