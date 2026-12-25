# 🔧 Toolstoy

Telegram-бот, через который соседи одалживают друг другу инструменты.
Сфотографируй дрель → Claude поймёт, что это дрель → сосед найдёт её поиском и попросит → ты разрешишь на три дня → бот напомнит вернуть.

*A Russian-language Telegram bot for lending tools between neighbours: photo in, searchable tool out, with requests, due dates and reminders.*

## Запуск

Нужен Python 3.11+ и два ключа:

- **Telegram**: [@BotFather](https://t.me/BotFather) → `/newbot` → `BOT_TOKEN`
- **Claude**: [platform.claude.com](https://platform.claude.com) → API key → `ANTHROPIC_API_KEY`. Без него бот тоже работает, но названия придётся вводить руками.

```bash
cp .env.example .env            # вставь ключи
python -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt
python bot.py
```

База (один файл SQLite) создаётся при первом запуске. Напиши боту `/start` и отправь фото.

## Команды

| Команда | Действие |
|---------|----------|
| *(фото)* | Добавить инструмент |
| *(любой текст)* или `/search перфоратор` | Найти инструмент |
| `/mine` | Мои инструменты: переименовать, сменить фото, спрятать из поиска, удалить, принять возврат |
| `/return` | Вернуть взятое |
| `/location Manosque` | Сменить район |
| `/cancel` | Выйти из начатого диалога |
| `/help` | Справка |

## Что видят соседи

Имя, название, описание и фото инструмента и примерное место: координаты округляются примерно до километра. Где именно лежит инструмент («гараж, стеллаж 2»), видит только хозяин. Контакт хозяина сосед получает только после того, как тот разрешит взять инструмент.

Фото отправляются в Claude API для распознавания.

## Настройки

Всё задаётся в `.env`, обязателен только `BOT_TOKEN`.

| Переменная | По умолчанию | Зачем |
|---|---|---|
| `ANTHROPIC_MODEL` | `claude-sonnet-5-6` | Модель для распознавания |
| `DB_PATH` | `toolstoy.db` | Где лежит база |
| `TIMEZONE` | `Europe/Paris` | Сроки и напоминания (в 9:00) |
| `IMAGE_MAX_PX` | `768` | До какого размера сжимать фото перед отправкой |
| `IMAGE_JPEG_QUALITY` | `82` | Качество сжатия |

Поиск бесплатный, деньги тратит только распознавание фото. Точное число токенов на каждое фото бот пишет в лог.

Модели Claude со временем отключают. Если бот вдруг перестал узнавать все фото подряд, а в логе `not_found_error`, поставь в `ANTHROPIC_MODEL` [актуальную модель](https://platform.claude.com/docs/en/about-claude/models/overview).

## Сервер

Боту нужен постоянно работающий процесс и диск, который не стирается (на бесплатных PaaS база пропадёт при первом же деплое). Подойдёт любая маленькая Linux-машина:

```bash
sudo useradd --system --home /opt/toolstoy toolstoy
sudo git clone https://github.com/artmdrn/toolstoy /opt/toolstoy
cd /opt/toolstoy
sudo python3 -m venv venv && sudo venv/bin/pip install -r requirements.txt
sudo install -o toolstoy -m 600 .env.example .env && sudo nano .env
sudo cp deploy/toolstoy.service /etc/systemd/system/
sudo systemctl enable --now toolstoy
journalctl -u toolstoy -f
```

Вся база в `/var/lib/toolstoy/toolstoy.db`. Копия на ходу: `sqlite3 toolstoy.db ".backup copy.db"`.

Один `BOT_TOKEN` может использовать только один запущенный бот.

## Разработка

```bash
pip install -r requirements-dev.txt
pytest
ruff check .
```

Тесты прогоняют настоящие обработчики через поддельный Telegram (`tests/conftest.py`), ключи и сеть не нужны.

```
bot.py       диалоги и кнопки
db.py        SQLite
ai.py        сжатие фото и распознавание
i18n.py      тексты
deploy/      юнит systemd
```

## Дальше

- Французский и английский: переведено только приветствие, остальные тексты в `i18n.py` и `bot.py` ждут перевода
- Группы по кварталу и поиск по расстоянию
- Фото при выдаче и возврате

Apache-2.0
