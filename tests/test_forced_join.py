"""Tests for forced Telegram channel join service, fail-closed policy, caching, and middleware."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

from aiogram.types import CallbackQuery, Message

from bot.services.container import ServiceContainer
from bot.telegram.callbacks import NavCB
from bot.telegram.middlewares.forced_join import ForcedJoinMiddleware
from tests.conftest import FakeBot, FakeChatMember


async def test_channel_membership_statuses_cache_and_fail_closed(
    services: ServiceContainer,
    seeded_users: dict[str, int],
) -> None:
    admin = seeded_users["admin"]
    uid = seeded_users["user_a"]

    ch1 = await services.channels.add_channel(
        admin_id=admin,
        chat_id="@chan_one",
        title="کانال اول",
        invite_link="https://t.me/chan_one",
    )
    ch2 = await services.channels.add_channel(
        admin_id=admin,
        chat_id="-1001999888777",
        title="کانال دوم",
        invite_link="https://t.me/+PrivateInvite123",
    )

    bot = FakeBot()

    # Not member of either -> blocked
    res = await services.channels.check_user_membership(bot=bot, user_id=uid)
    assert res.is_member is False
    assert {c.id for c in res.missing_channels} == {ch1.id, ch2.id}

    # Member of ch1, restricted(is_member=False) in ch2 -> still blocked on ch2 only
    bot.member_map[("@chan_one", uid)] = FakeChatMember(status="member")
    bot.member_map[("-1001999888777", uid)] = FakeChatMember(status="restricted", is_member=False)
    res2 = await services.channels.check_user_membership(bot=bot, user_id=uid)
    assert res2.is_member is False
    assert [c.id for c in res2.missing_channels] == [ch2.id]

    # Restricted with is_member=True in ch2 -> ALLOWED!
    bot.member_map[("-1001999888777", uid)] = FakeChatMember(status="restricted", is_member=True)
    res3 = await services.channels.check_user_membership(bot=bot, user_id=uid)
    assert res3.is_member is True
    assert res3.missing_channels == []

    # Second check hits positive TTL cache (no additional Telegram API calls)
    calls_before = bot.get_chat_member_calls
    res_cached = await services.channels.check_user_membership(bot=bot, user_id=uid)
    assert res_cached.is_member is True
    assert bot.get_chat_member_calls == calls_before

    # Bypass cache detects user kicked from ch2
    bot.member_map[("-1001999888777", uid)] = FakeChatMember(status="kicked", is_member=False)
    res_kicked = await services.channels.check_user_membership(
        bot=bot, user_id=uid, bypass_cache=True
    )
    assert res_kicked.is_member is False
    assert [c.id for c in res_kicked.missing_channels] == [ch2.id]

    # Fail-closed when Telegram API errors out
    bot.member_map[("@chan_one", uid)] = RuntimeError("Telegram API timeout")
    bot.member_map[("-1001999888777", uid)] = FakeChatMember(status="member")
    res_err = await services.channels.check_user_membership(bot=bot, user_id=uid, bypass_cache=True)
    assert res_err.is_member is False
    assert res_err.verification_error is True
    assert [c.id for c in res_err.missing_channels] == [ch1.id]

    # Admin always bypasses forced join
    res_admin = await services.channels.check_user_membership(bot=bot, user_id=admin)
    assert res_admin.is_member is True

    # Disabling a channel removes it from requirements and invalidates cache
    await services.channels.toggle_channel(admin_id=admin, channel_id=ch1.id, is_active=False)
    res_after_toggle = await services.channels.check_user_membership(bot=bot, user_id=uid)
    assert res_after_toggle.is_member is True


async def test_forced_join_middleware_blocks_unjoined_and_allows_after_join(
    services: ServiceContainer,
    seeded_users: dict[str, int],
) -> None:
    admin = seeded_users["admin"]
    uid = seeded_users["user_a"]

    await services.channels.add_channel(
        admin_id=admin,
        chat_id="@must_join_ch",
        title="کانال اجباری",
        invite_link="https://t.me/must_join_ch",
    )

    bot = FakeBot()
    mw = ForcedJoinMiddleware(services)
    next_handler = AsyncMock(return_value="HANDLER_RAN")

    # 1. Message blocked when user hasn't joined
    fake_msg = AsyncMock(spec=Message)
    fake_msg.from_user = SimpleNamespace(id=uid, is_bot=False)
    fake_msg.answer = AsyncMock()
    result = await mw(next_handler, fake_msg, {"bot": bot, "is_admin": False})
    assert result is None
    next_handler.assert_not_awaited()
    fake_msg.answer.assert_awaited_once()

    # 2. Callback blocked (including recheck_join while still not joined)
    fake_cb = AsyncMock(spec=CallbackQuery)
    fake_cb.from_user = SimpleNamespace(id=uid, is_bot=False)
    fake_cb.data = NavCB(action="recheck_join").pack()
    fake_cb.answer = AsyncMock()
    fake_cb.message = AsyncMock()
    fake_cb.message.edit_text = AsyncMock()
    result_cb = await mw(next_handler, fake_cb, {"bot": bot, "is_admin": False})
    assert result_cb is None
    next_handler.assert_not_awaited()
    fake_cb.answer.assert_awaited_once()

    # 3. User joins channel -> recheck_join passes through to handler!
    bot.member_map[("@must_join_ch", uid)] = FakeChatMember(status="member")
    result_ok = await mw(next_handler, fake_cb, {"bot": bot, "is_admin": False})
    assert result_ok == "HANDLER_RAN"
    next_handler.assert_awaited_once()


async def test_forced_join_preserves_referral_deep_link_and_minigame_notice(
    services: ServiceContainer,
    seeded_users: dict[str, int],
) -> None:
    from aiogram.fsm.context import FSMContext
    from aiogram.fsm.storage.base import StorageKey
    from aiogram.fsm.storage.memory import MemoryStorage

    from bot.telegram.handlers import minigame as minigame_handlers

    admin = seeded_users["admin"]
    referrer = seeded_users["user_a"]
    newcomer = seeded_users["user_b"]

    await services.channels.add_channel(
        admin_id=admin,
        chat_id="-1008899001122",
        title="کانال رسمی",
        invite_link="https://t.me/+2D2_nHdwDsZhYTNk",
    )

    bot = FakeBot()
    mw = ForcedJoinMiddleware(services)
    next_handler = AsyncMock(return_value="HANDLER_RAN")

    # Unjoined user clicks referral link /start ref_<referrer> -> blocked by forced join, YET referral is preserved!
    ref_msg = AsyncMock(spec=Message)
    ref_msg.from_user = SimpleNamespace(id=newcomer, is_bot=False)
    ref_msg.text = f"/start ref_{referrer}"
    ref_msg.answer = AsyncMock()

    res = await mw(next_handler, ref_msg, {"bot": bot, "is_admin": False})
    assert res is None
    next_handler.assert_not_awaited()
    ref_msg.answer.assert_awaited_once()

    refreshed = await services.users.get_user(newcomer)
    assert refreshed is not None
    assert refreshed.referred_by == referrer

    # Minigame menu clearly notes first-deposit rule for cash rewards when enabled
    cb = AsyncMock(spec=CallbackQuery)
    cb.from_user = SimpleNamespace(id=newcomer)
    cb.answer = AsyncMock()
    cb.message = AsyncMock()
    cb.message.edit_text = AsyncMock()
    fsm = FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=1, chat_id=newcomer, user_id=newcomer))
    await minigame_handlers.cb_game_menu(cb, fsm, services, refreshed)
    menu_text = cb.message.edit_text.call_args.args[0]
    assert "اولین واریز تاییدشده" in menu_text
