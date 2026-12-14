"""Strictly RBAC-protected Admin Panel for deposits, orders, encrypted stock, channels, and users."""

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
    parse_non_negative_int,
    parse_positive_int,
    parse_signed_int,
    validate_text,
)
from bot.db.models import DeliveryMode, DepositStatus, OrderStatus, ProductCategory, User
from bot.services.container import ServiceContainer
from bot.services.shop_service import ProductWithStock
from bot.telegram.callbacks import AdminCB
from bot.telegram.keyboards import (
    admin_category_products_keyboard,
    admin_channels_keyboard,
    admin_delivery_mode_keyboard,
    admin_deposit_review_keyboard,
    admin_menu_keyboard,
    admin_order_action_keyboard,
    admin_product_manage_keyboard,
    admin_stock_products_keyboard,
    cancel_flow_keyboard,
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
    status_label = "🟢 فعال (قابل خرید)" if p.is_active else "🔴 غیرفعال (مخفی)"
    mode_labels = {
        DeliveryMode.AUTO_STOCK.value: "⚡ خودکار از انبار",
        DeliveryMode.MANUAL.value: "👨‍💻 تحویل دستی ادمین",
        DeliveryMode.AUTO_OR_MANUAL.value: "🔄 ترکیبی (خودکار سپس دستی)",
    }
    days_str = f"{p.duration_days} روز" if p.duration_days else "نامحدود / بدون محدودیت"
    lines = [
        f"{icon} <b>مدیریت محصول #{p.id}</b> ({escape_html(p.category)})\n",
        f"• وضعیت: {status_label}",
        f"• عنوان: <b>{escape_html(p.title)}</b>",
        f"• قیمت: <b>{format_toman(int(p.price_toman))}</b>",
        f"• روش تحویل: {mode_labels.get(p.delivery_mode, escape_html(p.delivery_mode))}",
        f"• مدت اعتبار: {days_str}",
    ]
    if p.category == ProductCategory.VPN.value:
        gb_str = f"{p.traffic_gb} گیگابایت" if p.traffic_gb else "نامحدود"
        lines.append(f"• حجم ترافیک: {gb_str}")
    lines.append(f"• موجودی آماده انبار (رمزنگاری‌شده): <b>{item.available_stock} عدد</b>")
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
            text = (
                f"📦 <b>سفارش #{order.id}</b> [{escape_html(order.product_category)}]\n"
                f"• محصول: <b>{escape_html(order.product_title_snapshot)}</b>\n"
                f"• مبلغ: {format_toman(int(order.final_price_toman))}\n"
                f"• کاربر: <code>{order.user_id}</code>\n"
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
            f"(کانفیگ VPN یا جزئیات فعالسازی/اکانت Gemini):",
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


@router.callback_query(AdminCB.filter(F.action.in_({"manage_vpn", "manage_gemini"})))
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
    category = ProductCategory.VPN if callback_data.action == "manage_vpn" else ProductCategory.GEMINI
    items = await services.shop.list_products(category=category, active_only=False)
    await callback.answer()
    header = (
        "🛡️ <b>مدیریت و بروزرسانی سرویس‌های VPN</b>\n\n"
        "برای ویرایش قیمت، حجم، مدت، عنوان، روش تحویل یا افزودن/تعویض کانفیگ‌های انبار روی هر سرویس بزنید، یا سرویس جدید بسازید:"
        if category == ProductCategory.VPN
        else (
            "✨ <b>مدیریت و افزودن آیتم‌های Gemini</b>\n\n"
            "برای اضافه کردن آیتم جدید Gemini یا ویرایش و شارژ انبار آیتم‌های فعلی از گزینه‌های زیر استفاده کنید:"
        )
    )
    await _safe_edit_or_send(
        callback,
        header,
        reply_markup=admin_category_products_keyboard(items, category=category),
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
    try:
        category = ProductCategory(callback_data.extra)
    except ValueError:
        await callback.answer("❌ دسته‌بندی نامعتبر است.", show_alert=True)
        return

    await state.clear()
    await state.update_data(wizard_category=category.value)
    await state.set_state(AdminStates.wizard_title)
    await callback.answer()
    label = "سرویس VPN" if category == ProductCategory.VPN else "آیتم Gemini"
    example = (
        "مثلاً: VPN یک‌ماهه — ۵۰ گیگابایت آلمان"
        if category == ProductCategory.VPN
        else "مثلاً: اشتراک Gemini Advanced یک‌ماهه اختصاصی"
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

    # GEMINI product: finalize immediately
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
        "✅ آیتم جدید Gemini با موفقیت اضافه شد!\n"
        "می‌توانید همین الان موجودی انبارش را هم با دکمه زیر اضافه کنید:\n\n"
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
        "➕ محصولی را که می‌خواهید موجودی (کانفیگ VPN یا اکانت Gemini) به آن اضافه کنید انتخاب نمایید:",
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
            "• اگر آیتم‌ها چندخطی هستند (مثل مشخصات اکانت Gemini)، آن‌ها را با یک خط <code>---</code> از هم جدا کنید.\n\n"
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
            "• <b>CATEGORY</b>: <code>VPN</code> یا <code>GEMINI</code>\n"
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
        category = ProductCategory(parts[0].upper())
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
    text = (
        "📢 <b>مدیریت کانال‌های جوین اجباری</b>\n\n"
        "⚠️ توجه: ربات حتماً باید در کانال‌های زیر <b>ادمین</b> باشد تا بتواند عضویت کاربران را بررسی کند.\n"
        "برای فعال/غیرفعال کردن هر کانال روی نام آن کلیک کنید:"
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
    if callback.message:
        await callback.message.answer(
            "📢 مشخصات کانال جوین اجباری را به فرمت زیر ارسال کنید:\n"
            "<code>@ChannelUsername یا -100... | نام نمایشی کانال | https://t.me/...</code>\n\n"
            "مثال:\n"
            "<code>@MyVpnChannel | کانال رسمی فروشگاه | https://t.me/MyVpnChannel</code>",
            reply_markup=cancel_flow_keyboard(),
        )


@router.message(AdminStates.waiting_add_channel_data)
async def msg_add_channel_data(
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
        await message.answer(
            "❌ لطفاً دقیقاً ۳ بخش جداشده با | ارسال کنید.",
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
