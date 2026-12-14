"""Tests for Daily Lucky Wheel and Server-Issued Lucky Dice mini-games."""

from __future__ import annotations

import pytest

from bot.core.exceptions import CooldownActiveError, ValidationError
from bot.db.models import MiniGameType, RewardType
from bot.services.container import ServiceContainer


async def test_lucky_wheel_cooldown_and_reward_integrity(
    services: ServiceContainer,
    seeded_users: dict[str, int],
) -> None:
    uid = seeded_users["user_a"]
    assert await services.minigames.get_cooldown_remaining(user_id=uid, game_type=MiniGameType.LUCKY_WHEEL) == 0

    result = await services.minigames.play_lucky_wheel(user_id=uid)
    assert result.play.game_type == MiniGameType.LUCKY_WHEEL.value

    if result.play.reward_type == RewardType.WALLET_CREDIT.value:
        assert result.new_balance == result.play.reward_amount
        assert (await services.users.get_user(uid)).balance == result.play.reward_amount
    elif result.play.reward_type == RewardType.COUPON.value:
        assert result.coupon_code is not None
        coupons = await services.coupons.list_user_active_coupons(uid)
        assert any(c.code == result.coupon_code and c.owner_user_id == uid for c in coupons)
    else:
        assert result.new_balance == 0

    # Immediate second play must be blocked by 24h cooldown
    cd = await services.minigames.get_cooldown_remaining(user_id=uid, game_type=MiniGameType.LUCKY_WHEEL)
    assert cd > 23 * 3600
    with pytest.raises(CooldownActiveError):
        await services.minigames.play_lucky_wheel(user_id=uid)


async def test_lucky_dice_outcomes_and_anti_spoof_guards(
    services: ServiceContainer,
    seeded_users: dict[str, int],
) -> None:
    uid_a = seeded_users["user_a"]
    uid_b = seeded_users["user_b"]
    admin = seeded_users["admin"]

    # Spoofed/forwarded dice (is_server_issued=False) MUST be rejected
    with pytest.raises(ValidationError):
        await services.minigames.resolve_lucky_dice(
            user_id=uid_a, dice_value=6, is_server_issued=False
        )

    # Out-of-range dice value MUST be rejected
    for bad_val in (0, 7, -3):
        with pytest.raises(ValidationError):
            await services.minigames.resolve_lucky_dice(
                user_id=uid_a, dice_value=bad_val, is_server_issued=True
            )

    # Roll 6 -> Jackpot wallet credit (unlock cash reward with an approved deposit first)
    dep = (
        await services.wallet.create_deposit_request(
            user_id=uid_a,
            amount=50_000,
            receipt_file_id="dice_cash_unlock_file",
            receipt_file_unique_id="dice_cash_unlock_uniq",
            tracking_code="DICE-UNLOCK-1",
        )
    ).deposit
    await services.wallet.approve_deposit(admin_id=admin, deposit_id=dep.id)

    res_six = await services.minigames.resolve_lucky_dice(
        user_id=uid_a, dice_value=6, is_server_issued=True
    )
    assert res_six.play.reward_type == RewardType.WALLET_CREDIT.value
    assert res_six.new_balance == 50_000 + services.settings.dice_win_reward_toman
    assert (await services.users.get_user(uid_a)).balance == 50_000 + services.settings.dice_win_reward_toman

    # Cooldown prevents immediate replay
    with pytest.raises(CooldownActiveError):
        await services.minigames.assert_dice_available(user_id=uid_a)
    with pytest.raises(CooldownActiveError):
        await services.minigames.resolve_lucky_dice(
            user_id=uid_a, dice_value=6, is_server_issued=True
        )

    # Roll 5 for user B -> personal 10% coupon
    res_five = await services.minigames.resolve_lucky_dice(
        user_id=uid_b, dice_value=5, is_server_issued=True
    )
    assert res_five.play.reward_type == RewardType.COUPON.value
    assert res_five.coupon_code is not None
    assert (await services.users.get_user(uid_b)).balance == 0

    # Roll 2 for admin -> NONE reward, still enforces cooldown
    res_miss = await services.minigames.resolve_lucky_dice(
        user_id=admin, dice_value=2, is_server_issued=True
    )
    assert res_miss.play.reward_type == RewardType.NONE.value
    with pytest.raises(CooldownActiveError):
        await services.minigames.resolve_lucky_dice(
            user_id=admin, dice_value=6, is_server_issued=True
        )
