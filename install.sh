#!/bin/bash
# Установка Finance Bot на сервер Ubuntu
# Запуск: bash install.sh

set -e

APP_DIR="/opt/finance-bot"
SERVICE="finance-bot"

echo "=== 1. Создаём папку ==="
sudo mkdir -p "$APP_DIR/backups"
sudo mkdir -p "$APP_DIR/payments"
sudo chown -R ubuntu:ubuntu "$APP_DIR"

echo "=== 2. Копируем файлы ==="
cp bot.py db.py calculations.py schema.sql requirements.txt "$APP_DIR/"
cp backup.sh "$APP_DIR/"
chmod +x "$APP_DIR/backup.sh"

echo "=== 3. Создаём .env ==="
if [ ! -f "$APP_DIR/.env" ]; then
    cp .env.example "$APP_DIR/.env"
    echo ""
    echo "⚠️  Заполни файл $APP_DIR/.env своими токенами:"
    echo "    nano $APP_DIR/.env"
    echo ""
fi

echo "=== 4. Виртуальное окружение ==="
python3 -m venv "$APP_DIR/venv"
"$APP_DIR/venv/bin/pip" install --upgrade pip -q
"$APP_DIR/venv/bin/pip" install -r "$APP_DIR/requirements.txt" -q
echo "Зависимости установлены"

echo "=== 5. Инициализация БД ==="
cd "$APP_DIR"
"$APP_DIR/venv/bin/python" -c "import db; db.init_db(); print('БД создана')"

echo "=== 6. systemd сервис ==="
sudo cp finance-bot.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable "$SERVICE"
echo "Сервис зарегистрирован"

echo "=== 7. Cron бэкап (03:00 ежедневно) ==="
CRON_JOB="0 3 * * * /opt/finance-bot/backup.sh >> /opt/finance-bot/backups/backup.log 2>&1"
( crontab -l 2>/dev/null | grep -v "backup.sh"; echo "$CRON_JOB" ) | crontab -
echo "Cron настроен"

echo ""
echo "========================================"
echo "✅ Установка завершена!"
echo ""
echo "Следующие шаги:"
echo "  1. Заполни токены:  nano $APP_DIR/.env"
echo "  2. Запусти бота:    sudo systemctl start $SERVICE"
echo "  3. Проверь статус:  sudo systemctl status $SERVICE"
echo "  4. Логи:            journalctl -u $SERVICE -f"
echo "========================================"
