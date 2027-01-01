"""People, roles and sign-in for the web app. Standard library only.

Until the first account exists the app is open, as before, and only this machine may create that
account. After that every page needs a signed-in person, and only approvers and admins may
approve or reject a plan. Slack and the JSON API keep their own checks.

Passwords are stored as PBKDF2-SHA256 hashes. A session is a signed cookie: the user id, an
expiry and an HMAC made with a key kept in the data folder. Changing a person's password or role,
or removing them, ends their sessions, because the cookie also signs a stamp of the account.

A person may also sign in with single sign-on (see sso.py). Such a person may have no password:
the pw column is then empty, and a password sign-in never matches it. The sso_sub column keeps
the provider's subject id from the first single sign-on, so a later sign-in with the same email
but another subject is refused.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import sqlite3
import threading
import time
from pathlib import Path

ROLES = {"requester": "Requester", "approver": "Approver", "admin": "Admin"}
CAN_DECIDE = ("approver", "admin")
COOKIE = "factory_session"
SESSION_DAYS = 7
ITERATIONS = 310_000
MIN_PASSWORD = 10
MAX_FAILS, LOCK_S = 5, 300

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT NOT NULL UNIQUE COLLATE NOCASE,
    name TEXT NOT NULL,
    role TEXT NOT NULL,
    pw TEXT NOT NULL,
    stamp TEXT NOT NULL,
    created REAL NOT NULL
);
"""


def hash_password(password: str, salt: bytes | None = None, iterations: int = ITERATIONS) -> str:
    salt = salt or os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
    return f"pbkdf2_sha256${iterations}${salt.hex()}${dk.hex()}"


def check_password(password: str, stored: str) -> bool:
    try:
        algo, n, salt, want = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        got = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), int(n)).hex()
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(got, want)


def _key(data: Path) -> bytes:
    """The signing key, made once and kept in the data folder, readable by this user only."""
    path = data / "session.key"
    if not path.exists():
        data.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_hex(32))
    return bytes.fromhex(path.read_text().strip())


class Users:
    def __init__(self, data: Path):
        self._db = sqlite3.connect(str(data / "factory.db"), check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        self._key = _key(data)
        self._fails: dict[str, list[float]] = {}
        with self._lock:
            self._db.executescript(SCHEMA)
            cols = {r["name"] for r in self._db.execute("PRAGMA table_info(users)")}
            if "sso_sub" not in cols:   # databases made before single sign-on
                self._db.execute("ALTER TABLE users ADD COLUMN sso_sub TEXT NOT NULL DEFAULT ''")
                self._db.commit()

    def _do(self, sql: str, args: tuple = ()):
        with self._lock:
            cur = self._db.execute(sql, args)
            self._db.commit()
            return cur

    # ------------------------------------------------------------ accounts

    def any(self) -> bool:
        return self._do("SELECT 1 FROM users LIMIT 1").fetchone() is not None

    def all(self) -> list[dict]:
        return [dict(r) for r in self._do("SELECT id, email, name, role, created, pw != '' AS has_password, "
                                          "sso_sub != '' AS has_sso FROM users ORDER BY id")]

    def get(self, uid: int) -> dict | None:
        row = self._do("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
        return dict(row) if row else None

    def by_email(self, email: str) -> dict | None:
        row = self._do("SELECT * FROM users WHERE email = ?", (email.strip(),)).fetchone()
        return dict(row) if row else None

    def add(self, email: str, name: str, role: str, password: str, sso_only: bool = False) -> int:
        """A new account. With sso_only and no password, the person can sign in only with single sign-on."""
        email, name = email.strip(), name.strip()
        if "@" not in email or len(email) > 200:
            raise ValueError("Enter an email address.")
        if not name or len(name) > 100:
            raise ValueError("Enter a name of up to 100 characters.")
        if role not in ROLES:
            raise ValueError("Pick a role.")
        if password or not sso_only:
            _strong(password)
        try:
            cur = self._do("INSERT INTO users (email, name, role, pw, stamp, created) VALUES (?, ?, ?, ?, ?, ?)",
                           (email, name, role, hash_password(password) if password else "", secrets.token_hex(8),
                            time.time()))
        except sqlite3.IntegrityError:
            raise ValueError("Someone already uses that email address.") from None
        return int(cur.lastrowid)

    def set_role(self, uid: int, role: str) -> None:
        if role not in ROLES:
            raise ValueError("Pick a role.")
        if role != "admin" and self._last_admin(uid):
            raise ValueError("Keep at least one admin.")
        self._do("UPDATE users SET role = ?, stamp = ? WHERE id = ?", (role, secrets.token_hex(8), uid))

    def set_password(self, uid: int, password: str) -> None:
        _strong(password)
        self._do("UPDATE users SET pw = ?, stamp = ? WHERE id = ?", (hash_password(password), secrets.token_hex(8), uid))

    def remove(self, uid: int) -> None:
        if self._last_admin(uid):
            raise ValueError("Keep at least one admin.")
        self._do("DELETE FROM users WHERE id = ?", (uid,))

    def link_sso(self, uid: int, sub: str) -> None:
        """Remember the provider's subject id after the first single sign-on."""
        self._do("UPDATE users SET sso_sub = ? WHERE id = ? AND sso_sub = ''", (sub, uid))

    def _last_admin(self, uid: int) -> bool:
        u = self.get(uid)
        admins = self._do("SELECT COUNT(*) FROM users WHERE role = 'admin'").fetchone()[0]
        return bool(u and u["role"] == "admin" and admins <= 1)

    # ------------------------------------------------------------ sign-in

    def locked(self, email: str) -> bool:
        now = time.time()
        recent = [t for t in self._fails.get(email.lower(), []) if now - t < LOCK_S]
        self._fails[email.lower()] = recent
        return len(recent) >= MAX_FAILS

    def sign_in(self, email: str, password: str) -> dict | None:
        """The account, or None. Too many failures for one email lock it for five minutes."""
        if self.locked(email):
            return None
        row = self._do("SELECT * FROM users WHERE email = ?", (email.strip(),)).fetchone()
        if row and row["pw"] and check_password(password, row["pw"]):
            self._fails.pop(email.lower(), None)
            return dict(row)
        if not row or not row["pw"]:   # spend the same time, so a missing account is not told apart by timing
            check_password(password, hash_password("x", iterations=ITERATIONS))
        self._fails.setdefault(email.lower(), []).append(time.time())
        return None

    def cookie(self, user: dict, now: float | None = None) -> str:
        expires = int((time.time() if now is None else now) + SESSION_DAYS * 86400)
        msg = f"{user['id']}.{expires}.{user['stamp']}"
        return f"{msg}.{hmac.new(self._key, msg.encode(), hashlib.sha256).hexdigest()}"

    def from_cookie(self, value: str, now: float | None = None) -> dict | None:
        try:
            uid, expires, stamp, sig = value.split(".")
        except ValueError:
            return None
        msg = f"{uid}.{expires}.{stamp}"
        if not hmac.compare_digest(sig, hmac.new(self._key, msg.encode(), hashlib.sha256).hexdigest()):
            return None
        if not expires.isdigit() or int(expires) < (time.time() if now is None else now):
            return None
        user = self.get(int(uid)) if uid.isdigit() else None
        return user if user and hmac.compare_digest(user["stamp"], stamp) else None


def _strong(password: str) -> None:
    if len(password) < MIN_PASSWORD:
        raise ValueError(f"Use a password of at least {MIN_PASSWORD} characters.")
    if len(password) > 200:
        raise ValueError("Use a password of up to 200 characters.")
