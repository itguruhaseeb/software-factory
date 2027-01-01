"""Single sign-on with OpenID Connect, against a fake identity provider on this machine.

The fake provider serves discovery, the authorize redirect, the token endpoint and userinfo. It
checks PKCE, the redirect URI and the client secret the way a real provider does, and hands out
each code once. Each test changes one thing the provider says and checks how the app answers.
"""
import base64
import hashlib
import json
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.cookiejar import CookieJar
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from factory.config import ConfigError
from factory.web.server import App, handler
from factory.web.sso import SSOSettings, WebSettings, jwt_claims, load_web

CLIENT, SECRET = "factory-app", "s3cret value/with:odd chars"


def _b64(data: dict) -> str:
    return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()


class FakeIdP:
    """An OpenID Connect provider with just enough of the protocol to test the app."""

    def __init__(self):
        self.claims = {"sub": "sub-nia", "email": "nia@example.com", "email_verified": True, "name": "Nia New"}
        self.auth_method = "client_secret_basic"
        self.auth_error = ""        # sent back from /authorize instead of a code
        self.token_error = False    # the token endpoint refuses the code
        self.nonce = None           # a nonce to put in the id_token instead of the one asked for
        self.codes: dict[str, dict] = {}
        self.tokens: dict[str, dict] = {}
        self.exchanges = 0
        idp = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _json(self, code, data):
                body = json.dumps(data).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                path, _, query = self.path.partition("?")
                q = {k: v[0] for k, v in urllib.parse.parse_qs(query).items()}
                if path == "/.well-known/openid-configuration":
                    return self._json(200, {"issuer": idp.issuer, "authorization_endpoint": idp.issuer + "/authorize",
                                            "token_endpoint": idp.issuer + "/token",
                                            "userinfo_endpoint": idp.issuer + "/userinfo",
                                            "token_endpoint_auth_methods_supported": [idp.auth_method],
                                            "code_challenge_methods_supported": ["S256"]})
                if path == "/authorize":
                    assert q["client_id"] == CLIENT and q["response_type"] == "code"
                    assert q["code_challenge_method"] == "S256" and "openid" in q["scope"].split()
                    if idp.auth_error:
                        back = {"error": idp.auth_error, "error_description": "The person said no.", "state": q["state"]}
                    else:
                        code = secrets.token_urlsafe(16)
                        idp.codes[code] = q
                        back = {"code": code, "state": q["state"]}
                    self.send_response(302)
                    self.send_header("Location", q["redirect_uri"] + "?" + urllib.parse.urlencode(back))
                    return self.end_headers()
                if path == "/userinfo":
                    claims = idp.tokens.get(self.headers.get("Authorization", "").removeprefix("Bearer "))
                    if claims is None:
                        return self._json(401, {"error": "invalid_token"})
                    return self._json(200, {k: v for k, v in claims.items() if k != "nonce"})
                self._json(404, {})

            def do_POST(self):
                idp.exchanges += 1
                n = int(self.headers.get("Content-Length") or 0)
                form = {k: v[0] for k, v in urllib.parse.parse_qs(self.rfile.read(n).decode()).items()}
                if idp.auth_method == "client_secret_basic":
                    raw = base64.b64decode(self.headers.get("Authorization", "").removeprefix("Basic ")).decode()
                    cid, _, secret = raw.partition(":")
                    cid, secret = urllib.parse.unquote(cid), urllib.parse.unquote(secret)
                else:
                    cid, secret = form.get("client_id"), form.get("client_secret")
                if (cid, secret) != (CLIENT, SECRET):
                    return self._json(401, {"error": "invalid_client"})
                asked = idp.codes.pop(form.get("code", ""), None)
                if idp.token_error or asked is None:
                    return self._json(400, {"error": "invalid_grant", "error_description": "The code is not valid."})
                challenge = base64.urlsafe_b64encode(hashlib.sha256(form["code_verifier"].encode()).digest())
                if challenge.rstrip(b"=").decode() != asked["code_challenge"] or form["redirect_uri"] != asked["redirect_uri"]:
                    return self._json(400, {"error": "invalid_grant", "error_description": "PKCE or redirect mismatch."})
                claims = dict(idp.claims, iss=idp.issuer, aud=CLIENT, exp=int(time.time()) + 300,
                              nonce=idp.nonce or asked["nonce"])
                access = secrets.token_urlsafe(16)
                idp.tokens[access] = claims
                id_token = _b64({"alg": "RS256"}) + "." + _b64(claims) + ".c2lnbmF0dXJl"
                self._json(200, {"access_token": access, "id_token": id_token, "token_type": "Bearer"})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.issuer = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


class Browser:
    def __init__(self, base: str):
        self.base = base
        self.jar = CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar), NoRedirect)

    def get(self, url: str, headers: dict | None = None) -> tuple[int, str, str]:
        req = urllib.request.Request(url if url.startswith("http") else self.base + url, headers=headers or {})
        try:
            r = self.opener.open(req)
            return r.status, r.read().decode(), r.headers.get("Location", "")
        except urllib.error.HTTPError as err:
            return err.code, err.read().decode(), err.headers.get("Location", "")

    def post(self, path: str, form: dict) -> tuple[int, str, str]:
        req = urllib.request.Request(self.base + path, data=urllib.parse.urlencode(form).encode(), method="POST",
                                     headers={"Origin": self.base})
        try:
            r = self.opener.open(req)
            return r.status, r.read().decode(), r.headers.get("Location", "")
        except urllib.error.HTTPError as err:
            return err.code, err.read().decode(), err.headers.get("Location", "")

    def cookie(self, name: str) -> str:
        return next((c.value for c in self.jar if c.name == name), "")


ADMIN_PW = "correct horse battery"


@pytest.fixture
def idp():
    p = FakeIdP()
    yield p
    p.close()


def make_site(tmp_path, idp, password_login=True, admin=True, domains=("example.com",)):
    sso = SSOSettings(issuer=idp.issuer, client_id=CLIENT, client_secret=SECRET, client_secret_env="SSO_SECRET",
                      allowed_domains=tuple(domains), button_label="Sign in with Okta")
    app = App(tmp_path / "data", None, web=WebSettings(password_login=password_login, sso=sso))
    if admin:
        app.users.add("ada@example.com", "Ada", "admin", ADMIN_PW)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler(app))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return app, f"http://127.0.0.1:{httpd.server_address[1]}", httpd


@pytest.fixture
def site(tmp_path, idp):
    app, base, httpd = make_site(tmp_path, idp)
    yield app, base
    httpd.shutdown()
    httpd.server_close()


def to_provider(b: Browser, nxt: str = "/") -> str:
    """Start single sign-on and follow the provider's redirect. Returns the callback URL."""
    code, _, where = b.get("/login/sso?next=" + urllib.parse.quote(nxt, safe=""))
    assert code == 303 and where.startswith(b.base.rsplit(":", 1)[0]) and "/authorize?" in where
    code, _, back = b.get(where)
    assert code == 302 and back.startswith(b.base + "/login/sso/callback?")
    return back


def test_login_page_shows_the_button_above_the_password_form(site):
    _, base = site
    code, html, _ = Browser(base).get("/login?next=/agents")
    assert code == 200 and "Sign in with Okta" in html and "/login/sso?next=/agents" in html
    assert html.index("Sign in with Okta") < html.index("type=password")


@pytest.mark.parametrize("method", ["client_secret_basic", "client_secret_post"])
def test_a_new_person_from_an_allowed_domain_becomes_a_requester(site, idp, method):
    app, base = site
    idp.auth_method = method
    b = Browser(base)
    code, _, where = b.get(to_provider(b, "/agents"))
    assert code == 303 and where == "/agents"
    assert b.cookie("factory_session") and not b.cookie("factory_sso")
    user = app.users.by_email("NIA@example.com")
    assert user["role"] == "requester" and user["name"] == "Nia New" and user["pw"] == "" and user["sso_sub"] == "sub-nia"
    code, html, _ = b.get("/")
    assert code == 200 and "Nia New" in html
    # a person made by single sign-on has no password to guess
    assert Browser(base).post("/login", {"email": "nia@example.com", "password": ""})[0] == 401
    admin = Browser(base)
    admin.post("/login", {"email": "ada@example.com", "password": ADMIN_PW})
    code, html, _ = admin.get("/settings/people")
    assert code == 200 and "Signs in with" in html and "<td class=small>Single sign-on</td>" in html
    assert "<td class=small>Password</td>" in html


def test_an_existing_person_keeps_their_role(site, idp):
    app, base = site
    uid = app.users.add("Paul@Example.com", "Paul", "approver", "a good long password")
    idp.claims = {"sub": "sub-paul", "email": "paul@example.com", "email_verified": "true", "name": "Someone Else"}
    b = Browser(base)
    assert b.get(to_provider(b))[2] == "/"
    user = app.users.get(uid)
    assert user["role"] == "approver" and user["name"] == "Paul" and user["sso_sub"] == "sub-paul"
    assert len(app.users.all()) == 2
    row = [u for u in app.users.all() if u["id"] == uid][0]
    assert row["has_password"] and row["has_sso"]
    # the same email from another identity at the provider is refused
    idp.claims = dict(idp.claims, sub="sub-someone-new")
    b2 = Browser(base)
    code, html, _ = b2.get(to_provider(b2))
    assert code == 400 and "another single sign-on identity" in html and not b2.cookie("factory_session")


def test_a_domain_that_is_not_allowed_is_refused(site, idp):
    app, base = site
    idp.claims = {"sub": "x", "email": "eve@other.example", "email_verified": True}
    b = Browser(base)
    code, html, _ = b.get(to_provider(b))
    assert code == 400 and "not open to email addresses at that domain" in html
    assert app.users.by_email("eve@other.example") is None and not b.cookie("factory_session")


def test_empty_allowed_domains_allows_nobody(tmp_path, idp):
    app, base, httpd = make_site(tmp_path, idp, domains=())
    b = Browser(base)
    code, html, _ = b.get(to_provider(b))
    assert code == 400 and "not open" in html and len(app.users.all()) == 1
    httpd.shutdown()
    httpd.server_close()


def test_an_unverified_email_is_refused(site, idp):
    app, base = site
    idp.claims = {"sub": "x", "email": "ada@example.com", "email_verified": False}
    b = Browser(base)
    code, html, _ = b.get(to_provider(b))
    assert code == 400 and "not verified" in html and not b.cookie("factory_session")
    assert app.users.by_email("ada@example.com")["sso_sub"] == ""


def test_a_bad_state_is_refused(site, idp):
    app, base = site
    b = Browser(base)
    back = to_provider(b)
    wrong = back.replace("state=", "state=x")
    code, html, _ = b.get(wrong)
    assert code == 400 and "did not start in this browser" in html
    # another browser cannot finish a sign-in that this one started (login cross-site request forgery)
    other = Browser(base)
    code, html, _ = other.get(back)
    assert code == 400 and "did not start in this browser" in html and not other.cookie("factory_session")
    assert idp.exchanges == 0


def test_a_state_works_only_once(site, idp):
    app, base = site
    b = Browser(base)
    back = to_provider(b)
    state = urllib.parse.parse_qs(urllib.parse.urlsplit(back).query)["state"][0]
    assert b.get(back)[0] == 303
    replay = Browser(base)
    code, html, _ = replay.get(back, headers={"Cookie": f"factory_sso={state}"})
    assert code == 400 and "already used" in html and not replay.cookie("factory_session")
    assert idp.exchanges == 1


def test_a_nonce_mismatch_is_refused(site, idp):
    _, base = site
    idp.nonce = "someone-elses-nonce"
    b = Browser(base)
    code, html, _ = b.get(to_provider(b))
    assert code == 400 and "does not belong to this sign-in" in html and not b.cookie("factory_session")


def test_an_expired_flow_is_refused(site, idp):
    app, base = site
    b = Browser(base)
    back = to_provider(b)
    start = time.time()
    app.sso.clock = lambda: start + 601
    code, html, _ = b.get(back)
    assert code == 400 and "more than ten minutes" in html and not b.cookie("factory_session")
    assert idp.exchanges == 0


def test_a_provider_error_is_shown_plainly(site, idp):
    _, base = site
    idp.auth_error = "access_denied"
    b = Browser(base)
    code, html, _ = b.get(to_provider(b))
    assert code == 400 and "did not sign you in: The person said no." in html
    assert "Traceback" not in html and not b.cookie("factory_session")
    idp.auth_error, idp.token_error = "", True
    code, html, _ = b.get(to_provider(b))
    assert code == 400 and "refused the request: The code is not valid." in html


def test_a_provider_that_cannot_be_reached_is_shown_plainly(site, idp):
    app, base = site
    idp.close()
    code, html, _ = Browser(base).get("/login/sso")
    assert code == 502 and "could not reach the sign-in provider" in html and "Traceback" not in html


def test_the_next_path_stays_on_the_site(site):
    _, base = site
    for bad in ("//evil.example/x", "https://evil.example/", "/\\evil.example"):
        b = Browser(base)
        assert b.get(to_provider(b, bad))[2] == "/"


def test_single_sign_on_waits_for_the_admin_account(tmp_path, idp):
    app, base, httpd = make_site(tmp_path, idp, admin=False)
    b = Browser(base)
    assert b.get("/login/sso")[2] == "/setup"
    assert not app.users.any()
    httpd.shutdown()
    httpd.server_close()


def test_password_login_off_hides_the_form_and_refuses_the_post(tmp_path, idp):
    app, base, httpd = make_site(tmp_path, idp, password_login=False, admin=False)
    # the first admin is still made locally with /setup
    b = Browser(base)
    assert b.post("/setup", {"name": "Ada", "email": "ada@example.com", "password": ADMIN_PW})[2] == "/"
    stranger = Browser(base)
    code, html, _ = stranger.get("/login")
    assert code == 200 and "Sign in with Okta" in html and "type=password" not in html
    code, html, _ = stranger.post("/login", {"email": "ada@example.com", "password": ADMIN_PW})
    assert code == 403 and "Password sign-in is off" in html and not stranger.cookie("factory_session")
    assert stranger.get(to_provider(stranger))[2] == "/"
    httpd.shutdown()
    httpd.server_close()


def test_an_admin_can_add_a_person_without_a_password(site):
    app, base = site
    admin = Browser(base)
    admin.post("/login", {"email": "ada@example.com", "password": ADMIN_PW})
    code, _, where = admin.post("/settings/people", {"name": "Sam", "email": "sam@example.com", "role": "approver",
                                                     "password": ""})
    assert code == 303 and app.users.by_email("sam@example.com")["pw"] == ""


def test_id_token_claims_are_checked(site):
    app, _ = site
    sso = app.sso
    good = {"iss": sso.settings.issuer, "aud": CLIENT, "exp": time.time() + 60, "nonce": "n", "sub": "s"}
    assert sso.check_id_token(dict(good), "n")["sub"] == "s"
    for bad in ({"iss": "https://evil.example"}, {"aud": "another-app"}, {"exp": time.time() - 3600},
                {"aud": [CLIENT, "another-app"]}, {"sub": ""}):
        with pytest.raises(Exception):
            sso.check_id_token(good | bad, "n")
    assert sso.check_id_token(good | {"aud": [CLIENT, "x"], "azp": CLIENT}, "n")
    assert jwt_claims("a." + _b64({"x": 1}) + ".c")["x"] == 1


# ---------------------------------------------------------------- settings in factory.toml

def write(tmp_path, text: str):
    path = tmp_path / "factory.toml"
    path.write_text(text)
    return path


SSO_TOML = """
[factory]
test_command = "./init.sh test"

[web]
password_login = false

[web.sso]
issuer = "https://example.okta.com/"
client_id = "abc"
client_secret_env = "FACTORY_SSO_SECRET"
allowed_domains = ["Example.com", "@example.org"]
default_role = "approver"
button_label = "Sign in with Okta"
"""


def test_settings_are_read_and_the_secret_comes_from_the_environment(tmp_path):
    web = load_web(write(tmp_path, SSO_TOML), {"FACTORY_SSO_SECRET": "xyz"})
    assert not web.password_login and web.sso.issuer == "https://example.okta.com"
    assert web.sso.client_secret == "xyz" and "xyz" not in repr(web.sso)
    assert web.sso.allowed_domains == ("example.com", "example.org") and web.sso.default_role == "approver"
    assert load_web(None).sso is None and load_web(None).password_login


def test_a_missing_secret_stops_the_start_with_a_clear_error(tmp_path, capsys):
    path = write(tmp_path, SSO_TOML)
    with pytest.raises(ConfigError, match="FACTORY_SSO_SECRET"):
        load_web(path, {})
    from factory.cli import main
    assert main(["serve", "--data", str(tmp_path / "d"), "--config", str(path)]) == 2
    assert "environment variable FACTORY_SSO_SECRET" in capsys.readouterr().err


@pytest.mark.parametrize("change, message", [
    (('issuer = "https://example.okta.com/"', 'issuer = "http://example.okta.com"'), "https"),
    (('client_secret_env = "FACTORY_SSO_SECRET"', 'client_secret_env = "X"\nclient_secret = "oops"'), "do not put"),
    (('default_role = "approver"', 'default_role = "owner"'), "default_role"),
    (("[web.sso]", "[web.other]"), "unknown key"),
])
def test_bad_settings_are_refused(tmp_path, change, message):
    with pytest.raises(ConfigError, match=message):
        load_web(write(tmp_path, SSO_TOML.replace(*change)), {"FACTORY_SSO_SECRET": "xyz", "X": "y"})


def test_password_login_off_needs_single_sign_on(tmp_path):
    with pytest.raises(ConfigError, match="nobody could sign in"):
        load_web(write(tmp_path, "[web]\npassword_login = false\n"), {})


def test_an_older_database_gets_the_new_column(tmp_path):
    import sqlite3
    from factory.web.auth import SCHEMA, Users
    db = sqlite3.connect(str(tmp_path / "factory.db"))
    db.executescript(SCHEMA)
    db.execute("INSERT INTO users (email, name, role, pw, stamp, created) VALUES ('a@example.com', 'A', 'admin', 'x', 's', 0)")
    db.commit()
    db.close()
    users = Users(tmp_path)
    assert users.by_email("a@example.com")["sso_sub"] == ""
    assert users.all()[0]["has_password"] and not users.all()[0]["has_sso"]
