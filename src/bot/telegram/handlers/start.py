"""Start, main navigation, cancel, orders history, personal coupons, and support handlers."""

from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.core.exceptions import BotError
from bot.core.validators import escape_html, format_remaining_timer, format_toman
from bot.db.models import OrderStatus, User, UserGender
from bot.services.container import ServiceContainer
from bot.services.user_service import UserService
from bot.telegram.callbacks import NavCB, OrderCB, ProfileCB
from bot.telegram.keyboards import (
    back_home_keyboard,
    cancel_flow_keyboard,
    gender_select_keyboard,
    main_menu_keyboard,
    profile_menu_keyboard,
    user_orders_keyboard,
)
from bot.telegram.states import CartStates, CheckoutStates, ProfileStates

router = Router(name="start")


def _home_text(user: User) -> str:
    shown_name = UserService.display_name(user)
    gender_badge = ""
    if user.gender == UserGender.MALE.value:
        gender_badge = " 👦"
    elif user.gender == UserGender.FEMALE.value:
        gender_badge = " 👧"
    return (
        f"👋 سلام <b>{escape_html(shown_name)}</b>{gender_badge} خوش آمدید!\n\n"
        f"🛡️ فروشگاه خودکار <b>VPN</b> و <b>اکانت‌های پرمیوم (Gemini Pro، ChatGPT، Canva، Muse، Grok)</b>\n"
        f"💳 موجودی فعلی کیف پول شما: <b>{format_toman(int(user.balance))}</b>\n\n"
        f"از منوی زیر بخش مورد نظر خود را انتخاب کنید:"
    )


def _profile_text(user: User) -> str:
    nick = escape_html(user.nickname) if user.nickname else "تنظیم نشده"
    gender = UserService.gender_label(user.gender)
    email = escape_html(user.email) if user.email else "ثبت نشده (هنگام خرید دریافت می‌شود)"
    status = "✅ تکمیل (مجاز به استفاده از کد تخفیف)" if UserService.is_profile_complete(user) else "⚠️ ناقص (برای استفاده از کد تخفیف تکمیل کنید)"
    return (
        "👤 <b>پروفایل کاربری شما</b>\n\n"
        f"• آیدی عددی تلگرام: <code>{user.id}</code>\n"
        f"• نیک‌نیم شما: <b>{nick}</b>\n"
        f"• جنسیت: <b>{gender}</b>\n"
        f"• ایمیل: <code>{email}</code>\n"
        f"• وضعیت پروفایل: {status}"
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
    command: CommandObject | None = None,
) -> None:
    await state.clear()
    # Handle safe referral deep-link: /start ref_<referrer_id>
    args = (command.args or "").strip() if command else ""
    msg_text = getattr(message, "text", None)
    if not args and isinstance(msg_text, str) and " " in msg_text:
        args = msg_text.split(" ", 1)[1].strip()
    if args.startswith("ref_"):
        raw_ref = args[4:].strip()
        if raw_ref.isascii() and raw_ref.isdigit():
            await services.referrals.bind_referrer(
                user_id=db_user.id,
                referrer_id=int(raw_ref),
            )

    fresh_user = await services.users.get_user(db_user.id) or db_user
    await message.answer(
        _home_text(fresh_user),
        reply_markup=main_menu_keyboard(
            is_admin=is_admin,
            enable_free_trial=services.settings.enable_free_trial,
        ),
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
        reply_markup=main_menu_keyboard(
            is_admin=is_admin,
            enable_free_trial=services.settings.enable_free_trial,
        ),
    )


@router.message(Command("myid"))
async def cmd_myid(
    message: Message,
    db_user: User,
    is_admin: bool,
) -> None:
    role_line = (
        "✅ وضعیت ادمین: <b>فعال (می‌توانید /admin را بزنید)</b>"
        if is_admin
        else (
            "👤 وضعیت ادمین: <b>غیرفعال</b>\n"
            "اگر مالک ربات هستید، عدد بالا را در فایل <code>.env</code> جلوی <code>ADMIN_IDS=</code> "
            "قرار دهید و ربات را ری‌استارت کنید."
        )
    )
    await message.answer(
        f"🆔 آیدی عددی تلگرام شما:\n<code>{db_user.id}</code>\n\n{role_line}",
        reply_markup=back_home_keyboard(),
    )


@router.message(Command("profile"))
async def cmd_profile(
    message: Message,
    state: FSMContext,
    services: ServiceContainer,
    db_user: User,
) -> None:
    await state.clear()
    fresh_user = await services.users.get_user(db_user.id) or db_user
    await message.answer(_profile_text(fresh_user), reply_markup=profile_menu_keyboard())


@router.callback_query(NavCB.filter(F.action == "profile"))
async def cb_profile(
    callback: CallbackQuery,
    state: FSMContext,
    services: ServiceContainer,
    db_user: User,
) -> None:
    await state.clear()
    fresh_user = await services.users.get_user(db_user.id) or db_user
    await callback.answer()
    await _edit_or_send(callback, _profile_text(fresh_user), reply_markup=profile_menu_keyboard())


@router.callback_query(ProfileCB.filter(F.action == "edit_gender"))
async def cb_edit_gender(callback: CallbackQuery) -> None:
    await callback.answer()
    await _edit_or_send(
        callback,
        "⚧️ لطفاً جنسیت خود را انتخاب کنید:",
        reply_markup=gender_select_keyboard(),
    )


@router.callback_query(ProfileCB.filter(F.action == "edit_nickname"))
async def cb_edit_nickname(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(ProfileStates.waiting_nickname)
    await callback.answer()
    if callback.message:
        await callback.message.answer(
            "✏️ نیک‌نیم (لقب دلخواه) خود را وارد کنید (۲ تا ۳۲ کاراکتر):",
            reply_markup=cancel_flow_keyboard(),
        )


@router.callback_query(ProfileCB.filter(F.action == "pick_gender"))
async def cb_pick_gender(
    callback: CallbackQuery,
    callback_data: ProfileCB,
    state: FSMContext,
    services: ServiceContainer,
    db_user: User,
) -> None:
    try:
        gender = UserGender(callback_data.value)
        updated = await services.users.update_profile(user_id=db_user.id, gender=gender)
    except (ValueError, BotError) as exc:
        msg = exc.user_message if isinstance(exc, BotError) else "❌ انتخاب جنسیت نامعتبر است."
        await callback.answer(msg[:200], show_alert=True)
        return

    await callback.answer("✅ جنسیت شما ثبت شد!")
    data = await state.get_data()
    return_to = data.get("profile_return_to")
    if return_to in {"coupon", "cart_coupon"}:
        if not updated.nickname:
            await state.set_state(ProfileStates.waiting_nickname)
            await _edit_or_send(
                callback,
                f"✅ جنسیت شما ({UserService.gender_label(updated.gender)}) ثبت شد.\n\n"
                "✏️ حالا یک <b>نیک‌نیم (لقب دلخواه)</b> برای خودتان وارد کنید (۲ تا ۳۲ کاراکتر) تا به مرحله ثبت کد تخفیف برویم:",
                reply_markup=cancel_flow_keyboard(),
            )
            return
        await state.update_data(profile_return_to=None)
        next_state = (
            CartStates.waiting_coupon if return_to == "cart_coupon" else CheckoutStates.waiting_coupon
        )
        await state.set_state(next_state)
        await _edit_or_send(
            callback,
            "✅ پروفایل شما کامل شد!\n\n🎟️ حالا <b>کد تخفیف</b> خود را ارسال کنید:",
            reply_markup=cancel_flow_keyboard(),
        )
        return

    await state.clear()
    await _edit_or_send(callback, _profile_text(updated), reply_markup=profile_menu_keyboard())


@router.message(ProfileStates.waiting_nickname)
async def msg_set_nickname(
    message: Message,
    state: FSMContext,
    services: ServiceContainer,
    db_user: User,
) -> None:
    try:
        updated = await services.users.update_profile(
            user_id=db_user.id,
            nickname=message.text or "",
        )
    except BotError as exc:
        await message.answer(exc.user_message, reply_markup=cancel_flow_keyboard())
        return

    data = await state.get_data()
    return_to = data.get("profile_return_to")
    if return_to in {"coupon", "cart_coupon"}:
        if not updated.gender:
            await state.set_state(None)
            await message.answer(
                f"✅ نیک‌نیم <b>{escape_html(updated.nickname)}</b> ثبت شد.\n\n"
                "⚧️ حالا جنسیت خود را انتخاب کنید:",
                reply_markup=gender_select_keyboard(),
            )
            return
        await state.update_data(profile_return_to=None)
        next_state = (
            CartStates.waiting_coupon if return_to == "cart_coupon" else CheckoutStates.waiting_coupon
        )
        await state.set_state(next_state)
        await message.answer(
            f"✅ عالی <b>{escape_html(updated.nickname)}</b>! پروفایل شما کامل شد.\n\n"
            "🎟️ حالا <b>کد تخفیف</b> خود را ارسال کنید:",
            reply_markup=cancel_flow_keyboard(),
        )
        return

    await state.clear()
    await message.answer(
        "✅ نیک‌نیم شما با موفقیت ثبت شد!\n\n" + _profile_text(updated),
        reply_markup=profile_menu_keyboard(),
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
        reply_markup=main_menu_keyboard(
            is_admin=is_admin,
            enable_free_trial=services.settings.enable_free_trial,
        ),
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
    if order.buyer_email:
        lines.append(f"• ایمیل ثبت‌شده: <code>{escape_html(order.buyer_email)}</code>")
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
        rem = format_remaining_timer(c.expires_at)
        timer_str = f" — ⏳ باقی‌مانده: <b>{rem}</b>" if rem else ""
        lines.append(
            f"• <code>{escape_html(c.code)}</code> — <b>{c.discount_percent}% تخفیف</b>{cap}{timer_str}"
        )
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
        "۳) سپس پلن VPN یا اکانت پرمیوم (Gemini Pro، ChatGPT، Canva، Muse، Grok و ...) مورد نظر را خریداری کنید.\n"
        "۴) روزانه در بخش <b>مینی‌گیم</b> می‌توانید برنده اعتبار رایگان یا کد تخفیف شوید.\n\n"
        f"💬 ارتباط با پشتیبانی: {support_handle}"
    )
    await _edit_or_send(callback, text, reply_markup=back_home_keyboard())
