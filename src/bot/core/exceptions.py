"""Domain and security exceptions with safe user-facing messages."""

from __future__ import annotations


class BotError(Exception):
    """Base application exception with a user-safe message."""

    def __init__(self, user_message: str, internal_detail: str | None = None) -> None:
        super().__init__(internal_detail or user_message)
        self.user_message = user_message
        self.internal_detail = internal_detail or user_message


class AuthorizationError(BotError):
    """Raised when an actor attempts an unauthorized operation."""

    def __init__(
        self,
        user_message: str = "⛔ شما مجوز انجام این عملیات را ندارید.",
        internal_detail: str | None = None,
    ) -> None:
        super().__init__(user_message, internal_detail)


class BannedUserError(BotError):
    """Raised when a banned user attempts to interact with the bot."""

    def __init__(
        self,
        user_message: str = "🚫 دسترسی حساب کاربری شما به ربات مسدود شده است.",
        internal_detail: str | None = None,
    ) -> None:
        super().__init__(user_message, internal_detail)


class ValidationError(BotError):
    """Raised on invalid user or admin input."""


class NotFoundError(BotError):
    """Raised when a requested resource does not exist (or is inaccessible)."""


class InsufficientBalanceError(BotError):
    """Raised when wallet balance is lower than required purchase price."""

    def __init__(
        self,
        current_balance: int,
        required_amount: int,
        user_message: str | None = None,
    ) -> None:
        self.current_balance = current_balance
        self.required_amount = required_amount
        self.shortfall = max(0, required_amount - current_balance)
        msg = user_message or (
            f"موجودی کیف پول شما کافی نیست.\n"
            f"موجودی فعلی: {current_balance:,} تومان\n"
            f"مبلغ مورد نیاز: {required_amount:,} تومان\n"
            f"کمبود موجودی: {self.shortfall:,} تومان"
        )
        super().__init__(msg)


class OutOfStockError(BotError):
    """Raised when an auto-delivery product has no available inventory items."""


class DuplicateSubmissionError(BotError):
    """Raised on duplicate payment receipt or tracking code replay attempts."""


class StateTransitionError(BotError):
    """Raised on invalid order/deposit state transitions (e.g., double-approve)."""


class PriceChangedError(BotError):
    """Raised when product price changed between checkout preview and purchase confirmation."""

    def __init__(self, expected_price: int, actual_price: int) -> None:
        self.expected_price = expected_price
        self.actual_price = actual_price
        super().__init__(
            f"⚠️ قیمت این محصول از {expected_price:,} به {actual_price:,} تومان تغییر کرده است.\n"
            "لطفاً صفحه محصول را دوباره باز کرده و با قیمت جدید تایید کنید."
        )


class CooldownActiveError(BotError):
    """Raised when a mini-game cooldown is still active."""

    def __init__(self, remaining_seconds: int, user_message: str | None = None) -> None:
        self.remaining_seconds = max(1, remaining_seconds)
        hours, rem = divmod(self.remaining_seconds, 3600)
        minutes, seconds = divmod(rem, 60)
        msg = user_message or (
            f"⏳ زمان انتظار بازی هنوز تمام نشده است.\n"
            f"زمان باقی‌مانده: {hours:02d}:{minutes:02d}:{seconds:02d}"
        )
        super().__init__(msg)


class CouponError(BotError):
    """Raised when a discount coupon is invalid, expired, exhausted, or belongs to someone else."""


class ProfileIncompleteError(BotError):
    """Raised when a user tries to use a discount coupon before setting gender & nickname."""

    def __init__(
        self,
        user_message: str = (
            "👤 برای استفاده از کد تخفیف، ابتدا باید جنسیت (پسر یا دختر) و نیک‌نیم خود را ثبت کنید."
        ),
    ) -> None:
        super().__init__(user_message)


class RateLimitExceededError(BotError):
    """Raised when a user exceeds rate limits."""

    def __init__(self, retry_after_seconds: int = 10) -> None:
        self.retry_after_seconds = max(1, retry_after_seconds)
        super().__init__(
            f"⏱️ تعداد درخواست‌های شما بیش از حد مجاز است. لطفاً {self.retry_after_seconds} ثانیه صبر کنید."
        )


class CryptoError(BotError):
    """Raised when encrypting/decrypting protected payloads fails."""

    def __init__(
        self,
        user_message: str = "خطای داخلی در رمزگشایی اطلاعات رخ داد. لطفاً به پشتیبانی اطلاع دهید.",
        internal_detail: str | None = None,
    ) -> None:
        super().__init__(user_message, internal_detail)
