# Funding Arbitrage Bot

Фандинг-арбитраж между Hyperliquid, Lighter и Extended. План: `docs/plan.md`.

## Статус
- [x] **Этап 1** — сбор данных: коннекторы, нормализация тикеров/APR, SQLite, планировщик.
- [ ] Этап 2 — сканер и сигналы в Telegram
- [ ] Этап 3 — сопровождение позиций
- [ ] Этап 4 — автоторговля

## Запуск
```
pip install -r requirements.txt
cp .env.example .env
python main.py
pytest
```

## Важно проверить перед боевым запуском
Коннекторы используют публичный REST (aiohttp) вместо SDK — для чтения данных SDK не нужны;
SDK (`hyperliquid-python-sdk`, `lighter`, `x10-python-trading`) подключим на этапе 4 для торговли.
Форматы ответов написаны по документации и **не проверены на живых API** (в среде разработки
доступ к биржам был закрыт). Сверить: эндпоинты, поля, интервалы фандинга
(`config.yaml: funding_interval_hours`), единицы ставки Lighter, комиссии и rate limits.
