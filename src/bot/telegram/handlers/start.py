"""Start, main navigation, cancel, orders history, personal coupons, and support handlers."""

from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.core.exceptions import BotError
from bot.core.validators import escape_html, format_toman
from bot.db.models import OrderStatus, User
from bot.services.container import ServiceContainer
from bot.telegram.callbacks import NavCB, OrderCB
from bot.telegram.keyboards import back_home_keyboard, main_menu_keyboard, user_orders_keyboard

router = Router(name="start")


def _home_text(user: User) -> str:
    return (
        f"👋 سلام <b>{escape_html(user.full_name)}</b> خوش آمدید!\n\n"
        f"🛡️ فروشگاه خودکار <b>VPN</b> و <b>اشتراک Gemini</b>\n"
        f"💳 موجودی فعلی کیف پول شما: <b>{format_toman(int(user.balance))}</b>\n\n"
        f"از منوی زیر بخش مورد نظر خود را انتخاب کنید:"
    )


async def _edit_or_send(
    callback: CallbackQuery,
    text: str,
    reply_markup=None,
) -> None:
    if callback.message:
        try:
            await callback.message.edit_text(text, reply_markup=reply_markup)
            return
        except Exception:
            await callback.message.answer(text, reply_markup=reply_markup)


@router.message(CommandStart())
async def cmd_start(
    message: Message,
    state: FSMContext,
    services: ServiceContainer,
    db_user: User,
    is_admin: bool,
) -> None:
    await state.clear()
    fresh_user = await services.users.get_user(db_user.id) or db_user
    await message.answer(
        _home_text(fresh_user),
        reply_markup=main_menu_keyboard(is_admin=is_admin),
    )


@router.message(Command("cancel"))
async def cmd_cancel(
    message: Message,
    state: FSMContext,
    services: ServiceContainer,
    db_user: User,
    is_admin: bool,
) -> None:
    await state.clear()
    fresh_user = await services.users.get_user(db_user.id) or db_user
    await message.answer(
        "❌ عملیات لغو شد.\n\n" + _home_text(fresh_user),
        reply_markup=main_menu_keyboard(is_admin=is_admin),
    )


@router.callback_query(NavCB.filter(F.action.in_({"home", "cancel", "recheck_join"})))
async def cb_home(
    callback: CallbackQuery,
    callback_data: NavCB,
    state: FSMContext,
    services: ServiceContainer,
    db_user: User,
    is_admin: bool,
) -> None:
    await state.clear()
    fresh_user = await services.users.get_user(db_user.id) or db_user
    prefix = ""
    if callback_data.action == "recheck_join":
        prefix = "✅ عضویت شما با موفقیت تایید شد!\n\n"
    elif callback_data.action == "cancel":
        prefix = "❌ عملیات لغو شد.\n\n"
    await callback.answer()
    await _edit_or_send(
        callback,
        prefix + _home_text(fresh_user),
        reply_markup=main_menu_keyboard(is_admin=is_admin),
    )


@router.callback_query(NavCB.filter(F.action == "orders"))
async def cb_my_orders(
    callback: CallbackQuery,
    state: FSMContext,
    services: ServiceContainer,
    db_user: User,
) -> None:
    await state.clear()
    orders = await services.shop.list_user_orders(user_id=db_user.id, limit=15)
    await callback.answer()
    if not orders:
        await _edit_or_send(
            callback,
            "📦 شما هنوز هیچ سفارشی ثبت نکرده‌اید.",
            reply_markup=back_home_keyboard(),
        )
        return
    await _edit_or_send(
        callback,
        "📦 <b>لیست سفارش‌های اخیر شما</b>\nبرای مشاهده جزئیات یا دریافت کانفیگ/اکانت، روی سفارش کلیک کنید:",
        reply_markup=user_orders_keyboard(orders),
    )


@router.callback_query(OrderCB.filter(F.action == "view"))
async def cb_view_order(
    callback: CallbackQuery,
    callback_data: OrderCB,
    services: ServiceContainer,
    db_user: User,
) -> None:
    try:
        detail = await services.shop.get_order_for_actor(
            actor_id=db_user.id,
            order_id=callback_data.order_id,
        )
    except BotError as exc:
        await callback.answer(exc.user_message[:200], show_alert=True)
        return

    order = detail.order
    status_map = {
        OrderStatus.COMPLETED.value: "✅ تکمیل و تحویل‌شده",
        OrderStatus.PENDING_FULFILLMENT.value: "⏳ در انتظار تحویل توسط ادمین",
        OrderStatus.REFUNDED.value: "↩️ لغو و بازگشت وجه به کیف پول",
    }
    lines = [
        f"📦 <b>جزئیات سفارش #{order.id}</b>",
        f"• محصول: <b>{escape_html(order.product_title_snapshot)}</b>",
        f"• دسته‌بندی: <code>{escape_html(order.product_category)}</code>",
        f"• مبلغ پرداختی: <b>{format_toman(int(order.final_price_toman))}</b>",
        f"• وضعیت: {status_map.get(order.status, escape_html(order.status))}",
    ]
    if order.discount_amount > 0:
        lines.append(f"• تخفیف اعمال‌شده: {format_toman(int(order.discount_amount))}")
    if order.customer_note:
        lines.append(f"• یادداشت شما: {escape_html(order.customer_note)}")
    if order.refund_reason:
        lines.append(f"• دلیل بازگشت وجه: {escape_html(order.refund_reason)}")
    if detail.delivered_plaintext:
        lines.append("\n🔐 <b>اطلاعات تحویل سفارش:</b>")
        lines.append(f"<pre><code>{escape_html(detail.delivered_plaintext)}</code></pre>")

    await callback.answer()
    await _edit_or_send(callback, "\n".join(lines), reply_markup=back_home_keyboard())


@router.callback_query(NavCB.filter(F.action == "coupons"))
async def cb_my_coupons(
    callback: CallbackQuery,
    state: FSMContext,
    services: ServiceContainer,
    db_user: User,
) -> None:
    await state.clear()
    coupons = await services.coupons.list_user_active_coupons(db_user.id)
    await callback.answer()
    if not coupons:
        await _edit_or_send(
            callback,
            "🎟️ در حال حاضر کد تخفیف اختصاصی فعالی ندارید.\n"
            "می‌توانید از بخش <b>مینی‌گیم</b> شانس خود را برای دریافت کد تخفیف امتحان کنید!",
            reply_markup=back_home_keyboard(),
        )
        return

    lines = ["🎟️ <b>کدهای تخفیف اختصاصی فعال شما:</b>\n"]
    for c in coupons:
        cap = f" (سقف {format_toman(int(c.max_discount_toman))})" if c.max_discount_toman else ""
        lines.append(f"• <code>{escape_html(c.code)}</code> — <b>{c.discount_percent}% تخفیف</b>{cap}")
    lines.append("\nهنگام خرید محصول، دکمه «ثبت کد تخفیف» را بزنید و کد را وارد کنید.")
    await _edit_or_send(callback, "\n".join(lines), reply_markup=back_home_keyboard())


@router.callback_query(NavCB.filter(F.action == "support"))
async def cb_support(
    callback: CallbackQuery,
    state: FSMContext,
    services: ServiceContainer,
) -> None:
    await state.clear()
    await callback.answer()
    support_handle = escape_html(services.settings.support_username)
    text = (
        "📞 <b>راهنما و پشتیبانی</b>\n\n"
        "۱) ابتدا از بخش <b>کیف پول و واریز</b>، حساب خود را از طریق کارت‌به‌کارت شارژ کنید.\n"
        "۲) پس از تایید فیش توسط ادمین، موجودی کیف پول شما بلافاصله افزایش می‌یابد.\n"
        "۳) سپس پلن VPN یا اشتراک Gemini مورد نظر را خریداری کنید.\n"
        "۴) روزانه در بخش <b>مینی‌گیم</b> می‌توانید برنده اعتبار رایگان یا کد تخفیف شوید.\n\n"
        f"💬 ارتباط با پشتیبانی: {support_handle}"
    )
    await _edit_or_send(callback, text, reply_markup=back_home_keyboard())
