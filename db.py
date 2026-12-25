"""Toolstoy DB — one SQLite file, path in DB_PATH."""

import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import date, timedelta


@contextmanager
def get_conn():
    """One transaction: commit on success, roll back on error, always close."""
    conn = sqlite3.connect(os.getenv("DB_PATH") or "toolstoy.db")
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")  # safe for concurrent reads
        with conn:
            yield conn
    finally:
        conn.close()


def _ensure_column(conn, table: str, column: str, definition: str):
    cols = [r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()]
    if column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def init_db():
    with get_conn() as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS users (
                tg_id       INTEGER PRIMARY KEY,
                username    TEXT,
                name        TEXT NOT NULL,
                lang        TEXT DEFAULT 'ru',
                location    TEXT DEFAULT '',
                karma       INTEGER DEFAULT 0,
                created_at  TEXT DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS tools (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                owner_id    INTEGER NOT NULL REFERENCES users(tg_id),
                name        TEXT NOT NULL,
                name_raw    TEXT,
                category    TEXT,
                synonyms    TEXT DEFAULT '',   -- JSON array, e.g. '["УШМ","болгарка"]'
                photo_id    TEXT,
                is_public   INTEGER DEFAULT 1,
                description TEXT DEFAULT '',
                storage_location TEXT DEFAULT '',
                status      TEXT DEFAULT 'free',
                borrower_id INTEGER,
                due_date    TEXT,
                notes       TEXT,
                created_at  TEXT DEFAULT (datetime('now')),
                updated_at  TEXT DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS requests (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                tool_id         INTEGER NOT NULL REFERENCES tools(id),
                requester_id    INTEGER NOT NULL REFERENCES users(tg_id),
                status          TEXT DEFAULT 'pending',  -- pending | approved | declined
                created_at      TEXT DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS karma_events (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                tg_id       INTEGER NOT NULL REFERENCES users(tg_id),
                delta       INTEGER NOT NULL,
                reason      TEXT NOT NULL,
                tool_id     INTEGER REFERENCES tools(id),
                partner_id  INTEGER REFERENCES users(tg_id),
                note        TEXT DEFAULT '',
                created_at  TEXT DEFAULT (datetime('now'))
            );

            CREATE INDEX IF NOT EXISTS idx_tools_owner   ON tools(owner_id);
            CREATE INDEX IF NOT EXISTS idx_tools_name    ON tools(name);
            CREATE INDEX IF NOT EXISTS idx_tools_status  ON tools(status);
            CREATE INDEX IF NOT EXISTS idx_karma_events_user ON karma_events(tg_id);
        """)
        # Migrations for existing local SQLite DBs. CREATE TABLE IF NOT EXISTS
        # does not add columns to older databases.
        _ensure_column(conn, "users", "location", "TEXT DEFAULT ''")
        _ensure_column(conn, "tools", "synonyms", "TEXT DEFAULT ''")
        _ensure_column(conn, "tools", "is_public", "INTEGER DEFAULT 1")
        _ensure_column(conn, "tools", "description", "TEXT DEFAULT ''")
        _ensure_column(conn, "tools", "storage_location", "TEXT DEFAULT ''")


# ── Users ──────────────────────────────────────────────────────────────────

def upsert_user(tg_id: int, username: str, name: str, lang: str = "ru", location: str = ""):
    with get_conn() as conn:
        conn.execute("""
            INSERT INTO users (tg_id, username, name, lang, location)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(tg_id) DO UPDATE SET
                username = excluded.username,
                lang     = excluded.lang,
                location = COALESCE(NULLIF(excluded.location, ''), users.location)
        """, (tg_id, username, name, lang, location))


def get_user(tg_id: int) -> dict | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM users WHERE tg_id = ?", (tg_id,)).fetchone()
        return dict(row) if row else None


def set_user_name(tg_id: int, name: str):
    with get_conn() as conn:
        conn.execute("UPDATE users SET name = ? WHERE tg_id = ?", (name, tg_id))


def set_username(tg_id: int, username: str):
    """People change their @username; keep the one we show to neighbours current."""
    with get_conn() as conn:
        conn.execute("UPDATE users SET username = ? WHERE tg_id = ?", (username, tg_id))


def set_user_location(tg_id: int, location: str):
    with get_conn() as conn:
        conn.execute("UPDATE users SET location = ? WHERE tg_id = ?", (location.strip(), tg_id))


# ── Tools ──────────────────────────────────────────────────────────────────

def add_tool(owner_id: int, name: str, name_raw: str, category: str,
             photo_id: str, synonyms: list[str] | None = None) -> int:
    syn_json = json.dumps(synonyms or [], ensure_ascii=False)
    with get_conn() as conn:
        cur = conn.execute("""
            INSERT INTO tools (owner_id, name, name_raw, category, photo_id, synonyms)
            VALUES (?, ?, ?, ?, ?, ?)
        """, (owner_id, name, name_raw, category, photo_id, syn_json))
        return cur.lastrowid


def search_tools(query: str, limit: int = 10, viewer_id: int | None = None) -> list[dict]:
    """
    Case-insensitive search by name, English name, category, and synonyms.

    SQLite LIKE/LOWER are not reliably case-insensitive for Cyrillic,
    so for the small MVP database we fetch rows and use Python casefold().
    """
    q = (query or "").strip().casefold()
    if not q:
        return []

    with get_conn() as conn:
        params = () if viewer_id is None else (viewer_id,)
        visibility_clause = "t.is_public = 1" if viewer_id is None else "(t.is_public = 1 OR t.owner_id = ?)"
        rows = conn.execute("""
            SELECT t.*, u.name as owner_name, u.username as owner_username, u.location
            FROM tools t
            JOIN users u ON t.owner_id = u.tg_id
            WHERE """ + visibility_clause + """
            ORDER BY t.created_at DESC
        """, params).fetchall()

    matches = []
    for row in rows:
        item = dict(row)
        try:
            synonyms = json.loads(item.get("synonyms") or "[]")
        except json.JSONDecodeError:
            synonyms = []

        haystack_parts = [
            item.get("name", ""),
            item.get("name_raw", ""),
            item.get("category", ""),
            item.get("description", ""),
            " ".join(str(x) for x in synonyms),
        ]
        haystack = " ".join(haystack_parts).casefold()
        name_cf = (item.get("name") or "").casefold()

        if q in haystack:
            item["_rank"] = 0 if q in name_cf else 1
            matches.append(item)

    matches.sort(key=lambda x: (x["_rank"], x.get("created_at", "")), reverse=False)
    for item in matches:
        item.pop("_rank", None)
    return matches[:limit]


def get_user_tools(owner_id: int) -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute("""
            SELECT t.*, u2.name as borrower_name
            FROM tools t
            LEFT JOIN users u2 ON t.borrower_id = u2.tg_id
            WHERE t.owner_id = ?
            ORDER BY t.created_at DESC
        """, (owner_id,)).fetchall()
        return [dict(r) for r in rows]


def get_borrowed_tools(borrower_id: int) -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute("""
            SELECT t.*, u.name as owner_name
            FROM tools t JOIN users u ON t.owner_id = u.tg_id
            WHERE t.borrower_id = ? AND t.status = 'taken'
            ORDER BY t.due_date
        """, (borrower_id,)).fetchall()
        return [dict(r) for r in rows]


def get_tool(tool_id: int) -> dict | None:
    with get_conn() as conn:
        row = conn.execute("""
            SELECT t.*, u.name as owner_name, u.username as owner_username,
                   b.name as borrower_name, b.username as borrower_username
            FROM tools t
            JOIN users u ON t.owner_id = u.tg_id
            LEFT JOIN users b ON t.borrower_id = b.tg_id
            WHERE t.id = ?
        """, (tool_id,)).fetchone()
        return dict(row) if row else None


def update_tool_name(tool_id: int, owner_id: int, name: str) -> bool:
    with get_conn() as conn:
        cur = conn.execute("""
            UPDATE tools SET name = ?, updated_at = datetime('now')
            WHERE id = ? AND owner_id = ?
        """, (name.strip(), tool_id, owner_id))
        return cur.rowcount > 0


def update_tool_photo(tool_id: int, owner_id: int, photo_id: str) -> bool:
    with get_conn() as conn:
        cur = conn.execute("""
            UPDATE tools SET photo_id = ?, updated_at = datetime('now')
            WHERE id = ? AND owner_id = ?
        """, (photo_id, tool_id, owner_id))
        return cur.rowcount > 0


def update_tool_synonyms(tool_id: int, owner_id: int, synonyms: list[str]) -> bool:
    syn_json = json.dumps(synonyms, ensure_ascii=False)
    with get_conn() as conn:
        cur = conn.execute("""
            UPDATE tools SET synonyms = ?, updated_at = datetime('now')
            WHERE id = ? AND owner_id = ?
        """, (syn_json, tool_id, owner_id))
        return cur.rowcount > 0


def update_tool_description(tool_id: int, owner_id: int, description: str) -> bool:
    with get_conn() as conn:
        cur = conn.execute("""
            UPDATE tools SET description = ?, updated_at = datetime('now')
            WHERE id = ? AND owner_id = ?
        """, (description.strip(), tool_id, owner_id))
        return cur.rowcount > 0


def set_tool_public(tool_id: int, owner_id: int, is_public: bool) -> bool:
    with get_conn() as conn:
        cur = conn.execute("""
            UPDATE tools SET is_public = ?, updated_at = datetime('now')
            WHERE id = ? AND owner_id = ?
        """, (1 if is_public else 0, tool_id, owner_id))
        return cur.rowcount > 0


def update_tool_storage_location(tool_id: int, owner_id: int, storage_location: str) -> bool:
    with get_conn() as conn:
        cur = conn.execute("""
            UPDATE tools SET storage_location = ?, updated_at = datetime('now')
            WHERE id = ? AND owner_id = ?
        """, (storage_location.strip(), tool_id, owner_id))
        return cur.rowcount > 0


def delete_tool(tool_id: int, owner_id: int) -> bool:
    with get_conn() as conn:
        cur = conn.execute("""
            DELETE FROM tools
            WHERE id = ? AND owner_id = ? AND status = 'free'
        """, (tool_id, owner_id))
        return cur.rowcount > 0


# ── Requests ───────────────────────────────────────────────────────────────

def create_request(tool_id: int, requester_id: int) -> int:
    with get_conn() as conn:
        cur = conn.execute("""
            INSERT INTO requests (tool_id, requester_id) VALUES (?, ?)
        """, (tool_id, requester_id))
        return cur.lastrowid


def has_pending_request(tool_id: int, requester_id: int) -> bool:
    """Asked within the last day and not answered yet. After a day people may ask again."""
    with get_conn() as conn:
        return conn.execute("""
            SELECT 1 FROM requests
            WHERE tool_id = ? AND requester_id = ? AND status = 'pending'
              AND created_at > datetime('now', '-1 day')
        """, (tool_id, requester_id)).fetchone() is not None


def approve_request(request_id: int, owner_id: int, due_date: str, notes: str) -> bool:
    """
    Lend the tool to the requester. All or nothing: False if the request was already
    answered, or the tool is gone, lent to someone else, or not this owner's.
    """
    with get_conn() as conn:
        lent = conn.execute("""
            UPDATE tools SET status = 'taken', due_date = ?, notes = ?, updated_at = datetime('now'),
                             borrower_id = (SELECT requester_id FROM requests WHERE id = ?)
            WHERE id = (SELECT tool_id FROM requests WHERE id = ? AND status = 'pending')
              AND owner_id = ? AND status = 'free'
        """, (due_date, notes, request_id, request_id, owner_id)).rowcount > 0
        if lent:
            conn.execute("UPDATE requests SET status = 'approved' WHERE id = ?", (request_id,))
        return lent


def get_request(request_id: int) -> dict | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM requests WHERE id = ?", (request_id,)).fetchone()
        return dict(row) if row else None


def update_request_status(request_id: int, status: str):
    with get_conn() as conn:
        conn.execute("UPDATE requests SET status = ? WHERE id = ?", (status, request_id))


def set_tool_status(tool_id: int, status: str, borrower_id: int | None = None,
                    due_date: str | None = None, notes: str | None = None):
    with get_conn() as conn:
        conn.execute("""
            UPDATE tools SET status = ?, borrower_id = ?, due_date = ?, notes = ?,
                             updated_at = datetime('now')
            WHERE id = ?
        """, (status, borrower_id, due_date, notes, tool_id))


def get_overdue_tools(today: date) -> list[dict]:
    """All tools past due_date that are still 'taken'."""
    with get_conn() as conn:
        rows = conn.execute("""
            SELECT t.*, u.name as owner_name, u.tg_id as owner_tg_id, u.username as owner_username,
                   b.name as borrower_name, b.tg_id as borrower_tg_id, b.username as borrower_username
            FROM tools t
            JOIN users u ON t.owner_id = u.tg_id
            JOIN users b ON t.borrower_id = b.tg_id
            WHERE t.status = 'taken'
              AND t.due_date IS NOT NULL
              AND t.due_date < ?
        """, (today.isoformat(),)).fetchall()
        return [dict(r) for r in rows]


def get_due_tomorrow_tools(today: date) -> list[dict]:
    """Tools due tomorrow — for advance reminder."""
    with get_conn() as conn:
        rows = conn.execute("""
            SELECT t.*, u.name as owner_name,
                   b.name as borrower_name, b.tg_id as borrower_tg_id
            FROM tools t
            JOIN users u ON t.owner_id = u.tg_id
            JOIN users b ON t.borrower_id = b.tg_id
            WHERE t.status = 'taken'
              AND t.due_date = ?
        """, ((today + timedelta(days=1)).isoformat(),)).fetchall()
        return [dict(r) for r in rows]


def update_karma(tg_id: int, delta: int, reason: str = "manual",
                 tool_id: int | None = None, partner_id: int | None = None,
                 note: str = ""):
    with get_conn() as conn:
        conn.execute("UPDATE users SET karma = karma + ? WHERE tg_id = ?", (delta, tg_id))
        conn.execute("""
            INSERT INTO karma_events (tg_id, delta, reason, tool_id, partner_id, note)
            VALUES (?, ?, ?, ?, ?, ?)
        """, (tg_id, delta, reason, tool_id, partner_id, note.strip()))


def karma_level(karma: int) -> str:
    if karma >= 20:
        return "🔑 Странник"
    elif karma >= 5:
        return "🔨 Мастеровой"
    return "🌱 Пахарь"
