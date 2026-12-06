# Деплой на Oracle Cloud (Ubuntu 24.04, Docker)

Бот работает как отдельный docker-compose проект рядом с другими контейнерами; порты не публикуются.

```bash
# 1. код
git clone -b claude/new-branch-code-cleanup-bcymgd https://github.com/kukhmax/hype_bot.git ~/funding_arb_bot
cd ~/funding_arb_bot

# 2. папки данных ДО первого запуска контейнера: внутри он работает от uid 10002
mkdir -p data logs && sudo chown -R 10002:10002 data logs

# 3. секреты
cp .env.example .env && chmod 600 .env && nano .env   # TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID

# 3a. проверка коннекторов на живых API (после git pull пересобрать: docker compose build)
docker compose run --rm --no-deps bot python scripts/check_apis.py

# 4. запуск
docker compose up -d --build
docker compose logs -f --tail=50
```

Если контейнер перезапускается с `PermissionError` — права на папки: `docker compose down && sudo chown -R 10002:10002 data logs`.
Обновление: `git pull && docker compose up -d --build` (`docker compose run` использует уже собранный образ). Остановка: `docker compose down`.
БД и логи лежат в `./data` и `./logs`; бэкап — копия `data/funding.db`.
Тесты внутри образа: `docker compose run --rm --no-deps bot pytest -q`.
