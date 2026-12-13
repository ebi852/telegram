"""Typed dependency container holding shared database, crypto, rate limiters, and services."""

from __future__ import annotations

from dataclasses import dataclass

from bot.config import Settings
from bot.core.crypto import PayloadCipher
from bot.core.rate_limiter import SlidingWindowRateLimiter
from bot.db.engine import DatabaseManager
from bot.services.audit_service import AuditService
from bot.services.channel_service import ChannelService
from bot.services.coupon_service import CouponService
from bot.services.minigame_service import MiniGameService
from bot.services.shop_service import ShopService
from bot.services.user_service import UserService
from bot.services.wallet_service import WalletService


@dataclass(slots=True)
class ServiceContainer:
    settings: Settings
    db: DatabaseManager
    cipher: PayloadCipher
    global_rate_limiter: SlidingWindowRateLimiter
    sensitive_rate_limiter: SlidingWindowRateLimiter
    users: UserService
    wallet: WalletService
    coupons: CouponService
    shop: ShopService
    minigames: MiniGameService
    channels: ChannelService
    audit: AuditService

    @classmethod
    def build(cls, settings: Settings, *, db: DatabaseManager | None = None) -> ServiceContainer:
        manager = db or DatabaseManager(settings.database_url)
        cipher = PayloadCipher(settings.encryption_key.get_secret_value())
        return cls(
            settings=settings,
            db=manager,
            cipher=cipher,
            global_rate_limiter=SlidingWindowRateLimiter(
                max_requests=settings.rate_limit_max_requests,
                window_seconds=settings.rate_limit_window_seconds,
            ),
            sensitive_rate_limiter=SlidingWindowRateLimiter(
                max_requests=settings.sensitive_rate_limit_max,
                window_seconds=settings.sensitive_rate_limit_window_seconds,
            ),
            users=UserService(manager, settings),
            wallet=WalletService(manager, settings),
            coupons=CouponService(manager, settings),
            shop=ShopService(manager, settings, cipher),
            minigames=MiniGameService(manager, settings),
            channels=ChannelService(manager, settings),
            audit=AuditService(manager, settings),
        )
