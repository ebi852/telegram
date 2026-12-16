"""VPN & Gemini shop browsing, balance-verified checkout, coupons, and atomic purchases."""

from __future__ import annotations

import logging

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.core.exceptions import BotError, ProfileIncompleteError
from bot.core.validators import (
    escape_html,
    format_remaining_timer,
    format_toman,
    validate_email,
    validate_text,
)
from bot.db.models import DeliveryMode, OrderStatus, ProductCategory, User
from bot.services.container import ServiceContainer
from bot.services.shop_service import CheckoutPreview
from bot.services.user_service import UserService
from bot.telegram.callbacks import NavCB, ProductCB
from bot.telegram.keyboards import (
    admin_order_action_keyboard,
    back_home_keyboard,
    buyer_email_prompt_keyboard,
    cancel_flow_keyboard,
    gender_select_keyboard,
    product_checkout_keyboard,
    product_list_keyboard,
)
from bot.telegram.states import CheckoutStates, ProfileStates

logger = logging.getLogger(__name__)
router = Router(name="shop")


def _format_checkout_text(preview: CheckoutPreview, customer_note: str | None = None) -> str:
    p = preview.product
    icon = "🛡️" if p.category == ProductCategory.VPN.value else "✨"
    delivery_label = (
        "⚡ تحویل آنی خودکار (موجود در انبار)"
        if preview.expected_delivery_mode == DeliveryMode.AUTO_STOCK
        else "👨‍💻 فعالسازی روی ایمیل / تحویل سریع توسط ادمین"
    )
    lines = [
        f"{icon} <b>{escape_html(p.title)}</b>\n",
        f"📄 {escape_html(p.description)}\n",
    ]
    if p.duration_days:
        lines.append(f"• مدت اعتبار: <b>{p.duration_days} روز</b>")
    if p.traffic_gb:
        lines.append(f"• حجم ترافیک: <b>{p.traffic_gb} گیگابایت</b>")
    lines.append(f"• نحوه تحویل: {delivery_label}")
    if preview.available_stock > 0:
        lines.append(f"• موجودی آماده انبار: <b>{preview.available_stock} عدد</b>")
    if preview.expected_delivery_mode == DeliveryMode.MANUAL and preview.manual_stock is not None:
        lines.append(f"• ظرفیت باقی‌مانده (فعالسازی ایمیلی): <b>{preview.manual_stock} عدد</b>")

    avail_timer = format_remaining_timer(preview.available_until)
    if avail_timer:
        lines.append(f"⏳ <b>مهلت باقی‌مانده موجودی این محصول:</b> {avail_timer}")

    if preview.is_on_sale:
        lines.append(
            f"\n🔥 <b>فروش ویژه تایمردار:</b> "
            f"<s>{format_toman(preview.base_price)}</s> ⬅️ <b>{format_toman(preview.unit_price)}</b>"
        )
        sale_timer = format_remaining_timer(preview.sale_ends_at)
        if sale_timer:
            lines.append(f"⏱️ <b>زمان باقی‌مانده تخفیف:</b> {sale_timer}")
    else:
        lines.append(f"\n💰 قیمت محصول: <b>{format_toman(preview.unit_price)}</b>")

    if preview.coupon_code and preview.discount_amount > 0:
        coupon_timer = format_remaining_timer(preview.coupon_expires_at)
        timer_suffix = f" (⏳ {coupon_timer})" if coupon_timer else ""
        lines.append(
            f"🎟️ کد تخفیف <code>{escape_html(preview.coupon_code)}</code>: "
            f"<b>-{format_toman(preview.discount_amount)}</b>{timer_suffix}"
        )
        lines.append(f"💳 مبلغ قابل پرداخت: <b>{format_toman(preview.final_price)}</b>")

    lines.append(f"👛 موجودی فعلی کیف پول شما: <b>{format_toman(preview.current_balance)}</b>")
    if preview.has_sufficient_balance:
        remaining = preview.current_balance - preview.final_price
        lines.append(f"✅ موجودی کافی است (مانده پس از خرید: <b>{format_toman(remaining)}</b>)")
    else:
        lines.append(
            f"⚠️ موجودی کافی نیست! کمبود موجودی: <b>{format_toman(preview.shortfall)}</b>"
        )

    if customer_note:
        lines.append(f"\n📝 یادداشت سفارش شما: <i>{escape_html(customer_note)}</i>")

    return "\n".join(lines)


@router.callback_query(NavCB.filter(F.action.in_({"vpn", "premium", "gemini"})))
async def cb_category_catalog(
    callback: CallbackQuery,
    callback_data: NavCB,
    state: FSMContext,
    services: ServiceContainer,
) -> None:
    await state.clear()
    category = ProductCategory.VPN if callback_data.action == "vpn" else ProductCategory.PREMIUM
    items = await services.shop.list_products(category=category, active_only=True)
    await callback.answer()

    if not items:
        label = "VPN" if category == ProductCategory.VPN else "اکانت‌های پرمیوم"
        text = f"📭 در حال حاضر پلن فعالی برای <b>{label}</b> ثبت نشده است."
        if callback.message:
            await callback.message.edit_text(text, reply_markup=back_home_keyboard())
        return

    header = (
        "🛡️ <b>فروشگاه پلن‌های VPN</b>\nیک پلن را برای مشاهده جزئیات و خرید انتخاب کنید:"
        if category == ProductCategory.VPN
        else (
            "✨ <b>فروشگاه اکانت‌های پرمیوم</b>\n"
            "شامل <b>Gemini Pro، ChatGPT Plus، Canva Pro، Muse، Grok</b> و سرویس‌های ویژه\n"
            "یک اکانت را برای مشاهده جزئیات، ظرفیت و تایمر تخفیف انتخاب کنید:"
        )
    )
    if callback.message:
        try:
            await callback.message.edit_text(
                header,
                reply_markup=product_list_keyboard(items, category=category),
            )
        except Exception:
            await callback.message.answer(
                header,
                reply_markup=product_list_keyboard(items, category=category),
            )


@router.callback_query(ProductCB.filter(F.action == "view"))
async def cb_view_product(
    callback: CallbackQuery,
    callback_data: ProductCB,
    state: FSMContext,
    services: ServiceContainer,
    db_user: User,
) -> None:
    data = await state.get_data()
    if data.get("checkout_product_id") != callback_data.product_id:
        await state.update_data(
            checkout_product_id=callback_data.product_id,
            checkout_coupon=None,
            checkout_note=None,
        )
        coupon_code = None
        customer_note = None
    else:
        coupon_code = data.get("checkout_coupon")
        customer_note = data.get("checkout_note")

    try:
        preview = await services.shop.get_checkout_preview(
            user_id=db_user.id,
            product_id=callback_data.product_id,
            coupon_code=coupon_code,
        )
    except BotError as exc:
        await callback.answer(exc.user_message[:200], show_alert=True)
        return

    await callback.answer()
    text = _format_checkout_text(preview, customer_note=customer_note)
    kb = product_checkout_keyboard(
        preview, min_deposit_amount=services.settings.min_deposit_amount
    )
    if callback.message:
        try:
            await callback.message.edit_text(text, reply_markup=kb)
        except Exception:
            await callback.message.answer(text, reply_markup=kb)


@router.callback_query(ProductCB.filter(F.action == "apply_coupon"))
async def cb_apply_coupon(
    callback: CallbackQuery,
    callback_data: ProductCB,
    state: FSMContext,
    services: ServiceContainer,
    db_user: User,
) -> None:
    fresh = await services.users.get_user(db_user.id) or db_user
    await state.update_data(checkout_product_id=callback_data.product_id)

    if not UserService.is_profile_complete(fresh):
        await state.update_data(profile_return_to="coupon")
        await callback.answer()
        if not fresh.gender:
            await state.set_state(None)
            if callback.message:
                await callback.message.answer(
                    "🎟️ <b>تکمیل سریع پروفایل برای استفاده از کد تخفیف</b>\n\n"
                    "قبل از ثبت کد تخفیف، لطفاً مشخص کنید <b>پسر</b> هستید یا <b>دختر</b> و یک <b>نیک‌نیم</b> برای خودتان انتخاب کنید 👇",
                    reply_markup=gender_select_keyboard(),
                )
            return
        await state.set_state(ProfileStates.waiting_nickname)
        if callback.message:
            await callback.message.answer(
                "✏️ برای تکمیل پروفایل و اعمال کد تخفیف، یک <b>نیک‌نیم (لقب دلخواه)</b> برای خودتان وارد کنید (۲ تا ۳۲ کاراکتر):",
                reply_markup=cancel_flow_keyboard(),
            )
        return

    await state.set_state(CheckoutStates.waiting_coupon)
    await callback.answer()
    if callback.message:
        await callback.message.answer(
            "🎟️ لطفاً کد تخفیف خود را ارسال کنید:",
            reply_markup=cancel_flow_keyboard(),
        )


@router.callback_query(ProductCB.filter(F.action == "remove_coupon"))
async def cb_remove_coupon(
    callback: CallbackQuery,
    callback_data: ProductCB,
    state: FSMContext,
    services: ServiceContainer,
    db_user: User,
) -> None:
    await state.update_data(checkout_coupon=None)
    data = await state.get_data()
    try:
        preview = await services.shop.get_checkout_preview(
            user_id=db_user.id,
            product_id=callback_data.product_id,
            coupon_code=None,
        )
    except BotError as exc:
        await callback.answer(exc.user_message[:200], show_alert=True)
        return

    await callback.answer("کد تخفیف حذف شد.")
    if callback.message:
        await callback.message.edit_text(
            _format_checkout_text(preview, customer_note=data.get("checkout_note")),
            reply_markup=product_checkout_keyboard(
                preview, min_deposit_amount=services.settings.min_deposit_amount
            ),
        )


@router.message(CheckoutStates.waiting_coupon)
async def msg_coupon_code(
    message: Message,
    state: FSMContext,
    services: ServiceContainer,
    db_user: User,
) -> None:
    data = await state.get_data()
    product_id = int(data.get("checkout_product_id", 0))
    try:
        services.sensitive_rate_limiter.check_and_record(db_user.id, bucket="coupon")
        preview = await services.shop.get_checkout_preview(
            user_id=db_user.id,
            product_id=product_id,
            coupon_code=(message.text or "").strip(),
        )
    except ProfileIncompleteError:
        await state.update_data(profile_return_to="coupon")
        await state.set_state(None)
        await message.answer(
            "👤 برای استفاده از کد تخفیف ابتدا جنسیت (پسر یا دختر) و نیک‌نیم خود را مشخص کنید:",
            reply_markup=gender_select_keyboard(),
        )
        return
    except BotError as exc:
        await message.answer(exc.user_message, reply_markup=cancel_flow_keyboard())
        return

    await state.set_state(None)
    await state.update_data(checkout_coupon=preview.coupon_code)
    await message.answer(
        "✅ کد تخفیف با موفقیت اعمال شد!\n\n"
        + _format_checkout_text(preview, customer_note=data.get("checkout_note")),
        reply_markup=product_checkout_keyboard(
            preview, min_deposit_amount=services.settings.min_deposit_amount
        ),
    )


@router.callback_query(ProductCB.filter(F.action == "add_note"))
async def cb_add_note(
    callback: CallbackQuery,
    callback_data: ProductCB,
    state: FSMContext,
) -> None:
    await state.update_data(checkout_product_id=callback_data.product_id)
    await state.set_state(CheckoutStates.waiting_customer_note)
    await callback.answer()
    if callback.message:
        await callback.message.answer(
            "📝 یادداشت سفارش خود را ارسال کنید (مثلاً توضیحات دلخواه برای فعالسازی اکانت پرمیوم روی ایمیل شما):",
            reply_markup=cancel_flow_keyboard(),
        )


@router.message(CheckoutStates.waiting_customer_note)
async def msg_customer_note(
    message: Message,
    state: FSMContext,
    services: ServiceContainer,
    db_user: User,
) -> None:
    data = await state.get_data()
    product_id = int(data.get("checkout_product_id", 0))
    try:
        note = validate_text(
            message.text or "",
            min_len=2,
            max_len=250,
            allow_newlines=False,
            field_name="یادداشت سفارش",
        )
        preview = await services.shop.get_checkout_preview(
            user_id=db_user.id,
            product_id=product_id,
            coupon_code=data.get("checkout_coupon"),
        )
    except ProfileIncompleteError:
        await state.update_data(profile_return_to="coupon")
        await state.set_state(None)
        await message.answer(
            "👤 برای استفاده از کد تخفیف ابتدا جنسیت (پسر یا دختر) و نیک‌نیم خود را مشخص کنید:",
            reply_markup=gender_select_keyboard(),
        )
        return
    except BotError as exc:
        await message.answer(exc.user_message, reply_markup=cancel_flow_keyboard())
        return

    await state.set_state(None)
    await state.update_data(checkout_note=note)
    await message.answer(
        "✅ یادداشت ثبت شد.\n\n" + _format_checkout_text(preview, customer_note=note),
        reply_markup=product_checkout_keyboard(
            preview, min_deposit_amount=services.settings.min_deposit_amount
        ),
    )


async def _finalize_single_purchase(
    *,
    reply_target: Message | None,
    bot: Bot,
    state: FSMContext,
    services: ServiceContainer,
    db_user: User,
    product_id: int,
    coupon_code: str | None,
    customer_note: str | None,
    buyer_email: str | None,
    expected_price: int | None,
) -> bool:
    """Execute atomic single-product purchase and notify buyer, admins, and referrer."""
    services.sensitive_rate_limiter.check_and_record(db_user.id, bucket="purchase")
    result = await services.shop.purchase_product(
        user_id=db_user.id,
        product_id=product_id,
        coupon_code=coupon_code,
        customer_note=customer_note,
        buyer_email=buyer_email,
        expected_final_price=expected_price,
    )
    await state.clear()
    order = result.order
    email_line = f"• ایمیل ثبت‌شده: <code>{escape_html(order.buyer_email)}</code>\n" if order.buyer_email else ""

    if order.status == OrderStatus.COMPLETED.value and result.delivered_plaintext:
        text = (
            f"🎉 <b>خرید شما با موفقیت انجام و تحویل شد!</b>\n\n"
            f"• شماره سفارش: <code>#{order.id}</code>\n"
            f"• محصول: <b>{escape_html(order.product_title_snapshot)}</b>\n"
            f"{email_line}"
            f"• مبلغ پرداختی: <b>{format_toman(int(order.final_price_toman))}</b>\n"
            f"• مانده کیف پول شما: <b>{format_toman(result.balance_after)}</b>\n\n"
            f"🔐 <b>اطلاعات سرویس / اشتراک شما:</b>\n"
            f"<pre><code>{escape_html(result.delivered_plaintext)}</code></pre>"
        )
        if reply_target:
            await reply_target.answer(text, reply_markup=back_home_keyboard())
    else:
        text = (
            f"✅ <b>سفارش #{order.id} با موفقیت ثبت شد!</b>\n\n"
            f"• محصول: <b>{escape_html(order.product_title_snapshot)}</b>\n"
            f"{email_line}"
            f"• مبلغ پرداختی: <b>{format_toman(int(order.final_price_toman))}</b>\n"
            f"• مانده کیف پول شما: <b>{format_toman(result.balance_after)}</b>\n\n"
            f"⏳ سفارش شما برای تحویل دستی به ادمین ارسال شد و به‌زودی همین‌جا تحویل داده می‌شود."
        )
        if reply_target:
            await reply_target.answer(text, reply_markup=back_home_keyboard())

        # Notify all superusers with clickable Telegram profile link & buyer email
        fresh_buyer = await services.users.get_user(db_user.id) or db_user
        username_str = f"@{escape_html(fresh_buyer.username)}" if fresh_buyer.username else "ندارد"
        note_str = escape_html(order.customer_note) if order.customer_note else "ندارد"
        buyer_link = f'<a href="tg://user?id={fresh_buyer.id}">{escape_html(UserService.display_name(fresh_buyer))}</a>'
        admin_text = (
            f"📦 <b>سفارش جدید در انتظار تحویل دستی #{order.id}</b>\n\n"
            f"• دسته‌بندی: <code>{escape_html(order.product_category)}</code>\n"
            f"• محصول: <b>{escape_html(order.product_title_snapshot)}</b>\n"
            f"• مبلغ پرداختی: <b>{format_toman(int(order.final_price_toman))}</b>\n"
            f"• کاربر: {buyer_link} ({UserService.gender_label(fresh_buyer.gender)} | {username_str} | <code>{fresh_buyer.id}</code>)\n"
            f"{email_line}"
            f"• یادداشت مشتری: {note_str}"
        )
        kb = admin_order_action_keyboard(order)
        for admin_id in services.settings.all_admin_ids():
            try:
                await bot.send_message(chat_id=admin_id, text=admin_text, reply_markup=kb)
            except Exception as exc:
                logger.warning("Failed to notify admin %s about order #%s: %s", admin_id, order.id, type(exc).__name__)

    if result.referral_payout:
        ref_id, bonus = result.referral_payout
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
    return True


@router.callback_query(ProductCB.filter(F.action == "buy"))
async def cb_purchase_product(
    callback: CallbackQuery,
    callback_data: ProductCB,
    state: FSMContext,
    bot: Bot,
    services: ServiceContainer,
    db_user: User,
) -> None:
    data = await state.get_data()
    coupon_code = (
        data.get("checkout_coupon")
        if data.get("checkout_product_id") == callback_data.product_id
        else None
    )
    customer_note = (
        data.get("checkout_note")
        if data.get("checkout_product_id") == callback_data.product_id
        else None
    )
    expected_price = callback_data.expected_price if callback_data.expected_price > 0 else None

    if services.settings.require_buyer_email_on_purchase:
        fresh = await services.users.get_user(db_user.id) or db_user
        await state.update_data(
            checkout_product_id=callback_data.product_id,
            checkout_coupon=coupon_code,
            checkout_note=customer_note,
            checkout_expected_price=expected_price or 0,
        )
        await state.set_state(CheckoutStates.waiting_buyer_email)
        await callback.answer()
        if callback.message:
            kb = buyer_email_prompt_keyboard(
                saved_email=fresh.email,
                confirm_callback_data=ProductCB(
                    action="confirm_email",
                    product_id=callback_data.product_id,
                    expected_price=expected_price or 0,
                ).pack(),
            )
            prompt = (
                "📧 <b>وارد کردن ایمیل برای ثبت و تحویل خرید</b>\n\n"
                "لطفاً <b>ایمیل معتبر</b> خود را ارسال کنید (مثلاً: <code>example@gmail.com</code>):"
            )
            if fresh.email:
                prompt += f"\n\nیا روی دکمه زیر بزنید تا با ایمیل قبلی شما (<code>{escape_html(fresh.email)}</code>) خرید تکمیل شود:"
            await callback.message.answer(prompt, reply_markup=kb)
        return

    try:
        await _finalize_single_purchase(
            reply_target=callback.message,
            bot=bot,
            state=state,
            services=services,
            db_user=db_user,
            product_id=callback_data.product_id,
            coupon_code=coupon_code,
            customer_note=customer_note,
            buyer_email=None,
            expected_price=expected_price,
        )
    except BotError as exc:
        await callback.answer(exc.user_message[:200], show_alert=True)
        return
    await callback.answer("✅ خرید با موفقیت انجام شد!")


@router.callback_query(ProductCB.filter(F.action == "confirm_email"))
async def cb_purchase_confirm_saved_email(
    callback: CallbackQuery,
    callback_data: ProductCB,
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
    coupon_code = (
        data.get("checkout_coupon")
        if data.get("checkout_product_id") == callback_data.product_id
        else None
    )
    customer_note = (
        data.get("checkout_note")
        if data.get("checkout_product_id") == callback_data.product_id
        else None
    )
    expected_price = callback_data.expected_price if callback_data.expected_price > 0 else None
    try:
        await _finalize_single_purchase(
            reply_target=callback.message,
            bot=bot,
            state=state,
            services=services,
            db_user=db_user,
            product_id=callback_data.product_id,
            coupon_code=coupon_code,
            customer_note=customer_note,
            buyer_email=fresh.email,
            expected_price=expected_price,
        )
    except BotError as exc:
        await callback.answer(exc.user_message[:200], show_alert=True)
        return
    await callback.answer("✅ خرید با موفقیت انجام شد!")


@router.message(CheckoutStates.waiting_buyer_email)
async def msg_purchase_buyer_email(
    message: Message,
    state: FSMContext,
    bot: Bot,
    services: ServiceContainer,
    db_user: User,
) -> None:
    try:
        clean_email = validate_email(message.text or "")
        data = await state.get_data()
        product_id = int(data.get("checkout_product_id", 0))
        if product_id <= 0:
            await state.clear()
            await message.answer("⚠️ نشست خرید منقضی شده است. لطفاً محصول را مجدداً انتخاب کنید.", reply_markup=back_home_keyboard())
            return
        expected_raw = int(data.get("checkout_expected_price", 0))
        await _finalize_single_purchase(
            reply_target=message,
            bot=bot,
            state=state,
            services=services,
            db_user=db_user,
            product_id=product_id,
            coupon_code=data.get("checkout_coupon"),
            customer_note=data.get("checkout_note"),
            buyer_email=clean_email,
            expected_price=expected_raw if expected_raw > 0 else None,
        )
    except BotError as exc:
        await message.answer(exc.user_message, reply_markup=cancel_flow_keyboard())
        return
