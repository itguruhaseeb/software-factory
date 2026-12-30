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

LABELS = {
    "new": "New", "planning": "Planning", "plan_ready": "Plan ready for review", "approved": "Approved",
    "building": "Building", "done": "Done", "needs_attention": "Needs a person", "rejected": "Rejected",
    "failed": "Failed",
}
TONE = {"done": "good", "plan_ready": "ask", "needs_attention": "warn", "failed": "bad", "rejected": "muted"}

CSS = """
:root{--ink:#1a1a1a;--ink2:#5f5f5f;--line:#e5e5e5;--plane:#f7f7f5;--card:#fff;--good:#1d7a46;--warn:#a15c00;
--bad:#b42318;--ask:#2453c7}
*{box-sizing:border-box}body{margin:0;font:15px/1.5 system-ui,-apple-system,Segoe UI,sans-serif;color:var(--ink);
background:var(--plane)}header{background:var(--card);border-bottom:1px solid var(--line);padding:14px 28px;
display:flex;gap:16px;align-items:baseline}header a{color:inherit;text-decoration:none;font-weight:600}
header span{color:var(--ink2);font-size:13px}main{max-width:980px;margin:24px auto;padding:0 20px}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:18px 20px;margin-bottom:16px}
h1{font-size:22px;margin:0 0 4px}h2{font-size:16px;margin:0 0 10px}p.sub{color:var(--ink2);margin:0 0 12px}
label{display:block;font-weight:600;margin:10px 0 4px}input,textarea{width:100%;padding:9px 10px;border:1px solid
var(--line);border-radius:8px;font:inherit}textarea{min-height:120px}button{font:inherit;font-weight:600;
padding:9px 16px;border-radius:8px;border:1px solid var(--ink);background:var(--ink);color:#fff;cursor:pointer}
button.ghost{background:#fff;color:var(--ink)}table{width:100%;border-collapse:collapse}td,th{text-align:left;
padding:8px 6px;border-bottom:1px solid var(--line);vertical-align:top}th{font-size:12px;color:var(--ink2);
text-transform:uppercase;letter-spacing:.04em}.chip{display:inline-block;padding:2px 9px;border-radius:99px;
font-size:12px;font-weight:600;background:#eee}.good{background:#e3f4ea;color:var(--good)}.warn{background:#fdf0dc;
color:var(--warn)}.bad{background:#fde7e5;color:var(--bad)}.ask{background:#e4ebfb;color:var(--ask)}
.muted{color:var(--ink2)}.log{font:12px/1.5 ui-monospace,Menlo,monospace;background:#111;color:#ddd;
border-radius:8px;padding:12px;max-height:340px;overflow:auto;white-space:pre-wrap}
.row{display:flex;gap:10px;align-items:center;flex-wrap:wrap}.score{font-size:26px;font-weight:700}
ul.sig{margin:6px 0 0;padding-left:18px}ul.sig li{margin:2px 0}.ok{color:var(--good)}.no{color:var(--bad)}
a{color:var(--ask)}.shots{display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:12px}
figure{margin:0}figure img{width:100%;border:1px solid var(--line);border-radius:8px;display:block}
figcaption{font-size:12px;color:var(--ink2);margin-top:4px}
"""

POLL = """
<script>
(function(){var id=%d,last=%d,status=%s;
function tick(){fetch('/api/requests/'+id+'?after='+last).then(function(r){return r.json()}).then(function(d){
 var log=document.getElementById('log');d.events.forEach(function(e){last=e.id;var line=document.createElement('div');
 line.textContent=new Date(e.t*1000).toLocaleTimeString()+'  '+e.text;log.appendChild(line)});
 if(d.events.length){log.scrollTop=log.scrollHeight}
 if(d.request.status!==status){location.reload()}}).catch(function(){})}
setInterval(tick,2000)})();
</script>
"""


def e(text) -> str:
    return html.escape(str(text if text is not None else ""))


def chip(status: str) -> str:
    return f'<span class="chip {TONE.get(status, "")}">{e(LABELS.get(status, status))}</span>'


def page(title: str, body: str) -> bytes:
    return (f"<!doctype html><html lang=en><head><meta charset=utf-8><meta name=viewport "
            f"content='width=device-width,initial-scale=1'><title>{e(title)} · Software Factory</title>"
            f"<style>{CSS}</style></head><body><header><a href='/'>Software Factory</a>"
            f"<span>self-hosted · v{e(__version__)}</span></header><main>{body}</main></body></html>").encode()


class App:
    def __init__(self, data: Path, source: Path | None = None, settings: Settings | None = None, slack_post=None,
                 slack_post_url=None, background: bool = True):
        self.store = Store(data / "factory.db")
        self.spaces = Workspaces(data / "workspaces", source)
        self.runner = Runner(self.store, self.spaces)
        self.settings = settings or Settings()
        self.slack = Slack(self, self.settings, post=slack_post, post_url=slack_post_url, background=background)

    # ---------------------------------------------------------------- pages

    def home(self) -> bytes:
        rows = "".join(
            f"<tr><td><a href='/requests/{r['id']}'>#{r['id']} {e(r['title'])}</a>"
            f"<div class=muted>{e(r['requester'] or 'someone')} · {e(r['source'])}</div></td><td>{chip(r['status'])}</td></tr>"
            for r in self.store.all()) or "<tr><td class=muted colspan=2>No requests yet.</td></tr>"
        mode = ("Demo mode: scripted agents on a sample project, no model key and no cost."
                if self.spaces.demo else f"Project: {e(self.spaces.source)}")
        return page("Requests", f"""
<div class=card><h1>What should we build?</h1><p class=sub>Describe it in plain words. The factory writes a plan,
you approve it, and agents build and test it. {mode}</p>
<form method=post action=/requests><label for=title>Title</label><input id=title name=title required maxlength=200
placeholder="Expense tracker totals"><label for=body>What it should do</label><textarea id=body name=body required
placeholder="Show totals for each category, entries between two days, and the largest categories."></textarea>
<label for=who>Your name</label><input id=who name=requester maxlength=100 placeholder="Optional">
<p><button>Send request</button></p></form></div>
<div class=card><h2>Requests</h2><table><tr><th>Request</th><th>Status</th></tr>{rows}</table></div>""")

    def detail(self, rid: int) -> bytes | None:
        r = self.store.get(rid)
        if not r:
            return None
        events = self.store.events(rid)
        log = "".join(f"<div>{e(_clock(x['t']))}  {e(x['text'])}</div>" for x in events if x["kind"] != "trace")
        parts = [f"""<div class=card><div class=row><h1>#{r['id']} {e(r['title'])}</h1>{chip(r['status'])}</div>
<p class=sub>From {e(r['requester'] or 'someone')} via {e(r['source'])}.{(' ' + e(r['note'])) if r['note'] else ''}</p>
<div>{e(r['body'])}</div></div>"""]
        repo = Path(r["workspace"]) if r["workspace"] else None
        feats = F.load(repo) if repo and (repo / F.FILE).exists() else []
        if feats and r["status"] in ("plan_ready", "approved", "building", "done", "needs_attention", "rejected"):
            parts.append(self._plan(r, feats))
        if repo and r["status"] in ("building", "done", "needs_attention"):
            parts.append(self._harness(rid, repo))
        parts.append(f"<div class=card><h2>Activity</h2><div class=log id=log>{log}</div></div>")
        last = events[-1]["id"] if events else 0
        live = POLL % (rid, last, json.dumps(r["status"])) if r["status"] in ("new", "planning", "approved", "building") else ""
        return page(r["title"], "".join(parts) + live)

    def _plan(self, r: dict, feats: list[F.Feature]) -> str:
        rows = "".join(
            f"<tr><td>{e(f.id)}</td><td><b>{e(f.description)}</b><ul class=sig>"
            + "".join(f"<li>{e(s)}</li>" for s in f.steps) + "</ul></td></tr>" for f in feats)
        act = ""
        if r["status"] == "plan_ready":
            act = f"""<form method=post action=/requests/{r['id']}/decide class=row style="margin-top:14px">
<input name=who placeholder="Your name" style="max-width:220px"><input name=note placeholder="Note (optional)"
style="max-width:320px"><button name=decision value=approve>Approve and build</button>
<button class=ghost name=decision value=reject>Reject</button></form>"""
        elif r["decided_by"]:
            act = f"<p class=muted>{'Approved' if r['status'] != 'rejected' else 'Rejected'} by {e(r['decided_by'])}.</p>"
        return (f"<div class=card><h2>The plan: {len(feats)} features</h2><p class=sub>Each feature is done only when "
                f"its rules below hold and its tests pass.</p><table><tr><th>Id</th><th>Feature and done rules</th></tr>"
                f"{rows}</table>{act}</div>")

    def _harness(self, rid: int, repo: Path) -> str:
        h = report(repo)
        cards = []
        for f in h["features"]:
            sig = "".join(f"<li class={'ok' if s['held'] else 'no'}>{'✓' if s['held'] else '✗'} {e(s['name'])} "
                          f"(+{s['points']}): <span class=muted>{e(s['detail'])}</span></li>" for s in f["signals"])
            tone = {"high": "good", "medium": "warn", "low": "bad"}[f["level"]]
            cards.append(f"<tr><td style='width:120px'><div class=score>{f['confidence']}</div>"
                         f"<span class='chip {tone}'>{f['level']} confidence</span></td><td><b>{e(f['id'])} "
                         f"{e(f['description'])}</b> <span class=muted>· {e(f['state'])}</span><ul class=sig>{sig}</ul></td></tr>")
        return (f"<div class=card><h2>Harness report</h2><p class=sub>Tested with <code>{e(h['test_command'])}</code>. "
                f"{h['gate_runs']} gate runs, {h['tool_calls']} tool calls checked, {h['blocked']} blocked, "
                f"{h['spend_usd']:.2f} USD across {h['agent_runs']} agent runs.</p><table>{''.join(cards)}</table></div>"
                + self._evidence(rid, h))

    def _evidence(self, rid: int, h: dict) -> str:
        screens = h.get("screens")
        if screens is None:
            return ""
        pics = "".join(
            f"<figure><a href='/requests/{rid}/evidence/screens/{e(p['file'])}'><img alt='{e(p['page'])}' "
            f"src='/requests/{rid}/evidence/screens/{e(p['file'])}'></a><figcaption><code>{e(p['page'])}</code>"
            f"</figcaption></figure>" for p in screens["pages"] if p["ok"])
        missed = screens["skipped"] or "; ".join(f"{p['page']}: {p['error']}" for p in screens["pages"] if not p["ok"])
        guide = (f"<p><a href='/requests/{rid}/guide'>Read the guide to what was built</a> · "
                 f"<a href='/requests/{rid}/evidence/GUIDE.md'>GUIDE.md</a></p>") if h.get("guide") else ""
        return (f"<div class=card><h2>Screenshots and guide</h2><p class=sub>The harness started the app and opened "
                f"each page in a headless browser.</p><div class=shots>{pics}</div>"
                + (f"<p class=muted>Not photographed: {e(missed)}</p>" if missed else "") + guide + "</div>")

    def guide_page(self, rid: int) -> bytes | None:
        r = self.store.get(rid)
        g = load_guide(Path(r["workspace"])) if r and r["workspace"] else None
        if not g:
            return None
        feats = "".join(
            f"<div class=card><div class=row><h2>{e(f['id'])}: {e(f['description'])}</h2>"
            f"<span class='chip {'good' if f['passes'] else 'warn'}'>{'Passes' if f['passes'] else 'Not passing yet'}"
            f"</span></div><p class=sub>Confidence {f['confidence']} of 100 ({e(f['level'])}).</p>"
            f"<b>How to check it</b><ul class=sig>{''.join(f'<li>{e(s)}</li>' for s in f['how_to_check'])}</ul>"
            + (f"<p class=muted>What the factory checked: {e('; '.join(f['evidence']))}.</p>" if f["evidence"] else "")
            + (f"<p class=no>What is still open: {e(f['open'])}</p>" if f["open"] else "") + "</div>"
            for f in g["features"])
        pics = "".join(f"<figure><img alt='{e(p['page'])}' src='/requests/{rid}/evidence/screens/{e(p['file'])}'>"
                       f"<figcaption><code>{e(p['page'])}</code></figcaption></figure>" for p in g["screens"])
        return page(f"Guide: {r['title']}", f"""<div class=card><h1>What was built</h1><p class=sub>The factory wrote
this guide from the plan, the test runs and the screenshots. No model wrote it.</p><p>{e(g['summary'])}</p>
<p><a href='/requests/{rid}'>Back to request #{rid}</a> · <a href='/requests/{rid}/evidence/GUIDE.md'>GUIDE.md</a></p></div>
{feats}<div class=card><h2>Screenshots</h2><div class=shots>{pics}</div>"""
            + (f"<p class=muted>Not photographed: {e(g['screens_note'])}</p>" if g["screens_note"] else "") + "</div>")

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
        return self.add_request(form.get("title", ""), form.get("body", ""), "web", form.get("requester", ""))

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
                try:
                    rid = app.new_request(self._form())
                except ValueError as err:
                    return self._send(400, page("Missing details", f"<p>{e(err)}</p><p><a href='/'>Back</a></p>"))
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
