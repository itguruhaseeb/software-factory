"""factory report: one HTML page with the state of the factory.

It reads only files the factory already writes: feature_list.json,
factory_state.json, progress.md, .factory/gate.jsonl, .factory/audit.jsonl and
.factory/last_run.json. The page is one file with no outside assets, so it can
be opened from disk, attached to a CI run or sent to a reviewer.
"""
from __future__ import annotations

import html
import json
import re
import time
from pathlib import Path

from .config import Config
from .state import LOG_FILE, RunState

STATES = [  # (state, label, mark, css class)
    ("passing", "Passing", "✓", "good"),
    ("in review", "In review", "●", "review"),
    ("queued", "Queued", "○", "queued"),
    ("blocked", "Waits for a person", "!", "critical"),
]

CSS = """
:root{color-scheme:light;--plane:#f9f9f9;--surface:#fff;--ink:#191919;--ink2:#666;--line:#e7e7e7;--ring:rgba(11,11,11,.10);
--good:#0aac23;--review:#257de0;--queued:#c2c2c2;--critical:#dc3c3d}
@media (prefers-color-scheme:dark){:root{color-scheme:dark;--plane:#0b0b0b;--surface:#191919;--ink:#efefef;--ink2:#9c9c9c;
--line:#303030;--ring:rgba(255,255,255,.10);--good:#0aac23;--review:#338ced;--queued:#474747;--critical:#dc3c3d}}
*{box-sizing:border-box}body{margin:0;background:var(--plane);color:var(--ink);font:15px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif}
main{max-width:1040px;margin:0 auto;padding:32px 20px 56px}h1{font-size:22px;margin:0}h2{font-size:15px;margin:36px 0 12px}
.sub{color:var(--ink2);margin:4px 0 0}.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:12px;margin-top:24px}
.tile,.card{background:var(--surface);border-radius:10px;box-shadow:0 0 0 1px var(--ring)}.tile{padding:14px 16px}
.tile .label{color:var(--ink2);font-size:13px}.tile .value{font-size:26px;font-weight:600;line-height:1.25}.tile .note{color:var(--ink2);font-size:12px}
.card{padding:16px}.bar{display:flex;gap:2px;height:8px;border-radius:99px;overflow:hidden;background:var(--surface)}
.bar span{display:block;height:8px}.bar span:first-child{border-radius:99px 0 0 99px}.bar span:last-child{border-radius:0 99px 99px 0}
.bar span:only-child{border-radius:99px}.legend{display:flex;flex-wrap:wrap;gap:6px 18px;margin-top:12px;font-size:13px;color:var(--ink2)}
.sw{display:inline-block;width:9px;height:9px;border-radius:3px;margin-right:6px}
.good{background:var(--good)}.review{background:var(--review)}.queued{background:var(--queued)}.critical{background:var(--critical)}
table{width:100%;border-collapse:collapse;font-size:14px}th{text-align:left;color:var(--ink2);font-weight:500;font-size:12px;padding:6px 10px;border-bottom:1px solid var(--line)}
td{padding:8px 10px;border-bottom:1px solid var(--line);vertical-align:top}tr:last-child td{border-bottom:0}.num{font-variant-numeric:tabular-nums;text-align:right;white-space:nowrap}
.chip{display:inline-flex;align-items:center;gap:6px;white-space:nowrap;font-size:13px}.chip i{font-style:normal;display:inline-flex;align-items:center;justify-content:center;
width:16px;height:16px;border-radius:50%;color:#fff;font-size:10px;font-weight:700}.chip i.queued{color:var(--ink)}
.why{color:var(--ink2);font-size:13px;margin-top:2px}code{font:12.5px ui-monospace,SFMono-Regular,Menlo,monospace;word-break:break-word}
.id code{white-space:nowrap;word-break:normal}.scroll{overflow-x:auto}.empty{color:var(--ink2);font-size:14px;margin:0}footer{color:var(--ink2);font-size:12px;margin-top:36px}
"""


def _jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text().splitlines():
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def collect(repo: Path, cfg: Config | None = None) -> dict:
    """Everything the report shows, as plain data. `factory status --json` readers can use it too."""
    from .cli import _status_rows

    cfg = cfg or Config.load(repo)
    rows = _status_rows(repo, cfg)
    audit = _jsonl(repo / ".factory" / "audit.jsonl")
    gate = [g for g in _jsonl(repo / ".factory" / "gate.jsonl") if g.get("kind") == "gate"]
    diff = [g for g in _jsonl(repo / ".factory" / "gate.jsonl") if g.get("kind") == "diff"]
    progress = RunState(repo, cfg).saved(LOG_FILE) or ""
    totals = re.findall(r"^Total: ([0-9.]+) USD across (\d+) agent run", progress, re.M)
    unknown = len(re.findall(r"\| unknown \|", progress))
    last = repo / ".factory" / "last_run.json"
    return {
        "name": repo.name,
        "features": rows,
        "counts": {s: sum(r["state"] == s for r in rows) for s, *_ in STATES},
        "spend_usd": round(sum(float(t) for t, _ in totals), 2),
        "agent_runs": sum(int(n) for _, n in totals),
        "unknown_cost_runs": unknown,
        "tool_calls": len(audit),
        "blocked": [a for a in audit if a.get("blocked")],
        "gate_runs": len(gate),
        "gate_failed": sum(not g.get("passed") for g in gate),
        "diff_failed": sum(not d.get("passed") for d in diff),
        "activity": [line[2:] for line in progress.splitlines()
                     if re.match(r"^- \d{4}-\d\d-\d\d \d\d:\d\d UTC (PLAN|PASS|FAIL) ", line)][-14:],
        "last_run": json.loads(last.read_text()) if last.exists() else None,
        "max_tries": cfg.max_tries,
    }


def _e(text) -> str:
    return html.escape(str(text if text is not None else ""))


def _chip(state: str) -> str:
    for s, label, mark, cls in STATES:
        if s == state:
            return f'<span class="chip"><i class="{cls}" aria-hidden="true">{mark}</i>{label}</span>'
    return _e(state)


def render(d: dict) -> str:
    n = len(d["features"])
    c = d["counts"]
    parts = [(s, label, cls, c[s]) for s, label, _, cls in STATES if c[s]]
    bar = "".join(f'<span class="{cls}" style="flex:{k}" title="{label}: {k} of {n}"></span>' for _, label, cls, k in parts)
    summary = ", ".join(f"{k} {label.lower()}" for _, label, _, k in parts) or "no features yet"
    legend = "".join(f'<span><span class="sw {cls}"></span>{label} {c[s]}</span>' for s, label, _, cls in STATES)
    spend_note = f"{d['agent_runs']} agent runs" + (f", {d['unknown_cost_runs']} with unknown cost" if d["unknown_cost_runs"] else "")
    tiles = [
        ("Features passing", f"{c['passing']} of {n}", f"{c['in review']} in review, {c['blocked']} wait for a person"),
        ("Model spend", f"${d['spend_usd']:,.2f}", spend_note),
        ("Gate runs", f"{d['gate_runs']:,}", f"{d['gate_failed']} failed, {d['diff_failed']} stopped by the diff check"),
        ("Tool calls checked", f"{d['tool_calls']:,}", f"{len(d['blocked'])} blocked by the guard"),
    ]
    tile_html = "".join(f'<div class="tile"><div class="label">{_e(a)}</div><div class="value">{_e(b)}</div>'
                        f'<div class="note">{_e(note)}</div></div>' for a, b, note in tiles)

    feat_rows = ""
    for f in d["features"]:
        why = ""
        if f["state"] != "passing" and f["last_reason"]:
            why = f'<div class="why">Last try: {_e(f["last_reason"].splitlines()[0][:220])}</div>'
        elif f["state"] == "in review":
            why = f'<div class="why">Branch <code>{_e(f["branch"])}</code> waits for a person or CI to merge it.</div>'
        feat_rows += (f'<tr><td class="id"><code>{_e(f["id"])}</code></td><td>{_chip(f["state"])}</td>'
                      f'<td>{_e(f["description"])}{why}</td><td class="num">{f["tries"]} of {d["max_tries"]}</td></tr>')
    features = (f'<div class="card scroll"><table><thead><tr><th>Id</th><th>State</th><th>Feature</th><th class="num">Tries</th></tr></thead>'
                f'<tbody>{feat_rows}</tbody></table></div>') if feat_rows else \
        '<div class="card"><p class="empty">No feature list yet. Start with <code>factory run --request "..."</code>.</p></div>'

    blocked_rows = "".join(
        f'<tr><td>{_e(b.get("t", ""))}</td><td>{_e(b.get("role"))} <code>{_e(b.get("feature"))}</code></td>'
        f'<td><code>{_e((b.get("command") or b.get("file") or "")[:160])}</code>'
        f'<div class="why">{_e(str(b.get("reason", "")).replace("Blocked by the factory guard: ", ""))}</div></td></tr>'
        for b in d["blocked"][-25:][::-1])
    blocked = (f'<div class="card scroll"><table><thead><tr><th>When (UTC)</th><th>Who</th><th>What the guard refused, and why</th></tr></thead>'
               f'<tbody>{blocked_rows}</tbody></table></div>') if blocked_rows else \
        '<div class="card"><p class="empty">The guard has not blocked a tool call yet.</p></div>'

    activity = "".join(f"<tr><td>{_e(line)}</td></tr>" for line in d["activity"][::-1])
    activity = (f'<div class="card scroll"><table><tbody>{activity}</tbody></table></div>') if activity else \
        '<div class="card"><p class="empty">No runs yet.</p></div>'

    stamp = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime())
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>software-factory report: {_e(d['name'])}</title><style>{CSS}</style></head>
<body><main>
<h1>{_e(d['name'])}</h1>
<p class="sub">software-factory report, written {stamp}</p>
<div class="tiles">{tile_html}</div>
<h2>Features</h2>
<div class="card" style="margin-bottom:12px"><div class="bar" role="img" aria-label="{_e(n)} features: {_e(summary)}">{bar}</div>
<div class="legend">{legend}</div></div>
{features}
<h2>Guard blocks</h2>
{blocked}
<h2>Recent activity</h2>
{activity}
<footer>Sources: feature_list.json, factory_state.json, progress.md, .factory/gate.jsonl, .factory/audit.jsonl.
The same data as JSON: <code>factory status --json</code>.</footer>
</main></body></html>
"""


def write_report(repo: Path, out: Path | None = None) -> Path:
    repo = Path(repo).resolve()
    out = Path(out) if out else repo / ".factory" / "report.html"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render(collect(repo)))
    return out
