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
    waiting_buyer_email = State()


class ProfileStates(StatesGroup):
    waiting_nickname = State()


class CartStates(StatesGroup):
    waiting_coupon = State()
    waiting_buyer_email = State()


class TicketStates(StatesGroup):
    waiting_subject = State()
    waiting_body = State()
    waiting_reply = State()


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
    waiting_broadcast_text = State()
    waiting_add_trial_payloads = State()
    waiting_ticket_reply = State()
    waiting_inspect_user_query = State()
