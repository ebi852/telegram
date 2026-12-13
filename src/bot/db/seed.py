"""Initial sample product & forced channel seeding (idempotent, only on empty tables)."""

from __future__ import annotations

from sqlalchemy import func, select

from bot.config import Settings
from bot.db.engine import DatabaseManager
from bot.db.models import DeliveryMode, ForcedChannel, Product, ProductCategory


async def seed_initial_data(db: DatabaseManager, settings: Settings) -> None:
    """Seed initial forced channels from .env and optional sample VPN & Gemini products."""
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
                        delivery_mode=DeliveryMode.AUTO_OR_MANUAL.value,
                        is_active=True,
                        sort_order=30,
                    ),
                    Product(
                        category=ProductCategory.GEMINI.value,
                        title="اشتراک Gemini Advanced (یک‌ماهه - آماده تحویل)",
                        description="تحویل خودکار در صورت وجود موجودی در انبار، و در غیر این صورت تحویل دستی توسط ادمین",
                        price_toman=350_000,
                        duration_days=30,
                        traffic_gb=None,
                        delivery_mode=DeliveryMode.AUTO_OR_MANUAL.value,
                        is_active=True,
                        sort_order=10,
                    ),
                    Product(
                        category=ProductCategory.GEMINI.value,
                        title="فعالسازی اشتراک Gemini روی ایمیل شخصی (تحویل دستی)",
                        description="پس از ثبت سفارش، ادمین مراحل فعالسازی را از طریق ربات تحویل می‌دهد",
                        price_toman=480_000,
                        duration_days=30,
                        traffic_gb=None,
                        delivery_mode=DeliveryMode.MANUAL.value,
                        is_active=True,
                        sort_order=20,
                    ),
                ]
                session.add_all(samples)
