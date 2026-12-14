"""Excel-friendly UTF-8 BOM CSV export service with OWASP CSV Formula Injection protection."""

from __future__ import annotations

import asyncio
import csv
import io
import sqlite3
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from sqlalchemy import func, select

from bot.config import Settings
from bot.core.exceptions import AuthorizationError, ValidationError
from bot.db.engine import DatabaseManager
from bot.db.models import (
    CartItem,
    DepositRequest,
    Order,
    Product,
    User,
    UserGender,
    WalletTransaction,
    utcnow,
)
from bot.services.audit_service import record_audit

_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r", "|")


def sanitize_csv_cell(value: object) -> str:
    """Neutralize spreadsheet formula injection (CWE-1236) while keeping numeric values clean."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "بله" if value else "خیر"
    if isinstance(value, (int, float)):
        return str(value)
    text = str(value).replace("\x00", "")
    stripped = text.lstrip()
    if stripped and stripped[0] in _CSV_FORMULA_PREFIXES:
        return "'" + text
    return text


def _gender_persian(gender: str | None) -> str:
    if gender == UserGender.MALE.value:
        return "پسر"
    if gender == UserGender.FEMALE.value:
        return "دختر"
    return "نامشخص"


def _fmt_dt(dt: datetime | None) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S") if dt else ""


@dataclass(slots=True)
class CsvReport:
    filename: str
    content_bytes: bytes
    row_count: int


@dataclass(slots=True)
class DbBackupReport:
    filename: str
    content_bytes: bytes
    size_bytes: int


class ExportService:
    """Admin-only CSV report generator for orders/customers, active carts, and user profiles."""

    def __init__(self, db: DatabaseManager, settings: Settings) -> None:
        self.db = db
        self.settings = settings

    @staticmethod
    def _build_csv_bytes(headers: list[str], rows: list[list[object]]) -> bytes:
        buf = io.StringIO()
        writer = csv.writer(buf, lineterminator="\r\n")
        writer.writerow(headers)
        for row in rows:
            writer.writerow([sanitize_csv_cell(cell) for cell in row])
        # UTF-8 with BOM ensures Persian columns open cleanly in Microsoft Excel
        return ("\ufeff" + buf.getvalue()).encode("utf-8")

    async def export_orders_csv(self, *, admin_id: int) -> CsvReport:
        """Export all purchases joined with customer gender, nickname, full_name, and cart batch."""
        if not self.settings.is_admin(admin_id):
            raise AuthorizationError()

        async with self.db.session() as session:
            result = (
                await session.execute(
                    select(Order, User)
                    .join(User, Order.user_id == User.id)
                    .order_by(Order.id.desc())
                )
            ).all()

        headers = [
            "order_id",
            "cart_batch_id",
            "created_at_utc",
            "user_id",
            "username",
            "full_name",
            "nickname",
            "gender",
            "referred_by",
            "category",
            "product_title",
            "unit_price_toman",
            "discount_amount",
            "final_price_toman",
            "delivery_mode",
            "order_status",
            "customer_note",
        ]
        rows: list[list[object]] = []
        for order, user in result:
            rows.append(
                [
                    order.id,
                    order.cart_batch_id or "",
                    _fmt_dt(order.created_at),
                    user.id,
                    f"@{user.username}" if user.username else "",
                    user.full_name,
                    user.nickname or "",
                    _gender_persian(user.gender),
                    user.referred_by or "",
                    order.product_category,
                    order.product_title_snapshot,
                    int(order.unit_price_toman),
                    int(order.discount_amount),
                    int(order.final_price_toman),
                    order.delivery_mode_used,
                    order.status,
                    order.customer_note or "",
                ]
            )

        stamp = utcnow().strftime("%Y%m%d_%H%M%S")
        report = CsvReport(
            filename=f"orders_customers_{stamp}.csv",
            content_bytes=self._build_csv_bytes(headers, rows),
            row_count=len(rows),
        )
        async with self.db.write_transaction() as session:
            await record_audit(
                session,
                actor_id=admin_id,
                action="CSV_EXPORTED",
                target_type="export",
                target_id="orders",
                details={"rows": report.row_count},
            )
        return report

    async def export_active_carts_csv(self, *, admin_id: int) -> CsvReport:
        """Export active shopping cart items with user gender, nickname, and live balance."""
        if not self.settings.is_admin(admin_id):
            raise AuthorizationError()

        async with self.db.session() as session:
            result = (
                await session.execute(
                    select(CartItem, User, Product)
                    .join(User, CartItem.user_id == User.id)
                    .join(Product, CartItem.product_id == Product.id)
                    .order_by(CartItem.updated_at.desc())
                )
            ).all()

        headers = [
            "cart_item_id",
            "updated_at_utc",
            "user_id",
            "username",
            "full_name",
            "nickname",
            "gender",
            "category",
            "product_title",
            "quantity",
            "unit_price_toman",
            "line_total_toman",
            "user_balance_toman",
            "customer_note",
        ]
        rows: list[list[object]] = []
        for ci, user, prod in result:
            line_total = int(prod.price_toman) * int(ci.quantity)
            rows.append(
                [
                    ci.id,
                    _fmt_dt(ci.updated_at),
                    user.id,
                    f"@{user.username}" if user.username else "",
                    user.full_name,
                    user.nickname or "",
                    _gender_persian(user.gender),
                    prod.category,
                    prod.title,
                    int(ci.quantity),
                    int(prod.price_toman),
                    line_total,
                    int(user.balance),
                    ci.customer_note or "",
                ]
            )

        stamp = utcnow().strftime("%Y%m%d_%H%M%S")
        report = CsvReport(
            filename=f"active_carts_{stamp}.csv",
            content_bytes=self._build_csv_bytes(headers, rows),
            row_count=len(rows),
        )
        async with self.db.write_transaction() as session:
            await record_audit(
                session,
                actor_id=admin_id,
                action="CSV_EXPORTED",
                target_type="export",
                target_id="carts",
                details={"rows": report.row_count},
            )
        return report

    async def export_users_csv(self, *, admin_id: int) -> CsvReport:
        """Export all users with gender, nickname, wallet balance, referrals, purchases, and cart count."""
        if not self.settings.is_admin(admin_id):
            raise AuthorizationError()

        async with self.db.session() as session:
            users = list((await session.scalars(select(User).order_by(User.created_at.desc()))).all())

            order_stats = (
                await session.execute(
                    select(
                        Order.user_id,
                        func.count(Order.id),
                        func.coalesce(func.sum(Order.final_price_toman), 0),
                    ).group_by(Order.user_id)
                )
            ).all()
            order_map = {int(uid): (int(cnt), int(total)) for uid, cnt, total in order_stats}

            cart_stats = (
                await session.execute(
                    select(CartItem.user_id, func.coalesce(func.sum(CartItem.quantity), 0)).group_by(
                        CartItem.user_id
                    )
                )
            ).all()
            cart_map = {int(uid): int(qty) for uid, qty in cart_stats}

            ref_stats = (
                await session.execute(
                    select(User.referred_by, func.count(User.id))
                    .where(User.referred_by.is_not(None))
                    .group_by(User.referred_by)
                )
            ).all()
            ref_map = {int(ref_id): int(cnt) for ref_id, cnt in ref_stats}

        headers = [
            "user_id",
            "username",
            "full_name",
            "nickname",
            "gender",
            "balance_toman",
            "referred_by",
            "referrals_count",
            "orders_count",
            "total_spent_toman",
            "active_cart_items",
            "has_claimed_trial",
            "is_banned",
            "created_at_utc",
        ]
        rows: list[list[object]] = []
        for u in users:
            ord_cnt, ord_spent = order_map.get(u.id, (0, 0))
            rows.append(
                [
                    u.id,
                    f"@{u.username}" if u.username else "",
                    u.full_name,
                    u.nickname or "",
                    _gender_persian(u.gender),
                    int(u.balance),
                    u.referred_by or "",
                    ref_map.get(u.id, 0),
                    ord_cnt,
                    ord_spent,
                    cart_map.get(u.id, 0),
                    bool(u.has_claimed_trial),
                    bool(u.is_banned),
                    _fmt_dt(u.created_at),
                ]
            )

        stamp = utcnow().strftime("%Y%m%d_%H%M%S")
        report = CsvReport(
            filename=f"users_profiles_{stamp}.csv",
            content_bytes=self._build_csv_bytes(headers, rows),
            row_count=len(rows),
        )
        async with self.db.write_transaction() as session:
            await record_audit(
                session,
                actor_id=admin_id,
                action="CSV_EXPORTED",
                target_type="export",
                target_id="users",
                details={"rows": report.row_count},
            )
        return report

    async def export_deposits_csv(self, *, admin_id: int) -> CsvReport:
        """Export all card-to-card deposit requests joined with customer profile info."""
        if not self.settings.is_admin(admin_id):
            raise AuthorizationError()

        async with self.db.session() as session:
            result = (
                await session.execute(
                    select(DepositRequest, User)
                    .join(User, DepositRequest.user_id == User.id)
                    .order_by(DepositRequest.id.desc())
                )
            ).all()

        headers = [
            "deposit_id",
            "created_at_utc",
            "reviewed_at_utc",
            "user_id",
            "username",
            "full_name",
            "nickname",
            "gender",
            "amount_toman",
            "status",
            "tracking_code",
            "reviewed_by",
            "admin_note",
        ]
        rows: list[list[object]] = []
        for dep, user in result:
            rows.append(
                [
                    dep.id,
                    _fmt_dt(dep.created_at),
                    _fmt_dt(dep.reviewed_at),
                    user.id,
                    f"@{user.username}" if user.username else "",
                    user.full_name,
                    user.nickname or "",
                    _gender_persian(user.gender),
                    int(dep.amount),
                    dep.status,
                    dep.tracking_code or "",
                    dep.reviewed_by or "",
                    dep.admin_note or "",
                ]
            )

        stamp = utcnow().strftime("%Y%m%d_%H%M%S")
        report = CsvReport(
            filename=f"deposits_history_{stamp}.csv",
            content_bytes=self._build_csv_bytes(headers, rows),
            row_count=len(rows),
        )
        async with self.db.write_transaction() as session:
            await record_audit(
                session,
                actor_id=admin_id,
                action="CSV_EXPORTED",
                target_type="export",
                target_id="deposits",
                details={"rows": report.row_count},
            )
        return report

    async def export_ledger_csv(self, *, admin_id: int) -> CsvReport:
        """Export the complete immutable wallet transaction ledger."""
        if not self.settings.is_admin(admin_id):
            raise AuthorizationError()

        async with self.db.session() as session:
            result = (
                await session.execute(
                    select(WalletTransaction, User)
                    .join(User, WalletTransaction.user_id == User.id)
                    .order_by(WalletTransaction.id.desc())
                )
            ).all()

        headers = [
            "tx_id",
            "created_at_utc",
            "user_id",
            "username",
            "nickname",
            "gender",
            "tx_type",
            "amount_toman",
            "balance_before",
            "balance_after",
            "reference_type",
            "reference_id",
            "description",
            "actor_id",
        ]
        rows: list[list[object]] = []
        for tx, user in result:
            rows.append(
                [
                    tx.id,
                    _fmt_dt(tx.created_at),
                    user.id,
                    f"@{user.username}" if user.username else "",
                    user.nickname or "",
                    _gender_persian(user.gender),
                    tx.tx_type,
                    int(tx.amount),
                    int(tx.balance_before),
                    int(tx.balance_after),
                    tx.reference_type or "",
                    tx.reference_id or "",
                    tx.description,
                    tx.actor_id or "",
                ]
            )

        stamp = utcnow().strftime("%Y%m%d_%H%M%S")
        report = CsvReport(
            filename=f"wallet_ledger_{stamp}.csv",
            content_bytes=self._build_csv_bytes(headers, rows),
            row_count=len(rows),
        )
        async with self.db.write_transaction() as session:
            await record_audit(
                session,
                actor_id=admin_id,
                action="CSV_EXPORTED",
                target_type="export",
                target_id="ledger",
                details={"rows": report.row_count},
            )
        return report

    @staticmethod
    def _create_online_sqlite_snapshot(source_path: Path) -> bytes:
        """Create a transactionally consistent snapshot using SQLite's online backup API."""
        with tempfile.TemporaryDirectory() as tmpdir:
            dest_path = Path(tmpdir) / "backup.db"
            src_conn = sqlite3.connect(f"file:{source_path.as_posix()}?mode=ro", uri=True, timeout=15)
            dst_conn = sqlite3.connect(dest_path)
            try:
                src_conn.backup(dst_conn)
            finally:
                dst_conn.close()
                src_conn.close()
            return dest_path.read_bytes()

    async def export_sqlite_backup(self, *, admin_id: int) -> DbBackupReport:
        """Create and return a consistent full SQLite database backup for a superuser."""
        if not self.settings.is_admin(admin_id):
            raise AuthorizationError()
        if not self.db.is_sqlite or self.db._sqlite_db_path is None or not self.db._sqlite_db_path.exists():
            raise ValidationError(
                "❌ بکاپ مستقیم فایل فقط برای دیتابیس فایل SQLite فعال است (برای PostgreSQL از pg_dump استفاده کنید)."
            )

        data = await asyncio.to_thread(self._create_online_sqlite_snapshot, self.db._sqlite_db_path)
        stamp = utcnow().strftime("%Y%m%d_%H%M%S")
        report = DbBackupReport(
            filename=f"bot_db_backup_{stamp}.db",
            content_bytes=data,
            size_bytes=len(data),
        )
        async with self.db.write_transaction() as session:
            await record_audit(
                session,
                actor_id=admin_id,
                action="DB_BACKUP_EXPORTED",
                target_type="database",
                target_id=report.filename,
                details={"size_bytes": report.size_bytes},
            )
        return report
