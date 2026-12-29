"""SQLite store for requests and their events. One file in the data folder."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'web',
    requester TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL,
    workspace TEXT NOT NULL DEFAULT '',
    decided_by TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    reply_to TEXT NOT NULL DEFAULT '',
    created REAL NOT NULL,
    updated REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id INTEGER NOT NULL,
    t REAL NOT NULL,
    kind TEXT NOT NULL,
    text TEXT NOT NULL
);
"""

# The life of a request. A person acts only at plan_ready.
STATUSES = ("new", "planning", "plan_ready", "approved", "building", "done", "needs_attention", "rejected", "failed")


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        self.listeners: list = []   # called as listener(request_id, status) after every status change
        with self._lock:
            self._db.executescript(SCHEMA)
            cols = {r[1] for r in self._db.execute("PRAGMA table_info(requests)")}
            if "reply_to" not in cols:   # a database made by version 1 of the web app
                self._db.execute("ALTER TABLE requests ADD COLUMN reply_to TEXT NOT NULL DEFAULT ''")
                self._db.commit()

    def _do(self, sql: str, args: tuple = ()) -> sqlite3.Cursor:
        with self._lock:
            cur = self._db.execute(sql, args)
            self._db.commit()
            return cur

    def create(self, title: str, body: str, source: str = "web", requester: str = "", reply_to: str = "") -> int:
        now = time.time()
        cur = self._do("INSERT INTO requests (title, body, source, requester, status, reply_to, created, updated) "
                       "VALUES (?, ?, ?, ?, 'new', ?, ?, ?)", (title, body, source, requester, reply_to, now, now))
        rid = int(cur.lastrowid)
        self.event(rid, "status", "new")
        return rid

    def get(self, rid: int) -> dict | None:
        row = self._do("SELECT * FROM requests WHERE id = ?", (rid,)).fetchone()
        return dict(row) if row else None

    def all(self) -> list[dict]:
        return [dict(r) for r in self._do("SELECT * FROM requests ORDER BY id DESC").fetchall()]

    def set(self, rid: int, **fields) -> None:
        if "status" in fields and fields["status"] not in STATUSES:
            raise ValueError(f"unknown status {fields['status']}")
        cols = ", ".join(f"{k} = ?" for k in fields)
        self._do(f"UPDATE requests SET {cols}, updated = ? WHERE id = ?", (*fields.values(), time.time(), rid))
        if "status" in fields:
            self.event(rid, "status", fields["status"])
            self._tell(rid, fields["status"])

    def claim(self, rid: int, before: str, after: str) -> bool:
        """Move a request from one status to the next, only if it is still in the first. True if it moved."""
        cur = self._do("UPDATE requests SET status = ?, updated = ? WHERE id = ? AND status = ?",
                       (after, time.time(), rid, before))
        if cur.rowcount:
            self.event(rid, "status", after)
            self._tell(rid, after)
        return bool(cur.rowcount)

    def _tell(self, rid: int, status: str) -> None:
        for listener in list(self.listeners):
            try:
                listener(rid, status)
            except Exception as e:   # a broken chat hook must not stop a build
                self.event(rid, "error", f"Notice failed: {type(e).__name__}: {e}")

    def event(self, rid: int, kind: str, text: str) -> None:
        self._do("INSERT INTO events (request_id, t, kind, text) VALUES (?, ?, ?, ?)", (rid, time.time(), kind, text))

    def events(self, rid: int, after: int = 0) -> list[dict]:
        return [dict(r) for r in self._do("SELECT * FROM events WHERE request_id = ? AND id > ? ORDER BY id",
                                          (rid, after)).fetchall()]

    def dump(self, rid: int) -> str:
        return json.dumps({"request": self.get(rid), "events": self.events(rid)}, indent=2)
