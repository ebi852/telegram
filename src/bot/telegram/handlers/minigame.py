"""In-chat tamper-proof mini-games: Daily Lucky Wheel & Server-Issued Lucky Dice."""

from __future__ import annotations

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery

from bot.core.exceptions import BotError
from bot.core.validators import format_toman
from bot.db.models import MiniGameType, User
from bot.services.container import ServiceContainer
from bot.telegram.callbacks import GameCB
from bot.telegram.keyboards import minigame_menu_keyboard

router = Router(name="minigame")


def _format_cooldown(seconds: int) -> str:
    if seconds <= 0:
        return "✅ آماده بازی"
    hours, rem = divmod(seconds, 3600)
    minutes, secs = divmod(rem, 60)
    return f"⏳ {hours:02d}:{minutes:02d}:{secs:02d}"


@router.callback_query(GameCB.filter(F.action == "menu"))
async def cb_game_menu(
    callback: CallbackQuery,
    state: FSMContext,
    services: ServiceContainer,
    db_user: User,
) -> None:
    await state.clear()
    fresh = await services.users.get_user(db_user.id) or db_user
    wheel_cd = await services.minigames.get_cooldown_remaining(
        user_id=db_user.id, game_type=MiniGameType.LUCKY_WHEEL
    )
    dice_cd = await services.minigames.get_cooldown_remaining(
        user_id=db_user.id, game_type=MiniGameType.LUCKY_DICE
    )
    cash_note = (
        "ℹ️ <i>نکته: جوایز نقدی کیف پول پس از اولین واریز تاییدشده فعال می‌شوند؛ "
        "پیش از آن، به‌جای جایزه نقدی «کد تخفیف اختصاصی» دریافت می‌کنید.</i>\n\n"
        if services.settings.minigame_require_deposit_for_cash
        else ""
    )
    text = (
        "🎮 <b>باشگاه مینی‌گیم و جوایز روزانه</b>\n\n"
        f"💳 موجودی فعلی شما: <b>{format_toman(int(fresh.balance))}</b>\n\n"
        f"🎡 <b>گردونه شانس روزانه:</b> {_format_cooldown(wheel_cd)}\n"
        "• جوایز: تا ۲۵٬۰۰۰ تومان اعتبار کیف پول یا کد تخفیف اختصاصی ۱۰٪ تا ۲۰٪\n\n"
        f"🎲 <b>تاس شانس روزانه:</b> {_format_cooldown(dice_cd)}\n"
        f"• عدد ۶: جایزه <b>{format_toman(services.settings.dice_win_reward_toman)}</b> نقدی کیف پول\n"
        "• عدد ۵: کد تخفیف اختصاصی <b>۱۰٪</b>\n\n"
        f"{cash_note}"
        "یکی از بازی‌ها را انتخاب کنید:"
    )
    await callback.answer()
    if callback.message:
        try:
            await callback.message.edit_text(text, reply_markup=minigame_menu_keyboard())
        except Exception:
            await callback.message.answer(text, reply_markup=minigame_menu_keyboard())


@router.callback_query(GameCB.filter(F.action == "wheel"))
async def cb_play_wheel(
    callback: CallbackQuery,
    services: ServiceContainer,
    db_user: User,
) -> None:
    try:
        services.sensitive_rate_limiter.check_and_record(db_user.id, bucket="game")
        result = await services.minigames.play_lucky_wheel(user_id=db_user.id)
    except BotError as exc:
        await callback.answer(exc.user_message[:200], show_alert=True)
        return

    await callback.answer("🎡 گردونه چرخید!")
    text = f"<b>{result.title}</b>\n\n{result.description}"
    if callback.message:
        await callback.message.answer(text, reply_markup=minigame_menu_keyboard())


@router.callback_query(GameCB.filter(F.action == "dice"))
async def cb_play_dice(
    callback: CallbackQuery,
    bot: Bot,
    services: ServiceContainer,
    db_user: User,
) -> None:
    try:
        services.sensitive_rate_limiter.check_and_record(db_user.id, bucket="game")
        await services.minigames.acquire_dice_slot(user_id=db_user.id)
    except BotError as exc:
        await callback.answer(exc.user_message[:200], show_alert=True)
        return

    chat_id = callback.message.chat.id if callback.message else db_user.id
    try:
        await callback.answer("🎲 در حال انداختن تاس...")
        # Only bot-initiated Telegram dice values are accepted (immune to forwarded/spoofed dice)
        dice_msg = await bot.send_dice(chat_id=chat_id, emoji="🎲")
        dice_value = dice_msg.dice.value if dice_msg.dice else 0

        result = await services.minigames.resolve_lucky_dice(
            user_id=db_user.id,
            dice_value=dice_value,
            is_server_issued=True,
        )
    except BotError as exc:
        await bot.send_message(chat_id=chat_id, text=exc.user_message)
        return
    finally:
        services.minigames.release_dice_slot(user_id=db_user.id)

    text = f"<b>{result.title}</b>\n\n{result.description}"
    await bot.send_message(chat_id=chat_id, text=text, reply_markup=minigame_menu_keyboard())
