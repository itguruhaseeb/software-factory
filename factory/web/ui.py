"""The look of the web app: one design system, the app shell and small building blocks.

Server-rendered HTML with no outside assets, so the app works offline and behind a firewall.
Standard library only. Every value that came from a person or an agent goes through e().
"""
from __future__ import annotations

import html
import time

from .. import __version__

LABELS = {
    "new": "New", "planning": "Planning", "plan_ready": "Plan ready for review", "approved": "Approved",
    "building": "Building", "done": "Done", "needs_attention": "Needs a person", "rejected": "Rejected",
    "failed": "Failed",
}
TONE = {"new": "info", "planning": "info", "plan_ready": "ask", "approved": "info", "building": "info",
        "done": "good", "needs_attention": "warn", "failed": "bad", "rejected": "muted"}
ACTIVE = ("new", "planning", "approved", "building")
SOURCES = {"web": "Web", "slack": "Slack", "api": "API", "ticket": "Ticket", "meeting notes": "Meeting notes"}

CSS = """
td form.row{flex-wrap:nowrap}

.me+.foot{margin-top:0}.me{display:flex;align-items:center;gap:10px;margin:auto 0 8px;padding:10px;border-radius:10px;background:#ffffff0d}
.me .av2{width:30px;height:30px;border-radius:50%;background:#6366f1;color:#fff;display:grid;place-items:center;font-weight:600;flex:none}
.me .t{color:#e2e8f0;font-size:13px;font-weight:600}.me .r{color:#94a3b8;font-size:11px}
.me form{margin-left:auto}.me .out{background:none;border:0;color:#94a3b8;font-size:12px;cursor:pointer;padding:4px}
.me .out:hover{color:#fff}
body.auth{background:linear-gradient(160deg,#0f172a,#1e1b4b);min-height:100vh;display:grid;place-items:center;padding:24px}
.authbox{background:#fff;border-radius:16px;padding:32px;width:100%;max-width:400px;box-shadow:0 20px 50px #0006}
.logo2{display:flex;align-items:center;gap:10px;font-weight:700;font-size:17px;margin-bottom:22px}
.logo2 i{font-style:normal;width:32px;height:32px;border-radius:8px;background:linear-gradient(135deg,#6366f1,#06b6d4);color:#fff;display:grid;place-items:center}
.authbox h1{font-size:20px;margin:0 0 6px}.authbox label{display:block;margin:14px 0 6px;font-weight:500;font-size:13px}
.authbox input{width:100%}.authbox .btn{width:100%;justify-content:center;margin-top:18px}
.banner{display:flex;gap:12px;align-items:center;background:#fffbeb;border:1px solid #fde68a;color:#92400e;border-radius:12px;padding:12px 16px;margin-bottom:16px;font-size:14px}
.banner a{font-weight:600;color:#92400e}

:root{--bg:#f6f7f9;--panel:#fff;--ink:#0f172a;--ink2:#475569;--ink3:#94a3b8;--line:#e2e8f0;--line2:#f1f5f9;
--brand:#4f46e5;--brand2:#eef2ff;--good:#15803d;--good2:#dcfce7;--warn:#b45309;--warn2:#fef3c7;--bad:#b91c1c;--bad2:#fee2e2;
--info:#1d4ed8;--info2:#dbeafe;--ask:#7c3aed;--ask2:#ede9fe;--side:#0f172a;--side2:#1e293b;--sideink:#cbd5e1;
--r:12px;--sh:0 1px 2px rgba(15,23,42,.06),0 1px 3px rgba(15,23,42,.04)}
*{box-sizing:border-box}html,body{margin:0}body{font:14.5px/1.55 Inter,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;
color:var(--ink);background:var(--bg);-webkit-font-smoothing:antialiased}
a{color:var(--brand);text-decoration:none}a:hover{text-decoration:underline}
.app{display:grid;grid-template-columns:232px 1fr;min-height:100vh;background:linear-gradient(90deg,var(--side) 232px,var(--bg) 232px)}
.side{background:var(--side);color:var(--sideink);padding:18px 12px;position:sticky;top:0;height:100vh;display:flex;flex-direction:column}
.logo{display:flex;align-items:center;gap:10px;color:#fff;font-weight:700;font-size:15px;padding:4px 10px 18px}
.logo i{width:30px;height:30px;border-radius:8px;background:linear-gradient(135deg,#6366f1,#22d3ee);display:grid;place-items:center;
font-style:normal;font-size:15px}
.nav a{display:flex;align-items:center;gap:10px;color:var(--sideink);padding:8px 10px;border-radius:8px;font-weight:500;margin:1px 0}
.nav a:hover{background:var(--side2);text-decoration:none;color:#fff}.nav a.on{background:var(--side2);color:#fff}
.nav a .n{margin-left:auto;background:#6366f1;color:#fff;border-radius:99px;font-size:11px;padding:1px 7px;font-weight:600}
.nav .grp{font-size:11px;text-transform:uppercase;letter-spacing:.08em;color:#64748b;padding:16px 10px 6px}
.side .foot{margin-top:auto;font-size:12px;color:#64748b;padding:10px}
.ico{width:16px;height:16px;flex:none;opacity:.9}
.main{min-width:0}.top{display:flex;align-items:center;gap:14px;padding:18px 32px;border-bottom:1px solid var(--line);background:var(--panel)}
.top h1{font-size:19px;margin:0;font-weight:650;letter-spacing:-.01em}.top .sub{color:var(--ink2);font-size:13px}
.top .act{margin-left:auto;display:flex;gap:8px;align-items:center}
.wrap{padding:24px 32px 48px;max-width:1240px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:var(--r);box-shadow:var(--sh);padding:18px 20px;margin-bottom:16px}
.card h2{font-size:15px;margin:0 0 4px;font-weight:650}.card .lede{color:var(--ink2);margin:0 0 14px;font-size:13.5px}
.grid{display:grid;gap:16px}.grid>*{min-width:0}.g2{grid-template-columns:2fr 1fr}.g3{grid-template-columns:repeat(3,1fr)}
.g4{grid-template-columns:repeat(4,1fr)}.gauto{grid-template-columns:repeat(auto-fill,minmax(260px,1fr))}
.stat{padding:16px 18px}.stat .l{color:var(--ink2);font-size:12.5px;font-weight:500}.stat .v{font-size:28px;font-weight:700;
letter-spacing:-.02em;line-height:1.2;margin-top:4px}.stat .s{color:var(--ink3);font-size:12px}
.stat a{color:inherit}.stat.hl{border-color:#c7d2fe;background:linear-gradient(180deg,#fff, #f5f3ff)}
.btn{display:inline-flex;align-items:center;gap:6px;font:inherit;font-weight:600;font-size:13.5px;padding:8px 14px;border-radius:8px;
border:1px solid var(--brand);background:var(--brand);color:#fff;cursor:pointer;text-decoration:none!important;white-space:nowrap}
.btn:hover{filter:brightness(1.07)}.btn.ghost{background:#fff;color:var(--ink);border-color:var(--line)}
.btn.bad{background:#fff;color:var(--bad);border-color:#fecaca}.btn.lg{padding:10px 18px;font-size:14.5px}
.badge{display:inline-flex;align-items:center;gap:6px;padding:2px 10px;border-radius:99px;font-size:12px;font-weight:600;
background:var(--line2);color:var(--ink2);white-space:nowrap}.badge:before{content:"";width:6px;height:6px;border-radius:50%;background:currentColor}
.badge.good{background:var(--good2);color:var(--good)}.badge.warn{background:var(--warn2);color:var(--warn)}
.badge.bad{background:var(--bad2);color:var(--bad)}.badge.info{background:var(--info2);color:var(--info)}
.badge.ask{background:var(--ask2);color:var(--ask)}.badge.muted{background:var(--line2);color:var(--ink3)}
.badge.live:before{animation:pulse 1.4s infinite}@keyframes pulse{50%{opacity:.25}}
label{display:block;font-weight:600;font-size:13px;margin:14px 0 6px}.hint{color:var(--ink3);font-weight:400;font-size:12.5px}
input,textarea,select{width:100%;padding:10px 12px;border:1px solid var(--line);border-radius:8px;font:inherit;background:#fff;color:var(--ink)}
input:focus,textarea:focus{outline:2px solid #c7d2fe;border-color:#818cf8}textarea{min-height:150px;resize:vertical}
table{width:100%;border-collapse:collapse}th{text-align:left;font-size:12px;color:var(--ink3);font-weight:600;padding:8px 10px;
border-bottom:1px solid var(--line)}td{padding:12px 10px;border-bottom:1px solid var(--line2);vertical-align:middle}
tr:last-child td{border-bottom:0}tr.click:hover td{background:#fafbff}.muted{color:var(--ink2)}.small{font-size:12.5px}
.t{font-weight:600;color:var(--ink)}.row{display:flex;gap:10px;align-items:center;flex-wrap:wrap}.sp{flex:1}
.tabs{display:flex;gap:4px;border-bottom:1px solid var(--line);margin:-4px 0 14px}.tabs a{padding:8px 12px;color:var(--ink2);
font-weight:600;font-size:13px;border-bottom:2px solid transparent;margin-bottom:-1px}.tabs a.on{color:var(--brand);border-color:var(--brand)}
.tabs a:hover{text-decoration:none;color:var(--ink)}
.prog{height:6px;border-radius:99px;background:var(--line2);overflow:hidden;min-width:90px}.prog i{display:block;height:100%;
background:var(--good);border-radius:99px}
.steps{display:flex;gap:0;margin:2px 0 4px}.steps .s{flex:1;position:relative;text-align:center;font-size:12px;color:var(--ink3);font-weight:600}
.steps .s .d{width:26px;height:26px;border-radius:50%;margin:0 auto 6px;display:grid;place-items:center;background:#fff;
border:2px solid var(--line);position:relative;z-index:1;font-size:12px}
.steps .s:after{content:"";position:absolute;top:13px;left:calc(50% + 13px);right:calc(-50% + 13px);height:2px;background:var(--line)}
.steps .s:last-child:after{display:none}.steps .s.done{color:var(--ink2)}.steps .s.done .d{background:var(--good);border-color:var(--good);color:#fff}
.steps .s.done:after{background:var(--good)}.steps .s.now{color:var(--brand)}.steps .s.now .d{border-color:var(--brand);color:var(--brand);
box-shadow:0 0 0 4px var(--brand2)}.steps .s.stop .d{background:var(--bad);border-color:var(--bad);color:#fff}
.feat{border:1px solid var(--line);border-radius:10px;padding:14px 16px;margin-bottom:10px;background:#fff}
.feat .h{display:flex;gap:12px;align-items:center}.feat .id{font:600 11px ui-monospace,Menlo,monospace;color:var(--ink3);
background:var(--line2);border-radius:6px;padding:2px 6px}.feat .ti{font-weight:600;flex:1}
details summary{cursor:pointer;color:var(--ink2);font-size:13px;margin-top:8px;font-weight:500}details ul{margin:8px 0 0;padding-left:20px;color:var(--ink2);font-size:13px}
.ring{flex:none}.checks{list-style:none;margin:8px 0 0;padding:0;font-size:13px}.checks li{display:flex;gap:8px;padding:3px 0;color:var(--ink2)}
.checks b{font-weight:600;color:var(--ink)}.ok{color:var(--good)}.no{color:var(--bad)}
.tl{position:relative;margin:4px 0 0;padding:0 0 0 22px}.tl:before{content:"";position:absolute;left:6px;top:4px;bottom:4px;width:2px;background:var(--line)}
.tl .it{position:relative;padding:0 0 14px}.tl .it:before{content:"";position:absolute;left:-21px;top:5px;width:12px;height:12px;border-radius:50%;
background:#fff;border:2px solid var(--ink3)}.tl .it.good:before{border-color:var(--good);background:var(--good)}
.tl .it.bad:before{border-color:var(--bad);background:#fff}.tl .it.now:before{border-color:var(--brand);background:var(--brand)}
.tl .it .w{font-weight:600}.tl .it .x{color:var(--ink2);font-size:13px}
.shots{display:grid;grid-template-columns:repeat(auto-fill,minmax(280px,1fr));gap:14px}
figure{margin:0}figure img{width:100%;border:1px solid var(--line);border-radius:10px;display:block;box-shadow:var(--sh)}
figcaption{font-size:12px;color:var(--ink2);margin-top:6px}
.agent{display:flex;gap:12px;align-items:flex-start;padding:12px 0;border-bottom:1px solid var(--line2)}.agent:last-child{border-bottom:0}
.av{width:34px;height:34px;border-radius:9px;display:grid;place-items:center;font-weight:700;font-size:13px;flex:none;color:#fff}
.av.planner{background:#7c3aed}.av.builder{background:#2563eb}.av.inspector{background:#0d9488}.av.gate{background:#475569}
code,.mono{font:12.5px ui-monospace,SFMono-Regular,Menlo,monospace}.log{font:12px/1.6 ui-monospace,Menlo,monospace;background:#f8fafc;
border:1px solid var(--line);border-radius:8px;padding:10px 12px;max-height:280px;overflow:auto;white-space:pre-wrap;color:var(--ink2)}
.log .e{color:var(--bad)}.log .s{color:var(--ink)}
.empty{text-align:center;padding:36px 20px;color:var(--ink2)}.empty .big{font-size:30px;margin-bottom:6px}
.check{display:flex;gap:12px;padding:12px 0;border-bottom:1px solid var(--line2)}.check:last-child{border-bottom:0}
.check .m{width:22px;height:22px;border-radius:50%;flex:none;display:grid;place-items:center;font-size:12px;font-weight:700;
border:2px solid var(--line);color:var(--ink3);margin-top:1px}.check.done .m{background:var(--good);border-color:var(--good);color:#fff}
.check .w{font-weight:600}.check .x{color:var(--ink2);font-size:13px}
.kv{display:grid;grid-template-columns:auto 1fr;gap:6px 14px;font-size:13px}.kv dt{color:var(--ink3)}.kv dd{margin:0}
.banner{border-radius:var(--r);padding:16px 20px;margin-bottom:16px;display:flex;gap:14px;align-items:center;
background:linear-gradient(90deg,#eef2ff,#f5f3ff);border:1px solid #c7d2fe}.banner .t{font-size:15px}
.choice{display:grid;grid-template-columns:repeat(3,1fr);gap:10px;margin-top:4px}.choice label{margin:0;border:1px solid var(--line);
border-radius:10px;padding:12px;cursor:pointer;font-weight:600;background:#fff}.choice input{width:auto;margin-right:6px}
.choice span{display:block;color:var(--ink2);font-weight:400;font-size:12.5px;margin-top:2px}
.choice label:has(input:checked){border-color:var(--brand);box-shadow:0 0 0 3px var(--brand2)}
pre.copy{background:#0f172a;color:#e2e8f0;border-radius:8px;padding:12px 14px;overflow:auto;font-size:12.5px;margin:8px 0 0}
@media (max-width:900px){.app{grid-template-columns:1fr;background:var(--bg)}.side{position:static;height:auto;flex-direction:row;flex-wrap:wrap;gap:4px;padding:10px}
.side .foot,.nav .grp{display:none}.nav{display:flex;flex-wrap:wrap;gap:2px}.logo{padding:4px 8px}.g2,.g3,.g4{grid-template-columns:1fr}
.wrap{padding:16px}.top{padding:14px 16px}.choice{grid-template-columns:1fr}}
"""

ICONS = {  # 16px line icons, drawn here so the app needs nothing from outside
    "home": '<path d="M3 10.5 12 3l9 7.5V21h-6v-6H9v6H3z"/>',
    "list": '<path d="M8 6h13M8 12h13M8 18h13M3 6h.01M3 12h.01M3 18h.01"/>',
    "plus": '<path d="M12 5v14M5 12h14"/>',
    "bot": '<rect x="4" y="8" width="16" height="12" rx="3"/><path d="M12 4v4M9 14h.01M15 14h.01"/>',
    "plug": '<path d="M9 2v6M15 2v6M6 8h12v4a6 6 0 0 1-12 0zM12 18v4"/>',
    "flag": '<path d="M5 21V4h11l-1 4 1 4H5"/>',
    "gear": '<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z"/>',
    "doc": '<path d="M14 3H6v18h12V7zM14 3v4h4M9 13h6M9 17h6"/>',
    "user": '<circle cx="12" cy="8" r="4"/><path d="M4 21a8 8 0 0 1 16 0"/>',
}


def e(text) -> str:
    return html.escape(str(text if text is not None else ""))


def icon(name: str) -> str:
    return (f'<svg class="ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" '
            f'stroke-linecap="round" stroke-linejoin="round">{ICONS[name]}</svg>')


def badge(status: str) -> str:
    live = " live" if status in ACTIVE else ""
    return f'<span class="badge {TONE.get(status, "")}{live}">{e(LABELS.get(status, status))}</span>'


def ago(t: float) -> str:
    s = max(0, int(time.time() - t))
    if s < 60:
        return "just now"
    for size, unit in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if s >= size:
            n = s // size
            return f"{n} {unit}{'' if n == 1 else 's'} ago"
    return ""


def ring(score: int, level: str, size: int = 64) -> str:
    """A confidence ring: the share of the 100 points that held."""
    r, stroke = (size - 8) / 2, 7
    c = 2 * 3.14159 * r
    color = {"high": "#15803d", "medium": "#b45309", "low": "#b91c1c"}.get(level, "#64748b")
    return (f'<svg class="ring" width="{size}" height="{size}" viewBox="0 0 {size} {size}" role="img" '
            f'aria-label="confidence {score} of 100"><circle cx="{size/2}" cy="{size/2}" r="{r}" fill="none" '
            f'stroke="#e2e8f0" stroke-width="{stroke}"/><circle cx="{size/2}" cy="{size/2}" r="{r}" fill="none" '
            f'stroke="{color}" stroke-width="{stroke}" stroke-linecap="round" stroke-dasharray="{c * score / 100:.1f} {c:.1f}" '
            f'transform="rotate(-90 {size/2} {size/2})"/><text x="50%" y="54%" text-anchor="middle" dominant-baseline="middle" '
            f'font-size="{size * .28:.0f}" font-weight="700" fill="#0f172a">{score}</text></svg>')


def progress(done: int, total: int) -> str:
    pct = round(100 * done / total) if total else 0
    return f'<div class="row" style="gap:8px;flex-wrap:nowrap"><div class="prog"><i style="width:{pct}%"></i></div>' \
           f'<span class="small muted">{done}/{total}</span></div>'


STAGES = ["Request", "Plan", "Approval", "Build", "Test and fix", "Report"]


def stepper(status: str, rounds: int = 0) -> str:
    """Where a request is in its life, as six steps a non-technical reader can follow."""
    at = {"new": 1, "planning": 1, "plan_ready": 2, "approved": 3, "building": 3 if rounds <= 1 else 4,
          "done": 6, "needs_attention": 5, "rejected": 2, "failed": 1}.get(status, 0)
    stop = status in ("rejected", "failed", "needs_attention")
    out = []
    for i, name in enumerate(STAGES):
        cls = "done" if i < at or status == "done" else "stop" if (stop and i == at) else "now" if i == at else ""
        mark = "✓" if cls == "done" else "!" if cls == "stop" else str(i + 1)
        out.append(f'<div class="s {cls}"><div class="d">{mark}</div>{e(name)}</div>')
    return f'<div class="steps">{"".join(out)}</div>'


NAV = [("Overview", "/", "home"), ("Requests", "/requests", "list"), ("New request", "/requests/new", "plus"),
       ("Agents", "/agents", "bot")]
NAV2 = [("Integrations", "/integrations", "plug"), ("Get started", "/welcome", "flag"), ("Settings", "/settings", "gear")]


def shell(title: str, body: str, active: str = "", subtitle: str = "", actions: str = "",
          review_count: int = 0, mode: str = "", user: dict | None = None, banner: str = "") -> bytes:
    def link(label, href, ico):
        n = f'<span class="n">{review_count}</span>' if href == "/requests" and review_count else ""
        return f'<a href="{href}" class="{"on" if href == active else ""}">{icon(ico)}{e(label)}{n}</a>'
    nav = "".join(link(*x) for x in NAV) + '<div class="grp">Workspace</div>' + "".join(link(*x) for x in NAV2)
    sub = f'<div class="sub">{subtitle}</div>' if subtitle else ""
    return (f"<!doctype html><html lang=en><head><meta charset=utf-8><meta name=viewport "
            f"content='width=device-width,initial-scale=1'><title>{e(title)} · Software Factory</title>"
            f"<style>{CSS}</style></head><body><div class=app><aside class=side><div class=logo><i>⚙</i>Software Factory</div>"
            f"<nav class=nav>{nav}</nav>{_me(user)}<div class=foot>{e(mode)}<br>Self-hosted · v{e(__version__)}</div></aside>"
            f"<div class=main><div class=top><div><h1>{e(title)}</h1>{sub}</div><div class=act>{actions}</div></div>"
            f"<div class=wrap>{banner}{body}</div></div></div></body></html>").encode()


def _me(user: dict | None) -> str:
    if not user:
        return ""
    return (f'<div class=me><div class=av2>{e(user["name"][:1].upper())}</div><div><div class=t>{e(user["name"])}</div>'
            f'<div class=r>{e(user["role"].title())}</div></div><form method=post action=/logout><button title="Sign out" '
            f'class=out>Sign out</button></form></div>')


def bare(title: str, body: str) -> bytes:
    """A page with no sidebar, for signing in and first-run setup."""
    return (f"<!doctype html><html lang=en><head><meta charset=utf-8><meta name=viewport "
            f"content='width=device-width,initial-scale=1'><title>{e(title)} · Software Factory</title>"
            f"<style>{CSS}</style></head><body class=auth><div class=authbox><div class=logo2><i>⚙</i>Software Factory</div>"
            f"{body}<div class=\"small muted\" style=\"margin-top:18px;text-align:center\">Self-hosted · v{e(__version__)}</div>"
            f"</div></body></html>").encode()


def empty(big: str, title: str, text: str, action: str = "") -> str:
    return f'<div class=empty><div class=big>{big}</div><div class=t>{e(title)}</div><p>{text}</p>{action}</div>'
