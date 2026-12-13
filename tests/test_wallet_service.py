"""Functional tests for WalletService, card-to-card deposits, and balance ledger integrity."""

from __future__ import annotations

import pytest

from bot.core.exceptions import (
    DuplicateSubmissionError,
    InsufficientBalanceError,
    StateTransitionError,
    ValidationError,
)
from bot.db.models import DepositStatus, WalletTxType
from bot.services.container import ServiceContainer


async def test_deposit_flow_balance_preview_and_approval(
    services: ServiceContainer,
    seeded_users: dict[str, int],
) -> None:
    uid = seeded_users["user_a"]
    admin = seeded_users["admin"]

    # Initial deposit preview shows 0 -> 150,000
    created = await services.wallet.create_deposit_request(
        user_id=uid,
        amount=150_000,
        receipt_file_id="file_id_1",
        receipt_file_unique_id="uniq_receipt_1",
        tracking_code="TRK-9001",
    )
    assert created.deposit.status == DepositStatus.PENDING.value
    assert created.current_balance == 0
    assert created.projected_balance == 150_000

    # Summary reflects pending deposit before approval
    summary_before = await services.users.get_wallet_summary(uid)
    assert summary_before.balance == 0
    assert summary_before.pending_deposits_count == 1
    assert summary_before.pending_deposits_total == 150_000

    # Admin approves
    reviewed = await services.wallet.approve_deposit(
        admin_id=admin,
        deposit_id=created.deposit.id,
        admin_note="Verified on bank SMS",
    )
    assert reviewed.deposit.status == DepositStatus.APPROVED.value
    assert reviewed.balance_before == 0
    assert reviewed.balance_after == 150_000

    # Summary reflects updated balance and ledger transaction
    summary_after = await services.users.get_wallet_summary(uid)
    assert summary_after.balance == 150_000
    assert summary_after.total_deposited == 150_000
    assert summary_after.pending_deposits_count == 0
    assert len(summary_after.recent_transactions) == 1
    assert summary_after.recent_transactions[0].tx_type == WalletTxType.DEPOSIT.value

    # Re-approving or rejecting an already approved deposit must fail
    with pytest.raises(StateTransitionError):
        await services.wallet.approve_deposit(admin_id=admin, deposit_id=created.deposit.id)
    with pytest.raises(StateTransitionError):
        await services.wallet.reject_deposit(admin_id=admin, deposit_id=created.deposit.id)


async def test_rejected_deposit_allows_clean_resubmission_while_active_blocks_duplicates(
    services: ServiceContainer,
    seeded_users: dict[str, int],
) -> None:
    uid = seeded_users["user_a"]
    admin = seeded_users["admin"]

    first = await services.wallet.create_deposit_request(
        user_id=uid,
        amount=50_000,
        receipt_file_id="file_1",
        receipt_file_unique_id="uniq_dup_test",
        tracking_code="REF12345",
    )

    # Duplicate receipt while PENDING must fail
    with pytest.raises(DuplicateSubmissionError):
        await services.wallet.create_deposit_request(
            user_id=uid,
            amount=50_000,
            receipt_file_id="file_1_again",
            receipt_file_unique_id="uniq_dup_test",
            tracking_code="REF99999",
        )

    # Duplicate tracking code while PENDING must fail
    with pytest.raises(DuplicateSubmissionError):
        await services.wallet.create_deposit_request(
            user_id=uid,
            amount=50_000,
            receipt_file_id="file_2",
            receipt_file_unique_id="uniq_other",
            tracking_code="ref12345",  # case-insensitive normalized duplicate
        )

    # Admin rejects the first deposit
    rejected = await services.wallet.reject_deposit(
        admin_id=admin,
        deposit_id=first.deposit.id,
        admin_note="مبلغ اشتباه بود",
    )
    assert rejected.status == DepositStatus.REJECTED.value

    # Now resubmitting with corrected amount succeeds
    second = await services.wallet.create_deposit_request(
        user_id=uid,
        amount=60_000,
        receipt_file_id="file_1",
        receipt_file_unique_id="uniq_dup_test",
        tracking_code="REF12345",
    )
    assert second.deposit.id != first.deposit.id
    assert second.deposit.status == DepositStatus.PENDING.value


async def test_max_pending_deposits_and_admin_balance_adjustments(
    services: ServiceContainer,
    seeded_users: dict[str, int],
) -> None:
    uid = seeded_users["user_a"]
    admin = seeded_users["admin"]

    # Fill up max_pending_deposits_per_user (3)
    for i in range(3):
        await services.wallet.create_deposit_request(
            user_id=uid,
            amount=20_000,
            receipt_file_id=f"receipt_file_{i}",
            receipt_file_unique_id=f"uniq_receipt_{i}",
            tracking_code=f"TRK000{i}",
        )

    # 4th pending deposit must be blocked
    with pytest.raises(ValidationError):
        await services.wallet.create_deposit_request(
            user_id=uid,
            amount=20_000,
            receipt_file_id="receipt_file_4",
            receipt_file_unique_id="uniq_receipt_4",
            tracking_code="TRK0004",
        )

    # Admin manual credit & debit
    user, tx = await services.wallet.admin_adjust_balance(
        admin_id=admin,
        target_user_id=uid,
        delta=80_000,
        reason="هدیه تست",
    )
    assert user.balance == 80_000
    assert tx.tx_type == WalletTxType.ADMIN_CREDIT.value

    # Debit more than available must fail and preserve balance
    with pytest.raises(InsufficientBalanceError):
        await services.wallet.admin_adjust_balance(
            admin_id=admin,
            target_user_id=uid,
            delta=-100_000,
            reason="کسر بیش از حد",
        )
    assert (await services.users.get_user(uid)).balance == 80_000

    # Valid debit succeeds
    user2, tx2 = await services.wallet.admin_adjust_balance(
        admin_id=admin,
        target_user_id=uid,
        delta=-30_000,
        reason="اصلاح حساب",
    )
    assert user2.balance == 50_000
    assert tx2.tx_type == WalletTxType.ADMIN_DEBIT.value
