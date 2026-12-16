"""Strongly-typed aiogram CallbackData schemas preventing raw callback string tampering."""

from __future__ import annotations

from aiogram.filters.callback_data import CallbackData


class NavCB(CallbackData, prefix="nav"):
    action: str  # home, vpn, premium, gemini, wallet, orders, minigames, support, coupons, cancel, recheck_join


class ProductCB(CallbackData, prefix="prod"):
    action: str  # view, buy, apply_coupon, remove_coupon, add_note
    product_id: int
    expected_price: int = 0


class OrderCB(CallbackData, prefix="ord"):
    action: str  # view
    order_id: int


class DepositCB(CallbackData, prefix="dep"):
    action: str  # start, quick
    amount: int = 0


class GameCB(CallbackData, prefix="game"):
    action: str  # menu, wheel, dice


class ProfileCB(CallbackData, prefix="prof"):
    action: str  # edit_gender, edit_nickname, pick_gender
    value: str = ""  # MALE, FEMALE


class CartCB(CallbackData, prefix="cart"):
    action: str  # view, add, inc, dec, clear, apply_coupon, remove_coupon, checkout
    product_id: int = 0
    expected_price: int = 0


class TicketCB(CallbackData, prefix="tkt"):
    action: str  # menu, new, view, reply, close
    ticket_id: int = 0


class CommunityCB(CallbackData, prefix="com"):
    action: str  # referral, trial_menu, claim_trial


class AdminCB(CallbackData, prefix="adm"):
    action: str
    target_id: int = 0
    extra: str = ""
