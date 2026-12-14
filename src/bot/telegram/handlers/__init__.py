"""Telegram router registration."""

from __future__ import annotations

from aiogram import Dispatcher

from bot.telegram.handlers import admin, cart, community, minigame, shop, start, wallet


def register_routers(dp: Dispatcher) -> None:
    """Attach all domain routers in deterministic priority order."""
    dp.include_router(start.router)
    dp.include_router(wallet.router)
    dp.include_router(shop.router)
    dp.include_router(cart.router)
    dp.include_router(minigame.router)
    dp.include_router(community.router)
    dp.include_router(admin.router)
