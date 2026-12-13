"""Security tests: SQL injection, HTML/XSS injection, encryption at rest, replay, and rate limits."""

from __future__ import annotations

import pytest
from sqlalchemy import text

from bot.core.exceptions import DuplicateSubmissionError, RateLimitExceededError, ValidationError
from bot.core.rate_limiter import SlidingWindowRateLimiter
from bot.core.validators import escape_html
from bot.db.models import DeliveryMode, ProductCategory
from bot.services.container import ServiceContainer


async def test_sql_injection_payloads_cannot_corrupt_database(
    services: ServiceContainer,
    seeded_users: dict[str, int],
) -> None:
    admin = seeded_users["admin"]
    sqli_payloads = [
        "'; DROP TABLE users; --",
        "1 OR 1=1; DELETE FROM orders; --",
        "' UNION SELECT encrypted_payload FROM inventory_items --",
    ]

    # Upsert user with malicious SQLi name/username
    for idx, payload in enumerate(sqli_payloads, start=5000):
        u = await services.users.upsert_user(user_id=idx, username=f"u{idx}", full_name=payload)
        assert u.full_name == payload

    # Create product with SQLi strings in title & description
    prod = await services.shop.create_product(
        admin_id=admin,
        category=ProductCategory.VPN,
        title=sqli_payloads[0],
        description=sqli_payloads[1],
        price_toman=50_000,
        delivery_mode=DeliveryMode.MANUAL,
    )
    assert prod.title == sqli_payloads[0]

    # Purchase with SQLi in customer_note
    await services.wallet.admin_adjust_balance(
        admin_id=admin, target_user_id=seeded_users["user_a"], delta=100_000, reason="fund"
    )
    res = await services.shop.purchase_product(
        user_id=seeded_users["user_a"],
        product_id=prod.id,
        customer_note=sqli_payloads[2],
    )
    assert res.order.customer_note == sqli_payloads[2]

    # Verify all core tables still exist and contain intact rows
    async with services.db.session() as session:
        user_cnt = await session.scalar(text("SELECT COUNT(*) FROM users"))
        order_cnt = await session.scalar(text("SELECT COUNT(*) FROM orders"))
        assert int(user_cnt) >= 7
        assert int(order_cnt) == 1

    # Tracking codes and coupon codes strictly reject SQLi syntax
    for payload in sqli_payloads:
        with pytest.raises(ValidationError):
            await services.wallet.create_deposit_request(
                user_id=seeded_users["user_a"],
                amount=50_000,
                receipt_file_id="f_sqli",
                receipt_file_unique_id=f"u_sqli_{hash(payload)}",
                tracking_code=payload,
            )


async def test_encryption_at_rest_leaves_zero_plaintext_in_raw_database(
    services: ServiceContainer,
    seeded_users: dict[str, int],
) -> None:
    """Raw SQL inspection verifies VPN configs & Gemini secrets are NEVER stored in plaintext."""
    admin = seeded_users["admin"]
    uid = seeded_users["user_a"]
    await services.wallet.admin_adjust_balance(
        admin_id=admin, target_user_id=uid, delta=500_000, reason="fund"
    )

    vpn_secret = "vless://ULTRA-SECRET-UUID-9999@secret-node.example:443#HiddenKey"
    gemini_secret = "gemini-vip@example.com | TopSecretPass!2026"

    vpn = await services.shop.create_product(
        admin_id=admin,
        category=ProductCategory.VPN,
        title="Encrypted VPN",
        description="Secure",
        price_toman=100_000,
        delivery_mode=DeliveryMode.AUTO_STOCK,
    )
    await services.shop.add_inventory_items(
        admin_id=admin, product_id=vpn.id, raw_payloads=[vpn_secret]
    )

    gemini = await services.shop.create_product(
        admin_id=admin,
        category=ProductCategory.GEMINI,
        title="Encrypted Gemini",
        description="Secure manual",
        price_toman=200_000,
        delivery_mode=DeliveryMode.MANUAL,
    )

    # Buy both & fulfill manual Gemini order
    p_vpn = await services.shop.purchase_product(user_id=uid, product_id=vpn.id)
    assert p_vpn.delivered_plaintext == vpn_secret

    p_gem = await services.shop.purchase_product(user_id=uid, product_id=gemini.id)
    await services.shop.fulfill_manual_order(
        admin_id=admin, order_id=p_gem.order.id, delivery_payload=gemini_secret
    )

    # Direct raw SQL scan across inventory_items, orders, and audit_logs
    async with services.db.session() as session:
        inv_rows = (await session.execute(text("SELECT encrypted_payload, payload_hash FROM inventory_items"))).all()
        ord_rows = (await session.execute(text("SELECT encrypted_delivery_payload FROM orders"))).all()
        audit_rows = (await session.execute(text("SELECT details_json FROM audit_logs"))).all()

    all_raw_strings = (
        [str(col) for row in inv_rows for col in row if col is not None]
        + [str(col) for row in ord_rows for col in row if col is not None]
        + [str(col) for row in audit_rows for col in row if col is not None]
    )
    joined = "\n".join(all_raw_strings)

    assert "ULTRA-SECRET-UUID-9999" not in joined
    assert "TopSecretPass!2026" not in joined
    assert "gemini-vip@example.com" not in joined
    # Confirm Fernet ciphertext prefix is present in encrypted columns
    assert any(str(row[0]).startswith("gAAAAAB") for row in inv_rows)
    assert all(str(row[0]).startswith("gAAAAAB") for row in ord_rows)


async def test_cross_account_receipt_and_tracking_code_replay_blocked(
    services: ServiceContainer,
    seeded_users: dict[str, int],
) -> None:
    """User B cannot replay User A's already approved or pending receipt/tracking code."""
    admin = seeded_users["admin"]
    user_a = seeded_users["user_a"]
    user_b = seeded_users["user_b"]

    dep_a = await services.wallet.create_deposit_request(
        user_id=user_a,
        amount=100_000,
        receipt_file_id="photo_a",
        receipt_file_unique_id="UNIQUE_RECEIPT_REPLAY_TEST",
        tracking_code="TRK-REPLAY-888",
    )
    await services.wallet.approve_deposit(admin_id=admin, deposit_id=dep_a.deposit.id)

    # User B tries to replay the exact same receipt image -> blocked!
    with pytest.raises(DuplicateSubmissionError):
        await services.wallet.create_deposit_request(
            user_id=user_b,
            amount=100_000,
            receipt_file_id="photo_b_copy",
            receipt_file_unique_id="UNIQUE_RECEIPT_REPLAY_TEST",
            tracking_code="TRK-DIFFERENT-999",
        )

    # User B tries to replay the exact same tracking code with a fresh photo -> blocked!
    with pytest.raises(DuplicateSubmissionError):
        await services.wallet.create_deposit_request(
            user_id=user_b,
            amount=100_000,
            receipt_file_id="photo_b_fresh",
            receipt_file_unique_id="FRESH_RECEIPT_B",
            tracking_code="trk-replay-888",
        )


def test_rate_limiter_sliding_window_and_memory_cap_against_dos() -> None:
    limiter = SlidingWindowRateLimiter(max_requests=3, window_seconds=10, max_tracked_keys=50)

    # First 3 requests at t=100 succeed, 4th fails
    limiter.check_and_record(1001, bucket="coupon", now=100.0)
    limiter.check_and_record(1001, bucket="coupon", now=101.0)
    limiter.check_and_record(1001, bucket="coupon", now=102.0)
    with pytest.raises(RateLimitExceededError) as exc_info:
        limiter.check_and_record(1001, bucket="coupon", now=103.0)
    assert exc_info.value.retry_after_seconds >= 7

    # After sliding window expires (t=111.0), user can make requests again
    limiter.check_and_record(1001, bucket="coupon", now=111.0)

    # Simulated botnet flood of 500 unique user IDs must not grow memory unbounded
    for fake_uid in range(1, 501):
        limiter.check_and_record(fake_uid, bucket="global", now=200.0 + (fake_uid * 0.05))
    assert len(limiter._buckets) <= 50  # strictly bounded by hard cap against OOM DoS


def test_html_injection_escaping_in_user_strings() -> None:
    malicious = '<a href="https://phishing.test">کلیک کن</a><script>alert(1)</script>'
    safe = escape_html(malicious)
    assert "<a " not in safe
    assert "<script>" not in safe
    assert "&lt;a href=&quot;https://phishing.test&quot;&gt;" in safe
