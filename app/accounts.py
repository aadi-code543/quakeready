"""
accounts.py - user accounts and saved rooms.

What it does:
    * sign up / sign in / sign out with an email and password
    * keeps people signed in with a random "session token" stored in a cookie
    * lets a signed-in person save a scanned room and open it again later

Where the data lives:
    * On your laptop: a small SQLite file, data/quakeready.db (made on its own).
    * On the website: set the DATABASE_URL environment variable to a Postgres
      database (for example a free Neon database). Render's free plan wipes
      the server's disk every time it restarts or goes to sleep, so a SQLite
      file there would forget every account after 15 idle minutes.

Both databases understand the same simple SQL, so the only difference is how
we connect and that Postgres writes "%s" where SQLite writes "?".

Passwords are never stored. We store a scrypt hash: a slow, salted one-way
scramble. When someone signs in we scramble what they typed the same way and
compare. Even someone who stole the database couldn't read the passwords.
"""

import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
SESSION_DAYS = 30
MAX_SAVED_ROOMS = 25            # per person, keeps the free database small
MAX_ROOM_BYTES = 3 * 1024 * 1024  # one saved room (photo included) at most 3 MB

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS users (
        id TEXT PRIMARY KEY,
        email TEXT UNIQUE NOT NULL,
        name TEXT NOT NULL,
        password_hash TEXT NOT NULL,
        created BIGINT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS sessions (
        token_hash TEXT PRIMARY KEY,
        user_id TEXT NOT NULL,
        expires BIGINT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS rooms (
        id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL,
        name TEXT NOT NULL,
        score INTEGER,
        secured INTEGER NOT NULL DEFAULT 0,
        created BIGINT NOT NULL,
        updated BIGINT NOT NULL,
        thumbnail TEXT,
        data TEXT NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS rooms_by_user ON rooms (user_id, updated)",
]


class AccountError(Exception):
    """A problem we can explain to the person (wrong password, etc.)."""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


# ------------------------------------------------------------------ database

class Database:
    """A tiny wrapper so the rest of the file doesn't care which database it is."""

    def __init__(self, url: str | None = None):
        self.url = url if url is not None else os.environ.get("DATABASE_URL", "")
        self.is_postgres = self.url.startswith(("postgres://", "postgresql://"))
        self.lock = threading.Lock()
        if self.is_postgres:
            import psycopg  # only needed on the website
            self._psycopg = psycopg
            self.conn = None
        else:
            if os.environ.get("RENDER"):
                print("WARNING: DATABASE_URL isn't set, so accounts are kept in a "
                      "SQLite file that Render erases on every restart. See render.yaml.")
            path = self.url.removeprefix("sqlite:///") if self.url else str(DATA_DIR / "quakeready.db")
            if path != ":memory:":
                Path(path).parent.mkdir(parents=True, exist_ok=True)
            self.conn = sqlite3.connect(path, check_same_thread=False)
        for statement in SCHEMA:
            self.run(statement)

    def _connection(self):
        # Free Postgres hosts close idle connections, so reconnect when needed.
        if self.is_postgres and (self.conn is None or self.conn.closed):
            self.conn = self._psycopg.connect(self.url, autocommit=True)
        return self.conn

    def run(self, sql: str, params: tuple = (), fetch: str | None = None):
        """Run one SQL statement. fetch="one" or "all" returns rows."""
        if self.is_postgres:
            sql = sql.replace("?", "%s")
        with self.lock:
            for attempt in range(2):
                try:
                    conn = self._connection()
                    cur = conn.cursor()
                    cur.execute(sql, params)
                    rows = cur.fetchone() if fetch == "one" else cur.fetchall() if fetch == "all" else None
                    if not self.is_postgres:
                        conn.commit()
                    return rows
                except Exception as err:  # a dropped Postgres connection: retry once
                    if self.is_postgres and attempt == 0 and isinstance(err, self._psycopg.OperationalError):
                        self.conn = None
                        continue
                    raise


_db: Database | None = None


def db() -> Database:
    global _db
    if _db is None:
        _db = Database()
    return _db


def use_database(database: Database):
    """Tests call this to swap in a throwaway in-memory database."""
    global _db
    _db = database


# ------------------------------------------------------------------ passwords

def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"scrypt${salt.hex()}${digest.hex()}"


def check_password(password: str, stored: str) -> bool:
    try:
        _, salt_hex, digest_hex = stored.split("$")
    except ValueError:
        return False
    digest = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt_hex), n=2**14, r=8, p=1)
    return hmac.compare_digest(digest.hex(), digest_hex)


# A fake hash so signing in with an unknown email takes as long as a real one
# (otherwise the timing would reveal which emails have accounts).
_DUMMY_HASH = hash_password(secrets.token_hex(8))


# ------------------------------------------------------------------ slowing down guessers

_failed: dict[str, list[float]] = {}
_failed_lock = threading.Lock()
MAX_FAILS = 8          # wrong passwords allowed...
FAIL_WINDOW_S = 600    # ...per 10 minutes, per email and per IP address


def _too_many_failures(*keys: str) -> bool:
    now = time.time()
    with _failed_lock:
        for key in keys:
            recent = [t for t in _failed.get(key, []) if now - t < FAIL_WINDOW_S]
            _failed[key] = recent
            if len(recent) >= MAX_FAILS:
                return True
    return False


def _record_failure(*keys: str):
    with _failed_lock:
        for key in keys:
            _failed.setdefault(key, []).append(time.time())


# ------------------------------------------------------------------ accounts

def _public_user(row) -> dict:
    user_id, email, name, created = row
    return {"id": user_id, "email": email, "name": name, "created": created}


def _clean_email(email: str) -> str:
    email = (email or "").strip().lower()
    if not EMAIL_RE.match(email) or len(email) > 200:
        raise AccountError("Please enter a valid email address.")
    return email


def _check_new_password(password: str):
    if len(password or "") < 8:
        raise AccountError("Use a password with at least 8 characters.")
    if len(password) > 200:
        raise AccountError("That password is too long.")


def sign_up(name: str, email: str, password: str) -> dict:
    name = (name or "").strip()[:60]
    if not name:
        raise AccountError("Please enter your name.")
    email = _clean_email(email)
    _check_new_password(password)
    if db().run("SELECT id FROM users WHERE email = ?", (email,), fetch="one"):
        raise AccountError("There's already an account with that email. Try signing in.", 409)
    user_id = secrets.token_urlsafe(12)
    created = int(time.time())
    db().run("INSERT INTO users (id, email, name, password_hash, created) VALUES (?, ?, ?, ?, ?)",
             (user_id, email, name, hash_password(password), created))
    return {"id": user_id, "email": email, "name": name, "created": created}


def sign_in(email: str, password: str, ip: str = "") -> dict:
    email = (email or "").strip().lower()
    if _too_many_failures("email:" + email, "ip:" + ip):
        raise AccountError("Too many wrong passwords. Wait 10 minutes and try again.", 429)
    row = db().run("SELECT id, email, name, created, password_hash FROM users WHERE email = ?",
                   (email,), fetch="one")
    ok = check_password(password or "", row[4] if row else _DUMMY_HASH)
    if not row or not ok:
        _record_failure("email:" + email, "ip:" + ip)
        raise AccountError("That email and password don't match.", 401)
    return _public_user(row[:4])


def change_password(user_id: str, current: str, new: str):
    row = db().run("SELECT password_hash FROM users WHERE id = ?", (user_id,), fetch="one")
    if not row or not check_password(current or "", row[0]):
        raise AccountError("Your current password isn't right.", 401)
    _check_new_password(new)
    db().run("UPDATE users SET password_hash = ? WHERE id = ?", (hash_password(new), user_id))


def rename(user_id: str, name: str) -> dict:
    name = (name or "").strip()[:60]
    if not name:
        raise AccountError("Please enter your name.")
    db().run("UPDATE users SET name = ? WHERE id = ?", (name, user_id))
    return get_user(user_id)


def delete_account(user_id: str, password: str):
    row = db().run("SELECT password_hash FROM users WHERE id = ?", (user_id,), fetch="one")
    if not row or not check_password(password or "", row[0]):
        raise AccountError("That password isn't right.", 401)
    for table, column in (("rooms", "user_id"), ("sessions", "user_id"), ("users", "id")):
        db().run(f"DELETE FROM {table} WHERE {column} = ?", (user_id,))


def get_user(user_id: str) -> dict | None:
    row = db().run("SELECT id, email, name, created FROM users WHERE id = ?", (user_id,), fetch="one")
    return _public_user(row) if row else None


# ------------------------------------------------------------------ sessions
# The cookie holds a random token. The database only keeps a SHA-256 hash of
# it, so a leaked database can't be used to sign in as anyone.

def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def start_session(user_id: str) -> str:
    token = secrets.token_urlsafe(32)
    expires = int(time.time()) + SESSION_DAYS * 86400
    db().run("INSERT INTO sessions (token_hash, user_id, expires) VALUES (?, ?, ?)",
             (_token_hash(token), user_id, expires))
    db().run("DELETE FROM sessions WHERE expires < ?", (int(time.time()),))
    return token


def user_for_token(token: str | None) -> dict | None:
    if not token:
        return None
    row = db().run("SELECT user_id, expires FROM sessions WHERE token_hash = ?",
                   (_token_hash(token),), fetch="one")
    if not row or row[1] < time.time():
        return None
    return get_user(row[0])


def end_session(token: str | None):
    if token:
        db().run("DELETE FROM sessions WHERE token_hash = ?", (_token_hash(token),))


# ------------------------------------------------------------------ saved rooms

ROOM_COLUMNS = "id, name, score, secured, created, updated, thumbnail"


def _room_summary(row) -> dict:
    room_id, name, score, secured, created, updated, thumbnail = row
    return {"id": room_id, "name": name, "score": score, "secured": secured,
            "created": created, "updated": updated, "thumbnail": thumbnail}


def _count_secured(data: dict) -> int:
    """How many pieces the person has marked "I strapped it"."""
    items = (data.get("result") or {}).get("items") or []
    return sum(1 for it in items if isinstance(it, dict) and it.get("secured"))


def list_rooms(user_id: str) -> list[dict]:
    rows = db().run(f"SELECT {ROOM_COLUMNS} FROM rooms "
                    "WHERE user_id = ? ORDER BY updated DESC", (user_id,), fetch="all")
    return [_room_summary(r) for r in rows]


def save_room(user_id: str, name: str, data: dict, thumbnail: str = "",
              score: int | None = None, room_id: str | None = None) -> dict:
    """Save a new room, or update one the person already owns (room_id)."""
    name = (name or "").strip()[:80] or "My room"
    if thumbnail and (not thumbnail.startswith("data:image/") or len(thumbnail) > 200_000):
        thumbnail = ""
    blob = json.dumps(data)
    if len(blob) > MAX_ROOM_BYTES:
        raise AccountError("This room is too big to save.", 413)
    now = int(time.time())
    secured = _count_secured(data)
    if room_id:
        owner = db().run("SELECT user_id FROM rooms WHERE id = ?", (room_id,), fetch="one")
        if not owner or owner[0] != user_id:
            raise AccountError("Room not found.", 404)
        db().run("UPDATE rooms SET name = ?, score = ?, secured = ?, updated = ?, thumbnail = ?, "
                 "data = ? WHERE id = ?", (name, score, secured, now, thumbnail, blob, room_id))
    else:
        count = db().run("SELECT COUNT(*) FROM rooms WHERE user_id = ?", (user_id,), fetch="one")[0]
        if count >= MAX_SAVED_ROOMS:
            raise AccountError(f"You can save up to {MAX_SAVED_ROOMS} rooms. Delete one to make space.", 409)
        room_id = secrets.token_urlsafe(9)
        db().run("INSERT INTO rooms (id, user_id, name, score, secured, created, updated, thumbnail, data) "
                 "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                 (room_id, user_id, name, score, secured, now, now, thumbnail, blob))
    return get_room(user_id, room_id, include_data=False)


def get_room(user_id: str, room_id: str, include_data: bool = True) -> dict:
    row = db().run(f"SELECT {ROOM_COLUMNS}, data FROM rooms "
                   "WHERE id = ? AND user_id = ?", (room_id, user_id), fetch="one")
    if not row:
        raise AccountError("Room not found.", 404)
    room = _room_summary(row[:7])
    if include_data:
        room["data"] = json.loads(row[7])
    return room


def rename_room(user_id: str, room_id: str, name: str) -> dict:
    get_room(user_id, room_id, include_data=False)   # 404s if it isn't theirs
    name = (name or "").strip()[:80] or "My room"
    db().run("UPDATE rooms SET name = ? WHERE id = ?", (name, room_id))
    return get_room(user_id, room_id, include_data=False)


def delete_room(user_id: str, room_id: str):
    get_room(user_id, room_id, include_data=False)
    db().run("DELETE FROM rooms WHERE id = ? AND user_id = ?", (room_id, user_id))
