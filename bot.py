"""
bot.py — Telegram-бот для управления финансами ИП
Запуск: python bot.py
"""

import os
import re
import json
import base64
import logging
from io import BytesIO
from datetime import datetime

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, BotCommand
from telegram.ext import (
    ApplicationBuilder, CommandHandler, CallbackQueryHandler,
    MessageHandler, ConversationHandler, ContextTypes, filters
)
from telegram.constants import ParseMode

from dotenv import load_dotenv
load_dotenv()
import db
import calculations as calc

# ── Логирование ─────────────────────────────────────────────────────────────────

logging.basicConfig(
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    level=logging.INFO
)
logger = logging.getLogger(__name__)

# ── Настройки из окружения ───────────────────────────────────────────────────────

BOT_TOKEN     = os.environ["BOT_TOKEN"]
OPENAI_KEY    = os.environ["OPENAI_API_KEY"]
ALLOWED_USER  = int(os.environ.get("ALLOWED_USER_ID", "0"))  # 0 = без ограничений

# ── Состояния диалогов ───────────────────────────────────────────────────────────

(
    # платёжка
    PAY_CONFIRM, PAY_EDIT,
    # /expense
    EXP_TYPE, EXP_IP, EXP_CONTRACT, EXP_CATEGORY, EXP_AMOUNT, EXP_CASH,
    # /fot
    FOT_IP, FOT_AMOUNT,
    # /withdrawal
    WIT_ACCOUNT, WIT_AMOUNT,
    # /edit
    EDIT_SELECT, EDIT_ACTION, EDIT_FIELD, EDIT_VALUE,
    # /close
    CLOSE_CONFIRM,
) = range(17)


# ── Вспомогательные ─────────────────────────────────────────────────────────────

def allowed(update: Update) -> bool:
    if ALLOWED_USER == 0:
        return True
    return update.effective_user.id == ALLOWED_USER

async def deny(update: Update):
    await update.message.reply_text("⛔ Доступ запрещён.")

def fmt(amount: float) -> str:
    return f"{amount:,.0f} ₽".replace(",", " ")

def current_ym():
    now = datetime.now()
    return now.year, now.month

def ip_keyboard(prefix: str) -> InlineKeyboardMarkup:
    buttons = [
        [InlineKeyboardButton(ip["short_name"], callback_data=f"{prefix}:{ip['id']}")]
        for ip in db.get_all_ip()
    ]
    return InlineKeyboardMarkup(buttons)

def accounts_keyboard(prefix: str, ip_id: int = None) -> InlineKeyboardMarkup:
    accounts = db.get_accounts(ip_id)
    buttons = [
        [InlineKeyboardButton(
            f"{acc['bank']} ···{acc['account_number'][-4:]}",
            callback_data=f"{prefix}:{acc['id']}"
        )]
        for acc in accounts
    ]
    return InlineKeyboardMarkup(buttons)


# ════════════════════════════════════════════════════════════════════════════════
# /start
# ════════════════════════════════════════════════════════════════════════════════

async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not allowed(update):
        return await deny(update)
    text = (
        "💼 *Финансовая система ИП*\n\n"
        "Доступные команды:\n"
        "📥 Отправь фото или PDF платёжки\n"
        "/expense — внести расход\n"
        "/fot — ввести ФОТ\n"
        "/withdrawal — снятие наличных\n"
        "/report — P&L за месяц\n"
        "/limits — состояние лимитов\n"
        "/taxes — налоги к уплате\n"
        "/close — закрытие месяца\n"
        "/edit — редактировать записи"
    )
    await update.message.reply_text(text, parse_mode=ParseMode.MARKDOWN)


# ════════════════════════════════════════════════════════════════════════════════
# /limits
# ════════════════════════════════════════════════════════════════════════════════

async def cmd_limits(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not allowed(update):
        return await deny(update)
    y, m = current_ym()
    text = calc.format_limits_text(y, m)
    await update.message.reply_text(text, parse_mode=ParseMode.MARKDOWN)


# ════════════════════════════════════════════════════════════════════════════════
# /taxes
# ════════════════════════════════════════════════════════════════════════════════

async def cmd_taxes(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not allowed(update):
        return await deny(update)
    y, m = current_ym()
    lines = [f"🧾 *Налоги {m:02d}.{y}*\n"]
    for ip in db.get_all_ip():
        row = db.get_taxes(ip["id"], y, m)
        if row:
            debt_str = f"\n  ⚠️ Долг: *{fmt(row['debt'])}*" if row["debt"] else ""
            lines.append(
                f"*{ip['short_name']}* ({row['tax_type']})\n"
                f"  Начислено: {fmt(row['accrued'])}\n"
                f"  Оплачено:  {fmt(row['paid'])}{debt_str}\n"
            )
        else:
            lines.append(f"*{ip['short_name']}* — нет данных за месяц\n")
    await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.MARKDOWN)


# ════════════════════════════════════════════════════════════════════════════════
# /report
# ════════════════════════════════════════════════════════════════════════════════

async def cmd_report(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not allowed(update):
        return await deny(update)
    y, m = current_ym()
    summaries = calc.calc_pnl_summary(y, m)
    for pnl in summaries:
        await update.message.reply_text(
            calc.format_pnl_text(pnl),
            parse_mode=ParseMode.MARKDOWN
        )


# ════════════════════════════════════════════════════════════════════════════════
# ПРИЁМ ПЛАТЁЖКИ (фото / PDF → GPT-4o → подтверждение → запись)
# ════════════════════════════════════════════════════════════════════════════════

async def ocr_payment(image_bytes: bytes, mime: str = "image/jpeg") -> dict:
    """Отправляет изображение в GPT-4o Vision, возвращает распознанные поля."""
    import httpx
    b64 = base64.b64encode(image_bytes).decode()
    payload = {
        "model": "gpt-4o",
        "max_tokens": 400,
        "messages": [{
            "role": "user",
            "content": [
                {"type": "image_url",
                 "image_url": {"url": f"data:{mime};base64,{b64}"}},
                {"type": "text",
                 "text": (
                     "Это платёжное поручение или скриншот оплаты. "
                     "Извлеки поля и верни только JSON: "
                     "amount (число без пробелов), "
                     "payer (плательщик), "
                     "purpose (назначение платежа), "
                     "date (дата YYYY-MM-DD). "
                     "Только JSON, без пояснений."
                 )}
            ]
        }]
    }
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.post(
            "https://api.openai.com/v1/chat/completions",
            headers={"Authorization": f"Bearer {OPENAI_KEY}"},
            json=payload
        )
    raw = resp.json()["choices"][0]["message"]["content"]
    clean = re.sub(r"```json|```", "", raw).strip()
    return json.loads(clean)


async def handle_payment(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """Получаем фото или документ — запускаем распознавание."""
    if not allowed(update):
        return await deny(update)

    msg = update.message
    await msg.reply_text("🔍 Распознаю платёжку...")

    if msg.photo:
        tg_file = await msg.photo[-1].get_file()
        mime = "image/jpeg"
    elif msg.document:
        tg_file = await msg.document.get_file()
        mime = msg.document.mime_type or "image/jpeg"
    else:
        return

    buf = BytesIO()
    await tg_file.download_to_memory(buf)
    image_bytes = buf.getvalue()

    # Сохраняем локально
    os.makedirs("payments", exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    save_path = f"payments/{ts}.jpg"
    with open(save_path, "wb") as f:
        f.write(image_bytes)

    try:
        ocr = await ocr_payment(image_bytes, mime)
    except Exception as e:
        await msg.reply_text(f"❌ Ошибка распознавания: {e}")
        return ConversationHandler.END

    ctx.user_data["ocr"] = ocr
    ctx.user_data["image_path"] = save_path

    amount  = ocr.get("amount", "?")
    payer   = ocr.get("payer", "?")
    date    = ocr.get("date", "?")
    purpose = ocr.get("purpose", "?")

    text = (
        f"📄 *Распознано:*\n\n"
        f"  Сумма:      *{amount} ₽*\n"
        f"  Плательщик: {payer}\n"
        f"  Дата:       {date}\n"
        f"  Назначение: {purpose}\n\n"
        f"Всё верно?"
    )
    keyboard = InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ Да",         callback_data="pay:ok"),
        InlineKeyboardButton("✏️ Изменить",   callback_data="pay:edit"),
        InlineKeyboardButton("❌ Отмена",     callback_data="pay:cancel"),
    ]])
    await msg.reply_text(text, parse_mode=ParseMode.MARKDOWN, reply_markup=keyboard)
    return PAY_CONFIRM


async def pay_confirm_cb(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    action = q.data.split(":")[1]

    if action == "cancel":
        ctx.user_data.clear()
        await q.edit_message_text("❌ Отменено.")
        return ConversationHandler.END

    if action == "edit":
        await q.edit_message_text(
            "Введи исправленные данные через `|`:\n"
            "`сумма | плательщик | дата YYYY-MM-DD`",
            parse_mode=ParseMode.MARKDOWN
        )
        return PAY_EDIT

    # ok — выбираем ИП
    await q.edit_message_text("Выбери ИП:", reply_markup=ip_keyboard("pay_ip"))
    return PAY_CONFIRM


async def pay_edit_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """Пользователь ввёл исправления вручную."""
    parts = [p.strip() for p in update.message.text.split("|")]
    ocr = ctx.user_data.setdefault("ocr", {})
    if len(parts) >= 1:
        try:
            ocr["amount"] = float(parts[0].replace(" ", "").replace(",", "."))
        except ValueError:
            pass
    if len(parts) >= 2:
        ocr["payer"] = parts[1]
    if len(parts) >= 3:
        ocr["date"] = parts[2]

    await update.message.reply_text("Выбери ИП:", reply_markup=ip_keyboard("pay_ip"))
    return PAY_CONFIRM


async def pay_ip_cb(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    ctx.user_data["ip_id"] = int(q.data.split(":")[1])
    await q.edit_message_text(
        "Выбери счёт:",
        reply_markup=accounts_keyboard("pay_acc", ctx.user_data["ip_id"])
    )
    return PAY_CONFIRM


async def pay_acc_cb(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()

    account_id = int(q.data.split(":")[1])
    ip_id      = ctx.user_data["ip_id"]
    ocr        = ctx.user_data["ocr"]
    image_path = ctx.user_data.get("image_path")

    amount      = float(str(ocr.get("amount", 0)).replace(" ", ""))
    income_date = ocr.get("date") or datetime.now().strftime("%Y-%m-%d")
    payer       = ocr.get("payer", "Неизвестно")
    purpose     = ocr.get("purpose", "")

    # Создаём контракт → доход
    contractor_id = db.get_or_create_contractor(payer)
    contract_id = db.create_contract(
        ip_id=ip_id, account_id=account_id,
        amount=amount, contractor_id=contractor_id,
        description=purpose, contract_date=income_date,
    )
    db.update_contract_status(contract_id, "RECEIVED")
    income_id = db.create_income(
        contract_id=contract_id, account_id=account_id,
        ip_id=ip_id, amount=amount,
        income_date=income_date, image_path=image_path, ocr_raw=ocr,
    )
    db.update_contract_status(contract_id, "CONFIRMED")

    # Проверяем алерт лимита
    y, m = db._ym(income_date)
    alert = calc.check_limit_alert(account_id, y, m)
    text = f"✅ Доход записан (#{income_id}), сумма {fmt(amount)}"
    if alert:
        text += f"\n\n{alert}"

    await q.edit_message_text(text, parse_mode=ParseMode.MARKDOWN)

    # Спрашиваем про рабочих
    keyboard = InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ Да, передал",  callback_data=f"cashpaid:yes:{contract_id}"),
        InlineKeyboardButton("⏳ Ещё нет",      callback_data="cashpaid:skip"),
    ]])
    await q.message.reply_text("💸 Уже передал деньги рабочим?", reply_markup=keyboard)
    ctx.user_data.clear()
    return ConversationHandler.END


async def cashpaid_cb(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    parts = q.data.split(":")
    if parts[1] == "skip":
        await q.edit_message_text("⏳ Ок, отметь позже через /edit.")
    else:
        await q.edit_message_text("✅ Отмечено.")
    return ConversationHandler.END


# Conversation handler для платёжки
payment_conv = ConversationHandler(
    entry_points=[
        MessageHandler(filters.PHOTO | filters.Document.ALL, handle_payment)
    ],
    states={
        PAY_CONFIRM: [
            CallbackQueryHandler(pay_confirm_cb, pattern="^pay:"),
            CallbackQueryHandler(pay_ip_cb,      pattern="^pay_ip:"),
            CallbackQueryHandler(pay_acc_cb,     pattern="^pay_acc:"),
        ],
        PAY_EDIT: [
            MessageHandler(filters.TEXT & ~filters.COMMAND, pay_edit_text)
        ],
    },
    fallbacks=[CommandHandler("start", cmd_start)],
    per_message=False,
)



# ════════════════════════════════════════════════════════════════════════════════
# /expense
# ════════════════════════════════════════════════════════════════════════════════

EXPENSE_CATEGORIES = {
    "contract": ["Оплата рабочим", "Материалы", "Субподряд", "Транспорт", "Другое"],
    "general":  ["Аренда", "Связь", "Бухгалтер", "Реклама", "Канцелярия", "Другое"],
}

async def cmd_expense(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not allowed(update):
        return await deny(update)
    keyboard = InlineKeyboardMarkup([[
        InlineKeyboardButton("📋 По контракту", callback_data="exp_type:contract"),
        InlineKeyboardButton("🏢 Общий",        callback_data="exp_type:general"),
    ]])
    await update.message.reply_text("Тип расхода:", reply_markup=keyboard)
    return EXP_TYPE


async def exp_type_cb(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    ctx.user_data["exp_type"] = q.data.split(":")[1]
    await q.edit_message_text("Выбери ИП:", reply_markup=ip_keyboard("exp_ip"))
    return EXP_IP


async def exp_ip_cb(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    ctx.user_data["exp_ip"] = int(q.data.split(":")[1])

    if ctx.user_data["exp_type"] == "contract":
        # Показываем активные контракты этого ИП
        with db.get_conn() as conn:
            contracts = conn.execute(
                """SELECT c.id, c.amount, c.contract_date, co.name
                   FROM contracts c
                   LEFT JOIN contractors co ON co.id=c.contractor_id
                   WHERE c.ip_id=? AND c.status IN ('CONFIRMED','EXECUTED')
                   ORDER BY c.contract_date DESC LIMIT 10""",
                (ctx.user_data["exp_ip"],)
            ).fetchall()

        if not contracts:
            await q.edit_message_text("❌ Нет активных контрактов для этого ИП.")
            return ConversationHandler.END

        buttons = [
            [InlineKeyboardButton(
                f"{c['name'] or '—'} / {fmt(c['amount'])} / {c['contract_date']}",
                callback_data=f"exp_contract:{c['id']}"
            )]
            for c in contracts
        ]
        await q.edit_message_text("Выбери контракт:", reply_markup=InlineKeyboardMarkup(buttons))
        return EXP_CONTRACT
    else:
        return await _ask_exp_category(q, ctx)


async def exp_contract_cb(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    ctx.user_data["exp_contract"] = int(q.data.split(":")[1])
    return await _ask_exp_category(q, ctx)


async def _ask_exp_category(q, ctx):
    exp_type = ctx.user_data["exp_type"]
    cats = EXPENSE_CATEGORIES[exp_type]
    buttons = [[InlineKeyboardButton(c, callback_data=f"exp_cat:{c}")] for c in cats]
    await q.edit_message_text("Категория расхода:", reply_markup=InlineKeyboardMarkup(buttons))
    return EXP_CATEGORY


async def exp_category_cb(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    ctx.user_data["exp_category"] = q.data.split(":", 1)[1]
    await q.edit_message_text("Введи сумму расхода (₽):")
    return EXP_AMOUNT


async def exp_amount_msg(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    try:
        amount = float(update.message.text.replace(" ", "").replace(",", "."))
    except ValueError:
        await update.message.reply_text("❌ Введи число, например: 15000")
        return EXP_AMOUNT

    ctx.user_data["exp_amount"] = amount
    category = ctx.user_data["exp_category"]

    # Если оплата рабочим — спрашиваем про наличку
    if category == "Оплата рабочим":
        keyboard = InlineKeyboardMarkup([[
            InlineKeyboardButton("✅ Да, передал",  callback_data="exp_cash:yes"),
            InlineKeyboardButton("⏳ Ещё нет",      callback_data="exp_cash:no"),
        ]])
        await update.message.reply_text(
            f"Сумма {fmt(amount)}. Уже передал наличные рабочим?",
            reply_markup=keyboard
        )
        return EXP_CASH
    else:
        return await _save_expense(update, ctx, cash_paid=False)


async def exp_cash_cb(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    cash_paid = q.data.split(":")[1] == "yes"
    result = await _save_expense(q, ctx, cash_paid=cash_paid)
    return result


async def _save_expense(msg_or_q, ctx, cash_paid: bool):
    """Сохраняем расход и отвечаем пользователю."""
    ip_id      = ctx.user_data["exp_ip"]
    exp_type   = ctx.user_data["exp_type"]
    category   = ctx.user_data["exp_category"]
    amount     = ctx.user_data["exp_amount"]
    contract_id = ctx.user_data.get("exp_contract")
    needs_cash = category == "Оплата рабочим"

    exp_id = db.create_expense(
        ip_id=ip_id,
        type_=exp_type,
        category=category,
        amount=amount,
        contract_id=contract_id,
        needs_cash=needs_cash,
    )
    if needs_cash and cash_paid:
        db.mark_cash_paid(exp_id)

    text = f"✅ Расход записан (#{exp_id})\n{category} — {fmt(amount)}"
    if needs_cash and not cash_paid:
        text += "\n⏳ Наличные ещё не переданы — отметь через /edit"

    if hasattr(msg_or_q, "edit_message_text"):
        await msg_or_q.edit_message_text(text)
    else:
        await msg_or_q.reply_text(text)

    ctx.user_data.clear()
    return ConversationHandler.END


expense_conv = ConversationHandler(
    entry_points=[CommandHandler("expense", cmd_expense)],
    states={
        EXP_TYPE:     [CallbackQueryHandler(exp_type_cb,     pattern="^exp_type:")],
        EXP_IP:       [CallbackQueryHandler(exp_ip_cb,       pattern="^exp_ip:")],
        EXP_CONTRACT: [CallbackQueryHandler(exp_contract_cb, pattern="^exp_contract:")],
        EXP_CATEGORY: [CallbackQueryHandler(exp_category_cb, pattern="^exp_cat:")],
        EXP_AMOUNT:   [MessageHandler(filters.TEXT & ~filters.COMMAND, exp_amount_msg)],
        EXP_CASH:     [CallbackQueryHandler(exp_cash_cb,     pattern="^exp_cash:")],
    },
    fallbacks=[CommandHandler("start", cmd_start)],
    per_message=False,
)


# ════════════════════════════════════════════════════════════════════════════════
# /fot
# ════════════════════════════════════════════════════════════════════════════════

async def cmd_fot(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not allowed(update):
        return await deny(update)
    await update.message.reply_text("Выбери ИП:", reply_markup=ip_keyboard("fot_ip"))
    return FOT_IP


async def fot_ip_cb(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    ctx.user_data["fot_ip"] = int(q.data.split(":")[1])
    y, m = current_ym()
    current = db.get_fot(ctx.user_data["fot_ip"], y, m)
    hint = f" (сейчас: {fmt(current)})" if current else ""
    await q.edit_message_text(f"Введи сумму ФОТ за {m:02d}.{y}{hint} (₽):")
    return FOT_AMOUNT


async def fot_amount_msg(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    try:
        amount = float(update.message.text.replace(" ", "").replace(",", "."))
    except ValueError:
        await update.message.reply_text("❌ Введи число, например: 120000")
        return FOT_AMOUNT

    ip_id = ctx.user_data["fot_ip"]
    y, m  = current_ym()
    db.upsert_fot(ip_id, y, m, amount)
    ip = db.get_ip(ip_id)
    await update.message.reply_text(
        f"✅ ФОТ записан: {ip['short_name']} — {fmt(amount)} за {m:02d}.{y}"
    )
    ctx.user_data.clear()
    return ConversationHandler.END


fot_conv = ConversationHandler(
    entry_points=[CommandHandler("fot", cmd_fot)],
    states={
        FOT_IP:     [CallbackQueryHandler(fot_ip_cb,    pattern="^fot_ip:")],
        FOT_AMOUNT: [MessageHandler(filters.TEXT & ~filters.COMMAND, fot_amount_msg)],
    },
    fallbacks=[CommandHandler("start", cmd_start)],
    per_message=False,
)


# ════════════════════════════════════════════════════════════════════════════════
# /withdrawal
# ════════════════════════════════════════════════════════════════════════════════

async def cmd_withdrawal(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not allowed(update):
        return await deny(update)
    await update.message.reply_text("Со какого счёта?", reply_markup=accounts_keyboard("wit_acc"))
    return WIT_ACCOUNT


async def wit_account_cb(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    ctx.user_data["wit_account"] = int(q.data.split(":")[1])
    await q.edit_message_text("Введи сумму снятия (₽):")
    return WIT_AMOUNT


async def wit_amount_msg(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    try:
        amount = float(update.message.text.replace(" ", "").replace(",", "."))
    except ValueError:
        await update.message.reply_text("❌ Введи число, например: 50000")
        return WIT_AMOUNT

    account_id = ctx.user_data["wit_account"]
    acc = db.get_account(account_id)
    wit_id = db.create_withdrawal(
        account_id=account_id,
        ip_id=acc["ip_id"],
        amount=amount,
    )
    y, m = current_ym()
    alert = calc.check_limit_alert(account_id, y, m)
    text = f"✅ Снятие записано (#{wit_id}): {fmt(amount)} / {acc['bank']} ···{acc['account_number'][-4:]}"
    if alert:
        text += f"\n\n{alert}"
    await update.message.reply_text(text)
    ctx.user_data.clear()
    return ConversationHandler.END


withdrawal_conv = ConversationHandler(
    entry_points=[CommandHandler("withdrawal", cmd_withdrawal)],
    states={
        WIT_ACCOUNT: [CallbackQueryHandler(wit_account_cb, pattern="^wit_acc:")],
        WIT_AMOUNT:  [MessageHandler(filters.TEXT & ~filters.COMMAND, wit_amount_msg)],
    },
    fallbacks=[CommandHandler("start", cmd_start)],
    per_message=False,
)


# ════════════════════════════════════════════════════════════════════════════════
# /edit
# ════════════════════════════════════════════════════════════════════════════════

EDIT_FIELD_LABELS = {
    "income":           {"amount": "Сумма", "income_date": "Дата"},
    "expenses":         {"amount": "Сумма", "category": "Категория", "expense_date": "Дата"},
    "cash_withdrawals": {"amount": "Сумма", "withdrawal_date": "Дата"},
    "contracts":        {"amount": "Сумма", "description": "Описание"},
    "fot":              {"amount": "Сумма"},
}

TABLE_LABELS = {
    "income": "Доход",
    "expenses": "Расход",
    "cash_withdrawals": "Снятие",
}

async def cmd_edit(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not allowed(update):
        return await deny(update)
    records = db.get_recent_records(10)
    if not records:
        await update.message.reply_text("Нет записей для редактирования.")
        return ConversationHandler.END

    buttons = [
        [InlineKeyboardButton(
            f"{TABLE_LABELS.get(r['tbl'], r['tbl'])} | {r['label']}",
            callback_data=f"edit_sel:{r['tbl']}:{r['id']}"
        )]
        for r in records
    ]
    await update.message.reply_text(
        "Последние записи — выбери что исправить:",
        reply_markup=InlineKeyboardMarkup(buttons)
    )
    return EDIT_SELECT


async def edit_select_cb(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    _, tbl, rec_id = q.data.split(":")
    ctx.user_data["edit_tbl"] = tbl
    ctx.user_data["edit_id"]  = int(rec_id)

    keyboard = InlineKeyboardMarkup([[
        InlineKeyboardButton("✏️ Изменить", callback_data="edit_act:update"),
        InlineKeyboardButton("🗑 Удалить",  callback_data="edit_act:delete"),
    ]])
    await q.edit_message_text("Что сделать с записью?", reply_markup=keyboard)
    return EDIT_ACTION


async def edit_action_cb(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    action = q.data.split(":")[1]

    if action == "delete":
        db.delete_record(ctx.user_data["edit_tbl"], ctx.user_data["edit_id"])
        await q.edit_message_text("🗑 Запись удалена.")
        ctx.user_data.clear()
        return ConversationHandler.END

    # update — показываем доступные поля
    tbl = ctx.user_data["edit_tbl"]
    fields = EDIT_FIELD_LABELS.get(tbl, {})
    buttons = [
        [InlineKeyboardButton(label, callback_data=f"edit_fld:{key}")]
        for key, label in fields.items()
    ]
    await q.edit_message_text("Какое поле изменить?", reply_markup=InlineKeyboardMarkup(buttons))
    return EDIT_FIELD


async def edit_field_cb(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    ctx.user_data["edit_field"] = q.data.split(":")[1]
    await q.edit_message_text("Введи новое значение:")
    return EDIT_VALUE


async def edit_value_msg(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    tbl   = ctx.user_data["edit_tbl"]
    rec_id = ctx.user_data["edit_id"]
    field = ctx.user_data["edit_field"]
    value = update.message.text.strip()

    # Конвертируем если нужно
    if field == "amount":
        try:
            value = float(value.replace(" ", "").replace(",", "."))
        except ValueError:
            await update.message.reply_text("❌ Введи число.")
            return EDIT_VALUE

    db.update_field(tbl, rec_id, field, value)
    await update.message.reply_text("✅ Запись обновлена.")
    ctx.user_data.clear()
    return ConversationHandler.END


edit_conv = ConversationHandler(
    entry_points=[CommandHandler("edit", cmd_edit)],
    states={
        EDIT_SELECT: [CallbackQueryHandler(edit_select_cb, pattern="^edit_sel:")],
        EDIT_ACTION: [CallbackQueryHandler(edit_action_cb, pattern="^edit_act:")],
        EDIT_FIELD:  [CallbackQueryHandler(edit_field_cb,  pattern="^edit_fld:")],
        EDIT_VALUE:  [MessageHandler(filters.TEXT & ~filters.COMMAND, edit_value_msg)],
    },
    fallbacks=[CommandHandler("start", cmd_start)],
    per_message=False,
)


# ════════════════════════════════════════════════════════════════════════════════
# /close
# ════════════════════════════════════════════════════════════════════════════════

async def cmd_close(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not allowed(update):
        return await deny(update)
    y, m = current_ym()
    text = calc.format_close_month_text(y, m)
    keyboard = InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ Налоги оплачены",  callback_data=f"close:paid:{y}:{m}"),
        InlineKeyboardButton("❌ Ещё не оплачены", callback_data=f"close:debt:{y}:{m}"),
    ]])
    await update.message.reply_text(text, parse_mode=ParseMode.MARKDOWN, reply_markup=keyboard)
    return CLOSE_CONFIRM


async def close_confirm_cb(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    parts = q.data.split(":")
    action, y, m = parts[1], int(parts[2]), int(parts[3])

    if action == "paid":
        for ip in db.get_all_ip():
            row = db.get_taxes(ip["id"], y, m)
            if row and row["debt"] > 0:
                db.mark_tax_paid(ip["id"], y, m, row["debt"])
        await q.edit_message_text(f"✅ Месяц {m:02d}.{y} закрыт. Налоги отмечены оплаченными.")
    else:
        await q.edit_message_text(
            f"📌 Месяц {m:02d}.{y} закрыт. Долг перенесён на следующий месяц."
        )
    return ConversationHandler.END


close_conv = ConversationHandler(
    entry_points=[CommandHandler("close", cmd_close)],
    states={
        CLOSE_CONFIRM: [CallbackQueryHandler(close_confirm_cb, pattern="^close:")],
    },
    fallbacks=[CommandHandler("start", cmd_start)],
    per_message=False,
)

# ════════════════════════════════════════════════════════════════════════════════
# ТОЧКА ВХОДА (временная — будет расширяться)
# ════════════════════════════════════════════════════════════════════════════════

def main():
    db.init_db()
    app = ApplicationBuilder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("start",    cmd_start))
    app.add_handler(CommandHandler("limits",   cmd_limits))
    app.add_handler(CommandHandler("taxes",   cmd_taxes))
    app.add_handler(CommandHandler("report",    cmd_report))
    app.add_handler(payment_conv)
    app.add_handler(expense_conv)
    app.add_handler(fot_conv)
    app.add_handler(withdrawal_conv)
    app.add_handler(edit_conv)
    app.add_handler(close_conv)
    app.add_handler(CallbackQueryHandler(cashpaid_cb, pattern="^cashpaid:"))

    # Устанавливаем меню команд
    async def set_commands(app):
        await app.bot.set_my_commands([
            BotCommand("start",      "🏠 Главное меню"),
            BotCommand("expense",    "💸 Внести расход"),
            BotCommand("fot",        "👷 Ввести ФОТ"),
            BotCommand("withdrawal", "💵 Снятие наличных"),
            BotCommand("report",     "📈 P&L за месяц"),
            BotCommand("limits",     "📊 Лимиты"),
            BotCommand("taxes",      "🧾 Налоги"),
            BotCommand("close",      "🔒 Закрыть месяц"),
            BotCommand("edit",       "✏️ Исправить запись"),
        ])
    app.post_init = set_commands
    logger.info("Бот запущен — все команды подключены")
    app.run_polling()


if __name__ == "__main__":
    main()
