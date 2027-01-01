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

Accounts live in the app's database (see db.py): the users table in factory.db, or in Postgres.
An email address is matched without regard to case, on both.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import time
from pathlib import Path

from .db import Database, SQLite, render

ROLES = {"requester": "Requester", "approver": "Approver", "admin": "Admin"}
CAN_DECIDE = ("approver", "admin")
COOKIE = "factory_session"
SESSION_DAYS = 7
ITERATIONS = 310_000
MIN_PASSWORD = 10
MAX_FAILS, LOCK_S = 5, 300

TABLE = """
CREATE TABLE IF NOT EXISTS users (
    id {id},
    email TEXT NOT NULL UNIQUE{nocase},
    name TEXT NOT NULL,
    role TEXT NOT NULL,
    pw TEXT NOT NULL,
    stamp TEXT NOT NULL,
    created {real} NOT NULL
);
"""
SCHEMA = render(TABLE, "sqlite")   # the SQLite form, as older versions wrote it
TABLES = ("users",)


def setup(db: Database) -> None:
    """Make the users table, and add the columns that older versions of the app did not have."""
    db.script(render(TABLE, db.kind))
    if db.kind == "postgres":   # Postgres has no NOCASE: one account per email, whatever its case
        db.run("CREATE UNIQUE INDEX IF NOT EXISTS users_email_lower ON users (lower(email))")
    if "sso_sub" not in db.columns("users"):   # databases made before single sign-on
        db.run("ALTER TABLE users ADD COLUMN sso_sub TEXT NOT NULL DEFAULT ''")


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
    def __init__(self, data: Path, db: Database | None = None):
        """`data` is the data folder, for the signing key. `db` is the app's database; by default factory.db there."""
        self.db = db if db is not None else SQLite(Path(data) / "factory.db")
        self._key = _key(data)
        self._fails: dict[str, list[float]] = {}
        setup(self.db)

    # ------------------------------------------------------------ accounts

    def any(self) -> bool:
        return self.db.one("SELECT 1 AS one FROM users LIMIT 1") is not None

    def all(self) -> list[dict]:
        rows = self.db.all("SELECT id, email, name, role, created, pw != '' AS has_password, "
                           "sso_sub != '' AS has_sso FROM users ORDER BY id")
        return [r | {"has_password": bool(r["has_password"]), "has_sso": bool(r["has_sso"])} for r in rows]

    def get(self, uid: int) -> dict | None:
        return self.db.one("SELECT * FROM users WHERE id = ?", (uid,))

    def by_email(self, email: str) -> dict | None:
        return self.db.one("SELECT * FROM users WHERE lower(email) = lower(?)", (email.strip(),))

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
            return self.db.insert("INSERT INTO users (email, name, role, pw, stamp, created) VALUES (?, ?, ?, ?, ?, ?)",
                                  (email, name, role, hash_password(password) if password else "",
                                   secrets.token_hex(8), time.time()))
        except self.db.IntegrityError:
            raise ValueError("Someone already uses that email address.") from None

    def set_role(self, uid: int, role: str) -> None:
        if role not in ROLES:
            raise ValueError("Pick a role.")
        if role != "admin" and self._last_admin(uid):
            raise ValueError("Keep at least one admin.")
        self.db.run("UPDATE users SET role = ?, stamp = ? WHERE id = ?", (role, secrets.token_hex(8), uid))

    def set_password(self, uid: int, password: str) -> None:
        _strong(password)
        self.db.run("UPDATE users SET pw = ?, stamp = ? WHERE id = ?", (hash_password(password), secrets.token_hex(8), uid))

    def remove(self, uid: int) -> None:
        if self._last_admin(uid):
            raise ValueError("Keep at least one admin.")
        self.db.run("DELETE FROM users WHERE id = ?", (uid,))

    def link_sso(self, uid: int, sub: str) -> None:
        """Remember the provider's subject id after the first single sign-on."""
        self.db.run("UPDATE users SET sso_sub = ? WHERE id = ? AND sso_sub = ''", (sub, uid))

    def _last_admin(self, uid: int) -> bool:
        u = self.get(uid)
        admins = self.db.one("SELECT COUNT(*) AS n FROM users WHERE role = 'admin'")["n"]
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
        row = self.by_email(email)
        if row and row["pw"] and check_password(password, row["pw"]):
            self._fails.pop(email.lower(), None)
            return row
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
