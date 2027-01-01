"""Storage: the same app on SQLite or Postgres, backups, and restores that move a team between them.

The SQLite tests always run. The Postgres tests run only when FACTORY_TEST_POSTGRES_URL holds the
address of a Postgres server that the tests may write to. Each test works in its own new schema
and drops it at the end. CI runs them in the `postgres` job.
"""
import json
import os
import sqlite3
import sys
import uuid

import pytest

from factory.cli import main
from factory.config import ConfigError
from factory.web import backup as B
from factory.web.auth import Users
from factory.web.db import DatabaseError, SQLite, connect, open_database, pg_sql, safe_url
from factory.web.server import App
from factory.web.sso import WebSettings, load_web
from factory.web.store import Store

PG = os.environ.get("FACTORY_TEST_POSTGRES_URL", "")
needs_pg = pytest.mark.skipif(not PG, reason="set FACTORY_TEST_POSTGRES_URL to run the Postgres tests")
PASSWORD = "a-long-password"


def fill(app: App) -> dict:
    """An admin, a requester and two requests with some history."""
    admin = app.users.add("Ann@Example.com", "Ann", "admin", PASSWORD)
    app.users.add("raj@example.com", "Raj", "requester", "", sso_only=True)
    app.users.link_sso(app.users.by_email("raj@example.com")["id"], "sub-123")
    one = app.store.create("Budget alerts", "Warn when a category goes over budget. 100% of the time.", "slack",
                           "Priya", reply_to=json.dumps({"channel": "C1", "ts": "1.2"}))
    app.store.set(one, status="plan_ready", workspace="/tmp/w1")
    app.store.claim(one, "plan_ready", "approved")
    two = app.store.create("Export", "CSV export of entries.")
    app.store.event(two, "log", "unicode is kept: café, 日本, ✓")
    return {"admin": admin, "one": one, "two": two}


def state(app: App) -> dict:
    return {"requests": app.store.all(), "events": [app.store.events(r["id"]) for r in app.store.all()],
            "users": [app.users.get(u["id"]) for u in app.users.all()]}


def same(a: dict, b: dict) -> None:
    """Two states hold the same rows. Times may differ in the last digits between float kinds."""
    assert json.dumps(a, sort_keys=True, default=str) == json.dumps(b, sort_keys=True, default=str)


# ---------------------------------------------------------------------------- SQLite


def test_a_sqlite_backup_restores_to_the_same_rows(tmp_path):
    app = App(tmp_path / "old", None)
    ids = fill(app)
    before = state(app)
    n = B.backup(app.db, tmp_path / "b.db")
    assert n == {"requests": 2, "events": 5, "users": 2}
    assert (tmp_path / "b.db").read_bytes()[:16] == B.SQLITE_MAGIC
    assert (tmp_path / "b.db").stat().st_mode & 0o777 == 0o600   # it holds password hashes

    new = App(tmp_path / "new", None)
    assert B.restore(new.db, tmp_path / "b.db") == n
    same(before, state(new))
    assert new.users.sign_in("ann@example.com", PASSWORD)["id"] == ids["admin"]   # the hash came along
    assert new.store.create("Next", "after the restore") == ids["two"] + 1         # new ids go on from the old ones


def test_a_json_backup_of_sqlite_restores_too(tmp_path):
    app = App(tmp_path / "old", None)
    fill(app)
    B.backup(app.db, tmp_path / "b.json", as_json=True)
    doc = json.loads((tmp_path / "b.json").read_text())
    assert doc["format"] == B.FORMAT and doc["database"] == "sqlite" and set(doc["tables"]) == set(B.TABLES)
    new = App(tmp_path / "new", None)
    B.restore(new.db, tmp_path / "b.json")
    same(state(app), state(new))


def test_a_restore_refuses_a_database_with_data(tmp_path):
    src = App(tmp_path / "src", None)
    fill(src)
    B.backup(src.db, tmp_path / "b.db")
    target = App(tmp_path / "target", None)
    rid = target.store.create("Mine", "keep me")
    with pytest.raises(B.BackupError, match="already has data"):
        B.restore(target.db, tmp_path / "b.db")
    assert target.store.get(rid)["title"] == "Mine"               # nothing changed
    B.restore(target.db, tmp_path / "b.db", force=True)          # --force replaces it
    same(state(src), state(target))


def test_a_failed_restore_changes_nothing(tmp_path):
    src = App(tmp_path / "src", None)
    fill(src)
    B.backup(src.db, tmp_path / "b.json", as_json=True)
    doc = json.loads((tmp_path / "b.json").read_text())
    doc["tables"]["users"]["rows"].append(doc["tables"]["users"]["rows"][0])   # a duplicate id, after good rows
    (tmp_path / "bad.json").write_text(json.dumps(doc))
    target = App(tmp_path / "target", None)
    rid = target.store.create("Mine", "keep me")
    with pytest.raises(Exception):
        B.restore(target.db, tmp_path / "bad.json", force=True)
    assert [r["title"] for r in target.store.all()] == ["Mine"] and target.store.get(rid)


@pytest.mark.parametrize("content, message", [
    (b"not a backup", "neither a SQLite file nor a JSON backup"),
    (json.dumps({"format": "other"}).encode(), "not a software-factory backup"),
    (json.dumps({"format": B.FORMAT, "version": 99, "tables": {}}).encode(), "format 99"),
    (json.dumps({"format": B.FORMAT, "version": 1, "tables": {"secrets": {}}}).encode(), "tables this version does not know"),
    (json.dumps({"format": B.FORMAT, "version": 1, "tables": {"users": {"columns": ["id", "shoe_size"], "rows": [[1, 9]]}}}
                ).encode(), "columns in users that this version does not know"),
])
def test_a_bad_backup_file_is_refused(tmp_path, content, message):
    (tmp_path / "b").write_bytes(content)
    with pytest.raises(B.BackupError, match=message):
        B.restore(App(tmp_path / "d", None).db, tmp_path / "b")


def test_a_sqlite_file_that_is_not_a_factory_database_is_refused(tmp_path):
    con = sqlite3.connect(tmp_path / "other.db")
    con.execute("CREATE TABLE things (id INTEGER)")
    con.commit()
    con.close()
    with pytest.raises(B.BackupError, match="not a factory database"):
        B.read(tmp_path / "other.db")


def test_a_backup_of_an_old_database_gains_the_new_columns(tmp_path):
    db = tmp_path / "data" / "factory.db"
    db.parent.mkdir()
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE requests (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, body TEXT NOT NULL,"
                " source TEXT NOT NULL DEFAULT 'web', requester TEXT NOT NULL DEFAULT '', status TEXT NOT NULL,"
                " workspace TEXT NOT NULL DEFAULT '', decided_by TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '',"
                " created REAL NOT NULL, updated REAL NOT NULL)")
    con.execute("CREATE TABLE events (id INTEGER PRIMARY KEY AUTOINCREMENT, request_id INTEGER NOT NULL, t REAL NOT NULL,"
                " kind TEXT NOT NULL, text TEXT NOT NULL)")
    con.execute("CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT, email TEXT NOT NULL UNIQUE COLLATE NOCASE,"
                " name TEXT NOT NULL, role TEXT NOT NULL, pw TEXT NOT NULL, stamp TEXT NOT NULL, created REAL NOT NULL)")
    con.execute("INSERT INTO requests (title, body, status, created, updated) VALUES ('a', 'b', 'done', 0, 0)")
    con.commit()
    con.close()
    doc = B.read(db)   # read straight from a file that no app has opened yet
    assert "reply_to" in doc["tables"]["requests"]["columns"] and "sso_sub" in doc["tables"]["users"]["columns"]
    new = App(tmp_path / "new", None)
    B.restore(new.db, db)
    assert new.store.get(1)["reply_to"] == "" and new.store.get(1)["title"] == "a"


def test_the_commands_back_up_and_restore(tmp_path, capsys):
    app = App(tmp_path / "data", None)
    fill(app)
    out = tmp_path / "backups" / "today.db"
    assert main(["backup", "--data", str(tmp_path / "data"), "--out", str(out)]) == 0
    said = capsys.readouterr().out
    assert "2 requests, 5 events, 2 people" in said and "pbkdf2" not in said
    assert main(["restore", "--data", str(tmp_path / "moved"), "--in", str(out)]) == 0
    assert "Restored" in capsys.readouterr().out
    same(state(app), state(App(tmp_path / "moved", None)))
    assert main(["restore", "--data", str(tmp_path / "moved"), "--in", str(out)]) == 2
    assert "already has data" in capsys.readouterr().err
    assert main(["restore", "--data", str(tmp_path / "moved"), "--in", str(out), "--force"]) == 0


def test_a_backup_of_a_missing_database_says_where_it_looked(tmp_path, capsys):
    assert main(["backup", "--data", str(tmp_path / "nothing"), "--out", str(tmp_path / "b.db")]) == 2
    assert "no database at" in capsys.readouterr().err
    assert not (tmp_path / "nothing").exists() and not (tmp_path / "b.db").exists()


def test_the_app_shares_one_database(tmp_path):
    app = App(tmp_path / "data", None)
    assert app.store.db is app.users.db and app.db.kind == "sqlite"
    assert Store(tmp_path / "data" / "factory.db").db.path == tmp_path / "data" / "factory.db"   # the old way still works
    assert Users(tmp_path / "data").db.kind == "sqlite"


# ---------------------------------------------------------------------------- settings and errors


def test_postgres_is_chosen_by_an_environment_variable(tmp_path):
    toml = tmp_path / "factory.toml"
    toml.write_text('[web]\ndatabase_url_env = "FACTORY_DATABASE_URL"\n')
    web = load_web(toml, {"FACTORY_DATABASE_URL": "postgresql://u:s3cret@db.internal:5432/factory"})
    assert web.database_url_env == "FACTORY_DATABASE_URL"
    assert "s3cret" not in repr(web)
    assert load_web(tmp_path / "none.toml", {}).database_url == ""   # no setting: SQLite, as before


@pytest.mark.parametrize("text, env, message", [
    ('[web]\ndatabase_url = "postgresql://u:p@h/db"\n', {}, "do not put the database address in the file"),
    ('[web]\ndatabase_url_env = "FACTORY_DATABASE_URL"\n', {}, "which is not set"),
    ('[web]\ndatabase_url_env = "FACTORY_DATABASE_URL"\n', {"FACTORY_DATABASE_URL": "mysql://h/db"}, "postgresql://"),
    ('[web]\ndatabase_url_env = ""\n', {}, "must name an environment variable"),
])
def test_bad_database_settings_are_refused(tmp_path, text, env, message):
    (tmp_path / "factory.toml").write_text(text)
    with pytest.raises(ConfigError, match=message):
        load_web(tmp_path / "factory.toml", env)


def test_a_missing_psycopg_gives_the_install_command(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "psycopg", None)   # import psycopg now fails, as on a machine without it
    with pytest.raises(DatabaseError, match=r'pip install "claude-software-factory\[postgres\]"'):
        open_database(tmp_path, "postgresql://u:p@127.0.0.1:1/db")
    with pytest.raises(DatabaseError, match="pip install"):
        App(tmp_path, None, web=WebSettings(database_url="postgresql://u:p@127.0.0.1:1/db"))


def test_addresses_are_shown_without_the_password():
    assert safe_url("postgresql://admin:s3cret@db.internal:6543/factory?sslmode=require") == \
        "postgresql://db.internal:6543/factory"
    assert pg_sql("SELECT * FROM t WHERE a = ? AND b LIKE '10%'") == "SELECT * FROM t WHERE a = %s AND b LIKE '10%%'"
    assert connect(":memory:").kind == "sqlite"


def test_a_failed_connection_does_not_print_the_password(tmp_path, capsys, monkeypatch):
    pytest.importorskip("psycopg")
    toml = tmp_path / "factory.toml"
    toml.write_text('[web]\ndatabase_url_env = "X_DB"\n')
    monkeypatch.setenv("X_DB", "postgresql://admin:s3cret-word@127.0.0.1:1/factory")
    assert main(["backup", "--config", str(toml), "--out", str(tmp_path / "b.json")]) == 2
    said = capsys.readouterr()
    assert "Could not connect to Postgres at postgresql://127.0.0.1:1/factory" in said.err
    assert "s3cret" not in said.err + said.out


# ---------------------------------------------------------------------------- Postgres


@pytest.fixture
def pg():
    """The address of a new, empty schema on the test server. Dropped at the end."""
    psycopg = pytest.importorskip("psycopg")
    schema = "t_" + uuid.uuid4().hex[:12]
    with psycopg.connect(PG, autocommit=True) as con:
        con.execute(f"CREATE SCHEMA {schema}")
    sep = "&" if "?" in PG else "?"
    yield f"{PG}{sep}options=-csearch_path%3D{schema}"
    with psycopg.connect(PG, autocommit=True) as con:
        con.execute(f"DROP SCHEMA {schema} CASCADE")


def pg_app(tmp_path, url: str) -> App:
    return App(tmp_path / "pgdata", None, web=WebSettings(database_url=url, database_url_env="X"))


@needs_pg
def test_the_app_runs_on_postgres(tmp_path, pg):
    app = pg_app(tmp_path, pg)
    assert app.db.kind == "postgres" and app.store.db is app.users.db
    ids = fill(app)
    assert app.users.by_email("ANN@example.com")["id"] == ids["admin"]                  # email case does not matter
    with pytest.raises(ValueError, match="already uses"):
        app.users.add("ann@EXAMPLE.com", "Other Ann", "requester", PASSWORD)
    assert app.users.sign_in("ann@example.com", PASSWORD)["name"] == "Ann"
    assert app.users.all()[1]["has_sso"] is True and app.users.all()[1]["has_password"] is False
    assert app.store.get(ids["one"])["status"] == "approved"
    assert not app.store.claim(ids["one"], "plan_ready", "approved")                   # a plan is approved once
    assert isinstance(app.store.get(ids["two"])["created"], float)                       # full precision times
    assert "café" in app.store.events(ids["two"])[-1]["text"]
    with pytest.raises(ValueError, match="Keep at least one admin"):
        app.users.remove(ids["admin"])
    again = pg_app(tmp_path, pg)                                                         # a restart keeps everything
    same(state(app), state(again))


@needs_pg
def test_an_older_postgres_database_gains_the_new_columns(tmp_path, pg):
    import psycopg
    with psycopg.connect(pg, autocommit=True) as con:
        con.execute("CREATE TABLE requests (id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY, title TEXT NOT NULL,"
                    " body TEXT NOT NULL, source TEXT NOT NULL DEFAULT 'web', requester TEXT NOT NULL DEFAULT '',"
                    " status TEXT NOT NULL, workspace TEXT NOT NULL DEFAULT '', decided_by TEXT NOT NULL DEFAULT '',"
                    " note TEXT NOT NULL DEFAULT '', created DOUBLE PRECISION NOT NULL, updated DOUBLE PRECISION NOT NULL)")
        con.execute("INSERT INTO requests (title, body, status, created, updated) VALUES ('a', 'b', 'done', 0, 0)")
    app = pg_app(tmp_path, pg)
    assert app.store.get(1)["reply_to"] == "" and "sso_sub" in app.db.columns("users")


@needs_pg
def test_a_team_moves_from_sqlite_to_postgres_and_back(tmp_path, pg):
    old = App(tmp_path / "sqlite", None)
    ids = fill(old)
    B.backup(old.db, tmp_path / "b.db")

    app = pg_app(tmp_path, pg)
    B.restore(app.db, tmp_path / "b.db")
    same(state(old), state(app))
    assert app.users.sign_in("ann@example.com", PASSWORD)
    assert app.store.create("After the move", "ids go on") == ids["two"] + 1
    assert app.users.add("new@example.com", "New", "approver", PASSWORD) == 3

    B.backup(app.db, tmp_path / "pg.json")
    assert json.loads((tmp_path / "pg.json").read_text())["database"] == "postgres"
    back = App(tmp_path / "back", None)
    B.restore(back.db, tmp_path / "pg.json")
    same(state(app), state(back))

    with pytest.raises(B.BackupError, match="already has data"):
        B.restore(app.db, tmp_path / "b.db")
    B.restore(app.db, tmp_path / "b.db", force=True)
    same(state(old), state(app))


@needs_pg
def test_the_commands_work_on_postgres(tmp_path, pg, capsys, monkeypatch):
    app = pg_app(tmp_path, pg)
    fill(app)
    toml = tmp_path / "factory.toml"
    toml.write_text('[web]\ndatabase_url_env = "FACTORY_DATABASE_URL"\n')
    monkeypatch.setenv("FACTORY_DATABASE_URL", pg)
    assert main(["backup", "--config", str(toml), "--out", str(tmp_path / "pg.json")]) == 0
    said = capsys.readouterr().out
    assert said.startswith("Backed up Postgres at") and "2 requests, 5 events, 2 people" in said
    assert main(["restore", "--config", str(toml), "--in", str(tmp_path / "pg.json")]) == 2
    assert main(["restore", "--data", str(tmp_path / "sq"), "--in", str(tmp_path / "pg.json")]) == 0
    same(state(app), state(App(tmp_path / "sq", None)))


@needs_pg
def test_the_web_app_runs_a_request_on_postgres(tmp_path, pg):
    app = pg_app(tmp_path, pg)
    app.runner.start()
    rid = app.add_request("Expense totals", "Totals for each category and entries between two days.", "web", "Dana")
    app.runner.wait()
    assert app.store.get(rid)["status"] == "plan_ready"
    assert app.apply_decision(rid, "approve", "Sam")
    app.runner.wait()
    assert app.store.get(rid)["status"] in ("done", "needs_attention")
    assert app.store.get(rid)["decided_by"] == "Sam"
    assert any(e["kind"] == "step" for e in app.store.events(rid))

