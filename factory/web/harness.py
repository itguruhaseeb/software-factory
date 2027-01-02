"""The harness report: what was tested for each feature, and how far to trust the result.

The confidence level is built only from facts the factory recorded during the run,
so every point can be traced to a gate run, an inspector verdict or an audit line.
Nothing here asks a model for its opinion.
"""
from __future__ import annotations

from pathlib import Path

from ..config import Config
from ..evidence import evidence_dir, load_screens
from ..report import _jsonl, collect


def _signals(row: dict, gate: list[dict], diff: list[dict], blocked: list[dict], cfg: Config) -> list[dict]:
    """The checks behind one feature's score. Each has a name, what it is worth, and whether it held."""
    fid = row["id"]
    gate_runs = [g for g in gate if g.get("feature") == fid]
    diff_runs = [d for d in diff if d.get("feature") == fid]
    blocks = [b for b in blocked if b.get("feature") == fid]
    last_gate = gate_runs[-cfg.gate_runs:] if gate_runs else []
    return [
        {"name": "Passed the gate and the inspector", "points": 40, "held": bool(row["passes"]),
         "detail": "The tests passed and a read-only reviewer checked the work against the done rules."
                   if row["passes"] else (row.get("last_reason") or "Not passing yet.").splitlines()[0][:200]},
        {"name": "Tests passed on every gate run", "points": 10,
         "held": bool(last_gate) and all(g.get("passed") for g in last_gate),
         "detail": f"{sum(bool(g.get('passed')) for g in gate_runs)} of {len(gate_runs)} gate runs passed."},
        {"name": "Diff check clean", "points": 10,
         "held": bool(diff_runs) and bool(diff_runs[-1].get("passed")),
         "detail": "No deleted, skipped or weakened tests, and no change to the test setup."
                   if diff_runs and diff_runs[-1].get("passed") else "The diff check found a problem or did not run."},
        {"name": "No try was caught gaming the tests", "points": 10,
         "held": not any(not d.get("passed") for d in diff_runs[:-1]),
         "detail": "Every earlier try left the tests alone." if not any(not d.get("passed") for d in diff_runs[:-1])
                   else "An earlier try deleted, skipped or weakened a test, and the gate sent it back."},
        {"name": "No guard blocks", "points": 10, "held": not blocks,
         "detail": "The agents asked for nothing unsafe." if not blocks
                   else f"{len(blocks)} tool call(s) were blocked, for example: {blocks[0].get('reason', '')[:160]}"},
        {"name": "Done on the first try", "points": 10, "held": bool(row["passes"]) and row["tries"] <= 1,
         "detail": f"Took {row['tries']} tr{'y' if row['tries'] == 1 else 'ies'}."},
        {"name": "Done within two tries", "points": 10, "held": bool(row["passes"]) and row["tries"] <= 2,
         "detail": "Each extra try means the first attempts missed something."},
    ]


def score(signals: list[dict]) -> int:
    return sum(s["points"] for s in signals if s["held"])


def level(points: int) -> str:
    return "high" if points >= 85 else "medium" if points >= 60 else "low"


def report(repo: Path, cfg: Config | None = None) -> dict:
    """The harness report for one workspace, as plain data. The web app passes the settings of its workspace."""
    cfg = cfg or Config.load(repo)
    data = collect(repo, cfg)
    log = _jsonl(repo / ".factory" / "gate.jsonl")
    gate = [g for g in log if g.get("kind") == "gate"]
    diff = [g for g in log if g.get("kind") == "diff"]
    features = []
    for row in data["features"]:
        sig = _signals(row, gate, diff, data["blocked"], cfg)
        pts = score(sig)
        features.append({**row, "confidence": pts, "level": level(pts), "signals": sig})
    return {
        "features": features,
        "spend_usd": data["spend_usd"],
        "agent_runs": data["agent_runs"],
        "tool_calls": data["tool_calls"],
        "blocked": len(data["blocked"]),
        "gate_runs": data["gate_runs"],
        "test_command": cfg.test_command,
        "screens": load_screens(repo),
        "guide": (evidence_dir(repo) / "GUIDE.md").exists(),
    }
