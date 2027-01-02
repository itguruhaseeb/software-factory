"""The web server: plain HTML pages over the store and the job runner. Standard library only."""
from __future__ import annotations

import html
import json
import re
import threading
from http.cookies import SimpleCookie
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote

from .. import __version__
from ..config import ConfigError
from .. import features as F
from ..evidence import SHOT_NAME, evidence_dir, load_guide
from .harness import report
from .auth import CAN_DECIDE, COOKIE, SESSION_DAYS, Users
from .db import open_database
from .intake import Settings, Slack, token_ok
from .sso import SSO, STATE_COOKIE, SSOError, WebSettings, load_web, verified
from .jobs import Runner, Workspaces, workspace_config
from .store import Store

from . import views
from .ui import LABELS, e, shell  # noqa: F401  (LABELS and e are used by older imports)


def safe_next(to: str) -> str:
    """A path on this site to go to after sign-in. Anything else becomes the overview."""
    ok = to.startswith("/") and not to.startswith("//") and "\\" not in to and not any(ord(c) < 32 for c in to)
    return to if ok else "/"


def page(title: str, body: str) -> bytes:
    """A plain page in the app shell, for errors and other short messages."""
    return shell(title, f"<div class=card>{body}</div>")


class App:
    def __init__(self, data: Path, source: Path | None = None, settings: Settings | None = None, slack_post=None,
                 slack_post_url=None, background: bool = True, web: WebSettings | None = None):
        self.store_path = data
        self.web = web or WebSettings()
        self.db = open_database(data, self.web.database_url)   # SQLite in the data folder, or Postgres
        self.store = Store(self.db)
        self.spaces = Workspaces(data / "workspaces", source)
        self.runner = Runner(self.store, self.spaces)
        self.settings = settings or Settings()
        self.slack = Slack(self, self.settings, post=slack_post, post_url=slack_post_url, background=background)
        self.users = Users(data, self.db)
        self.sso = SSO(self.web.sso) if self.web.sso else None
        self._now = threading.local()   # who is signed in, for the request this thread is serving

    def user(self) -> dict | None:
        return getattr(self._now, "user", None)

    def can_decide(self) -> bool:
        """Approvers and admins decide. With no accounts yet, sign-in is off and anyone may."""
        u = self.user()
        return (u is not None and u["role"] in CAN_DECIDE) or not self.users.any()

    def login_page(self, err: str = "", email: str = "", nxt: str = "/") -> bytes:
        return views.login(err, email, nxt, sso_label=self.sso.settings.button_label if self.sso else "",
                           password=self.web.password_login)

    def sso_user(self, claims: dict) -> dict:
        """The account for a finished single sign-on. Makes one for a new person from an allowed domain."""
        email = str(claims.get("email") or "").strip()
        if "@" not in email:
            raise SSOError("The sign-in provider sent no email address. Ask an admin to add the email scope.")
        if not verified(claims):
            raise SSOError("The sign-in provider says this email address is not verified.")
        if not self.sso.allowed(email):
            raise SSOError("Single sign-on is not open to email addresses at that domain. Ask an admin.")
        if not self.users.any():
            raise SSOError("Create the admin account first: open /setup on the machine that runs the factory.")
        user = self.users.by_email(email)
        if user is None:
            name = str(claims.get("name") or "").strip()[:100] or email.split("@")[0][:100]
            try:
                self.users.add(email, name, self.sso.settings.default_role, "", sso_only=True)
            except ValueError:
                pass   # made at the same moment by another sign-in, or a bad email; looked up again below
            user = self.users.by_email(email)
            if user is None:
                raise SSOError("The app could not make an account for this email address.")
        if user["sso_sub"] and user["sso_sub"] != claims["sub"]:
            raise SSOError("This account is linked to another single sign-on identity. Ask an admin.")
        self.users.link_sso(user["id"], claims["sub"])
        return self.users.get(user["id"])

    # ---------------------------------------------------------------- pages

    def home(self) -> bytes:
        return views.overview(self)

    def detail(self, rid: int) -> bytes | None:
        return views.detail(self, rid)

    def guide_page(self, rid: int) -> bytes | None:
        return views.guide_page(self, rid)

    def evidence_file(self, rid: int, name: str) -> tuple[bytes, str] | None:
        """One file from the evidence folder: a screenshot or GUIDE.md. Nothing else is served."""
        r = self.store.get(rid)
        if not r or not r["workspace"]:
            return None
        if name == "GUIDE.md":
            kind = "text/markdown; charset=utf-8"
        elif name.startswith("screens/") and SHOT_NAME.fullmatch(name[len("screens/"):]):
            kind = "image/png"
        else:
            return None
        path = evidence_dir(Path(r["workspace"])) / name
        return (path.read_bytes(), kind) if path.is_file() else None

    # ---------------------------------------------------------------- actions

    def add_request(self, title: str, body: str, source: str, requester: str = "", reply_to: str = "") -> int:
        title, body = title.strip()[:200], body.strip()[:20000]
        if not title or not body:
            raise ValueError("A request needs a title and a description.")
        rid = self.store.create(title, body, source[:30] or "web", requester.strip()[:100], reply_to)
        self.store.event(rid, "step", f"Request came in from {source}" + (f", sent by {requester}." if requester else "."))
        self.runner.submit_plan(rid)
        return rid

    def new_request(self, form: dict) -> int:
        kind = form.get("kind", "web")
        source = kind if kind in ("web", "ticket", "meeting notes") else "web"
        u = self.user()
        return self.add_request(form.get("title", ""), form.get("body", ""), source,
                                u["name"] if u else form.get("requester", ""))

    def apply_decision(self, rid: int, decision: str, who: str, note: str = "") -> bool:
        """Approve or reject a plan that waits. True if this call made the decision."""
        who, note = who.strip()[:100] or "someone", note.strip()[:500]
        if decision == "approve" and self.store.claim(rid, "plan_ready", "approved"):
            self.store.set(rid, decided_by=who)
            self.store.event(rid, "step", f"{who} approved the plan." + (f" Note: {note}" if note else ""))
            self.runner.submit_build(rid)
            return True
        if decision == "reject":
            r = self.store.get(rid)
            if r and r["status"] == "plan_ready":
                self.store.db.run("UPDATE requests SET decided_by = ?, note = ? WHERE id = ? AND status = 'plan_ready'",
                                  (who, note or "Rejected at plan review.", rid))
            if self.store.claim(rid, "plan_ready", "rejected"):
                self.store.event(rid, "step", f"{who} rejected the plan." + (f" Note: {note}" if note else ""))
                return True
        return False

    def decide(self, rid: int, form: dict) -> bool:
        if not self.can_decide():
            return False
        u = self.user()
        self.apply_decision(rid, form.get("decision", ""), u["name"] if u else form.get("who", ""), form.get("note", ""))
        return True

    def api(self, rid: int, after: int) -> dict | None:
        r = self.store.get(rid)
        if not r:
            return None
        out = {"request": r, "events": [x for x in self.store.events(rid, after) if x["kind"] != "trace"]}
        repo = Path(r["workspace"]) if r["workspace"] else None
        if repo and (repo / F.FILE).exists():
            out["plan"] = [f.spec() | {"passes": f.passes, "tries": f.tries} for f in F.load(repo)]
            if r["status"] in ("building", "done", "needs_attention"):
                out["harness"] = report(repo, workspace_config(repo))
        return out


def _clock(t: float) -> str:
    import time
    return time.strftime("%H:%M:%S", time.localtime(t))


def handler(app: App):
    class H(BaseHTTPRequestHandler):
        server_version = "software-factory"

        def log_message(self, *a) -> None:   # quiet: the activity log is the record
            pass

        def _send(self, code: int, body: bytes, kind: str = "text/html; charset=utf-8") -> None:
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def _redirect(self, to: str) -> None:
            self.send_response(HTTPStatus.SEE_OTHER)
            self.send_header("Location", to)
            self.end_headers()

        def _raw(self) -> bytes:
            n = min(int(self.headers.get("Content-Length") or 0), 100_000)
            return self.rfile.read(n)

        def _form(self, raw: bytes | None = None) -> dict:
            raw = self._raw() if raw is None else raw
            return {k: v[0] for k, v in parse_qs(raw.decode("utf-8", "replace")).items()}

        def _json(self, code: int, data: dict) -> None:
            self._send(code, json.dumps(data).encode(), "application/json")

        # ------------------------------------------------------------ who is asking

        def _who(self) -> dict | None:
            jar = SimpleCookie()
            try:
                jar.load(self.headers.get("Cookie", ""))
            except Exception:
                return None
            m = jar.get(COOKIE)
            return app.users.from_cookie(m.value) if m else None

        def _local(self) -> bool:
            return self.client_address[0] in ("127.0.0.1", "::1") and not self.headers.get("X-Forwarded-For")

        def _same_site(self) -> bool:
            """A form post must come from a page of this app. Browsers send Origin (or Referer) on every post."""
            src = self.headers.get("Origin") or self.headers.get("Referer") or ""
            host = self.headers.get("Host", "")
            return bool(host) and re.match(r"https?://([^/]+)", src or "") is not None and \
                re.match(r"https?://([^/]+)", src)[1] == host

        def _session(self, user: dict | None) -> None:
            secure = self._secure()
            if user:
                value, age = app.users.cookie(user), SESSION_DAYS * 86400
            else:
                value, age = "", 0
            self.send_header("Set-Cookie", f"{COOKIE}={value}; Path=/; HttpOnly; SameSite=Lax; Max-Age={age}{secure}")

        def _secure(self) -> str:
            return "; Secure" if app.settings.base_url.startswith("https://") or \
                self.headers.get("X-Forwarded-Proto") == "https" else ""

        def _signed_in(self, user: dict, to: str, clear_sso: bool = False) -> None:
            self.send_response(HTTPStatus.SEE_OTHER)
            self._session(user)
            if clear_sso:
                self._sso_cookie("", 0)
            self.send_header("Location", safe_next(to))
            self.end_headers()

        def _sso_cookie(self, value: str, age: int) -> None:
            self.send_header("Set-Cookie", f"{STATE_COOKIE}={value}; Path=/login/sso; HttpOnly; SameSite=Lax; "
                                           f"Max-Age={age}{self._secure()}")

        def _cookie(self, name: str) -> str:
            jar = SimpleCookie()
            try:
                jar.load(self.headers.get("Cookie", ""))
            except Exception:
                return ""
            m = jar.get(name)
            return m.value if m else ""

        def _redirect_uri(self) -> str:
            """Where the provider sends the browser back. FACTORY_BASE_URL wins; else this request's host."""
            base = app.settings.base_url or \
                ("https" if self.headers.get("X-Forwarded-Proto") == "https" else "http") + "://" + self.headers.get("Host", "")
            return base + "/login/sso/callback"

        def _sso_failed(self, err: str, code: int = 400) -> None:
            body = app.login_page(err)
            self.send_response(code)
            self._sso_cookie("", 0)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def _sso_start(self, query: str) -> None:
            if not app.sso:
                return self._send(404, page("Not found", "<p>Single sign-on is not set up.</p>"))
            if not app.users.any():
                return self._redirect("/setup")
            nxt = safe_next(parse_qs(query).get("next", ["/"])[0])
            try:
                url, state = app.sso.start(self._redirect_uri(), nxt)
            except SSOError as err:
                return self._sso_failed(str(err), 502)
            self.send_response(HTTPStatus.SEE_OTHER)
            self._sso_cookie(state, 600)
            self.send_header("Location", url)
            self.end_headers()

        def _sso_callback(self, query: str) -> None:
            if not app.sso:
                return self._send(404, page("Not found", "<p>Single sign-on is not set up.</p>"))
            q = {k: v[0] for k, v in parse_qs(query).items()}
            state, cookie = q.get("state", ""), self._cookie(STATE_COOKIE)
            try:
                if q.get("error"):
                    try:
                        app.sso.take(state, cookie)   # the flow ends here either way
                    except SSOError:
                        pass
                    said = q.get("error_description") or q["error"]
                    raise SSOError(f"The sign-in provider did not sign you in: {said[:200]}")
                flow = app.sso.take(state, cookie)
                user = app.sso_user(app.sso.finish(flow, q.get("code", "")))
            except SSOError as err:
                return self._sso_failed(str(err))
            self._signed_in(user, flow["next"], clear_sso=True)

        def _gate(self, path: str) -> bool:
            """Set who is signed in. True if the request may go on; if not, the answer is already sent."""
            app._now.user = self._who()
            if path in ("/login", "/login/sso", "/login/sso/callback", "/setup", "/healthz", "/api/requests") or \
                    path.startswith("/integrations/slack/"):
                return True
            if app.user() or not app.users.any():
                return True
            if self.command == "GET":
                self.send_response(HTTPStatus.SEE_OTHER)
                self.send_header("Location", "/login" + ("" if path == "/" else "?next=" + quote(self.path)))
                self.end_headers()
            else:
                self._send(401, page("Sign in", '<p>Sign in first. <a href="/login">Sign in</a></p>'))
            return False

        def do_GET(self) -> None:
            path, _, query = self.path.partition("?")
            if not self._gate(path):
                return
            if path == "/login":
                if not app.users.any():
                    return self._redirect("/setup")
                return self._send(200, app.login_page(nxt=safe_next(parse_qs(query).get("next", ["/"])[0])))
            if path == "/login/sso":
                return self._sso_start(query)
            if path == "/login/sso/callback":
                return self._sso_callback(query)
            if path == "/setup":
                if app.users.any():
                    return self._redirect("/login")
                return self._send(200, views.setup(local=self._local()))
            if path == "/settings/people":
                if not app.user() or app.user()["role"] != "admin":
                    return self._send(403, page("Admins only", "<p>Only an admin can manage people.</p>"))
                return self._send(200, views.people(app))
            if path == "/":
                return self._send(200, app.home())
            pages = {"/requests/new": lambda: views.new_request(app), "/agents": lambda: views.agents_page(app),
                     "/integrations": lambda: views.integrations(app), "/welcome": lambda: views.welcome(app),
                     "/settings": lambda: views.settings_page(app)}
            if path in pages:
                return self._send(200, pages[path]())
            if path == "/requests":
                view = parse_qs(query).get("view", ["all"])[0]
                return self._send(200, views.requests_list(app, view))
            if path == "/healthz":
                return self._send(200, b"ok", "text/plain")
            m = re.fullmatch(r"/requests/(\d+)", path)
            if m:
                body = app.detail(int(m[1]))
                return self._send(200, body) if body else self._send(404, page("Not found", "<p>No such request.</p>"))
            m = re.fullmatch(r"/requests/(\d+)/guide", path)
            if m:
                body = app.guide_page(int(m[1]))
                return self._send(200, body) if body else self._send(404, page("Not found", "<p>No guide yet.</p>"))
            m = re.fullmatch(r"/requests/(\d+)/evidence/(.+)", path)
            if m:
                found = app.evidence_file(int(m[1]), m[2])
                return self._send(200, *found) if found else self._send(404, b"not found", "text/plain")
            m = re.fullmatch(r"/api/requests/(\d+)", path)
            if m:
                after = int(parse_qs(query).get("after", ["0"])[0] or 0)
                data = app.api(int(m[1]), after)
                if data is None:
                    return self._send(404, b'{"error":"not found"}', "application/json")
                return self._send(200, json.dumps(data).encode(), "application/json")
            self._send(404, page("Not found", "<p>No such page.</p>"))

        def do_POST(self) -> None:
            path = self.path.partition("?")[0]
            if not self._gate(path):
                return
            browser = not (path == "/api/requests" or path.startswith("/integrations/slack/"))
            if browser and not self._same_site():
                return self._send(403, page("Refused", "<p>This form did not come from a page of this app.</p>"))
            if path == "/login":
                form = self._form()
                if not app.web.password_login:
                    return self._send(403, app.login_page("Password sign-in is off. Use single sign-on.",
                                                          nxt=form.get("next", "/")))
                user = app.users.sign_in(form.get("email", ""), form.get("password", ""))
                if not user:
                    err = ("Too many tries. Wait five minutes, then try again." if app.users.locked(form.get("email", ""))
                           else "That email and password do not match an account.")
                    return self._send(401, app.login_page(err, form.get("email", ""), safe_next(form.get("next", "/"))))
                return self._signed_in(user, form.get("next", "/"))
            if path == "/logout":
                self.send_response(HTTPStatus.SEE_OTHER)
                self._session(None)
                self.send_header("Location", "/login")
                return self.end_headers()
            if path == "/setup":
                if app.users.any():
                    return self._redirect("/login")
                if not self._local():
                    return self._send(403, views.setup(local=False))
                form = self._form()
                try:
                    uid = app.users.add(form.get("email", ""), form.get("name", ""), "admin", form.get("password", ""))
                except ValueError as err:
                    return self._send(400, views.setup(str(err), form))
                return self._signed_in(app.users.get(uid), "/")
            if path == "/settings/people" or path.startswith("/settings/people/"):
                if not app.user() or app.user()["role"] != "admin":
                    return self._send(403, page("Admins only", "<p>Only an admin can manage people.</p>"))
                form = self._form()
                try:
                    m = re.fullmatch(r"/settings/people/(\d+)", path)
                    if not m:
                        app.users.add(form.get("email", ""), form.get("name", ""), form.get("role", ""),
                                      form.get("password", ""), sso_only=app.sso is not None)
                    elif form.get("action") == "role":
                        app.users.set_role(int(m[1]), form.get("role", ""))
                    elif form.get("action") == "password":
                        app.users.set_password(int(m[1]), form.get("password", ""))
                    elif form.get("action") == "remove":
                        app.users.remove(int(m[1]))
                except ValueError as err:
                    return self._send(400, views.people(app, str(err), form if not m else None))
                return self._redirect("/settings/people")
            if path == "/api/requests":
                if not app.settings.api_token:
                    return self._json(404, {"error": "the JSON intake is off; set FACTORY_API_TOKEN"})
                raw = self._raw()
                if not token_ok(app.settings.api_token, self.headers.get("Authorization", "")):
                    return self._json(401, {"error": "a valid bearer token is required"})
                try:
                    data = json.loads(raw or b"{}")
                    rid = app.add_request(str(data.get("title", "")), str(data.get("body", "")),
                                          str(data.get("source") or "api"), str(data.get("requester", "")))
                except (ValueError, AttributeError) as err:
                    return self._json(400, {"error": str(err)})
                return self._json(201, {"id": rid, "status": "new", "url": f"{app.settings.base_url}/requests/{rid}"})
            if path.startswith("/integrations/slack/"):
                if not app.slack.enabled:
                    return self._json(404, {"error": "Slack is off; set SLACK_SIGNING_SECRET"})
                raw = self._raw()
                if not app.slack.verify(self.headers, raw):
                    return self._json(401, {"error": "bad Slack signature"})
                form = self._form(raw)
                if path == "/integrations/slack/commands":
                    try:
                        return self._json(200, app.slack.command(form))
                    except ValueError as err:
                        return self._json(200, {"response_type": "ephemeral", "text": str(err)})
                if path == "/integrations/slack/actions":
                    try:
                        payload = json.loads(form.get("payload", "{}"))
                    except ValueError:
                        return self._json(400, {"error": "bad payload"})
                    result = app.slack.action(payload)
                    if result:
                        app.slack.respond(payload, result)
                    return self._send(200, b"", "text/plain")
                return self._json(404, {"error": "no such Slack endpoint"})
            if path == "/requests":
                form = self._form()
                try:
                    rid = app.new_request(form)
                except ValueError as err:
                    return self._send(400, views.new_request(app, str(err), form))
                return self._redirect(f"/requests/{rid}")
            m = re.fullmatch(r"/requests/(\d+)/decide", path)
            if m:
                if not app.decide(int(m[1]), self._form()):
                    return self._send(403, page("Approvers only", "<p>Only an approver or an admin can approve or reject "
                                                "a plan.</p>"))
                return self._redirect(f"/requests/{m[1]}")
            self._send(404, page("Not found", "<p>No such page.</p>"))

    return H


def serve(data: Path, source: Path | None, host: str = "127.0.0.1", port: int = 8420,
          config: Path | None = None) -> int:
    """Start the app. [web] settings come from `config`, or else from the project's factory.toml."""
    settings = Settings.from_env()
    if config is not None and not config.is_file():
        raise ConfigError(f"--config: no such file: {config}")
    web = load_web(config or (source / "factory.toml" if source else None))   # a ConfigError stops the start
    app = App(data, source, settings, web=web)
    app.runner.start()
    httpd = ThreadingHTTPServer((host, port), handler(app))
    mode = "demo mode (scripted agents, sample project)" if source is None else f"project {source}"
    print(f"Software Factory is running at http://{host}:{port}  ({mode}). Data: {data}", flush=True)
    print(f"Database: {app.db.describe()}.", flush=True)
    if not app.users.any():
        print(f"Sign-in is off until you create the admin account: open http://127.0.0.1:{port}/setup on this machine.",
              flush=True)
    if app.sso:
        print(f"Single sign-on: {app.sso.settings.issuer}. Password sign-in is "
              f"{'on' if web.password_login else 'off'}.", flush=True)
    on = [name for name, flag in (("Slack", app.slack.enabled), ("JSON API", bool(settings.api_token))) if flag]
    print("Intake: browser" + "".join(f", {n}" for n in on) + ". See docs/integrations.md to add more.", flush=True)
    if app.slack.enabled and not settings.slack_bot_token:
        print("SLACK_BOT_TOKEN is not set: requests come in from Slack, but plans and results are not posted back.",
              flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0
