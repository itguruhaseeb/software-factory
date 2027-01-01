"""Back up the web app's data, and load a backup into an empty database.

A backup holds every request, plan decision, event and account. It does not hold the workspaces
folder (copies of the project, screenshots and guides) or the session key. See docs/web.md.

Two formats:

- A SQLite file, made with SQLite's own backup API, so the copy is consistent while the app runs.
  This is the default for a SQLite database.
- A JSON file with every row of every table. This is the only format for Postgres, and it needs no
  pg_dump. The rows are read in one REPEATABLE READ transaction, so they agree with each other.

`restore` reads either format and writes into either kind of database, so a team can move from
SQLite to Postgres. It refuses a database that already has data, unless asked to replace it.
"""
from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import time
from pathlib import Path

from .. import __version__
from . import auth, store
from .db import Database, DatabaseError, SQLite

FORMAT = "software-factory-backup"
FORMAT_VERSION = 1
TABLES = store.TABLES + auth.TABLES   # requests, events, users
SQLITE_MAGIC = b"SQLite format 3\x00"


class BackupError(Exception):
    """A backup or restore that cannot go on. The message is safe to print."""


def _setup(db: Database) -> None:
    store.setup(db)
    auth.setup(db)


def _write(out: Path, write) -> None:
    """Write a file next to its final place, readable by this user only, then move it there."""
    out.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".backup-", dir=str(out.parent))
    os.close(fd)
    os.chmod(tmp, 0o600)
    try:
        write(Path(tmp))
        os.replace(tmp, out)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _rows(db: Database) -> dict:
    """Every table as column names and rows. Call inside a transaction for a consistent copy."""
    tables = {}
    for name in TABLES:
        cols = sorted(db.columns(name))
        rows = db.all(f"SELECT {', '.join(cols)} FROM {name} ORDER BY id")
        tables[name] = {"columns": cols, "rows": [[r[c] for c in cols] for r in rows]}
    return tables


def snapshot(db: Database) -> dict:
    """The whole database as one JSON-ready document."""
    if db.kind == "postgres":
        with db.transaction():
            db.run("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            tables = _rows(db)
    else:   # copy the file with the backup API first, then read the copy: a consistent view
        copy = db.memory_copy()
        try:
            _setup(copy)   # an old file may lack a column; the copy gains it, as the app would add it
            tables = _rows(copy)
        finally:
            copy.close()
    return {"format": FORMAT, "version": FORMAT_VERSION, "app_version": __version__, "made": time.time(),
            "database": db.kind, "tables": tables}


def backup(db: Database, out: Path, as_json: bool = False) -> dict:
    """Write a backup of `db` to `out`. Returns a count of rows per table."""
    if db.kind == "sqlite" and not as_json:
        def write(tmp: Path) -> None:
            dst = sqlite3.connect(str(tmp))
            try:
                db.copy_into(dst)
            finally:
                dst.close()
        _write(out, write)
        return counts(SQLite(out))
    doc = snapshot(db)
    _write(out, lambda tmp: tmp.write_text(json.dumps(doc, separators=(",", ":"))))
    return {name: len(t["rows"]) for name, t in doc["tables"].items()}


def counts(db: Database) -> dict:
    try:
        return {name: db.one(f"SELECT COUNT(*) AS n FROM {name}")["n"] for name in TABLES}
    finally:
        db.close()


def read(path: Path) -> dict:
    """A backup file, SQLite or JSON, as the JSON document."""
    path = Path(path)
    if not path.is_file():
        raise BackupError(f"No backup file at {path}")
    with path.open("rb") as f:
        head = f.read(len(SQLITE_MAGIC))
    if head == SQLITE_MAGIC:
        src = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            src.row_factory = sqlite3.Row
            have = {r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        finally:
            src.close()
        missing = [t for t in TABLES if t not in have]
        if missing:
            raise BackupError(f"{path} is a SQLite file, but not a factory database: it has no {', '.join(missing)} table")
        src = SQLite(path)
        try:
            return snapshot(src)
        finally:
            src.close()
    try:
        doc = json.loads(path.read_text())
    except (ValueError, UnicodeDecodeError):
        raise BackupError(f"{path} is neither a SQLite file nor a JSON backup") from None
    if not isinstance(doc, dict) or doc.get("format") != FORMAT:
        raise BackupError(f"{path} is not a software-factory backup")
    if doc.get("version") != FORMAT_VERSION:
        raise BackupError(f"{path} is backup format {doc.get('version')}; this version reads format {FORMAT_VERSION}")
    return doc


def has_data(db: Database) -> bool:
    return any(db.one(f"SELECT 1 AS one FROM {name} LIMIT 1") for name in TABLES)


def restore(db: Database, path: Path, force: bool = False) -> dict:
    """Load a backup into `db`. Refuses a database with data, unless `force`, which replaces that data."""
    doc = read(path)
    tables = doc.get("tables")
    if not isinstance(tables, dict) or set(tables) - set(TABLES):
        raise BackupError(f"{path} has tables this version does not know: "
                          f"{', '.join(sorted(set(tables or {}) - set(TABLES))) or 'none'}")
    _setup(db)
    if has_data(db) and not force:
        raise BackupError(f"{db.describe()} already has data. Restore into an empty database, "
                          "or add --force to replace what is there")
    made = {}
    with db.transaction():
        for name in reversed(TABLES):
            db.run(f"DELETE FROM {name}")
        for name in TABLES:
            t = tables.get(name, {"columns": [], "rows": []})
            cols = list(t.get("columns", []))
            known = db.columns(name)
            extra = [c for c in cols if c not in known]
            if extra:
                raise BackupError(f"{path} has columns in {name} that this version does not know: {', '.join(extra)}. "
                                  "Restore it with the version that made it, or a newer one")
            if "id" not in cols and t.get("rows"):
                raise BackupError(f"{path}: the {name} table has no id column")
            sql = f"INSERT INTO {name} ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})"
            for row in t.get("rows", []):
                if len(row) != len(cols):
                    raise BackupError(f"{path}: a row in {name} does not match its columns")
                db.run(sql, tuple(row))
            made[name] = len(t.get("rows", []))
        for name in TABLES:
            db.reset_ids(name)
    return made


__all__ = ["BackupError", "DatabaseError", "backup", "read", "restore", "snapshot"]
