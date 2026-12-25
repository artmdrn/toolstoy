"""
Toolstoy i18n — Russian MVP, ready to extend.
Usage: t("welcome", lang="ru")

Strings are Telegram HTML. Values passed to t() come from users, so they are escaped.
"""

from html import escape

STRINGS = {
    "ru": {
        # Onboarding
        "welcome": (
            "🔧 <b>Toolstoy</b> — гараж всего района.\n\n"
            "Добавляй инструменты фото, одалживай у соседей.\n\n"
            "<b>/add</b> — добавить инструмент\n"
            "<b>/search</b> [запрос] — найти\n"
            "<b>/mine</b> — мои инструменты\n"
            "<b>/help</b> — помощь"
        ),
        "ask_name": "Как вас зовут? (отображается соседям)",
        "ask_location": "Где вы находитесь? Отправьте геолокацию кнопкой ниже или напишите город/район текстом.",
        "share_location_button": "📍 Отправить геолокацию",
        "location_placeholder": "Например: Manosque или район",
        "registered": "Отлично, {name}! Теперь отправь фото инструмента или /search.",

        # Add flow
        "send_photo": "📷 Отправь фото инструмента — распознаю автоматически.",
        "recognizing": "🔍 Определяю...",
        "recognized": (
            "Определил: <b>{name}</b>\n"
            "Категория: {category}\n"
            "Уверенность: {confidence}\n\n"
            "Добавляем?"
        ),
        "confidence_high": "высокая ✅",
        "confidence_medium": "средняя ⚠️",
        "confidence_low": "низкая ❌",
        "ask_correct_name": "Введи правильное название:",
        "added": "✅ <b>{name}</b> {added_word} в базу!\nСоседи смогут найти и попросить.",
        "cancelled": "Отменено.",

        # Search
        "search_prompt": "🔍 Что ищешь? Напиши название инструмента.",
        "search_results": "Найдено {count}:",
        "search_empty": "Ничего не найдено. Может, у тебя есть такой? /add",
        "tool_item": "🔧 <b>{name}</b>\n👤 {owner} · {location}\n",

        # Request flow
        "request_sent": "✉️ Запрос отправлен {owner}. Жди ответа!",
        "request_received": (
            "📩 <b>{requester}</b> хочет одолжить вашу <b>{tool}</b>.\n"
            "Разрешить?"
        ),
        "request_approved": "✅ {owner} разрешил! Напишите им: @{username}",
        "request_declined": "❌ {owner} отказал. Бывает.",
        "owner_approved": "Отлично! Мы сообщили {requester} вашу ссылку.",
        "owner_declined": "Понял, сообщим {requester}.",

        # My tools
        "mine_empty": "У вас нет инструментов в базе. /add — добавить.",
        "mine_header": "🗂 Ваши инструменты ({count}):",
        "mine_item": "• <b>{name}</b> — {status}",
        "status_free": "свободен",
        "status_taken": "на руках у {borrower}",

        # Errors
        "error_generic": "Что-то пошло не так. Попробуй ещё раз.",
        "error_not_registered": "Сначала /start",
        "error_recognition_failed": (
            "Не удалось определить инструмент 🤷\n"
            "Попробуй другой ракурс или введи название вручную:"
        ),
    },
    "fr": {
        "welcome": (
            "🔧 <b>Toolstoy</b> — le garage partagé du quartier.\n\n"
            "Ajoutez vos outils en photo, empruntez chez vos voisins.\n\n"
            "<b>/add</b> — ajouter un outil\n"
            "<b>/search</b> [recherche] — chercher\n"
            "<b>/mine</b> — mes outils"
        ),
        # ... (same keys, French values — fill in v1)
    },
    "en": {
        "welcome": (
            "🔧 <b>Toolstoy</b> — your neighbourhood's shared garage.\n\n"
            "Add tools by photo, borrow from neighbours.\n\n"
            "<b>/add</b> — add a tool\n"
            "<b>/search</b> [query] — find tools\n"
            "<b>/mine</b> — my tools"
        ),
        # ... (fill in v1)
    },
}

DEFAULT_LANG = "ru"


def t(key: str, lang: str = DEFAULT_LANG, **kwargs) -> str:
    """Get translated string, fallback to Russian, then key itself."""
    lang_strings = STRINGS.get(lang, STRINGS[DEFAULT_LANG])
    # Fallback chain: requested lang → Russian → key
    text = lang_strings.get(key) or STRINGS[DEFAULT_LANG].get(key) or key
    if not kwargs:
        return text
    return text.format(**{k: escape(str(v), quote=False) for k, v in kwargs.items()})
