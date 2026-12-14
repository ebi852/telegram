"""Excel-friendly UTF-8 BOM CSV export service with OWASP CSV Formula Injection protection."""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select

from bot.config import Settings
from bot.core.exceptions import AuthorizationError
from bot.db.engine import DatabaseManager
from bot.db.models import CartItem, Order, Product, User, UserGender, utcnow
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
