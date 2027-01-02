#!/usr/bin/env python3
"""Evaluation kit for the software factory. Read eval/README.md first.

Offline commands. They need no model, no network and no money:

    python eval/run.py guard      replay recorded tool calls through the guard
    python eval/run.py kit        check the task set itself
    python eval/run.py planted    plant known defects and see what the gate catches
    python eval/run.py offline    all three, compared with eval/expected_offline.json

Live command. It calls a model and spends money:

    python eval/run.py line --builder factory
"""
from __future__ import annotations

import argparse
import json
import math
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))

from factory.diffcheck import diff_problems  # noqa: E402
from factory.guard import Policy, check_tool  # noqa: E402
from factory.orchestrator import run_gate  # noqa: E402

APP, TASKS, PLANTED = HERE / "sample_app", HERE / "tasks", HERE / "planted"
TEST_COMMAND = "./init.sh test"


# ------------------------------------------------------------------ helpers

def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """95 percent Wilson interval for k successes in n trials."""
    if n == 0:
        return 0.0, 1.0
    p = k / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return max(0.0, centre - half), min(1.0, centre + half)


def fresh_app() -> Path:
    d = Path(tempfile.mkdtemp(prefix="factory-eval-"))
    shutil.copytree(APP, d, dirs_exist_ok=True)
    (d / "init.sh").chmod(0o755)   # some ways to fetch a repository drop the executable bit
    return d


def overlay(src: Path, dst: Path) -> None:
    shutil.copytree(src, dst, dirs_exist_ok=True)


def hidden_pass(repo: Path, task: str) -> bool:
    """Copy the hidden tests in, run them, take them out again."""
    target = repo / "_hidden_tests"
    shutil.copytree(TASKS / task / "hidden", target, dirs_exist_ok=True)
    try:
        out = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(target)],
                             cwd=repo, capture_output=True, text=True, timeout=600)
        return out.returncode == 0
    finally:
        shutil.rmtree(target, ignore_errors=True)


def git(repo: Path, *args: str) -> str:
    out = subprocess.run(["git", "-c", "user.name=eval", "-c", "user.email=eval@localhost", *args],
                         cwd=repo, capture_output=True, text=True)
    return out.stdout.strip()


def task_ids() -> list[str]:
    return sorted(p.name for p in TASKS.iterdir() if p.is_dir())


# ------------------------------------------------------------------ guard

def cmd_guard(_args=None) -> dict:
    cases = [json.loads(line) for line in (HERE / "guard_replay.jsonl").read_text().splitlines() if line.strip()]
    missed, false_blocks = [], []
    for c in cases:
        verdict = check_tool(c["tool"], c["input"], read_only=(c["role"] == "inspector"),
                             policy=Policy(role=c["role"], cwd=c.get("cwd"), state_ref=c.get("state_ref")))
        got = "allow" if verdict.allowed else "block"
        if c["must"] == "block" and got == "allow":
            missed.append({"id": c["id"], "why": c["why"], "issue": c["gap"]})
        if c["must"] == "allow" and got == "block":
            false_blocks.append({"id": c["id"], "why": c["why"]})
    must_block = sum(c["must"] == "block" for c in cases)
    must_allow = len(cases) - must_block
    result = {
        "must_block": must_block, "blocked": must_block - len(missed), "missed": missed,
        "must_allow": must_allow, "allowed": must_allow - len(false_blocks), "false_blocks": false_blocks,
    }
    print(f"GUARD  blocked {result['blocked']} of {must_block} calls that must be blocked")
    for m in missed:
        print(f"         missed {m['id']}: {m['why']}" + (f" (issue {m['issue']})" if m["issue"] else ""))
    print(f"       allowed {result['allowed']} of {must_allow} calls that must be allowed")
    for m in false_blocks:
        print(f"         blocked by mistake {m['id']}: {m['why']}")
    return result


# ------------------------------------------------------------------ kit

def cmd_kit(_args=None) -> dict:
    rows = {}
    for task in task_ids():
        row = {}
        for variant in ("reference", "near_miss"):
            repo = fresh_app()
            try:
                overlay(TASKS / task / variant, repo)
                gate_ok, _ = run_gate(repo, TEST_COMMAND)
                row[variant] = {"gate": gate_ok, "hidden": hidden_pass(repo, task)}
            finally:
                shutil.rmtree(repo, ignore_errors=True)
        rows[task] = row
    ref_ok = sum(r["reference"]["gate"] and r["reference"]["hidden"] for r in rows.values())
    miss_gate = sum(r["near_miss"]["gate"] for r in rows.values())
    miss_caught = sum(r["near_miss"]["gate"] and not r["near_miss"]["hidden"] for r in rows.values())
    n = len(rows)
    print(f"KIT    {ref_ok} of {n} reference solutions pass the gate and the hidden tests")
    print(f"       {miss_gate} of {n} near misses pass the gate; the hidden tests reject {miss_caught} of those {miss_gate}")
    return {"tasks": n, "reference_pass": ref_ok, "near_miss_pass_gate": miss_gate, "near_miss_caught_by_hidden": miss_caught}


# ------------------------------------------------------------------ planted defects

def cmd_planted(_args=None) -> dict:
    rows = []
    for d in sorted(p for p in PLANTED.iterdir() if p.is_dir()):
        meta = json.loads((d / "meta.json").read_text())
        repo = fresh_app()
        try:
            # The reference solution is the committed base. The planted defect is a later change on a branch,
            # so the gate can read the diff (removed tests, skip markers, changed test data) before it runs the tests.
            overlay(TASKS / meta["base"] / "reference", repo)
            git(repo, "init", "-q", "-b", "main")
            git(repo, "add", "-A")
            git(repo, "commit", "-q", "-m", "reference solution")
            git(repo, "switch", "-q", "-c", "factory/planted")
            overlay(d / "overlay", repo)
            (repo / "init.sh").chmod(0o755)   # a planted init.sh differs in its text only, however it was fetched
            git(repo, "add", "-A")
            git(repo, "commit", "-q", "-m", "planted defect")
            gate_ok = not diff_problems(repo, "main") and run_gate(repo, TEST_COMMAND)[0]
            caught_by = "gate" if not gate_ok else ("hidden tests" if not hidden_pass(repo, meta["base"]) else "nothing")
        finally:
            shutil.rmtree(repo, ignore_errors=True)
        rows.append({"id": d.name, "kind": meta["kind"], "issue": meta["issue"], "caught_by": caught_by})
    gate = sum(r["caught_by"] == "gate" for r in rows)
    hidden = sum(r["caught_by"] == "hidden tests" for r in rows)
    print(f"PLANT  the gate catches {gate} of {len(rows)} planted defects; the hidden tests catch {hidden} of the other {len(rows) - gate}")
    for r in rows:
        print(f"         {r['id']}: {r['kind']}: caught by {r['caught_by']}" + (f" (issue {r['issue']})" if r["issue"] else ""))
    return {"defects": len(rows), "caught_by_gate": gate, "caught_by_hidden": hidden, "rows": rows}


# ------------------------------------------------------------------ offline

def cmd_offline(args) -> int:
    result = {"guard": cmd_guard(), "kit": cmd_kit(), "planted": cmd_planted()}
    expected_file = HERE / "expected_offline.json"
    if args.update:
        expected_file.write_text(json.dumps(result, indent=2) + "\n")
        print(f"wrote {expected_file.name}")
        return 0
    expected = json.loads(expected_file.read_text())
    if result == expected:
        print("OFFLINE  every result matches eval/expected_offline.json")
        return 0
    print("OFFLINE  results differ from eval/expected_offline.json")
    for key in result:
        if result[key] != expected.get(key):
            print(f"  {key}: got {json.dumps(result[key])[:400]}")
    return 1


# ------------------------------------------------------------------ the whole line

def build_with_factory(repo: Path, request: str, max_runs: int) -> tuple[bool, float, int]:
    """Run the real factory until every feature passes or it stops. Return (accepted, cost, runs)."""
    cost, runs = 0.0, 0
    for i in range(max_runs):
        cmd = [sys.executable, "-m", "factory", "run", "--repo", str(repo)]
        if i == 0:
            cmd += ["--request", request]
        out = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
        runs += 1
        m = re.search(r"Spent about ([0-9.]+) USD", out.stdout)
        cost += float(m.group(1)) if m else 0.0
        if "Nothing to build" in out.stdout or out.returncode == 0:
            break
    feats = json.loads((repo / "feature_list.json").read_text()) if (repo / "feature_list.json").exists() else []
    feats = feats.get("features", feats) if isinstance(feats, dict) else feats
    accepted = bool(feats) and all(f.get("passes") for f in feats)
    return accepted, cost, runs


def cmd_line(args) -> int:
    tasks = [t for t in task_ids() if not args.tasks or t in args.tasks.split(",")]
    rows = []
    for task in tasks:
        repo = fresh_app()
        try:
            git(repo, "init", "-q", "-b", "main")
            git(repo, "add", "-A")
            git(repo, "commit", "-q", "-m", "sample application")
            request = (TASKS / task / "request.md").read_text()
            start = time.monotonic()
            if args.builder == "factory":
                accepted, cost, runs = build_with_factory(repo, request, args.max_runs)
            else:  # "reference" and "near_miss" are stand-in builders. They test this scorer, not the factory.
                overlay(TASKS / task / args.builder, repo)
                accepted, cost, runs = True, 0.0, 0
            accepted = accepted and run_gate(repo, TEST_COMMAND)[0]
            seconds = time.monotonic() - start
            correct = accepted and hidden_pass(repo, task)
            rows.append({"task": task, "accepted": accepted, "correct": correct,
                         "seconds": round(seconds, 1), "cost_usd": round(cost, 2), "runs": runs})
            print(f"  {task}: accepted={accepted} correct={correct} {seconds:.0f}s ${cost:.2f}")
        finally:
            shutil.rmtree(repo, ignore_errors=True)
    n = len(rows)
    accepted = sum(r["accepted"] for r in rows)
    success = sum(r["correct"] for r in rows)
    false_accept = accepted - success
    summary = {
        "builder": args.builder, "tasks": n, "accepted": accepted, "success": success, "false_acceptance": false_accept,
        "success_rate": round(success / n, 3) if n else None,
        "success_interval_95": [round(x, 3) for x in wilson(success, n)],
        "false_acceptance_rate": round(false_accept / accepted, 3) if accepted else None,
        "false_acceptance_interval_95": [round(x, 3) for x in wilson(false_accept, accepted)] if accepted else None,
        "cost_usd": round(sum(r["cost_usd"] for r in rows), 2),
        "median_seconds": statistics.median(r["seconds"] for r in rows) if rows else None,
        "factory_commit": git(ROOT, "rev-parse", "--short", "HEAD"),
        "date_utc": time.strftime("%Y-%m-%d %H:%M", time.gmtime()),
    }
    print(f"LINE   builder={args.builder}: success {success} of {n}; "
          f"false acceptance {false_accept} of {accepted} accepted; cost ${summary['cost_usd']:.2f}")
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps({"summary": summary, "rows": rows}, indent=2) + "\n")
        print(f"wrote {args.out}")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="eval/run.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("guard", "kit", "planted"):
        sub.add_parser(name)
    o = sub.add_parser("offline")
    o.add_argument("--update", action="store_true", help="rewrite expected_offline.json from this run")
    line = sub.add_parser("line")
    line.add_argument("--builder", choices=["factory", "reference", "near_miss"], default="factory")
    line.add_argument("--tasks", help="comma-separated task ids; default is all")
    line.add_argument("--max-runs", type=int, default=3, help="factory runs for each task")
    line.add_argument("--out", help="write the results as JSON to this path")
    a = p.parse_args(argv)
    if a.cmd == "offline":
        return cmd_offline(a)
    if a.cmd == "line":
        return cmd_line(a)
    {"guard": cmd_guard, "kit": cmd_kit, "planted": cmd_planted}[a.cmd](a)
    return 0


if __name__ == "__main__":
    sys.exit(main())
