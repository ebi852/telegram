"""Wallet balance inspection and card-to-card deposit submission workflow."""

from __future__ import annotations

import logging

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.core.exceptions import BotError
from bot.core.validators import (
    escape_html,
    format_toman,
    parse_positive_int,
    validate_receipt_file,
    validate_tracking_code,
)
from bot.db.models import User, WalletTxType
from bot.services.container import ServiceContainer
from bot.telegram.callbacks import DepositCB, NavCB
from bot.telegram.keyboards import (
    admin_deposit_review_keyboard,
    back_home_keyboard,
    cancel_flow_keyboard,
    deposit_amount_presets_keyboard,
    wallet_menu_keyboard,
)
from bot.telegram.states import DepositStates

logger = logging.getLogger(__name__)
router = Router(name="wallet")

_TX_LABELS = {
    WalletTxType.DEPOSIT.value: "➕ شارژ کیف پول",
    WalletTxType.PURCHASE.value: "🛒 خرید محصول",
    WalletTxType.REFUND.value: "↩️ بازگشت وجه",
    WalletTxType.GAME_REWARD.value: "🎁 جایزه مینی‌گیم",
    WalletTxType.REFERRAL_BONUS.value: "🤝 پورسانت زیرمجموعه‌گیری",
    WalletTxType.ADMIN_CREDIT.value: "⬆️ افزایش توسط ادمین",
    WalletTxType.ADMIN_DEBIT.value: "⬇️ کسر توسط ادمین",
}


async def _render_wallet_text(services: ServiceContainer, user_id: int) -> str:
    summary = await services.users.get_wallet_summary(user_id, tx_limit=8)
    lines = [
        "💳 <b>کیف پول و وضعیت موجودی شما</b>\n",
        f"• موجودی قابل استفاده: <b>{format_toman(summary.balance)}</b>",
        f"• مجموع واریزهای تاییدشده: {format_toman(summary.total_deposited)}",
        f"• مجموع خریدها: {format_toman(summary.total_spent)}",
    ]
    if summary.pending_deposits_count > 0:
        lines.append(
            f"• ⏳ واریز در انتظار تایید: <b>{summary.pending_deposits_count} مورد</b> "
            f"({format_toman(summary.pending_deposits_total)})"
        )

    if summary.recent_transactions:
        lines.append("\n🧾 <b>آخرین تراکنش‌ها:</b>")
        for tx in summary.recent_transactions:
            sign = "+" if tx.amount > 0 else ""
            label = _TX_LABELS.get(tx.tx_type, tx.tx_type)
            lines.append(
                f"• {label}: <b>{sign}{tx.amount:,} ت</b> (مانده: {tx.balance_after:,} ت)"
            )
    else:
        lines.append("\n🧾 هنوز تراکنشی ثبت نشده است.")

    return "\n".join(lines)


@router.message(Command("wallet"))
async def cmd_wallet(
    message: Message,
    state: FSMContext,
    services: ServiceContainer,
    db_user: User,
) -> None:
    await state.clear()
    text = await _render_wallet_text(services, db_user.id)
    await message.answer(text, reply_markup=wallet_menu_keyboard())


@router.callback_query(NavCB.filter(F.action == "wallet"))
async def cb_wallet(
    callback: CallbackQuery,
    state: FSMContext,
    services: ServiceContainer,
    db_user: User,
) -> None:
    await state.clear()
    text = await _render_wallet_text(services, db_user.id)
    await callback.answer()
    if callback.message:
        try:
            await callback.message.edit_text(text, reply_markup=wallet_menu_keyboard())
        except Exception:
            await callback.message.answer(text, reply_markup=wallet_menu_keyboard())


def _card_payment_prompt(services: ServiceContainer, current_balance: int, amount: int) -> str:
    s = services.settings
    projected = current_balance + amount
    return (
        "🏦 <b>اطلاعات واریز کارت‌به‌کارت و بررسی موجودی</b>\n\n"
        f"• موجودی فعلی کیف پول شما: <b>{format_toman(current_balance)}</b>\n"
        f"• مبلغ انتخابی برای واریز: <b>{format_toman(amount)}</b>\n"
        f"• موجودی شما پس از تایید واریز: <b>{format_toman(projected)}</b>\n\n"
        f"💳 شماره کارت: <code>{escape_html(s.card_number)}</code>\n"
        f"👤 به نام: <b>{escape_html(s.card_holder)}</b>\n"
        f"🏛️ بانک: <b>{escape_html(s.bank_name)}</b>\n\n"
        "📸 پس از واریز دقیقاً همین مبلغ، <b>تصویر رسید واریز</b> را همین‌جا ارسال کنید:"
    )


@router.callback_query(DepositCB.filter(F.action == "start"))
async def cb_deposit_start(
    callback: CallbackQuery,
    state: FSMContext,
    services: ServiceContainer,
    db_user: User,
) -> None:
    try:
        await services.wallet.assert_can_submit_deposit(user_id=db_user.id)
    except BotError as exc:
        await callback.answer(exc.user_message[:200], show_alert=True)
        return
    fresh = await services.users.get_user(db_user.id) or db_user
    await state.clear()
    await state.set_state(DepositStates.waiting_amount)
    await callback.answer()
    text = (
        "➕ <b>شارژ کیف پول (کارت‌به‌کارت)</b>\n\n"
        f"💳 موجودی فعلی شما: <b>{format_toman(int(fresh.balance))}</b>\n\n"
        f"مبلغ مورد نظر به <b>تومان</b> را وارد کنید یا یکی از گزینه‌های زیر را انتخاب نمایید:\n"
        f"(حداقل {services.settings.min_deposit_amount:,} و حداکثر {services.settings.max_deposit_amount:,} تومان)"
    )
    if callback.message:
        try:
            await callback.message.edit_text(text, reply_markup=deposit_amount_presets_keyboard())
        except Exception:
            await callback.message.answer(text, reply_markup=deposit_amount_presets_keyboard())


@router.callback_query(DepositCB.filter(F.action == "quick"))
async def cb_deposit_quick(
    callback: CallbackQuery,
    callback_data: DepositCB,
    state: FSMContext,
    services: ServiceContainer,
    db_user: User,
) -> None:
    amount = callback_data.amount
    if amount < services.settings.min_deposit_amount or amount > services.settings.max_deposit_amount:
        await callback.answer("❌ مبلغ انتخاب‌شده خارج از بازه مجاز است.", show_alert=True)
        return
    try:
        await services.wallet.assert_can_submit_deposit(user_id=db_user.id)
    except BotError as exc:
        await callback.answer(exc.user_message[:200], show_alert=True)
        return
    fresh = await services.users.get_user(db_user.id) or db_user
    await state.clear()
    await state.update_data(deposit_amount=amount)
    await state.set_state(DepositStates.waiting_receipt)
    await callback.answer()
    text = _card_payment_prompt(services, int(fresh.balance), amount)
    if callback.message:
        try:
            await callback.message.edit_text(text, reply_markup=cancel_flow_keyboard())
        except Exception:
            await callback.message.answer(text, reply_markup=cancel_flow_keyboard())


@router.message(DepositStates.waiting_amount)
async def msg_deposit_amount(
    message: Message,
    state: FSMContext,
    services: ServiceContainer,
    db_user: User,
) -> None:
    try:
        amount = parse_positive_int(
            message.text or "",
            min_value=services.settings.min_deposit_amount,
            max_value=services.settings.max_deposit_amount,
            field_name="مبلغ واریز",
        )
    except BotError as exc:
        await message.answer(exc.user_message, reply_markup=cancel_flow_keyboard())
        return

    fresh = await services.users.get_user(db_user.id) or db_user
    await state.update_data(deposit_amount=amount)
    await state.set_state(DepositStates.waiting_receipt)
    await message.answer(
        _card_payment_prompt(services, int(fresh.balance), amount),
        reply_markup=cancel_flow_keyboard(),
    )


@router.message(DepositStates.waiting_receipt)
async def msg_deposit_receipt(
    message: Message,
    state: FSMContext,
    services: ServiceContainer,
) -> None:
    file_id: str | None = None
    file_unique_id: str | None = None

    try:
        if message.photo:
            photo = message.photo[-1]
            validate_receipt_file(
                is_photo=True,
                mime_type="image/jpeg",
                file_size=photo.file_size,
                max_size_bytes=services.settings.max_receipt_file_size_bytes,
            )
            file_id = photo.file_id
            file_unique_id = photo.file_unique_id
        elif message.document:
            doc = message.document
            validate_receipt_file(
                is_photo=False,
                mime_type=doc.mime_type,
                file_size=doc.file_size,
                max_size_bytes=services.settings.max_receipt_file_size_bytes,
                file_name=getattr(doc, "file_name", None),
            )
            file_id = doc.file_id
            file_unique_id = doc.file_unique_id
        else:
            await message.answer(
                "❌ لطفاً تصویر فیش واریز را به صورت عکس (Photo) یا فایل تصویری ارسال کنید.",
                reply_markup=cancel_flow_keyboard(),
            )
            return
    except BotError as exc:
        await message.answer(exc.user_message, reply_markup=cancel_flow_keyboard())
        return

    await state.update_data(
        receipt_file_id=file_id,
        receipt_file_unique_id=file_unique_id,
        receipt_is_document=bool(message.document and not message.photo),
    )
    await state.set_state(DepositStates.waiting_tracking_code)
    await message.answer(
        "🔢 لطفاً <b>کد پیگیری / شماره مرجع تراکنش</b> را وارد کنید:\n"
        "(اگر رسید شما کد پیگیری ندارد، فقط کلمه <code>ندارد</code> را ارسال کنید)",
        reply_markup=cancel_flow_keyboard(),
    )


@router.message(DepositStates.waiting_tracking_code)
async def msg_deposit_tracking(
    message: Message,
    state: FSMContext,
    bot: Bot,
    services: ServiceContainer,
    db_user: User,
) -> None:
    try:
        services.sensitive_rate_limiter.check_and_record(db_user.id, bucket="deposit")
        if not message.text or not message.text.strip():
            await message.answer(
                "❌ لطفاً کد پیگیری را به صورت متن ارسال کنید (یا کلمه <code>ندارد</code> را بنویسید).",
                reply_markup=cancel_flow_keyboard(),
            )
            return
        raw = message.text.strip()
        tracking_code: str | None = None
        if raw.lower() not in {"ندارد", "-", "skip"}:
            tracking_code = validate_tracking_code(raw)

        data = await state.get_data()
        if not {"deposit_amount", "receipt_file_id", "receipt_file_unique_id"}.issubset(data):
            await state.clear()
            await message.answer(
                "⚠️ اطلاعات نشست واریز منقضی شده است. لطفاً فرآیند واریز را مجدداً شروع کنید.",
                reply_markup=back_home_keyboard(),
            )
            return
        amount = int(data["deposit_amount"])
        file_id = str(data["receipt_file_id"])
        file_unique_id = str(data["receipt_file_unique_id"])
        is_document = bool(data.get("receipt_is_document", False))

        result = await services.wallet.create_deposit_request(
            user_id=db_user.id,
            amount=amount,
            receipt_file_id=file_id,
            receipt_file_unique_id=file_unique_id,
            tracking_code=tracking_code,
        )
    except BotError as exc:
        await message.answer(exc.user_message, reply_markup=cancel_flow_keyboard())
        return

    await state.clear()
    deposit = result.deposit
    await message.answer(
        "✅ <b>درخواست واریز شما با موفقیت ثبت شد!</b>\n\n"
        f"• شماره پیگیری درخواست: <code>#{deposit.id}</code>\n"
        f"• مبلغ واریزی: <b>{format_toman(int(deposit.amount))}</b>\n"
        f"• موجودی فعلی کیف پول: <b>{format_toman(result.current_balance)}</b>\n"
        f"• موجودی پس از تایید ادمین: <b>{format_toman(result.projected_balance)}</b>\n\n"
        "⏳ رسید شما برای ادمین ارسال شد و پس از تایید، موجودی شما به‌صورت خودکار شارژ می‌شود.",
        reply_markup=back_home_keyboard(),
    )

    # Notify all configured superusers with clickable Telegram link + user's current balance + receipt
    username_str = f"@{escape_html(db_user.username)}" if db_user.username else "ندارد"
    tracking_str = escape_html(deposit.tracking_code) if deposit.tracking_code else "وارد نشده"
    user_link = f'<a href="tg://user?id={db_user.id}">{escape_html(db_user.full_name)}</a>'
    admin_caption = (
        f"📥 <b>درخواست واریز کارت‌به‌کارت جدید #{deposit.id}</b>\n\n"
        f"• کاربر: {user_link} ({username_str})\n"
        f"• آیدی عددی: <code>{db_user.id}</code>\n"
        f"• موجودی فعلی کاربر: <b>{format_toman(result.current_balance)}</b>\n"
        f"• مبلغ واریز: <b>{format_toman(int(deposit.amount))}</b>\n"
        f"• موجودی پس از تایید: <b>{format_toman(result.projected_balance)}</b>\n"
        f"• کد پیگیری: <code>{tracking_str}</code>"
    )
    kb = admin_deposit_review_keyboard(deposit)
    for admin_id in services.settings.all_admin_ids():
        try:
            if is_document:
                await bot.send_document(
                    chat_id=admin_id,
                    document=deposit.receipt_file_id,
                    caption=admin_caption,
                    reply_markup=kb,
                )
            else:
                await bot.send_photo(
                    chat_id=admin_id,
                    photo=deposit.receipt_file_id,
                    caption=admin_caption,
                    reply_markup=kb,
                )
        except Exception as exc:
            logger.warning("Failed to notify admin %s about deposit #%s: %s", admin_id, deposit.id, type(exc).__name__)
