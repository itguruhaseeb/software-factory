"""The web server: plain HTML pages over the store and the job runner. Standard library only."""
from __future__ import annotations

import html
import json
import re
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

from .. import __version__
from .. import features as F
from ..evidence import SHOT_NAME, evidence_dir, load_guide
from .harness import report
from .intake import Settings, Slack, token_ok
from .jobs import Runner, Workspaces
from .store import Store

from . import views
from .ui import LABELS, e, shell  # noqa: F401  (LABELS and e are used by older imports)


def page(title: str, body: str) -> bytes:
    """A plain page in the app shell, for errors and other short messages."""
    return shell(title, f"<div class=card>{body}</div>")


class App:
    def __init__(self, data: Path, source: Path | None = None, settings: Settings | None = None, slack_post=None,
                 slack_post_url=None, background: bool = True):
        self.store_path = data
        self.store = Store(data / "factory.db")
        self.spaces = Workspaces(data / "workspaces", source)
        self.runner = Runner(self.store, self.spaces)
        self.settings = settings or Settings()
        self.slack = Slack(self, self.settings, post=slack_post, post_url=slack_post_url, background=background)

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
        return self.add_request(form.get("title", ""), form.get("body", ""), source, form.get("requester", ""))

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
                self.store._do("UPDATE requests SET decided_by = ?, note = ? WHERE id = ? AND status = 'plan_ready'",
                               (who, note or "Rejected at plan review.", rid))
            if self.store.claim(rid, "plan_ready", "rejected"):
                self.store.event(rid, "step", f"{who} rejected the plan." + (f" Note: {note}" if note else ""))
                return True
        return False

    def decide(self, rid: int, form: dict) -> None:
        self.apply_decision(rid, form.get("decision", ""), form.get("who", ""), form.get("note", ""))

    def api(self, rid: int, after: int) -> dict | None:
        r = self.store.get(rid)
        if not r:
            return None
        out = {"request": r, "events": [x for x in self.store.events(rid, after) if x["kind"] != "trace"]}
        repo = Path(r["workspace"]) if r["workspace"] else None
        if repo and (repo / F.FILE).exists():
            out["plan"] = [f.spec() | {"passes": f.passes, "tries": f.tries} for f in F.load(repo)]
            if r["status"] in ("building", "done", "needs_attention"):
                out["harness"] = report(repo)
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

        def do_GET(self) -> None:
            path, _, query = self.path.partition("?")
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
                app.decide(int(m[1]), self._form())
                return self._redirect(f"/requests/{m[1]}")
            self._send(404, page("Not found", "<p>No such page.</p>"))

    return H


def serve(data: Path, source: Path | None, host: str = "127.0.0.1", port: int = 8420) -> int:
    settings = Settings.from_env()
    app = App(data, source, settings)
    app.runner.start()
    httpd = ThreadingHTTPServer((host, port), handler(app))
    mode = "demo mode (scripted agents, sample project)" if source is None else f"project {source}"
    print(f"Software Factory is running at http://{host}:{port}  ({mode}). Data: {data}", flush=True)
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
