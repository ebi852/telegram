"""Utility script to generate a fresh Fernet ENCRYPTION_KEY and validate `.env` before launch."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from bot.config import Settings  # noqa: E402
from bot.core.crypto import PayloadCipher  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate Fernet encryption key or validate .env")
    parser.add_argument(
        "--generate-key",
        action="store_true",
        help="Print a new cryptographically secure Fernet ENCRYPTION_KEY",
    )
    parser.add_argument(
        "--validate",
        action="store_true",
        help="Validate the .env file strictly using Pydantic Settings",
    )
    args = parser.parse_args()

    if args.generate_key or not args.validate:
        key = PayloadCipher.generate_key()
        print(f"ENCRYPTION_KEY={key}")

    if args.validate:
        try:
            settings = Settings()  # type: ignore[call-arg]
            print(
                f"OK: .env is valid (admins={len(settings.admin_ids)}, "
                f"forced_channels_seed={len(settings.parsed_forced_channels())}, "
                f"fail_closed={settings.forced_join_fail_closed})"
            )
        except Exception as exc:
            print(f"ERROR: .env validation failed:\n{exc}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
