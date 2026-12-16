"""Community features: Referral program, One-Time Free Trial VPN, and Support Tickets."""

from __future__ import annotations

import logging

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.core.exceptions import BotError
from bot.core.validators import escape_html, format_toman
from bot.db.models import TicketStatus, User
from bot.services.container import ServiceContainer
from bot.services.ticket_service import TicketDetail
from bot.services.user_service import UserService
from bot.telegram.callbacks import CommunityCB, TicketCB
from bot.telegram.keyboards import (
    back_home_keyboard,
    cancel_flow_keyboard,
    ticket_detail_keyboard,
    tickets_menu_keyboard,
    trial_menu_keyboard,
)
from bot.telegram.states import TicketStates

logger = logging.getLogger(__name__)
router = Router(name="community")


async def _edit_or_send(callback: CallbackQuery, text: str, reply_markup=None) -> None:
    if callback.message:
        try:
            await callback.message.edit_text(text, reply_markup=reply_markup)
            return
        except Exception:
            await callback.message.answer(text, reply_markup=reply_markup)


def _render_ticket_detail(detail: TicketDetail) -> str:
    t = detail.ticket
    status_str = "🟢 باز" if t.status == TicketStatus.OPEN.value else "🔒 بسته شده"
    lines = [
        f"🎫 <b>تیکت پشتیبانی #{t.id}</b>",
        f"• موضوع: <b>{escape_html(t.subject)}</b>",
        f"• وضعیت: {status_str}\n",
        "💬 <b>تاریخچه گفتگو:</b>",
    ]
    for msg in detail.messages[-12:]:
        sender = "👨‍💻 پشتیبانی" if msg.is_from_admin else "👤 کاربر"
        lines.append(f"\n<b>{sender}:</b>\n{escape_html(msg.body)}")
    return "\n".join(lines)


# -------------------- Referral / Affiliate --------------------


@router.callback_query(CommunityCB.filter(F.action == "referral"))
async def cb_referral_hub(
    callback: CallbackQuery,
    state: FSMContext,
    bot: Bot,
    services: ServiceContainer,
    db_user: User,
) -> None:
    await state.clear()
    stats = await services.referrals.get_stats(db_user.id)
    try:
        me = await bot.get_me()
        bot_username = me.username or "YourBot"
    except Exception:
        bot_username = "YourBot"

    invite_link = f"https://t.me/{bot_username}?start=ref_{db_user.id}"
    text = (
        "🤝 <b>سیستم دعوت از دوستان و کسب درآمد (زیرمجموعه‌گیری)</b>\n\n"
        f"با ارسال لینک اختصاصی زیر به دوستانتان، از <b>هر خرید</b> آن‌ها معادل "
        f"<b>{stats.commission_percent}%</b> به‌صورت خودکار به کیف پول شما واریز می‌شود!\n\n"
        f"• تعداد دوستان دعوت‌شده: <b>{stats.invited_count:,} نفر</b>\n"
        f"• کل پورسانت دریافتی شما: <b>{format_toman(stats.total_commission_toman)}</b>\n\n"
        f"🔗 لینک اختصاصی دعوت شما (برای کپی لمس کنید):\n"
        f"<code>{escape_html(invite_link)}</code>"
    )
    await callback.answer()
    await _edit_or_send(callback, text, reply_markup=back_home_keyboard())


# -------------------- One-Time Free Trial --------------------


@router.callback_query(CommunityCB.filter(F.action == "trial_menu"))
async def cb_trial_menu(
    callback: CallbackQuery,
    state: FSMContext,
    services: ServiceContainer,
    db_user: User,
) -> None:
    await state.clear()
    fresh = await services.users.get_user(db_user.id) or db_user
    available = await services.trials.get_available_count()
    if fresh.has_claimed_trial:
        status_note = "✅ شما قبلاً اکانت تست رایگان خود را دریافت کرده‌اید (هر کاربر یک‌بار مجاز است)."
    elif available <= 0:
        status_note = "📭 متأسفانه موجودی اکانت‌های تست رایگان در حال حاضر خالی است. لطفاً بعداً بررسی کنید."
    else:
        status_note = f"🟢 هم‌اکنون <b>{available} عدد</b> اکانت تست رایگان موجود است! برای دریافت فوری روی دکمه زیر بزنید:"

    text = (
        "🎁 <b>دریافت اکانت تست رایگان VPN</b>\n\n"
        "برای تست کیفیت و سرعت سرویس قبل از خرید، هر کاربر می‌تواند یک‌بار به‌صورت رایگان کانفیگ تست دریافت کند.\n\n"
        + status_note
    )
    await callback.answer()
    await _edit_or_send(
        callback,
        text,
        reply_markup=trial_menu_keyboard(
            available_count=available,
            has_claimed=bool(fresh.has_claimed_trial),
        ),
    )


@router.callback_query(CommunityCB.filter(F.action == "claim_trial"))
async def cb_claim_trial(
    callback: CallbackQuery,
    services: ServiceContainer,
    db_user: User,
) -> None:
    try:
        services.sensitive_rate_limiter.check_and_record(db_user.id, bucket="trial")
        res = await services.trials.claim_trial(user_id=db_user.id)
    except BotError as exc:
        await callback.answer(exc.user_message[:200], show_alert=True)
        return

    await callback.answer("🎁 اکانت تست رایگان شما صادر شد!")
    text = (
        "🎉 <b>اکانت تست رایگان شما آماده است!</b>\n\n"
        f"<pre><code>{escape_html(res.decrypted_config)}</code></pre>\n\n"
        "پس از تست سرعت، از منوی اصلی می‌توانید پلن کامل VPN یا اکانت‌های پرمیوم تهیه کنید."
    )
    if callback.message:
        await callback.message.answer(text, reply_markup=back_home_keyboard())


# -------------------- In-Bot Support Tickets --------------------


@router.callback_query(TicketCB.filter(F.action == "menu"))
async def cb_tickets_menu(
    callback: CallbackQuery,
    state: FSMContext,
    services: ServiceContainer,
    db_user: User,
) -> None:
    await state.clear()
    tickets = await services.tickets.list_user_tickets(user_id=db_user.id, limit=10)
    await callback.answer()
    text = (
        "🎫 <b>سیستم تیکت پشتیبانی داخل ربات</b>\n\n"
        "می‌توانید تیکت جدید ثبت کنید یا روی تیکت‌های قبلی کلیک کرده و پاسخ پشتیبانی را ببینید:"
    )
    await _edit_or_send(callback, text, reply_markup=tickets_menu_keyboard(tickets))


@router.callback_query(TicketCB.filter(F.action == "new"))
async def cb_ticket_new(
    callback: CallbackQuery,
    state: FSMContext,
) -> None:
    await state.clear()
    await state.set_state(TicketStates.waiting_subject)
    await callback.answer()
    if callback.message:
        await callback.message.answer(
            "🎫 <b>ثبت تیکت پشتیبانی جدید</b>\n\n"
            "لطفاً <b>موضوع تیکت</b> را در یک خط کوتاه ارسال کنید (مثلاً: مشکل اتصال کانفیگ VPN):",
            reply_markup=cancel_flow_keyboard(),
        )


@router.message(TicketStates.waiting_subject)
async def msg_ticket_subject(message: Message, state: FSMContext) -> None:
    subject = (message.text or "").strip()
    if len(subject) < 3 or len(subject) > 140:
        await message.answer(
            "❌ موضوع تیکت باید بین ۳ تا ۱۴۰ کاراکتر باشد.",
            reply_markup=cancel_flow_keyboard(),
        )
        return
    await state.update_data(ticket_subject=subject)
    await state.set_state(TicketStates.waiting_body)
    await message.answer(
        "✍️ حالا <b>متن کامل پیام / سوال</b> خود را ارسال کنید:",
        reply_markup=cancel_flow_keyboard(),
    )


@router.message(TicketStates.waiting_body)
async def msg_ticket_body(
    message: Message,
    state: FSMContext,
    bot: Bot,
    services: ServiceContainer,
    db_user: User,
) -> None:
    data = await state.get_data()
    subject = str(data.get("ticket_subject", ""))
    try:
        services.sensitive_rate_limiter.check_and_record(db_user.id, bucket="ticket")
        detail = await services.tickets.create_ticket(
            user_id=db_user.id,
            subject=subject,
            body=message.text or "",
        )
    except BotError as exc:
        await message.answer(exc.user_message, reply_markup=cancel_flow_keyboard())
        return

    await state.clear()
    await message.answer(
        f"✅ تیکت پشتیبانی <code>#{detail.ticket.id}</code> ثبت شد و برای تیم پشتیبانی ارسال گردید!\n\n"
        + _render_ticket_detail(detail),
        reply_markup=ticket_detail_keyboard(detail.ticket, is_admin=False),
    )

    # Notify all admins
    fresh_u = await services.users.get_user(db_user.id) or db_user
    profile_str = (
        f"{escape_html(UserService.display_name(fresh_u))} "
        f"({UserService.gender_label(fresh_u.gender)})"
    )
    admin_text = (
        f"🎫 <b>تیکت پشتیبانی جدید #{detail.ticket.id}</b>\n\n"
        f"• کاربر: <b>{profile_str}</b> (<code>{fresh_u.id}</code>)\n"
        f"• موضوع: <b>{escape_html(detail.ticket.subject)}</b>\n\n"
        f"💬 پیام:\n{escape_html(detail.messages[0].body)}"
    )
    kb = ticket_detail_keyboard(detail.ticket, is_admin=True)
    for admin_id in services.settings.all_admin_ids():
        try:
            await bot.send_message(chat_id=admin_id, text=admin_text, reply_markup=kb)
        except Exception as exc:
            logger.warning("Failed to notify admin %s of ticket #%s: %s", admin_id, detail.ticket.id, type(exc).__name__)


@router.callback_query(TicketCB.filter(F.action == "view"))
async def cb_ticket_view(
    callback: CallbackQuery,
    callback_data: TicketCB,
    services: ServiceContainer,
    db_user: User,
) -> None:
    try:
        detail = await services.tickets.get_ticket_for_actor(
            actor_id=db_user.id,
            ticket_id=callback_data.ticket_id,
        )
    except BotError as exc:
        await callback.answer(exc.user_message[:200], show_alert=True)
        return
    await callback.answer()
    await _edit_or_send(
        callback,
        _render_ticket_detail(detail),
        reply_markup=ticket_detail_keyboard(detail.ticket, is_admin=False),
    )


@router.callback_query(TicketCB.filter(F.action == "reply"))
async def cb_ticket_reply_start(
    callback: CallbackQuery,
    callback_data: TicketCB,
    state: FSMContext,
    services: ServiceContainer,
    db_user: User,
) -> None:
    try:
        detail = await services.tickets.get_ticket_for_actor(
            actor_id=db_user.id,
            ticket_id=callback_data.ticket_id,
        )
    except BotError as exc:
        await callback.answer(exc.user_message[:200], show_alert=True)
        return
    if detail.ticket.status != TicketStatus.OPEN.value:
        await callback.answer("🔒 این تیکت بسته شده است.", show_alert=True)
        return
    await state.clear()
    await state.update_data(reply_ticket_id=detail.ticket.id)
    await state.set_state(TicketStates.waiting_reply)
    await callback.answer()
    if callback.message:
        await callback.message.answer(
            f"💬 پیام جدید خود را برای تیکت <code>#{detail.ticket.id}</code> ارسال کنید:",
            reply_markup=cancel_flow_keyboard(),
        )


@router.message(TicketStates.waiting_reply)
async def msg_ticket_user_reply(
    message: Message,
    state: FSMContext,
    bot: Bot,
    services: ServiceContainer,
    db_user: User,
) -> None:
    data = await state.get_data()
    ticket_id = int(data.get("reply_ticket_id", 0))
    try:
        services.sensitive_rate_limiter.check_and_record(db_user.id, bucket="ticket")
        res = await services.tickets.reply_ticket(
            actor_id=db_user.id,
            ticket_id=ticket_id,
            body=message.text or "",
        )
        detail = await services.tickets.get_ticket_for_actor(
            actor_id=db_user.id,
            ticket_id=ticket_id,
        )
    except BotError as exc:
        await message.answer(exc.user_message, reply_markup=cancel_flow_keyboard())
        return

    await state.clear()
    await message.answer(
        "✅ پیام شما به تیکت اضافه شد.\n\n" + _render_ticket_detail(detail),
        reply_markup=ticket_detail_keyboard(detail.ticket, is_admin=False),
    )

    admin_text = (
        f"💬 <b>پاسخ جدید کاربر در تیکت #{res.ticket.id}</b>\n"
        f"• موضوع: <b>{escape_html(res.ticket.subject)}</b>\n"
        f"• کاربر: <code>{db_user.id}</code>\n\n"
        f"{escape_html(res.message.body)}"
    )
    kb = ticket_detail_keyboard(res.ticket, is_admin=True)
    for admin_id in services.settings.all_admin_ids():
        try:
            await bot.send_message(chat_id=admin_id, text=admin_text, reply_markup=kb)
        except Exception as exc:
            logger.debug("Could not notify admin %s of ticket reply #%s: %s", admin_id, ticket_id, type(exc).__name__)


@router.callback_query(TicketCB.filter(F.action == "close"))
async def cb_ticket_close(
    callback: CallbackQuery,
    callback_data: TicketCB,
    services: ServiceContainer,
    db_user: User,
) -> None:
    try:
        ticket = await services.tickets.close_ticket(
            actor_id=db_user.id,
            ticket_id=callback_data.ticket_id,
        )
        detail = await services.tickets.get_ticket_for_actor(
            actor_id=db_user.id,
            ticket_id=ticket.id,
        )
    except BotError as exc:
        await callback.answer(exc.user_message[:200], show_alert=True)
        return
    await callback.answer("🔒 تیکت بسته شد.")
    await _edit_or_send(
        callback,
        _render_ticket_detail(detail),
        reply_markup=ticket_detail_keyboard(detail.ticket, is_admin=False),
    )
