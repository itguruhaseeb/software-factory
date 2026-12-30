"""Sign-in and roles: the app is open until the admin account exists, then every page needs a
signed-in person, and only approvers and admins can approve a plan."""
import threading
import urllib.error
import urllib.parse
import urllib.request
from http.cookiejar import CookieJar
from http.server import ThreadingHTTPServer

import pytest

from factory.web.auth import Users, check_password, hash_password
from factory.web.server import App, handler


@pytest.fixture
def site(tmp_path):
    app = App(tmp_path / "data", None)
    app.runner.start()
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler(app))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield app, f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


class Browser:
    """A person with a cookie jar."""

    def __init__(self, base: str):
        self.base = base
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()), NoRedirect)

    def get(self, path: str) -> tuple[int, str, str]:
        try:
            r = self.opener.open(self.base + path)
            return r.status, r.read().decode(), r.headers.get("Location", "")
        except urllib.error.HTTPError as err:
            return err.code, err.read().decode(), err.headers.get("Location", "")

    def post(self, path: str, form: dict, origin: str | None = None) -> tuple[int, str, str]:
        data = urllib.parse.urlencode(form).encode()
        req = urllib.request.Request(self.base + path, data=data, method="POST",
                                     headers={"Origin": self.base if origin is None else origin})
        try:
            r = self.opener.open(req)
            return r.status, r.read().decode(), r.headers.get("Location", "")
        except urllib.error.HTTPError as err:
            return err.code, err.read().decode(), err.headers.get("Location", "")


ADMIN = {"name": "Ada", "email": "ada@example.com", "password": "correct horse battery"}


def setup_admin(base: str) -> Browser:
    b = Browser(base)
    code, _, where = b.post("/setup", ADMIN)
    assert code == 303 and where == "/"
    return b


def test_passwords_are_hashed_and_checked():
    stored = hash_password("a long password", iterations=1000)
    assert stored.startswith("pbkdf2_sha256$1000$") and "a long password" not in stored
    assert check_password("a long password", stored)
    assert not check_password("a long passwore", stored)
    assert not check_password("x", "garbage")


def test_the_app_is_open_until_the_admin_exists_and_says_so(site):
    _, base = site
    b = Browser(base)
    code, html, _ = b.get("/")
    assert code == 200 and "Sign-in is off" in html and "/setup" in html
    assert b.get("/login")[2] == "/setup"


def test_after_setup_every_page_needs_sign_in(site):
    _, base = site
    admin = setup_admin(base)
    code, html, _ = admin.get("/")
    assert code == 200 and "Sign-in is off" not in html and "Ada" in html and "Sign out" in html
    stranger = Browser(base)
    for path in ("/", "/requests", "/agents", "/settings", "/requests/1", "/api/requests/1"):
        code, _, where = stranger.get(path)
        assert code == 303 and where.startswith("/login"), path
    assert stranger.post("/requests", {"title": "x", "body": "y"})[0] == 401
    assert stranger.get("/healthz")[0] == 200
    assert stranger.get("/setup")[2] == "/login"   # setup runs once
    assert stranger.post("/setup", {**ADMIN, "email": "eve@example.com"})[2] == "/login"


def test_sign_in_wrong_password_lockout_and_sign_out(site):
    app, base = site
    setup_admin(base)
    b = Browser(base)
    code, html, _ = b.post("/login", {"email": ADMIN["email"], "password": "wrong password!"})
    assert code == 401 and "do not match" in html
    code, _, where = b.post("/login", {"email": "ADA@example.com", "password": ADMIN["password"], "next": "/agents"})
    assert code == 303 and where == "/agents"
    assert b.get("/agents")[0] == 200
    b.post("/logout", {})
    assert b.get("/")[0] == 303
    for _ in range(5):
        b.post("/login", {"email": ADMIN["email"], "password": "nope nope nope"})
    code, html, _ = b.post("/login", {"email": ADMIN["email"], "password": ADMIN["password"]})
    assert code == 401 and "Too many tries" in html


def test_next_never_leaves_the_app(site):
    _, base = site
    setup_admin(base)
    b = Browser(base)
    for bad in ("//evil.example/x", "https://evil.example/"):
        assert b.post("/login", {**ADMIN, "next": bad})[2] == "/"


def test_only_approvers_and_admins_decide_and_their_name_is_recorded(site):
    app, base = site
    admin = setup_admin(base)
    for name, role in (("Rita", "requester"), ("Paul", "approver")):
        assert admin.post("/settings/people", {"name": name, "email": f"{name.lower()}@example.com", "role": role,
                                               "password": "a good long password"})[2] == "/settings/people"
    rita, paul = Browser(base), Browser(base)
    rita.post("/login", {"email": "rita@example.com", "password": "a good long password"})
    paul.post("/login", {"email": "paul@example.com", "password": "a good long password"})
    code, _, where = rita.post("/requests", {"title": "Totals", "body": "Totals per category.", "requester": "Mallory"})
    rid = int(where.rsplit("/", 1)[1])
    app.runner.wait()
    assert app.store.get(rid)["requester"] == "Rita"   # the name comes from the account, not the form
    code, html, _ = rita.get(f"/requests/{rid}")
    assert "Waiting for an approver" in html and "Approve and build" not in html
    assert rita.post(f"/requests/{rid}/decide", {"decision": "approve"})[0] == 403
    assert app.store.get(rid)["status"] == "plan_ready"
    assert rita.get("/settings/people")[0] == 403
    assert paul.post(f"/requests/{rid}/decide", {"decision": "approve", "who": "Someone else"})[0] == 303
    assert app.store.get(rid)["decided_by"] == "Paul"


def test_a_role_or_password_change_signs_the_person_out(site):
    app, base = site
    admin = setup_admin(base)
    admin.post("/settings/people", {"name": "Paul", "email": "paul@example.com", "role": "approver",
                                    "password": "a good long password"})
    paul = Browser(base)
    paul.post("/login", {"email": "paul@example.com", "password": "a good long password"})
    assert paul.get("/")[0] == 200
    uid = [u for u in app.users.all() if u["name"] == "Paul"][0]["id"]
    admin.post(f"/settings/people/{uid}", {"action": "role", "role": "requester"})
    assert paul.get("/")[0] == 303
    paul.post("/login", {"email": "paul@example.com", "password": "a good long password"})
    admin.post(f"/settings/people/{uid}", {"action": "password", "password": "another long password"})
    assert paul.get("/")[0] == 303


def test_the_last_admin_stays_and_bad_input_is_refused(site):
    app, base = site
    admin = setup_admin(base)
    uid = app.users.all()[0]["id"]
    code, html, _ = admin.post(f"/settings/people/{uid}", {"action": "remove"})
    assert code == 400 and "at least one admin" in html
    code, html, _ = admin.post("/settings/people", {"name": "X", "email": "x@example.com", "role": "approver",
                                                    "password": "short"})
    assert code == 400 and "at least 10" in html
    code, html, _ = admin.post("/settings/people", {"name": "Ada 2", "email": "ada@example.com", "role": "approver",
                                                    "password": "a good long password"})
    assert code == 400 and "already uses" in html


def test_a_post_from_another_site_is_refused(site):
    app, base = site
    admin = setup_admin(base)
    code, _, _ = admin.post("/requests", {"title": "x", "body": "y"}, origin="https://evil.example")
    assert code == 403 and app.store.all() == []


def test_a_forged_or_expired_cookie_is_refused(tmp_path):
    users = Users(tmp_path)
    uid = users.add("a@example.com", "A", "admin", "a good long password")
    u = users.get(uid)
    good = users.cookie(u)
    assert users.from_cookie(good)["id"] == uid
    uid_, exp, stamp, sig = good.split(".")
    assert users.from_cookie(f"{uid_}.{int(exp) + 999}.{stamp}.{sig}") is None
    assert users.from_cookie(users.cookie(u, now=0)) is None
    assert Users(tmp_path).from_cookie(good)["id"] == uid   # the key is kept, so a restart keeps people signed in
    assert (tmp_path / "session.key").stat().st_mode & 0o077 == 0


def test_setup_only_from_this_machine(site, monkeypatch):
    app, base = site
    code, html, _ = Browser(base).post("/setup", ADMIN)
    assert code == 303
    # a proxied request counts as remote
    app2 = App(app.store_path.parent / "data2", None)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler(app2))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    b = Browser(f"http://127.0.0.1:{httpd.server_address[1]}")
    b.opener.addheaders = [("X-Forwarded-For", "203.0.113.9")]
    code, html, _ = b.post("/setup", ADMIN)
    assert code == 403 and "machine that runs the factory" in html and not app2.users.any()
    httpd.shutdown()
    httpd.server_close()
