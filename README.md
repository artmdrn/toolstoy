# 🔧 Toolstoy Bot

Telegram-бот для обмена инструментами в районе. Фото → AI распознаёт → сосед одалживает.

## Запуск за 5 минут

### 1. Получи токены

- **BotFather** → `/newbot` → скопируй `BOT_TOKEN`
- **Anthropic** → https://console.anthropic.com → API key

### 2. Настрой окружение

```bash
cp .env.example .env
# вставь токены в .env
```

`.env`:
```
BOT_TOKEN=7123456789:AAF...
ANTHROPIC_API_KEY=sk-ant-...
DB_PATH=toolstoy.db
```

### 3. Установи и запусти

```bash
python -m venv venv
source venv/bin/activate       # Windows: venv\Scripts\activate
pip install -r requirements.txt
python bot.py
```

База данных создаётся автоматически при первом запуске.

---

## Команды бота

| Команда | Действие |
|---------|----------|
| `/start` | Регистрация |
| `/search перфоратор` | Найти инструмент |
| `/mine` | Мои инструменты |
| `/help` | Справка |
| *(фото)* | Добавить инструмент |
| *(любой текст)* | Поиск |

---

## Деплой на сервер (VPS/Railway/Fly.io)

```bash
# Railway (бесплатный tier хватит для MVP)
railway login
railway new
railway add --plugin postgresql   # опционально, если рост базы
railway up
```

Либо просто запустить на любом Linux-сервере за €3/мес (Hetzner CX11).

---

## Стоимость токенов

| Операция | Токены | Стоимость |
|----------|--------|-----------|
| Распознавание фото (512px) | ~420 | ~$0.001 |
| Поиск | 0 | $0 |
| 1000 добавлений | ~420k | ~$1.26 |

---

## Структура

```
toolstoy/
├── bot.py          # Telegram handlers, conversation flows
├── db.py           # SQLite (swap to Postgres: изменить DB_PATH)  
├── ai.py           # Claude vision + сжатие изображений
├── i18n.py         # RU/FR/EN строки
└── requirements.txt
```

---

## Roadmap

- **v0** ✅ Фото → AI → база → поиск → запрос → одобрение
- **v1** Геолокация, группы по кварталу
- **v2** Фото при выдаче/возврате, история
- **v3** Мультиязычность (FR, EN)
- **v4** Страховка за €0.50/день

## Patch notes

- Search is now case-insensitive for Cyrillic and Latin queries using Python `casefold()` instead of SQLite `LIKE`.
- Search also checks Russian synonyms, English synonyms, English name, and category.
- Image recognition accepts both Telegram photos and images sent as files.
- Claude JSON parsing is more tolerant, and `max_tokens` was increased to reduce truncated responses.
- You can override the Claude model with `ANTHROPIC_MODEL` in `.env`.

## Patch notes v3

- Image recognition already downsizes before Claude; now size/quality are configurable with `IMAGE_MAX_PX` and `IMAGE_JPEG_QUALITY`.
- Search results now include the saved tool photo when `photo_id` exists.
- `Маноск` is no longer hard-coded in search results.
- New users are asked for location during `/start` onboarding.
- Existing users can set/change it with `/location Manosque`.
- Existing SQLite databases are migrated automatically for the `location` and `synonyms` columns.
