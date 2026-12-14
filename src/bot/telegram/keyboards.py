"""Clean Persian inline keyboards for users and administrators."""

from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from bot.db.models import (
    DeliveryMode,
    DepositRequest,
    ForcedChannel,
    Order,
    OrderStatus,
    ProductCategory,
    UserGender,
)
from bot.services.shop_service import CheckoutPreview, ProductWithStock
from bot.telegram.callbacks import (
    AdminCB,
    DepositCB,
    GameCB,
    NavCB,
    OrderCB,
    ProductCB,
    ProfileCB,
)


def main_menu_keyboard(*, is_admin: bool = False) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(
                text="🛡️ خرید VPN",
                callback_data=NavCB(action="vpn").pack(),
            ),
            InlineKeyboardButton(
                text="✨ خرید اکانت جمنای (Gemini)",
                callback_data=NavCB(action="gemini").pack(),
            ),
        ],
        [
            InlineKeyboardButton(
                text="💳 کیف پول و واریز (چک موجودی)",
                callback_data=NavCB(action="wallet").pack(),
            ),
            InlineKeyboardButton(
                text="🎮 مینی‌گیم و جوایز روزانه",
                callback_data=GameCB(action="menu").pack(),
            ),
        ],
        [
            InlineKeyboardButton(
                text="📦 سفارش‌های من",
                callback_data=NavCB(action="orders").pack(),
            ),
            InlineKeyboardButton(
                text="🎟️ کدهای تخفیف من",
                callback_data=NavCB(action="coupons").pack(),
            ),
        ],
        [
            InlineKeyboardButton(
                text="👤 پروفایل من (نیک‌نیم و جنسیت)",
                callback_data=NavCB(action="profile").pack(),
            ),
            InlineKeyboardButton(
                text="📞 راهنما و پشتیبانی",
                callback_data=NavCB(action="support").pack(),
            ),
        ],
    ]
    if is_admin:
        rows.append(
            [
                InlineKeyboardButton(
                    text="🔐 پنل مدیریت (ادمین)",
                    callback_data=AdminCB(action="menu").pack(),
                )
            ]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def forced_join_keyboard(channels: list[ForcedChannel]) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text=f"📢 عضویت در {ch.title}", url=ch.invite_link)]
        for ch in channels
    ]
    rows.append(
        [
            InlineKeyboardButton(
                text="✅ عضو شدم — بررسی مجدد",
                callback_data=NavCB(action="recheck_join").pack(),
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def back_home_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🏠 بازگشت به منوی اصلی", callback_data=NavCB(action="home").pack())]
        ]
    )


def cancel_flow_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="❌ انصراف", callback_data=NavCB(action="cancel").pack())]
        ]
    )


def profile_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="⚧️ انتخاب / تغییر جنسیت (پسر / دختر)",
                    callback_data=ProfileCB(action="edit_gender").pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text="✏️ ثبت / تغییر نیک‌نیم",
                    callback_data=ProfileCB(action="edit_nickname").pack(),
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


def gender_select_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="👦 پسر هستم",
                    callback_data=ProfileCB(
                        action="pick_gender", value=UserGender.MALE.value
                    ).pack(),
                ),
                InlineKeyboardButton(
                    text="👧 دختر هستم",
                    callback_data=ProfileCB(
                        action="pick_gender", value=UserGender.FEMALE.value
                    ).pack(),
                ),
            ],
            [InlineKeyboardButton(text="❌ انصراف", callback_data=NavCB(action="cancel").pack())],
        ]
    )


def wallet_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="➕ واریز کارت‌به‌کارت (شارژ کیف پول)",
                    callback_data=DepositCB(action="start").pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text="🔄 بروزرسانی موجودی",
                    callback_data=NavCB(action="wallet").pack(),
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
            ),
            InlineKeyboardButton(
                text=f"{presets[1]:,} تومان",
                callback_data=DepositCB(action="quick", amount=presets[1]).pack(),
            ),
        ],
        [
            InlineKeyboardButton(
                text=f"{presets[2]:,} تومان",
                callback_data=DepositCB(action="quick", amount=presets[2]).pack(),
            ),
            InlineKeyboardButton(
                text=f"{presets[3]:,} تومان",
                callback_data=DepositCB(action="quick", amount=presets[3]).pack(),
            ),
        ],
        [InlineKeyboardButton(text="❌ انصراف", callback_data=NavCB(action="cancel").pack())],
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
        stock_tag = f" | موجودی: {item.available_stock}" if item.available_stock > 0 else " | تحویل ادمین"
        label = f"{icon} {p.title} — {p.price_toman:,} ت{stock_tag}"
        rows.append(
            [
                InlineKeyboardButton(
                    text=label[:64],
                    callback_data=ProductCB(action="view", product_id=p.id).pack(),
                )
            ]
        )
    rows.append([InlineKeyboardButton(text="🏠 منوی اصلی", callback_data=NavCB(action="home").pack())])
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
                )
            ]
        )

    coupon_row = [
        InlineKeyboardButton(
            text="🎟️ ثبت کد تخفیف" if not preview.coupon_code else "🗑️ حذف کد تخفیف",
            callback_data=ProductCB(
                action="remove_coupon" if preview.coupon_code else "apply_coupon",
                product_id=p.id,
            ).pack(),
        )
    ]
    if preview.expected_delivery_mode.value == "MANUAL":
        coupon_row.append(
            InlineKeyboardButton(
                text="📝 ثبت یادداشت/ایمیل سفارش",
                callback_data=ProductCB(action="add_note", product_id=p.id).pack(),
            )
        )
    rows.append(coupon_row)

    back_action = "vpn" if p.category == ProductCategory.VPN.value else "gemini"
    rows.append(
        [
            InlineKeyboardButton(text="🔙 بازگشت به لیست", callback_data=NavCB(action=back_action).pack()),
            InlineKeyboardButton(text="🏠 منوی اصلی", callback_data=NavCB(action="home").pack()),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def user_orders_keyboard(orders: list[Order]) -> InlineKeyboardMarkup:
    status_emoji = {
        OrderStatus.COMPLETED.value: "✅",
        OrderStatus.PENDING_FULFILLMENT.value: "⏳",
        OrderStatus.REFUNDED.value: "↩️",
    }
    rows = [
        [
            InlineKeyboardButton(
                text=f"{status_emoji.get(o.status, '📦')} سفارش #{o.id} — {o.product_title_snapshot[:30]}",
                callback_data=OrderCB(action="view", order_id=o.id).pack(),
            )
        ]
        for o in orders
    ]
    rows.append([InlineKeyboardButton(text="🏠 منوی اصلی", callback_data=NavCB(action="home").pack())])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def minigame_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🎡 چرخاندن گردونه شانس روزانه",
                    callback_data=GameCB(action="wheel").pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text="🎲 انداختن تاس شانس روزانه",
                    callback_data=GameCB(action="dice").pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text="🎟️ مشاهده کدهای تخفیف من",
                    callback_data=NavCB(action="coupons").pack(),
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


def admin_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🛡️ مدیریت و بروزرسانی VPN",
                    callback_data=AdminCB(action="manage_vpn").pack(),
                ),
                InlineKeyboardButton(
                    text="✨ مدیریت و افزودن Gemini",
                    callback_data=AdminCB(action="manage_gemini").pack(),
                ),
            ],
            [
                InlineKeyboardButton(
                    text="📥 واریزی‌های در انتظار تایید",
                    callback_data=AdminCB(action="pending_deposits").pack(),
                ),
                InlineKeyboardButton(
                    text="📦 سفارش‌های منتظر تحویل",
                    callback_data=AdminCB(action="pending_orders").pack(),
                ),
            ],
            [
                InlineKeyboardButton(
                    text="➕ شارژ انبار (کانفیگ/اکانت)",
                    callback_data=AdminCB(action="stock_products").pack(),
                ),
                InlineKeyboardButton(
                    text="📢 کانال‌های جوین اجباری",
                    callback_data=AdminCB(action="channels").pack(),
                ),
            ],
            [
                InlineKeyboardButton(
                    text="🎟️ ساخت کد تخفیف",
                    callback_data=AdminCB(action="create_coupon").pack(),
                ),
                InlineKeyboardButton(
                    text="💰 تغییر موجودی کاربر",
                    callback_data=AdminCB(action="adjust_balance").pack(),
                ),
            ],
            [
                InlineKeyboardButton(
                    text="🚫 بن / رفع بن کاربر",
                    callback_data=AdminCB(action="ban_user").pack(),
                ),
                InlineKeyboardButton(
                    text="📊 آمار سیستم",
                    callback_data=AdminCB(action="stats").pack(),
                ),
            ],
            [
                InlineKeyboardButton(
                    text="🛡️ گزارش امنیتی (Audit Log)",
                    callback_data=AdminCB(action="audit").pack(),
                ),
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
        else "➕ افزودن آیتم جدید Gemini"
    )
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(
                text=add_label,
                callback_data=AdminCB(action="wizard_start", extra=category.value).pack(),
            )
        ]
    ]
    for item in items:
        p = item.product
        dot = "🟢" if p.is_active else "🔴"
        label = f"{dot} {p.title[:28]} | {p.price_toman:,}ت | انبار:{item.available_stock}"
        rows.append(
            [
                InlineKeyboardButton(
                    text=label[:64],
                    callback_data=AdminCB(action="manage_prod", target_id=p.id).pack(),
                )
            ]
        )
    rows.append([InlineKeyboardButton(text="🔙 پنل مدیریت", callback_data=AdminCB(action="menu").pack())])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def admin_product_manage_keyboard(item: ProductWithStock) -> InlineKeyboardMarkup:
    p = item.product
    is_vpn = p.category == ProductCategory.VPN.value
    back_action = "manage_vpn" if is_vpn else "manage_gemini"
    toggle_label = "🔴 غیرفعال کردن محصول" if p.is_active else "🟢 فعال کردن محصول"
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(
                text="✏️ تغییر عنوان",
                callback_data=AdminCB(action="edit_prod", target_id=p.id, extra="title").pack(),
            ),
            InlineKeyboardButton(
                text="💰 بروزرسانی قیمت",
                callback_data=AdminCB(action="edit_prod", target_id=p.id, extra="price").pack(),
            ),
        ],
        [
            InlineKeyboardButton(
                text="📄 تغییر توضیحات",
                callback_data=AdminCB(action="edit_prod", target_id=p.id, extra="desc").pack(),
            ),
            InlineKeyboardButton(
                text="🚚 تغییر روش تحویل",
                callback_data=AdminCB(action="edit_mode", target_id=p.id).pack(),
            ),
        ],
    ]
    spec_row = [
        InlineKeyboardButton(
            text="⏱️ تغییر مدت (روز)",
            callback_data=AdminCB(action="edit_prod", target_id=p.id, extra="days").pack(),
        )
    ]
    if is_vpn:
        spec_row.append(
            InlineKeyboardButton(
                text="📶 تغییر حجم (گیگ)",
                callback_data=AdminCB(action="edit_prod", target_id=p.id, extra="gb").pack(),
            )
        )
    rows.append(spec_row)
    rows.append(
        [
            InlineKeyboardButton(
                text=f"➕ افزودن به انبار (موجود: {item.available_stock})",
                callback_data=AdminCB(action="add_stock_pick", target_id=p.id).pack(),
            ),
            InlineKeyboardButton(
                text="🗑️ پاکسازی انبار",
                callback_data=AdminCB(action="clear_stock", target_id=p.id).pack(),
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
            )
        ]
    )
    rows.append(
        [
            InlineKeyboardButton(text="🔙 لیست این دسته", callback_data=AdminCB(action=back_action).pack()),
            InlineKeyboardButton(text="🔐 پنل مدیریت", callback_data=AdminCB(action="menu").pack()),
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
                )
            ],
            [
                InlineKeyboardButton(
                    text="👨‍💻 فقط تحویل دستی توسط ادمین (MANUAL)",
                    callback_data=AdminCB(
                        action=action,
                        target_id=target_id,
                        extra=DeliveryMode.MANUAL.value,
                    ).pack(),
                )
            ],
            [InlineKeyboardButton(text="❌ انصراف", callback_data=NavCB(action="cancel").pack())],
        ]
    )


def admin_deposit_review_keyboard(deposit: DepositRequest) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"✅ تایید واریز #{deposit.id} ({deposit.amount:,} ت)",
                    callback_data=AdminCB(action="approve_deposit", target_id=deposit.id).pack(),
                ),
                InlineKeyboardButton(
                    text=f"❌ رد واریز #{deposit.id}",
                    callback_data=AdminCB(action="reject_deposit", target_id=deposit.id).pack(),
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
                ),
                InlineKeyboardButton(
                    text=f"↩️ لغو و بازگشت وجه #{order.id}",
                    callback_data=AdminCB(action="refund_order", target_id=order.id).pack(),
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
            )
        ]
        for i in items
    ]
    rows.append([InlineKeyboardButton(text="🔙 پنل ادمین", callback_data=AdminCB(action="menu").pack())])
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
                ),
                InlineKeyboardButton(
                    text="🗑️ حذف",
                    callback_data=AdminCB(action="remove_channel", target_id=ch.id).pack(),
                ),
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text="➕ افزودن کانال اجباری جدید",
                callback_data=AdminCB(action="add_channel").pack(),
            )
        ]
    )
    rows.append([InlineKeyboardButton(text="🔙 پنل ادمین", callback_data=AdminCB(action="menu").pack())])
    return InlineKeyboardMarkup(inline_keyboard=rows)
