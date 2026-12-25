"""
Toolstoy Bot — main entry point.

Flows:
  /start           → register
  photo            → recognize → confirm → add
  /search [query]  → find tools
  /mine            → my tools
  [Попросить]      → send request to owner
  owner reply      → approve / decline
"""

import asyncio
import json
import logging
import os
import re
from datetime import date, datetime, time, timedelta
from html import escape
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from telegram import (
    Update, InlineKeyboardMarkup, InlineKeyboardButton, ReplyKeyboardRemove,
    ReplyKeyboardMarkup, KeyboardButton
)
from telegram.constants import ParseMode
from telegram.error import BadRequest, TelegramError
from telegram.ext import (
    Application, CommandHandler, MessageHandler, CallbackQueryHandler,
    ConversationHandler, filters, ContextTypes
)
import db
import ai
from i18n import t

load_dotenv()

log = logging.getLogger(__name__)

TZ = ZoneInfo(os.getenv("TIMEZONE") or "Europe/Paris")
MAX_LOAN_DAYS = 365
CONVERSATION_TIMEOUT = timedelta(hours=1)  # an abandoned dialog must not swallow tomorrow's search

# ── Conversation states ────────────────────────────────────────────────────
(
    ASK_NAME, ASK_LOCATION, CONFIRM_TOOL, CORRECT_NAME,
    ASK_DURATION, ASK_NOTES, EDIT_TOOL_NAME, EDIT_TOOL_PHOTO,
    EDIT_TOOL_SYNONYMS, EDIT_TOOL_DESCRIPTION, EDIT_TOOL_STORAGE,
    RETURN_OWNER_NOTE,
) = range(12)


# ── Helpers ────────────────────────────────────────────────────────────────

def esc(value) -> str:
    """User text → Telegram HTML."""
    return escape(str(value or ""), quote=False)


def today() -> date:
    return datetime.now(TZ).date()


def contact(tg_id: int, username: str | None, name: str) -> str:
    """A way to write to someone that also works for people without a @username."""
    if username:
        return f"@{esc(username)}"
    return f'<a href="tg://user?id={tg_id}">{esc(name)}</a>'


def coarse_location(location: str | None) -> str:
    """
    Neighbours see roughly where a tool is, never the owner's door:
    coordinates are cut to 2 decimals (about 1 km). Typed places are left alone.
    """
    location = (location or "").strip()
    match = re.fullmatch(r"(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)", location)
    if not match:
        return location
    return f"{float(match[1]):.2f}, {float(match[2]):.2f}"


async def notify(bot, chat_id: int, text: str, **kwargs) -> bool:
    """Message someone else. They may have blocked the bot; that must not break the caller."""
    try:
        await bot.send_message(chat_id=chat_id, text=text, parse_mode=ParseMode.HTML, **kwargs)
        return True
    except TelegramError as e:
        log.warning("Could not message %s: %s", chat_id, e)
        return False


async def send_card(message, tool: dict, text: str, keyboard: InlineKeyboardMarkup | None):
    """Tool card with its picture. Pictures sent as files can only be re-sent as files."""
    if tool.get("photo_id"):
        for send in (message.reply_photo, message.reply_document):
            try:
                await send(tool["photo_id"], caption=text, parse_mode=ParseMode.HTML, reply_markup=keyboard)
                return
            except BadRequest as e:
                log.info("%s failed for tool %s: %s", send.__name__, tool["id"], e)
    await message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=keyboard)


def lang(update: Update) -> str:
    user = db.get_user(update.effective_user.id)
    return user["lang"] if user else "ru"


def confidence_label(level: str, lng: str) -> str:
    return t(f"confidence_{level}", lang=lng)


def tool_keyboard(tool_id: int, lng: str = "ru") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("📩 Попросить", callback_data=f"req:{tool_id}")
    ]])


def confirm_keyboard(lng: str = "ru") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ Да", callback_data="confirm:yes"),
        InlineKeyboardButton("✏️ Исправить", callback_data="confirm:edit"),
        InlineKeyboardButton("❌ Отмена", callback_data="confirm:no"),
    ]])


def approve_keyboard(request_id: int, lng: str = "ru") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ Разрешить", callback_data=f"approve:{request_id}"),
        InlineKeyboardButton("❌ Отказать",  callback_data=f"decline:{request_id}"),
    ]])


def location_keyboard(lng: str = "ru") -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        [[KeyboardButton(t("share_location_button", lang=lng), request_location=True)]],
        resize_keyboard=True,
        one_time_keyboard=True,
        input_field_placeholder=t("location_placeholder", lang=lng),
    )


def mine_keyboard(tool: dict) -> InlineKeyboardMarkup:
    visibility_icon = "🙈" if tool.get("is_public", 1) else "👁"
    buttons = [
        [
            InlineKeyboardButton("✏️", callback_data=f"mine_edit:{tool['id']}"),
            InlineKeyboardButton("📷", callback_data=f"mine_photo:{tool['id']}"),
            InlineKeyboardButton("🏷", callback_data=f"mine_syn:{tool['id']}"),
            InlineKeyboardButton("📝", callback_data=f"mine_desc:{tool['id']}"),
            InlineKeyboardButton("📦", callback_data=f"mine_storage:{tool['id']}"),
            InlineKeyboardButton(visibility_icon, callback_data=f"mine_visibility:{tool['id']}"),
        ],
        [InlineKeyboardButton("Назад", callback_data="mine_back")],
    ]
    if tool["status"] == "free":
        buttons[0].append(InlineKeyboardButton("🗑", callback_data=f"mine_delete:{tool['id']}"))
    if tool["status"] == "taken":
        buttons.append([
            InlineKeyboardButton("✅ Принять возврат", callback_data=f"owner_return:{tool['id']}")
        ])
    return InlineKeyboardMarkup(buttons)


def mine_list_keyboard(tools: list[dict]) -> InlineKeyboardMarkup:
    buttons = []
    for tool in tools:
        marker = "🟢" if tool["status"] == "free" else "🟠"
        buttons.append([
            InlineKeyboardButton(f"{marker} {tool['name']}", callback_data=f"mine_view:{tool['id']}")
        ])
    return InlineKeyboardMarkup(buttons)


def confirm_delete_keyboard(tool_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("🗑 Да, удалить", callback_data=f"mine_delete_yes:{tool_id}"),
        InlineKeyboardButton("Отмена", callback_data=f"mine_delete_no:{tool_id}"),
    ]])


def owner_return_keyboard(tool_id: int, borrower_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ Да, вернули", callback_data=f"return_ok:{tool_id}:{borrower_id}"),
        InlineKeyboardButton("Отмена", callback_data=f"return_no:{tool_id}:{borrower_id}"),
    ]])


def synonyms_edit_keyboard(tool_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("Авто", callback_data=f"syn_auto:{tool_id}")],
        [
            InlineKeyboardButton("Оставить", callback_data=f"syn_keep:{tool_id}"),
            InlineKeyboardButton("Очистить", callback_data=f"syn_clear:{tool_id}"),
        ],
        [InlineKeyboardButton("Вернуться", callback_data=f"edit_back:{tool_id}")],
    ])


def edit_back_keyboard(tool_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("Вернуться", callback_data=f"edit_back:{tool_id}")
    ]])


RU_GENDER_EXCEPTIONS = {
    "дрель": "f",
    "болгарка": "f",
    "ушм": "f",
    "ножовка": "f",
    "ножевка": "f",
    "ножницы": "pl",
    "плоскогубцы": "pl",
    "кусачки": "pl",
    "тиски": "pl",
}

RU_ADJECTIVE_FORMS = {
    "added": {"m": "добавлен", "f": "добавлена", "n": "добавлено", "pl": "добавлены"},
    "busy": {"m": "занят", "f": "занята", "n": "занято", "pl": "заняты"},
    "free": {"m": "свободен", "f": "свободна", "n": "свободно", "pl": "свободны"},
    "returned": {"m": "возвращён", "f": "возвращена", "n": "возвращено", "pl": "возвращены"},
    "visible": {"m": "виден", "f": "видна", "n": "видно", "pl": "видны"},
    "hidden": {"m": "скрыт", "f": "скрыта", "n": "скрыто", "pl": "скрыты"},
}

SYNONYM_RULES = {
    "газонокос": ["газонокосилка", "косилка", "триммер", "мотокоса"],
    "триммер": ["триммер", "мотокоса", "коса", "газонокосилка"],
    "перфоратор": ["перфоратор", "бур", "дрель", "ударная дрель"],
    "дрель": ["дрель", "шуруповерт", "сверло"],
    "шуруповерт": ["шуруповерт", "дрель", "винтоверт"],
    "болгар": ["болгарка", "УШМ", "угловая шлифмашина", "шлифмашина"],
    "ушм": ["УШМ", "болгарка", "угловая шлифмашина"],
    "шлиф": ["шлифмашина", "шлифовальная машина", "шлифовалка"],
    "пила": ["пила", "электропила", "циркулярка", "ножовка"],
    "циркуляр": ["циркулярка", "дисковая пила", "пила"],
    "лобзик": ["лобзик", "электролобзик", "пила"],
    "мойка": ["мойка", "мойка высокого давления", "керхер"],
    "karcher": ["karcher", "керхер", "мойка высокого давления"],
    "керхер": ["керхер", "karcher", "мойка высокого давления"],
    "компрессор": ["компрессор", "насос"],
    "лестниц": ["лестница", "стремянка"],
    "стремян": ["стремянка", "лестница"],
}

POWER_SYNONYMS = {
    "бензин": ["бензиновая", "бензиновый", "бензин"],
    "электр": ["электрическая", "электрический", "электро"],
    "аккум": ["аккумуляторная", "аккумуляторный", "аккум"],
}


def ru_noun_gender(name: str) -> str:
    """Best-effort gender for Russian tool names: m, f, n, or pl."""
    word = (name or "").strip().casefold().replace("ё", "е").split()
    if not word:
        return "m"

    last = word[-1].strip(".,:;!?()[]{}\"'")
    if last in RU_GENDER_EXCEPTIONS:
        return RU_GENDER_EXCEPTIONS[last]
    if last.endswith(("цы", "ки", "ги", "ши", "щи")):
        return "pl"
    if last.endswith(("а", "я", "ь")):
        return "f"
    if last.endswith(("о", "е")):
        return "n"
    return "m"


def ru_adj(name: str, adjective: str) -> str:
    return RU_ADJECTIVE_FORMS[adjective][ru_noun_gender(name)]


def owned_tool_status(tool: dict) -> str:
    if tool["status"] == "free":
        return ru_adj(tool["name"], "free")

    borrower = tool.get("borrower_name") or "Кто-то"
    due = tool.get("due_date")
    if due:
        due_dt = datetime.strptime(due, "%Y-%m-%d").date()
        days_left = (due_dt - today()).days
        if days_left < 0:
            return f"🔴 {borrower} держит, срок вышел на {abs(days_left)} дн."
        if days_left == 0:
            return f"🟡 {borrower} держит, вернуть сегодня"
        return f"🟠 {borrower} держит до {due_dt.strftime('%d.%m')} ({days_left} дн.)"

    return f"🟠 {borrower} держит"


def parse_synonyms(text: str) -> list[str]:
    return [
        item.strip()
        for item in text.replace("\n", ",").split(",")
        if item.strip()
    ]


def unique_strings(items: list[str]) -> list[str]:
    result = []
    seen = set()
    for item in items:
        value = (item or "").strip()
        key = value.casefold()
        if value and key not in seen:
            result.append(value)
            seen.add(key)
    return result


def suggest_synonyms(name: str, category: str = "", description: str = "") -> list[str]:
    haystack = f"{name} {category} {description}".casefold().replace("ё", "е")
    suggestions = [name]
    for trigger, values in SYNONYM_RULES.items():
        if trigger in haystack:
            suggestions.extend(values)
    for trigger, values in POWER_SYNONYMS.items():
        if trigger in haystack:
            suggestions.extend(values)
    return unique_strings(suggestions)


def tool_synonyms(tool: dict) -> list[str]:
    try:
        return json.loads(tool.get("synonyms") or "[]")
    except json.JSONDecodeError:
        return []


def format_synonyms(tool: dict) -> str:
    synonyms = tool_synonyms(tool)
    return ", ".join(synonyms) if synonyms else "нет"


def mine_card_text(tool: dict) -> str:
    notes = f"\n🤝 {esc(tool['notes'])}" if tool.get("notes") else ""
    visibility = "в поиске" if tool.get("is_public", 1) else "скрыт из поиска"
    description = tool.get("description") or "не указано"
    storage = tool.get("storage_location") or "не указано"
    return (
        f"🔧 <b>{esc(tool['name'])}</b>\n"
        f"{esc(owned_tool_status(tool))}\n"
        f"👁 {visibility}\n"
        f"📝 {esc(description)}\n"
        f"📦 {esc(storage)}\n"
        f"🏷 {esc(format_synonyms(tool))}"
        f"{notes}"
    )


# ── /start ─────────────────────────────────────────────────────────────────

async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    tg = update.effective_user
    lng = "ru"  # default; TODO: detect from tg.language_code

    existing = db.get_user(tg.id)
    if existing:
        await update.message.reply_text(t("welcome", lang=lng), parse_mode=ParseMode.HTML)
        return ConversationHandler.END

    await update.message.reply_text(t("ask_name", lang=lng))
    return ASK_NAME


async def receive_name(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    name = update.message.text.strip()
    tg = update.effective_user
    ctx.user_data["onboarding_name"] = name
    ctx.user_data["onboarding_username"] = tg.username or ""
    await update.message.reply_text(
        t("ask_location", lang="ru"),
        reply_markup=location_keyboard("ru"),
    )
    return ASK_LOCATION


async def receive_location(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    if update.message.location:
        loc = update.message.location
        location = coarse_location(f"{loc.latitude}, {loc.longitude}")
    else:
        location = update.message.text.strip()

    tg = update.effective_user
    name = ctx.user_data.pop("onboarding_name", tg.first_name or "")
    username = ctx.user_data.pop("onboarding_username", tg.username or "")
    db.upsert_user(tg.id, username, name, lang="ru", location=location)
    await update.message.reply_text(
        t("registered", name=name),
        parse_mode=ParseMode.HTML,
        reply_markup=ReplyKeyboardRemove(),
    )
    return ConversationHandler.END


async def cmd_location(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    lng = lang(update)
    user = db.get_user(update.effective_user.id)
    if not user:
        await update.message.reply_text(t("error_not_registered", lang=lng))
        return
    location = " ".join(ctx.args).strip()
    if not location:
        current = coarse_location(user.get("location")) or "не указана"
        await update.message.reply_text(f"Текущая локация: {current}\nЧтобы изменить: /location Manosque")
        return
    db.set_user_location(update.effective_user.id, location)
    await update.message.reply_text(f"✅ Локация обновлена: {location}")


async def cmd_add(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    lng = lang(update)
    if not db.get_user(update.effective_user.id):
        await update.message.reply_text(t("error_not_registered", lang=lng))
        return
    await update.message.reply_text(t("send_photo", lang=lng))


# ── Photo → recognize → confirm ───────────────────────────────────────────

async def receive_photo(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    """Accept Telegram photos and images sent as files."""
    lng = lang(update)
    if not db.get_user(update.effective_user.id):
        await update.message.reply_text(t("error_not_registered", lang=lng))
        return ConversationHandler.END

    # [-1] is the highest-resolution copy Telegram made
    picture = update.message.photo[-1] if update.message.photo else update.message.document
    await update.message.reply_text(t("recognizing", lang=lng))

    try:
        file = await ctx.bot.get_file(picture.file_id)
        image_bytes = await file.download_as_bytearray()
        # The Claude client is synchronous: in a thread it does not freeze the bot for everyone else.
        result = await asyncio.to_thread(ai.recognize_tool, bytes(image_bytes))
    except Exception:
        log.exception("Tool recognition failed")
        ctx.user_data["pending"] = {
            "name": "", "name_raw": "", "category": "other",
            "photo_id": picture.file_id, "synonyms": [],
        }
        await update.message.reply_text(t("error_recognition_failed", lang=lng))
        return CORRECT_NAME

    ctx.user_data["pending"] = {
        "name": result["name_ru"],
        "name_raw": result["name_en"],
        "category": result["category"],
        "photo_id": picture.file_id,
        "synonyms": unique_strings(result["synonyms_ru"] + result["synonyms_en"] + [result["name_en"]]),
    }

    syns = result["synonyms_ru"]
    syn_line = f"\nТакже: <i>{esc(', '.join(syns))}</i>" if syns else ""
    await update.message.reply_text(
        f"Определил: <b>{esc(result['name_ru'])}</b>\n"
        f"Категория: {esc(result['category'])}\n"
        f"Уверенность: {confidence_label(result['confidence'], lng)}"
        f"{syn_line}\n\nДобавляем?",
        parse_mode=ParseMode.HTML,
        reply_markup=confirm_keyboard(lng)
    )
    return CONFIRM_TOOL


async def confirm_callback(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    lng = lang(update)
    action = query.data.split(":")[1]

    p = ctx.user_data.get("pending")
    if not p:  # an old message's button
        await query.edit_message_text("Это фото уже обработано. Отправь новое.")
        return ConversationHandler.END

    if action == "yes":
        db.add_tool(
            owner_id=update.effective_user.id,
            name=p["name"],
            name_raw=p["name_raw"],
            category=p["category"],
            photo_id=p["photo_id"],
            synonyms=unique_strings(p.get("synonyms", []) + suggest_synonyms(p["name"], p.get("category", ""))),
        )
        await query.edit_message_text(
            t("added", lang=lng, name=p["name"], added_word=ru_adj(p["name"], "added")),
            parse_mode=ParseMode.HTML
        )
        ctx.user_data.pop("pending", None)
        return ConversationHandler.END

    elif action == "edit":
        await query.edit_message_text(t("ask_correct_name", lang=lng))
        return CORRECT_NAME

    else:  # no / cancel
        await query.edit_message_text(t("cancelled", lang=lng))
        ctx.user_data.pop("pending", None)
        return ConversationHandler.END


async def receive_correction(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    lng = lang(update)
    name = update.message.text.strip()
    p = ctx.user_data.get("pending", {})

    db.add_tool(
        owner_id=update.effective_user.id,
        name=name,
        name_raw=p.get("name_raw", ""),
        category=p.get("category", "other"),
        photo_id=p.get("photo_id", ""),
        synonyms=unique_strings(p.get("synonyms", []) + suggest_synonyms(name, p.get("category", "other"))),
    )
    await update.message.reply_text(
        t("added", lang=lng, name=name, added_word=ru_adj(name, "added")),
        parse_mode=ParseMode.HTML
    )
    ctx.user_data.pop("pending", None)
    return ConversationHandler.END


# ── /search ────────────────────────────────────────────────────────────────

async def cmd_search(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    lng = lang(update)
    query_text = " ".join(ctx.args) if ctx.args else ""

    if not query_text:
        await update.message.reply_text(t("search_prompt", lang=lng))
        return

    results = db.search_tools(query_text, viewer_id=update.effective_user.id)

    if not results:
        await update.message.reply_text(t("search_empty", lang=lng), parse_mode=ParseMode.HTML)
        return

    await update.message.reply_text(
        t("search_results", lang=lng, count=len(results)),
        parse_mode=ParseMode.HTML
    )

    for tool in results:
        is_mine = tool["owner_id"] == update.effective_user.id
        own_visibility = ""
        if is_mine and not tool.get("is_public", 1):
            own_visibility = f"\n🙈 {ru_adj(tool['name'], 'hidden')} из поиска для соседей"
        text = (
            f"🔧 <b>{esc(tool['name'])}</b>\n"
            + (f"📝 {esc(tool['description'])}\n" if tool.get("description") else "")
            + f"👤 {esc(tool['owner_name'])}"
            + f"\n📍 {esc(coarse_location(tool['location'])) or 'локация не указана'}\n"
            + f"📊 {ru_adj(tool['name'], 'free') if tool['status'] == 'free' else '🔴 ' + ru_adj(tool['name'], 'busy')}"
            + own_visibility
        )
        kb = None if is_mine or tool["status"] != "free" else tool_keyboard(tool["id"], lng)
        await send_card(update.message, tool, text, kb)


async def plain_text_search(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """Fallback: any text outside conversation → treat as search."""
    ctx.args = update.message.text.split()
    await cmd_search(update, ctx)


# ── /mine ──────────────────────────────────────────────────────────────────

async def cmd_mine(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    lng = lang(update)
    tools = db.get_user_tools(update.effective_user.id)
    user = db.get_user(update.effective_user.id)

    if not user:
        await update.message.reply_text(t("error_not_registered", lang=lng))
        return

    karma = user.get("karma", 0)
    level = db.karma_level(karma)

    if not tools:
        await update.message.reply_text(
            f"{level} · карма {karma}\n\n" + t("mine_empty", lang=lng),
            parse_mode=ParseMode.HTML
        )
        return

    await update.message.reply_text(
        f"{level} · карма {karma}\n\nВаши инструменты:",
        reply_markup=mine_list_keyboard(tools),
    )


async def mine_callback(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    action, tool_id_str = query.data.split(":")
    tool_id = int(tool_id_str)
    tool = db.get_tool(tool_id)

    if not tool or tool["owner_id"] != update.effective_user.id:
        await query.answer("Это не ваш инструмент", show_alert=True)
        return ConversationHandler.END
    if action == "mine_delete" and tool["status"] != "free":
        await query.answer("Нельзя удалить инструмент, пока он у кого-то на руках", show_alert=True)
        return ConversationHandler.END

    await query.answer()

    if action == "mine_view":
        await show_mine_card(query.message, tool)
        return ConversationHandler.END

    if action == "mine_edit":
        ctx.user_data["editing_tool_id"] = tool_id
        await query.message.reply_text(
            f"Новое название для <b>{esc(tool['name'])}</b>:",
            parse_mode=ParseMode.HTML,
            reply_markup=edit_back_keyboard(tool_id),
        )
        return EDIT_TOOL_NAME

    if action == "mine_photo":
        ctx.user_data["editing_tool_id"] = tool_id
        await query.message.reply_text(
            f"Отправьте новое фото для <b>{esc(tool['name'])}</b>.",
            parse_mode=ParseMode.HTML,
            reply_markup=edit_back_keyboard(tool_id),
        )
        return EDIT_TOOL_PHOTO

    if action == "mine_syn":
        ctx.user_data["editing_tool_id"] = tool_id
        await query.message.reply_text(
            f"Синонимы для <b>{esc(tool['name'])}</b> сейчас: {esc(format_synonyms(tool))}\n\n"
            "Напишите новый список через запятую, /clear чтобы очистить или /skip чтобы оставить как есть.",
            parse_mode=ParseMode.HTML,
            reply_markup=synonyms_edit_keyboard(tool_id),
        )
        return EDIT_TOOL_SYNONYMS

    if action == "mine_desc":
        ctx.user_data["editing_tool_id"] = tool_id
        current = tool.get("description") or "не указано"
        await query.message.reply_text(
            f"Примечание к <b>{esc(tool['name'])}</b> сейчас: {esc(current)}\n\n"
            "Напишите описание, например: <code>бензиновая, самоходная</code> или /clear.",
            parse_mode=ParseMode.HTML,
            reply_markup=edit_back_keyboard(tool_id),
        )
        return EDIT_TOOL_DESCRIPTION

    if action == "mine_storage":
        ctx.user_data["editing_tool_id"] = tool_id
        current = tool.get("storage_location") or "не указано"
        await query.message.reply_text(
            f"Где лежит <b>{esc(tool['name'])}</b>?\nСейчас: {esc(current)}\n\n"
            "Напишите место, например: <code>гараж, стеллаж 2</code> или /clear.",
            parse_mode=ParseMode.HTML,
            reply_markup=edit_back_keyboard(tool_id),
        )
        return EDIT_TOOL_STORAGE

    if action == "mine_visibility":
        new_public = not bool(tool.get("is_public", 1))
        db.set_tool_public(tool_id, update.effective_user.id, new_public)
        tool["is_public"] = 1 if new_public else 0
        await query.edit_message_reply_markup(reply_markup=mine_keyboard(tool))
        await query.message.reply_text(
            f"✅ <b>{esc(tool['name'])}</b> теперь "
            f"{ru_adj(tool['name'], 'visible') if new_public else ru_adj(tool['name'], 'hidden')} в поиске.",
            parse_mode=ParseMode.HTML,
        )
        return ConversationHandler.END

    if action == "mine_delete":
        await query.edit_message_reply_markup(reply_markup=confirm_delete_keyboard(tool_id))
        return ConversationHandler.END

    return ConversationHandler.END


async def mine_back_callback(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    user = db.get_user(update.effective_user.id)
    tools = db.get_user_tools(update.effective_user.id)

    if not user:
        await query.message.reply_text(t("error_not_registered", lang="ru"))
        return
    if not tools:
        await query.message.reply_text(t("mine_empty", lang=lang(update)), parse_mode=ParseMode.HTML)
        return

    karma = user.get("karma", 0)
    level = db.karma_level(karma)
    await query.message.reply_text(
        f"{level} · карма {karma}\n\nВаши инструменты:",
        reply_markup=mine_list_keyboard(tools),
    )


async def show_mine_card(message, tool: dict):
    await send_card(message, tool, mine_card_text(tool), mine_keyboard(tool))


async def edit_back_callback(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    _, tool_id_str = query.data.split(":")
    tool_id = int(tool_id_str)
    ctx.user_data.pop("editing_tool_id", None)

    tool = db.get_tool(tool_id)
    if not tool or tool["owner_id"] != update.effective_user.id:
        await query.answer("Это не ваш инструмент", show_alert=True)
        return ConversationHandler.END

    await query.answer()
    await query.edit_message_reply_markup(reply_markup=None)
    await show_mine_card(query.message, tool)
    return ConversationHandler.END


async def receive_tool_name_edit(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    name = update.message.text.strip()
    tool_id = ctx.user_data.pop("editing_tool_id", None)
    if not tool_id:
        await update.message.reply_text("Не нашёл инструмент для редактирования.")
        return ConversationHandler.END

    if not name:
        await update.message.reply_text("Название не должно быть пустым.")
        return EDIT_TOOL_NAME

    ok = db.update_tool_name(tool_id, update.effective_user.id, name)
    if not ok:
        await update.message.reply_text("Не получилось обновить инструмент.")
        return ConversationHandler.END

    tool = db.get_tool(tool_id)
    if tool:
        merged_synonyms = unique_strings(
            tool_synonyms(tool) + suggest_synonyms(name, tool.get("category", ""), tool.get("description", ""))
        )
        db.update_tool_synonyms(tool_id, update.effective_user.id, merged_synonyms)

    await update.message.reply_text(f"✅ Теперь это <b>{esc(name)}</b>.", parse_mode=ParseMode.HTML)
    return ConversationHandler.END


async def receive_tool_photo_edit(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    tool_id = ctx.user_data.pop("editing_tool_id", None)
    if not tool_id:
        await update.message.reply_text("Не нашёл инструмент для редактирования.")
        return ConversationHandler.END

    photo_id = None
    if update.message.photo:
        photo_id = update.message.photo[-1].file_id
    elif update.message.document and (update.message.document.mime_type or "").startswith("image/"):
        photo_id = update.message.document.file_id

    if not photo_id:
        await update.message.reply_text("Отправьте фото или картинку файлом.")
        ctx.user_data["editing_tool_id"] = tool_id
        return EDIT_TOOL_PHOTO

    ok = db.update_tool_photo(tool_id, update.effective_user.id, photo_id)
    if not ok:
        await update.message.reply_text("Не получилось обновить фото.")
        return ConversationHandler.END

    await update.message.reply_text("✅ Фото обновлено.")
    return ConversationHandler.END


async def receive_tool_synonyms_edit(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    tool_id = ctx.user_data.pop("editing_tool_id", None)
    if not tool_id:
        await update.message.reply_text("Не нашёл инструмент для редактирования.")
        return ConversationHandler.END

    synonyms = parse_synonyms(update.message.text)
    ok = db.update_tool_synonyms(tool_id, update.effective_user.id, synonyms)
    if not ok:
        await update.message.reply_text("Не получилось обновить синонимы.")
        return ConversationHandler.END

    if synonyms:
        await update.message.reply_text(f"✅ Синонимы обновлены: {', '.join(synonyms)}")
    else:
        await update.message.reply_text("✅ Синонимы очищены.")
    return ConversationHandler.END


async def clear_tool_synonyms(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    tool_id = ctx.user_data.pop("editing_tool_id", None)
    if not tool_id:
        await update.message.reply_text("Не нашёл инструмент для редактирования.")
        return ConversationHandler.END

    ok = db.update_tool_synonyms(tool_id, update.effective_user.id, [])
    await update.message.reply_text("✅ Синонимы очищены." if ok else "Не получилось очистить синонимы.")
    return ConversationHandler.END


async def keep_tool_synonyms(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    ctx.user_data.pop("editing_tool_id", None)
    await update.message.reply_text("Ок, синонимы оставил как есть.")
    return ConversationHandler.END


async def synonyms_choice_callback(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    action, tool_id_str = query.data.split(":")
    tool_id = int(tool_id_str)
    ctx.user_data.pop("editing_tool_id", None)

    tool = db.get_tool(tool_id)
    if not tool or tool["owner_id"] != update.effective_user.id:
        await query.answer("Это не ваш инструмент", show_alert=True)
        return ConversationHandler.END

    await query.answer()
    if action == "syn_keep":
        await query.edit_message_text("Ок, синонимы оставил как есть.")
        return ConversationHandler.END

    if action == "syn_auto":
        suggestions = suggest_synonyms(
            tool["name"],
            tool.get("category", ""),
            tool.get("description", ""),
        )
        ok = db.update_tool_synonyms(tool_id, update.effective_user.id, suggestions)
        text = f"✅ Подобрал: {', '.join(suggestions)}" if suggestions else "Не нашёл подходящих синонимов."
        await query.edit_message_text(text if ok else "Не получилось обновить синонимы.")
        return ConversationHandler.END

    ok = db.update_tool_synonyms(tool_id, update.effective_user.id, [])
    await query.edit_message_text("✅ Синонимы очищены." if ok else "Не получилось очистить синонимы.")
    return ConversationHandler.END


async def receive_tool_description_edit(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    tool_id = ctx.user_data.pop("editing_tool_id", None)
    if not tool_id:
        await update.message.reply_text("Не нашёл инструмент для редактирования.")
        return ConversationHandler.END

    description = update.message.text.strip()
    if description.startswith("/clear"):
        description = ""

    ok = db.update_tool_description(tool_id, update.effective_user.id, description)
    if not ok:
        await update.message.reply_text("Не получилось обновить примечание.")
        return ConversationHandler.END

    tool = db.get_tool(tool_id)
    if tool and description:
        merged_synonyms = unique_strings(
            tool_synonyms(tool) + suggest_synonyms(tool["name"], tool.get("category", ""), description)
        )
        db.update_tool_synonyms(tool_id, update.effective_user.id, merged_synonyms)

    if description:
        await update.message.reply_text(f"✅ Примечание сохранено: {description}")
    else:
        await update.message.reply_text("✅ Примечание очищено.")
    return ConversationHandler.END


async def clear_tool_description(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    tool_id = ctx.user_data.pop("editing_tool_id", None)
    if not tool_id:
        await update.message.reply_text("Не нашёл инструмент для редактирования.")
        return ConversationHandler.END

    ok = db.update_tool_description(tool_id, update.effective_user.id, "")
    await update.message.reply_text("✅ Примечание очищено." if ok else "Не получилось очистить примечание.")
    return ConversationHandler.END


async def receive_tool_storage_edit(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    tool_id = ctx.user_data.pop("editing_tool_id", None)
    if not tool_id:
        await update.message.reply_text("Не нашёл инструмент для редактирования.")
        return ConversationHandler.END

    storage_location = update.message.text.strip()
    if storage_location.startswith("/clear"):
        storage_location = ""

    ok = db.update_tool_storage_location(tool_id, update.effective_user.id, storage_location)
    if not ok:
        await update.message.reply_text("Не получилось обновить место хранения.")
        return ConversationHandler.END

    if storage_location:
        await update.message.reply_text(f"✅ Запомнил: {storage_location}")
    else:
        await update.message.reply_text("✅ Место хранения очищено.")
    return ConversationHandler.END


async def clear_tool_storage(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    tool_id = ctx.user_data.pop("editing_tool_id", None)
    if not tool_id:
        await update.message.reply_text("Не нашёл инструмент для редактирования.")
        return ConversationHandler.END

    ok = db.update_tool_storage_location(tool_id, update.effective_user.id, "")
    await update.message.reply_text("✅ Место хранения очищено." if ok else "Не получилось очистить место хранения.")
    return ConversationHandler.END


async def delete_tool_callback(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    action, tool_id_str = query.data.rsplit(":", 1)
    tool_id = int(tool_id_str)

    tool = db.get_tool(tool_id)
    if not tool or tool["owner_id"] != update.effective_user.id:
        await query.answer("Это не ваш инструмент", show_alert=True)
        return

    if action == "mine_delete_no":
        await query.answer()
        await query.edit_message_reply_markup(reply_markup=mine_keyboard(tool))
        return

    if not db.delete_tool(tool_id, update.effective_user.id):
        await query.answer("Удалить можно только свободный инструмент", show_alert=True)
        return
    # The card is usually a photo, whose text can't be edited: drop its buttons and reply instead.
    await query.answer()
    await query.edit_message_reply_markup(reply_markup=None)
    await query.message.reply_text(f"🗑 Удалено: <b>{esc(tool['name'])}</b>.", parse_mode=ParseMode.HTML)


async def owner_return_from_mine_callback(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    tool_id = int(query.data.split(":")[1])
    tool = db.get_tool(tool_id)

    if not tool or tool["owner_id"] != update.effective_user.id:
        await query.answer("Это не ваш инструмент", show_alert=True)
        return ConversationHandler.END
    if tool["status"] != "taken" or not tool.get("borrower_id"):
        await query.answer("Инструмент не числится на руках", show_alert=True)
        return ConversationHandler.END

    await query.answer()
    await query.message.reply_text(
        f"Подтвердить, что <b>{esc(tool['borrower_name'])}</b> вернул <b>{esc(tool['name'])}</b>?",
        parse_mode=ParseMode.HTML,
        reply_markup=owner_return_keyboard(tool_id, tool["borrower_id"]),
    )
    return ConversationHandler.END


# ── Request flow ───────────────────────────────────────────────────────────

async def request_callback(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    lng = lang(update)
    user_id = update.effective_user.id

    tool = db.get_tool(int(query.data.split(":")[1]))
    requester = db.get_user(user_id)
    problem = None
    if not requester:
        problem = t("error_not_registered", lang=lng)
    elif not tool or not tool["is_public"]:
        problem = "Инструмент больше не доступен"
    elif tool["owner_id"] == user_id:
        problem = "Это ваш инструмент"
    elif tool["status"] != "free":
        problem = f"Уже {ru_adj(tool['name'], 'busy')}. Попробуйте позже"
    elif db.has_pending_request(tool["id"], user_id):
        problem = "Вы уже попросили. Ждём ответа хозяина"
    if problem:
        await query.answer(problem, show_alert=True)
        return

    await query.answer()
    db.set_username(user_id, update.effective_user.username or "")
    req_id = db.create_request(tool["id"], user_id)
    delivered = await notify(
        ctx.bot, tool["owner_id"],
        t("request_received", lang=lng, requester=requester["name"], tool=tool["name"]),
        reply_markup=approve_keyboard(req_id, lng),
    )
    if not delivered:
        db.update_request_status(req_id, "declined")
        await query.message.reply_text("Не получилось связаться с хозяином: бот не может ему написать.")
        return

    await query.edit_message_reply_markup(reply_markup=None)
    await query.message.reply_text(
        t("request_sent", lang=lng, owner=tool["owner_name"]),
        parse_mode=ParseMode.HTML
    )


async def approve_callback(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    lng = lang(update)
    chat_id = update.effective_chat.id
    action, req_id_str = query.data.split(":")
    req_id = int(req_id_str)

    req = db.get_request(req_id)
    tool = db.get_tool(req["tool_id"]) if req else None
    problem = None
    if not tool:
        problem = "Этого инструмента больше нет"
    elif tool["owner_id"] != update.effective_user.id:
        problem = "Это не ваш инструмент"
    elif req["status"] != "pending":
        problem = "На этот запрос вы уже ответили"
    elif action == "approve" and tool["status"] != "free":
        problem = "Инструмент сейчас у другого соседа. Сначала примите возврат"
    if problem:
        await query.answer(problem, show_alert=True)
        return ConversationHandler.END

    await query.answer()
    requester = db.get_user(req["requester_id"])

    if action == "decline":
        db.update_request_status(req_id, "declined")
        await notify(ctx.bot, req["requester_id"], t("request_declined", lang=lng, owner=tool["owner_name"]))
        await query.edit_message_text(
            t("owner_declined", lang=lng, requester=requester["name"]),
            parse_mode=ParseMode.HTML
        )
        return ConversationHandler.END

    # The request stays pending, buttons included, until the owner has named the days:
    # if they get distracted here, they can simply press "Разрешить" again.
    ctx.user_data["approving"] = {"req_id": req_id, "message_id": query.message.message_id}
    await ctx.bot.send_message(
        chat_id,
        f"На сколько дней одалживаешь <b>{esc(tool['name'])}</b>? Берёт {esc(requester['name'])}.\n"
        f"<i>Напиши число, например: 3. Передумал — /cancel</i>",
        parse_mode=ParseMode.HTML
    )
    return ASK_DURATION


async def receive_duration(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    if "approving" not in ctx.user_data:  # cancelled from another dialog
        await update.message.reply_text(t("cancelled", lang=lang(update)))
        return ConversationHandler.END

    match = re.fullmatch(r"(\d{1,3})(\s*(д|дн|дня|дней|день)\.?)?", update.message.text.strip().lower())
    days = int(match[1]) if match else 0
    if not 1 <= days <= MAX_LOAN_DAYS:
        await update.message.reply_text(f"Напиши число дней от 1 до {MAX_LOAN_DAYS}, например: 3")
        return ASK_DURATION

    ctx.user_data["approving"]["days"] = days
    await update.message.reply_text("Есть особые условия? Напиши или /skip")
    return ASK_NOTES


async def receive_notes(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    return await _finalise_approval(update, ctx, update.message.text.strip())


async def skip_notes(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    return await _finalise_approval(update, ctx, notes="")


async def _finalise_approval(update: Update, ctx: ContextTypes.DEFAULT_TYPE, notes: str) -> int:
    a = ctx.user_data.pop("approving", None)
    if not a:  # cancelled from another dialog
        await update.message.reply_text(t("cancelled", lang=lang(update)))
        return ConversationHandler.END

    owner = update.effective_user
    due = today() + timedelta(days=a["days"])

    if not db.approve_request(a["req_id"], owner.id, due.isoformat(), notes):
        await update.message.reply_text("Не получилось: инструмент уже отдан или удалён.")
        return ConversationHandler.END

    req = db.get_request(a["req_id"])
    tool = db.get_tool(req["tool_id"])
    db.set_username(owner.id, owner.username or "")
    db.update_karma(
        owner.id,
        1,
        reason="share_approved",
        tool_id=tool["id"],
        partner_id=req["requester_id"],
        note=notes,
    )

    try:
        await ctx.bot.edit_message_reply_markup(update.effective_chat.id, a["message_id"], reply_markup=None)
    except TelegramError as e:
        log.info("Could not remove answered buttons: %s", e)

    due_display = due.strftime("%d.%m")
    delivered = await notify(
        ctx.bot, req["requester_id"],
        f"✅ <b>{esc(tool['owner_name'])}</b> разрешил взять <b>{esc(tool['name'])}</b>!\n"
        f"Напишите: {contact(owner.id, owner.username, tool['owner_name'])}\n"
        f"📅 Вернуть до: <b>{due_display}</b>"
        + (f"\n📝 Условия: {esc(notes)}" if notes else ""),
    )
    borrower = contact(req["requester_id"], tool["borrower_username"], tool["borrower_name"])
    await update.message.reply_text(
        f"✅ Договорились: {borrower} вернёт до {due_display}."
        + ("" if delivered else "\n⚠️ Бот не смог написать этому человеку. Напишите сами."),
        parse_mode=ParseMode.HTML
    )
    return ConversationHandler.END


# ── /return ────────────────────────────────────────────────────────────────

async def cmd_return(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """Borrower marks tool as returned."""
    taken = db.get_borrowed_tools(update.effective_user.id)
    if not taken:
        await update.message.reply_text("У тебя нет взятых инструментов.")
        return

    buttons = [[InlineKeyboardButton(
        f"↩️ {tool['name']} → {tool['owner_name']}",
        callback_data=f"return:{tool['id']}"
    )] for tool in taken]
    await update.message.reply_text(
        "Что возвращаешь?",
        reply_markup=InlineKeyboardMarkup(buttons)
    )


async def return_callback(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    # Buttons sent by older versions also carry the owner's id after the tool's.
    tool = db.get_tool(int(query.data.split(":")[1]))
    if not tool or tool["borrower_id"] != update.effective_user.id or tool["status"] != "taken":
        await query.answer("Этот инструмент не числится у вас", show_alert=True)
        return

    await query.answer()
    delivered = await notify(
        ctx.bot, tool["owner_id"],
        f"↩️ <b>{esc(tool['borrower_name'])}</b> возвращает <b>{esc(tool['name'])}</b>.\nПодтвердить возврат?",
        reply_markup=owner_return_keyboard(tool["id"], update.effective_user.id),
    )
    await query.edit_message_text(
        f"⏳ Ждём подтверждения от {tool['owner_name']}." if delivered
        else f"Бот не может написать {tool['owner_name']}. Попросите подтвердить возврат через /mine."
    )


async def return_confirmation_callback(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    action, tool_id_str, borrower_id_str = query.data.split(":")
    borrower_id = int(borrower_id_str)
    tool = db.get_tool(int(tool_id_str))

    if not tool or tool["owner_id"] != update.effective_user.id:
        await query.answer("Это не ваш инструмент", show_alert=True)
        return ConversationHandler.END
    if tool["status"] != "taken" or tool["borrower_id"] != borrower_id:
        await query.answer("Инструмент уже не числится на руках", show_alert=True)
        return ConversationHandler.END

    await query.answer()
    if action == "return_no":
        await query.edit_message_text(f"Ок, <b>{esc(tool['name'])}</b> остаётся на руках.", parse_mode=ParseMode.HTML)
        return ConversationHandler.END

    borrower = db.get_user(borrower_id)
    ctx.user_data["returning_tool"] = {
        "tool_id": tool["id"],
        "tool_name": tool["name"],
        "borrower_id": borrower_id,
        "borrower_name": borrower["name"] if borrower else "Пользователь",
    }
    await query.edit_message_text(
        f"Как прошёл возврат <b>{esc(tool['name'])}</b>?\nНапишите примечание или /skip.",
        parse_mode=ParseMode.HTML,
    )
    return RETURN_OWNER_NOTE


async def receive_return_note(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    return await finalise_return(update, ctx, update.message.text.strip())


async def skip_return_note(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    return await finalise_return(update, ctx, note="")


async def finalise_return(update: Update, ctx: ContextTypes.DEFAULT_TYPE, note: str) -> int:
    data = ctx.user_data.pop("returning_tool", {})
    if not data:
        await update.message.reply_text("Не нашёл возврат для подтверждения.")
        return ConversationHandler.END

    tool = db.get_tool(data["tool_id"])
    if not tool or tool["owner_id"] != update.effective_user.id:
        await update.message.reply_text("Это не ваш инструмент.")
        return ConversationHandler.END
    if tool["status"] != "taken" or tool.get("borrower_id") != data["borrower_id"]:
        await update.message.reply_text("Инструмент уже не числится на руках.")
        return ConversationHandler.END

    db.set_tool_status(tool["id"], "free", borrower_id=None, due_date=None, notes=None)
    db.update_karma(
        data["borrower_id"],
        1,
        reason="return_confirmed",
        tool_id=tool["id"],
        partner_id=update.effective_user.id,
        note=note,
    )

    note_line = f"\n📝 {esc(note)}" if note else ""
    await update.message.reply_text(
        f"✅ <b>{esc(tool['name'])}</b> {ru_adj(tool['name'], 'returned')}. "
        f"{esc(data['borrower_name'])} получает +1 к карме.{note_line}",
        parse_mode=ParseMode.HTML,
    )
    await notify(
        ctx.bot, data["borrower_id"],
        f"✅ {esc(tool['owner_name'])} подтвердил возврат <b>{esc(tool['name'])}</b>. Карма +1 🌱",
    )
    return ConversationHandler.END


# ── Reminders (daily job) ──────────────────────────────────────────────────

async def send_reminders(bot):
    for tool in db.get_due_tomorrow_tools(today()):
        await notify(
            bot, tool["borrower_tg_id"],
            f"⏰ Напоминание: завтра нужно вернуть "
            f"<b>{esc(tool['name'])}</b>. Хозяин: {esc(tool['owner_name'])}.\n"
            f"Нажми /return когда вернёшь."
        )

    for tool in db.get_overdue_tools(today()):
        due = date.fromisoformat(tool["due_date"]).strftime("%d.%m")
        await notify(
            bot, tool["borrower_tg_id"],
            f"🔴 <b>{esc(tool['name'])}</b>: срок возврата был {due}.\n"
            f"Пожалуйста, напиши хозяину: {contact(tool['owner_tg_id'], tool['owner_username'], tool['owner_name'])}. "
            f"Уже вернул? Нажми /return."
        )
        await notify(
            bot, tool["owner_tg_id"],
            f"⚠️ <b>{esc(tool['name'])}</b> должны были вернуть {due}.\n"
            f"Можешь написать напрямую: "
            f"{contact(tool['borrower_tg_id'], tool['borrower_username'], tool['borrower_name'])}."
        )


async def send_reminders_job(ctx: ContextTypes.DEFAULT_TYPE):
    await send_reminders(ctx.bot)


# ── /help ──────────────────────────────────────────────────────────────────

async def cmd_help(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    lng = lang(update)
    await update.message.reply_text(t("welcome", lang=lng), parse_mode=ParseMode.HTML)


async def cmd_cancel(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    """Leave whatever dialog is in progress."""
    for key in ("pending", "approving", "editing_tool_id", "returning_tool",
                "onboarding_name", "onboarding_username"):
        ctx.user_data.pop(key, None)
    await update.message.reply_text(t("cancelled", lang=lang(update)), reply_markup=ReplyKeyboardRemove())
    return ConversationHandler.END


async def on_error(update: object, ctx: ContextTypes.DEFAULT_TYPE):
    log.error("Unhandled error", exc_info=ctx.error)
    if isinstance(update, Update) and update.effective_chat:
        await notify(ctx.bot, update.effective_chat.id, t("error_generic"))


# ── App assembly ───────────────────────────────────────────────────────────

def build_app(token: str, **builder_options) -> Application:
    """Everything except the network. Tests pass a fake `request` here."""
    db.init_db()

    builder = Application.builder().token(token)
    for option, value in builder_options.items():
        builder = getattr(builder, option)(value)
    app = builder.build()

    # A new photo or button press replaces an unfinished dialog instead of being ignored.
    dialog = dict(
        fallbacks=[CommandHandler("cancel", cmd_cancel)],
        allow_reentry=True,
        conversation_timeout=CONVERSATION_TIMEOUT if app.job_queue else None,
        per_chat=False,
        per_user=True,
    )

    # Registration + add-tool conversation
    conv = ConversationHandler(
        entry_points=[
            CommandHandler("start", cmd_start),
            MessageHandler(filters.PHOTO, receive_photo),
            MessageHandler(filters.Document.IMAGE, receive_photo),
        ],
        states={
            ASK_NAME:     [MessageHandler(filters.TEXT & ~filters.COMMAND, receive_name)],
            ASK_LOCATION: [MessageHandler((filters.TEXT & ~filters.COMMAND) | filters.LOCATION, receive_location)],
            CONFIRM_TOOL: [CallbackQueryHandler(confirm_callback, pattern=r"^confirm:")],
            CORRECT_NAME: [MessageHandler(filters.TEXT & ~filters.COMMAND, receive_correction)],
        },
        **dialog,
    )

    # Approval + duration/notes conversation
    approval_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(approve_callback, pattern=r"^(approve|decline):")],
        states={
            ASK_DURATION: [MessageHandler(filters.TEXT & ~filters.COMMAND, receive_duration)],
            ASK_NOTES:    [
                MessageHandler(filters.TEXT & ~filters.COMMAND, receive_notes),
                CommandHandler("skip", skip_notes),
            ],
        },
        **dialog,
    )

    # Owner tool management + owner-confirmed returns.
    management_conv = ConversationHandler(
        entry_points=[
            CallbackQueryHandler(mine_callback, pattern=r"^mine_(view|edit|photo|syn|desc|storage|visibility|delete):\d+$"),
            CallbackQueryHandler(owner_return_from_mine_callback, pattern=r"^owner_return:\d+$"),
            CallbackQueryHandler(return_confirmation_callback, pattern=r"^return_(ok|no):\d+:\d+$"),
        ],
        states={
            EDIT_TOOL_NAME: [
                CallbackQueryHandler(edit_back_callback, pattern=r"^edit_back:\d+$"),
                MessageHandler(filters.TEXT & ~filters.COMMAND, receive_tool_name_edit),
            ],
            EDIT_TOOL_PHOTO: [
                CallbackQueryHandler(edit_back_callback, pattern=r"^edit_back:\d+$"),
                MessageHandler(filters.PHOTO | filters.Document.IMAGE, receive_tool_photo_edit),
            ],
            EDIT_TOOL_SYNONYMS: [
                CallbackQueryHandler(edit_back_callback, pattern=r"^edit_back:\d+$"),
                CallbackQueryHandler(synonyms_choice_callback, pattern=r"^syn_(auto|keep|clear):\d+$"),
                MessageHandler(filters.TEXT & ~filters.COMMAND, receive_tool_synonyms_edit),
                CommandHandler("clear", clear_tool_synonyms),
                CommandHandler("skip", keep_tool_synonyms),
            ],
            EDIT_TOOL_DESCRIPTION: [
                CallbackQueryHandler(edit_back_callback, pattern=r"^edit_back:\d+$"),
                MessageHandler(filters.TEXT & ~filters.COMMAND, receive_tool_description_edit),
                CommandHandler("clear", clear_tool_description),
            ],
            EDIT_TOOL_STORAGE: [
                CallbackQueryHandler(edit_back_callback, pattern=r"^edit_back:\d+$"),
                MessageHandler(filters.TEXT & ~filters.COMMAND, receive_tool_storage_edit),
                CommandHandler("clear", clear_tool_storage),
            ],
            RETURN_OWNER_NOTE: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, receive_return_note),
                CommandHandler("skip", skip_return_note),
            ],
        },
        **dialog,
    )

    # management_conv first: while it waits for a replacement photo, conv would take
    # that photo for a new tool.
    app.add_handler(management_conv)
    app.add_handler(approval_conv)
    app.add_handler(conv)
    app.add_handler(CommandHandler("add",    cmd_add))
    app.add_handler(CommandHandler("search", cmd_search))
    app.add_handler(CommandHandler("location", cmd_location))
    app.add_handler(CommandHandler("mine",   cmd_mine))
    app.add_handler(CommandHandler("return", cmd_return))
    app.add_handler(CommandHandler("help",   cmd_help))
    app.add_handler(CommandHandler("cancel", cmd_cancel))
    app.add_handler(CallbackQueryHandler(request_callback, pattern=r"^req:"))
    app.add_handler(CallbackQueryHandler(mine_back_callback, pattern=r"^mine_back$"))
    app.add_handler(CallbackQueryHandler(delete_tool_callback, pattern=r"^mine_delete_(yes|no):\d+$"))
    app.add_handler(CallbackQueryHandler(return_callback,  pattern=r"^return:"))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND & filters.ChatType.PRIVATE, plain_text_search))
    app.add_error_handler(on_error)

    if app.job_queue:
        app.job_queue.run_daily(send_reminders_job, time=time(hour=9, tzinfo=TZ))
    else:
        log.warning("JobQueue is not available; reminders are disabled. Install python-telegram-bot[job-queue].")
    return app


def main():
    logging.basicConfig(
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        level=logging.INFO
    )
    # httpx logs every request URL at INFO, and Telegram URLs contain the bot token.
    logging.getLogger("httpx").setLevel(logging.WARNING)

    token = os.getenv("BOT_TOKEN")
    if not token:
        raise SystemExit("BOT_TOKEN is not set. Put it into .env or export it in the environment.")
    if not os.getenv("ANTHROPIC_API_KEY"):
        log.warning("ANTHROPIC_API_KEY is not set: people will have to type tool names themselves.")

    log.info("Toolstoy bot starting...")
    build_app(token).run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
