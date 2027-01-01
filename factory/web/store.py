"""The store for requests and their events. SQLite by default (one file in the data folder), or Postgres."""
from __future__ import annotations

import json
import time
from pathlib import Path

from .db import Database, SQLite, render

TABLE = """
CREATE TABLE IF NOT EXISTS requests (
    id {id},
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'web',
    requester TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL,
    workspace TEXT NOT NULL DEFAULT '',
    decided_by TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    reply_to TEXT NOT NULL DEFAULT '',
    created {real} NOT NULL,
    updated {real} NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    id {id},
    request_id {int} NOT NULL,
    t {real} NOT NULL,
    kind TEXT NOT NULL,
    text TEXT NOT NULL
);
"""
SCHEMA = render(TABLE, "sqlite")   # the SQLite form, as older versions wrote it
TABLES = ("requests", "events")

# The life of a request. A person acts only at plan_ready.
STATUSES = ("new", "planning", "plan_ready", "approved", "building", "done", "needs_attention", "rejected", "failed")


def setup(db: Database) -> None:
    """Make the tables, and add the columns that older versions of the app did not have."""
    db.script(render(TABLE, db.kind))
    if "reply_to" not in db.columns("requests"):   # a database made by version 1 of the web app
        db.run("ALTER TABLE requests ADD COLUMN reply_to TEXT NOT NULL DEFAULT ''")


class Store:
    def __init__(self, where: Path | Database):
        """`where` is a SQLite file, or an open database (SQLite or Postgres) that the app shares."""
        self.db = where if isinstance(where, Database) else SQLite(Path(where))
        self.listeners: list = []   # called as listener(request_id, status) after every status change
        setup(self.db)

    def create(self, title: str, body: str, source: str = "web", requester: str = "", reply_to: str = "") -> int:
        now = time.time()
        rid = self.db.insert("INSERT INTO requests (title, body, source, requester, status, reply_to, created, updated) "
                             "VALUES (?, ?, ?, ?, 'new', ?, ?, ?)", (title, body, source, requester, reply_to, now, now))
        self.event(rid, "status", "new")
        return rid

    def get(self, rid: int) -> dict | None:
        return self.db.one("SELECT * FROM requests WHERE id = ?", (rid,))

    def all(self) -> list[dict]:
        return self.db.all("SELECT * FROM requests ORDER BY id DESC")

    def set(self, rid: int, **fields) -> None:
        if "status" in fields and fields["status"] not in STATUSES:
            raise ValueError(f"unknown status {fields['status']}")
        cols = ", ".join(f"{k} = ?" for k in fields)
        self.db.run(f"UPDATE requests SET {cols}, updated = ? WHERE id = ?", (*fields.values(), time.time(), rid))
        if "status" in fields:
            self.event(rid, "status", fields["status"])
            self._tell(rid, fields["status"])

    def claim(self, rid: int, before: str, after: str) -> bool:
        """Move a request from one status to the next, only if it is still in the first. True if it moved."""
        moved = self.db.run("UPDATE requests SET status = ?, updated = ? WHERE id = ? AND status = ?",
                            (after, time.time(), rid, before))
        if moved:
            self.event(rid, "status", after)
            self._tell(rid, after)
        return bool(moved)

    def _tell(self, rid: int, status: str) -> None:
        for listener in list(self.listeners):
            try:
                listener(rid, status)
            except Exception as e:   # a broken chat hook must not stop a build
                self.event(rid, "error", f"Notice failed: {type(e).__name__}: {e}")

    def event(self, rid: int, kind: str, text: str) -> None:
        self.db.insert("INSERT INTO events (request_id, t, kind, text) VALUES (?, ?, ?, ?)", (rid, time.time(), kind, text))

    def events(self, rid: int, after: int = 0) -> list[dict]:
        return self.db.all("SELECT * FROM events WHERE request_id = ? AND id > ? ORDER BY id", (rid, after))

    def dump(self, rid: int) -> str:
        return json.dumps({"request": self.get(rid), "events": self.events(rid)}, indent=2)
