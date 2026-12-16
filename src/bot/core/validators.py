"""Strict input validation, sanitization, digit normalization, and formatting helpers."""

from __future__ import annotations

import html
import re
from datetime import UTC, datetime

from bot.core.exceptions import ValidationError

_PERSIAN_ARABIC_DIGIT_MAP = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_SINGLE_LINE_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_TRACKING_CODE_RE = re.compile(r"^[A-Za-z0-9_-]{4,64}$")
_COUPON_CODE_RE = re.compile(r"^[A-Z0-9_-]{4,32}$")
_CHANNEL_USERNAME_RE = re.compile(r"^@[A-Za-z][A-Za-z0-9_]{3,31}$")
_CHANNEL_ID_RE = re.compile(r"^-100\d{5,18}$|^-\d{5,18}$")
_EMAIL_RE = re.compile(
    r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$"
)
_INVITE_LINK_RE = re.compile(r"^(?:https://t\.me/[A-Za-z0-9_+/=-]{3,128}|tg://join\?invite=[A-Za-z0-9_-]{4,64})$")
_CARD_NUMBER_STRIP_RE = re.compile(r"[\s-]+")

ALLOWED_RECEIPT_MIME_TYPES = frozenset({"image/jpeg", "image/png", "image/webp"})
ALLOWED_RECEIPT_EXTENSIONS = frozenset({".jpg", ".jpeg", ".png", ".webp"})


def normalize_digits(text: str) -> str:
    """Convert Persian and Arabic-Indic numerals to standard ASCII digits."""
    return text.translate(_PERSIAN_ARABIC_DIGIT_MAP)


def escape_html(text: str | int | None) -> str:
    """Escape untrusted strings for safe rendering in Telegram ParseMode.HTML."""
    if text is None:
        return ""
    return html.escape(str(text), quote=True)


def format_toman(amount: int) -> str:
    """Format an integer amount in Tomans with thousand separators."""
    return f"{amount:,} تومان"


def format_remaining_timer(
    target_dt: datetime | None,
    *,
    now: datetime | None = None,
) -> str | None:
    """Format a UTC target datetime into a readable Persian countdown timer string."""
    if target_dt is None:
        return None
    current = now or datetime.now(UTC)
    target = target_dt.replace(tzinfo=UTC) if target_dt.tzinfo is None else target_dt.astimezone(UTC)
    total_sec = int((target - current).total_seconds())
    if total_sec <= 0:
        return "منقضی شده"
    days, rem = divmod(total_sec, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, seconds = divmod(rem, 60)
    parts: list[str] = []
    if days > 0:
        parts.append(f"{days} روز")
    if hours > 0:
        parts.append(f"{hours} ساعت")
    if minutes > 0 and days == 0:
        parts.append(f"{minutes} دقیقه")
    if not parts:
        parts.append(f"{max(1, seconds)} ثانیه")
    return " و ".join(parts)


def parse_positive_int(
    raw: str,
    *,
    min_value: int = 1,
    max_value: int = 1_000_000_000,
    field_name: str = "مقدار",
) -> int:
    """Strictly parse a positive integer (supports Persian/Arabic digits and thousand commas)."""
    if not isinstance(raw, str):
        raise ValidationError(f"{field_name} نامعتبر است.")
    cleaned = normalize_digits(raw).strip()
    cleaned = (
        cleaned.replace("تومان", "")
        .replace("ریال", "")
        .replace(",", "")
        .replace("،", "")
        .replace("٬", "")
        .replace("_", "")
        .replace(" ", "")
    )
    if not cleaned or not cleaned.isascii() or not cleaned.isdigit():
        raise ValidationError(f"❌ {field_name} باید فقط شامل عدد صحیح مثبت باشد.")
    value = int(cleaned)
    if value < min_value or value > max_value:
        raise ValidationError(
            f"❌ {field_name} باید بین {min_value:,} تا {max_value:,} باشد."
        )
    return value


def parse_non_negative_int(
    raw: str,
    *,
    max_value: int = 1_000_000_000,
    field_name: str = "مقدار",
) -> int:
    """Strictly parse a non-negative ASCII integer (supports Persian/Arabic numerals, blocks unicode superscripts)."""
    if not isinstance(raw, str):
        raise ValidationError(f"{field_name} نامعتبر است.")
    cleaned = normalize_digits(raw).strip()
    cleaned = (
        cleaned.replace(",", "")
        .replace("،", "")
        .replace("٬", "")
        .replace("_", "")
        .replace(" ", "")
    )
    if not cleaned or not cleaned.isascii() or not cleaned.isdigit():
        raise ValidationError(f"❌ {field_name} باید یک عدد صحیح نامنفی (۰ یا بیشتر) باشد.")
    value = int(cleaned)
    if value > max_value:
        raise ValidationError(f"❌ {field_name} نمی‌تواند بیشتر از {max_value:,} باشد.")
    return value


def parse_signed_int(
    raw: str,
    *,
    min_value: int = -1_000_000_000,
    max_value: int = 1_000_000_000,
    allow_zero: bool = False,
    field_name: str = "مبلغ",
) -> int:
    """Parse a signed integer (e.g., admin manual wallet adjustment)."""
    if not isinstance(raw, str):
        raise ValidationError(f"{field_name} نامعتبر است.")
    cleaned = normalize_digits(raw).strip()
    cleaned = (
        cleaned.replace("تومان", "")
        .replace(",", "")
        .replace("،", "")
        .replace("٬", "")
        .replace("_", "")
        .replace(" ", "")
    )
    if not re.fullmatch(r"[+-]?\d+", cleaned):
        raise ValidationError(f"❌ {field_name} باید یک عدد صحیح معتبر باشد (مثلاً 50000 یا -50000).")
    value = int(cleaned)
    if not allow_zero and value == 0:
        raise ValidationError(f"❌ {field_name} نمی‌تواند صفر باشد.")
    if value < min_value or value > max_value:
        raise ValidationError(
            f"❌ {field_name} باید بین {min_value:,} تا {max_value:,} باشد."
        )
    return value


def validate_tracking_code(raw: str) -> str:
    """Validate and normalize a bank payment tracking/reference code."""
    if not isinstance(raw, str):
        raise ValidationError("❌ کد پیگیری نامعتبر است.")
    normalized = normalize_digits(raw).strip().replace(" ", "")
    if not _TRACKING_CODE_RE.fullmatch(normalized):
        raise ValidationError(
            "❌ کد پیگیری باید بین ۴ تا ۶۴ کاراکتر و فقط شامل حروف انگلیسی، اعداد، - یا _ باشد."
        )
    return normalized.upper()


def validate_coupon_code(raw: str) -> str:
    """Validate and normalize a discount coupon code."""
    if not isinstance(raw, str):
        raise ValidationError("❌ کد تخفیف نامعتبر است.")
    normalized = normalize_digits(raw).strip().upper()
    if not _COUPON_CODE_RE.fullmatch(normalized):
        raise ValidationError(
            "❌ فرمت کد تخفیف نامعتبر است (۴ تا ۳۲ کاراکتر، فقط حروف انگلیسی، عدد، - و _)."
        )
    return normalized


def validate_text(
    raw: str,
    *,
    min_len: int = 1,
    max_len: int = 1000,
    allow_newlines: bool = True,
    field_name: str = "متن",
) -> str:
    """Sanitize control characters and enforce text length limits."""
    if not isinstance(raw, str):
        raise ValidationError(f"❌ {field_name} نامعتبر است.")
    pattern = _CONTROL_CHARS_RE if allow_newlines else _SINGLE_LINE_CONTROL_RE
    cleaned = pattern.sub("", raw).strip()
    if len(cleaned) < min_len:
        raise ValidationError(f"❌ {field_name} خیلی کوتاه است (حداقل {min_len} کاراکتر).")
    if len(cleaned) > max_len:
        raise ValidationError(f"❌ {field_name} بیش از حد مجاز است (حداکثر {max_len} کاراکتر).")
    return cleaned


def validate_email(raw: str) -> str:
    """Strictly validate and normalize a buyer email address (blocks spaces, control chars, and malformed domains)."""
    if not isinstance(raw, str):
        raise ValidationError("❌ فرمت ایمیل نامعتبر است.")
    cleaned = raw.strip().lower()
    if len(cleaned) < 6 or len(cleaned) > 120 or not cleaned.isascii():
        raise ValidationError(
            "❌ فرمت ایمیل نامعتبر است. لطفاً یک ایمیل معتبر وارد کنید (مثلاً: example@gmail.com)."
        )
    if ".." in cleaned or not _EMAIL_RE.fullmatch(cleaned):
        raise ValidationError(
            "❌ فرمت ایمیل نامعتبر است. لطفاً یک ایمیل معتبر وارد کنید (مثلاً: example@gmail.com)."
        )
    local_part, domain = cleaned.split("@", 1)
    if local_part.startswith(".") or local_part.endswith("."):
        raise ValidationError("❌ فرمت ایمیل نامعتبر است.")
    tld = domain.rsplit(".", 1)[-1]
    if len(tld) < 2 or not tld.isalpha():
        raise ValidationError("❌ دامنه ایمیل نامعتبر است (مثلاً gmail.com).")
    return cleaned


def validate_nickname(raw: str) -> str:
    """Validate a user's self-chosen display nickname (2..32 chars, single-line, safe)."""
    cleaned = validate_text(
        raw,
        min_len=2,
        max_len=32,
        allow_newlines=False,
        field_name="نیک‌نیم",
    )
    if not any(ch.isalnum() for ch in cleaned):
        raise ValidationError("❌ نیک‌نیم باید حداقل شامل حروف یا عدد معتبر باشد.")
    return cleaned


def validate_chat_identifier(raw: str) -> str:
    """Validate Telegram channel username (@channel) or numeric channel ID (-100...)."""
    if not isinstance(raw, str):
        raise ValidationError("❌ شناسه کانال نامعتبر است.")
    cleaned = normalize_digits(raw).strip()
    if _CHANNEL_USERNAME_RE.fullmatch(cleaned) or _CHANNEL_ID_RE.fullmatch(cleaned):
        return cleaned
    raise ValidationError(
        "❌ شناسه کانال باید به‌صورت @ChannelUsername یا شناسه عددی منفی (مثل -1001234567890) باشد."
    )


def validate_invite_link(raw: str) -> str:
    """Allow only official Telegram invite/channel links (blocks phishing/JS URIs)."""
    if not isinstance(raw, str):
        raise ValidationError("❌ لینک کانال نامعتبر است.")
    cleaned = raw.strip()
    if not _INVITE_LINK_RE.fullmatch(cleaned):
        raise ValidationError(
            "❌ لینک کانال باید معتبر و با پیشوند https://t.me/ یا tg://join?invite= باشد."
        )
    return cleaned


def validate_receipt_file(
    *,
    is_photo: bool,
    mime_type: str | None,
    file_size: int | None,
    max_size_bytes: int,
    file_name: str | None = None,
) -> None:
    """Ensure uploaded deposit receipt is a legitimate image within size bounds."""
    if not is_photo:
        if not mime_type or mime_type.lower() not in ALLOWED_RECEIPT_MIME_TYPES:
            raise ValidationError(
                "❌ فقط تصویر رسید (JPG، PNG یا WEBP) قابل قبول است. ارسال فایل‌های دیگر مجاز نیست."
            )
        if file_name:
            lower_name = file_name.strip().lower()
            if "." in lower_name:
                ext = "." + lower_name.rsplit(".", 1)[-1]
                if ext not in ALLOWED_RECEIPT_EXTENSIONS:
                    raise ValidationError(
                        "❌ پسوند فایل رسید مجاز نیست. فقط فایل‌های تصویری JPG، PNG یا WEBP پذیرفته می‌شوند."
                    )
    if file_size is not None and file_size <= 0:
        raise ValidationError("❌ فایل ارسال‌شده خالی یا خراب است.")
    if file_size is not None and file_size > max_size_bytes:
        max_mb = max_size_bytes / (1024 * 1024)
        raise ValidationError(f"❌ حجم فایل رسید نباید بیشتر از {max_mb:.1f} مگابایت باشد.")


def mask_card_number(card_number: str) -> str:
    """Mask middle digits of a card number for safe logging."""
    digits = _CARD_NUMBER_STRIP_RE.sub("", normalize_digits(card_number))
    if len(digits) < 10:
        return "****"
    return f"{digits[:4]}****{digits[-4:]}"
