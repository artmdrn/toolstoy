"""Drives the real handlers against a fake Telegram: no network, no tokens."""

import asyncio
import json
import sys
from html.parser import HTMLParser
from pathlib import Path

import pytest
from telegram import Update
from telegram.request import BaseRequest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import bot  # noqa: E402
import db  # noqa: E402


class _Markup(HTMLParser):
    """Telegram refuses a message whose HTML it cannot parse. So does this."""

    def __init__(self, text):
        super().__init__(convert_charrefs=False)
        self.stack, self.ok = [], True
        self.feed(text)
        self.close()
        self.ok = self.ok and not self.stack and not self.rawdata

    def handle_starttag(self, tag, attrs):
        self.ok = self.ok and tag in {"b", "i", "code", "a"}
        self.stack.append(tag)

    def handle_endtag(self, tag):
        self.ok = self.ok and bool(self.stack) and self.stack.pop() == tag


class FakeTelegram(BaseRequest):
    read_timeout = 5

    def __init__(self):
        self.calls = []       # (method, params) Telegram accepted
        self.rejected = []    # (method, params, reason)
        self.kinds = {}       # message id -> method that sent it
        self.blocked = set()  # users who blocked the bot
        self.next_id = 1000

    async def initialize(self): pass

    async def shutdown(self): pass

    async def do_request(self, url, method, request_data=None, **_):
        name = url.rsplit("/", 1)[1]
        params = request_data.json_parameters if request_data else {}
        if name == "getMe":
            return self._ok({"id": 1, "is_bot": True, "first_name": "b", "username": "b"})
        if name == "getFile":
            return self._ok({"file_id": params["file_id"], "file_unique_id": "u", "file_path": "x"})
        if name == "x":
            return 200, b"image"

        reason = self._problem(name, params)
        if reason:
            self.rejected.append((name, params, reason))
            code = 403 if "blocked" in reason else 400
            return code, json.dumps({"ok": False, "error_code": code, "description": reason}).encode()
        self.calls.append((name, params))
        if name.startswith("answer"):
            return self._ok(True)
        if name.startswith("send"):
            self.next_id += 1
            self.kinds[self.next_id] = name
        return self._ok({"message_id": self.next_id, "date": 1, "text": "x",
                         "chat": {"id": int(params["chat_id"]), "type": "private"}})

    def _problem(self, name, params):
        text = params.get("text") or params.get("caption") or ""
        if int(params.get("chat_id", 0)) in self.blocked:
            return "Forbidden: bot was blocked by the user"
        if params.get("parse_mode") == "HTML" and not _Markup(text).ok:
            return "Bad Request: can't parse entities"
        if name == "sendPhoto" and params["photo"].startswith("doc"):
            return "Bad Request: can't use file of type Document as Photo"
        if name == "editMessageText" and self.kinds.get(int(params["message_id"])) == "sendPhoto":
            return "Bad Request: there is no text in the message to edit"
        return None

    @staticmethod
    def _ok(result):
        return 200, json.dumps({"ok": True, "result": result}).encode()


class Chat:
    """What people do in Telegram, and what they see."""

    def __init__(self, loop):
        self.loop = loop
        self.tg = FakeTelegram()
        self.app = bot.build_app("1:TEST", request=self.tg, get_updates_request=self.tg)
        self.usernames = {}
        self.update_id = 0
        self.run(self.app.initialize())

    def run(self, coroutine):
        return self.loop.run_until_complete(coroutine)

    def _user(self, uid):
        user = {"id": uid, "is_bot": False, "first_name": f"U{uid}"}
        return user | ({"username": self.usernames[uid]} if uid in self.usernames else {})

    def _process(self, **update):
        self.update_id += 1
        self.run(self.app.process_update(Update.de_json({"update_id": self.update_id, **update}, self.app.bot)))

    def says(self, uid, text=None, **content):
        message = {"message_id": self.update_id + 1, "date": 1, "from": self._user(uid),
                   "chat": {"id": uid, "type": "private"}, **content}
        if text is not None:
            message["text"] = text
            if text.startswith("/"):
                message["entities"] = [{"type": "bot_command", "offset": 0, "length": len(text.split()[0])}]
        self._process(message=message)

    def sends_photo(self, uid, file_id="photo1"):
        self.says(uid, photo=[{"file_id": file_id, "file_unique_id": "u", "width": 9, "height": 9}])

    def presses(self, uid, data, message_id=5):
        self._process(callback_query={
            "id": "1", "from": self._user(uid), "chat_instance": "1", "data": data,
            "message": {"message_id": message_id, "date": 1, "text": "q", "chat": {"id": uid, "type": "private"}},
        })

    def seen_by(self, uid):
        """Text of every message sent to or edited for this person so far."""
        return [p.get("text") or p.get("caption") or "" for name, p in self.tg.calls
                if name.startswith(("send", "editMessageText")) and int(p["chat_id"]) == uid]

    def alerts(self):
        return [p["text"] for name, p in self.tg.calls if name == "answerCallbackQuery" and p.get("show_alert")]

    def buttons(self):
        """callback_data of every button sent so far."""
        found = []
        for _, params in self.tg.calls:
            markup = params.get("reply_markup") or {}
            if isinstance(markup, str):
                markup = json.loads(markup)
            found += [b["callback_data"] for row in markup.get("inline_keyboard", []) for b in row]
        return found

    def last_message_id(self):
        return self.tg.next_id


IVAN, MARIA, PYOTR = 10, 20, 30


@pytest.fixture
def chat(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "test.db"))
    loop = asyncio.new_event_loop()
    chat = Chat(loop)
    chat.usernames[IVAN] = "ivan_petrov"
    db.upsert_user(IVAN, "ivan_petrov", "Иван", location="43.83412, 5.78321")
    db.upsert_user(MARIA, "", "Мария <3", location="Manosque")
    db.upsert_user(PYOTR, "pyotr", "Пётр", location="Volx")
    yield chat
    assert chat.tg.rejected == [] or getattr(chat, "expect_rejections", False), chat.tg.rejected
    chat.run(chat.app.shutdown())
    loop.close()
