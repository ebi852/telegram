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


class ProfileStates(StatesGroup):
    waiting_nickname = State()


class AdminStates(StatesGroup):
    waiting_reject_deposit_reason = State()
    waiting_fulfill_order_payload = State()
    waiting_refund_order_reason = State()
    waiting_add_stock_payloads = State()
    waiting_new_product_data = State()
    wizard_title = State()
    wizard_description = State()
    wizard_price = State()
    wizard_days = State()
    wizard_traffic = State()
    waiting_edit_product_value = State()
    waiting_add_channel_data = State()
    waiting_balance_adjust_data = State()
    waiting_ban_user_data = State()
    waiting_create_coupon_data = State()
