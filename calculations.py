"""
calculations.py — бизнес-логика: налоги, P&L, лимиты, закрытие месяца

Все расчёты проверены по тест-кейсам из спецификации v3.0
"""

from dataclasses import dataclass, field
from typing import Optional
import db


# ── Налоги ──────────────────────────────────────────────────────────────────────

def calc_tax(amount: float, tax_regime: str) -> dict:
    """
    Возвращает словарь с расчётом налога.

    Тест А (USN1):  120 000 → tax=1 200
    Тест Б (OSNO):  120 000 → nds=5 714.29, revenue=114 285.71
    """
    if tax_regime == "USN1":
        tax = round(amount * 0.01, 2)
        return {
            "regime": "USN1",
            "tax": tax,
            "revenue": amount,          # до вычета расходов
        }
    elif tax_regime == "OSNO_NDS5":
        nds = round(amount / 1.05 * 0.05, 2)
        revenue = round(amount - nds, 2)
        return {
            "regime": "OSNO_NDS5",
            "nds": nds,
            "revenue": revenue,
        }
    else:
        raise ValueError(f"Неизвестный режим: {tax_regime}")


# ── P&L ─────────────────────────────────────────────────────────────────────────

@dataclass
class PnL:
    ip_name: str
    regime: str
    contract_amount: float
    cost_of_sales: float        # себестоимость (по контрактам)
    operating_expenses: float   # общие расходы на ИП
    fot: float                  # фонд оплаты труда
    nds: float = 0.0
    tax_usn: float = 0.0
    revenue_ex_nds: float = 0.0
    net_profit: float = 0.0

    def __post_init__(self):
        if self.regime == "USN1":
            self.tax_usn = round(self.contract_amount * 0.01, 2)
            self.net_profit = round(
                self.contract_amount
                - self.cost_of_sales
                - self.operating_expenses
                - self.fot
                - self.tax_usn,
                2
            )
        elif self.regime == "OSNO_NDS5":
            self.nds = round(self.contract_amount / 1.05 * 0.05, 2)
            self.revenue_ex_nds = round(self.contract_amount - self.nds, 2)
            self.net_profit = round(
                self.revenue_ex_nds
                - self.cost_of_sales
                - self.operating_expenses
                - self.fot,
                2
            )


def calc_pnl(ip_id: int, year: int, month: int) -> PnL:
    """Считает P&L за месяц для одного ИП."""
    ip = db.get_ip(ip_id)

    # Доходы за месяц
    with db.get_conn() as conn:
        income_row = conn.execute(
            """SELECT COALESCE(SUM(i.amount), 0) as total
               FROM income i
               WHERE i.ip_id=?
                 AND strftime('%Y', i.income_date)=?
                 AND strftime('%m', i.income_date)=?""",
            (ip_id, str(year), f"{month:02d}")
        ).fetchone()

        # Себестоимость — расходы по контрактам
        cost_row = conn.execute(
            """SELECT COALESCE(SUM(amount), 0) as total
               FROM expenses
               WHERE ip_id=? AND type='contract'
                 AND strftime('%Y', expense_date)=?
                 AND strftime('%m', expense_date)=?""",
            (ip_id, str(year), f"{month:02d}")
        ).fetchone()

        # Общие расходы
        opex_row = conn.execute(
            """SELECT COALESCE(SUM(amount), 0) as total
               FROM expenses
               WHERE ip_id=? AND type='general'
                 AND strftime('%Y', expense_date)=?
                 AND strftime('%m', expense_date)=?""",
            (ip_id, str(year), f"{month:02d}")
        ).fetchone()

    fot = db.get_fot(ip_id, year, month)

    return PnL(
        ip_name=ip["short_name"],
        regime=ip["tax_regime"],
        contract_amount=income_row["total"],
        cost_of_sales=cost_row["total"],
        operating_expenses=opex_row["total"],
        fot=fot,
    )


def calc_pnl_summary(year: int, month: int) -> list[PnL]:
    """P&L по всем ИП за месяц."""
    return [calc_pnl(ip["id"], year, month) for ip in db.get_all_ip()]


# ── Лимиты ──────────────────────────────────────────────────────────────────────

def progress_bar(used: float, limit: float, width: int = 10) -> str:
    """
    Возвращает строку вида: ██████░░░░ 60%
    При ≥95% добавляет алерт ⚠️
    """
    if limit <= 0:
        return "░" * width + " 0%"
    pct = min(used / limit, 1.0)
    filled = round(pct * width)
    bar = "█" * filled + "░" * (width - filled)
    label = f"{bar} {pct:.0%}"
    if pct >= 0.95:
        label += " ⚠️"
    return label


def format_limits_text(year: int, month: int) -> str:
    """Текст для /лимиты — все счета с прогресс-барами."""
    rows = db.get_all_limits(year, month)
    lines = [f"📊 *Лимиты {month:02d}.{year}*\n"]
    for r in rows:
        lim = r["effective_limit"]
        inc = r["income_used"]
        wit = r["withdrawal_used"]
        adj = r["adjustment"]
        adj_str = f"  _(перенос: {adj:+,.0f} ₽)_" if adj else ""
        lines.append(
            f"*{r['short_name']} / {r['bank']}*{adj_str}\n"
            f"  Входящие:  {progress_bar(inc, lim)}  {inc:,.0f} / {lim:,.0f} ₽\n"
            f"  Снятие:    {progress_bar(wit, lim)}  {wit:,.0f} / {lim:,.0f} ₽\n"
        )
    return "\n".join(lines)


def check_limit_alert(account_id: int, year: int, month: int) -> Optional[str]:
    """Возвращает текст алерта если ≥95%, иначе None."""
    r = db.get_limits_monthly(account_id, year, month)
    lim = r["effective_limit"]
    if lim <= 0:
        return None
    msgs = []
    for label, used in [("входящих", r["income_used"]),
                         ("снятий",   r["withdrawal_used"])]:
        if used / lim >= 0.95:
            msgs.append(
                f"⚠️ Лимит {label} на счёте достиг "
                f"{used/lim:.0%} ({used:,.0f} / {lim:,.0f} ₽)"
            )
    return "\n".join(msgs) if msgs else None


# ── Закрытие месяца ─────────────────────────────────────────────────────────────

def close_month(year: int, month: int) -> list[dict]:
    """
    Начисляет налоги за месяц для всех ИП, переносит долги.
    Возвращает список {'ip_name', 'tax_type', 'accrued', 'prev_debt', 'total'}
    """
    results = []
    for ip in db.get_all_ip():
        pnl = calc_pnl(ip["id"], year, month)

        # налог текущего месяца
        if ip["tax_regime"] == "USN1":
            accrued = pnl.tax_usn
            tax_type = "USN1"
        else:
            accrued = pnl.nds
            tax_type = "NDS"

        # долг с предыдущего месяца
        prev_y, prev_m = (year - 1, 12) if month == 1 else (year, month - 1)
        prev_tax = db.get_taxes(ip["id"], prev_y, prev_m)
        prev_debt = prev_tax["debt"] if prev_tax else 0.0

        db.upsert_tax(ip["id"], year, month, tax_type, accrued, prev_debt)

        results.append({
            "ip_name":   ip["short_name"],
            "tax_type":  tax_type,
            "accrued":   accrued,
            "prev_debt": prev_debt,
            "total":     round(accrued + prev_debt, 2),
        })
    return results


def format_close_month_text(year: int, month: int) -> str:
    """Текст итогов закрытия месяца."""
    items = close_month(year, month)
    lines = [f"🔒 *Закрытие {month:02d}.{year}*\n"]
    for it in items:
        debt_str = f" + долг {it['prev_debt']:,.2f} ₽" if it["prev_debt"] else ""
        lines.append(
            f"*{it['ip_name']}* ({it['tax_type']})\n"
            f"  Начислено: {it['accrued']:,.2f} ₽{debt_str}\n"
            f"  К уплате:  *{it['total']:,.2f} ₽*\n"
        )
    return "\n".join(lines)


# ── Форматирование P&L ──────────────────────────────────────────────────────────

def format_pnl_text(pnl: PnL) -> str:
    if pnl.regime == "USN1":
        return (
            f"📈 *P&L — {pnl.ip_name} (УСН 1%)*\n\n"
            f"  Сумма контрактов:   {pnl.contract_amount:>12,.2f} ₽\n"
            f"  Себестоимость:     -{pnl.cost_of_sales:>12,.2f} ₽\n"
            f"  Общие расходы:     -{pnl.operating_expenses:>12,.2f} ₽\n"
            f"  ФОТ:               -{pnl.fot:>12,.2f} ₽\n"
            f"  Налог УСН 1%:      -{pnl.tax_usn:>12,.2f} ₽\n"
            f"{'─'*38}\n"
            f"  *Чистая прибыль:    {pnl.net_profit:>12,.2f} ₽*"
        )
    else:
        return (
            f"📈 *P&L — {pnl.ip_name} (ОСНО НДС 5%)*\n\n"
            f"  Сумма контрактов:   {pnl.contract_amount:>12,.2f} ₽\n"
            f"  НДС (5% вкл.):     -{pnl.nds:>12,.2f} ₽\n"
            f"{'─'*38}\n"
            f"  Выручка без НДС:    {pnl.revenue_ex_nds:>12,.2f} ₽\n"
            f"  Себестоимость:     -{pnl.cost_of_sales:>12,.2f} ₽\n"
            f"  Общие расходы:     -{pnl.operating_expenses:>12,.2f} ₽\n"
            f"  ФОТ:               -{pnl.fot:>12,.2f} ₽\n"
            f"{'─'*38}\n"
            f"  *Чистая прибыль:    {pnl.net_profit:>12,.2f} ₽*"
        )
