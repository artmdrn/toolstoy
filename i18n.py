"""
Toolstoy i18n — Russian MVP, ready to extend.
Usage: t("welcome", lang="ru")
"""

STRINGS = {
    "ru": {
        # Onboarding
        "welcome": (
            "🔧 *Toolstoy* — гараж всего района.\n\n"
            "Добавляй инструменты фото, одалживай у соседей.\n\n"
            "*/add* — добавить инструмент\n"
            "*/search* [запрос] — найти\n"
            "*/mine* — мои инструменты\n"
            "*/help* — помощь"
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
            "Определил: *{name}*\n"
            "Категория: {category}\n"
            "Уверенность: {confidence}\n\n"
            "Добавляем?"
        ),
        "confidence_high": "высокая ✅",
        "confidence_medium": "средняя ⚠️",
        "confidence_low": "низкая ❌",
        "ask_correct_name": "Введи правильное название:",
        "added": "✅ *{name}* {added_word} в базу!\nСоседи смогут найти и попросить.",
        "cancelled": "Отменено.",

        # Search
        "search_prompt": "🔍 Что ищешь? Напиши название инструмента.",
        "search_results": "Найдено {count}:",
        "search_empty": "Ничего не найдено. Может, у тебя есть такой? /add",
        "tool_item": "🔧 *{name}*\n👤 {owner} · {location}\n",

        # Request flow
        "request_sent": "✉️ Запрос отправлен {owner}. Жди ответа!",
        "request_received": (
            "📩 *{requester}* хочет одолжить вашу *{tool}*.\n"
            "Разрешить?"
        ),
        "request_approved": "✅ {owner} разрешил! Напишите им: @{username}",
        "request_declined": "❌ {owner} отказал. Бывает.",
        "owner_approved": "Отлично! Мы сообщили {requester} вашу ссылку.",
        "owner_declined": "Понял, сообщим {requester}.",

        # My tools
        "mine_empty": "У вас нет инструментов в базе. /add — добавить.",
        "mine_header": "🗂 Ваши инструменты ({count}):",
        "mine_item": "• *{name}* — {status}",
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
            "🔧 *Toolstoy* — le garage partagé du quartier.\n\n"
            "Ajoutez vos outils en photo, empruntez chez vos voisins.\n\n"
            "*/add* — ajouter un outil\n"
            "*/search* [recherche] — chercher\n"
            "*/mine* — mes outils"
        ),
        # ... (same keys, French values — fill in v1)
    },
    "en": {
        "welcome": (
            "🔧 *Toolstoy* — your neighbourhood's shared garage.\n\n"
            "Add tools by photo, borrow from neighbours.\n\n"
            "*/add* — add a tool\n"
            "*/search* [query] — find tools\n"
            "*/mine* — my tools"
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
    return text.format(**kwargs) if kwargs else text
