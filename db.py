"""
db.py — инициализация БД и вспомогательные функции
"""

import sqlite3
import json
from datetime import datetime
from pathlib import Path

DB_PATH = Path("finance.db")


def get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db():
    """Создаёт схему если не существует."""
    schema = Path("schema.sql").read_text(encoding="utf-8")
    with get_conn() as conn:
        conn.executescript(schema)


# ── ИП ─────────────────────────────────────────────────────────────────────────

def get_all_ip():
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM ip WHERE is_active=1 ORDER BY id"
        ).fetchall()


def get_ip(ip_id: int):
    with get_conn() as conn:
        return conn.execute("SELECT * FROM ip WHERE id=?", (ip_id,)).fetchone()


# ── Счета ───────────────────────────────────────────────────────────────────────

def get_accounts(ip_id: int = None):
    with get_conn() as conn:
        if ip_id:
            return conn.execute(
                "SELECT * FROM accounts WHERE ip_id=? AND is_active=1", (ip_id,)
            ).fetchall()
        return conn.execute(
            "SELECT a.*, i.short_name, i.tax_regime "
            "FROM accounts a JOIN ip i ON i.id=a.ip_id "
            "WHERE a.is_active=1 ORDER BY a.id"
        ).fetchall()


def get_account(account_id: int):
    with get_conn() as conn:
        return conn.execute(
            "SELECT a.*, i.short_name, i.tax_regime "
            "FROM accounts a JOIN ip i ON i.id=a.ip_id WHERE a.id=?",
            (account_id,)
        ).fetchone()


# ── Контрагенты ─────────────────────────────────────────────────────────────────

def get_or_create_contractor(name: str, inn: str = None) -> int:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT id FROM contractors WHERE name=?", (name,)
        ).fetchone()
        if row:
            return row["id"]
        cur = conn.execute(
            "INSERT INTO contractors (name, inn) VALUES (?,?)", (name, inn)
        )
        return cur.lastrowid


# ── Контракты ───────────────────────────────────────────────────────────────────

def create_contract(ip_id, account_id, amount, contractor_id=None,
                    description=None, contract_date=None) -> int:
    if not contract_date:
        contract_date = datetime.now().strftime("%Y-%m-%d")
    with get_conn() as conn:
        cur = conn.execute(
            """INSERT INTO contracts
               (ip_id, account_id, contractor_id, amount, description, contract_date)
               VALUES (?,?,?,?,?,?)""",
            (ip_id, account_id, contractor_id, amount, description, contract_date)
        )
        return cur.lastrowid


def update_contract_status(contract_id: int, status: str, tg_user_id: int = None):
    valid = ('WAITING', 'RECEIVED', 'CONFIRMED', 'EXECUTED', 'CLOSED')
    if status not in valid:
        raise ValueError(f"Неверный статус: {status}")
    with get_conn() as conn:
        old = conn.execute(
            "SELECT status FROM contracts WHERE id=?", (contract_id,)
        ).fetchone()
        conn.execute(
            "UPDATE contracts SET status=? WHERE id=?", (status, contract_id)
        )
        if old:
            _log(conn, "contracts", contract_id, "status", old["status"], status, tg_user_id)


def get_contract(contract_id: int):
    with get_conn() as conn:
        return conn.execute(
            "SELECT c.*, i.short_name, i.tax_regime, a.bank, a.account_number "
            "FROM contracts c "
            "JOIN ip i ON i.id=c.ip_id "
            "JOIN accounts a ON a.id=c.account_id "
            "WHERE c.id=?", (contract_id,)
        ).fetchone()


# ── Доходы ──────────────────────────────────────────────────────────────────────

def create_income(contract_id, account_id, ip_id, amount,
                  income_date=None, image_path=None, ocr_raw=None) -> int:
    if not income_date:
        income_date = datetime.now().strftime("%Y-%m-%d")
    with get_conn() as conn:
        cur = conn.execute(
            """INSERT INTO income
               (contract_id, account_id, ip_id, amount, income_date, image_path, ocr_raw)
               VALUES (?,?,?,?,?,?,?)""",
            (contract_id, account_id, ip_id, amount, income_date,
             image_path, json.dumps(ocr_raw) if ocr_raw else None)
        )
        _update_limit_income(conn, account_id, income_date, amount)
        return cur.lastrowid


def _update_limit_income(conn, account_id, date_str, amount):
    y, m = _ym(date_str)
    _ensure_limit_row(conn, account_id, y, m)
    conn.execute(
        "UPDATE limits_monthly SET income_used = income_used + ? "
        "WHERE account_id=? AND year=? AND month=?",
        (amount, account_id, y, m)
    )


# ── Расходы ─────────────────────────────────────────────────────────────────────

def create_expense(ip_id, type_, category, amount,
                   contract_id=None, expense_date=None,
                   notes=None, needs_cash=False) -> int:
    if not expense_date:
        expense_date = datetime.now().strftime("%Y-%m-%d")
    with get_conn() as conn:
        cur = conn.execute(
            """INSERT INTO expenses
               (ip_id, contract_id, type, category, amount, expense_date, notes, needs_cash)
               VALUES (?,?,?,?,?,?,?,?)""",
            (ip_id, contract_id, type_, category, amount,
             expense_date, notes, int(needs_cash))
        )
        return cur.lastrowid


def mark_cash_paid(expense_id: int, tg_user_id: int = None):
    with get_conn() as conn:
        conn.execute(
            "UPDATE expenses SET cash_paid=1 WHERE id=?", (expense_id,)
        )
        _log(conn, "expenses", expense_id, "cash_paid", "0", "1", tg_user_id)


# ── ФОТ ─────────────────────────────────────────────────────────────────────────

def upsert_fot(ip_id: int, year: int, month: int, amount: float,
               tg_user_id: int = None):
    with get_conn() as conn:
        old = conn.execute(
            "SELECT id, amount FROM fot WHERE ip_id=? AND year=? AND month=?",
            (ip_id, year, month)
        ).fetchone()
        if old:
            conn.execute(
                "UPDATE fot SET amount=? WHERE id=?", (amount, old["id"])
            )
            _log(conn, "fot", old["id"], "amount", str(old["amount"]), str(amount), tg_user_id)
        else:
            conn.execute(
                "INSERT INTO fot (ip_id, year, month, amount) VALUES (?,?,?,?)",
                (ip_id, year, month, amount)
            )


def get_fot(ip_id: int, year: int, month: int) -> float:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT amount FROM fot WHERE ip_id=? AND year=? AND month=?",
            (ip_id, year, month)
        ).fetchone()
        return row["amount"] if row else 0.0


# ── Снятия наличных ─────────────────────────────────────────────────────────────

def create_withdrawal(account_id, ip_id, amount,
                      withdrawal_date=None, notes=None) -> int:
    if not withdrawal_date:
        withdrawal_date = datetime.now().strftime("%Y-%m-%d")
    with get_conn() as conn:
        cur = conn.execute(
            """INSERT INTO cash_withdrawals
               (account_id, ip_id, amount, withdrawal_date, notes)
               VALUES (?,?,?,?,?)""",
            (account_id, ip_id, amount, withdrawal_date, notes)
        )
        y, m = _ym(withdrawal_date)
        _ensure_limit_row(conn, account_id, y, m)
        conn.execute(
            "UPDATE limits_monthly SET withdrawal_used = withdrawal_used + ? "
            "WHERE account_id=? AND year=? AND month=?",
            (amount, account_id, y, m)
        )
        return cur.lastrowid


# ── Лимиты ──────────────────────────────────────────────────────────────────────

def get_limits_monthly(account_id: int, year: int, month: int):
    with get_conn() as conn:
        _ensure_limit_row(conn, account_id, year, month)
        return conn.execute(
            "SELECT * FROM limits_monthly WHERE account_id=? AND year=? AND month=?",
            (account_id, year, month)
        ).fetchone()


def get_all_limits(year: int, month: int):
    with get_conn() as conn:
        accounts = conn.execute(
            "SELECT id FROM accounts WHERE is_active=1"
        ).fetchall()
        for acc in accounts:
            _ensure_limit_row(conn, acc["id"], year, month)
        return conn.execute(
            """SELECT l.*, a.bank, a.account_number, i.short_name
               FROM limits_monthly l
               JOIN accounts a ON a.id=l.account_id
               JOIN ip i ON i.id=a.ip_id
               WHERE l.year=? AND l.month=?
               ORDER BY i.id""",
            (year, month)
        ).fetchall()


def _ensure_limit_row(conn, account_id, year, month):
    exists = conn.execute(
        "SELECT 1 FROM limits_monthly WHERE account_id=? AND year=? AND month=?",
        (account_id, year, month)
    ).fetchone()
    if exists:
        return

    base = conn.execute(
        "SELECT monthly_limit FROM accounts WHERE id=?", (account_id,)
    ).fetchone()["monthly_limit"]

    prev_y, prev_m = (year - 1, 12) if month == 1 else (year, month - 1)
    prev = conn.execute(
        "SELECT effective_limit, income_used, withdrawal_used "
        "FROM limits_monthly WHERE account_id=? AND year=? AND month=?",
        (account_id, prev_y, prev_m)
    ).fetchone()

    adjustment = 0
    if prev:
        income_over = max(0, prev["income_used"] - prev["effective_limit"])
        withdrawal_over = max(0, prev["withdrawal_used"] - prev["effective_limit"])
        adjustment = -max(income_over, withdrawal_over)

    effective = max(0, base + adjustment)
    conn.execute(
        """INSERT OR IGNORE INTO limits_monthly
           (account_id, year, month, base_limit, adjustment, effective_limit)
           VALUES (?,?,?,?,?,?)""",
        (account_id, year, month, base, adjustment, effective)
    )


# ── Налоги ──────────────────────────────────────────────────────────────────────

def get_taxes(ip_id: int, year: int, month: int):
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM taxes WHERE ip_id=? AND year=? AND month=?",
            (ip_id, year, month)
        ).fetchone()


def upsert_tax(ip_id: int, year: int, month: int,
               tax_type: str, accrued: float, prev_debt: float = 0.0):
    with get_conn() as conn:
        total_debt = accrued + prev_debt
        conn.execute(
            """INSERT INTO taxes (ip_id, year, month, tax_type, accrued, debt)
               VALUES (?,?,?,?,?,?)
               ON CONFLICT(ip_id, year, month) DO UPDATE SET
                 accrued=excluded.accrued,
                 debt=excluded.debt""",
            (ip_id, year, month, tax_type, accrued, total_debt)
        )


def mark_tax_paid(ip_id: int, year: int, month: int,
                  amount: float, tg_user_id: int = None):
    with get_conn() as conn:
        row = conn.execute(
            "SELECT id, debt FROM taxes WHERE ip_id=? AND year=? AND month=?",
            (ip_id, year, month)
        ).fetchone()
        if not row:
            return
        new_debt = max(0, row["debt"] - amount)
        is_closed = 1 if new_debt == 0 else 0
        closed_at = datetime.now().isoformat() if is_closed else None
        conn.execute(
            """UPDATE taxes SET paid=paid+?, debt=?, is_closed=?, closed_at=?
               WHERE id=?""",
            (amount, new_debt, is_closed, closed_at, row["id"])
        )
        _log(conn, "taxes", row["id"], "paid", "0", str(amount), tg_user_id)


# ── Редактирование ──────────────────────────────────────────────────────────────

def get_recent_records(limit: int = 10):
    with get_conn() as conn:
        income = conn.execute(
            "SELECT 'income' as tbl, i.id, "
            "ip.short_name || ' / ' || i.amount || ' ₽ / ' || i.income_date as label "
            "FROM income i JOIN ip ON ip.id=i.ip_id "
            "ORDER BY i.created_at DESC LIMIT ?", (limit,)
        ).fetchall()
        expenses = conn.execute(
            "SELECT 'expenses' as tbl, e.id, "
            "ip.short_name || ' / ' || e.category || ' / ' || e.amount || ' ₽' as label "
            "FROM expenses e JOIN ip ON ip.id=e.ip_id "
            "ORDER BY e.created_at DESC LIMIT ?", (limit,)
        ).fetchall()
        withdrawals = conn.execute(
            "SELECT 'cash_withdrawals' as tbl, w.id, "
            "ip.short_name || ' / снятие / ' || w.amount || ' ₽ / ' || w.withdrawal_date as label "
            "FROM cash_withdrawals w JOIN ip ON ip.id=w.ip_id "
            "ORDER BY w.created_at DESC LIMIT ?", (limit,)
        ).fetchall()
        return list(income) + list(expenses) + list(withdrawals)


def delete_record(table: str, record_id: int, tg_user_id: int = None):
    allowed = ('income', 'expenses', 'cash_withdrawals', 'contracts', 'fot')
    if table not in allowed:
        raise ValueError(f"Удаление из {table} не разрешено")
    with get_conn() as conn:
        old = conn.execute(
            f"SELECT * FROM {table} WHERE id=?", (record_id,)
        ).fetchone()
        if old:
            conn.execute(f"DELETE FROM {table} WHERE id=?", (record_id,))
            _log(conn, table, record_id, None,
                 json.dumps(dict(old), ensure_ascii=False), None, tg_user_id,
                 action="DELETE")


def update_field(table: str, record_id: int, field: str,
                 new_value, tg_user_id: int = None):
    allowed_fields = {
        "income":           {"amount", "income_date"},
        "expenses":         {"amount", "category", "notes", "expense_date"},
        "cash_withdrawals": {"amount", "withdrawal_date", "notes"},
        "contracts":        {"amount", "description", "contract_date", "status"},
        "fot":              {"amount"},
    }
    if table not in allowed_fields or field not in allowed_fields[table]:
        raise ValueError(f"Поле {table}.{field} не разрешено для редактирования")
    with get_conn() as conn:
        old = conn.execute(
            f"SELECT {field} FROM {table} WHERE id=?", (record_id,)
        ).fetchone()
        conn.execute(
            f"UPDATE {table} SET {field}=? WHERE id=?", (new_value, record_id)
        )
        if old:
            _log(conn, table, record_id, field,
                 str(old[field]), str(new_value), tg_user_id)


# ── Вспомогательные ─────────────────────────────────────────────────────────────

def _ym(date_str: str):
    d = datetime.strptime(date_str[:10], "%Y-%m-%d")
    return d.year, d.month


def _log(conn, table, record_id, field, old_value, new_value,
         tg_user_id=None, action="UPDATE"):
    conn.execute(
        """INSERT INTO edit_log
           (table_name, record_id, field_name, old_value, new_value, action, tg_user_id)
           VALUES (?,?,?,?,?,?,?)""",
        (table, record_id, field, old_value, new_value, action, tg_user_id)
    )
