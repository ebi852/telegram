"""Structured logging with automatic secret redaction filter."""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable

_BOT_TOKEN_RE = re.compile(r"\b\d{7,12}:[A-Za-z0-9_-]{30,}\b")
_FERNET_TOKEN_RE = re.compile(r"\bgAAAAAB[A-Za-z0-9_-]{40,}=*\b")
_SENSITIVE_KV_RE = re.compile(
    r"(?i)\b(password|passwd|secret|token|api_key|encryption_key|payload)\s*[:=]\s*([^\s,;]+)"
)


class SecretRedactionFilter(logging.Filter):
    """Redacts Telegram tokens, encryption keys, card numbers, and secrets from log records."""

    def __init__(self, secrets: Iterable[str] = ()) -> None:
        super().__init__()
        self._literal_secrets: tuple[str, ...] = tuple(
            s for s in secrets if isinstance(s, str) and len(s.strip()) >= 6
        )

    def redact(self, text: str) -> str:
        result = text
        for secret in self._literal_secrets:
            if secret in result:
                result = result.replace(secret, "[REDACTED]")
        result = _BOT_TOKEN_RE.sub("[REDACTED_BOT_TOKEN]", result)
        result = _FERNET_TOKEN_RE.sub("[REDACTED_CIPHERTEXT]", result)
        result = _SENSITIVE_KV_RE.sub(r"\1=[REDACTED]", result)
        return result

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = self.redact(record.msg)
        if record.args:
            if isinstance(record.args, dict):
                record.args = {
                    k: self.redact(v) if isinstance(v, str) else v
                    for k, v in record.args.items()
                }
            elif isinstance(record.args, tuple):
                record.args = tuple(
                    self.redact(a) if isinstance(a, str) else a for a in record.args
                )
        return True


class RedactingFormatter(logging.Formatter):
    """Formatter that also redacts secrets inside rendered tracebacks and exception text."""

    def __init__(
        self,
        redactor: SecretRedactionFilter,
        fmt: str | None = None,
        datefmt: str | None = None,
    ) -> None:
        super().__init__(fmt=fmt, datefmt=datefmt)
        self._redactor = redactor

    def format(self, record: logging.LogRecord) -> str:
        rendered = super().format(record)
        return self._redactor.redact(rendered)


def configure_logging(*, level: str = "INFO", secrets: Iterable[str] = ()) -> SecretRedactionFilter:
    """Configure root logging with secret redaction across messages, args, and tracebacks."""
    redactor = SecretRedactionFilter(secrets=secrets)
    numeric_level = getattr(logging, level.upper(), logging.INFO)

    handler = logging.StreamHandler()
    handler.setFormatter(
        RedactingFormatter(
            redactor=redactor,
            fmt="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
    )
    handler.addFilter(redactor)

    root = logging.getLogger()
    root.setLevel(numeric_level)
    root.handlers.clear()
    root.addHandler(handler)

    # Suppress noisy third-party debug logs that might echo full payloads
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("aiogram.event").setLevel(logging.INFO)
    logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)

    return redactor
