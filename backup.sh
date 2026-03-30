#!/bin/bash
# Бэкап finance.db — запускается cron каждый день в 03:00
# Хранит последние 30 копий

BACKUP_DIR="/opt/finance-bot/backups"
DB_FILE="/opt/finance-bot/finance.db"
DATE=$(date +%Y-%m-%d)

mkdir -p "$BACKUP_DIR"

# Копируем
cp "$DB_FILE" "$BACKUP_DIR/finance_$DATE.db"

# Удаляем бэкапы старше 30 дней
find "$BACKUP_DIR" -name "finance_*.db" -mtime +30 -delete

echo "[$DATE] Бэкап выполнен: $BACKUP_DIR/finance_$DATE.db"
