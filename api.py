“””
api.py — FastAPI бэкенд для Telegram Mini App
Запускается отдельно от bot.py, читает ту же SQLite базу.
“””

import os
from datetime import datetime
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from typing import Optional

# Меняем рабочую директорию — чтобы db.py нашёл finance.db

os.chdir(”/opt/finance-bot”)
import db
import calculations

app = FastAPI(title=“Finance API”)

# Разрешаем запросы из Telegram Mini App

app.add_middleware(
CORSMiddleware,
allow_origins=[”*”],
allow_methods=[”*”],
allow_headers=[”*”],
)

def row_to_dict(row):
“”“Конвертирует sqlite3.Row в словарь.”””
if row is None:
return None
return dict(row)

# ── Дашборд ────────────────────────────────────────────────────────────────────

@app.get(”/api/dashboard”)
def get_dashboard(year: int = None, month: int = None):
“”“Сводка по всем ИП за месяц: P&L + лимиты.”””
now = datetime.now()
year = year or now.year
month = month or now.month

```
result = []
for ip in db.get_all_ip():
    ip = row_to_dict(ip)
    pnl = calculations.calc_pnl(ip["id"], year, month)
    accounts = [row_to_dict(a) for a in db.get_accounts(ip["id"])]

    limits = []
    for acc in accounts:
        lim = row_to_dict(db.get_limits_monthly(acc["id"], year, month))
        if lim:
            limits.append({
                "account_id":      acc["id"],
                "bank":            acc["bank"],
                "income_used":     lim["income_used"],
                "withdrawal_used": lim["withdrawal_used"],
                "effective_limit": lim["effective_limit"],
                "adjustment":      lim["adjustment"],
            })

    tax_row = row_to_dict(db.get_taxes(ip["id"], year, month))
    tax_debt = tax_row["debt"] if tax_row else 0.0

    result.append({
        "id":       ip["id"],
        "name":     ip["short_name"],
        "regime":   ip["tax_regime"],
        "income":   pnl.contract_amount,
        "cost":     pnl.cost_of_sales,
        "opex":     pnl.operating_expenses,
        "fot":      pnl.fot,
        "nds":      pnl.nds,
        "tax_usn":  pnl.tax_usn,
        "profit":   pnl.net_profit,
        "tax_debt": tax_debt,
        "limits":   limits,
    })

return {"year": year, "month": month, "ips": result}
```

# ── ИП ─────────────────────────────────────────────────────────────────────────

@app.get(”/api/ips”)
def get_ips():
“”“Список всех активных ИП.”””
return [row_to_dict(ip) for ip in db.get_all_ip()]

# ── Контракты ──────────────────────────────────────────────────────────────────

@app.get(”/api/contracts”)
def get_contracts(ip_id: int = None, year: int = None, month: int = None):
“”“Список контрактов с фильтрацией.”””
with db.get_conn() as conn:
query = “””
SELECT c.*, i.short_name, i.tax_regime,
a.bank, ct.name as contractor_name
FROM contracts c
JOIN ip i ON i.id = c.ip_id
JOIN accounts a ON a.id = c.account_id
LEFT JOIN contractors ct ON ct.id = c.contractor_id
WHERE 1=1
“””
params = []
if ip_id:
query += “ AND c.ip_id=?”
params.append(ip_id)
if year and month:
query += “ AND strftime(’%Y’, c.contract_date)=? AND strftime(’%m’, c.contract_date)=?”
params.extend([str(year), f”{month:02d}”])
query += “ ORDER BY c.contract_date DESC”
rows = conn.execute(query, params).fetchall()
return [row_to_dict(r) for r in rows]

class ContractIn(BaseModel):
ip_id: int
account_id: int
amount: float
contractor_name: Optional[str] = None
description: Optional[str] = None
contract_date: Optional[str] = None

@app.post(”/api/contracts”)
def add_contract(data: ContractIn):
“”“Создать новый контракт.”””
contractor_id = None
if data.contractor_name:
contractor_id = db.get_or_create_contractor(data.contractor_name)
contract_id = db.create_contract(
ip_id=data.ip_id,
account_id=data.account_id,
amount=data.amount,
contractor_id=contractor_id,
description=data.description,
contract_date=data.contract_date,
)
return {“id”: contract_id, “ok”: True}

@app.put(”/api/contracts/{contract_id}/status”)
def update_status(contract_id: int, status: str):
“”“Обновить статус контракта.”””
try:
db.update_contract_status(contract_id, status)
return {“ok”: True}
except ValueError as e:
raise HTTPException(400, str(e))

@app.delete(”/api/contracts/{contract_id}”)
def delete_contract(contract_id: int):
“”“Удалить контракт.”””
db.delete_record(“contracts”, contract_id)
return {“ok”: True}

# ── Расходы ────────────────────────────────────────────────────────────────────

@app.get(”/api/expenses”)
def get_expenses(ip_id: int = None, year: int = None, month: int = None):
“”“Список расходов с фильтрацией.”””
with db.get_conn() as conn:
query = “””
SELECT e.*, i.short_name
FROM expenses e
JOIN ip i ON i.id = e.ip_id
WHERE 1=1
“””
params = []
if ip_id:
query += “ AND e.ip_id=?”
params.append(ip_id)
if year and month:
query += “ AND strftime(’%Y’, e.expense_date)=? AND strftime(’%m’, e.expense_date)=?”
params.extend([str(year), f”{month:02d}”])
query += “ ORDER BY e.expense_date DESC”
rows = conn.execute(query, params).fetchall()
return [row_to_dict(r) for r in rows]

class ExpenseIn(BaseModel):
ip_id: int
type: str  # “contract” или “general”
category: str
amount: float
contract_id: Optional[int] = None
expense_date: Optional[str] = None
notes: Optional[str] = None
needs_cash: bool = False

@app.post(”/api/expenses”)
def add_expense(data: ExpenseIn):
“”“Добавить расход.”””
expense_id = db.create_expense(
ip_id=data.ip_id,
type_=data.type,
category=data.category,
amount=data.amount,
contract_id=data.contract_id,
expense_date=data.expense_date,
notes=data.notes,
needs_cash=data.needs_cash,
)
return {“id”: expense_id, “ok”: True}

@app.delete(”/api/expenses/{expense_id}”)
def delete_expense(expense_id: int):
“”“Удалить расход.”””
db.delete_record(“expenses”, expense_id)
return {“ok”: True}

# ── ФОТ ────────────────────────────────────────────────────────────────────────

class FotIn(BaseModel):
ip_id: int
year: int
month: int
amount: float

@app.post(”/api/fot”)
def set_fot(data: FotIn):
“”“Установить ФОТ за месяц.”””
db.upsert_fot(data.ip_id, data.year, data.month, data.amount)
return {“ok”: True}

# ── Снятия ─────────────────────────────────────────────────────────────────────

@app.get(”/api/withdrawals”)
def get_withdrawals(ip_id: int = None, year: int = None, month: int = None):
“”“Список снятий наличных.”””
with db.get_conn() as conn:
query = “””
SELECT w.*, i.short_name, a.bank
FROM cash_withdrawals w
JOIN ip i ON i.id = w.ip_id
JOIN accounts a ON a.id = w.account_id
WHERE 1=1
“””
params = []
if ip_id:
query += “ AND w.ip_id=?”
params.append(ip_id)
if year and month:
query += “ AND strftime(’%Y’, w.withdrawal_date)=? AND strftime(’%m’, w.withdrawal_date)=?”
params.extend([str(year), f”{month:02d}”])
query += “ ORDER BY w.withdrawal_date DESC”
rows = conn.execute(query, params).fetchall()
return [row_to_dict(r) for r in rows]

class WithdrawalIn(BaseModel):
account_id: int
ip_id: int
amount: float
withdrawal_date: Optional[str] = None
notes: Optional[str] = None

@app.post(”/api/withdrawals”)
def add_withdrawal(data: WithdrawalIn):
“”“Добавить снятие наличных.”””
wid = db.create_withdrawal(
account_id=data.account_id,
ip_id=data.ip_id,
amount=data.amount,
withdrawal_date=data.withdrawal_date,
notes=data.notes,
)
return {“id”: wid, “ok”: True}

# ── Налоги ─────────────────────────────────────────────────────────────────────

@app.get(”/api/taxes”)
def get_taxes(year: int = None, month: int = None):
“”“Налоги по всем ИП за месяц.”””
now = datetime.now()
year = year or now.year
month = month or now.month
result = []
for ip in db.get_all_ip():
ip = row_to_dict(ip)
tax = row_to_dict(db.get_taxes(ip[“id”], year, month))
result.append({
“ip_id”:   ip[“id”],
“ip_name”: ip[“short_name”],
“regime”:  ip[“tax_regime”],
“tax”:     tax,
})
return result

@app.post(”/api/taxes/close-month”)
def close_month(year: int, month: int):
“”“Закрыть месяц — начислить налоги и перенести долги.”””
results = calculations.close_month(year, month)
return {“ok”: True, “results”: results}

@app.post(”/api/taxes/pay”)
def pay_tax(ip_id: int, year: int, month: int, amount: float):
“”“Отметить оплату налога.”””
db.mark_tax_paid(ip_id, year, month, amount)
return {“ok”: True}

# ── Лимиты ─────────────────────────────────────────────────────────────────────

@app.get(”/api/limits”)
def get_limits(year: int = None, month: int = None):
“”“Лимиты всех счетов за месяц.”””
now = datetime.now()
year = year or now.year
month = month or now.month
rows = db.get_all_limits(year, month)
return [row_to_dict(r) for r in rows]

# ── P&L ────────────────────────────────────────────────────────────────────────

@app.get(”/api/reports/pnl”)
def get_pnl(year: int, month: int, ip_id: int = None):
“”“P&L за месяц — по одному ИП или сводный.”””
if ip_id:
pnl = calculations.calc_pnl(ip_id, year, month)
return [vars(pnl)]
pnls = calculations.calc_pnl_summary(year, month)
return [vars(p) for p in pnls]
