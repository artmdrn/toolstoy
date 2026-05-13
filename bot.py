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

import logging
import os
import json
from datetime import datetime, timedelta, time
from dotenv import load_dotenv
from telegram import (
    Update, InlineKeyboardMarkup, InlineKeyboardButton, ReplyKeyboardRemove,
    ReplyKeyboardMarkup, KeyboardButton
)
from telegram.ext import (
    Application, CommandHandler, MessageHandler, CallbackQueryHandler,
    ConversationHandler, filters, ContextTypes
)
import db
import ai
from i18n import t

load_dotenv()

logging.basicConfig(
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    level=logging.INFO
)
log = logging.getLogger(__name__)

BOT_TOKEN = os.getenv("BOT_TOKEN")
if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN is not set. Put it into .env or export it in the environment.")

# ── Conversation states ────────────────────────────────────────────────────
(
    ASK_NAME, ASK_LOCATION, CONFIRM_TOOL, CORRECT_NAME,
    ASK_DURATION, ASK_NOTES, EDIT_TOOL_NAME, EDIT_TOOL_PHOTO,
    EDIT_TOOL_SYNONYMS, EDIT_TOOL_DESCRIPTION, EDIT_TOOL_STORAGE,
    RETURN_OWNER_NOTE,
) = range(12)


# ── Helpers ────────────────────────────────────────────────────────────────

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
        days_left = (due_dt - datetime.now().date()).days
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
    notes = f"\n📝 {tool['notes']}" if tool.get("notes") else ""
    visibility = "в поиске" if tool.get("is_public", 1) else "скрыт из поиска"
    description = tool.get("description") or "не указано"
    storage = tool.get("storage_location") or "не указано"
    return (
        f"🔧 *{tool['name']}*\n"
        f"{owned_tool_status(tool)}\n"
        f"👁 {visibility}\n"
        f"📝 {description}\n"
        f"📦 {storage}\n"
        f"🏷 {format_synonyms(tool)}"
        f"{notes}"
    )


# ── /start ─────────────────────────────────────────────────────────────────

async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    tg = update.effective_user
    lng = "ru"  # default; TODO: detect from tg.language_code

    existing = db.get_user(tg.id)
    if existing:
        await update.message.reply_text(t("welcome", lang=lng), parse_mode="Markdown")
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
        location = f"{loc.latitude:.5f}, {loc.longitude:.5f}"
    else:
        location = update.message.text.strip()

    tg = update.effective_user
    name = ctx.user_data.pop("onboarding_name", tg.first_name or "")
    username = ctx.user_data.pop("onboarding_username", tg.username or "")
    db.upsert_user(tg.id, username, name, lang="ru", location=location)
    await update.message.reply_text(
        t("registered", name=name),
        parse_mode="Markdown",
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
        current = user.get("location") or "не указан"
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

async def receive_image_document(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    """Accept images sent as files, not only Telegram-compressed photos."""
    lng = lang(update)
    user = db.get_user(update.effective_user.id)
    if not user:
        await update.message.reply_text(t("error_not_registered", lang=lng))
        return ConversationHandler.END

    doc = update.message.document
    if not doc or not (doc.mime_type or "").startswith("image/"):
        return ConversationHandler.END

    await update.message.reply_text(t("recognizing", lang=lng))
    file = await ctx.bot.get_file(doc.file_id)
    image_bytes = await file.download_as_bytearray()

    try:
        result = ai.recognize_tool(bytes(image_bytes))
    except Exception:
        log.exception("AI recognition failed")
        ctx.user_data["pending"] = {
            "name": "", "name_raw": "", "category": "other",
            "photo_id": doc.file_id, "confidence": "low", "synonyms": [],
        }
        await update.message.reply_text(
            t("error_recognition_failed", lang=lng) + "\n\nНапиши название инструмента вручную — я всё равно добавлю его в базу."
        )
        return CORRECT_NAME

    ctx.user_data["pending"] = {
        "name": result["name_ru"],
        "name_raw": result.get("name_en", ""),
        "category": result.get("category", "other"),
        "photo_id": doc.file_id,
        "confidence": result.get("confidence", "low"),
        "synonyms": list(dict.fromkeys(
            result.get("synonyms_ru", []) + result.get("synonyms_en", []) + [result.get("name_en", "")]
        )),
    }

    conf_label = confidence_label(result.get("confidence", "low"), lng)
    syns = result.get("synonyms_ru", [])
    syn_line = f"\nТакже: _{', '.join(syns)}_" if syns else ""
    await update.message.reply_text(
        f"Определил: *{result['name_ru']}*\n"
        f"Категория: {result.get('category', '—')}\n"
        f"Уверенность: {conf_label}"
        f"{syn_line}\n\nДобавляем?",
        parse_mode="Markdown",
        reply_markup=confirm_keyboard(lng)
    )
    return CONFIRM_TOOL


async def receive_photo(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    lng = lang(update)
    user = db.get_user(update.effective_user.id)
    if not user:
        await update.message.reply_text(t("error_not_registered", lang=lng))
        return ConversationHandler.END

    await update.message.reply_text(t("recognizing", lang=lng))

    # Download highest-res photo
    photo = update.message.photo[-1]
    file = await ctx.bot.get_file(photo.file_id)
    image_bytes = await file.download_as_bytearray()

    try:
        result = ai.recognize_tool(bytes(image_bytes))
    except Exception as e:
        log.exception("AI recognition failed")
        ctx.user_data["pending"] = {
            "name": "",
            "name_raw": "",
            "category": "other",
            "photo_id": photo.file_id,
            "confidence": "low",
            "synonyms": [],
        }
        await update.message.reply_text(
            t("error_recognition_failed", lang=lng) + "\n\nНапиши название инструмента вручную — я всё равно добавлю его в базу."
        )
        return CORRECT_NAME

    # Store in context for confirmation step
    ctx.user_data["pending"] = {
        "name": result["name_ru"],
        "name_raw": result.get("name_en", ""),
        "category": result.get("category", "other"),
        "photo_id": photo.file_id,
        "confidence": result.get("confidence", "low"),
        "synonyms": list(dict.fromkeys(
            result.get("synonyms_ru", [])
            + result.get("synonyms_en", [])
            + [result.get("name_en", "")]
        )),
    }

    conf_label = confidence_label(result.get("confidence", "low"), lng)
    syns = result.get("synonyms_ru", [])
    syn_line = f"\nТакже: _{', '.join(syns)}_" if syns else ""
    await update.message.reply_text(
        f"Определил: *{result['name_ru']}*\n"
        f"Категория: {result.get('category', '—')}\n"
        f"Уверенность: {conf_label}"
        f"{syn_line}\n\nДобавляем?",
        parse_mode="Markdown",
        reply_markup=confirm_keyboard(lng)
    )
    return CONFIRM_TOOL


async def confirm_callback(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    lng = lang(update)
    action = query.data.split(":")[1]

    if action == "yes":
        p = ctx.user_data.get("pending", {})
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
            parse_mode="Markdown"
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
    p["name"] = name
    ctx.user_data["pending"] = p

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
        parse_mode="Markdown"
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
        await update.message.reply_text(t("search_empty", lang=lng), parse_mode="Markdown")
        return

    await update.message.reply_text(
        t("search_results", lang=lng, count=len(results)),
        parse_mode="Markdown"
    )

    for tool in results:
        is_mine = tool["owner_id"] == update.effective_user.id
        own_visibility = ""
        if is_mine and not tool.get("is_public", 1):
            own_visibility = f"\n🙈 {ru_adj(tool['name'], 'hidden')} из поиска для соседей"
        text = (
            f"🔧 *{tool['name']}*\n"
            + (f"📝 {tool['description']}\n" if tool.get("description") else "")
            + f"👤 {tool['owner_name']}"
            + (f" · @{tool['owner_username']}" if tool['owner_username'] and is_mine else "")
            + f"\n📍 {tool['location'] or 'локация не указана'}\n"
            + f"📊 {ru_adj(tool['name'], 'free') if tool['status'] == 'free' else '🔴 ' + ru_adj(tool['name'], 'busy')}"
            + own_visibility
        )
        kb = None if is_mine or tool["status"] != "free" else tool_keyboard(tool["id"], lng)
        if tool.get("photo_id"):
            try:
                await update.message.reply_photo(
                    photo=tool["photo_id"],
                    caption=text,
                    parse_mode="Markdown",
                    reply_markup=kb,
                )
            except Exception:
                log.exception("Failed to send tool photo; falling back to text")
                await update.message.reply_text(text, parse_mode="Markdown", reply_markup=kb)
        else:
            await update.message.reply_text(text, parse_mode="Markdown", reply_markup=kb)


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
            parse_mode="Markdown"
        )
        return

    await update.message.reply_text(
        f"{level} · карма {karma}\n\nВаши инструменты:",
        reply_markup=mine_list_keyboard(tools),
    )


async def mine_callback(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    action, tool_id_str = query.data.split(":")
    tool_id = int(tool_id_str)
    tool = db.get_tool(tool_id)

    if not tool or tool["owner_id"] != update.effective_user.id:
        await query.answer("Это не ваш инструмент", show_alert=True)
        return ConversationHandler.END

    if action == "mine_view":
        text = mine_card_text(tool)
        if tool.get("photo_id"):
            try:
                await query.message.reply_photo(
                    photo=tool["photo_id"],
                    caption=text,
                    parse_mode="Markdown",
                    reply_markup=mine_keyboard(tool),
                )
            except Exception:
                log.exception("Failed to send tool card photo; falling back to text")
                await query.message.reply_text(text, parse_mode="Markdown", reply_markup=mine_keyboard(tool))
        else:
            await query.message.reply_text(text, parse_mode="Markdown", reply_markup=mine_keyboard(tool))
        return ConversationHandler.END

    if action == "mine_edit":
        ctx.user_data["editing_tool_id"] = tool_id
        await query.message.reply_text(
            f"Новое название для *{tool['name']}*:",
            parse_mode="Markdown",
            reply_markup=edit_back_keyboard(tool_id),
        )
        return EDIT_TOOL_NAME

    if action == "mine_photo":
        ctx.user_data["editing_tool_id"] = tool_id
        await query.message.reply_text(
            f"Отправьте новое фото для *{tool['name']}*.",
            parse_mode="Markdown",
            reply_markup=edit_back_keyboard(tool_id),
        )
        return EDIT_TOOL_PHOTO

    if action == "mine_syn":
        ctx.user_data["editing_tool_id"] = tool_id
        await query.message.reply_text(
            f"Синонимы для *{tool['name']}* сейчас: {format_synonyms(tool)}\n\n"
            "Напишите новый список через запятую, /clear чтобы очистить или /skip чтобы оставить как есть.",
            parse_mode="Markdown",
            reply_markup=synonyms_edit_keyboard(tool_id),
        )
        return EDIT_TOOL_SYNONYMS

    if action == "mine_desc":
        ctx.user_data["editing_tool_id"] = tool_id
        current = tool.get("description") or "не указано"
        await query.message.reply_text(
            f"Примечание к *{tool['name']}* сейчас: {current}\n\n"
            "Напишите описание, например: `бензиновая, самоходная` или /clear.",
            parse_mode="Markdown",
            reply_markup=edit_back_keyboard(tool_id),
        )
        return EDIT_TOOL_DESCRIPTION

    if action == "mine_storage":
        ctx.user_data["editing_tool_id"] = tool_id
        current = tool.get("storage_location") or "не указано"
        await query.message.reply_text(
            f"Где лежит *{tool['name']}*?\nСейчас: {current}\n\n"
            "Напишите место, например: `гараж, стеллаж 2` или /clear.",
            parse_mode="Markdown",
            reply_markup=edit_back_keyboard(tool_id),
        )
        return EDIT_TOOL_STORAGE

    if action == "mine_visibility":
        new_public = not bool(tool.get("is_public", 1))
        ok = db.set_tool_public(tool_id, update.effective_user.id, new_public)
        if not ok:
            await query.answer("Не получилось обновить видимость", show_alert=True)
            return ConversationHandler.END
        tool["is_public"] = 1 if new_public else 0
        await query.edit_message_reply_markup(reply_markup=mine_keyboard(tool))
        await query.message.reply_text(
            f"✅ *{tool['name']}* теперь "
            f"{ru_adj(tool['name'], 'visible') if new_public else ru_adj(tool['name'], 'hidden')} в поиске.",
            parse_mode="Markdown",
        )
        return ConversationHandler.END

    if action == "mine_delete":
        if tool["status"] != "free":
            await query.answer("Нельзя удалить инструмент, пока он у кого-то на руках", show_alert=True)
            return ConversationHandler.END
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
        await query.message.reply_text(t("mine_empty", lang=lang(update)), parse_mode="Markdown")
        return

    karma = user.get("karma", 0)
    level = db.karma_level(karma)
    await query.message.reply_text(
        f"{level} · карма {karma}\n\nВаши инструменты:",
        reply_markup=mine_list_keyboard(tools),
    )


async def show_mine_card(message, tool: dict):
    text = mine_card_text(tool)
    if tool.get("photo_id"):
        try:
            await message.reply_photo(
                photo=tool["photo_id"],
                caption=text,
                parse_mode="Markdown",
                reply_markup=mine_keyboard(tool),
            )
            return
        except Exception:
            log.exception("Failed to send tool card photo; falling back to text")
    await message.reply_text(text, parse_mode="Markdown", reply_markup=mine_keyboard(tool))


async def edit_back_callback(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    _, tool_id_str = query.data.split(":")
    tool_id = int(tool_id_str)
    ctx.user_data.pop("editing_tool_id", None)

    tool = db.get_tool(tool_id)
    if not tool or tool["owner_id"] != update.effective_user.id:
        await query.answer("Это не ваш инструмент", show_alert=True)
        return ConversationHandler.END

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

    await update.message.reply_text(f"✅ Теперь это *{name}*.", parse_mode="Markdown")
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
    await query.answer()
    action, tool_id_str = query.data.split(":")
    tool_id = int(tool_id_str)
    ctx.user_data.pop("editing_tool_id", None)

    tool = db.get_tool(tool_id)
    if not tool or tool["owner_id"] != update.effective_user.id:
        await query.answer("Это не ваш инструмент", show_alert=True)
        return ConversationHandler.END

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
    await query.answer()
    action, tool_id_str = query.data.rsplit(":", 1)
    tool_id = int(tool_id_str)

    if action == "mine_delete_no":
        tool = db.get_tool(tool_id)
        if tool and tool["owner_id"] == update.effective_user.id:
            await query.edit_message_reply_markup(reply_markup=mine_keyboard(tool))
        return

    tool = db.get_tool(tool_id)
    if not tool or tool["owner_id"] != update.effective_user.id:
        await query.answer("Это не ваш инструмент", show_alert=True)
        return
    if db.delete_tool(tool_id, update.effective_user.id):
        await query.edit_message_text(f"🗑 *{tool['name']}* удалён.", parse_mode="Markdown")
    else:
        await query.answer("Удалить можно только свободный инструмент", show_alert=True)


async def owner_return_from_mine_callback(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    tool_id = int(query.data.split(":")[1])
    tool = db.get_tool(tool_id)

    if not tool or tool["owner_id"] != update.effective_user.id:
        await query.answer("Это не ваш инструмент", show_alert=True)
        return ConversationHandler.END
    if tool["status"] != "taken" or not tool.get("borrower_id"):
        await query.answer("Инструмент не числится на руках", show_alert=True)
        return ConversationHandler.END

    await query.message.reply_text(
        f"Подтвердить, что *{tool['borrower_name']}* вернул *{tool['name']}*?",
        parse_mode="Markdown",
        reply_markup=owner_return_keyboard(tool_id, tool["borrower_id"]),
    )
    return ConversationHandler.END


# ── Request flow ───────────────────────────────────────────────────────────

async def request_callback(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    lng = lang(update)

    tool_id = int(query.data.split(":")[1])
    tool = db.get_tool(tool_id)
    if not tool:
        await query.answer("Инструмент не найден", show_alert=True)
        return

    requester = db.get_user(update.effective_user.id)
    if not requester:
        await query.answer(t("error_not_registered", lang=lng), show_alert=True)
        return

    req_id = db.create_request(tool_id, update.effective_user.id)

    # Notify owner
    await ctx.bot.send_message(
        chat_id=tool["owner_id"],
        text=t("request_received",
               lang=lng,
               requester=requester["name"],
               tool=tool["name"]),
        parse_mode="Markdown",
        reply_markup=approve_keyboard(req_id, lng)
    )

    await query.edit_message_reply_markup(reply_markup=None)
    await query.message.reply_text(
        t("request_sent", lang=lng, owner=tool["owner_name"]),
        parse_mode="Markdown"
    )


async def approve_callback(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    lng = lang(update)

    action, req_id_str = query.data.split(":")
    req_id = int(req_id_str)
    req = db.get_request(req_id)
    if not req:
        return

    tool = db.get_tool(req["tool_id"])
    requester = db.get_user(req["requester_id"])
    owner = db.get_user(update.effective_user.id)

    if action == "approve":
        db.update_request_status(req_id, "approved")
        # Ask owner for duration before finalising
        ctx.user_data["approving"] = {
            "req_id": req_id,
            "tool_id": req["tool_id"],
            "requester_id": req["requester_id"],
            "requester_name": requester["name"],
            "requester_username": requester.get("username", ""),
        }
        await query.edit_message_text(
            f"На сколько дней одалживаешь *{tool['name']}* для {requester['name']}?\n"
            f"_(Напиши число, например: 3)_",
            parse_mode="Markdown"
        )
        return ASK_DURATION

    else:  # decline
        db.update_request_status(req_id, "declined")
        await ctx.bot.send_message(
            chat_id=req["requester_id"],
            text=t("request_declined", lang=lng, owner=owner["name"]),
            parse_mode="Markdown"
        )
        await query.edit_message_text(
            t("owner_declined", lang=lng, requester=requester["name"]),
            parse_mode="Markdown"
        )


async def receive_duration(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    lng = lang(update)
    text = update.message.text.strip()
    try:
        days = int(text)
    except ValueError:
        await update.message.reply_text("Напиши число дней, например: 3")
        return ASK_DURATION

    a = ctx.user_data.get("approving", {})
    due = (datetime.now() + timedelta(days=days)).strftime("%Y-%m-%d")
    due_display = (datetime.now() + timedelta(days=days)).strftime("%d.%m")

    ctx.user_data["approving"]["due_date"] = due
    ctx.user_data["approving"]["due_display"] = due_display

    await update.message.reply_text(
        f"Есть особые условия? Напиши или /skip",
    )
    return ASK_NOTES


async def receive_notes(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    notes = update.message.text.strip()
    if notes.startswith("/skip"):
        notes = ""
    return await _finalise_approval(update, ctx, notes)


async def skip_notes(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    return await _finalise_approval(update, ctx, notes="")


async def _finalise_approval(update: Update, ctx: ContextTypes.DEFAULT_TYPE, notes: str) -> int:
    lng = lang(update)
    a = ctx.user_data.pop("approving", {})
    due_date = a.get("due_date")
    due_display = a.get("due_display", "—")

    db.set_tool_status(a["tool_id"], "taken", a["requester_id"], due_date=due_date, notes=notes)
    db.update_karma(
        update.effective_user.id,
        1,
        reason="share_approved",
        tool_id=a["tool_id"],
        partner_id=a["requester_id"],
        note=notes,
    )

    notes_line = f"\n📝 Условия: {notes}" if notes else ""
    await ctx.bot.send_message(
        chat_id=a["requester_id"],
        text=(
            f"✅ *{db.get_user(update.effective_user.id)['name']}* разрешил!\n"
            f"Напишите им: @{db.get_user(update.effective_user.id).get('username', '—')}\n"
            f"📅 Вернуть до: *{due_display}*"
            f"{notes_line}"
        ),
        parse_mode="Markdown"
    )
    await update.message.reply_text(
        f"✅ Договорились: {a['requester_name']} вернёт до {due_display}.",
        parse_mode="Markdown"
    )
    return ConversationHandler.END


# ── /return ────────────────────────────────────────────────────────────────

async def cmd_return(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """Borrower marks tool as returned."""
    lng = lang(update)
    tg_id = update.effective_user.id

    # Find tools taken by this user
    with db.get_conn() as conn:
        rows = conn.execute("""
            SELECT t.*, u.name as owner_name, u.tg_id as owner_tg_id
            FROM tools t JOIN users u ON t.owner_id = u.tg_id
            WHERE t.borrower_id = ? AND t.status = 'taken'
        """, (tg_id,)).fetchall()
    taken = [dict(r) for r in rows]

    if not taken:
        await update.message.reply_text("У тебя нет взятых инструментов.")
        return

    buttons = [[InlineKeyboardButton(
        f"↩️ {t['name']} → {t['owner_name']}",
        callback_data=f"return:{t['id']}:{t['owner_tg_id']}"
    )] for t in taken]
    await update.message.reply_text(
        "Что возвращаешь?",
        reply_markup=InlineKeyboardMarkup(buttons)
    )


async def return_callback(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    _, tool_id_str, owner_tg_str = query.data.split(":")
    tool_id = int(tool_id_str)
    owner_tg = int(owner_tg_str)

    tool = db.get_tool(tool_id)
    returner = db.get_user(update.effective_user.id)

    if not tool or tool.get("borrower_id") != update.effective_user.id or tool["status"] != "taken":
        await query.answer("Этот инструмент не числится у вас", show_alert=True)
        return

    await query.edit_message_text(f"⏳ Ждём подтверждения от {tool['owner_name']}.")
    await ctx.bot.send_message(
        chat_id=owner_tg,
        text=f"↩️ *{returner['name']}* говорит, что вернул *{tool['name']}*.\nПодтвердить возврат?",
        parse_mode="Markdown",
        reply_markup=owner_return_keyboard(tool_id, update.effective_user.id),
    )


async def return_confirmation_callback(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    action, tool_id_str, borrower_id_str = query.data.split(":")
    tool_id = int(tool_id_str)
    borrower_id = int(borrower_id_str)
    tool = db.get_tool(tool_id)

    if not tool or tool["owner_id"] != update.effective_user.id:
        await query.answer("Это не ваш инструмент", show_alert=True)
        return ConversationHandler.END

    if action == "return_no":
        await query.edit_message_text(f"Ок, *{tool['name']}* остаётся на руках.", parse_mode="Markdown")
        return ConversationHandler.END

    return await ask_return_note(query, ctx, tool, borrower_id)


async def ask_return_note(query, ctx: ContextTypes.DEFAULT_TYPE, tool: dict, borrower_id: int) -> int:
    if tool["status"] != "taken" or tool.get("borrower_id") != borrower_id:
        await query.answer("Инструмент уже не числится на руках", show_alert=True)
        return ConversationHandler.END

    borrower = db.get_user(borrower_id)
    ctx.user_data["returning_tool"] = {
        "tool_id": tool["id"],
        "tool_name": tool["name"],
        "borrower_id": borrower_id,
        "borrower_name": borrower["name"] if borrower else "Пользователь",
    }
    await query.edit_message_text(
        f"Как прошёл возврат *{tool['name']}*?\nНапишите примечание или /skip.",
        parse_mode="Markdown",
    )
    return RETURN_OWNER_NOTE


async def receive_return_note(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    note = update.message.text.strip()
    if note.startswith("/skip"):
        note = ""
    return await finalise_return(update, ctx, note)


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

    note_line = f"\n📝 {note}" if note else ""
    await update.message.reply_text(
        f"✅ *{tool['name']}* {ru_adj(tool['name'], 'returned')}. "
        f"{data['borrower_name']} получает +1 к карме.{note_line}",
        parse_mode="Markdown",
    )
    await ctx.bot.send_message(
        chat_id=data["borrower_id"],
        text=f"✅ {tool['owner_name']} подтвердил возврат *{tool['name']}*. Карма +1 🌱",
        parse_mode="Markdown",
    )
    return ConversationHandler.END


# ── Reminders (daily job) ──────────────────────────────────────────────────

async def send_reminders(app):
    # Due tomorrow → remind borrower
    for tool in db.get_due_tomorrow_tools():
        try:
            await app.bot.send_message(
                chat_id=tool["borrower_tg_id"],
                text=(
                    f"⏰ Напоминание: завтра нужно вернуть "
                    f"*{tool['name']}* хозяину {tool['owner_name']}.\n"
                    f"Нажми /return когда вернёшь."
                ),
                parse_mode="Markdown"
            )
        except Exception as e:
            log.warning(f"Reminder failed: {e}")

    # Overdue → notify both parties
    for tool in db.get_overdue_tools():
        try:
            await app.bot.send_message(
                chat_id=tool["borrower_tg_id"],
                text=(
                    f"🔴 *{tool['name']}* нужно было вернуть вчера.\n"
                    f"Пожалуйста, договорись с {tool['owner_name']} или нажми /return."
                ),
                parse_mode="Markdown"
            )
            await app.bot.send_message(
                chat_id=tool["owner_tg_id"],
                text=(
                    f"⚠️ *{tool['borrower_name']}* не вернул *{tool['name']}* в срок.\n"
                    f"Можешь написать им напрямую."
                ),
                parse_mode="Markdown"
            )
        except Exception as e:
            log.warning(f"Overdue notify failed: {e}")


async def send_reminders_job(ctx: ContextTypes.DEFAULT_TYPE):
    await send_reminders(ctx.application)


# ── /help ──────────────────────────────────────────────────────────────────

async def cmd_help(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    lng = lang(update)
    await update.message.reply_text(t("welcome", lang=lng), parse_mode="Markdown")


# ── App assembly ───────────────────────────────────────────────────────────

def main():
    db.init_db()

    app = Application.builder().token(BOT_TOKEN).build()

    # Registration + add-tool conversation
    conv = ConversationHandler(
        entry_points=[
            CommandHandler("start", cmd_start),
            MessageHandler(filters.PHOTO, receive_photo),
            MessageHandler(filters.Document.IMAGE, receive_image_document),
        ],
        states={
            ASK_NAME:     [MessageHandler(filters.TEXT & ~filters.COMMAND, receive_name)],
            ASK_LOCATION: [MessageHandler((filters.TEXT & ~filters.COMMAND) | filters.LOCATION, receive_location)],
            CONFIRM_TOOL: [CallbackQueryHandler(confirm_callback, pattern=r"^confirm:")],
            CORRECT_NAME: [MessageHandler(filters.TEXT & ~filters.COMMAND, receive_correction)],
        },
        fallbacks=[CommandHandler("start", cmd_start)],
        per_chat=False,
        per_user=True,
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
        fallbacks=[],
        per_chat=False,
        per_user=True,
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
        fallbacks=[],
        per_chat=False,
        per_user=True,
    )

    app.add_handler(conv)
    app.add_handler(approval_conv)
    app.add_handler(management_conv)
    app.add_handler(CommandHandler("add",    cmd_add))
    app.add_handler(CommandHandler("search", cmd_search))
    app.add_handler(CommandHandler("location", cmd_location))
    app.add_handler(CommandHandler("mine",   cmd_mine))
    app.add_handler(CommandHandler("return", cmd_return))
    app.add_handler(CommandHandler("help",   cmd_help))
    app.add_handler(CallbackQueryHandler(request_callback, pattern=r"^req:"))
    app.add_handler(CallbackQueryHandler(mine_back_callback, pattern=r"^mine_back$"))
    app.add_handler(CallbackQueryHandler(delete_tool_callback, pattern=r"^mine_delete_(yes|no):\d+$"))
    app.add_handler(CallbackQueryHandler(return_callback,  pattern=r"^return:"))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, plain_text_search))

    # Daily reminders at 09:00. Uses python-telegram-bot JobQueue,
    # so it starts inside the bot event loop.
    if app.job_queue:
        app.job_queue.run_daily(send_reminders_job, time=time(hour=9, minute=0))
    else:
        log.warning("JobQueue is not available; reminders are disabled. Install python-telegram-bot[job-queue].")

    log.info("Toolstoy bot starting...")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
