"""Strictly RBAC-protected Admin Panel for deposits, orders, encrypted stock, channels, and users."""

from __future__ import annotations

import logging
from datetime import timedelta

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import BufferedInputFile, CallbackQuery, ChatMemberUpdated, Message

from bot.core.exceptions import BotError, DuplicateSubmissionError
from bot.core.validators import (
    escape_html,
    format_remaining_timer,
    format_toman,
    parse_non_negative_int,
    parse_positive_int,
    parse_signed_int,
    validate_text,
)
from bot.db.models import (
    BroadcastAudience,
    DeliveryMode,
    DepositStatus,
    OrderStatus,
    ProductCategory,
    TicketStatus,
    User,
    utcnow,
)
from bot.services.container import ServiceContainer
from bot.services.shop_service import (
    ProductWithStock,
    effective_unit_price,
    is_product_available_now,
)
from bot.services.user_service import UserService
from bot.telegram.callbacks import AdminCB
from bot.telegram.keyboards import (
    admin_broadcast_audience_keyboard,
    admin_broadcast_confirm_keyboard,
    admin_category_products_keyboard,
    admin_channels_keyboard,
    admin_csv_menu_keyboard,
    admin_delivery_mode_keyboard,
    admin_deposit_review_keyboard,
    admin_manual_stock_products_keyboard,
    admin_menu_keyboard,
    admin_order_action_keyboard,
    admin_product_manage_keyboard,
    admin_stock_products_keyboard,
    admin_trial_menu_keyboard,
    cancel_flow_keyboard,
    ticket_detail_keyboard,
)
from bot.telegram.states import AdminStates

logger = logging.getLogger(__name__)
router = Router(name="admin")


async def _safe_edit_or_send(callback: CallbackQuery, text: str, reply_markup=None) -> None:
    if callback.message:
        try:
            await callback.message.edit_text(text, reply_markup=reply_markup)
            return
        except Exception:
            await callback.message.answer(text, reply_markup=reply_markup)


def _render_product_card(item: ProductWithStock) -> str:
    p = item.product
    icon = "🛡️" if p.category == ProductCategory.VPN.value else "✨"
    avail_now = is_product_available_now(p)
    if not p.is_active:
        status_label = "🔴 غیرفعال (مخفی)"
    elif not avail_now:
        status_label = "⏳ منقضی‌شده (تایمر موجودی به پایان رسیده)"
    else:
        status_label = "🟢 فعال (قابل خرید)"

    mode_labels = {
        DeliveryMode.AUTO_STOCK.value: "⚡ خودکار از انبار",
        DeliveryMode.MANUAL.value: "👨‍💻 تحویل دستی / فعالسازی روی ایمیل",
        DeliveryMode.AUTO_OR_MANUAL.value: "🔄 ترکیبی (خودکار سپس دستی)",
    }
    days_str = f"{p.duration_days} روز" if p.duration_days else "نامحدود / بدون محدودیت"
    unit_price, is_sale = effective_unit_price(p)
    manual_cap_str = f"{p.manual_stock} عدد" if p.manual_stock is not None else "نامحدود"

    lines = [
        f"{icon} <b>مدیریت محصول #{p.id}</b> ({escape_html(p.category)})\n",
        f"• وضعیت: {status_label}",
        f"• عنوان: <b>{escape_html(p.title)}</b>",
        f"• قیمت اصلی: <b>{format_toman(int(p.price_toman))}</b>",
    ]
    if is_sale:
        sale_timer = format_remaining_timer(p.sale_ends_at) or "—"
        lines.append(
            f"• 🔥 تخفیف تایمردار فعال: <b>{format_toman(unit_price)}</b> (⏳ {sale_timer})"
        )
    if p.available_until is not None:
        avail_timer = format_remaining_timer(p.available_until)
        lines.append(
            f"• ⏳ تایمر موجودی محصول: <b>{avail_timer or 'منقضی‌شده'}</b>"
        )
    lines.extend(
        [
            f"• روش تحویل: {mode_labels.get(p.delivery_mode, escape_html(p.delivery_mode))}",
            f"• مدت اعتبار: {days_str}",
        ]
    )
    if p.category == ProductCategory.VPN.value:
        gb_str = f"{p.traffic_gb} گیگابایت" if p.traffic_gb else "نامحدود"
        lines.append(f"• حجم ترافیک: {gb_str}")
    lines.append(f"• موجودی آماده انبار (لینک/کانفیگ رمزنگاری‌شده): <b>{item.available_stock} عدد</b>")
    lines.append(f"• ظرفیت عددی دستی (فعالسازی روی ایمیل): <b>{manual_cap_str}</b>")
    lines.append(f"\n📄 توضیحات:\n<i>{escape_html(p.description)}</i>")
    return "\n".join(lines)


async def _ensure_admin_cb(callback: CallbackQuery, services: ServiceContainer, is_admin: bool) -> bool:
    actor_id = callback.from_user.id if callback.from_user else None
    if not is_admin or actor_id is None or not services.settings.is_admin(actor_id):
        try:
            await services.audit.log_security_event(
                actor_id=actor_id,
                action="UNAUTHORIZED_ADMIN_ATTEMPT",
                target_type="callback",
                target_id=str(callback.data or "unknown")[:64],
                details={"spoofed_flag": bool(is_admin)},
            )
        except Exception:
            logger.warning("Failed to record unauthorized admin callback attempt for actor=%s", actor_id)
        await callback.answer("⛔ دسترسی غیرمجاز: فقط ادمین مجاز است.", show_alert=True)
        return False
    return True


async def _ensure_admin_msg(message: Message, services: ServiceContainer, is_admin: bool) -> bool:
    actor_id = message.from_user.id if message.from_user else None
    if not is_admin or actor_id is None or not services.settings.is_admin(actor_id):
        try:
            await services.audit.log_security_event(
                actor_id=actor_id,
                action="UNAUTHORIZED_ADMIN_ATTEMPT",
                target_type="message",
                target_id=str((message.text or "non_text")[:40]),
                details={"spoofed_flag": bool(is_admin)},
            )
        except Exception:
            logger.warning("Failed to record unauthorized admin message attempt for actor=%s", actor_id)
        await message.answer("⛔ شما مجوز دسترسی به پنل مدیریت را ندارید.")
        return False
    return True


@router.message(Command("admin"))
async def cmd_admin(
    message: Message,
    state: FSMContext,
    services: ServiceContainer,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_msg(message, services, is_admin):
        return
    await state.clear()
    await message.answer("🔐 <b>پنل مدیریت فروشگاه</b>", reply_markup=admin_menu_keyboard())


@router.callback_query(AdminCB.filter(F.action == "menu"))
async def cb_admin_menu(
    callback: CallbackQuery,
    state: FSMContext,
    services: ServiceContainer,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_cb(callback, services, is_admin):
        return
    await state.clear()
    await callback.answer()
    if callback.message:
        try:
            await callback.message.edit_text("🔐 <b>پنل مدیریت فروشگاه</b>", reply_markup=admin_menu_keyboard())
        except Exception:
            await callback.message.answer("🔐 <b>پنل مدیریت فروشگاه</b>", reply_markup=admin_menu_keyboard())


@router.callback_query(AdminCB.filter(F.action == "stats"))
async def cb_admin_stats(
    callback: CallbackQuery,
    services: ServiceContainer,
    db_user: User,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_cb(callback, services, is_admin):
        return
    stats = await services.users.get_system_stats(admin_id=db_user.id)
    text = (
        "📊 <b>آمار کلی سیستم</b>\n\n"
        f"• کل کاربران: <b>{stats.total_users:,}</b> (مسدودشده: {stats.banned_users:,})\n"
        f"• مجموع موجودی کیف پول‌ها: <b>{format_toman(stats.total_wallet_balance)}</b>\n"
        f"• واریزی‌های در انتظار تایید: <b>{stats.pending_deposits_count:,}</b>\n"
        f"• سفارش‌های در انتظار تحویل: <b>{stats.pending_orders_count:,}</b>\n"
        f"• سفارش‌های تکمیل‌شده: <b>{stats.completed_orders_count:,}</b>\n"
        f"• کل فروش تکمیل‌شده: <b>{format_toman(stats.total_sales_revenue)}</b>"
    )
    await callback.answer()
    await _safe_edit_or_send(callback, text, reply_markup=admin_menu_keyboard())


@router.callback_query(AdminCB.filter(F.action == "audit"))
async def cb_admin_audit(
    callback: CallbackQuery,
    services: ServiceContainer,
    db_user: User,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_cb(callback, services, is_admin):
        return
    logs = await services.audit.list_recent(admin_id=db_user.id, limit=15)
    lines = ["🛡️ <b>۱۵ رویداد اخیر گزارش امنیتی (Audit Log)</b>\n"]
    for item in logs:
        lines.append(
            f"• <code>#{item.id}</code> | <b>{escape_html(item.action)}</b> | "
            f"actor=<code>{item.actor_id}</code> | {escape_html(item.target_type)}:{escape_html(item.target_id)}"
        )
    if len(lines) == 1:
        lines.append("موردی ثبت نشده است.")
    await callback.answer()
    await _safe_edit_or_send(callback, "\n".join(lines), reply_markup=admin_menu_keyboard())


# -------------------- Pending Deposits Review --------------------


@router.callback_query(AdminCB.filter(F.action == "pending_deposits"))
async def cb_pending_deposits(
    callback: CallbackQuery,
    services: ServiceContainer,
    db_user: User,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_cb(callback, services, is_admin):
        return
    deposits = await services.wallet.list_pending_deposits(admin_id=db_user.id, limit=10)
    await callback.answer()
    if not deposits:
        await _safe_edit_or_send(
            callback,
            "✅ هیچ واریزی در انتظار تایید وجود ندارد.",
            reply_markup=admin_menu_keyboard(),
        )
        return

    if callback.message:
        await callback.message.answer(f"📥 <b>{len(deposits)} واریز در انتظار بررسی:</b>")
        for dep in deposits:
            target = await services.users.get_user(dep.user_id)
            bal = int(target.balance) if target else 0
            tracking = escape_html(dep.tracking_code) if dep.tracking_code else "ندارد"
            text = (
                f"💳 <b>درخواست واریز #{dep.id}</b>\n"
                f"• کاربر: <code>{dep.user_id}</code> (موجودی فعلی: {format_toman(bal)})\n"
                f"• مبلغ واریز: <b>{format_toman(int(dep.amount))}</b>\n"
                f"• کد پیگیری: <code>{tracking}</code>"
            )
            await callback.message.answer(text, reply_markup=admin_deposit_review_keyboard(dep))


@router.callback_query(AdminCB.filter(F.action == "approve_deposit"))
async def cb_approve_deposit(
    callback: CallbackQuery,
    callback_data: AdminCB,
    bot: Bot,
    services: ServiceContainer,
    db_user: User,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_cb(callback, services, is_admin):
        return
    try:
        res = await services.wallet.approve_deposit(
            admin_id=db_user.id,
            deposit_id=callback_data.target_id,
        )
    except BotError as exc:
        await callback.answer(exc.user_message[:200], show_alert=True)
        return

    await callback.answer("✅ واریز تایید و کیف پول کاربر شارژ شد.")
    dep = res.deposit
    summary = (
        f"✅ <b>واریز #{dep.id} تایید شد.</b>\n"
        f"• مبلغ: {format_toman(int(dep.amount))}\n"
        f"• موجودی جدید کاربر: {format_toman(res.balance_after)}"
    )
    if callback.message:
        try:
            if callback.message.caption:
                await callback.message.edit_caption(caption=summary)
            else:
                await callback.message.edit_text(summary)
        except Exception:
            await callback.message.answer(summary)

    try:
        await bot.send_message(
            chat_id=dep.user_id,
            text=(
                f"🎉 <b>واریز #{dep.id} شما تایید شد!</b>\n\n"
                f"• مبلغ شارژشده: <b>{format_toman(int(dep.amount))}</b>\n"
                f"• موجودی قبلی: {format_toman(res.balance_before)}\n"
                f"• موجودی فعلی کیف پول: <b>{format_toman(res.balance_after)}</b>"
            ),
        )
    except Exception as exc:
        logger.warning("Failed to notify user %s of approved deposit #%s: %s", dep.user_id, dep.id, type(exc).__name__)


@router.callback_query(AdminCB.filter(F.action == "reject_deposit"))
async def cb_reject_deposit_start(
    callback: CallbackQuery,
    callback_data: AdminCB,
    state: FSMContext,
    services: ServiceContainer,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_cb(callback, services, is_admin):
        return
    try:
        dep = await services.wallet.get_deposit_for_actor(
            actor_id=callback.from_user.id,
            deposit_id=callback_data.target_id,
        )
    except BotError as exc:
        await callback.answer(exc.user_message[:200], show_alert=True)
        return
    if dep.status != DepositStatus.PENDING.value:
        await callback.answer(f"⚠️ این واریز (#{dep.id}) قبلاً بررسی شده است.", show_alert=True)
        return
    await state.clear()
    await state.update_data(reject_deposit_id=callback_data.target_id)
    await state.set_state(AdminStates.waiting_reject_deposit_reason)
    await callback.answer()
    if callback.message:
        await callback.message.answer(
            f"❌ دلیل رد درخواست واریز <code>#{callback_data.target_id}</code> را ارسال کنید:",
            reply_markup=cancel_flow_keyboard(),
        )


@router.message(AdminStates.waiting_reject_deposit_reason)
async def msg_reject_deposit_reason(
    message: Message,
    state: FSMContext,
    bot: Bot,
    services: ServiceContainer,
    db_user: User,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_msg(message, services, is_admin):
        return
    data = await state.get_data()
    deposit_id = int(data.get("reject_deposit_id", 0))
    try:
        dep = await services.wallet.reject_deposit(
            admin_id=db_user.id,
            deposit_id=deposit_id,
            admin_note=(message.text or "").strip(),
        )
    except BotError as exc:
        await message.answer(exc.user_message, reply_markup=cancel_flow_keyboard())
        return

    await state.clear()
    await message.answer(f"❌ درخواست واریز #{dep.id} رد شد.", reply_markup=admin_menu_keyboard())
    try:
        await bot.send_message(
            chat_id=dep.user_id,
            text=(
                f"❌ <b>درخواست واریز #{dep.id} شما رد شد.</b>\n"
                f"• مبلغ: {format_toman(int(dep.amount))}\n"
                f"• دلیل: {escape_html(dep.admin_note)}"
            ),
        )
    except Exception as exc:
        logger.warning("Failed to notify user %s of rejected deposit #%s: %s", dep.user_id, dep.id, type(exc).__name__)


# -------------------- Pending Orders Fulfillment & Refund --------------------


@router.callback_query(AdminCB.filter(F.action == "pending_orders"))
async def cb_pending_orders(
    callback: CallbackQuery,
    services: ServiceContainer,
    db_user: User,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_cb(callback, services, is_admin):
        return
    orders = await services.shop.list_pending_orders(admin_id=db_user.id, limit=15)
    await callback.answer()
    if not orders:
        await _safe_edit_or_send(
            callback,
            "✅ هیچ سفارشی در صف تحویل دستی نیست.",
            reply_markup=admin_menu_keyboard(),
        )
        return

    if callback.message:
        await callback.message.answer(f"📦 <b>{len(orders)} سفارش در انتظار تحویل دستی:</b>")
        for order in orders:
            note = escape_html(order.customer_note) if order.customer_note else "ندارد"
            email_val = escape_html(order.buyer_email) if order.buyer_email else "ثبت نشده"
            text = (
                f"📦 <b>سفارش #{order.id}</b> [{escape_html(order.product_category)}]\n"
                f"• محصول: <b>{escape_html(order.product_title_snapshot)}</b>\n"
                f"• مبلغ: {format_toman(int(order.final_price_toman))}\n"
                f"• کاربر: <a href=\"tg://user?id={order.user_id}\">مشاهده پروفایل</a> (<code>{order.user_id}</code>)\n"
                f"• ایمیل خریدار: <code>{email_val}</code>\n"
                f"• یادداشت مشتری: {note}"
            )
            await callback.message.answer(text, reply_markup=admin_order_action_keyboard(order))


@router.callback_query(AdminCB.filter(F.action == "fulfill_order"))
async def cb_fulfill_order_start(
    callback: CallbackQuery,
    callback_data: AdminCB,
    state: FSMContext,
    services: ServiceContainer,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_cb(callback, services, is_admin):
        return
    try:
        detail = await services.shop.get_order_for_actor(
            actor_id=callback.from_user.id,
            order_id=callback_data.target_id,
        )
    except BotError as exc:
        await callback.answer(exc.user_message[:200], show_alert=True)
        return
    if detail.order.status != OrderStatus.PENDING_FULFILLMENT.value:
        await callback.answer(f"⚠️ سفارش #{detail.order.id} در صف تحویل نیست.", show_alert=True)
        return
    await state.clear()
    await state.update_data(fulfill_order_id=callback_data.target_id)
    await state.set_state(AdminStates.waiting_fulfill_order_payload)
    await callback.answer()
    if callback.message:
        await callback.message.answer(
            f"📨 اطلاعات تحویل سفارش <code>#{callback_data.target_id}</code> را ارسال کنید "
            f"(کانفیگ VPN یا جزئیات فعالسازی اکانت پرمیوم روی ایمیل مشتری):",
            reply_markup=cancel_flow_keyboard(),
        )


@router.message(AdminStates.waiting_fulfill_order_payload)
async def msg_fulfill_order_payload(
    message: Message,
    state: FSMContext,
    bot: Bot,
    services: ServiceContainer,
    db_user: User,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_msg(message, services, is_admin):
        return
    data = await state.get_data()
    order_id = int(data.get("fulfill_order_id", 0))
    try:
        res = await services.shop.fulfill_manual_order(
            admin_id=db_user.id,
            order_id=order_id,
            delivery_payload=message.text or "",
        )
    except BotError as exc:
        await message.answer(exc.user_message, reply_markup=cancel_flow_keyboard())
        return

    await state.clear()
    await message.answer(
        f"✅ سفارش #{res.order.id} با موفقیت رمزنگاری، ثبت و به کاربر تحویل داده شد.",
        reply_markup=admin_menu_keyboard(),
    )
    try:
        await bot.send_message(
            chat_id=res.order.user_id,
            text=(
                f"🎉 <b>سفارش #{res.order.id} شما آماده و تحویل داده شد!</b>\n\n"
                f"• محصول: <b>{escape_html(res.order.product_title_snapshot)}</b>\n\n"
                f"🔐 <b>اطلاعات سرویس / اشتراک:</b>\n"
                f"<pre><code>{escape_html(res.delivered_plaintext)}</code></pre>"
            ),
        )
    except Exception as exc:
        logger.warning("Failed to deliver order #%s to user %s: %s", res.order.id, res.order.user_id, type(exc).__name__)


@router.callback_query(AdminCB.filter(F.action == "refund_order"))
async def cb_refund_order_start(
    callback: CallbackQuery,
    callback_data: AdminCB,
    state: FSMContext,
    services: ServiceContainer,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_cb(callback, services, is_admin):
        return
    try:
        detail = await services.shop.get_order_for_actor(
            actor_id=callback.from_user.id,
            order_id=callback_data.target_id,
        )
    except BotError as exc:
        await callback.answer(exc.user_message[:200], show_alert=True)
        return
    if detail.order.status == OrderStatus.REFUNDED.value:
        await callback.answer(f"⚠️ مبلغ سفارش #{detail.order.id} قبلاً بازگردانده شده است.", show_alert=True)
        return
    await state.clear()
    await state.update_data(refund_order_id=callback_data.target_id)
    await state.set_state(AdminStates.waiting_refund_order_reason)
    await callback.answer()
    if callback.message:
        await callback.message.answer(
            f"↩️ دلیل لغو و بازگشت وجه سفارش <code>#{callback_data.target_id}</code> را وارد کنید:",
            reply_markup=cancel_flow_keyboard(),
        )


@router.message(AdminStates.waiting_refund_order_reason)
async def msg_refund_order_reason(
    message: Message,
    state: FSMContext,
    bot: Bot,
    services: ServiceContainer,
    db_user: User,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_msg(message, services, is_admin):
        return
    data = await state.get_data()
    order_id = int(data.get("refund_order_id", 0))
    try:
        res = await services.shop.refund_order(
            admin_id=db_user.id,
            order_id=order_id,
            reason=(message.text or "").strip(),
        )
    except BotError as exc:
        await message.answer(exc.user_message, reply_markup=cancel_flow_keyboard())
        return

    await state.clear()
    await message.answer(
        f"↩️ سفارش #{res.order.id} لغو شد و مبلغ {format_toman(int(res.order.final_price_toman))} به کیف پول کاربر برگشت.",
        reply_markup=admin_menu_keyboard(),
    )
    try:
        await bot.send_message(
            chat_id=res.order.user_id,
            text=(
                f"↩️ <b>سفارش #{res.order.id} لغو و مبلغ آن به کیف پول شما بازگردانده شد.</b>\n\n"
                f"• مبلغ برگشتی: <b>{format_toman(int(res.order.final_price_toman))}</b>\n"
                f"• موجودی فعلی شما: <b>{format_toman(res.balance_after)}</b>\n"
                f"• دلیل: {escape_html(res.order.refund_reason)}"
            ),
        )
    except Exception as exc:
        logger.warning("Failed to notify refund for order #%s: %s", res.order.id, type(exc).__name__)


# -------------------- Encrypted Inventory & Product Management --------------------


@router.callback_query(AdminCB.filter(F.action.in_({"manage_vpn", "manage_premium", "manage_gemini"})))
async def cb_manage_category_products(
    callback: CallbackQuery,
    callback_data: AdminCB,
    state: FSMContext,
    services: ServiceContainer,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_cb(callback, services, is_admin):
        return
    await state.clear()
    category = ProductCategory.VPN if callback_data.action == "manage_vpn" else ProductCategory.PREMIUM
    items = await services.shop.list_products(category=category, active_only=False)
    await callback.answer()
    header = (
        "🛡️ <b>مدیریت و بروزرسانی سرویس‌های VPN</b>\n\n"
        "برای ویرایش قیمت، حجم، مدت، تایمر، ظرفیت عددی یا افزودن کانفیگ روی هر سرویس بزنید، یا سرویس جدید بسازید:"
        if category == ProductCategory.VPN
        else (
            "✨ <b>مدیریت اکانت‌های پرمیوم (Gemini Pro، ChatGPT، Canva، Muse، Grok و ...)</b>\n\n"
            "برای افزودن اکانت جدید، تنظیم تعداد موجودی ایمیلی، تایمر موجودی و تخفیف تایمردار از گزینه‌های زیر استفاده کنید:"
        )
    )
    await _safe_edit_or_send(
        callback,
        header,
        reply_markup=admin_category_products_keyboard(items, category=category),
    )


@router.callback_query(AdminCB.filter(F.action == "seed_premium_pack"))
async def cb_seed_premium_pack(
    callback: CallbackQuery,
    services: ServiceContainer,
    db_user: User,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_cb(callback, services, is_admin):
        return
    try:
        added = await services.shop.seed_default_premium_pack(admin_id=db_user.id)
    except BotError as exc:
        await callback.answer(exc.user_message[:200], show_alert=True)
        return
    items = await services.shop.list_products(category=ProductCategory.PREMIUM, active_only=False)
    alert_msg = (
        f"✅ {added} اکانت پرمیوم (Gemini Pro / ChatGPT / Canva / Muse / Grok) اضافه شد!"
        if added > 0
        else "ℹ️ تمام ۵ اکانت پک پرمیوم (Gemini Pro، ChatGPT، Canva، Muse، Grok) از قبل ثبت شده‌اند."
    )
    await callback.answer(alert_msg, show_alert=True)
    await _safe_edit_or_send(
        callback,
        "✨ <b>مدیریت اکانت‌های پرمیوم (Gemini Pro، ChatGPT، Canva، Muse، Grok و ...)</b>\n\n"
        "برای ویرایش قیمت، تعداد موجودی ایمیلی، تایمر موجودی یا تخفیف تایمردار روی هر اکانت بزنید:",
        reply_markup=admin_category_products_keyboard(items, category=ProductCategory.PREMIUM),
    )


@router.callback_query(AdminCB.filter(F.action == "manual_stock_menu"))
async def cb_manual_stock_menu(
    callback: CallbackQuery,
    state: FSMContext,
    services: ServiceContainer,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_cb(callback, services, is_admin):
        return
    await state.clear()
    items = await services.shop.list_products(active_only=False)
    await callback.answer()
    text = (
        "🔢 <b>مدیریت سریع تعداد موجودی محصولات (اکانت‌های ایمیلی و دستی)</b>\n\n"
        "روی هر محصول بزنید تا تعداد موجودی آن را به‌صورت عددی تنظیم کنید (مثلاً <code>15</code>، <code>+5</code>، <code>-2</code>، <code>0</code> برای ناموجود یا <code>نامحدود</code>):"
    )
    await _safe_edit_or_send(
        callback,
        text,
        reply_markup=admin_manual_stock_products_keyboard(items),
    )


@router.callback_query(AdminCB.filter(F.action == "quick_stock"))
async def cb_quick_manual_stock(
    callback: CallbackQuery,
    callback_data: AdminCB,
    services: ServiceContainer,
    db_user: User,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_cb(callback, services, is_admin):
        return
    try:
        delta = parse_signed_int(callback_data.extra, min_value=-1000, max_value=1000, field_name="تغییر تعداد")
        updated = await services.shop.adjust_manual_stock(
            admin_id=db_user.id,
            product_id=callback_data.target_id,
            delta=delta,
        )
        item = await services.shop.get_product(callback_data.target_id)
    except BotError as exc:
        await callback.answer(exc.user_message[:200], show_alert=True)
        return
    await callback.answer(f"✅ تعداد موجودی به {updated.manual_stock} عدد تغییر یافت.")
    await _safe_edit_or_send(
        callback,
        _render_product_card(item),
        reply_markup=admin_product_manage_keyboard(item),
    )


@router.callback_query(AdminCB.filter(F.action == "manage_prod"))
async def cb_manage_single_product(
    callback: CallbackQuery,
    callback_data: AdminCB,
    state: FSMContext,
    services: ServiceContainer,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_cb(callback, services, is_admin):
        return
    await state.clear()
    try:
        item = await services.shop.get_product(callback_data.target_id)
    except BotError as exc:
        await callback.answer(exc.user_message[:200], show_alert=True)
        return
    await callback.answer()
    await _safe_edit_or_send(
        callback,
        _render_product_card(item),
        reply_markup=admin_product_manage_keyboard(item),
    )


@router.callback_query(AdminCB.filter(F.action == "toggle_product"))
async def cb_toggle_product(
    callback: CallbackQuery,
    callback_data: AdminCB,
    services: ServiceContainer,
    db_user: User,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_cb(callback, services, is_admin):
        return
    try:
        await services.shop.toggle_product_active(
            admin_id=db_user.id,
            product_id=callback_data.target_id,
            is_active=callback_data.extra == "1",
        )
        item = await services.shop.get_product(callback_data.target_id)
    except BotError as exc:
        await callback.answer(exc.user_message[:200], show_alert=True)
        return
    await callback.answer("✅ وضعیت محصول بروزرسانی شد.")
    await _safe_edit_or_send(
        callback,
        _render_product_card(item),
        reply_markup=admin_product_manage_keyboard(item),
    )


@router.callback_query(AdminCB.filter(F.action == "clear_stock"))
async def cb_clear_stock(
    callback: CallbackQuery,
    callback_data: AdminCB,
    services: ServiceContainer,
    db_user: User,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_cb(callback, services, is_admin):
        return
    try:
        disabled = await services.shop.disable_available_stock(
            admin_id=db_user.id,
            product_id=callback_data.target_id,
        )
        item = await services.shop.get_product(callback_data.target_id)
    except BotError as exc:
        await callback.answer(exc.user_message[:200], show_alert=True)
        return
    await callback.answer(f"🗑️ {disabled} مورد موجودی فروش‌نرفته پاکسازی (غیرفعال) شد.", show_alert=True)
    await _safe_edit_or_send(
        callback,
        _render_product_card(item),
        reply_markup=admin_product_manage_keyboard(item),
    )


@router.callback_query(AdminCB.filter(F.action == "edit_mode"))
async def cb_edit_product_mode(
    callback: CallbackQuery,
    callback_data: AdminCB,
    services: ServiceContainer,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_cb(callback, services, is_admin):
        return
    await callback.answer()
    await _safe_edit_or_send(
        callback,
        "🚚 روش تحویل جدید برای این محصول را انتخاب کنید:",
        reply_markup=admin_delivery_mode_keyboard(action="set_mode", target_id=callback_data.target_id),
    )


@router.callback_query(AdminCB.filter(F.action == "set_mode"))
async def cb_set_product_mode(
    callback: CallbackQuery,
    callback_data: AdminCB,
    services: ServiceContainer,
    db_user: User,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_cb(callback, services, is_admin):
        return
    try:
        mode = DeliveryMode(callback_data.extra)
        await services.shop.update_product(
            admin_id=db_user.id,
            product_id=callback_data.target_id,
            delivery_mode=mode,
        )
        item = await services.shop.get_product(callback_data.target_id)
    except (ValueError, BotError) as exc:
        msg = exc.user_message if isinstance(exc, BotError) else "❌ روش تحویل نامعتبر است."
        await callback.answer(msg[:200], show_alert=True)
        return
    await callback.answer("✅ روش تحویل بروزرسانی شد.")
    await _safe_edit_or_send(
        callback,
        _render_product_card(item),
        reply_markup=admin_product_manage_keyboard(item),
    )


@router.callback_query(AdminCB.filter(F.action == "edit_prod"))
async def cb_edit_product_field_start(
    callback: CallbackQuery,
    callback_data: AdminCB,
    state: FSMContext,
    services: ServiceContainer,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_cb(callback, services, is_admin):
        return
    prompts = {
        "title": "✏️ عنوان جدید محصول را ارسال کنید (۲ تا ۱۵۰ کاراکتر):",
        "price": "💰 قیمت جدید محصول را به <b>تومان</b> وارد کنید (مثلاً 180000):",
        "desc": "📄 توضیحات جدید محصول را ارسال کنید:",
        "days": "⏱️ مدت اعتبار جدید را به <b>روز</b> وارد کنید (یا <code>0</code> برای نامحدود):",
        "gb": "📶 حجم ترافیک جدید را به <b>گیگابایت</b> وارد کنید (یا <code>0</code> برای نامحدود):",
        "manual_stock": (
            "🔢 <b>تنظیم تعداد موجودی محصول (برای اکانت‌های فعالسازی روی ایمیل)</b>\n\n"
            "• عدد دقیق وارد کنید: مثلاً <code>15</code> (تنظیم روی ۱۵ عدد) یا <code>0</code> (ناموجود).\n"
            "• افزایش یا کاهش سریع: مثلاً <code>+5</code> (۵ تا اضافه کن) یا <code>-2</code> (۲ تا کم کن).\n"
            "• حالت نامحدود: کلمه <code>نامحدود</code> یا <code>-</code> را ارسال کنید:"
        ),
        "avail_timer": (
            "⏳ <b>تنظیم تایمر موجود بودن محصول</b>\n\n"
            "• تعداد <b>ساعت</b> باقی‌مانده تا پایان فروش این محصول را وارد کنید (مثلاً <code>24</code> برای ۲۴ ساعت یا <code>72</code> برای ۳ روز).\n"
            "• برای حذف تایمر و دائمی کردن موجودی، عدد <code>0</code> را بفرستید:"
        ),
        "sale_timer": (
            "🔥 <b>تنظیم تخفیف تایمردار (فروش ویژه) برای این محصول</b>\n\n"
            "• به فرمت <code>قیمت_تخفیف_تومان | مدت_ساعت</code> ارسال کنید.\n"
            "مثال: <code>390000 | 12</code> (قیمت ویژه ۳۹۰ هزار تومان به مدت ۱۲ ساعت)\n"
            "• برای لغو تخفیف تایمردار، عدد <code>0</code> را بفرستید:"
        ),
    }
    field = callback_data.extra
    if field not in prompts:
        await callback.answer("❌ فیلد ویرایش نامعتبر است.", show_alert=True)
        return
    await state.clear()
    await state.update_data(edit_product_id=callback_data.target_id, edit_field=field)
    await state.set_state(AdminStates.waiting_edit_product_value)
    await callback.answer()
    if callback.message:
        await callback.message.answer(prompts[field], reply_markup=cancel_flow_keyboard())


@router.message(AdminStates.waiting_edit_product_value)
async def msg_edit_product_value(
    message: Message,
    state: FSMContext,
    services: ServiceContainer,
    db_user: User,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_msg(message, services, is_admin):
        return
    data = await state.get_data()
    product_id = int(data.get("edit_product_id", 0))
    field = str(data.get("edit_field", ""))
    raw = (message.text or "").strip()

    try:
        if field == "title":
            await services.shop.update_product(admin_id=db_user.id, product_id=product_id, title=raw)
        elif field == "desc":
            await services.shop.update_product(admin_id=db_user.id, product_id=product_id, description=raw)
        elif field == "price":
            price = parse_positive_int(raw, min_value=1_000, max_value=500_000_000, field_name="قیمت")
            await services.shop.update_product(admin_id=db_user.id, product_id=product_id, price_toman=price)
        elif field == "days":
            days = parse_non_negative_int(raw, max_value=3650, field_name="مدت اعتبار (روز)")
            await services.shop.update_product(
                admin_id=db_user.id,
                product_id=product_id,
                duration_days=days if days > 0 else None,
            )
        elif field == "gb":
            gb = parse_non_negative_int(raw, max_value=100_000, field_name="حجم (گیگابایت)")
            await services.shop.update_product(
                admin_id=db_user.id,
                product_id=product_id,
                traffic_gb=gb if gb > 0 else None,
            )
        elif field == "manual_stock":
            if raw.lower() in {"-", "none", "unlimited", "نامحدود"}:
                await services.shop.update_product(
                    admin_id=db_user.id,
                    product_id=product_id,
                    manual_stock=None,
                )
            elif raw.startswith(("+", "-")) and len(raw) > 1:
                delta = parse_signed_int(raw, min_value=-1_000_000, max_value=1_000_000, field_name="تغییر تعداد موجودی")
                await services.shop.adjust_manual_stock(
                    admin_id=db_user.id,
                    product_id=product_id,
                    delta=delta,
                )
            else:
                cap_val = parse_non_negative_int(raw, max_value=1_000_000, field_name="تعداد موجودی")
                await services.shop.update_product(
                    admin_id=db_user.id,
                    product_id=product_id,
                    manual_stock=cap_val,
                )
        elif field == "avail_timer":
            hours = parse_non_negative_int(raw, max_value=8760, field_name="مدت موجودی (ساعت)")
            await services.shop.update_product(
                admin_id=db_user.id,
                product_id=product_id,
                available_until=(utcnow() + timedelta(hours=hours)) if hours > 0 else None,
            )
        elif field == "sale_timer":
            if raw in {"0", "۰", "-", "off", "لغو"}:
                await services.shop.update_product(
                    admin_id=db_user.id,
                    product_id=product_id,
                    sale_price_toman=None,
                    sale_ends_at=None,
                )
            else:
                parts = [part.strip() for part in raw.split("|")]
                if len(parts) != 2:
                    await message.answer(
                        "❌ فرمت نادرست است. مثال صحیح: <code>390000 | 12</code> (یا <code>0</code> برای لغو تخفیف).",
                        reply_markup=cancel_flow_keyboard(),
                    )
                    return
                sale_price = parse_positive_int(
                    parts[0], min_value=1_000, max_value=500_000_000, field_name="قیمت تخفیف‌خورده"
                )
                sale_hours = parse_positive_int(
                    parts[1], min_value=1, max_value=8760, field_name="مدت تخفیف (ساعت)"
                )
                await services.shop.update_product(
                    admin_id=db_user.id,
                    product_id=product_id,
                    sale_price_toman=sale_price,
                    sale_ends_at=utcnow() + timedelta(hours=sale_hours),
                )
        else:
            await state.clear()
            await message.answer("❌ نشست ویرایش نامعتبر شد.", reply_markup=admin_menu_keyboard())
            return
        item = await services.shop.get_product(product_id)
    except BotError as exc:
        await message.answer(exc.user_message, reply_markup=cancel_flow_keyboard())
        return

    await state.clear()
    await message.answer(
        "✅ محصول با موفقیت بروزرسانی شد!\n\n" + _render_product_card(item),
        reply_markup=admin_product_manage_keyboard(item),
    )


# -------------------- Step-by-Step Wizard for New VPN / Gemini Product --------------------


@router.callback_query(AdminCB.filter(F.action == "wizard_start"))
async def cb_wizard_start(
    callback: CallbackQuery,
    callback_data: AdminCB,
    state: FSMContext,
    services: ServiceContainer,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_cb(callback, services, is_admin):
        return
    raw_cat = callback_data.extra.upper()
    if raw_cat == "GEMINI":
        raw_cat = ProductCategory.PREMIUM.value
    try:
        category = ProductCategory(raw_cat)
    except ValueError:
        await callback.answer("❌ دسته‌بندی نامعتبر است.", show_alert=True)
        return

    await state.clear()
    await state.update_data(wizard_category=category.value)
    await state.set_state(AdminStates.wizard_title)
    await callback.answer()
    label = "سرویس VPN" if category == ProductCategory.VPN else "اکانت پرمیوم"
    example = (
        "مثلاً: VPN یک‌ماهه — ۵۰ گیگابایت آلمان"
        if category == ProductCategory.VPN
        else "مثلاً: اشتراک Gemini Pro / ChatGPT Plus / Canva Pro / Muse / Grok یک‌ماهه"
    )
    if callback.message:
        await callback.message.answer(
            f"➕ <b>ساخت {label} جدید (مرحله ۱ از ۵)</b>\n\n"
            f"عنوان محصول را وارد کنید ({example}):",
            reply_markup=cancel_flow_keyboard(),
        )


@router.message(AdminStates.wizard_title)
async def msg_wizard_title(
    message: Message,
    state: FSMContext,
    services: ServiceContainer,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_msg(message, services, is_admin):
        return
    try:
        title = validate_text(
            message.text or "", min_len=2, max_len=150, allow_newlines=False, field_name="عنوان محصول"
        )
    except BotError as exc:
        await message.answer(exc.user_message, reply_markup=cancel_flow_keyboard())
        return
    await state.update_data(wizard_title=title)
    await state.set_state(AdminStates.wizard_description)
    await message.answer(
        "📄 <b>مرحله ۲ از ۵:</b> توضیحات محصول را وارد کنید:",
        reply_markup=cancel_flow_keyboard(),
    )


@router.message(AdminStates.wizard_description)
async def msg_wizard_description(
    message: Message,
    state: FSMContext,
    services: ServiceContainer,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_msg(message, services, is_admin):
        return
    try:
        desc = validate_text(
            message.text or "", min_len=1, max_len=1000, allow_newlines=True, field_name="توضیحات محصول"
        )
    except BotError as exc:
        await message.answer(exc.user_message, reply_markup=cancel_flow_keyboard())
        return
    await state.update_data(wizard_description=desc)
    await state.set_state(AdminStates.wizard_price)
    await message.answer(
        "💰 <b>مرحله ۳ از ۵:</b> قیمت محصول را به <b>تومان</b> وارد کنید (مثلاً 250000):",
        reply_markup=cancel_flow_keyboard(),
    )


@router.message(AdminStates.wizard_price)
async def msg_wizard_price(
    message: Message,
    state: FSMContext,
    services: ServiceContainer,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_msg(message, services, is_admin):
        return
    try:
        price = parse_positive_int(
            message.text or "", min_value=1_000, max_value=500_000_000, field_name="قیمت محصول"
        )
    except BotError as exc:
        await message.answer(exc.user_message, reply_markup=cancel_flow_keyboard())
        return
    await state.update_data(wizard_price=price)
    await state.set_state(None)
    await message.answer(
        "🚚 <b>مرحله ۴ از ۵:</b> روش تحویل این محصول را انتخاب کنید:",
        reply_markup=admin_delivery_mode_keyboard(action="wizard_mode"),
    )


@router.callback_query(AdminCB.filter(F.action == "wizard_mode"))
async def cb_wizard_mode(
    callback: CallbackQuery,
    callback_data: AdminCB,
    state: FSMContext,
    services: ServiceContainer,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_cb(callback, services, is_admin):
        return
    data = await state.get_data()
    if "wizard_category" not in data or "wizard_price" not in data:
        await state.clear()
        await callback.answer("⚠️ نشست ساخت محصول منقضی شد. دوباره شروع کنید.", show_alert=True)
        return
    try:
        mode = DeliveryMode(callback_data.extra)
    except ValueError:
        await callback.answer("❌ روش تحویل نامعتبر است.", show_alert=True)
        return
    await state.update_data(wizard_delivery_mode=mode.value)
    await state.set_state(AdminStates.wizard_days)
    await callback.answer()
    await _safe_edit_or_send(
        callback,
        "⏱️ <b>مرحله ۵ از ۵:</b> مدت اعتبار محصول را به <b>روز</b> وارد کنید (مثلاً <code>30</code> یا <code>0</code> برای نامحدود):",
        reply_markup=cancel_flow_keyboard(),
    )


@router.message(AdminStates.wizard_days)
async def msg_wizard_days(
    message: Message,
    state: FSMContext,
    services: ServiceContainer,
    db_user: User,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_msg(message, services, is_admin):
        return
    try:
        days = parse_non_negative_int(message.text or "", max_value=3650, field_name="مدت اعتبار (روز)")
    except BotError as exc:
        await message.answer(exc.user_message, reply_markup=cancel_flow_keyboard())
        return

    data = await state.get_data()
    category_val = str(data.get("wizard_category", ""))
    if category_val == ProductCategory.VPN.value:
        await state.update_data(wizard_days=days)
        await state.set_state(AdminStates.wizard_traffic)
        await message.answer(
            "📶 <b>مرحله پایانی VPN:</b> حجم ترافیک را به <b>گیگابایت</b> وارد کنید (مثلاً <code>50</code> یا <code>0</code> برای نامحدود):",
            reply_markup=cancel_flow_keyboard(),
        )
        return

    # PREMIUM product: finalize immediately
    try:
        product = await services.shop.create_product(
            admin_id=db_user.id,
            category=ProductCategory(category_val),
            title=str(data["wizard_title"]),
            description=str(data["wizard_description"]),
            price_toman=int(data["wizard_price"]),
            delivery_mode=DeliveryMode(str(data["wizard_delivery_mode"])),
            duration_days=days if days > 0 else None,
            traffic_gb=None,
        )
        item = await services.shop.get_product(product.id)
    except (KeyError, ValueError, BotError) as exc:
        msg = exc.user_message if isinstance(exc, BotError) else "⚠️ نشست ساخت محصول ناقص شد؛ دوباره تلاش کنید."
        await state.clear()
        await message.answer(msg, reply_markup=admin_menu_keyboard())
        return

    await state.clear()
    await message.answer(
        "✅ اکانت پرمیوم جدید با موفقیت اضافه شد!\n"
        "می‌توانید همین الان ظرفیت عددی ایمیلی، تایمر موجودی، تخفیف تایمردار یا انبارش را از دکمه‌های زیر تنظیم کنید:\n\n"
        + _render_product_card(item),
        reply_markup=admin_product_manage_keyboard(item),
    )


@router.message(AdminStates.wizard_traffic)
async def msg_wizard_traffic(
    message: Message,
    state: FSMContext,
    services: ServiceContainer,
    db_user: User,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_msg(message, services, is_admin):
        return
    try:
        gb = parse_non_negative_int(message.text or "", max_value=100_000, field_name="حجم (گیگابایت)")
    except BotError as exc:
        await message.answer(exc.user_message, reply_markup=cancel_flow_keyboard())
        return

    data = await state.get_data()
    try:
        days = int(data.get("wizard_days", 0))
        product = await services.shop.create_product(
            admin_id=db_user.id,
            category=ProductCategory(str(data["wizard_category"])),
            title=str(data["wizard_title"]),
            description=str(data["wizard_description"]),
            price_toman=int(data["wizard_price"]),
            delivery_mode=DeliveryMode(str(data["wizard_delivery_mode"])),
            duration_days=days if days > 0 else None,
            traffic_gb=gb if gb > 0 else None,
        )
        item = await services.shop.get_product(product.id)
    except (KeyError, ValueError, BotError) as exc:
        msg = exc.user_message if isinstance(exc, BotError) else "⚠️ نشست ساخت محصول ناقص شد؛ دوباره تلاش کنید."
        await state.clear()
        await message.answer(msg, reply_markup=admin_menu_keyboard())
        return

    await state.clear()
    await message.answer(
        "✅ سرویس جدید VPN با موفقیت اضافه شد!\n"
        "می‌توانید همین الان کانفیگ‌های این سرویس را با دکمه «افزودن به انبار» اضافه کنید:\n\n"
        + _render_product_card(item),
        reply_markup=admin_product_manage_keyboard(item),
    )


@router.callback_query(AdminCB.filter(F.action == "stock_products"))
async def cb_stock_products(
    callback: CallbackQuery,
    services: ServiceContainer,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_cb(callback, services, is_admin):
        return
    items = await services.shop.list_products(active_only=False)
    await callback.answer()
    await _safe_edit_or_send(
        callback,
        "➕ محصولی را که می‌خواهید موجودی (کانفیگ VPN یا لینک اکانت پرمیوم) به آن اضافه کنید انتخاب نمایید:",
        reply_markup=admin_stock_products_keyboard(items),
    )


@router.callback_query(AdminCB.filter(F.action == "add_stock_pick"))
async def cb_add_stock_pick(
    callback: CallbackQuery,
    callback_data: AdminCB,
    state: FSMContext,
    services: ServiceContainer,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_cb(callback, services, is_admin):
        return
    await state.clear()
    await state.update_data(stock_product_id=callback_data.target_id)
    await state.set_state(AdminStates.waiting_add_stock_payloads)
    await callback.answer()
    if callback.message:
        await callback.message.answer(
            "🔐 <b>افزودن موجودی رمزنگاری‌شده به انبار</b>\n\n"
            "• اگر هر آیتم تک‌خطی است (مثل لینک VLESS/VMess)، هر مورد را در یک خط جدا ارسال کنید.\n"
            "• اگر آیتم‌ها چندخطی هستند (مثل مشخصات اکانت پرمیوم)، آن‌ها را با یک خط <code>---</code> از هم جدا کنید.\n\n"
            "تمام موارد پیش از ذخیره در دیتابیس با Fernet رمزنگاری می‌شوند.",
            reply_markup=cancel_flow_keyboard(),
        )


@router.message(AdminStates.waiting_add_stock_payloads)
async def msg_add_stock_payloads(
    message: Message,
    state: FSMContext,
    services: ServiceContainer,
    db_user: User,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_msg(message, services, is_admin):
        return
    raw = (message.text or "").strip()
    if "---" in raw:
        payloads = [block.strip() for block in raw.split("---") if block.strip()]
    else:
        payloads = [line.strip() for line in raw.splitlines() if line.strip()]

    data = await state.get_data()
    product_id = int(data.get("stock_product_id", 0))
    try:
        res = await services.shop.add_inventory_items(
            admin_id=db_user.id,
            product_id=product_id,
            raw_payloads=payloads,
        )
    except BotError as exc:
        await message.answer(exc.user_message, reply_markup=cancel_flow_keyboard())
        return

    await state.clear()
    item = await services.shop.get_product(res.product.id)
    await message.answer(
        f"✅ انبار محصول <b>{escape_html(res.product.title)}</b> بروزرسانی شد.\n"
        f"• اضافه‌شده (رمزنگاری‌شده): <b>{res.added_count}</b> مورد\n"
        f"• تکراری ردشده: <b>{res.skipped_duplicates}</b> مورد\n\n"
        + _render_product_card(item),
        reply_markup=admin_product_manage_keyboard(item),
    )


@router.callback_query(AdminCB.filter(F.action == "new_product"))
async def cb_new_product(
    callback: CallbackQuery,
    state: FSMContext,
    services: ServiceContainer,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_cb(callback, services, is_admin):
        return
    await state.set_state(AdminStates.waiting_new_product_data)
    await callback.answer()
    if callback.message:
        await callback.message.answer(
            "🛍️ <b>افزودن محصول جدید</b>\n\n"
            "اطلاعات را در یک خط با جداکننده <code>|</code> ارسال کنید:\n"
            "<code>CATEGORY | عنوان | قیمت_تومان | DELIVERY_MODE | روز | حجم_گیگ | توضیحات</code>\n\n"
            "• <b>CATEGORY</b>: <code>VPN</code> یا <code>PREMIUM</code>\n"
            "• <b>DELIVERY_MODE</b>: <code>AUTO_STOCK</code> یا <code>MANUAL</code> یا <code>AUTO_OR_MANUAL</code>\n"
            "• برای فیلدهای اختیاری (روز / حجم) می‌توانید <code>0</code> بگذارید.\n\n"
            "مثال:\n"
            "<code>VPN | وی‌پی‌ان ۵۰ گیگ ماهانه | 140000 | AUTO_OR_MANUAL | 30 | 50 | پرسرعت بدون قطعی</code>",
            reply_markup=cancel_flow_keyboard(),
        )


@router.message(AdminStates.waiting_new_product_data)
async def msg_new_product_data(
    message: Message,
    state: FSMContext,
    services: ServiceContainer,
    db_user: User,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_msg(message, services, is_admin):
        return
    parts = [p.strip() for p in (message.text or "").split("|")]
    if len(parts) < 7:
        await message.answer(
            "❌ فرمت نادرست است. باید دقیقاً ۷ بخش جداشده با | ارسال کنید.",
            reply_markup=cancel_flow_keyboard(),
        )
        return
    try:
        cat_raw = parts[0].upper()
        category = ProductCategory.PREMIUM if cat_raw == "GEMINI" else ProductCategory(cat_raw)
        title = parts[1]
        price = parse_positive_int(parts[2], min_value=1_000, max_value=500_000_000, field_name="قیمت")
        delivery_mode = DeliveryMode(parts[3].upper())
        days_raw = parse_non_negative_int(parts[4], max_value=3650, field_name="مدت اعتبار (روز)")
        gb_raw = parse_non_negative_int(parts[5], max_value=100_000, field_name="حجم (گیگابایت)")
        description = "|".join(parts[6:]).strip()
        product = await services.shop.create_product(
            admin_id=db_user.id,
            category=category,
            title=title,
            description=description,
            price_toman=price,
            delivery_mode=delivery_mode,
            duration_days=days_raw if days_raw > 0 else None,
            traffic_gb=gb_raw if gb_raw > 0 else None,
        )
    except (ValueError, BotError) as exc:
        msg = exc.user_message if isinstance(exc, BotError) else f"❌ خطا در مقادیر ورودی: {exc}"
        await message.answer(msg, reply_markup=cancel_flow_keyboard())
        return

    await state.clear()
    await message.answer(
        f"✅ محصول جدید <b>{escape_html(product.title)}</b> (#{product.id}) با قیمت {format_toman(int(product.price_toman))} ثبت شد.",
        reply_markup=admin_menu_keyboard(),
    )


# -------------------- Forced Join Channel Management --------------------


def _extract_forwarded_channel(message: Message):
    """Extract forwarded channel chat object from aiogram v3 forward_origin or legacy forward_from_chat."""
    origin = getattr(message, "forward_origin", None)
    if origin is not None and getattr(origin, "type", None) == "channel":
        chat = getattr(origin, "chat", None)
        if chat is not None and getattr(chat, "id", None) is not None:
            return chat
    legacy_chat = getattr(message, "forward_from_chat", None)
    if legacy_chat is not None and getattr(legacy_chat, "type", None) == "channel":
        return legacy_chat
    return None


@router.my_chat_member()
async def on_bot_promoted_in_channel(
    event: ChatMemberUpdated,
    bot: Bot,
    services: ServiceContainer,
) -> None:
    """Auto-bind a private/public forced-join channel when an authorized superuser promotes the bot to admin."""
    if getattr(event.chat, "type", None) != "channel":
        return
    new_status = str(getattr(event.new_chat_member, "status", "")).lower()
    if new_status != "administrator":
        return

    actor = event.from_user
    if actor is None:
        return
    is_superuser = await services.admin_auth.resolve_and_pin_superuser(
        user_id=actor.id,
        username=actor.username,
    )
    if not is_superuser:
        try:
            await services.audit.log_security_event(
                actor_id=actor.id,
                action="UNAUTHORIZED_CHANNEL_BIND_ATTEMPT",
                target_type="channel",
                target_id=str(event.chat.id),
                details={"title": str(getattr(event.chat, "title", ""))[:64]},
            )
        except Exception:
            logger.warning("Failed to audit unauthorized channel bind attempt by actor=%s", actor.id)
        return

    invite_link = services.settings.default_forced_channel_invite_link
    if not invite_link:
        username = getattr(event.chat, "username", None)
        if username:
            invite_link = f"https://t.me/{username}"
        else:
            try:
                invite_link = await bot.export_chat_invite_link(event.chat.id)
            except Exception:
                return

    title = getattr(event.chat, "title", None) or "کانال رسمی فروشگاه"
    try:
        ch = await services.channels.add_channel(
            admin_id=actor.id,
            chat_id=str(event.chat.id),
            title=title,
            invite_link=invite_link,
        )
    except DuplicateSubmissionError:
        return
    except BotError as exc:
        logger.warning("Auto-bind forced channel failed: %s", exc.user_message)
        return

    try:
        await bot.send_message(
            chat_id=actor.id,
            text=(
                "✅ <b>کانال جوین اجباری به‌صورت خودکار متصل و فعال شد!</b>\n\n"
                f"• نام کانال: <b>{escape_html(ch.title)}</b>\n"
                f"• شناسه عددی: <code>{escape_html(ch.chat_id)}</code>\n"
                f"• لینک عضویت: {escape_html(ch.invite_link)}\n\n"
                "از این لحظه تمام کاربران قبل از استفاده از ربات باید عضو این کانال شوند."
            ),
        )
    except Exception as exc:
        logger.debug("Could not notify superuser %s about auto-bound channel: %s", actor.id, type(exc).__name__)


@router.callback_query(AdminCB.filter(F.action == "channels"))
async def cb_admin_channels(
    callback: CallbackQuery,
    services: ServiceContainer,
    db_user: User,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_cb(callback, services, is_admin):
        return
    channels = await services.channels.list_all_channels(admin_id=db_user.id)
    await callback.answer()
    default_link = services.settings.default_forced_channel_invite_link
    hint = ""
    if not channels and default_link:
        hint = (
            f"\n\n🔗 <b>لینک کانال پیش‌فرض تنظیم‌شده:</b> <code>{escape_html(default_link)}</code>\n"
            "برای اتصال فوری این کانال خصوصی، ربات را در کانال <b>ادمین</b> کنید (خودکار وصل می‌شود) "
            "یا دکمه «➕ افزودن کانال اجباری جدید» را زده و <b>یک پیام از کانال فوروارد کنید</b>."
        )
    text = (
        "📢 <b>مدیریت کانال‌های جوین اجباری</b>\n\n"
        "⚠️ توجه: ربات حتماً باید در کانال‌های زیر <b>ادمین</b> باشد تا بتواند عضویت کاربران را بررسی کند.\n"
        "برای فعال/غیرفعال کردن هر کانال روی نام آن کلیک کنید:"
        + hint
    )
    if callback.message:
        try:
            await callback.message.edit_text(text, reply_markup=admin_channels_keyboard(channels))
        except Exception:
            await callback.message.answer(text, reply_markup=admin_channels_keyboard(channels))


@router.callback_query(AdminCB.filter(F.action == "add_channel"))
async def cb_add_channel(
    callback: CallbackQuery,
    state: FSMContext,
    services: ServiceContainer,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_cb(callback, services, is_admin):
        return
    await state.set_state(AdminStates.waiting_add_channel_data)
    await callback.answer()
    default_link = services.settings.default_forced_channel_invite_link
    link_note = (
        f" (لینک پیش‌فرض <code>{escape_html(default_link)}</code> خودکار روی آن ثبت می‌شود)"
        if default_link
        else ""
    )
    if callback.message:
        await callback.message.answer(
            "📢 <b>افزودن کانال جوین اجباری</b>\n\n"
            f"<b>روش ۱ (سریع‌ترین برای کانال خصوصی):</b>\n"
            f"ابتدا ربات را در کانال <b>ادمین</b> کنید و همین الان <b>یک پست از آن کانال را به اینجا فوروارد کنید</b>{link_note}.\n\n"
            "<b>روش ۲ (دستی):</b>\n"
            "<code>@ChannelUsername یا -100... | نام نمایشی کانال | https://t.me/...</code>\n"
            "مثال:\n"
            "<code>-1001234567890 | کانال رسمی فروشگاه | https://t.me/+2D2_nHdwDsZhYTNk</code>",
            reply_markup=cancel_flow_keyboard(),
        )


@router.message(AdminStates.waiting_add_channel_data)
async def msg_add_channel_data(
    message: Message,
    state: FSMContext,
    services: ServiceContainer,
    db_user: User,
    is_admin: bool,
    bot: Bot | None = None,
) -> None:
    if not await _ensure_admin_msg(message, services, is_admin):
        return

    fwd_chat = _extract_forwarded_channel(message)
    if fwd_chat is not None:
        chat_id_str = str(fwd_chat.id)
        title = getattr(fwd_chat, "title", None) or "کانال رسمی فروشگاه"
        # Verify bot is actually admin in this channel before enabling fail-closed join!
        if bot is not None:
            try:
                me = await bot.get_me()
                bot_member = await bot.get_chat_member(chat_id=fwd_chat.id, user_id=me.id)
                bot_status = str(getattr(bot_member, "status", "")).lower()
                if bot_status not in {"administrator", "creator"}:
                    await message.answer(
                        "⚠️ ربات هنوز در کانال <b>"
                        f"{escape_html(title)}</b> (<code>{escape_html(chat_id_str)}</code>) <b>ادمین</b> نیست!\n\n"
                        "لطفاً ابتدا ربات را در کانال ادمین کنید و سپس دوباره یک پیام فوروارد کنید.",
                        reply_markup=cancel_flow_keyboard(),
                    )
                    return
            except Exception:
                await message.answer(
                    "⚠️ ربات دسترسی بررسی کانال <b>"
                    f"{escape_html(title)}</b> (<code>{escape_html(chat_id_str)}</code>) را ندارد.\n\n"
                    "ابتدا ربات را در این کانال <b>ادمین</b> کنید و مجدداً پیام را فوروارد کنید.",
                    reply_markup=cancel_flow_keyboard(),
                )
                return

        invite_link = services.settings.default_forced_channel_invite_link
        if not invite_link:
            username = getattr(fwd_chat, "username", None)
            if username:
                invite_link = f"https://t.me/{username}"
            elif bot is not None:
                try:
                    invite_link = await bot.export_chat_invite_link(fwd_chat.id)
                except Exception:
                    invite_link = ""

        if not invite_link:
            await message.answer(
                f"شناسه کانال پیدا شد: <code>{escape_html(chat_id_str)}</code>\n"
                "لطفاً لینک دعوت را به فرمت زیر ارسال کنید:\n"
                f"<code>{escape_html(chat_id_str)} | {escape_html(title)} | https://t.me/+...</code>",
                reply_markup=cancel_flow_keyboard(),
            )
            return

        try:
            ch = await services.channels.add_channel(
                admin_id=db_user.id,
                chat_id=chat_id_str,
                title=title,
                invite_link=invite_link,
            )
        except BotError as exc:
            await message.answer(exc.user_message, reply_markup=cancel_flow_keyboard())
            return

        await state.clear()
        await message.answer(
            f"✅ کانال خصوصی <b>{escape_html(ch.title)}</b> (<code>{escape_html(ch.chat_id)}</code>) "
            f"با لینک {escape_html(ch.invite_link)} به جوین اجباری اضافه و فعال شد!",
            reply_markup=admin_menu_keyboard(),
        )
        return

    parts = [p.strip() for p in (message.text or "").split("|")]
    if len(parts) != 3:
        await message.answer(
            "❌ یا یک پیام از کانال را فوروارد کنید، یا دقیقاً ۳ بخش جداشده با | ارسال کنید.",
            reply_markup=cancel_flow_keyboard(),
        )
        return
    try:
        ch = await services.channels.add_channel(
            admin_id=db_user.id,
            chat_id=parts[0],
            title=parts[1],
            invite_link=parts[2],
        )
    except BotError as exc:
        await message.answer(exc.user_message, reply_markup=cancel_flow_keyboard())
        return

    await state.clear()
    await message.answer(
        f"✅ کانال <b>{escape_html(ch.title)}</b> (<code>{escape_html(ch.chat_id)}</code>) به جوین اجباری اضافه شد.",
        reply_markup=admin_menu_keyboard(),
    )


@router.callback_query(AdminCB.filter(F.action == "toggle_channel"))
async def cb_toggle_channel(
    callback: CallbackQuery,
    callback_data: AdminCB,
    services: ServiceContainer,
    db_user: User,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_cb(callback, services, is_admin):
        return
    try:
        await services.channels.toggle_channel(
            admin_id=db_user.id,
            channel_id=callback_data.target_id,
            is_active=callback_data.extra == "1",
        )
    except BotError as exc:
        await callback.answer(exc.user_message[:200], show_alert=True)
        return
    channels = await services.channels.list_all_channels(admin_id=db_user.id)
    await callback.answer("وضعیت کانال تغییر کرد.")
    if callback.message:
        await callback.message.edit_reply_markup(reply_markup=admin_channels_keyboard(channels))


@router.callback_query(AdminCB.filter(F.action == "remove_channel"))
async def cb_remove_channel(
    callback: CallbackQuery,
    callback_data: AdminCB,
    services: ServiceContainer,
    db_user: User,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_cb(callback, services, is_admin):
        return
    try:
        await services.channels.remove_channel(
            admin_id=db_user.id,
            channel_id=callback_data.target_id,
        )
    except BotError as exc:
        await callback.answer(exc.user_message[:200], show_alert=True)
        return
    channels = await services.channels.list_all_channels(admin_id=db_user.id)
    await callback.answer("کانال حذف شد.")
    if callback.message:
        await callback.message.edit_reply_markup(reply_markup=admin_channels_keyboard(channels))


# -------------------- Coupons, Balance Adjust, Ban/Unban --------------------


@router.callback_query(AdminCB.filter(F.action == "create_coupon"))
async def cb_create_coupon(
    callback: CallbackQuery,
    state: FSMContext,
    services: ServiceContainer,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_cb(callback, services, is_admin):
        return
    await state.set_state(AdminStates.waiting_create_coupon_data)
    await callback.answer()
    if callback.message:
        await callback.message.answer(
            "🎟️ <b>ساخت کد تخفیف جدید</b>\n\n"
            "فرمت:\n"
            "<code>CODE | درصد(1-90) | تعداد_استفاده | سقف_تخفیف_تومان(یا 0) | اعتبار_ساعت(یا 0)</code>\n\n"
            "مثال:\n"
            "<code>OFF20 | 20 | 50 | 100000 | 168</code>",
            reply_markup=cancel_flow_keyboard(),
        )


@router.message(AdminStates.waiting_create_coupon_data)
async def msg_create_coupon_data(
    message: Message,
    state: FSMContext,
    services: ServiceContainer,
    db_user: User,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_msg(message, services, is_admin):
        return
    parts = [p.strip() for p in (message.text or "").split("|")]
    if len(parts) != 5:
        await message.answer("❌ دقیقاً ۵ بخش جداشده با | ارسال کنید.", reply_markup=cancel_flow_keyboard())
        return
    try:
        percent = parse_positive_int(parts[1], min_value=1, max_value=90, field_name="درصد تخفیف")
        max_uses = parse_positive_int(parts[2], min_value=1, max_value=100_000, field_name="تعداد استفاده")
        max_disc = parse_non_negative_int(parts[3], max_value=500_000_000, field_name="سقف تخفیف")
        hours = parse_non_negative_int(parts[4], max_value=8760, field_name="مدت اعتبار (ساعت)")
        coupon = await services.coupons.create_coupon(
            admin_id=db_user.id,
            code=parts[0],
            discount_percent=percent,
            max_uses=max_uses,
            max_discount_toman=max_disc if max_disc > 0 else None,
            expires_in_hours=hours if hours > 0 else None,
        )
    except BotError as exc:
        await message.answer(exc.user_message, reply_markup=cancel_flow_keyboard())
        return

    await state.clear()
    await message.answer(
        f"✅ کد تخفیف <code>{escape_html(coupon.code)}</code> ({coupon.discount_percent}% | ظرفیت {coupon.max_uses}) ساخته شد.",
        reply_markup=admin_menu_keyboard(),
    )


@router.callback_query(AdminCB.filter(F.action == "adjust_balance"))
async def cb_adjust_balance(
    callback: CallbackQuery,
    state: FSMContext,
    services: ServiceContainer,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_cb(callback, services, is_admin):
        return
    await state.set_state(AdminStates.waiting_balance_adjust_data)
    await callback.answer()
    if callback.message:
        await callback.message.answer(
            "💰 <b>تغییر دستی موجودی کاربر</b>\n\n"
            "فرمت:\n"
            "<code>user_id | +/-مبلغ | دلیل</code>\n\n"
            "مثال:\n"
            "<code>123456789 | +50000 | هدیه جبرانی</code>",
            reply_markup=cancel_flow_keyboard(),
        )


@router.message(AdminStates.waiting_balance_adjust_data)
async def msg_adjust_balance(
    message: Message,
    state: FSMContext,
    services: ServiceContainer,
    db_user: User,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_msg(message, services, is_admin):
        return
    parts = [p.strip() for p in (message.text or "").split("|")]
    if len(parts) != 3:
        await message.answer("❌ دقیقاً ۳ بخش جداشده با | ارسال کنید.", reply_markup=cancel_flow_keyboard())
        return
    try:
        target_id = parse_positive_int(parts[0], min_value=1, max_value=10**15, field_name="آیدی کاربر")
        delta = parse_signed_int(parts[1], min_value=-500_000_000, max_value=500_000_000, field_name="مبلغ")
        user, tx = await services.wallet.admin_adjust_balance(
            admin_id=db_user.id,
            target_user_id=target_id,
            delta=delta,
            reason=parts[2],
        )
    except BotError as exc:
        await message.answer(exc.user_message, reply_markup=cancel_flow_keyboard())
        return

    await state.clear()
    await message.answer(
        f"✅ موجودی کاربر <code>{user.id}</code> بروزرسانی شد.\n"
        f"• قبل: {format_toman(int(tx.balance_before))}\n"
        f"• جدید: <b>{format_toman(int(tx.balance_after))}</b>",
        reply_markup=admin_menu_keyboard(),
    )


@router.callback_query(AdminCB.filter(F.action == "ban_user"))
async def cb_ban_user(
    callback: CallbackQuery,
    state: FSMContext,
    services: ServiceContainer,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_cb(callback, services, is_admin):
        return
    await state.set_state(AdminStates.waiting_ban_user_data)
    await callback.answer()
    if callback.message:
        await callback.message.answer(
            "🚫 <b>مسدودسازی / رفع مسدودیت کاربر</b>\n\n"
            "فرمت:\n"
            "<code>user_id | ban یا unban | دلیل</code>\n\n"
            "مثال:\n"
            "<code>123456789 | ban | ارسال فیش جعلی</code>",
            reply_markup=cancel_flow_keyboard(),
        )


@router.message(AdminStates.waiting_ban_user_data)
async def msg_ban_user(
    message: Message,
    state: FSMContext,
    services: ServiceContainer,
    db_user: User,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_msg(message, services, is_admin):
        return
    parts = [p.strip() for p in (message.text or "").split("|")]
    if len(parts) < 2:
        await message.answer("❌ حداقل آیدی کاربر و ban/unban را با | ارسال کنید.", reply_markup=cancel_flow_keyboard())
        return
    try:
        target_id = parse_positive_int(parts[0], min_value=1, max_value=10**15, field_name="آیدی کاربر")
        action = parts[1].lower()
        if action not in {"ban", "unban"}:
            raise ValueError("action must be ban or unban")
        reason = parts[2] if len(parts) >= 3 and parts[2] else None
        user = await services.users.set_ban_status(
            admin_id=db_user.id,
            target_user_id=target_id,
            is_banned=(action == "ban"),
            reason=reason,
        )
    except (ValueError, BotError) as exc:
        msg = exc.user_message if isinstance(exc, BotError) else "❌ مقدار دوم باید ban یا unban باشد."
        await message.answer(msg, reply_markup=cancel_flow_keyboard())
        return

    await state.clear()
    status_text = "مسدود شد 🚫" if user.is_banned else "رفع مسدودیت شد ✅"
    await message.answer(
        f"کاربر <code>{user.id}</code> با موفقیت {status_text}",
        reply_markup=admin_menu_keyboard(),
    )


# -------------------- CSV / Excel Exports (Gender, Nickname, Orders, Carts) --------------------


@router.callback_query(AdminCB.filter(F.action == "csv_menu"))
async def cb_csv_menu(
    callback: CallbackQuery,
    state: FSMContext,
    services: ServiceContainer,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_cb(callback, services, is_admin):
        return
    await state.clear()
    await callback.answer()
    text = (
        "📊 <b>خروجی گزارش‌های CSV (سازگار با اکسل و فارسی)</b>\n\n"
        "فایل‌ها با فرمت <code>UTF-8 BOM</code> و محافظت کامل در برابر CSV Formula Injection تولید می‌شوند "
        "و شامل نام، <b>نیک‌نیم</b>، <b>جنسیت (پسر/دختر)</b> و جزئیات خریدها و سبد خرید هستند:"
    )
    await _safe_edit_or_send(callback, text, reply_markup=admin_csv_menu_keyboard())


@router.callback_query(
    AdminCB.filter(F.action.in_({"csv_orders", "csv_carts", "csv_users", "csv_deposits", "csv_ledger"}))
)
async def cb_csv_download(
    callback: CallbackQuery,
    callback_data: AdminCB,
    bot: Bot,
    services: ServiceContainer,
    db_user: User,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_cb(callback, services, is_admin):
        return
    try:
        if callback_data.action == "csv_orders":
            report = await services.exports.export_orders_csv(admin_id=db_user.id)
            label = "گزارش خریدها + جنسیت و نیک‌نیم مشتریان"
        elif callback_data.action == "csv_carts":
            report = await services.exports.export_active_carts_csv(admin_id=db_user.id)
            label = "گزارش سبد خریدهای فعال"
        elif callback_data.action == "csv_users":
            report = await services.exports.export_users_csv(admin_id=db_user.id)
            label = "گزارش کل کاربران و پروفایل‌ها"
        elif callback_data.action == "csv_deposits":
            report = await services.exports.export_deposits_csv(admin_id=db_user.id)
            label = "گزارش تمام واریزی‌ها و رسیدها"
        else:
            report = await services.exports.export_ledger_csv(admin_id=db_user.id)
            label = "گزارش دفتر کل تراکنش‌های مالی (Ledger)"
    except BotError as exc:
        await callback.answer(exc.user_message[:200], show_alert=True)
        return

    await callback.answer("📥 در حال ارسال فایل CSV...")
    chat_id = callback.message.chat.id if callback.message else db_user.id
    doc = BufferedInputFile(report.content_bytes, filename=report.filename)
    await bot.send_document(
        chat_id=chat_id,
        document=doc,
        caption=f"📊 <b>{label}</b>\n• تعداد ردیف‌ها: <b>{report.row_count:,}</b>",
    )


@router.callback_query(AdminCB.filter(F.action == "gui_report"))
async def cb_gui_html_report(
    callback: CallbackQuery,
    bot: Bot,
    services: ServiceContainer,
    db_user: User,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_cb(callback, services, is_admin):
        return
    try:
        report = await services.exports.export_gui_html_report(admin_id=db_user.id)
    except BotError as exc:
        await callback.answer(exc.user_message[:200], show_alert=True)
        return

    await callback.answer("🖥️ در حال ارسال داشبورد جدولی گرافیکی...")
    chat_id = callback.message.chat.id if callback.message else db_user.id
    doc = BufferedInputFile(report.content_bytes, filename=report.filename)
    await bot.send_document(
        chat_id=chat_id,
        document=doc,
        caption=(
            "🖥️ <b>داشبورد جدولی گرافیکی (GUI / HTML)</b>\n"
            f"• سفارش‌ها: <b>{report.orders_count:,}</b> | سبدهای فعال: <b>{report.carts_count:,}</b>\n"
            f"• کاربران: <b>{report.users_count:,}</b> | واریزی‌ها: <b>{report.deposits_count:,}</b>\n\n"
            "📌 فایل را روی گوشی یا کامپیوتر باز کنید تا جداول قابل جستجو، فیلتر پسر/دختر و خروجی PDF را ببینید."
        ),
    )


@router.callback_query(AdminCB.filter(F.action == "db_backup"))
async def cb_db_backup(
    callback: CallbackQuery,
    bot: Bot,
    services: ServiceContainer,
    db_user: User,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_cb(callback, services, is_admin):
        return
    try:
        backup = await services.exports.export_sqlite_backup(admin_id=db_user.id)
    except BotError as exc:
        await callback.answer(exc.user_message[:200], show_alert=True)
        return

    await callback.answer("📦 در حال ارسال بکاپ کامل دیتابیس...")
    chat_id = callback.message.chat.id if callback.message else db_user.id
    size_kb = backup.size_bytes / 1024
    doc = BufferedInputFile(backup.content_bytes, filename=backup.filename)
    await bot.send_document(
        chat_id=chat_id,
        document=doc,
        caption=(
            f"📦 <b>بکاپ کامل و یکپارچه دیتابیس SQLite</b>\n"
            f"• حجم فایل: <b>{size_kb:.1f} کیلوبایت</b>\n"
            f"🔐 <i>محتوای انبارها و سفارش‌ها در این فایل با Fernet رمزنگاری شده‌اند.</i>"
        ),
    )


@router.callback_query(AdminCB.filter(F.action == "inspect_user"))
async def cb_inspect_user_start(
    callback: CallbackQuery,
    state: FSMContext,
    services: ServiceContainer,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_cb(callback, services, is_admin):
        return
    await state.clear()
    await state.set_state(AdminStates.waiting_inspect_user_query)
    await callback.answer()
    if callback.message:
        await callback.message.answer(
            "🔍 <b>جستجوی پرونده کامل کاربر</b>\n\n"
            "آیدی عددی یا <code>@یوزرنیم</code> کاربر را ارسال کنید:",
            reply_markup=cancel_flow_keyboard(),
        )


@router.message(AdminStates.waiting_inspect_user_query)
async def msg_inspect_user_query(
    message: Message,
    state: FSMContext,
    services: ServiceContainer,
    db_user: User,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_msg(message, services, is_admin):
        return
    try:
        dossier = await services.users.get_user_dossier(
            admin_id=db_user.id,
            query=(message.text or "").strip(),
        )
    except BotError as exc:
        await message.answer(exc.user_message, reply_markup=cancel_flow_keyboard())
        return

    await state.clear()
    u = dossier.user
    uname = f"@{escape_html(u.username)}" if u.username else "ندارد"
    nick = escape_html(u.nickname) if u.nickname else "ندارد"
    email_str = f"<code>{escape_html(u.email)}</code>" if u.email else "ندارد"
    ban_str = f"🚫 مسدود ({escape_html(u.ban_reason or 'بدون توضیح')})" if u.is_banned else "🟢 فعال"
    lines = [
        f"🔍 <b>پرونده کامل کاربر <code>{u.id}</code></b>\n",
        f"• پروفایل تلگرام: <a href=\"tg://user?id={u.id}\">{escape_html(u.full_name)}</a> ({uname})",
        f"• نیک‌نیم: <b>{nick}</b> | جنسیت: <b>{UserService.gender_label(u.gender)}</b>",
        f"• ایمیل: {email_str}",
        f"• وضعیت حساب: {ban_str}",
        f"• موجودی فعلی: <b>{format_toman(dossier.wallet.balance)}</b>",
        f"• کل واریزهای تاییدشده: <b>{format_toman(dossier.wallet.total_deposited)}</b> ({dossier.approved_deposits_count} مورد)",
        f"• کل خریدها: <b>{format_toman(dossier.wallet.total_spent)}</b>",
        f"• معرف: <code>{u.referred_by or 'ندارد'}</code> | زیرمجموعه‌ها: <b>{dossier.referrals_count} نفر</b>",
    ]
    if dossier.active_cart_lines:
        lines.append("\n🛒 <b>اقلام سبد خرید فعال:</b>")
        for title, qty in dossier.active_cart_lines:
            lines.append(f"• {escape_html(title)} (×{qty})")
    if dossier.recent_orders:
        lines.append("\n📦 <b>آخرین سفارش‌ها:</b>")
        for order in dossier.recent_orders[:6]:
            lines.append(
                f"• #{order.id} [{escape_html(order.product_category)}] {escape_html(order.product_title_snapshot[:30])} — "
                f"{format_toman(int(order.final_price_toman))} ({escape_html(order.status)})"
            )
    await message.answer("\n".join(lines), reply_markup=admin_csv_menu_keyboard())


@router.callback_query(AdminCB.filter(F.action == "superusers"))
async def cb_superuser_status(
    callback: CallbackQuery,
    services: ServiceContainer,
    db_user: User,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_cb(callback, services, is_admin):
        return
    summary = await services.admin_auth.get_status_summary(admin_id=db_user.id)
    binding_map = {b.username_lower: int(b.telegram_user_id) for b in summary.bindings}
    lines = ["👑 <b>وضعیت سوپریوزرهای مجاز سیستم</b>\n"]
    if summary.configured_usernames:
        lines.append("🔐 <b>سوپریوزرهای یوزرنیم (TOFU Pinned):</b>")
        for uname in summary.configured_usernames:
            pinned_uid = binding_map.get(uname)
            if pinned_uid:
                lines.append(f"• <code>@{escape_html(uname)}</code> — 🟢 پین دائم روی آیدی <code>{pinned_uid}</code>")
            else:
                lines.append(f"• <code>@{escape_html(uname)}</code> — 🟡 در انتظار اولین /start برای پین دائم")
    if summary.configured_ids:
        ids_str = ", ".join(f"<code>{uid}</code>" for uid in summary.configured_ids)
        lines.append(f"\n🆔 <b>آیدی‌های عددی ثابت (ADMIN_IDS):</b> {ids_str}")
    lines.append(
        "\n🛡️ <i>پس از اولین ورود هر سوپریوزر، آیدی عددی واقعی اکانت او قفل دائم می‌شود تا حتی در صورت تغییر یوزرنیم، هیچ فرد دیگری نتواند با آن یوزرنیم دسترسی بگیرد.</i>"
    )
    await callback.answer()
    await _safe_edit_or_send(callback, "\n".join(lines), reply_markup=admin_csv_menu_keyboard())


# -------------------- Segmented Broadcast (All / Male / Female / Buyers) --------------------

_AUDIENCE_LABELS = {
    BroadcastAudience.ALL.value: "همه کاربران فعال",
    BroadcastAudience.MALE.value: "فقط کاربران پسر 👦",
    BroadcastAudience.FEMALE.value: "فقط کاربران دختر 👧",
    BroadcastAudience.BUYERS.value: "فقط مشتریان خریدکرده 🛒",
}


@router.callback_query(AdminCB.filter(F.action == "bc_menu"))
async def cb_broadcast_menu(
    callback: CallbackQuery,
    state: FSMContext,
    services: ServiceContainer,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_cb(callback, services, is_admin):
        return
    await state.clear()
    await callback.answer()
    await _safe_edit_or_send(
        callback,
        "📢 <b>پیام همگانی هدفمند (Segmented Broadcast)</b>\n\n"
        "گروه مخاطب مورد نظر را انتخاب کنید:",
        reply_markup=admin_broadcast_audience_keyboard(),
    )


@router.callback_query(AdminCB.filter(F.action == "bc_pick"))
async def cb_broadcast_pick(
    callback: CallbackQuery,
    callback_data: AdminCB,
    state: FSMContext,
    services: ServiceContainer,
    db_user: User,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_cb(callback, services, is_admin):
        return
    try:
        audience = BroadcastAudience(callback_data.extra)
        targets = await services.broadcast.list_target_user_ids(
            admin_id=db_user.id,
            audience=audience,
        )
    except (ValueError, BotError) as exc:
        msg = exc.user_message if isinstance(exc, BotError) else "❌ گروه مخاطب نامعتبر است."
        await callback.answer(msg[:200], show_alert=True)
        return

    if not targets:
        await callback.answer("⚠️ هیچ کاربری در این گروه مخاطب یافت نشد.", show_alert=True)
        return

    await state.clear()
    await state.update_data(broadcast_audience=audience.value, broadcast_count=len(targets))
    await state.set_state(AdminStates.waiting_broadcast_text)
    await callback.answer()
    label = _AUDIENCE_LABELS.get(audience.value, audience.value)
    if callback.message:
        await callback.message.answer(
            f"📢 مخاطب انتخاب‌شده: <b>{label}</b> ({len(targets):,} نفر)\n\n"
            "✍️ متن پیام همگانی را ارسال کنید (پیش از ارسال نهایی، پیش‌نمایش و تایید می‌گیرم):",
            reply_markup=cancel_flow_keyboard(),
        )


@router.message(AdminStates.waiting_broadcast_text)
async def msg_broadcast_text(
    message: Message,
    state: FSMContext,
    services: ServiceContainer,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_msg(message, services, is_admin):
        return
    try:
        clean_text = validate_text(
            message.text or "", min_len=2, max_len=3500, allow_newlines=True, field_name="متن پیام همگانی"
        )
    except BotError as exc:
        await message.answer(exc.user_message, reply_markup=cancel_flow_keyboard())
        return

    data = await state.get_data()
    audience_val = str(data.get("broadcast_audience", BroadcastAudience.ALL.value))
    count = int(data.get("broadcast_count", 0))
    label = _AUDIENCE_LABELS.get(audience_val, audience_val)

    await state.update_data(broadcast_text=clean_text)
    await state.set_state(None)
    await message.answer(
        f"👀 <b>پیش‌نمایش پیام همگانی</b>\n\n"
        f"• گروه مخاطب: <b>{label}</b> (~{count:,} نفر)\n"
        f"• متن پیام:\n<i>{escape_html(clean_text)}</i>\n\n"
        "آیا ارسال به این گروه را تایید می‌کنید؟",
        reply_markup=admin_broadcast_confirm_keyboard(),
    )


@router.callback_query(AdminCB.filter(F.action == "bc_confirm"))
async def cb_broadcast_confirm(
    callback: CallbackQuery,
    state: FSMContext,
    bot: Bot,
    services: ServiceContainer,
    db_user: User,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_cb(callback, services, is_admin):
        return
    data = await state.get_data()
    raw_text = data.get("broadcast_text")
    audience_val = data.get("broadcast_audience")
    if not raw_text or not audience_val:
        await state.clear()
        await callback.answer("⚠️ نشست پیام همگانی منقضی شده است.", show_alert=True)
        return

    await state.clear()
    await callback.answer("⏳ ارسال پیام همگانی شروع شد...")
    try:
        report = await services.broadcast.send_broadcast(
            bot=bot,
            admin_id=db_user.id,
            audience=BroadcastAudience(str(audience_val)),
            raw_text=str(raw_text),
        )
    except (ValueError, BotError) as exc:
        msg = exc.user_message if isinstance(exc, BotError) else "❌ خطا در ارسال پیام همگانی."
        await _safe_edit_or_send(callback, msg, reply_markup=admin_menu_keyboard())
        return

    label = _AUDIENCE_LABELS.get(report.audience.value, report.audience.value)
    await _safe_edit_or_send(
        callback,
        f"✅ <b>ارسال پیام همگانی به پایان رسید!</b>\n\n"
        f"• مخاطب: <b>{label}</b>\n"
        f"• کل هدف‌ها: <b>{report.total_targets:,}</b>\n"
        f"• ارسال موفق: <b>{report.sent_count:,}</b>\n"
        f"• ناموفق/بلاک‌شده: <b>{report.failed_count:,}</b>",
        reply_markup=admin_menu_keyboard(),
    )


# -------------------- Admin Support Tickets --------------------


@router.callback_query(AdminCB.filter(F.action == "open_tickets"))
async def cb_admin_open_tickets(
    callback: CallbackQuery,
    state: FSMContext,
    services: ServiceContainer,
    db_user: User,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_cb(callback, services, is_admin):
        return
    await state.clear()
    tickets = await services.tickets.list_open_tickets(admin_id=db_user.id, limit=15)
    await callback.answer()
    if not tickets:
        await _safe_edit_or_send(
            callback,
            "✅ هیچ تیکت پشتیبانی بازی وجود ندارد.",
            reply_markup=admin_menu_keyboard(),
        )
        return

    if callback.message:
        await callback.message.answer(f"🎫 <b>{len(tickets)} تیکت باز در انتظار پاسخ:</b>")
        for ticket in tickets:
            detail = await services.tickets.get_ticket_for_actor(
                actor_id=db_user.id,
                ticket_id=ticket.id,
            )
            owner = await services.users.get_user(ticket.user_id)
            owner_str = (
                f"{escape_html(UserService.display_name(owner))} ({UserService.gender_label(owner.gender)})"
                if owner
                else str(ticket.user_id)
            )
            last_msg = detail.messages[-1].body if detail.messages else ""
            text = (
                f"🎫 <b>تیکت #{ticket.id}</b> — <b>{escape_html(ticket.subject)}</b>\n"
                f"• کاربر: {owner_str} (<code>{ticket.user_id}</code>)\n"
                f"• آخرین پیام:\n<i>{escape_html(last_msg[:400])}</i>"
            )
            await callback.message.answer(
                text,
                reply_markup=ticket_detail_keyboard(ticket, is_admin=True),
            )


@router.callback_query(AdminCB.filter(F.action == "ticket_reply"))
async def cb_admin_ticket_reply_start(
    callback: CallbackQuery,
    callback_data: AdminCB,
    state: FSMContext,
    services: ServiceContainer,
    db_user: User,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_cb(callback, services, is_admin):
        return
    try:
        detail = await services.tickets.get_ticket_for_actor(
            actor_id=db_user.id,
            ticket_id=callback_data.target_id,
        )
    except BotError as exc:
        await callback.answer(exc.user_message[:200], show_alert=True)
        return
    if detail.ticket.status != TicketStatus.OPEN.value:
        await callback.answer("🔒 این تیکت قبلاً بسته شده است.", show_alert=True)
        return

    await state.clear()
    await state.update_data(admin_reply_ticket_id=detail.ticket.id)
    await state.set_state(AdminStates.waiting_ticket_reply)
    await callback.answer()
    if callback.message:
        await callback.message.answer(
            f"💬 پاسخ خود را برای تیکت <code>#{detail.ticket.id}</code> ارسال کنید:",
            reply_markup=cancel_flow_keyboard(),
        )


@router.message(AdminStates.waiting_ticket_reply)
async def msg_admin_ticket_reply(
    message: Message,
    state: FSMContext,
    bot: Bot,
    services: ServiceContainer,
    db_user: User,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_msg(message, services, is_admin):
        return
    data = await state.get_data()
    ticket_id = int(data.get("admin_reply_ticket_id", 0))
    try:
        res = await services.tickets.reply_ticket(
            actor_id=db_user.id,
            ticket_id=ticket_id,
            body=message.text or "",
        )
    except BotError as exc:
        await message.answer(exc.user_message, reply_markup=cancel_flow_keyboard())
        return

    await state.clear()
    await message.answer(
        f"✅ پاسخ شما در تیکت #{res.ticket.id} ثبت و برای کاربر ارسال شد.",
        reply_markup=admin_menu_keyboard(),
    )
    try:
        await bot.send_message(
            chat_id=res.ticket.user_id,
            text=(
                f"💬 <b>پاسخ پشتیبانی به تیکت #{res.ticket.id}</b>\n"
                f"• موضوع: <b>{escape_html(res.ticket.subject)}</b>\n\n"
                f"{escape_html(res.message.body)}"
            ),
            reply_markup=ticket_detail_keyboard(res.ticket, is_admin=False),
        )
    except Exception as exc:
        logger.debug("Could not deliver admin ticket reply #%s to user: %s", res.ticket.id, type(exc).__name__)


@router.callback_query(AdminCB.filter(F.action == "ticket_close"))
async def cb_admin_ticket_close(
    callback: CallbackQuery,
    callback_data: AdminCB,
    bot: Bot,
    services: ServiceContainer,
    db_user: User,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_cb(callback, services, is_admin):
        return
    try:
        ticket = await services.tickets.close_ticket(
            actor_id=db_user.id,
            ticket_id=callback_data.target_id,
        )
    except BotError as exc:
        await callback.answer(exc.user_message[:200], show_alert=True)
        return
    await callback.answer("🔒 تیکت بسته شد.")
    await _safe_edit_or_send(
        callback,
        f"🔒 تیکت #{ticket.id} ({escape_html(ticket.subject)}) بسته شد.",
        reply_markup=admin_menu_keyboard(),
    )
    try:
        await bot.send_message(
            chat_id=ticket.user_id,
            text=f"🔒 تیکت پشتیبانی #{ticket.id} ({escape_html(ticket.subject)}) توسط پشتیبانی بسته شد.",
        )
    except Exception as exc:
        logger.debug("Could not notify user of closed ticket #%s: %s", ticket.id, type(exc).__name__)


# -------------------- Admin Free Trial Pool Management --------------------


@router.callback_query(AdminCB.filter(F.action == "trial_menu"))
async def cb_admin_trial_menu(
    callback: CallbackQuery,
    state: FSMContext,
    services: ServiceContainer,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_cb(callback, services, is_admin):
        return
    await state.clear()
    avail = await services.trials.get_available_count()
    await callback.answer()
    await _safe_edit_or_send(
        callback,
        "🎁 <b>مدیریت انبار اکانت تست رایگان VPN</b>\n\n"
        f"• موجودی آماده تحویل (رمزنگاری‌شده): <b>{avail} عدد</b>\n\n"
        "هر کاربر فقط یک‌بار می‌تواند از این استخر کانفیگ تست رایگان دریافت کند.",
        reply_markup=admin_trial_menu_keyboard(),
    )


@router.callback_query(AdminCB.filter(F.action == "trial_add"))
async def cb_admin_trial_add(
    callback: CallbackQuery,
    state: FSMContext,
    services: ServiceContainer,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_cb(callback, services, is_admin):
        return
    await state.clear()
    await state.set_state(AdminStates.waiting_add_trial_payloads)
    await callback.answer()
    if callback.message:
        await callback.message.answer(
            "🎁 <b>افزودن کانفیگ‌های تست رایگان</b>\n\n"
            "هر کانفیگ تست را در یک خط جدا ارسال کنید (یا برای موارد چندخطی با <code>---</code> جدا کنید).\n"
            "تمام کانفیگ‌ها پیش از ذخیره با Fernet رمزنگاری می‌شوند:",
            reply_markup=cancel_flow_keyboard(),
        )


@router.message(AdminStates.waiting_add_trial_payloads)
async def msg_admin_trial_payloads(
    message: Message,
    state: FSMContext,
    services: ServiceContainer,
    db_user: User,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_msg(message, services, is_admin):
        return
    raw = (message.text or "").strip()
    if "---" in raw:
        payloads = [b.strip() for b in raw.split("---") if b.strip()]
    else:
        payloads = [line.strip() for line in raw.splitlines() if line.strip()]
    try:
        res = await services.trials.add_trial_accounts(
            admin_id=db_user.id,
            raw_payloads=payloads,
        )
    except BotError as exc:
        await message.answer(exc.user_message, reply_markup=cancel_flow_keyboard())
        return

    await state.clear()
    await message.answer(
        f"✅ انبار تست رایگان بروزرسانی شد!\n"
        f"• اضافه‌شده (رمزنگاری‌شده): <b>{res.added_count}</b>\n"
        f"• تکراری ردشده: <b>{res.skipped_duplicates}</b>\n"
        f"• کل موجودی آماده: <b>{res.total_available}</b>",
        reply_markup=admin_trial_menu_keyboard(),
    )


@router.callback_query(AdminCB.filter(F.action == "trial_clear"))
async def cb_admin_trial_clear(
    callback: CallbackQuery,
    services: ServiceContainer,
    db_user: User,
    is_admin: bool,
) -> None:
    if not await _ensure_admin_cb(callback, services, is_admin):
        return
    try:
        disabled = await services.trials.disable_available_trials(admin_id=db_user.id)
    except BotError as exc:
        await callback.answer(exc.user_message[:200], show_alert=True)
        return
    await callback.answer(f"🗑️ {disabled} کانفیگ تست غیرفعال شد.", show_alert=True)
    await _safe_edit_or_send(
        callback,
        "🎁 <b>مدیریت انبار اکانت تست رایگان VPN</b>\n\n"
        "• موجودی آماده تحویل: <b>0 عدد</b>",
        reply_markup=admin_trial_menu_keyboard(),
    )
