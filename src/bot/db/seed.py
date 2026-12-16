"""Initial sample product & forced channel seeding (idempotent, VPN + Premium Accounts pack)."""

from __future__ import annotations

from sqlalchemy import func, select

from bot.config import Settings
from bot.db.engine import DatabaseManager
from bot.db.models import DeliveryMode, ForcedChannel, Product, ProductCategory

DEFAULT_PREMIUM_PACK: tuple[dict[str, object], ...] = (
    {
        "title": "اشتراک Gemini Pro (یک‌ماهه — روی ایمیل شما)",
        "description": "فعالسازی اختصاصی اشتراک جمنای پرو (Gemini Pro) روی ایمیل شخصی شما با پشتیبانی کامل",
        "price_toman": 390_000,
        "duration_days": 30,
        "manual_stock": 15,
        "delivery_mode": DeliveryMode.MANUAL.value,
        "sort_order": 10,
    },
    {
        "title": "اشتراک ChatGPT Plus (یک‌ماهه — روی ایمیل شما)",
        "description": "فعالسازی قانونی و اختصاصی چت جی‌پی‌تی پلاس روی ایمیل شخصی شما با پشتیبانی کامل",
        "price_toman": 490_000,
        "duration_days": 30,
        "manual_stock": 15,
        "delivery_mode": DeliveryMode.MANUAL.value,
        "sort_order": 20,
    },
    {
        "title": "اشتراک Canva Pro (یک‌ماهه — روی ایمیل شما)",
        "description": "فعالسازی اکانت کانوا پرو با دسترسی کامل به قالب‌ها، فونت‌ها و ابزارهای هوش مصنوعی روی ایمیل شما",
        "price_toman": 120_000,
        "duration_days": 30,
        "manual_stock": 25,
        "delivery_mode": DeliveryMode.MANUAL.value,
        "sort_order": 30,
    },
    {
        "title": "اشتراک Muse (یک‌ماهه — روی ایمیل شما)",
        "description": "فعالسازی اختصاصی اشتراک Muse روی ایمیل شخصی شما با تحویل سریع توسط ادمین",
        "price_toman": 320_000,
        "duration_days": 30,
        "manual_stock": 10,
        "delivery_mode": DeliveryMode.MANUAL.value,
        "sort_order": 40,
    },
    {
        "title": "اشتراک Grok / SuperGrok (یک‌ماهه — روی ایمیل شما)",
        "description": "فعالسازی اشتراک گراک (SuperGrok) با دسترسی کامل به مدل‌های جدید روی ایمیل شما",
        "price_toman": 550_000,
        "duration_days": 30,
        "manual_stock": 10,
        "delivery_mode": DeliveryMode.MANUAL.value,
        "sort_order": 50,
    },
)


async def seed_initial_data(db: DatabaseManager, settings: Settings) -> None:
    """Seed initial forced channels from .env and optional sample VPN & Premium products."""
    channels = settings.parsed_forced_channels()

    async with db.write_transaction() as session:
        # 1. Upsert any forced channels configured via FORCED_CHANNELS_JSON
        for ch in channels:
            existing = await session.scalar(
                select(ForcedChannel).where(ForcedChannel.chat_id == ch.chat_id)
            )
            if existing is None:
                session.add(
                    ForcedChannel(
                        chat_id=ch.chat_id,
                        title=ch.title,
                        invite_link=ch.invite_link,
                        is_active=True,
                        added_by=settings.admin_ids[0] if settings.admin_ids else None,
                    )
                )

        # 2. Seed sample products only if products table is completely empty
        if settings.seed_sample_products:
            product_count = await session.scalar(select(func.count(Product.id)))
            if product_count == 0:
                samples = [
                    Product(
                        category=ProductCategory.VPN.value,
                        title="VPN یک‌ماهه — ۳۰ گیگابایت",
                        description="سرویس پرسرعت اختصاصی | تحویل خودکار از انبار یا ارسال سریع توسط ادمین",
                        price_toman=95_000,
                        duration_days=30,
                        traffic_gb=30,
                        manual_stock=20,
                        delivery_mode=DeliveryMode.AUTO_OR_MANUAL.value,
                        is_active=True,
                        sort_order=10,
                    ),
                    Product(
                        category=ProductCategory.VPN.value,
                        title="VPN یک‌ماهه — ۶۰ گیگابایت",
                        description="مناسب مصرف روزانه، استریم و تماس تصویری بدون قطعی",
                        price_toman=165_000,
                        duration_days=30,
                        traffic_gb=60,
                        manual_stock=20,
                        delivery_mode=DeliveryMode.AUTO_OR_MANUAL.value,
                        is_active=True,
                        sort_order=20,
                    ),
                    Product(
                        category=ProductCategory.VPN.value,
                        title="VPN سه‌ماهه — ۱۵۰ گیگابایت",
                        description="پکیج اقتصادی سه‌ماهه با پایداری بالا",
                        price_toman=390_000,
                        duration_days=90,
                        traffic_gb=150,
                        manual_stock=10,
                        delivery_mode=DeliveryMode.AUTO_OR_MANUAL.value,
                        is_active=True,
                        sort_order=30,
                    ),
                ]
                for item in DEFAULT_PREMIUM_PACK:
                    samples.append(
                        Product(
                            category=ProductCategory.PREMIUM.value,
                            title=str(item["title"]),
                            description=str(item["description"]),
                            price_toman=int(item["price_toman"]),
                            duration_days=int(item["duration_days"]),
                            traffic_gb=None,
                            manual_stock=int(item["manual_stock"]),
                            delivery_mode=str(item["delivery_mode"]),
                            is_active=True,
                            sort_order=int(item["sort_order"]),
                        )
                    )
                session.add_all(samples)
