-- ============================================================
-- Финансовая система ИП — схема SQLite v1.0
-- ============================================================

PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

-- ------------------------------------------------------------
-- 1. ИП (справочник)
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS ip (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    short_name  TEXT    NOT NULL UNIQUE,          -- Аслан, Асхаб, Чамаев, Бачаков
    full_name   TEXT    NOT NULL,                 -- ИП Усумов Аслан Вахитаевич
    inn         TEXT    NOT NULL UNIQUE,
    ogrnip      TEXT,
    tax_regime  TEXT    NOT NULL                  -- 'USN1' | 'OSNO_NDS5'
                CHECK (tax_regime IN ('USN1', 'OSNO_NDS5')),
    is_active   INTEGER NOT NULL DEFAULT 1,
    created_at  TEXT    NOT NULL DEFAULT (datetime('now'))
);

-- ------------------------------------------------------------
-- 2. Банковские счета
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS accounts (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    ip_id           INTEGER NOT NULL REFERENCES ip(id),
    bank            TEXT    NOT NULL,             -- 'Сбербанк' | 'Альфа-Банк'
    account_number  TEXT    NOT NULL UNIQUE,
    monthly_limit   INTEGER NOT NULL,             -- одна цифра — два счётчика
    is_active       INTEGER NOT NULL DEFAULT 1,
    created_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_accounts_ip ON accounts(ip_id);

-- ------------------------------------------------------------
-- 3. Контрагенты
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS contractors (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT    NOT NULL,
    inn         TEXT    UNIQUE,
    created_at  TEXT    NOT NULL DEFAULT (datetime('now'))
);

-- ------------------------------------------------------------
-- 4. Контракты
-- Один контракт = один платёж
-- Статусы: WAITING → RECEIVED → CONFIRMED → EXECUTED → CLOSED
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS contracts (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    ip_id           INTEGER NOT NULL REFERENCES ip(id),
    account_id      INTEGER NOT NULL REFERENCES accounts(id),
    contractor_id   INTEGER          REFERENCES contractors(id),
    amount          REAL    NOT NULL CHECK (amount > 0),
    status          TEXT    NOT NULL DEFAULT 'WAITING'
                    CHECK (status IN ('WAITING','RECEIVED','CONFIRMED','EXECUTED','CLOSED')),
    contract_date   TEXT    NOT NULL,             -- ISO 8601: YYYY-MM-DD
    payment_date    TEXT,                         -- заполняется при получении
    description     TEXT,
    created_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_contracts_ip     ON contracts(ip_id);
CREATE INDEX IF NOT EXISTS idx_contracts_status ON contracts(status);
CREATE INDEX IF NOT EXISTS idx_contracts_date   ON contracts(contract_date);

-- ------------------------------------------------------------
-- 5. Доходы / поступления
-- Создаётся при подтверждении платёжки
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS income (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    contract_id      INTEGER NOT NULL REFERENCES contracts(id),
    account_id       INTEGER NOT NULL REFERENCES accounts(id),
    ip_id            INTEGER NOT NULL REFERENCES ip(id),
    amount           REAL    NOT NULL CHECK (amount > 0),
    income_date      TEXT    NOT NULL,
    -- GPT-4o распознавание
    image_path       TEXT,                        -- путь к файлу платёжки
    ocr_raw          TEXT,                        -- JSON-ответ GPT
    created_at       TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_income_ip   ON income(ip_id);
CREATE INDEX IF NOT EXISTS idx_income_date ON income(income_date);

-- ------------------------------------------------------------
-- 6. Расходы (по контракту + общие + ФОТ — единая таблица)
-- type: 'contract' | 'general'
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS expenses (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    ip_id           INTEGER NOT NULL REFERENCES ip(id),
    contract_id     INTEGER          REFERENCES contracts(id), -- только для type='contract'
    type            TEXT    NOT NULL
                    CHECK (type IN ('contract', 'general')),
    category        TEXT    NOT NULL,             -- оплата рабочих / аренда / связь / бухгалтер / ...
    amount          REAL    NOT NULL CHECK (amount > 0),
    expense_date    TEXT    NOT NULL,
    notes           TEXT,
    -- признак: требует ли снятия наличных (оплата рабочим)
    needs_cash      INTEGER NOT NULL DEFAULT 0,
    cash_paid       INTEGER NOT NULL DEFAULT 0,   -- 0=ещё нет, 1=передал
    created_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_expenses_ip       ON expenses(ip_id);
CREATE INDEX IF NOT EXISTS idx_expenses_contract ON expenses(contract_id);
CREATE INDEX IF NOT EXISTS idx_expenses_date     ON expenses(expense_date);

-- ------------------------------------------------------------
-- 7. ФОТ — одна сумма на ИП за месяц
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS fot (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ip_id       INTEGER NOT NULL REFERENCES ip(id),
    year        INTEGER NOT NULL,
    month       INTEGER NOT NULL CHECK (month BETWEEN 1 AND 12),
    amount      REAL    NOT NULL CHECK (amount > 0),
    created_at  TEXT    NOT NULL DEFAULT (datetime('now')),
    UNIQUE (ip_id, year, month)                   -- один ФОТ на ИП на месяц
);

CREATE INDEX IF NOT EXISTS idx_fot_ip ON fot(ip_id);

-- ------------------------------------------------------------
-- 8. Снятия наличных
-- Считается в лимите снятия (withdrawal_used)
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cash_withdrawals (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id      INTEGER NOT NULL REFERENCES accounts(id),
    ip_id           INTEGER NOT NULL REFERENCES ip(id),
    amount          REAL    NOT NULL CHECK (amount > 0),
    withdrawal_date TEXT    NOT NULL,
    notes           TEXT,
    created_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_withdrawals_account ON cash_withdrawals(account_id);
CREATE INDEX IF NOT EXISTS idx_withdrawals_date    ON cash_withdrawals(withdrawal_date);

-- ------------------------------------------------------------
-- 9. Налоги по месяцам
-- debt — нарастающий итог неоплаченных
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS taxes (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ip_id       INTEGER NOT NULL REFERENCES ip(id),
    year        INTEGER NOT NULL,
    month       INTEGER NOT NULL CHECK (month BETWEEN 1 AND 12),
    tax_type    TEXT    NOT NULL
                CHECK (tax_type IN ('USN1', 'NDS')),
    accrued     REAL    NOT NULL DEFAULT 0,       -- начислено за месяц
    paid        REAL    NOT NULL DEFAULT 0,       -- оплачено
    debt        REAL    NOT NULL DEFAULT 0,       -- долг нарастающим итогом (если не оплачено)
    is_closed   INTEGER NOT NULL DEFAULT 0,
    closed_at   TEXT,
    created_at  TEXT    NOT NULL DEFAULT (datetime('now')),
    UNIQUE (ip_id, year, month)
);

CREATE INDEX IF NOT EXISTS idx_taxes_ip ON taxes(ip_id);

-- ------------------------------------------------------------
-- 10. Лимиты по месяцам
-- effective_limit = monthly_limit + adjustment (adjustment ≤ 0 при превышении)
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS limits_monthly (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id       INTEGER NOT NULL REFERENCES accounts(id),
    year             INTEGER NOT NULL,
    month            INTEGER NOT NULL CHECK (month BETWEEN 1 AND 12),
    base_limit       INTEGER NOT NULL,            -- из accounts.monthly_limit
    adjustment       INTEGER NOT NULL DEFAULT 0,  -- перенос превышения (отрицательное)
    effective_limit  INTEGER NOT NULL,            -- base_limit + adjustment
    income_used      REAL    NOT NULL DEFAULT 0,  -- сколько вошло
    withdrawal_used  REAL    NOT NULL DEFAULT 0,  -- сколько снято
    created_at       TEXT    NOT NULL DEFAULT (datetime('now')),
    UNIQUE (account_id, year, month)
);

CREATE INDEX IF NOT EXISTS idx_limits_account ON limits_monthly(account_id);

-- ------------------------------------------------------------
-- 11. Лог изменений
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS edit_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    table_name  TEXT    NOT NULL,
    record_id   INTEGER NOT NULL,
    field_name  TEXT,
    old_value   TEXT,
    new_value   TEXT,
    action      TEXT    NOT NULL
                CHECK (action IN ('UPDATE', 'DELETE')),
    changed_at  TEXT    NOT NULL DEFAULT (datetime('now')),
    tg_user_id  INTEGER
);

CREATE INDEX IF NOT EXISTS idx_editlog_table ON edit_log(table_name, record_id);

-- ============================================================
-- НАЧАЛЬНЫЕ ДАННЫЕ
-- ============================================================

-- ИП
INSERT OR IGNORE INTO ip (short_name, full_name, inn, ogrnip, tax_regime) VALUES
    ('Аслан',   'ИП Усумов Аслан Вахитаевич',           '201209653633', '320203600034481', 'OSNO_NDS5'),
    ('Асхаб',   'ИП Усумов Асхаб Вахитаевич',           '201405882728', '324200000036740', 'USN1'),
    ('Чамаев',  'ИП Чамаев Акроман Абдулбекович',        '201209783946', '324200000040249', 'USN1'),
    ('Бачаков', 'ИП Бачаков Турпал-Хамзат Русланович',   '201502775979', '324200000065240', 'USN1');

-- Счета
INSERT OR IGNORE INTO accounts (ip_id, bank, account_number, monthly_limit) VALUES
    (1, 'Сбербанк',   '40802810160360029011', 1500000),  -- Аслан / ОСНО
    (2, 'Альфа-Банк', '40802810001520000507', 3500000),  -- Асхаб / Альфа
    (2, 'Сбербанк',   '40802810560540001860', 1500000),  -- Асхаб / Сбер
    (3, 'Альфа-Банк', '40802810156070003041', 3000000),  -- Чамаев
    (4, 'Альфа-Банк', '40802810556070000903', 3000000);  -- Бачаков

