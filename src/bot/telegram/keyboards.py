"""Clean Persian inline keyboards for users and administrators."""

from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from bot.db.models import DepositRequest, ForcedChannel, Order, OrderStatus, ProductCategory
from bot.services.shop_service import CheckoutPreview, ProductWithStock
from bot.telegram.callbacks import AdminCB, DepositCB, GameCB, NavCB, OrderCB, ProductCB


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
                    text="➕ افزودن موجودی انبار (VPN/Gemini)",
                    callback_data=AdminCB(action="stock_products").pack(),
                ),
                InlineKeyboardButton(
                    text="🛍️ افزودن محصول جدید",
                    callback_data=AdminCB(action="new_product").pack(),
                ),
            ],
            [
                InlineKeyboardButton(
                    text="📢 مدیریت کانال‌های جوین اجباری",
                    callback_data=AdminCB(action="channels").pack(),
                ),
                InlineKeyboardButton(
                    text="🎟️ ساخت کد تخفیف",
                    callback_data=AdminCB(action="create_coupon").pack(),
                ),
            ],
            [
                InlineKeyboardButton(
                    text="💰 تغییر موجودی کاربر",
                    callback_data=AdminCB(action="adjust_balance").pack(),
                ),
                InlineKeyboardButton(
                    text="🚫 بن / رفع بن کاربر",
                    callback_data=AdminCB(action="ban_user").pack(),
                ),
            ],
            [
                InlineKeyboardButton(
                    text="📊 آمار سیستم",
                    callback_data=AdminCB(action="stats").pack(),
                ),
                InlineKeyboardButton(
                    text="🛡️ گزارش امنیتی (Audit Log)",
                    callback_data=AdminCB(action="audit").pack(),
                ),
            ],
            [
                InlineKeyboardButton(
                    text="🏠 بازگشت به منوی اصلی",
                    callback_data=NavCB(action="home").pack(),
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
