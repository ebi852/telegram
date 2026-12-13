"""FSM state groups for multi-step user and admin workflows."""

from __future__ import annotations

from aiogram.fsm.state import State, StatesGroup


class DepositStates(StatesGroup):
    waiting_amount = State()
    waiting_receipt = State()
    waiting_tracking_code = State()


class CheckoutStates(StatesGroup):
    waiting_coupon = State()
    waiting_customer_note = State()


class AdminStates(StatesGroup):
    waiting_reject_deposit_reason = State()
    waiting_fulfill_order_payload = State()
    waiting_refund_order_reason = State()
    waiting_add_stock_payloads = State()
    waiting_new_product_data = State()
    waiting_add_channel_data = State()
    waiting_balance_adjust_data = State()
    waiting_ban_user_data = State()
    waiting_create_coupon_data = State()
