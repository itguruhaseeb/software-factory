"""The pages of the web app. Each function takes the App and returns the page as bytes."""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from urllib.parse import quote

from .. import features as F
from ..evidence import load_guide
from ..report import _jsonl
from .harness import report
from .jobs import workspace_config
from .auth import ROLES
from .ui import (ACTIVE, bare, LABELS, SOURCES, ago, badge, e, empty, icon, progress, ring, shell, stepper)

ROLE_LABEL = {"planner": "Planner", "builder": "Builder", "inspector": "Inspector", "gate": "Gate"}


# ---------------------------------------------------------------- data the pages share

def workspace(r: dict) -> Path | None:
    return Path(r["workspace"]) if r.get("workspace") else None


def features_of(r: dict) -> list[F.Feature]:
    repo = workspace(r)
    return F.load(repo) if repo and (repo / F.FILE).exists() else []


def summary(r: dict) -> dict:
    """Progress and confidence for one request, from its workspace."""
    feats = features_of(r)
    out = {"total": len(feats), "passing": sum(f.passes for f in feats), "confidence": None}
    if feats and r["status"] in ("done", "needs_attention"):
        try:
            h = report(workspace(r), workspace_config(workspace(r)))
            scores = [f["confidence"] for f in h["features"]]
            out["confidence"] = round(sum(scores) / len(scores)) if scores else None
        except Exception:   # a damaged workspace must not break the list
            pass
    return out


def rounds(events: list[dict]) -> list[dict]:
    """The build rounds and what each one found: the fix loop, read from the activity log."""
    out: list[dict] = []
    for ev in events:
        m = re.match(r"Build round (\d+)", ev["text"]) if ev["kind"] == "step" else None
        if m:
            out.append({"n": int(m[1]), "results": [], "t": ev["t"]})
            continue
        m = re.match(r"(PASS|FAIL) (\S+): (.*)", ev["text"]) if ev["kind"] == "log" and out else None
        if m:
            out[-1]["results"].append({"ok": m[1] == "PASS", "id": m[2], "why": m[3]})
    return out


def agents(repo: Path | None, limit: int = 400) -> list[dict]:
    """One line per agent run (role and feature): how many tool calls, how many blocked, the last action."""
    if not repo:
        return []
    groups: dict[tuple, dict] = {}
    for a in _jsonl(repo / ".factory" / "audit.jsonl")[-limit:]:
        key = (a.get("role", "?"), a.get("feature", "?"))
        g = groups.setdefault(key, {"role": key[0], "feature": key[1], "calls": 0, "blocked": 0, "last": "", "t": ""})
        g["calls"] += 1
        g["blocked"] += bool(a.get("blocked"))
        g["last"] = _action(a)
        g["t"] = a.get("t", "")
    return list(groups.values())


def _action(a: dict) -> str:
    what = a.get("command") or a.get("file") or ""
    verb = {"Read": "Read", "Write": "Wrote", "Edit": "Edited", "Bash": "Ran", "Grep": "Searched", "Glob": "Listed"}
    text = f"{verb.get(a.get('tool', ''), a.get('tool', ''))} {what}".strip()
    return ("Blocked: " if a.get("blocked") else "") + text[:140]


def _count(app, statuses) -> int:
    return sum(r["status"] in statuses for r in app.store.all())


def _mode(app) -> str:
    return "Demo mode" if app.spaces.demo else "Project: " + Path(str(app.spaces.source)).name


def _shell(app, title: str, body: str, active: str, subtitle: str = "", actions: str = "") -> bytes:
    banner = ""
    if not app.users.any():
        banner = ('<div class=banner>⚠ <div>Sign-in is off: anyone who can open this page can send and approve requests. '
                  '<a href="/setup">Create the admin account</a> to turn it on.</div></div>')
    return shell(title, body, active, subtitle, actions, review_count=_count(app, ("plan_ready",)), mode=_mode(app),
                 user=app.user(), banner=banner)


def _who(r: dict) -> str:
    return f"{e(r['requester'] or 'Someone')} · {e(SOURCES.get(r['source'], r['source']))}"


NEW = f'<a class="btn" href="/requests/new">{icon("plus")}New request</a>'


# ---------------------------------------------------------------- overview

def overview(app) -> bytes:
    rows = app.store.all()
    by = {s: [r for r in rows if r["status"] == s] for s in LABELS}
    week = time.time() - 7 * 86400
    done_week = [r for r in by["done"] if r["updated"] >= week]
    scores = [s for s in (summary(r)["confidence"] for r in by["done"][:20]) if s is not None]
    calls = blocked = 0
    for r in rows[:30]:
        for g in agents(workspace(r)):
            calls, blocked = calls + g["calls"], blocked + g["blocked"]
    review = by["plan_ready"]
    stats = "".join([
        _stat("Waiting for your review", len(review), "plans to approve or reject", "/requests?view=review", bool(review)),
        _stat("In progress", sum(len(by[s]) for s in ACTIVE), "planning or building now", "/requests?view=active"),
        _stat("Done this week", len(done_week), f"{len(by['done'])} done in total", "/requests?view=done"),
        _stat("Average confidence", f"{round(sum(scores) / len(scores))}" if scores else "–",
              "across finished requests, out of 100", "/requests?view=done"),
    ])
    parts = [f'<div class="grid g4">{stats}</div>']
    if not rows:
        parts.append(_welcome_banner(app))
    left = []
    if review:
        items = "".join(
            f'<tr class=click><td><a class=t href="/requests/{r["id"]}">{e(r["title"])}</a><div class="small muted">{_who(r)} · '
            f'{ago(r["updated"])}</div></td><td>{summary(r)["total"]} features</td><td style="text-align:right">'
            f'<a class="btn" href="/requests/{r["id"]}">Review plan</a></td></tr>' for r in review[:6])
        left.append(f'<div class=card><h2>Needs your review</h2><p class=lede>Nothing is built until someone approves '
                    f'the plan.</p><table>{items}</table></div>')
    active = [r for r in rows if r["status"] in ACTIVE]
    if active:
        items = "".join(
            f'<tr class=click><td><a class=t href="/requests/{r["id"]}">{e(r["title"])}</a><div class="small muted">{_who(r)}'
            f'</div></td><td>{badge(r["status"])}</td><td style="width:170px">{progress(s["passing"], s["total"])}</td></tr>'
            for r, s in ((r, summary(r)) for r in active[:8]))
        left.append(f'<div class=card><h2>In progress</h2><p class=lede>Agents are working on these now.</p><table>{items}</table></div>')
    finished = [r for r in rows if r["status"] in ("done", "needs_attention")][:8]
    if finished:
        items = "".join(
            f'<tr class=click><td><a class=t href="/requests/{r["id"]}">{e(r["title"])}</a><div class="small muted">{_who(r)} · '
            f'{ago(r["updated"])}</div></td><td>{badge(r["status"])}</td><td style="width:70px">'
            + (ring(s["confidence"], _level(s["confidence"]), 44) if s["confidence"] is not None else "") + "</td></tr>"
            for r, s in ((r, summary(r)) for r in finished))
        left.append(f'<div class=card><h2>Recently finished</h2><p class=lede>Open one for its test report, screenshots and '
                    f'guide.</p><table>{items}</table></div>')
    if rows and not left:
        left.append(f'<div class=card>{empty("✓", "All caught up", "Nothing waits for you right now.", NEW)}</div>')
    side = [_checklist_card(app, compact=True),
            f'<div class="card"><h2>The guard</h2><p class=lede>Every tool call an agent makes is checked first.</p>'
            f'<div class="grid g2" style="grid-template-columns:1fr 1fr"><div><div class="small muted">Checked</div>'
            f'<div style="font-size:22px;font-weight:700">{calls}</div></div><div><div class="small muted">Blocked</div>'
            f'<div style="font-size:22px;font-weight:700;color:var(--bad)">{blocked}</div></div></div>'
            f'<p class="small muted" style="margin:10px 0 0"><a href="/agents">See what the agents did →</a></p></div>']
    if left or side:
        parts.append(f'<div class="grid g2"><div>{"".join(left)}</div><div>{"".join(side)}</div></div>')
    return _shell(app, "Overview", "".join(parts), "/", _mode(app) + ". Requests come in, a person approves the plan, "
                  "agents build and test it.", NEW)


def _stat(label, value, sub, href, hl=False) -> str:
    return (f'<a href="{href}" style="text-decoration:none"><div class="card stat{" hl" if hl else ""}"><div class=l>{e(label)}</div>'
            f'<div class=v>{e(value)}</div><div class=s>{e(sub)}</div></div></a>')


def _level(score: int) -> str:
    return "high" if score >= 85 else "medium" if score >= 60 else "low"


def _welcome_banner(app) -> str:
    text = ("Send a first request to see the whole flow. In demo mode, scripted agents build a sample project "
            "with no model key and no cost.") if app.spaces.demo else "Send a first request to your project."
    return (f'<div class=banner><div style="font-size:26px">👋</div><div class=sp><div class=t>Welcome to Software Factory'
            f'</div><div class="muted small">{text}</div></div><a class="btn ghost" href="/welcome">Setup checklist</a>{NEW}</div>')


# ---------------------------------------------------------------- requests

VIEWS = [("all", "All", None), ("review", "Needs review", ("plan_ready",)), ("active", "In progress", ACTIVE),
         ("done", "Done", ("done",)), ("attention", "Needs a person", ("needs_attention", "failed")),
         ("rejected", "Rejected", ("rejected",))]


def requests_list(app, view: str = "all") -> bytes:
    rows = app.store.all()
    pick = dict((k, s) for k, _, s in VIEWS).get(view)
    shown = [r for r in rows if pick is None or r["status"] in pick]
    tabs = "".join(f'<a href="/requests?view={k}" class="{"on" if k == view else ""}">{e(label)} '
                   f'<span class="muted">{sum(1 for r in rows if s is None or r["status"] in s)}</span></a>'
                   for k, label, s in VIEWS)
    if shown:
        body = "".join(
            f'<tr class=click><td><a class=t href="/requests/{r["id"]}">{e(r["title"])}</a><div class="small muted">#{r["id"]} · '
            f'{_who(r)}</div></td><td>{badge(r["status"])}</td><td style="width:160px">'
            + (progress(s["passing"], s["total"]) if s["total"] else '<span class="small muted">–</span>') + '</td><td style="width:64px">'
            + (ring(s["confidence"], _level(s["confidence"]), 40) if s["confidence"] is not None else "")
            + f'</td><td class="small muted" style="width:120px">{ago(r["updated"])}</td></tr>'
            for r, s in ((r, summary(r)) for r in shown))
        table = (f'<table><tr><th>Request</th><th>Status</th><th>Features passing</th><th>Confidence</th><th>Updated</th></tr>'
                 f'{body}</table>')
    else:
        table = empty("📭", "No requests here yet", "New requests come from this app, Slack, tickets and meeting notes.", NEW)
    return _shell(app, "Requests", f'<div class=card><div class=tabs>{tabs}</div>{table}</div>', "/requests",
                  "Every request, from intake to the final report.", NEW)


KINDS = [("web", "Describe it", "A few sentences in plain words."),
         ("ticket", "Paste a ticket", "From Jira, Linear or any tracker."),
         ("meeting notes", "Paste meeting notes", "The decisions and asks from a meeting.")]


def new_request(app, error: str = "", form: dict | None = None) -> bytes:
    form = form or {}
    me = app.user()
    name_field = "" if me else (f'<label for=who>Your name <span class=hint>· optional</span></label><input id=who '
                                f'name=requester maxlength=100 value="{e(form.get("requester", ""))}">')
    kind = form.get("kind", "web")
    choice = "".join(f'<label><input type=radio name=kind value="{e(k)}"{" checked" if k == kind else ""}>{e(t)}<span>{e(s)}</span></label>'
                     for k, t, s in KINDS)
    err = f'<div class="banner" style="background:var(--bad2);border-color:#fecaca">{e(error)}</div>' if error else ""
    body = f"""{err}<div class="grid g2"><div class=card><h2>What should we build?</h2><p class=lede>Describe it in plain words.
The factory writes a plan, a person approves it, and agents build and test it.</p>
<form method=post action=/requests><label>Where is it from?</label><div class=choice>{choice}</div>
<label for=title>Title</label><input id=title name=title required maxlength=200 value="{e(form.get('title', ''))}"
placeholder="Expense tracker totals"><label for=body>What it should do <span class=hint>· or paste the ticket or the notes</span></label>
<textarea id=body name=body required placeholder="Show totals for each category, entries between two days, and the largest categories.">{e(form.get('body', ''))}</textarea>
{name_field}
<p style="margin:18px 0 0"><button class="btn lg">Send request</button></p></form></div>
<div><div class=card><h2>What makes a good request</h2><ul class="small muted" style="padding-left:18px;margin:8px 0 0">
<li>Say who uses it and what they need to see or do.</li><li>Name the edge cases you care about, such as empty lists or dates.</li>
<li>Say what done looks like. The planner turns each line into a rule a tester can check.</li></ul></div>
<div class=card><h2>Other ways in</h2><p class=lede>People can also send requests from Slack with <code>/factory</code>,
and tools can send tickets and meeting notes to the API.</p><a class="btn ghost" href="/integrations">{icon("plug")}Integrations</a></div></div></div>"""
    return _shell(app, "New request", body, "/requests/new", "Nothing is built until someone approves the plan.")


# ---------------------------------------------------------------- one request

def detail(app, rid: int) -> bytes | None:
    r = app.store.get(rid)
    if not r:
        return None
    events = app.store.events(rid)
    feats = features_of(r)
    rs = rounds(events)
    repo = workspace(r)
    s = summary(r)
    head = (f'<div class=card><div class=row>{badge(r["status"])}<span class="small muted">#{r["id"]} · from {_who(r)} · '
            f'{ago(r["created"])}</span></div><div style="margin:14px 0 10px">{stepper(r["status"], len(rs))}</div>'
            + (f'<p class=muted style="margin:10px 0 0">{e(r["note"])}</p>' if r["note"] else "") + "</div>")
    main, side = [], []
    if r["status"] == "plan_ready":
        main.append(_approve(app, r, feats))
    elif feats:
        main.append(_plan(r, feats))
    if rs:
        main.append(_loop(rs, r["status"]))
    if repo and r["status"] in ("building", "done", "needs_attention"):
        main.append(_harness(rid, repo))
    side.append(f'<div class=card><h2>The request</h2><p style="white-space:pre-wrap;margin:6px 0 12px">{e(r["body"])}</p>'
                f'<dl class=kv><dt>From</dt><dd>{e(r["requester"] or "Someone")}</dd><dt>Came in by</dt><dd>'
                f'{e(SOURCES.get(r["source"], r["source"]))}</dd><dt>Sent</dt><dd>{ago(r["created"])}</dd>'
                + (f'<dt>Decided by</dt><dd>{e(r["decided_by"])}</dd>' if r["decided_by"] else "")
                + (f'<dt>Features</dt><dd>{s["passing"]} of {s["total"]} passing</dd>' if s["total"] else "") + "</dl></div>")
    ag = agents(repo)
    if ag:
        side.append(_agents_card(ag, r["status"] in ACTIVE, feats))
    log = "".join(f'<div class="{"e" if x["kind"] == "error" else "s" if x["kind"] == "step" else ""}">'
                  f'{e(_clock(x["t"]))}  {e(LABELS.get(x["text"], x["text"]) if x["kind"] == "status" else x["text"])}</div>'
                  for x in events if x["kind"] != "trace")
    side.append(f'<div class=card><h2>Activity</h2><div class=log id=log>{log}</div></div>')
    body = head + f'<div class="grid g2"><div>{"".join(main)}</div><div>{"".join(side)}</div></div>'
    last = events[-1]["id"] if events else 0
    live = POLL % (rid, last, json.dumps(r["status"])) if r["status"] in ACTIVE else ""
    actions = (f'<a class="btn ghost" href="/requests/{rid}/guide">{icon("doc")}Guide</a>'
               if repo and load_guide(repo) else "")
    return _shell(app, r["title"], body + live, "/requests", f"Request #{rid}", actions)


def _approve(app, r: dict, feats) -> str:
    user = app.user()
    if user and not app.can_decide():
        form = (f'<div class=banner style="margin:14px 0 0">Waiting for an approver. You can read the plan; an approver or '
                f'an admin decides.</div>')
    else:
        who = "" if user else '<input name=who placeholder="Your name">'
        cols = "1fr 2fr" if who else "1fr"
        form = (f'<form method=post action=/requests/{r["id"]}/decide><div class="grid" style="grid-template-columns:{cols};gap:10px">'
                f'{who}<input name=note placeholder="Note for the team (optional)"></div>'
                f'<div class=row style="margin-top:12px"><button class="btn lg" name=decision value=approve>Approve and build</button>'
                f'<button class="btn bad" name=decision value=reject>Reject</button><span class="small muted">Approving starts '
                f'the agents. Rejecting keeps the request for the record.</span></div></form>')
    return (f'<div class=card style="border-color:#c4b5fd;box-shadow:0 0 0 3px #ede9fe"><h2>The plan: {len(feats)} features. '
            f'Plan ready for review</h2><p class=lede>Read what will be built. Each feature is done only when its rules hold '
            f'and its tests pass. Nothing is built until it is approved.</p>{_features(feats, show_state=False)}{form}</div>')


def _plan(r: dict, feats) -> str:
    who = f" Approved by {e(r['decided_by'])}." if r["decided_by"] and r["status"] != "rejected" else \
        f" Rejected by {e(r['decided_by'])}." if r["decided_by"] else ""
    return (f'<div class=card><h2>The plan: {len(feats)} features</h2><p class=lede>Each feature is done only when its rules '
            f'hold and its tests pass.{who}</p>{_features(feats, show_state=r["status"] not in ("rejected",))}</div>')


def _features(feats, show_state: bool) -> str:
    out = []
    for f in feats:
        state = ""
        if show_state:
            state = '<span class="badge good">Passing</span>' if f.passes else \
                f'<span class="badge info">Try {f.tries}</span>' if f.tries else '<span class="badge muted">Waiting</span>'
        rules = "".join(f"<li>{e(x)}</li>" for x in f.steps)
        out.append(f'<div class=feat><div class=h><span class=id>{e(f.id)}</span><span class=ti>{e(f.description)}</span>{state}</div>'
                   f'<details><summary>How it will be checked ({len(f.steps)} rules)</summary><ul>{rules}</ul></details></div>')
    return "".join(out)


def _loop(rs: list[dict], status: str) -> str:
    items = []
    for rd in rs:
        fails = [x for x in rd["results"] if not x["ok"]]
        oks = [x for x in rd["results"] if x["ok"]]
        cls = "bad" if fails else "good" if rd["results"] else "now"
        lines = "".join(f'<div class=x><span class=ok>✓</span> {e(x["id"])} passed</div>' for x in oks)
        lines += "".join(f'<div class=x><span class=no>✗</span> {e(x["id"])}: {e(x["why"][:220])}</div>' for x in fails)
        if fails:
            lines += f'<div class="x small" style="margin-top:4px">Sent back to a builder with the reason.</div>'
        if not rd["results"]:
            lines = '<div class=x>Builders, the gate and the inspector are working.</div>'
        items.append(f'<div class="it {cls}"><div class=w>Round {rd["n"]}</div>{lines}</div>')
    note = "The harness tests every feature. A failure goes back to a builder with the reason, until it passes or runs out of tries."
    return f'<div class=card><h2>Build and fix loop</h2><p class=lede>{note}</p><div class=tl>{"".join(items)}</div></div>'


def _harness(rid: int, repo: Path) -> str:
    h = report(repo, workspace_config(repo))
    rows = []
    for f in h["features"]:
        checks = "".join(f'<li><span class="{"ok" if c["held"] else "no"}">{"✓" if c["held"] else "✗"}</span><span><b>{e(c["name"])}</b> '
                         f'(+{c["points"]}) {e(c["detail"])}</span></li>' for c in f["signals"])
        rows.append(f'<div class=feat><div class=h>{ring(f["confidence"], f["level"], 56)}<div style="flex:1"><div class=ti>'
                    f'{e(f["description"])}</div><div class="small muted"><span class=id>{e(f["id"])}</span> {e(f["level"])} '
                    f'confidence · {e(f["state"])}</div></div></div><details><summary>The checks behind the score</summary>'
                    f'<ul class=checks>{checks}</ul></details></div>')
    out = (f'<div class=card><h2>Harness report</h2><p class=lede>Tested with <code>{e(h["test_command"])}</code>: '
           f'{h["gate_runs"]} test runs, {h["tool_calls"]} agent actions checked, {h["blocked"]} blocked, '
           f'{h["spend_usd"]:.2f} USD across {h["agent_runs"]} agent runs. Every point of confidence comes from a recorded '
           f'check, not from a model.</p>{"".join(rows)}</div>')
    screens = h.get("screens")
    if screens is not None:
        pics = "".join(f'<figure><a href="/requests/{rid}/evidence/screens/{e(p["file"])}"><img alt="{e(p["page"])}" '
                       f'src="/requests/{rid}/evidence/screens/{e(p["file"])}"></a><figcaption><code>{e(p["page"])}</code>'
                       f'</figcaption></figure>' for p in screens["pages"] if p["ok"])
        missed = screens["skipped"] or "; ".join(f'{p["page"]}: {p["error"]}' for p in screens["pages"] if not p["ok"])
        guide = (f'<p style="margin:14px 0 0"><a class="btn ghost" href="/requests/{rid}/guide">{icon("doc")}Read the guide to what '
                 f'was built</a> <a class=small href="/requests/{rid}/evidence/GUIDE.md">GUIDE.md</a></p>') if h.get("guide") else ""
        out += (f'<div class=card><h2>Screenshots and guide</h2><p class=lede>The harness started the app and opened each page '
                f'in a headless browser.</p><div class=shots>{pics}</div>'
                + (f'<p class="small muted">Not photographed: {e(missed)}</p>' if missed else "") + guide + "</div>")
    return out


def _agents_card(ag: list[dict], live: bool, feats) -> str:
    names = {f.id: f.description for f in feats}
    rows = "".join(
        f'<div class=agent><div class="av {e(g["role"])}">{e(g["role"][:1].upper())}</div><div style="flex:1;min-width:0">'
        f'<div class=t>{e(ROLE_LABEL.get(g["role"], g["role"]))} <span class="small muted">· {e(names.get(g["feature"], g["feature"]))}'
        f'</span></div><div class="small muted" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">{e(g["last"])}</div>'
        f'<div class="small muted">{g["calls"]} actions' + (f' · <span class=no>{g["blocked"]} blocked</span>' if g["blocked"] else "")
        + "</div></div></div>" for g in ag[-8:])
    tag = '<span class="badge info live">Live</span>' if live else ""
    return f'<div class=card><div class=row><h2 style="margin:0">Agents</h2>{tag}</div><p class=lede style="margin-top:4px">Each agent works in its own copy of the code, under the guard.</p>{rows}</div>'


def _clock(t: float) -> str:
    return time.strftime("%H:%M:%S", time.localtime(t))


POLL = """
<script>
(function(){var id=%d,last=%d,status=%s;
function tick(){fetch('/api/requests/'+id+'?after='+last).then(function(r){return r.json()}).then(function(d){
 var log=document.getElementById('log');d.events.forEach(function(e){last=e.id;var line=document.createElement('div');
 line.textContent=new Date(e.t*1000).toLocaleTimeString()+'  '+e.text;log.appendChild(line)});
 if(d.events.length){log.scrollTop=log.scrollHeight}
 if(d.request.status!==status||d.events.some(function(e){return e.kind==='step'})){location.reload()}}).catch(function(){})}
setInterval(tick,2000)})();
</script>
"""


def guide_page(app, rid: int) -> bytes | None:
    r = app.store.get(rid)
    g = load_guide(workspace(r)) if r and r["workspace"] else None
    if not g:
        return None
    feats = "".join(
        f'<div class=card><div class=row><h2 style="margin:0">{e(f["description"])}</h2><span class=sp></span>'
        f'<span class="badge {"good" if f["passes"] else "warn"}">{"Passes" if f["passes"] else "Not passing yet"}</span></div>'
        f'<div class=row style="margin-top:10px">{ring(f["confidence"], f["level"], 52)}<div class="small muted">Confidence '
        f'{f["confidence"]} of 100 ({e(f["level"])}). <span class=id>{e(f["id"])}</span></div></div>'
        f'<p class=t style="margin:12px 0 0">How to check it</p><ul class="checks" style="list-style:disc;padding-left:20px">'
        + "".join(f'<li style="display:list-item">{e(s)}</li>' for s in f["how_to_check"]) + "</ul>"
        + (f'<p class="small muted">What the factory checked: {e("; ".join(f["evidence"]))}.</p>' if f["evidence"] else "")
        + (f'<p class="small no">What is still open: {e(f["open"])}</p>' if f["open"] else "") + "</div>" for f in g["features"])
    pics = "".join(f'<figure><img alt="{e(p["page"])}" src="/requests/{rid}/evidence/screens/{e(p["file"])}">'
                   f'<figcaption><code>{e(p["page"])}</code></figcaption></figure>' for p in g["screens"])
    body = (f'<div class=card><h2>What was built</h2><p class=lede>The factory wrote this guide from the plan, the test runs and '
            f'the screenshots. No model wrote it.</p><p style="margin:0">{e(g["summary"])}</p></div>'
            + (f'<div class=card><h2>Screenshots</h2><div class=shots>{pics}</div></div>' if pics else "")
            + (f'<p class="small muted">Not photographed: {e(g["screens_note"])}</p>' if g["screens_note"] else "") + feats)
    actions = (f'<a class="btn ghost" href="/requests/{rid}">Back to the request</a>'
               f'<a class="btn ghost" href="/requests/{rid}/evidence/GUIDE.md">{icon("doc")}GUIDE.md</a>')
    return _shell(app, f"Guide: {r['title']}", body, "/requests", f"Request #{rid}", actions)


# ---------------------------------------------------------------- agents

def agents_page(app) -> bytes:
    rows = app.store.all()
    live, feed = [], []
    for r in rows[:40]:
        repo = workspace(r)
        if not repo:
            continue
        names = {f.id: f.description for f in features_of(r)}
        for a in _jsonl(repo / ".factory" / "audit.jsonl")[-60:]:
            feed.append((a.get("t", ""), r, a, names))
        if r["status"] in ACTIVE:
            live.append((r, agents(repo)))
    feed.sort(key=lambda x: x[0], reverse=True)
    cards = "".join(
        f'<div class=card><div class=row><a class=t href="/requests/{r["id"]}">{e(r["title"])}</a>{badge(r["status"])}</div>'
        + ("".join(f'<div class=agent><div class="av {e(g["role"])}">{e(g["role"][:1].upper())}</div><div><div class=t>'
                   f'{e(ROLE_LABEL.get(g["role"], g["role"]))} · {e(g["feature"])}</div><div class="small muted">{e(g["last"])}</div>'
                   f'</div></div>' for g in ag[-6:]) or '<p class="small muted">Starting up.</p>') + "</div>"
        for r, ag in live) or f'<div class=card>{empty("😴", "No agents running", "Agents start when a plan is approved.")}</div>'
    items = "".join(
        f'<tr><td class="small muted" style="width:150px">{e(str(t)[11:19] or "")}</td><td><span class="av {e(a.get("role"))}" '
        f'style="width:24px;height:24px;font-size:11px;display:inline-grid;border-radius:6px">{e(str(a.get("role", "?"))[:1].upper())}'
        f'</span></td><td>{e(ROLE_LABEL.get(a.get("role"), a.get("role")))}<div class="small muted">{e(a.get("feature"))} · '
        f'<a href="/requests/{r["id"]}">#{r["id"]}</a></div></td><td class="{"no" if a.get("blocked") else ""}" '
        f'style="word-break:break-word">{e(_action(a))}' + (f'<div class="small">{e(a.get("reason", ""))}</div>' if a.get("blocked") else "")
        + "</td></tr>" for t, r, a, names in feed[:30])
    blocked = [(t, r, a) for t, r, a, _ in feed if a.get("blocked")][:10]
    stopped = "".join(f'<div class=agent><div class="av {e(a.get("role"))}">{e(str(a.get("role", "?"))[:1].upper())}</div><div>'
                      f'<div class="t no">{e(_action(a)[len("Blocked: "):])}</div><div class="small muted">{e(a.get("reason", ""))} · '
                      f'{e(ROLE_LABEL.get(a.get("role"), a.get("role")))} on <a href="/requests/{r["id"]}">#{r["id"]}</a></div></div></div>'
                      for t, r, a in blocked)
    stopped = (f'<div class=card><h2>Stopped by the guard</h2><p class=lede>Actions the guard refused, with the reason the '
               f'agent was given.</p>{stopped}</div>') if stopped else ""
    log = (f'<div class=card><h2>Recent agent actions</h2><p class=lede>Every tool call is checked by the guard before it runs. '
           f'Blocked calls are in red.</p><table><tr><th>Time (UTC)</th><th></th><th>Agent</th><th>Action</th></tr>{items}</table></div>'
           if items else "")
    return _shell(app, "Agents", f'<div class="grid gauto">{cards}</div>{stopped}{log}', "/agents",
                  "Planner, builders, inspector and gate: what each one is doing.")


# ---------------------------------------------------------------- workspace pages

def integrations(app) -> bytes:
    st = app.settings
    base = st.base_url or "http://your-host:8420"
    slack_on, api_on = app.slack.enabled, bool(st.api_token)
    on = lambda flag: '<span class="badge good">Connected</span>' if flag else '<span class="badge muted">Not set up</span>'
    cards = [
        f'<div class=card><div class=row><h2 style="margin:0">Web app</h2><span class=sp></span><span class="badge good">On</span></div>'
        f'<p class=lede style="margin-top:6px">Anyone who can open this page can send a request.</p></div>',
        f'<div class=card><div class=row><h2 style="margin:0">Slack</h2><span class=sp></span>{on(slack_on)}</div>'
        f'<p class=lede style="margin-top:6px"><code>/factory</code> sends a request from any channel. The plan comes back with '
        f'Approve and Reject buttons, and the result is posted in the same thread.</p><dl class=kv><dt>Commands URL</dt><dd>'
        f'<code>{e(base)}/integrations/slack/commands</code></dd><dt>Actions URL</dt><dd><code>{e(base)}/integrations/slack/actions'
        f'</code></dd><dt>Approvers</dt><dd>{e(", ".join(sorted(st.slack_approvers)) or "anyone in the channel")}</dd></dl>'
        + ("" if slack_on else '<p class="small muted">Set <code>SLACK_SIGNING_SECRET</code> and <code>SLACK_BOT_TOKEN</code>, '
           'then restart. The Slack app manifest is in docs/integrations.md.</p>') + "</div>",
        f'<div class=card><div class=row><h2 style="margin:0">Tickets and meeting notes</h2><span class=sp></span>{on(api_on)}</div>'
        f'<p class=lede style="margin-top:6px">Jira, Linear, a meeting-notes tool or any script can send JSON.</p>'
        f'<pre class=copy>curl -X POST {e(base)}/api/requests \\\n  -H "Authorization: Bearer $FACTORY_API_TOKEN" \\\n'
        f'  -d \'{{"title":"Export to CSV","body":"...","source":"ticket"}}\'</pre>'
        + ("" if api_on else '<p class="small muted">Set <code>FACTORY_API_TOKEN</code>, then restart.</p>') + "</div>",
        '<div class=card><div class=row><h2 style="margin:0">Microsoft Teams</h2><span class=sp></span><span class="badge muted">Planned'
        '</span></div><p class=lede style="margin-top:6px">Same flow as Slack: send, approve, follow the build.</p></div>',
        '<div class=card><div class=row><h2 style="margin:0">WhatsApp</h2><span class=sp></span><span class="badge muted">Planned'
        '</span></div><p class=lede style="margin-top:6px">Send a request and approve the plan from a phone.</p></div>',
    ]
    return _shell(app, "Integrations", f'<div class="grid gauto">{"".join(cards)}</div>', "/integrations",
                  "Where requests come from and where results go.")


def checklist(app) -> list[dict]:
    rows = app.store.all()
    demo = app.spaces.demo
    cfg = None
    if not demo:
        try:
            from ..config import Config
            cfg = Config.load(Path(str(app.spaces.source)))
        except Exception:
            cfg = None
    return [
        {"done": True, "title": "Install Software Factory", "text": "It runs on your own machine or server. Nothing leaves it "
         "except calls to the model."},
        {"done": not demo, "title": "Connect your project", "text": "Start with <code>factory serve --project /path/to/repo</code>. "
         "Until then the app runs a sample project." if demo else f"Building in {e(Path(str(app.spaces.source)).name)}."},
        {"done": demo or bool(cfg and cfg.test_command), "title": "Tell it how to test", "text": "Set <code>test_command</code> in "
         "<code>factory.toml</code>. <code>factory doctor</code> checks it." if not demo else "The sample project has its tests set."},
        {"done": demo or bool(os.environ.get("ANTHROPIC_API_KEY")), "title": "Add a model key", "text": "Set "
         "<code>ANTHROPIC_API_KEY</code> for real agents. Demo mode needs none."},
        {"done": app.slack.enabled or bool(app.settings.api_token), "title": "Connect Slack or your ticket tool",
         "text": 'So people can send requests from where they work. <a href="/integrations">Integrations</a>'},
        {"done": bool(rows), "title": "Send a first request", "text": '<a href="/requests/new">Describe what to build</a>.'},
        {"done": any(r["decided_by"] for r in rows), "title": "Approve a plan", "text": "Read the plan and approve it. "
         "Agents start only after that."},
        {"done": any(r["status"] == "done" for r in rows), "title": "Read the report",
         "text": "Confidence for each feature, screenshots and a guide to what was built."},
    ]


def _checklist_card(app, compact: bool = False) -> str:
    items = checklist(app)
    done = sum(i["done"] for i in items)
    shown = [i for i in items if not i["done"]][:3] if compact else items
    rows = "".join(f'<div class="check{" done" if i["done"] else ""}"><div class=m>{"✓" if i["done"] else ""}</div><div>'
                   f'<div class=w>{e(i["title"])}</div><div class=x>{i["text"]}</div></div></div>' for i in shown)
    if compact and not shown:
        return ""
    more = '<p class="small" style="margin:8px 0 0"><a href="/welcome">See all steps →</a></p>' if compact else ""
    return (f'<div class=card><div class=row><h2 style="margin:0">Get started</h2><span class=sp></span>'
            f'<span class="small muted">{done} of {len(items)} done</span></div>{progress(done, len(items))}{rows}{more}</div>')


def welcome(app) -> bytes:
    flow = "".join(f'<div class=card style="margin:0"><div class=t>{i}. {e(t)}</div><p class="small muted" style="margin:6px 0 0">{e(x)}</p></div>'
                   for i, (t, x) in enumerate([
                       ("Request", "From this app, Slack, a ticket or meeting notes."),
                       ("Plan", "The planner writes features, each with rules a tester can check."),
                       ("Approval", "A person approves or rejects the plan. Nothing is built before."),
                       ("Build", "Builders work in parallel, each in its own copy of the code, under the guard."),
                       ("Test and fix", "The gate runs the tests and an inspector checks the rules. Failures go back to a builder."),
                       ("Report", "Confidence for each feature, screenshots of the app and a guide to what was built."),
                   ], 1))
    body = (f'<div class=card><h2>How it works</h2><p class=lede>Six steps, from a request in plain words to tested software.</p>'
            f'<div class="grid g3">{flow}</div></div>{_checklist_card(app)}')
    return _shell(app, "Get started", body, "/welcome", "Set up your factory and see the whole flow once.", NEW)


def settings_page(app) -> bytes:
    from ..config import Config
    try:
        cfg = Config.load(Path(str(app.spaces.source))) if not app.spaces.demo else None
        if app.spaces.demo:
            from ..demo import package_dir
            cfg = Config.load(package_dir() / "app")
        err = ""
    except Exception as ex:   # show the problem instead of a broken page
        cfg, err = None, str(ex)
    keys = [("test_command", "How the gate runs the tests"), ("gate_runs", "Test runs per check; every run must pass"),
            ("parallel_builders", "Builders at the same time"), ("max_tries", "Tries per feature before a person looks"),
            ("run_budget_usd", "Spend limit for one build, in USD"), ("builder_budget_usd", "Spend limit for one builder run"),
            ("model", "Model (empty uses the default)"), ("merge", "branch: leave a branch for review. local: merge."),
            ("app_command", "Starts the app for screenshots"), ("screenshot_pages", "Pages the harness photographs")]
    rows = "".join(f'<tr><td><code>{e(k)}</code><div class="small muted">{e(d)}</div></td><td class=mono>'
                   f'{e(getattr(cfg, k, "") if cfg else "")}</td></tr>' for k, d in keys)
    body = (f'<div class="grid g2"><div class=card><h2>Factory settings</h2><p class=lede>Read from <code>factory.toml</code> in '
            f'the project. Change them there and commit, so every change is reviewed. No agent can edit this file.</p>'
            + (f'<p class=no>{e(err)}</p>' if err else "") + f'<table>{rows}</table></div><div><div class=card><h2>This installation</h2>'
            f'<dl class=kv><dt>Mode</dt><dd>{e(_mode(app))}</dd><dt>Data folder</dt><dd class=mono>{e(app.store_path)}</dd>'
            f'<dt>Slack</dt><dd>{"On" if app.slack.enabled else "Off"}</dd><dt>API</dt><dd>{"On" if app.settings.api_token else "Off"}'
            f'</dd><dt>Single sign-on</dt><dd>{e(app.sso.settings.issuer) if app.sso else "Off"}</dd>'
            f'<dt>Password sign-in</dt><dd>{"On" if app.web.password_login else "Off"}</dd></dl></div><div class=card><h2>People and sign-in</h2><p class="small muted">' + (
            f'{len(app.users.all())} people can sign in. <a href="/settings/people">Manage people</a>' if app.users.any()
            else 'Sign-in is off. <a href="/setup">Create the admin account</a> on this machine to turn it on.')
            + f'</p></div><div class=card><h2>Help</h2><p class="small muted">Run <code>factory doctor</code> in the project to '
            f'check the setup. Docs: docs/web.md, docs/integrations.md, docs/deploy.md.</p></div></div></div>')
    return _shell(app, "Settings", body, "/settings", "How this factory builds and tests.")


# ---------------------------------------------------------------- sign-in and people

def _field(label, name, kind="text", value="", extra=""):
    return f'<label for={name}>{label}</label><input id={name} name={name} type={kind} value="{e(value)}" {extra}>'


def login(err: str = "", email: str = "", nxt: str = "/", sso_label: str = "", password: bool = True) -> bytes:
    """The sign-in page. With single sign-on set up, its button comes first. The password form can be off."""
    msg = f'<p class=no>{e(err)}</p>' if err else ""
    sso = (f'<a class="btn lg" href="/login/sso?next={quote(nxt, safe="/")}">'
           f'{e(sso_label)}</a>') if sso_label else ""
    form = (f'<form method=post action=/login><input type=hidden name=next value="{e(nxt)}">'
            + _field("Email", "email", "email", email, "required autocomplete=username" + ("" if sso else " autofocus"))
            + _field("Password", "password", "password", "", "required autocomplete=current-password")
            + '<button class="btn lg">Sign in</button></form>') if password else ""
    sep = '<p class="small muted" style="text-align:center;margin:16px 0 0">or sign in with your password</p>' \
        if sso and form else ""
    hint = "Use your company account." if sso else "Use the account your admin made for you."
    return bare("Sign in", f'<h1>Sign in</h1><p class="small muted">{hint}</p>{msg}{sso}{sep}{form}')


def setup(err: str = "", form: dict | None = None, local: bool = True) -> bytes:
    if not local:
        return bare("Set up", '<h1>Finish setup on the server</h1><p class="small muted">The first account can be made only '
                    'from the machine that runs the factory. Open this page there, at http://127.0.0.1 and the port it '
                    'runs on.</p>')
    form = form or {}
    msg = f'<p class=no>{e(err)}</p>' if err else ""
    return bare("Set up", f'<h1>Create the admin account</h1><p class="small muted">After this, everyone signs in, and only '
                f'approvers and admins can approve a plan. You add the rest of the team in Settings.</p>{msg}'
                f'<form method=post action=/setup>'
                + _field("Your name", "name", "text", form.get("name", ""), "required maxlength=100 autofocus")
                + _field("Email", "email", "email", form.get("email", ""), "required autocomplete=username")
                + _field("Password <span class=hint>· at least 10 characters</span>", "password", "password", "",
                         "required minlength=10 autocomplete=new-password")
                + '<button class="btn lg">Create account and sign in</button></form>')


def people(app, err: str = "", form: dict | None = None) -> bytes:
    form = form or {}
    me = app.user()
    how = lambda u: " and ".join(x for x, on in (("Password", u["has_password"]), ("Single sign-on", u["has_sso"])) if on) \
        or ("Single sign-on" if app.sso else "No sign-in yet")
    opts = lambda cur: "".join(f'<option value={k} {"selected" if k == cur else ""}>{v}</option>' for k, v in ROLES.items())
    rows = []
    for u in app.users.all():
        you = ' <span class="badge muted">You</span>' if me and u["id"] == me["id"] else ""
        rows.append(f'<tr><td><div class=t>{e(u["name"])}{you}</div><div class="small muted">{e(u["email"])}</div></td>'
                    f'<td class=small>{e(how(u))}</td>'
                    f'<td><form method=post action=/settings/people/{u["id"]} class=row><select name=role>{opts(u["role"])}'
                    f'</select><button class="btn ghost" name=action value=role>Save</button></form></td>'
                    f'<td><form method=post action=/settings/people/{u["id"]} class=row><input name=password type=password '
                    f'placeholder="New password" minlength=10 autocomplete=new-password><button class="btn ghost" name=action '
                    f'value=password>Set</button></form></td><td><form method=post action=/settings/people/{u["id"]}>'
                    f'<button class="btn bad" name=action value=remove>Remove</button></form></td></tr>')
    msg = f'<p class=no>{e(err)}</p>' if err else ""
    lede = ("They can sign in with single sign-on at once. A password is optional." if app.sso else
            "Give them the password by a channel you trust. They can sign in at once.")
    add = (f'<div class=card><h2>Add a person</h2><p class=lede>{lede}</p>{msg}<form method=post action=/settings/people><div class="grid" '
           f'style="grid-template-columns:1fr 1fr;gap:10px">'
           + "<div>" + _field("Name", "name", "text", form.get("name", ""), "required maxlength=100") + "</div>"
           + "<div>" + _field("Email", "email", "email", form.get("email", ""), "required") + "</div>"
           + "<div>" + (_field("Password <span class=hint>· leave empty for single sign-on only</span>", "password",
                               "password", "", "minlength=10 autocomplete=new-password") if app.sso else
                        _field("Password", "password", "password", "", "required minlength=10 autocomplete=new-password"))
           + "</div>"
           + f'<div><label for=role>Role</label><select id=role name=role>{opts(form.get("role", "requester"))}</select></div>'
           f'</div><button class="btn" style="margin-top:14px">Add</button></form></div>')
    roles = ('<div class=card><h2>What each role can do</h2><dl class=kv><dt>Requester</dt><dd>Sends requests and follows '
             'every request, plan and report.</dd><dt>Approver</dt><dd>Also approves or rejects plans. Nothing is built '
             'without this.</dd><dt>Admin</dt><dd>Also adds people and sets roles.</dd></dl></div>')
    body = (f'<div class=card><h2>People</h2><p class=lede>Everyone who can sign in. A change of role or password signs '
            f'that person out.</p><table><tr><th>Person</th><th>Signs in with</th><th>Role</th><th>Password</th><th></th></tr>{"".join(rows)}'
            f'</table></div><div class="grid g2">{add}{roles}</div>')
    return _shell(app, "People", body, "/settings", "Who can send, approve and manage.")
