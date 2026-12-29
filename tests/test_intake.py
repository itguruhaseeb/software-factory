"""Requests from Slack and from the JSON API, end to end in demo mode.

Slack is faked: every call the app would send to Slack is captured instead. The HTTP layer
runs on a real socket on this machine, and every Slack request is signed as Slack signs it.
"""
import hashlib
import hmac
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from factory.web.intake import Settings, slack_signature_ok, split_request, token_ok
from factory.web.server import App, handler
from factory.web.store import Store

SECRET = "8f742231b10e8888abcd99yyyzzz85a5"
LEE, SAM = "U0LEE", "U0SAM"


class FakeSlack:
    def __init__(self):
        self.posts, self.replies = [], []
        self._ts = 0

    def post(self, method, payload):
        assert method == "chat.postMessage"
        self.posts.append(payload)
        self._ts += 1
        return {"ok": True, "ts": f"1700000000.{self._ts:06d}"}

    def post_url(self, url, payload):
        self.replies.append((url, payload))
        return {"ok": True}


def serve(app):
    app.runner.start()
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler(app))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, f"http://127.0.0.1:{httpd.server_address[1]}"


@pytest.fixture
def site(tmp_path):
    fake = FakeSlack()
    settings = Settings(slack_signing_secret=SECRET, slack_bot_token="xoxb-test", slack_approvers=frozenset({LEE}),
                        api_token="t0ken", base_url="https://factory.example")
    app = App(tmp_path / "data", None, settings, slack_post=fake.post, slack_post_url=fake.post_url, background=False)
    httpd, base = serve(app)
    yield app, base, fake
    httpd.shutdown()
    httpd.server_close()


def send(url, body: bytes, headers: dict) -> tuple[int, bytes]:
    req = urllib.request.Request(url, data=body, method="POST", headers=headers)
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as err:
        return err.code, err.read()


def slack(base, path, form: dict, secret=SECRET, ts=None):
    body = urllib.parse.urlencode(form).encode()
    ts = str(int(time.time()) if ts is None else ts)
    sig = "v0=" + hmac.new(secret.encode(), b"v0:" + ts.encode() + b":" + body, hashlib.sha256).hexdigest()
    return send(base + path, body, {"X-Slack-Request-Timestamp": ts, "X-Slack-Signature": sig,
                                    "Content-Type": "application/x-www-form-urlencoded"})


def press(base, rid, action, user):
    payload = {"type": "block_actions", "user": {"id": user, "username": user.lower()},
               "response_url": "https://hooks.slack.com/actions/T0/1/abc",
               "actions": [{"action_id": action, "value": str(rid)}]}
    return slack(base, "/integrations/slack/actions", {"payload": json.dumps(payload)})


def test_a_slack_request_gets_its_plan_approved_and_built_in_the_channel(site):
    app, base, fake = site
    code, body = slack(base, "/integrations/slack/commands",
                       {"text": "Expense totals :: Totals for each category.", "user_name": "dana",
                        "user_id": "U0DANA", "channel_id": "C0TEAM"})
    assert code == 200
    ack = json.loads(body)
    assert ack["response_type"] == "in_channel" and "Request #1" in ack["text"]
    assert "https://factory.example/requests/1" in ack["text"]
    app.runner.wait()
    r = app.store.get(1)
    assert (r["status"], r["source"], r["requester"]) == ("plan_ready", "slack", "dana")

    plan = fake.posts[0]
    assert plan["channel"] == "C0TEAM" and "has 3 features" in plan["text"]
    buttons = [b for blk in plan["blocks"] if blk["type"] == "actions" for b in blk["elements"]]
    assert [b["action_id"] for b in buttons] == ["factory_approve", "factory_reject"]
    assert all(b["value"] == "1" for b in buttons)

    # Sam is not an approver: the plan keeps waiting, and only Sam is told
    code, _ = press(base, 1, "factory_approve", SAM)
    assert code == 200 and app.store.get(1)["status"] == "plan_ready"
    assert fake.replies[-1][1]["response_type"] == "ephemeral"

    code, _ = press(base, 1, "factory_approve", LEE)
    assert code == 200
    assert fake.replies[-1][1] == {"replace_original": True, "text": "u0lee approved the plan for request #1."}
    app.runner.wait()
    r = app.store.get(1)
    assert r["status"] == "done" and r["decided_by"] == "u0lee (Slack)"

    done = fake.posts[-1]
    assert done["channel"] == "C0TEAM" and done["thread_ts"] == "1700000000.000001"   # in the plan's thread
    assert done["text"].startswith("Request #1, Expense totals: Done. All 3 features pass.")

    # A second press after the decision changes nothing
    press(base, 1, "factory_reject", LEE)
    assert app.store.get(1)["status"] == "done"
    assert "already done" in fake.replies[-1][1]["text"]


def test_a_rejected_plan_says_who_rejected_it(site):
    app, base, fake = site
    slack(base, "/integrations/slack/commands", {"text": "Dark mode", "user_name": "dana", "channel_id": "C0TEAM"})
    app.runner.wait()
    press(base, 1, "factory_reject", LEE)
    app.runner.wait()
    assert app.store.get(1)["status"] == "rejected"
    assert fake.posts[-1]["text"].startswith("Request #1, Dark mode: Rejected by u0lee (Slack).")


def test_slack_calls_must_be_signed_and_fresh(site):
    app, base, _ = site
    form = {"text": "Anything", "channel_id": "C0TEAM"}
    assert slack(base, "/integrations/slack/commands", form, secret="wrong")[0] == 401
    assert slack(base, "/integrations/slack/commands", form, ts=int(time.time()) - 600)[0] == 401
    assert send(base + "/integrations/slack/commands", b"text=x", {})[0] == 401
    assert app.store.all() == []


def test_an_empty_slash_command_explains_itself(site):
    app, base, _ = site
    code, body = slack(base, "/integrations/slack/commands", {"text": " ", "channel_id": "C0TEAM"})
    assert code == 200 and json.loads(body)["response_type"] == "ephemeral"
    assert app.store.all() == []


def test_the_json_api_takes_requests_from_tickets_and_notes(site):
    app, base, _ = site
    payload = json.dumps({"title": "Export to CSV", "body": "From ticket OPS-12.", "source": "jira",
                          "requester": "ops"}).encode()
    assert send(base + "/api/requests", payload, {})[0] == 401
    assert send(base + "/api/requests", payload, {"Authorization": "Bearer nope"})[0] == 401
    code, body = send(base + "/api/requests", payload, {"Authorization": "Bearer t0ken"})
    assert code == 201
    out = json.loads(body)
    assert out == {"id": 1, "status": "new", "url": "https://factory.example/requests/1"}
    code, _ = send(base + "/api/requests", json.dumps({"title": ""}).encode(), {"Authorization": "Bearer t0ken"})
    assert code == 400
    app.runner.wait()
    r = app.store.get(1)
    assert (r["source"], r["requester"], r["status"]) == ("jira", "ops", "plan_ready")


def test_intakes_are_off_until_configured(tmp_path):
    app = App(tmp_path / "data", None)
    httpd, base = serve(app)
    try:
        assert send(base + "/api/requests", b"{}", {"Authorization": "Bearer x"})[0] == 404
        assert send(base + "/integrations/slack/commands", b"text=x", {})[0] == 404
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_helpers():
    assert split_request("Totals :: per category") == ("Totals", "per category")
    assert split_request("Totals\nper category\nand dates") == ("Totals", "per category\nand dates")
    assert split_request("Just one line") == ("Just one line", "Just one line")
    now = 1_700_000_000
    sig = "v0=" + hmac.new(b"s", b"v0:1700000000:body", hashlib.sha256).hexdigest()
    assert slack_signature_ok("s", "1700000000", b"body", sig, now=now)
    assert not slack_signature_ok("s", "1700000000", b"bodx", sig, now=now)
    assert not slack_signature_ok("", "1700000000", b"body", sig, now=now)
    assert not slack_signature_ok("s", "nope", b"body", sig, now=now)
    assert token_ok("abc", "Bearer abc") and not token_ok("abc", "Bearer abd") and not token_ok("", "Bearer ")
    assert Settings.from_env({"SLACK_APPROVERS": " U1, U2 ,", "FACTORY_BASE_URL": "https://x/"}).slack_approvers == \
        frozenset({"U1", "U2"})


def test_an_old_database_gains_the_reply_column(tmp_path):
    import sqlite3
    db = tmp_path / "factory.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE requests (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, body TEXT NOT NULL,"
                " source TEXT NOT NULL DEFAULT 'web', requester TEXT NOT NULL DEFAULT '', status TEXT NOT NULL,"
                " workspace TEXT NOT NULL DEFAULT '', decided_by TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '',"
                " created REAL NOT NULL, updated REAL NOT NULL)")
    con.execute("INSERT INTO requests (title, body, status, created, updated) VALUES ('a', 'b', 'done', 0, 0)")
    con.commit()
    con.close()
    store = Store(db)
    assert store.get(1)["reply_to"] == ""
    assert store.create("c", "d", reply_to="{}") == 2
