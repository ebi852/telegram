"""Multi-item Shopping Cart handlers with gender/nickname coupon gate and atomic checkout."""

from __future__ import annotations

import logging

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.core.exceptions import BotError, ProfileIncompleteError
from bot.core.validators import escape_html, format_remaining_timer, format_toman, validate_email
from bot.db.models import OrderStatus, ProductCategory, User
from bot.services.cart_service import CartPreview
from bot.services.container import ServiceContainer
from bot.services.user_service import UserService
from bot.telegram.callbacks import CartCB
from bot.telegram.keyboards import (
    admin_order_action_keyboard,
    back_home_keyboard,
    buyer_email_prompt_keyboard,
    cancel_flow_keyboard,
    cart_keyboard,
    gender_select_keyboard,
)
from bot.telegram.states import CartStates, ProfileStates

logger = logging.getLogger(__name__)
router = Router(name="cart")


def _format_cart_text(preview: CartPreview) -> str:
    if not preview.lines:
        return (
            "🛒 <b>سبد خرید شما خالی است.</b>\n\n"
            "از بخش <b>خرید VPN</b> یا <b>اکانت‌های پرمیوم</b>، محصولات دلخواهتان را به سبد خرید اضافه کنید!"
        )

    lines = ["🛒 <b>سبد خرید شما</b>\n"]
    for idx, line in enumerate(preview.lines, start=1):
        icon = "🛡️" if line.product.category == ProductCategory.VPN.value else "✨"
        unit_p = line.unit_price or int(line.product.price_toman)
        price_str = (
            f"🔥 <s>{format_toman(line.base_price)}</s> {format_toman(unit_p)}"
            if line.is_on_sale
            else format_toman(unit_p)
        )
        lines.append(
            f"{idx}. {icon} <b>{escape_html(line.product.title)}</b>\n"
            f"   تعداد: <b>{line.cart_item.quantity}</b> × {price_str} "
            f"= <b>{format_toman(line.line_subtotal)}</b>"
        )

    lines.append(f"\n📦 مجموع تعداد اقلام: <b>{preview.total_quantity} عدد</b>")
    lines.append(f"💰 جمع کل سبد: <b>{format_toman(preview.unit_total)}</b>")
    if preview.coupon_code and preview.discount_amount > 0:
        c_timer = format_remaining_timer(preview.coupon_expires_at)
        t_part = f" (⏳ {c_timer})" if c_timer else ""
        lines.append(
            f"🎟️ کد تخفیف <code>{escape_html(preview.coupon_code)}</code>: "
            f"<b>-{format_toman(preview.discount_amount)}</b>{t_part}"
        )
        lines.append(f"💳 مبلغ نهایی قابل پرداخت: <b>{format_toman(preview.final_price)}</b>")

    lines.append(f"👛 موجودی فعلی کیف پول شما: <b>{format_toman(preview.current_balance)}</b>")
    if preview.has_sufficient_balance:
        rem = preview.current_balance - preview.final_price
        lines.append(f"✅ موجودی کافی است (مانده پس از پرداخت: <b>{format_toman(rem)}</b>)")
    else:
        lines.append(f"⚠️ موجودی کافی نیست! کمبود: <b>{format_toman(preview.shortfall)}</b>")

    return "\n".join(lines)


async def _edit_or_send(callback: CallbackQuery, text: str, reply_markup=None) -> None:
    if callback.message:
        try:
            await callback.message.edit_text(text, reply_markup=reply_markup)
            return
        except Exception:
            await callback.message.answer(text, reply_markup=reply_markup)


@router.callback_query(CartCB.filter(F.action == "view"))
async def cb_view_cart(
    callback: CallbackQuery,
    state: FSMContext,
    services: ServiceContainer,
    db_user: User,
) -> None:
    data = await state.get_data()
    coupon = data.get("cart_coupon")
    try:
        preview = await services.cart.get_cart_preview(user_id=db_user.id, coupon_code=coupon)
    except BotError:
        await state.update_data(cart_coupon=None)
        preview = await services.cart.get_cart_preview(user_id=db_user.id, coupon_code=None)

    await callback.answer()
    await _edit_or_send(
        callback,
        _format_cart_text(preview),
        reply_markup=cart_keyboard(preview, min_deposit_amount=services.settings.min_deposit_amount),
    )


@router.callback_query(CartCB.filter(F.action == "add"))
async def cb_add_to_cart(
    callback: CallbackQuery,
    callback_data: CartCB,
    state: FSMContext,
    services: ServiceContainer,
    db_user: User,
) -> None:
    data = await state.get_data()
    note = (
        data.get("checkout_note")
        if data.get("checkout_product_id") == callback_data.product_id
        else None
    )
    try:
        item = await services.cart.add_item(
            user_id=db_user.id,
            product_id=callback_data.product_id,
            quantity=1,
            customer_note=note,
        )
    except BotError as exc:
        await callback.answer(exc.user_message[:200], show_alert=True)
        return
    await callback.answer(f"✅ به سبد خرید اضافه شد! (تعداد فعلی این محصول: {item.quantity})", show_alert=False)


@router.callback_query(CartCB.filter(F.action.in_({"inc", "dec"})))
async def cb_cart_adjust_qty(
    callback: CallbackQuery,
    callback_data: CartCB,
    state: FSMContext,
    services: ServiceContainer,
    db_user: User,
) -> None:
    delta = 1 if callback_data.action == "inc" else -1
    try:
        await services.cart.update_quantity(
            user_id=db_user.id,
            product_id=callback_data.product_id,
            delta=delta,
        )
    except BotError as exc:
        await callback.answer(exc.user_message[:200], show_alert=True)
        return

    data = await state.get_data()
    coupon = data.get("cart_coupon")
    try:
        preview = await services.cart.get_cart_preview(user_id=db_user.id, coupon_code=coupon)
    except BotError:
        await state.update_data(cart_coupon=None)
        preview = await services.cart.get_cart_preview(user_id=db_user.id, coupon_code=None)

    await callback.answer()
    await _edit_or_send(
        callback,
        _format_cart_text(preview),
        reply_markup=cart_keyboard(preview, min_deposit_amount=services.settings.min_deposit_amount),
    )


@router.callback_query(CartCB.filter(F.action == "clear"))
async def cb_clear_cart(
    callback: CallbackQuery,
    state: FSMContext,
    services: ServiceContainer,
    db_user: User,
) -> None:
    await services.cart.clear_cart(user_id=db_user.id)
    await state.update_data(cart_coupon=None)
    preview = await services.cart.get_cart_preview(user_id=db_user.id)
    await callback.answer("🗑️ سبد خرید خالی شد.")
    await _edit_or_send(
        callback,
        _format_cart_text(preview),
        reply_markup=cart_keyboard(preview, min_deposit_amount=services.settings.min_deposit_amount),
    )


@router.callback_query(CartCB.filter(F.action == "apply_coupon"))
async def cb_cart_apply_coupon(
    callback: CallbackQuery,
    state: FSMContext,
    services: ServiceContainer,
    db_user: User,
) -> None:
    fresh = await services.users.get_user(db_user.id) or db_user
    if not UserService.is_profile_complete(fresh):
        await state.update_data(profile_return_to="cart_coupon")
        await callback.answer()
        if not fresh.gender:
            await state.set_state(None)
            if callback.message:
                await callback.message.answer(
                    "🎟️ <b>تکمیل سریع پروفایل برای اعمال کد تخفیف سبد خرید</b>\n\n"
                    "ابتدا مشخص کنید <b>پسر</b> هستید یا <b>دختر</b> و یک <b>نیک‌نیم</b> برای خودتان انتخاب کنید 👇",
                    reply_markup=gender_select_keyboard(),
                )
            return
        await state.set_state(ProfileStates.waiting_nickname)
        if callback.message:
            await callback.message.answer(
                "✏️ برای اعمال کد تخفیف، یک <b>نیک‌نیم (لقب دلخواه)</b> برای خودتان وارد کنید (۲ تا ۳۲ کاراکتر):",
                reply_markup=cancel_flow_keyboard(),
            )
        return

    await state.set_state(CartStates.waiting_coupon)
    await callback.answer()
    if callback.message:
        await callback.message.answer(
            "🎟️ کد تخفیف خود را برای اعمال روی سبد خرید ارسال کنید:",
            reply_markup=cancel_flow_keyboard(),
        )


@router.callback_query(CartCB.filter(F.action == "remove_coupon"))
async def cb_cart_remove_coupon(
    callback: CallbackQuery,
    state: FSMContext,
    services: ServiceContainer,
    db_user: User,
) -> None:
    await state.update_data(cart_coupon=None)
    preview = await services.cart.get_cart_preview(user_id=db_user.id, coupon_code=None)
    await callback.answer("کد تخفیف حذف شد.")
    await _edit_or_send(
        callback,
        _format_cart_text(preview),
        reply_markup=cart_keyboard(preview, min_deposit_amount=services.settings.min_deposit_amount),
    )


@router.message(CartStates.waiting_coupon)
async def msg_cart_coupon(
    message: Message,
    state: FSMContext,
    services: ServiceContainer,
    db_user: User,
) -> None:
    try:
        services.sensitive_rate_limiter.check_and_record(db_user.id, bucket="coupon")
        preview = await services.cart.get_cart_preview(
            user_id=db_user.id,
            coupon_code=(message.text or "").strip(),
        )
    except ProfileIncompleteError:
        await state.update_data(profile_return_to="cart_coupon")
        await state.set_state(None)
        await message.answer(
            "👤 برای استفاده از کد تخفیف ابتدا جنسیت (پسر یا دختر) و نیک‌نیم خود را ثبت کنید:",
            reply_markup=gender_select_keyboard(),
        )
        return
    except BotError as exc:
        await message.answer(exc.user_message, reply_markup=cancel_flow_keyboard())
        return

    await state.set_state(None)
    await state.update_data(cart_coupon=preview.coupon_code)
    await message.answer(
        "✅ کد تخفیف روی سبد خرید اعمال شد!\n\n" + _format_cart_text(preview),
        reply_markup=cart_keyboard(preview, min_deposit_amount=services.settings.min_deposit_amount),
    )


async def _finalize_cart_checkout(
    *,
    reply_target: Message | None,
    bot: Bot,
    state: FSMContext,
    services: ServiceContainer,
    db_user: User,
    coupon: str | None,
    buyer_email: str | None,
    expected_price: int | None,
) -> None:
    services.sensitive_rate_limiter.check_and_record(db_user.id, bucket="purchase")
    res = await services.cart.checkout_cart(
        user_id=db_user.id,
        coupon_code=coupon,
        buyer_email=buyer_email,
        expected_final_price=expected_price,
    )
    await state.clear()

    saved_email = res.items[0].order.buyer_email if res.items else buyer_email
    email_line = f"• ایمیل ثبت‌شده: <code>{escape_html(saved_email)}</code>\n" if saved_email else ""

    summary_lines = [
        f"🎉 <b>تسویه سبد خرید ({escape_html(res.cart_batch_id)}) با موفقیت انجام شد!</b>\n",
        f"• تعداد اقلام خریداری‌شده: <b>{len(res.items)} عدد</b>",
        f"{email_line.rstrip()}" if email_line else "",
        f"• مبلغ کل پرداختی: <b>{format_toman(res.total_paid)}</b>",
        f"• مانده کیف پول شما: <b>{format_toman(res.balance_after)}</b>",
    ]
    summary_lines = [line for line in summary_lines if line]
    if res.discount_amount > 0:
        summary_lines.append(f"• تخفیف اعمال‌شده: <b>{format_toman(res.discount_amount)}</b>")

    manual_orders = []
    auto_items = []
    for item in res.items:
        if item.order.status == OrderStatus.COMPLETED.value and item.delivered_plaintext:
            auto_items.append(item)
        else:
            manual_orders.append(item.order)

    if manual_orders:
        summary_lines.append(
            f"\n⏳ <b>{len(manual_orders)} مورد</b> در صف تحویل دستی ادمین ثبت شد و به‌زودی ارسال می‌شود."
        )

    if reply_target:
        await reply_target.answer("\n".join(summary_lines), reply_markup=back_home_keyboard())
        for auto in auto_items:
            await reply_target.answer(
                f"🔐 <b>تحویل آنی سفارش #{auto.order.id} — {escape_html(auto.order.product_title_snapshot)}</b>\n"
                f"<pre><code>{escape_html(auto.delivered_plaintext)}</code></pre>"
            )

    if manual_orders:
        fresh_buyer = await services.users.get_user(db_user.id) or db_user
        username_str = f"@{escape_html(fresh_buyer.username)}" if fresh_buyer.username else "ندارد"
        buyer_link = f'<a href="tg://user?id={fresh_buyer.id}">{escape_html(UserService.display_name(fresh_buyer))}</a>'
        for order in manual_orders:
            note_str = escape_html(order.customer_note) if order.customer_note else "ندارد"
            admin_text = (
                f"📦 <b>سفارش جدید از سبد خرید #{order.id}</b> ({escape_html(res.cart_batch_id)})\n\n"
                f"• دسته‌بندی: <code>{escape_html(order.product_category)}</code>\n"
                f"• محصول: <b>{escape_html(order.product_title_snapshot)}</b>\n"
                f"• مبلغ: <b>{format_toman(int(order.final_price_toman))}</b>\n"
                f"• کاربر: {buyer_link} ({UserService.gender_label(fresh_buyer.gender)} | {username_str} | <code>{fresh_buyer.id}</code>)\n"
                f"{email_line}"
                f"• یادداشت مشتری: {note_str}"
            )
            kb = admin_order_action_keyboard(order)
            for admin_id in services.settings.all_admin_ids():
                try:
                    await bot.send_message(chat_id=admin_id, text=admin_text, reply_markup=kb)
                except Exception as exc:
                    logger.warning("Failed to notify admin %s about cart order #%s: %s", admin_id, order.id, type(exc).__name__)

    if res.referral_payout:
        ref_id, bonus = res.referral_payout
        try:
            await bot.send_message(
                chat_id=ref_id,
                text=(
                    "🤝 <b>پورسانت زیرمجموعه‌گیری جدید دریافت کردید!</b>\n\n"
                    f"• مبلغ واریزی به کیف پول شما: <b>{format_toman(bonus)}</b>"
                ),
            )
        except Exception as exc:
            logger.debug("Could not notify referrer %s: %s", ref_id, type(exc).__name__)


@router.callback_query(CartCB.filter(F.action == "checkout"))
async def cb_cart_checkout(
    callback: CallbackQuery,
    callback_data: CartCB,
    state: FSMContext,
    bot: Bot,
    services: ServiceContainer,
    db_user: User,
) -> None:
    data = await state.get_data()
    coupon = data.get("cart_coupon")
    expected_price = callback_data.expected_price if callback_data.expected_price > 0 else None

    if services.settings.require_buyer_email_on_purchase:
        fresh = await services.users.get_user(db_user.id) or db_user
        await state.update_data(cart_expected_price=expected_price or 0)
        await state.set_state(CartStates.waiting_buyer_email)
        await callback.answer()
        if callback.message:
            kb = buyer_email_prompt_keyboard(
                saved_email=fresh.email,
                confirm_callback_data=CartCB(
                    action="confirm_email",
                    expected_price=expected_price or 0,
                ).pack(),
            )
            prompt = (
                "📧 <b>وارد کردن ایمیل برای تسویه سبد خرید</b>\n\n"
                "لطفاً <b>ایمیل معتبر</b> خود را ارسال کنید (مثلاً: <code>example@gmail.com</code>):"
            )
            if fresh.email:
                prompt += f"\n\nیا روی دکمه زیر بزنید تا با ایمیل قبلی شما (<code>{escape_html(fresh.email)}</code>) تسویه انجام شود:"
            await callback.message.answer(prompt, reply_markup=kb)
        return

    try:
        await _finalize_cart_checkout(
            reply_target=callback.message,
            bot=bot,
            state=state,
            services=services,
            db_user=db_user,
            coupon=coupon,
            buyer_email=None,
            expected_price=expected_price,
        )
    except BotError as exc:
        await callback.answer(exc.user_message[:200], show_alert=True)
        return
    await callback.answer("✅ تسویه سبد خرید با موفقیت انجام شد!")


@router.callback_query(CartCB.filter(F.action == "confirm_email"))
async def cb_cart_confirm_saved_email(
    callback: CallbackQuery,
    callback_data: CartCB,
    state: FSMContext,
    bot: Bot,
    services: ServiceContainer,
    db_user: User,
) -> None:
    fresh = await services.users.get_user(db_user.id) or db_user
    if not fresh.email:
        await callback.answer("❌ ایمیل قبلی ثبت نشده است؛ لطفاً ایمیل خود را بنویسید.", show_alert=True)
        return
    data = await state.get_data()
    expected_price = callback_data.expected_price if callback_data.expected_price > 0 else None
    try:
        await _finalize_cart_checkout(
            reply_target=callback.message,
            bot=bot,
            state=state,
            services=services,
            db_user=db_user,
            coupon=data.get("cart_coupon"),
            buyer_email=fresh.email,
            expected_price=expected_price,
        )
    except BotError as exc:
        await callback.answer(exc.user_message[:200], show_alert=True)
        return
    await callback.answer("✅ تسویه سبد خرید با موفقیت انجام شد!")


@router.message(CartStates.waiting_buyer_email)
async def msg_cart_buyer_email(
    message: Message,
    state: FSMContext,
    bot: Bot,
    services: ServiceContainer,
    db_user: User,
) -> None:
    try:
        clean_email = validate_email(message.text or "")
        data = await state.get_data()
        expected_raw = int(data.get("cart_expected_price", 0))
        await _finalize_cart_checkout(
            reply_target=message,
            bot=bot,
            state=state,
            services=services,
            db_user=db_user,
            coupon=data.get("cart_coupon"),
            buyer_email=clean_email,
            expected_price=expected_raw if expected_raw > 0 else None,
        )
    except BotError as exc:
        await message.answer(exc.user_message, reply_markup=cancel_flow_keyboard())
        return
