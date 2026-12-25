import asyncio
from datetime import timedelta

import ai
import bot
import db
from conftest import IVAN, MARIA, PYOTR, Chat

DRILL = {"name_ru": "Дрель", "name_en": "Drill", "category": "drill", "confidence": "high",
         "synonyms_ru": ["шуруповёрт"], "synonyms_en": ["power drill"]}


def add(name="Дрель", photo="", owner=IVAN):
    return db.add_tool(owner, name, "", "drill", photo)


def lend(chat, tool_id, days="3", conditions="/skip", owner=IVAN, borrower=MARIA):
    request_id = db.create_request(tool_id, borrower)
    chat.presses(owner, f"approve:{request_id}")
    chat.says(owner, days)
    chat.says(owner, conditions)
    return request_id


# ── Registration and adding tools ──────────────────────────────────────────

def test_new_neighbour_registers_with_rough_location(chat):
    chat.says(40, "/start")
    chat.says(40, "Анна & Ко")
    chat.says(40, location={"latitude": 43.834123, "longitude": 5.783214})
    user = db.get_user(40)
    assert (user["name"], user["location"]) == ("Анна & Ко", "43.83, 5.78")


def test_photo_is_recognised_and_added(chat, monkeypatch):
    monkeypatch.setattr(ai, "recognize_tool", lambda image: DRILL)
    chat.sends_photo(IVAN)
    chat.presses(IVAN, "confirm:yes")
    tool, = db.get_user_tools(IVAN)
    assert (tool["name"], tool["photo_id"]) == ("Дрель", "photo1")
    chat.says(MARIA, "power drill")
    assert "Дрель" in chat.seen_by(MARIA)[-1]


def test_when_claude_fails_the_name_is_typed(chat, monkeypatch):
    def broken(image):
        raise ai.RecognitionError("refusal")
    monkeypatch.setattr(ai, "recognize_tool", broken)
    chat.sends_photo(IVAN)
    chat.says(IVAN, "Лобзик")
    tool, = db.get_user_tools(IVAN)
    assert (tool["name"], tool["photo_id"]) == ("Лобзик", "photo1")


def test_confirming_twice_adds_once(chat, monkeypatch):
    monkeypatch.setattr(ai, "recognize_tool", lambda image: DRILL)
    chat.sends_photo(IVAN)
    chat.presses(IVAN, "confirm:yes")
    chat.sends_photo(IVAN)
    chat.presses(IVAN, "confirm:no")
    chat.presses(IVAN, "confirm:yes")
    assert len(db.get_user_tools(IVAN)) == 1


# ── Search ─────────────────────────────────────────────────────────────────

def test_search_never_shows_exact_coordinates(chat):
    add()
    chat.says(MARIA, "/search дрель")
    result = chat.seen_by(MARIA)[-1]
    assert "43.83, 5.78" in result and "43.834" not in result


def test_names_with_markup_characters_survive(chat):
    add("Bosch GBH_2 <SDS> & *co*")
    chat.says(MARIA, "/search bosch")
    assert "Bosch GBH_2 &lt;SDS&gt; &amp; *co*" in chat.seen_by(MARIA)[-1]


def test_picture_sent_as_file_is_shown(chat):
    chat.expect_rejections = True  # tried as a photo first
    add(photo="doc1")
    chat.says(MARIA, "/search дрель")
    assert chat.tg.calls[-1][0] == "sendDocument"


# ── Lending ────────────────────────────────────────────────────────────────

def test_whole_loan(chat):
    tool_id = add()
    chat.presses(MARIA, f"req:{tool_id}")
    approve = next(b for b in chat.buttons() if b.startswith("approve:"))
    chat.presses(IVAN, approve)
    chat.says(IVAN, "3 дня")
    chat.says(IVAN, "вернуть чистой_сухой")

    tool = db.get_tool(tool_id)
    due = bot.today() + timedelta(days=3)
    assert (tool["status"], tool["borrower_id"], tool["due_date"]) == ("taken", MARIA, due.isoformat())
    assert "@ivan_petrov" in chat.seen_by(MARIA)[-1]
    assert "чистой_сухой" in chat.seen_by(MARIA)[-1]
    # Мария has no @username, so Иван gets a link instead of a bare "@"
    assert f'<a href="tg://user?id={MARIA}">Мария &lt;3</a>' in chat.seen_by(IVAN)[-1]

    chat.says(MARIA, "/return")
    chat.presses(MARIA, f"return:{tool_id}")
    chat.presses(IVAN, f"return_ok:{tool_id}:{MARIA}")
    chat.says(IVAN, "/skip")
    assert db.get_tool(tool_id)["status"] == "free"
    assert (db.get_user(IVAN)["karma"], db.get_user(MARIA)["karma"]) == (1, 1)


def test_tool_on_loan_cannot_be_lent_again(chat):
    tool_id = add()
    second = db.create_request(tool_id, PYOTR)
    lend(chat, tool_id)
    chat.presses(IVAN, f"approve:{second}")
    assert "у другого соседа" in chat.alerts()[-1]
    assert db.get_tool(tool_id)["borrower_id"] == MARIA
    assert not db.approve_request(second, IVAN, "2030-01-01", "")


def test_only_the_owner_answers_a_request_and_only_once(chat):
    tool_id = add()
    request_id = db.create_request(tool_id, MARIA)
    chat.presses(MARIA, f"approve:{request_id}")
    assert chat.alerts() == ["Это не ваш инструмент"]
    chat.presses(IVAN, f"decline:{request_id}")
    chat.presses(IVAN, f"approve:{request_id}")
    assert "уже ответили" in chat.alerts()[-1]
    assert db.get_tool(tool_id)["status"] == "free"


def test_abandoned_approval_can_be_resumed(chat):
    tool_id = add()
    request_id = db.create_request(tool_id, MARIA)
    chat.presses(IVAN, f"approve:{request_id}")
    chat.says(IVAN, "/cancel")
    assert db.get_request(request_id)["status"] == "pending"
    chat.presses(IVAN, f"approve:{request_id}")
    chat.says(IVAN, "2")
    chat.says(IVAN, "/skip")
    assert db.get_tool(tool_id)["borrower_id"] == MARIA


def test_impossible_durations_are_refused(chat):
    tool_id = add()
    chat.presses(IVAN, f"approve:{db.create_request(tool_id, MARIA)}")
    for nonsense in ("-5", "0", "999999999999", "скоро"):
        chat.says(IVAN, nonsense)
        assert "от 1 до 365" in chat.seen_by(IVAN)[-1]
    assert db.get_tool(tool_id)["status"] == "free"


def test_requests_that_make_no_sense_are_refused(chat):
    tool_id = add()
    chat.presses(IVAN, f"req:{tool_id}")
    chat.presses(99, f"req:{tool_id}")
    chat.presses(MARIA, f"req:{tool_id}")
    chat.presses(MARIA, f"req:{tool_id}")
    chat.presses(MARIA, "req:12345")
    assert [a.split()[0] for a in chat.alerts()] == ["Это", "Сначала", "Вы", "Инструмент"]
    assert len([b for b in chat.buttons() if b.startswith("approve:")]) == 1


def test_owner_learns_when_borrower_blocked_the_bot(chat):
    chat.expect_rejections = True
    chat.tg.blocked.add(MARIA)
    tool_id = add()
    lend(chat, tool_id)
    assert db.get_tool(tool_id)["status"] == "taken"
    assert "не смог написать" in chat.seen_by(IVAN)[-1]


# ── Managing own tools ─────────────────────────────────────────────────────

def test_replacing_a_photo_does_not_add_a_tool(chat, monkeypatch):
    monkeypatch.setattr(ai, "recognize_tool", lambda image: DRILL)
    tool_id = add(photo="old")
    chat.presses(IVAN, f"mine_photo:{tool_id}")
    chat.sends_photo(IVAN, "new")
    tool, = db.get_user_tools(IVAN)
    assert tool["photo_id"] == "new"


def test_forgotten_dialog_does_not_swallow_a_later_search(chat, monkeypatch):
    monkeypatch.setattr(bot, "CONVERSATION_TIMEOUT", timedelta(milliseconds=50))
    tool_id = add()
    later = Chat(chat.loop)
    later.run(later.app.job_queue.start())
    later.presses(IVAN, f"mine_edit:{tool_id}")
    later.run(asyncio.sleep(0.2))
    later.says(IVAN, "дрель")
    later.run(later.app.job_queue.stop())
    assert db.get_tool(tool_id)["name"] == "Дрель"
    assert "Найдено 1" in later.seen_by(IVAN)[-2]


def test_deleting_a_tool_with_a_photo_is_confirmed(chat):
    tool_id = add(photo="photo1")
    chat.presses(IVAN, f"mine_view:{tool_id}")
    card = chat.last_message_id()
    chat.presses(IVAN, f"mine_delete:{tool_id}", card)
    chat.presses(IVAN, f"mine_delete_yes:{tool_id}", card)
    assert db.get_tool(tool_id) is None
    assert "Удалено" in chat.seen_by(IVAN)[-1]


def test_strangers_cannot_manage_a_tool_and_are_told_so(chat):
    tool_id = add()
    for action in ("mine_view", "mine_edit", "mine_delete", "mine_delete_yes", "owner_return", "edit_back"):
        chat.presses(MARIA, f"mine_edit:{add('Пила', owner=MARIA)}")  # edit_back only works inside a dialog
        chat.presses(MARIA, f"{action}:{tool_id}")
    assert chat.alerts() == ["Это не ваш инструмент"] * 6
    assert db.get_tool(tool_id)["name"] == "Дрель"


def test_card_escapes_everything_people_type(chat):
    tool_id = add("<b>")
    for action in ("mine_edit", "mine_desc", "mine_storage", "mine_syn"):
        chat.presses(IVAN, f"{action}:{tool_id}")
        chat.says(IVAN, "a < b & c_d")
        chat.presses(IVAN, f"mine_view:{tool_id}")
        chat.presses(IVAN, f"{action}:{tool_id}")
        chat.says(IVAN, "/cancel")
    assert "a &lt; b &amp; c_d" in chat.seen_by(IVAN)[-3]


# ── Reminders ──────────────────────────────────────────────────────────────

def test_reminders(chat):
    tomorrow, late = add("Дрель"), add("Пила")
    lend(chat, tomorrow, days="1")
    lend(chat, late, borrower=PYOTR)
    due = bot.today() - timedelta(days=9)
    db.set_tool_status(late, "taken", PYOTR, due_date=due.isoformat())
    chat.run(bot.send_reminders(chat.app.bot))
    assert "завтра нужно вернуть <b>Дрель</b>" in chat.seen_by(MARIA)[-1]
    assert due.strftime("%d.%m") in chat.seen_by(PYOTR)[-1]
    assert "@pyotr" in chat.seen_by(IVAN)[-1]


def test_failed_transaction_leaves_nothing_behind(chat):
    try:
        with db.get_conn() as conn:
            conn.execute("UPDATE users SET karma = 100")
            raise RuntimeError
    except RuntimeError:
        pass
    assert db.get_user(IVAN)["karma"] == 0
