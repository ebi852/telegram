"""Vibrant Persian inline keyboards with native Telegram colored buttons (primary/success/danger)."""

from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from bot.db.models import (
    BroadcastAudience,
    DeliveryMode,
    DepositRequest,
    ForcedChannel,
    Order,
    OrderStatus,
    ProductCategory,
    SupportTicket,
    TicketStatus,
    UserGender,
)
from bot.services.cart_service import CartPreview
from bot.services.shop_service import (
    CheckoutPreview,
    ProductWithStock,
    effective_unit_price,
    is_product_available_now,
)
from bot.telegram.callbacks import (
    AdminCB,
    CartCB,
    CommunityCB,
    DepositCB,
    GameCB,
    NavCB,
    OrderCB,
    ProductCB,
    ProfileCB,
    TicketCB,
)


def main_menu_keyboard(
    *,
    is_admin: bool = False,
    enable_free_trial: bool = False,
) -> InlineKeyboardMarkup:
    game_row = [
        InlineKeyboardButton(
            text="🎮 مینی‌گیم روزانه",
            callback_data=GameCB(action="menu").pack(),
            style="primary",
        )
    ]
    if enable_free_trial:
        game_row.append(
            InlineKeyboardButton(
                text="🎁 اکانت تست رایگان",
                callback_data=CommunityCB(action="trial_menu").pack(),
                style="success",
            )
        )
    else:
        game_row.append(
            InlineKeyboardButton(
                text="🤝 دعوت دوستان (پورسانت)",
                callback_data=CommunityCB(action="referral").pack(),
                style="success",
            )
        )

    rows = [
        [
            InlineKeyboardButton(
                text="🛡️ خرید VPN",
                callback_data=NavCB(action="vpn").pack(),
                style="primary",
            ),
            InlineKeyboardButton(
                text="✨ اکانت‌های پرمیوم",
                callback_data=NavCB(action="premium").pack(),
                style="success",
            ),
        ],
        [
            InlineKeyboardButton(
                text="🛒 سبد خرید من",
                callback_data=CartCB(action="view").pack(),
                style="primary",
            ),
            InlineKeyboardButton(
                text="💳 کیف پول و واریز",
                callback_data=NavCB(action="wallet").pack(),
                style="success",
            ),
        ],
        game_row,
        [
            InlineKeyboardButton(
                text="📦 سفارش‌های من",
                callback_data=NavCB(action="orders").pack(),
                style="primary",
            ),
            InlineKeyboardButton(
                text="👤 پروفایل (نیک‌نیم/جنسیت)",
                callback_data=NavCB(action="profile").pack(),
                style="primary",
            ),
        ],
        [
            InlineKeyboardButton(
                text="🎫 تیکت پشتیبانی",
                callback_data=TicketCB(action="menu").pack(),
                style="primary",
            ),
            InlineKeyboardButton(
                text="🎟️ کدهای تخفیف من",
                callback_data=NavCB(action="coupons").pack(),
                style="success",
            ),
        ],
        [
            InlineKeyboardButton(
                text="📞 راهنما و پشتیبانی",
                callback_data=NavCB(action="support").pack(),
                style="primary",
            ),
        ],
    ]
    if enable_free_trial:
        rows.insert(
            4,
            [
                InlineKeyboardButton(
                    text="🤝 دعوت دوستان (پورسانت)",
                    callback_data=CommunityCB(action="referral").pack(),
                    style="success",
                )
            ],
        )
    if is_admin:
        rows.append(
            [
                InlineKeyboardButton(
                    text="🔐 پنل مدیریت (سوپریوزر)",
                    callback_data=AdminCB(action="menu").pack(),
                    style="danger",
                )
            ]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def forced_join_keyboard(channels: list[ForcedChannel]) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(
                text=f"📢 عضویت در {ch.title}",
                url=ch.invite_link,
                style="primary",
            )
        ]
        for ch in channels
    ]
    rows.append(
        [
            InlineKeyboardButton(
                text="✅ عضو شدم — بررسی مجدد",
                callback_data=NavCB(action="recheck_join").pack(),
                style="success",
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def back_home_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🏠 بازگشت به منوی اصلی",
                    callback_data=NavCB(action="home").pack(),
                    style="primary",
                )
            ]
        ]
    )


def cancel_flow_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="❌ انصراف",
                    callback_data=NavCB(action="cancel").pack(),
                    style="danger",
                )
            ]
        ]
    )


def buyer_email_prompt_keyboard(
    *,
    saved_email: str | None,
    confirm_callback_data: str,
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if saved_email:
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"✅ استفاده از ایمیل قبلی ({saved_email[:32]})",
                    callback_data=confirm_callback_data,
                    style="success",
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text="❌ انصراف",
                callback_data=NavCB(action="cancel").pack(),
                style="danger",
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def profile_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="⚧️ انتخاب / تغییر جنسیت (پسر / دختر)",
                    callback_data=ProfileCB(action="edit_gender").pack(),
                    style="primary",
                )
            ],
            [
                InlineKeyboardButton(
                    text="✏️ ثبت / تغییر نیک‌نیم",
                    callback_data=ProfileCB(action="edit_nickname").pack(),
                    style="success",
                )
            ],
            [
                InlineKeyboardButton(
                    text="🏠 بازگشت به منوی اصلی",
                    callback_data=NavCB(action="home").pack(),
                    style="primary",
                )
            ],
        ]
    )


def gender_select_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="👦 پسر هستم",
                    callback_data=ProfileCB(
                        action="pick_gender", value=UserGender.MALE.value
                    ).pack(),
                    style="primary",
                ),
                InlineKeyboardButton(
                    text="👧 دختر هستم",
                    callback_data=ProfileCB(
                        action="pick_gender", value=UserGender.FEMALE.value
                    ).pack(),
                    style="success",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="❌ انصراف",
                    callback_data=NavCB(action="cancel").pack(),
                    style="danger",
                )
            ],
        ]
    )


def wallet_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="➕ واریز کارت‌به‌کارت (شارژ کیف پول)",
                    callback_data=DepositCB(action="start").pack(),
                    style="success",
                )
            ],
            [
                InlineKeyboardButton(
                    text="🔄 بروزرسانی موجودی",
                    callback_data=NavCB(action="wallet").pack(),
                    style="primary",
                )
            ],
            [
                InlineKeyboardButton(
                    text="🏠 بازگشت به منوی اصلی",
                    callback_data=NavCB(action="home").pack(),
                )
            ],
        ]
    )


def deposit_amount_presets_keyboard() -> InlineKeyboardMarkup:
    presets = [100_000, 200_000, 350_000, 500_000]
    rows = [
        [
            InlineKeyboardButton(
                text=f"{presets[0]:,} تومان",
                callback_data=DepositCB(action="quick", amount=presets[0]).pack(),
                style="success",
            ),
            InlineKeyboardButton(
                text=f"{presets[1]:,} تومان",
                callback_data=DepositCB(action="quick", amount=presets[1]).pack(),
                style="success",
            ),
        ],
        [
            InlineKeyboardButton(
                text=f"{presets[2]:,} تومان",
                callback_data=DepositCB(action="quick", amount=presets[2]).pack(),
                style="primary",
            ),
            InlineKeyboardButton(
                text=f"{presets[3]:,} تومان",
                callback_data=DepositCB(action="quick", amount=presets[3]).pack(),
                style="primary",
            ),
        ],
        [
            InlineKeyboardButton(
                text="❌ انصراف",
                callback_data=NavCB(action="cancel").pack(),
                style="danger",
            )
        ],
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def product_list_keyboard(
    items: list[ProductWithStock],
    *,
    category: ProductCategory,
) -> InlineKeyboardMarkup:
    rows = []
    icon = "🛡️" if category == ProductCategory.VPN else "✨"
    for item in items:
        p = item.product
        unit_price, is_sale = effective_unit_price(p)
        prefix = "🔥" if is_sale else ("⏳" if p.available_until else icon)

        if not item.is_purchasable:
            stock_tag = " | ناموجود"
            btn_style = "danger"
        elif item.available_stock > 0:
            stock_tag = f" | موجود: {item.available_stock}"
            btn_style = "success" if is_sale else "primary"
        elif p.manual_stock is not None:
            stock_tag = f" | ظرفیت: {p.manual_stock}"
            btn_style = "success" if is_sale else "primary"
        else:
            stock_tag = " | روی ایمیل" if category == ProductCategory.PREMIUM else " | تحویل ادمین"
            btn_style = "success" if is_sale else "primary"

        label = f"{prefix} {p.title} — {unit_price:,}ت{stock_tag}"
        rows.append(
            [
                InlineKeyboardButton(
                    text=label[:64],
                    callback_data=ProductCB(action="view", product_id=p.id).pack(),
                    style=btn_style,
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text="🏠 منوی اصلی",
                callback_data=NavCB(action="home").pack(),
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def product_checkout_keyboard(
    preview: CheckoutPreview,
    *,
    min_deposit_amount: int = 10_000,
) -> InlineKeyboardMarkup:
    p = preview.product
    rows: list[list[InlineKeyboardButton]] = []

    if preview.has_sufficient_balance:
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"✅ تایید و پرداخت ({preview.final_price:,} تومان)",
                    callback_data=ProductCB(
                        action="buy",
                        product_id=p.id,
                        expected_price=preview.final_price,
                    ).pack(),
                    style="success",
                )
            ]
        )
    else:
        quick_amount = max(min_deposit_amount, preview.shortfall)
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"💳 شارژ فوری ({quick_amount:,} تومان)",
                    callback_data=DepositCB(action="quick", amount=quick_amount).pack(),
                    style="primary",
                )
            ]
        )

    rows.append(
        [
            InlineKeyboardButton(
                text="🛒 افزودن به سبد خرید",
                callback_data=CartCB(action="add", product_id=p.id).pack(),
                style="success",
            ),
            InlineKeyboardButton(
                text="👀 مشاهده سبد خرید",
                callback_data=CartCB(action="view").pack(),
                style="primary",
            ),
        ]
    )

    coupon_row = [
        InlineKeyboardButton(
            text="🎟️ ثبت کد تخفیف" if not preview.coupon_code else "🗑️ حذف کد تخفیف",
            callback_data=ProductCB(
                action="remove_coupon" if preview.coupon_code else "apply_coupon",
                product_id=p.id,
            ).pack(),
            style="danger" if preview.coupon_code else "primary",
        )
    ]
    if preview.expected_delivery_mode.value == "MANUAL":
        coupon_row.append(
            InlineKeyboardButton(
                text="📝 یادداشت سفارش",
                callback_data=ProductCB(action="add_note", product_id=p.id).pack(),
                style="primary",
            )
        )
    rows.append(coupon_row)

    back_action = "vpn" if p.category == ProductCategory.VPN.value else "premium"
    rows.append(
        [
            InlineKeyboardButton(
                text="🔙 بازگشت به لیست",
                callback_data=NavCB(action=back_action).pack(),
            ),
            InlineKeyboardButton(
                text="🏠 منوی اصلی",
                callback_data=NavCB(action="home").pack(),
            ),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def user_orders_keyboard(orders: list[Order]) -> InlineKeyboardMarkup:
    status_meta = {
        OrderStatus.COMPLETED.value: ("✅", "success"),
        OrderStatus.PENDING_FULFILLMENT.value: ("⏳", "primary"),
        OrderStatus.REFUNDED.value: ("↩️", "danger"),
    }
    rows = []
    for o in orders:
        emoji, btn_style = status_meta.get(o.status, ("📦", "primary"))
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"{emoji} سفارش #{o.id} — {o.product_title_snapshot[:30]}",
                    callback_data=OrderCB(action="view", order_id=o.id).pack(),
                    style=btn_style,
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text="🏠 منوی اصلی",
                callback_data=NavCB(action="home").pack(),
                style="primary",
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def minigame_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🎡 چرخاندن گردونه شانس روزانه",
                    callback_data=GameCB(action="wheel").pack(),
                    style="primary",
                )
            ],
            [
                InlineKeyboardButton(
                    text="🎲 انداختن تاس شانس روزانه",
                    callback_data=GameCB(action="dice").pack(),
                    style="success",
                )
            ],
            [
                InlineKeyboardButton(
                    text="🎟️ مشاهده کدهای تخفیف من",
                    callback_data=NavCB(action="coupons").pack(),
                    style="primary",
                )
            ],
            [
                InlineKeyboardButton(
                    text="🏠 بازگشت به منوی اصلی",
                    callback_data=NavCB(action="home").pack(),
                )
            ],
        ]
    )


def cart_keyboard(
    preview: CartPreview,
    *,
    min_deposit_amount: int = 10_000,
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for line in preview.lines:
        p = line.product
        rows.append(
            [
                InlineKeyboardButton(
                    text="➖",
                    callback_data=CartCB(action="dec", product_id=p.id).pack(),
                    style="danger",
                ),
                InlineKeyboardButton(
                    text=f"{p.title[:24]} (×{line.cart_item.quantity})",
                    callback_data=ProductCB(action="view", product_id=p.id).pack(),
                    style="primary",
                ),
                InlineKeyboardButton(
                    text="➕",
                    callback_data=CartCB(action="inc", product_id=p.id).pack(),
                    style="success",
                ),
            ]
        )

    if preview.lines:
        if preview.has_sufficient_balance:
            rows.append(
                [
                    InlineKeyboardButton(
                        text=f"✅ تسویه و پرداخت کل سبد ({preview.final_price:,} تومان)",
                        callback_data=CartCB(
                            action="checkout",
                            expected_price=preview.final_price,
                        ).pack(),
                        style="success",
                    )
                ]
            )
        else:
            quick_amount = max(min_deposit_amount, preview.shortfall)
            rows.append(
                [
                    InlineKeyboardButton(
                        text=f"💳 شارژ فوری کمبود ({quick_amount:,} تومان)",
                        callback_data=DepositCB(action="quick", amount=quick_amount).pack(),
                        style="primary",
                    )
                ]
            )
        rows.append(
            [
                InlineKeyboardButton(
                    text="🎟️ کد تخفیف سبد" if not preview.coupon_code else "🗑️ حذف کد تخفیف",
                    callback_data=CartCB(
                        action="remove_coupon" if preview.coupon_code else "apply_coupon"
                    ).pack(),
                    style="danger" if preview.coupon_code else "primary",
                ),
                InlineKeyboardButton(
                    text="🗑️ خالی کردن سبد",
                    callback_data=CartCB(action="clear").pack(),
                    style="danger",
                ),
            ]
        )

    rows.append(
        [
            InlineKeyboardButton(
                text="🏠 بازگشت به منوی اصلی",
                callback_data=NavCB(action="home").pack(),
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def tickets_menu_keyboard(tickets: list[SupportTicket]) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(
                text="➕ ثبت تیکت پشتیبانی جدید",
                callback_data=TicketCB(action="new").pack(),
                style="success",
            )
        ]
    ]
    for t in tickets:
        is_open = t.status == TicketStatus.OPEN.value
        icon = "🟢" if is_open else "🔒"
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"{icon} تیکت #{t.id} — {t.subject[:32]}",
                    callback_data=TicketCB(action="view", ticket_id=t.id).pack(),
                    style="primary" if is_open else None,
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text="🏠 منوی اصلی",
                callback_data=NavCB(action="home").pack(),
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def ticket_detail_keyboard(ticket: SupportTicket, *, is_admin: bool = False) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if ticket.status == TicketStatus.OPEN.value:
        if is_admin:
            rows.append(
                [
                    InlineKeyboardButton(
                        text=f"💬 پاسخ به تیکت #{ticket.id}",
                        callback_data=AdminCB(action="ticket_reply", target_id=ticket.id).pack(),
                        style="success",
                    ),
                    InlineKeyboardButton(
                        text="🔒 بستن تیکت",
                        callback_data=AdminCB(action="ticket_close", target_id=ticket.id).pack(),
                        style="danger",
                    ),
                ]
            )
        else:
            rows.append(
                [
                    InlineKeyboardButton(
                        text="💬 ارسال پاسخ جدید",
                        callback_data=TicketCB(action="reply", ticket_id=ticket.id).pack(),
                        style="success",
                    ),
                    InlineKeyboardButton(
                        text="🔒 بستن تیکت",
                        callback_data=TicketCB(action="close", ticket_id=ticket.id).pack(),
                        style="danger",
                    ),
                ]
            )
    back_cb = AdminCB(action="open_tickets").pack() if is_admin else TicketCB(action="menu").pack()
    rows.append(
        [
            InlineKeyboardButton(
                text="🔙 بازگشت به لیست تیکت‌ها",
                callback_data=back_cb,
                style="primary",
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def trial_menu_keyboard(*, available_count: int, has_claimed: bool) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if not has_claimed and available_count > 0:
        rows.append(
            [
                InlineKeyboardButton(
                    text="🎁 دریافت اکانت تست رایگان (یک‌بار)",
                    callback_data=CommunityCB(action="claim_trial").pack(),
                    style="success",
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text="🏠 منوی اصلی",
                callback_data=NavCB(action="home").pack(),
                style="primary",
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def admin_csv_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🖥️ داشبورد جدولی گرافیکی (GUI / HTML)",
                    callback_data=AdminCB(action="gui_report").pack(),
                    style="success",
                )
            ],
            [
                InlineKeyboardButton(
                    text="📥 CSV خریدها + جنسیت، نیک‌نیم و ایمیل",
                    callback_data=AdminCB(action="csv_orders").pack(),
                    style="primary",
                )
            ],
            [
                InlineKeyboardButton(
                    text="📥 CSV سبد خریدهای فعال (مشتریان + اقلام)",
                    callback_data=AdminCB(action="csv_carts").pack(),
                    style="primary",
                )
            ],
            [
                InlineKeyboardButton(
                    text="📥 CSV کل کاربران (پروفایل، موجودی و خریدها)",
                    callback_data=AdminCB(action="csv_users").pack(),
                    style="primary",
                )
            ],
            [
                InlineKeyboardButton(
                    text="📥 CSV تمام واریزی‌ها",
                    callback_data=AdminCB(action="csv_deposits").pack(),
                    style="primary",
                ),
                InlineKeyboardButton(
                    text="📥 CSV دفتر کل مالی",
                    callback_data=AdminCB(action="csv_ledger").pack(),
                    style="primary",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="📦 دانلود بکاپ کامل دیتابیس (SQLite .db)",
                    callback_data=AdminCB(action="db_backup").pack(),
                    style="success",
                )
            ],
            [
                InlineKeyboardButton(
                    text="🔍 جستجوی پرونده کاربر",
                    callback_data=AdminCB(action="inspect_user").pack(),
                    style="primary",
                ),
                InlineKeyboardButton(
                    text="👑 وضعیت سوپریوزرها",
                    callback_data=AdminCB(action="superusers").pack(),
                    style="primary",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="🔙 پنل مدیریت",
                    callback_data=AdminCB(action="menu").pack(),
                )
            ],
        ]
    )


def admin_broadcast_audience_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="📢 همه کاربران فعال",
                    callback_data=AdminCB(action="bc_pick", extra=BroadcastAudience.ALL.value).pack(),
                    style="primary",
                )
            ],
            [
                InlineKeyboardButton(
                    text="👦 فقط کاربران پسر",
                    callback_data=AdminCB(action="bc_pick", extra=BroadcastAudience.MALE.value).pack(),
                    style="primary",
                ),
                InlineKeyboardButton(
                    text="👧 فقط کاربران دختر",
                    callback_data=AdminCB(action="bc_pick", extra=BroadcastAudience.FEMALE.value).pack(),
                    style="success",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="🛒 فقط مشتریان خریدکرده",
                    callback_data=AdminCB(action="bc_pick", extra=BroadcastAudience.BUYERS.value).pack(),
                    style="success",
                )
            ],
            [
                InlineKeyboardButton(
                    text="🔙 پنل مدیریت",
                    callback_data=AdminCB(action="menu").pack(),
                )
            ],
        ]
    )


def admin_broadcast_confirm_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="✅ تایید و ارسال پیام همگانی",
                    callback_data=AdminCB(action="bc_confirm").pack(),
                    style="success",
                )
            ],
            [
                InlineKeyboardButton(
                    text="❌ انصراف",
                    callback_data=NavCB(action="cancel").pack(),
                    style="danger",
                )
            ],
        ]
    )


def admin_trial_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="➕ افزودن کانفیگ‌های تست رایگان",
                    callback_data=AdminCB(action="trial_add").pack(),
                    style="success",
                )
            ],
            [
                InlineKeyboardButton(
                    text="🗑️ پاکسازی موجودی تست",
                    callback_data=AdminCB(action="trial_clear").pack(),
                    style="danger",
                )
            ],
            [
                InlineKeyboardButton(
                    text="🔙 پنل مدیریت",
                    callback_data=AdminCB(action="menu").pack(),
                )
            ],
        ]
    )


def admin_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🛡️ مدیریت و بروزرسانی VPN",
                    callback_data=AdminCB(action="manage_vpn").pack(),
                    style="primary",
                ),
                InlineKeyboardButton(
                    text="✨ مدیریت اکانت‌های پرمیوم",
                    callback_data=AdminCB(action="manage_premium").pack(),
                    style="success",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="🗄️ کل دیتا، GUI، CSV و بکاپ",
                    callback_data=AdminCB(action="csv_menu").pack(),
                    style="primary",
                ),
                InlineKeyboardButton(
                    text="📢 پیام همگانی هدفمند",
                    callback_data=AdminCB(action="bc_menu").pack(),
                    style="primary",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="📥 واریزی‌های در انتظار تایید",
                    callback_data=AdminCB(action="pending_deposits").pack(),
                    style="success",
                ),
                InlineKeyboardButton(
                    text="📦 سفارش‌های منتظر تحویل",
                    callback_data=AdminCB(action="pending_orders").pack(),
                    style="success",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="🎫 تیکت‌های باز پشتیبانی",
                    callback_data=AdminCB(action="open_tickets").pack(),
                    style="primary",
                ),
                InlineKeyboardButton(
                    text="🎁 انبار اکانت تست رایگان",
                    callback_data=AdminCB(action="trial_menu").pack(),
                    style="primary",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="🔢 موجودی عددی محصولات",
                    callback_data=AdminCB(action="manual_stock_menu").pack(),
                    style="success",
                ),
                InlineKeyboardButton(
                    text="➕ شارژ انبار (کانفیگ/لینک)",
                    callback_data=AdminCB(action="stock_products").pack(),
                    style="primary",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="📢 کانال‌های جوین اجباری",
                    callback_data=AdminCB(action="channels").pack(),
                    style="primary",
                ),
                InlineKeyboardButton(
                    text="🎟️ ساخت کد تخفیف",
                    callback_data=AdminCB(action="create_coupon").pack(),
                    style="success",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="💰 تغییر موجودی کاربر",
                    callback_data=AdminCB(action="adjust_balance").pack(),
                    style="primary",
                ),
                InlineKeyboardButton(
                    text="🚫 بن / رفع بن کاربر",
                    callback_data=AdminCB(action="ban_user").pack(),
                    style="danger",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="📊 آمار سیستم",
                    callback_data=AdminCB(action="stats").pack(),
                    style="primary",
                ),
                InlineKeyboardButton(
                    text="🛡️ گزارش امنیتی (Audit Log)",
                    callback_data=AdminCB(action="audit").pack(),
                    style="danger",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="🏠 منوی اصلی",
                    callback_data=NavCB(action="home").pack(),
                ),
            ],
        ]
    )


def admin_category_products_keyboard(
    items: list[ProductWithStock],
    *,
    category: ProductCategory,
) -> InlineKeyboardMarkup:
    add_label = (
        "➕ افزودن سرویس جدید VPN"
        if category == ProductCategory.VPN
        else "➕ افزودن اکانت پرمیوم جدید"
    )
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(
                text=add_label,
                callback_data=AdminCB(action="wizard_start", extra=category.value).pack(),
                style="success",
            )
        ]
    ]
    if category == ProductCategory.PREMIUM:
        rows.append(
            [
                InlineKeyboardButton(
                    text="⚡ افزودن پک Gemini Pro / ChatGPT / Canva / Muse / Grok",
                    callback_data=AdminCB(action="seed_premium_pack").pack(),
                    style="primary",
                )
            ]
        )

    for item in items:
        p = item.product
        avail_now = is_product_available_now(p)
        unit_price, is_sale = effective_unit_price(p)
        dot = "🔥" if (avail_now and is_sale) else ("🟢" if avail_now else "🔴")
        cap_part = (
            f"انبار:{item.available_stock}|ظرفیت:{p.manual_stock}"
            if p.manual_stock is not None
            else f"انبار:{item.available_stock}"
        )
        label = f"{dot} {p.title[:24]} | {unit_price:,}ت | {cap_part}"
        rows.append(
            [
                InlineKeyboardButton(
                    text=label[:64],
                    callback_data=AdminCB(action="manage_prod", target_id=p.id).pack(),
                    style="primary" if avail_now else "danger",
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text="🔙 پنل مدیریت",
                callback_data=AdminCB(action="menu").pack(),
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def admin_product_manage_keyboard(item: ProductWithStock) -> InlineKeyboardMarkup:
    p = item.product
    is_vpn = p.category == ProductCategory.VPN.value
    back_action = "manage_vpn" if is_vpn else "manage_premium"
    toggle_label = "🔴 غیرفعال کردن محصول" if p.is_active else "🟢 فعال کردن محصول"
    manual_label = (
        f"🔢 ظرفیت عددی ایمیلی ({p.manual_stock} عدد)"
        if p.manual_stock is not None
        else "🔢 تنظیم ظرفیت عددی ایمیلی (نامحدود)"
    )
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(
                text="✏️ تغییر عنوان",
                callback_data=AdminCB(action="edit_prod", target_id=p.id, extra="title").pack(),
                style="primary",
            ),
            InlineKeyboardButton(
                text="💰 بروزرسانی قیمت",
                callback_data=AdminCB(action="edit_prod", target_id=p.id, extra="price").pack(),
                style="primary",
            ),
        ],
        [
            InlineKeyboardButton(
                text="📄 تغییر توضیحات",
                callback_data=AdminCB(action="edit_prod", target_id=p.id, extra="desc").pack(),
                style="primary",
            ),
            InlineKeyboardButton(
                text="🚚 تغییر روش تحویل",
                callback_data=AdminCB(action="edit_mode", target_id=p.id).pack(),
                style="primary",
            ),
        ],
    ]
    spec_row = [
        InlineKeyboardButton(
            text="⏱️ تغییر مدت (روز)",
            callback_data=AdminCB(action="edit_prod", target_id=p.id, extra="days").pack(),
            style="primary",
        )
    ]
    if is_vpn:
        spec_row.append(
            InlineKeyboardButton(
                text="📶 تغییر حجم (گیگ)",
                callback_data=AdminCB(action="edit_prod", target_id=p.id, extra="gb").pack(),
                style="primary",
            )
        )
    rows.append(spec_row)
    rows.append(
        [
            InlineKeyboardButton(
                text=manual_label[:64],
                callback_data=AdminCB(action="edit_prod", target_id=p.id, extra="manual_stock").pack(),
                style="success",
            )
        ]
    )
    rows.append(
        [
            InlineKeyboardButton(
                text="➖ ۱ عدد",
                callback_data=AdminCB(action="quick_stock", target_id=p.id, extra="-1").pack(),
                style="danger",
            ),
            InlineKeyboardButton(
                text="➕ ۱ عدد",
                callback_data=AdminCB(action="quick_stock", target_id=p.id, extra="+1").pack(),
                style="success",
            ),
            InlineKeyboardButton(
                text="➕ ۵ عدد",
                callback_data=AdminCB(action="quick_stock", target_id=p.id, extra="+5").pack(),
                style="primary",
            ),
        ]
    )
    rows.append(
        [
            InlineKeyboardButton(
                text="⏳ تایمر موجودی محصول",
                callback_data=AdminCB(action="edit_prod", target_id=p.id, extra="avail_timer").pack(),
                style="primary",
            ),
            InlineKeyboardButton(
                text="🔥 تخفیف تایمردار",
                callback_data=AdminCB(action="edit_prod", target_id=p.id, extra="sale_timer").pack(),
                style="success",
            ),
        ]
    )
    rows.append(
        [
            InlineKeyboardButton(
                text=f"➕ افزودن به انبار (موجود: {item.available_stock})",
                callback_data=AdminCB(action="add_stock_pick", target_id=p.id).pack(),
                style="success",
            ),
            InlineKeyboardButton(
                text="🗑️ پاکسازی انبار",
                callback_data=AdminCB(action="clear_stock", target_id=p.id).pack(),
                style="danger",
            ),
        ]
    )
    rows.append(
        [
            InlineKeyboardButton(
                text=toggle_label,
                callback_data=AdminCB(
                    action="toggle_product",
                    target_id=p.id,
                    extra="0" if p.is_active else "1",
                ).pack(),
                style="danger" if p.is_active else "success",
            )
        ]
    )
    rows.append(
        [
            InlineKeyboardButton(
                text="🔙 لیست این دسته",
                callback_data=AdminCB(action=back_action).pack(),
            ),
            InlineKeyboardButton(
                text="🔐 پنل مدیریت",
                callback_data=AdminCB(action="menu").pack(),
            ),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def admin_delivery_mode_keyboard(*, action: str, target_id: int = 0) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🔄 ترکیبی: خودکار از انبار، در صورت نبود دستی (پیشنهادی)",
                    callback_data=AdminCB(
                        action=action,
                        target_id=target_id,
                        extra=DeliveryMode.AUTO_OR_MANUAL.value,
                    ).pack(),
                    style="primary",
                )
            ],
            [
                InlineKeyboardButton(
                    text="⚡ فقط تحویل خودکار از انبار (AUTO_STOCK)",
                    callback_data=AdminCB(
                        action=action,
                        target_id=target_id,
                        extra=DeliveryMode.AUTO_STOCK.value,
                    ).pack(),
                    style="success",
                )
            ],
            [
                InlineKeyboardButton(
                    text="👨‍💻 فقط تحویل دستی / فعالسازی روی ایمیل (MANUAL)",
                    callback_data=AdminCB(
                        action=action,
                        target_id=target_id,
                        extra=DeliveryMode.MANUAL.value,
                    ).pack(),
                    style="primary",
                )
            ],
            [
                InlineKeyboardButton(
                    text="❌ انصراف",
                    callback_data=NavCB(action="cancel").pack(),
                    style="danger",
                )
            ],
        ]
    )


def admin_deposit_review_keyboard(deposit: DepositRequest) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"✅ تایید واریز #{deposit.id} ({deposit.amount:,} ت)",
                    callback_data=AdminCB(action="approve_deposit", target_id=deposit.id).pack(),
                    style="success",
                ),
                InlineKeyboardButton(
                    text=f"❌ رد واریز #{deposit.id}",
                    callback_data=AdminCB(action="reject_deposit", target_id=deposit.id).pack(),
                    style="danger",
                ),
            ]
        ]
    )


def admin_order_action_keyboard(order: Order) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"📨 تحویل سفارش #{order.id}",
                    callback_data=AdminCB(action="fulfill_order", target_id=order.id).pack(),
                    style="success",
                ),
                InlineKeyboardButton(
                    text=f"↩️ لغو و بازگشت وجه #{order.id}",
                    callback_data=AdminCB(action="refund_order", target_id=order.id).pack(),
                    style="danger",
                ),
            ]
        ]
    )


def admin_stock_products_keyboard(items: list[ProductWithStock]) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(
                text=f"[{i.product.category}] {i.product.title[:35]} (انبار: {i.available_stock})",
                callback_data=AdminCB(action="add_stock_pick", target_id=i.product.id).pack(),
                style="primary",
            )
        ]
        for i in items
    ]
    rows.append(
        [
            InlineKeyboardButton(
                text="🔙 پنل ادمین",
                callback_data=AdminCB(action="menu").pack(),
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def admin_manual_stock_products_keyboard(items: list[ProductWithStock]) -> InlineKeyboardMarkup:
    rows = []
    for i in items:
        p = i.product
        count_txt = f"{p.manual_stock} عدد" if p.manual_stock is not None else "نامحدود"
        is_zero = p.manual_stock is not None and int(p.manual_stock) == 0
        icon = "🔴" if is_zero else "🔢"
        label = f"{icon} {p.title[:32]} | تعداد: {count_txt}"
        rows.append(
            [
                InlineKeyboardButton(
                    text=label[:64],
                    callback_data=AdminCB(action="edit_prod", target_id=p.id, extra="manual_stock").pack(),
                    style="danger" if is_zero else "success",
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text="🔙 پنل مدیریت",
                callback_data=AdminCB(action="menu").pack(),
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def admin_channels_keyboard(channels: list[ForcedChannel]) -> InlineKeyboardMarkup:
    rows = []
    for ch in channels:
        status_icon = "🟢" if ch.is_active else "🔴"
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"{status_icon} {ch.title} ({ch.chat_id})",
                    callback_data=AdminCB(
                        action="toggle_channel",
                        target_id=ch.id,
                        extra="0" if ch.is_active else "1",
                    ).pack(),
                    style="success" if ch.is_active else "danger",
                ),
                InlineKeyboardButton(
                    text="🗑️ حذف",
                    callback_data=AdminCB(action="remove_channel", target_id=ch.id).pack(),
                    style="danger",
                ),
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text="➕ افزودن کانال اجباری جدید",
                callback_data=AdminCB(action="add_channel").pack(),
                style="success",
            )
        ]
    )
    rows.append(
        [
            InlineKeyboardButton(
                text="🔙 پنل ادمین",
                callback_data=AdminCB(action="menu").pack(),
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)
