# Деплой на Oracle Cloud (Ubuntu 24.04, Docker)

Бот работает как отдельный docker-compose проект рядом с другими контейнерами; порты не публикуются.

```bash
# 1. код
git clone -b claude/new-branch-code-cleanup-bcymgd https://github.com/kukhmax/hype_bot.git ~/funding_arb_bot
cd ~/funding_arb_bot

# 2. проверка коннекторов на живых API (до запуска бота)
docker compose run --rm --no-deps bot python scripts/check_apis.py

# 3. секреты
cp .env.example .env && chmod 600 .env && nano .env   # TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
mkdir -p data logs && sudo chown 10002 data logs

# 4. запуск
docker compose up -d --build
docker compose logs -f --tail=50
```

Обновление: `git pull && docker compose up -d --build`. Остановка: `docker compose down`.
БД и логи лежат в `./data` и `./logs`; бэкап — копия `data/funding.db`.
Тесты внутри образа: `docker compose run --rm --no-deps bot pytest -q`.
