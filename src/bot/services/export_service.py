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
from bot.core.validators import escape_html
from bot.db.engine import DatabaseManager
from bot.db.models import (
    CartItem,
    DepositRequest,
    DepositStatus,
    Order,
    OrderStatus,
    Product,
    User,
    UserGender,
    WalletTransaction,
    utcnow,
)
from bot.services.audit_service import record_audit
from bot.services.shop_service import effective_unit_price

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


@dataclass(slots=True)
class GuiHtmlReport:
    filename: str
    content_bytes: bytes
    orders_count: int
    carts_count: int
    users_count: int
    deposits_count: int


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
            "buyer_email",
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
                    order.buyer_email or user.email or "",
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
            "email",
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
            unit_p, _ = effective_unit_price(prod)
            line_total = unit_p * int(ci.quantity)
            rows.append(
                [
                    ci.id,
                    _fmt_dt(ci.updated_at),
                    user.id,
                    f"@{user.username}" if user.username else "",
                    user.full_name,
                    user.nickname or "",
                    _gender_persian(user.gender),
                    user.email or "",
                    prod.category,
                    prod.title,
                    int(ci.quantity),
                    unit_p,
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
            "email",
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
                    u.email or "",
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

    @staticmethod
    def _status_badge(status: str) -> str:
        styles = {
            OrderStatus.COMPLETED.value: ("badge-ok", "تکمیل‌شده"),
            OrderStatus.PENDING_FULFILLMENT.value: ("badge-warn", "در انتظار تحویل"),
            OrderStatus.REFUNDED.value: ("badge-err", "بازگشت وجه"),
            DepositStatus.APPROVED.value: ("badge-ok", "تاییدشده"),
            DepositStatus.PENDING.value: ("badge-warn", "در انتظار تایید"),
            DepositStatus.REJECTED.value: ("badge-err", "ردشده"),
        }
        cls, label = styles.get(status, ("badge-info", escape_html(status)))
        return f'<span class="badge {cls}">{label}</span>'

    async def export_gui_html_report(self, *, admin_id: int) -> GuiHtmlReport:
        """Generate a self-contained, XSS-safe RTL Persian GUI HTML dashboard with interactive tables."""
        if not self.settings.is_admin(admin_id):
            raise AuthorizationError()

        async with self.db.session() as session:
            orders_rows = (
                await session.execute(
                    select(Order, User)
                    .join(User, Order.user_id == User.id)
                    .order_by(Order.id.desc())
                )
            ).all()
            cart_rows = (
                await session.execute(
                    select(CartItem, User, Product)
                    .join(User, CartItem.user_id == User.id)
                    .join(Product, CartItem.product_id == Product.id)
                    .order_by(CartItem.updated_at.desc())
                )
            ).all()
            users = list((await session.scalars(select(User).order_by(User.created_at.desc()))).all())
            deposit_rows = (
                await session.execute(
                    select(DepositRequest, User)
                    .join(User, DepositRequest.user_id == User.id)
                    .order_by(DepositRequest.id.desc())
                )
            ).all()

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

            ref_stats = (
                await session.execute(
                    select(User.referred_by, func.count(User.id))
                    .where(User.referred_by.is_not(None))
                    .group_by(User.referred_by)
                )
            ).all()
            ref_map = {int(ref_id): int(cnt) for ref_id, cnt in ref_stats}

        # KPI aggregates
        male_cnt = sum(1 for u in users if u.gender == UserGender.MALE.value)
        female_cnt = sum(1 for u in users if u.gender == UserGender.FEMALE.value)
        total_revenue = sum(
            int(o.final_price_toman)
            for o, _ in orders_rows
            if o.status != OrderStatus.REFUNDED.value
        )
        approved_dep_sum = sum(
            int(d.amount) for d, _ in deposit_rows if d.status == DepositStatus.APPROVED.value
        )

        # Build strictly HTML-escaped table rows (zero raw JSON/JS injection surfaces!)
        order_trs: list[str] = []
        for order, user in orders_rows:
            g_label = _gender_persian(user.gender)
            uname = f"@{user.username}" if user.username else "—"
            email = order.buyer_email or user.email or "—"
            order_trs.append(
                f'<tr data-gender="{escape_html(g_label)}" data-cat="{escape_html(order.product_category)}">'
                f"<td>#{order.id}</td>"
                f"<td><code>{escape_html(order.cart_batch_id or 'تکی')}</code></td>"
                f"<td><code>{user.id}</code></td>"
                f"<td>{escape_html(user.full_name)}<br><small>{escape_html(uname)}</small></td>"
                f"<td><b>{escape_html(user.nickname or '—')}</b></td>"
                f"<td>{escape_html(g_label)}</td>"
                f"<td><code>{escape_html(email)}</code></td>"
                f"<td><span class='badge badge-info'>{escape_html(order.product_category)}</span></td>"
                f"<td>{escape_html(order.product_title_snapshot)}</td>"
                f"<td>{int(order.final_price_toman):,} ت</td>"
                f"<td>{int(order.discount_amount):,} ت</td>"
                f"<td>{self._status_badge(order.status)}</td>"
                f"<td><small>{escape_html(_fmt_dt(order.created_at))}</small></td>"
                "</tr>"
            )

        cart_trs: list[str] = []
        for ci, user, prod in cart_rows:
            g_label = _gender_persian(user.gender)
            uname = f"@{user.username}" if user.username else "—"
            unit_p, _ = effective_unit_price(prod)
            line_total = unit_p * int(ci.quantity)
            cart_trs.append(
                f'<tr data-gender="{escape_html(g_label)}" data-cat="{escape_html(prod.category)}">'
                f"<td>#{ci.id}</td>"
                f"<td><code>{user.id}</code></td>"
                f"<td>{escape_html(user.full_name)}<br><small>{escape_html(uname)}</small></td>"
                f"<td><b>{escape_html(user.nickname or '—')}</b></td>"
                f"<td>{escape_html(g_label)}</td>"
                f"<td><code>{escape_html(user.email or '—')}</code></td>"
                f"<td><span class='badge badge-info'>{escape_html(prod.category)}</span></td>"
                f"<td>{escape_html(prod.title)}</td>"
                f"<td>{int(ci.quantity)}</td>"
                f"<td>{line_total:,} ت</td>"
                f"<td>{int(user.balance):,} ت</td>"
                f"<td><small>{escape_html(ci.customer_note or '—')}</small></td>"
                "</tr>"
            )

        user_trs: list[str] = []
        for u in users:
            g_label = _gender_persian(u.gender)
            uname = f"@{u.username}" if u.username else "—"
            ord_cnt, ord_spent = order_map.get(u.id, (0, 0))
            ban_badge = (
                '<span class="badge badge-err">مسدود</span>'
                if u.is_banned
                else '<span class="badge badge-ok">فعال</span>'
            )
            user_trs.append(
                f'<tr data-gender="{escape_html(g_label)}">'
                f"<td><code>{u.id}</code></td>"
                f"<td>{escape_html(u.full_name)}<br><small>{escape_html(uname)}</small></td>"
                f"<td><b>{escape_html(u.nickname or '—')}</b></td>"
                f"<td>{escape_html(g_label)}</td>"
                f"<td><code>{escape_html(u.email or '—')}</code></td>"
                f"<td>{int(u.balance):,} ت</td>"
                f"<td>{ord_cnt}</td>"
                f"<td>{ord_spent:,} ت</td>"
                f"<td>{ref_map.get(u.id, 0)}</td>"
                f"<td>{ban_badge}</td>"
                f"<td><small>{escape_html(_fmt_dt(u.created_at))}</small></td>"
                "</tr>"
            )

        deposit_trs: list[str] = []
        for dep, user in deposit_rows:
            g_label = _gender_persian(user.gender)
            deposit_trs.append(
                f'<tr data-gender="{escape_html(g_label)}">'
                f"<td>#{dep.id}</td>"
                f"<td><code>{user.id}</code></td>"
                f"<td>{escape_html(user.full_name)} / <b>{escape_html(user.nickname or '—')}</b></td>"
                f"<td>{escape_html(g_label)}</td>"
                f"<td>{int(dep.amount):,} ت</td>"
                f"<td><code>{escape_html(dep.tracking_code or '—')}</code></td>"
                f"<td>{self._status_badge(dep.status)}</td>"
                f"<td><small>{escape_html(dep.admin_note or '—')}</small></td>"
                f"<td><small>{escape_html(_fmt_dt(dep.created_at))}</small></td>"
                "</tr>"
            )

        generated_at = utcnow().strftime("%Y-%m-%d %H:%M:%S UTC")
        html_doc = f"""<!DOCTYPE html>
<html lang="fa" dir="rtl">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline';">
<title>داشبورد گرافیکی مدیریت فروش VPN و اکانت‌های پرمیوم</title>
<style>
  :root {{
    --bg: #0f172a; --card: #1e293b; --border: #334155; --text: #f1f5f9;
    --muted: #94a3b8; --accent: #38bdf8; --ok: #22c55e; --warn: #f59e0b; --err: #ef4444;
  }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; font-family: Tahoma, "Segoe UI", Vazirmatn, sans-serif; background: var(--bg); color: var(--text); padding: 20px; }}
  .container {{ max-width: 1440px; margin: 0 auto; }}
  header {{ display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 12px; margin-bottom: 20px; }}
  h1 {{ margin: 0; font-size: 22px; color: var(--accent); }}
  .meta {{ color: var(--muted); font-size: 13px; }}
  .kpis {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); gap: 14px; margin-bottom: 20px; }}
  .kpi {{ background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 16px; }}
  .kpi .label {{ color: var(--muted); font-size: 12px; margin-bottom: 6px; }}
  .kpi .val {{ font-size: 20px; font-weight: bold; }}
  .toolbar {{ display: flex; flex-wrap: wrap; gap: 10px; align-items: center; margin-bottom: 14px; background: var(--card); padding: 12px; border-radius: 12px; border: 1px solid var(--border); }}
  .tabs {{ display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 14px; }}
  .tab-btn {{ background: var(--card); color: var(--text); border: 1px solid var(--border); padding: 9px 16px; border-radius: 10px; cursor: pointer; font-family: inherit; font-size: 13px; }}
  .tab-btn.active {{ background: var(--accent); color: #0f172a; font-weight: bold; border-color: var(--accent); }}
  input, select, button.print-btn {{ background: #0f172a; color: var(--text); border: 1px solid var(--border); border-radius: 8px; padding: 8px 12px; font-family: inherit; font-size: 13px; }}
  input {{ flex: 1; min-width: 220px; }}
  button.print-btn {{ background: #1d4ed8; border-color: #2563eb; cursor: pointer; }}
  .table-wrap {{ background: var(--card); border: 1px solid var(--border); border-radius: 12px; overflow-x: auto; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
  th, td {{ padding: 10px 12px; border-bottom: 1px solid var(--border); text-align: right; vertical-align: middle; }}
  th {{ background: #0b1220; color: var(--accent); position: sticky; top: 0; white-space: nowrap; }}
  tr:hover {{ background: rgba(56, 189, 248, 0.06); }}
  .badge {{ display: inline-block; padding: 3px 8px; border-radius: 999px; font-size: 11px; font-weight: bold; white-space: nowrap; }}
  .badge-ok {{ background: rgba(34, 197, 94, 0.18); color: #86efac; }}
  .badge-warn {{ background: rgba(245, 158, 11, 0.2); color: #fcd34d; }}
  .badge-err {{ background: rgba(239, 68, 68, 0.2); color: #fca5a5; }}
  .badge-info {{ background: rgba(56, 189, 248, 0.18); color: #7dd3fc; }}
  code {{ font-family: Consolas, monospace; font-size: 12px; color: #cbd5e1; }}
  small {{ color: var(--muted); }}
  .panel {{ display: none; }}
  .panel.active {{ display: block; }}
  .empty {{ padding: 24px; text-align: center; color: var(--muted); }}
  @media print {{ body {{ background: #fff; color: #000; }} .toolbar, .tabs {{ display: none; }} .table-wrap {{ border: 1px solid #ccc; }} th {{ background: #eee; color: #000; }} }}
</style>
</head>
<body>
<div class="container">
  <header>
    <h1>📊 داشبورد گرافیکی گزارش فروش، سبد خرید و کاربران</h1>
    <div class="meta">تاریخ تولید گزارش: {escape_html(generated_at)}</div>
  </header>

  <section class="kpis">
    <div class="kpi"><div class="label">کل کاربران (پسر / دختر)</div><div class="val">{len(users):,} <small>({male_cnt} پسر | {female_cnt} دختر)</small></div></div>
    <div class="kpi"><div class="label">تعداد خریدها</div><div class="val">{len(orders_rows):,} سفارش</div></div>
    <div class="kpi"><div class="label">مجموع فروش (غیر Refund)</div><div class="val">{total_revenue:,} تومان</div></div>
    <div class="kpi"><div class="label">واریزهای تاییدشده</div><div class="val">{approved_dep_sum:,} تومان</div></div>
    <div class="kpi"><div class="label">اقلام سبد خریدهای فعال</div><div class="val">{len(cart_rows):,} ردیف</div></div>
  </section>

  <div class="tabs">
    <button class="tab-btn active" onclick="showTab('orders', this)">🛒 خریدها ({len(orders_rows)})</button>
    <button class="tab-btn" onclick="showTab('carts', this)">🧺 سبد خریدهای فعال ({len(cart_rows)})</button>
    <button class="tab-btn" onclick="showTab('users', this)">👥 کل کاربران ({len(users)})</button>
    <button class="tab-btn" onclick="showTab('deposits', this)">💳 واریزی‌ها ({len(deposit_rows)})</button>
  </div>

  <div class="toolbar">
    <input id="searchBox" type="text" placeholder="🔍 جستجو بر اساس نام، نیک‌نیم، ایمیل، آیدی، محصول یا کد پیگیری..." oninput="applyFilters()">
    <select id="genderFilter" onchange="applyFilters()">
      <option value="">همه جنسیت‌ها</option>
      <option value="پسر">فقط پسر</option>
      <option value="دختر">فقط دختر</option>
      <option value="نامشخص">نامشخص</option>
    </select>
    <select id="catFilter" onchange="applyFilters()">
      <option value="">همه دسته‌ها</option>
      <option value="VPN">فقط VPN</option>
      <option value="PREMIUM">فقط اکانت‌های پرمیوم</option>
    </select>
    <button class="print-btn" onclick="window.print()">🖨️ چاپ / ذخیره PDF</button>
  </div>

  <div id="tab-orders" class="panel active table-wrap">
    <table>
      <thead><tr><th>سفارش</th><th>سبد</th><th>آیدی</th><th>نام / یوزرنیم</th><th>نیک‌نیم</th><th>جنسیت</th><th>ایمیل خریدار</th><th>دسته</th><th>محصول</th><th>مبلغ نهایی</th><th>تخفیف</th><th>وضعیت</th><th>تاریخ</th></tr></thead>
      <tbody>{"".join(order_trs) or '<tr><td colspan="13" class="empty">هنوز سفارشی ثبت نشده است.</td></tr>'}</tbody>
    </table>
  </div>

  <div id="tab-carts" class="panel table-wrap">
    <table>
      <thead><tr><th>ردیف</th><th>آیدی</th><th>نام / یوزرنیم</th><th>نیک‌نیم</th><th>جنسیت</th><th>ایمیل</th><th>دسته</th><th>محصول</th><th>تعداد</th><th>جمع خطی</th><th>موجودی کیف پول</th><th>یادداشت</th></tr></thead>
      <tbody>{"".join(cart_trs) or '<tr><td colspan="12" class="empty">سبد خرید فعالی وجود ندارد.</td></tr>'}</tbody>
    </table>
  </div>

  <div id="tab-users" class="panel table-wrap">
    <table>
      <thead><tr><th>آیدی</th><th>نام / یوزرنیم</th><th>نیک‌نیم</th><th>جنسیت</th><th>ایمیل</th><th>موجودی</th><th>تعداد خرید</th><th>جمع خرید</th><th>زیرمجموعه</th><th>وضعیت</th><th>عضویت</th></tr></thead>
      <tbody>{"".join(user_trs) or '<tr><td colspan="11" class="empty">کاربری ثبت نشده است.</td></tr>'}</tbody>
    </table>
  </div>

  <div id="tab-deposits" class="panel table-wrap">
    <table>
      <thead><tr><th>شناسه</th><th>آیدی</th><th>نام / نیک‌نیم</th><th>جنسیت</th><th>مبلغ</th><th>کد پیگیری</th><th>وضعیت</th><th>توضیح ادمین</th><th>تاریخ</th></tr></thead>
      <tbody>{"".join(deposit_trs) or '<tr><td colspan="9" class="empty">واریزی ثبت نشده است.</td></tr>'}</tbody>
    </table>
  </div>
</div>

<script>
function showTab(name, btn) {{
  document.querySelectorAll('.panel').forEach(p => p.classList.remove('active'));
  document.querySelectorAll('.tab-btn').forEach(b => b.classList.remove('active'));
  const target = document.getElementById('tab-' + name);
  if (target) target.classList.add('active');
  if (btn) btn.classList.add('active');
  applyFilters();
}}
function applyFilters() {{
  const q = (document.getElementById('searchBox').value || '').trim().toLowerCase();
  const g = document.getElementById('genderFilter').value;
  const c = document.getElementById('catFilter').value;
  const activePanel = document.querySelector('.panel.active');
  if (!activePanel) return;
  activePanel.querySelectorAll('tbody tr').forEach(tr => {{
    if (tr.querySelector('.empty')) return;
    const text = (tr.textContent || '').toLowerCase();
    const rowG = tr.getAttribute('data-gender') || '';
    const rowC = tr.getAttribute('data-cat') || '';
    const matchQ = !q || text.includes(q);
    const matchG = !g || rowG === g;
    const matchC = !c || !rowC || rowC === c;
    tr.style.display = (matchQ && matchG && matchC) ? '' : 'none';
  }});
}}
</script>
</body>
</html>
"""

        stamp = utcnow().strftime("%Y%m%d_%H%M%S")
        report = GuiHtmlReport(
            filename=f"shop_gui_dashboard_{stamp}.html",
            content_bytes=html_doc.encode("utf-8"),
            orders_count=len(orders_rows),
            carts_count=len(cart_rows),
            users_count=len(users),
            deposits_count=len(deposit_rows),
        )
        async with self.db.write_transaction() as session:
            await record_audit(
                session,
                actor_id=admin_id,
                action="GUI_HTML_EXPORTED",
                target_type="export",
                target_id="gui_dashboard",
                details={
                    "orders": report.orders_count,
                    "carts": report.carts_count,
                    "users": report.users_count,
                    "deposits": report.deposits_count,
                },
            )
        return report
