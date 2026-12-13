"""Unit tests for validators, Fernet cryptography, and secret log redaction."""

from __future__ import annotations

import logging

import pytest

from bot.core.crypto import PayloadCipher
from bot.core.exceptions import CryptoError, ValidationError
from bot.core.logging_setup import SecretRedactionFilter
from bot.core.validators import (
    escape_html,
    mask_card_number,
    normalize_digits,
    parse_positive_int,
    parse_signed_int,
    validate_chat_identifier,
    validate_coupon_code,
    validate_invite_link,
    validate_receipt_file,
    validate_text,
    validate_tracking_code,
)


def test_persian_and_arabic_digit_normalization() -> None:
    assert normalize_digits("۱۲۳۴۵۶۷۸۹۰") == "1234567890"
    assert normalize_digits("٠١٢٣٤٥٦٧٨٩") == "0123456789"
    assert parse_positive_int("۱۵۰٬۰۰۰ تومان", min_value=10_000, max_value=500_000) == 150_000


@pytest.mark.parametrize(
    "bad_input",
    ["", "-50000", "0", "12.5", "1e5", "abc", "50000; DROP TABLE users", "999999999999999"],
)
def test_parse_positive_int_rejects_invalid_values(bad_input: str) -> None:
    with pytest.raises(ValidationError):
        parse_positive_int(bad_input, min_value=1_000, max_value=10_000_000)


def test_parse_signed_int_bounds() -> None:
    assert parse_signed_int("+۵۰,۰۰۰") == 50_000
    assert parse_signed_int("-25000") == -25_000
    with pytest.raises(ValidationError):
        parse_signed_int("0")


def test_tracking_and_coupon_validation() -> None:
    assert validate_tracking_code(" ۱۲۳۴-ab_99 ") == "1234-AB_99"
    assert validate_coupon_code(" win-a1b2 ") == "WIN-A1B2"
    for bad in ["12", "bad code!", "<script>", "';--"]:
        with pytest.raises(ValidationError):
            validate_tracking_code(bad)
        with pytest.raises(ValidationError):
            validate_coupon_code(bad)


def test_channel_and_invite_link_validation() -> None:
    assert validate_chat_identifier("@MyValid_Channel1") == "@MyValid_Channel1"
    assert validate_chat_identifier("-1001234567890") == "-1001234567890"
    for bad_chat in ["MyChannel", "123456789", "@ab", "@bad chan", "-100abc"]:
        with pytest.raises(ValidationError):
            validate_chat_identifier(bad_chat)

    assert validate_invite_link("https://t.me/mychannel") == "https://t.me/mychannel"
    assert validate_invite_link("https://t.me/+AbCdEf123456") == "https://t.me/+AbCdEf123456"
    assert validate_invite_link("tg://join?invite=AbCd1234") == "tg://join?invite=AbCd1234"
    for bad_link in [
        "javascript:alert(1)",
        "https://evil.example.com/t.me/fake",
        "http://t.me/insecure",
        "ftp://t.me/channel",
    ]:
        with pytest.raises(ValidationError):
            validate_invite_link(bad_link)


def test_receipt_file_validation() -> None:
    validate_receipt_file(is_photo=True, mime_type="image/jpeg", file_size=50_000, max_size_bytes=1_000_000)
    validate_receipt_file(is_photo=False, mime_type="image/png", file_size=100_000, max_size_bytes=1_000_000)

    with pytest.raises(ValidationError):
        validate_receipt_file(is_photo=False, mime_type="application/x-msdownload", file_size=1024, max_size_bytes=1_000_000)
    with pytest.raises(ValidationError):
        validate_receipt_file(is_photo=False, mime_type="text/html", file_size=1024, max_size_bytes=1_000_000)
    with pytest.raises(ValidationError):
        validate_receipt_file(is_photo=True, mime_type="image/jpeg", file_size=2_000_000, max_size_bytes=1_000_000)
    with pytest.raises(ValidationError):
        validate_receipt_file(is_photo=True, mime_type="image/jpeg", file_size=0, max_size_bytes=1_000_000)


def test_html_escape_and_control_char_sanitization() -> None:
    escaped = escape_html('<script>alert("xss")</script> & <b>bold</b>')
    assert "<script>" not in escaped
    assert "&lt;script&gt;" in escaped
    cleaned = validate_text("hello\x00world\x07!", min_len=1, max_len=50)
    assert "\x00" not in cleaned
    assert "\x07" not in cleaned
    assert mask_card_number("6037-9975-1234-5678") == "6037****5678"


def test_fernet_encryption_decryption_and_tamper_detection() -> None:
    key1 = PayloadCipher.generate_key()
    key2 = PayloadCipher.generate_key()
    cipher1 = PayloadCipher(key1)
    cipher2 = PayloadCipher(key2)

    secret = "vless://uuid-1234@vpn.example.com:443?security=reality#VIP"
    token = cipher1.encrypt(secret)
    assert secret not in token
    assert cipher1.decrypt(token) == secret

    # Wrong key must fail
    with pytest.raises(CryptoError):
        cipher2.decrypt(token)

    # Tampered ciphertext must fail MAC verification
    tampered = token[:-4] + ("AAAA" if not token.endswith("AAAA") else "BBBB")
    with pytest.raises(CryptoError):
        cipher1.decrypt(tampered)

    # Invalid key initialization fails safely
    with pytest.raises(CryptoError):
        PayloadCipher("not-a-valid-fernet-key")


def test_secret_redaction_filter_masks_all_sensitive_patterns() -> None:
    bot_tok = "123456789:ABCdefGHIjklMNOpqrsTUVwxyz1234567890"
    fernet_key = PayloadCipher.generate_key()
    card = "6037-9975-1111-2222"
    cipher = PayloadCipher(fernet_key)
    ciphertext = cipher.encrypt("super-secret-gemini-account")

    f = SecretRedactionFilter(secrets=(bot_tok, fernet_key, card))
    record = logging.LogRecord(
        name="test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="tok=%s key=%s card=%s ct=%s password=MySecretPass",
        args=(bot_tok, fernet_key, card, ciphertext),
        exc_info=None,
    )
    assert f.filter(record) is True
    formatted = record.getMessage()
    assert bot_tok not in formatted
    assert fernet_key not in formatted
    assert card not in formatted
    assert ciphertext not in formatted
    assert "MySecretPass" not in formatted
    assert "[REDACTED]" in formatted
