"""Authenticated symmetric encryption (Fernet: AES-128-CBC + HMAC-SHA256) for sensitive payloads."""

from __future__ import annotations

import hashlib

from cryptography.fernet import Fernet, InvalidToken

from bot.core.exceptions import CryptoError


class PayloadCipher:
    """Encrypts and decrypts VPN configs, Gemini credentials, and order delivery payloads."""

    def __init__(self, key: str) -> None:
        try:
            key_bytes = key.strip().encode("ascii")
            self._fernet = Fernet(key_bytes)
        except Exception as exc:
            raise CryptoError(
                user_message="کلید رمزنگاری سیستم نامعتبر است.",
                internal_detail="Invalid Fernet ENCRYPTION_KEY format",
            ) from exc

    @staticmethod
    def generate_key() -> str:
        """Generate a cryptographically secure URL-safe base64 Fernet key."""
        return Fernet.generate_key().decode("ascii")

    @staticmethod
    def hash_payload(plaintext: str) -> str:
        """Compute deterministic SHA-256 digest of normalized payload for safe deduplication."""
        normalized = plaintext.strip().encode("utf-8")
        return hashlib.sha256(normalized).hexdigest()

    def encrypt(self, plaintext: str) -> str:
        """Encrypt UTF-8 plaintext into an authenticated Fernet token string."""
        if not isinstance(plaintext, str) or not plaintext:
            raise CryptoError(
                user_message="محتوای قابل رمزنگاری خالی است.",
                internal_detail="Attempted to encrypt empty payload",
            )
        try:
            return self._fernet.encrypt(plaintext.encode("utf-8")).decode("ascii")
        except Exception as exc:
            raise CryptoError(internal_detail=f"Encryption failed: {type(exc).__name__}") from exc

    def decrypt(self, token: str) -> str:
        """Verify MAC and decrypt a Fernet token back into UTF-8 plaintext."""
        if not isinstance(token, str) or not token:
            raise CryptoError(internal_detail="Attempted to decrypt empty token")
        try:
            return self._fernet.decrypt(token.encode("ascii")).decode("utf-8")
        except InvalidToken as exc:
            raise CryptoError(
                internal_detail="Decryption failed: invalid key or tampered ciphertext"
            ) from exc
        except Exception as exc:
            raise CryptoError(internal_detail=f"Decryption failed: {type(exc).__name__}") from exc
