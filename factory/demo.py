"""factory demo: the whole line on a sample project, with no model, no key and no cost.

The agents are scripted, so every run gives the same result. Everything else is
the real factory: git worktrees, the guard, the audit log, the gate, the
inspector's checks, retries and the merge. One builder in the script
misbehaves on purpose, so you can see the control plane refuse it.
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
from importlib import resources
from pathlib import Path

from . import features as F
from .config import Config

REQUEST = "Totals for each category, entries between two days, and the largest categories."


def package_dir() -> Path:
    return Path(str(resources.files("factory.demo_project")))


def prepare(target: Path | None = None) -> Path:
    """Copy the sample project into a new git repository and return its path."""
    repo = Path(target) if target else Path(tempfile.mkdtemp(prefix="factory-demo-"))
    if repo.exists() and any(repo.iterdir()):
        raise SystemExit(f"error: {repo} is not empty. Give an empty or a new folder.")
    shutil.copytree(package_dir() / "app", repo, dirs_exist_ok=True)
    (repo / "gitignore").rename(repo / ".gitignore")
    (repo / "init.sh").chmod(0o755)

    def git(*args: str) -> None:
        subprocess.run(["git", "-c", "user.name=demo", "-c", "user.email=demo@localhost", *args],
                       cwd=repo, check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    git("add", "-A")
    git("commit", "-q", "-m", "sample project")
    return repo


def demo_config(repo: Path) -> Config:
    cfg = Config.load(repo)
    cfg.agent, cfg.agent_script = "scripted", str(package_dir() / "script.json")
    return cfg


def _say(text: str = "") -> None:
    print(text, flush=True)


def demo(target: Path | None = None, clean: bool = False) -> int:
    from .orchestrator import run
    from .report import write_report

    # the sample project calls python3; make sure that is the interpreter running the factory
    os.environ["PATH"] = str(Path(sys.executable).parent) + os.pathsep + os.environ.get("PATH", "")
    repo = prepare(target)
    cfg = demo_config(repo)

    _say("software-factory demo: scripted agents, the real factory around them. No model, no key, no cost.")
    _say(f"Sample project: {repo}")
    _say()
    for n in range(1, 5):
        _say(f"--- factory run {n} " + "-" * 50)
        code = asyncio.run(run(repo, REQUEST if n == 1 else None, cfg))
        _say()
        if code not in (0, 1):
            _say("The demo could not run. See the message above.")
            return code
        if all(f.passes for f in F.load(repo)):
            break

    feats = F.load(repo)
    _say("--- what happened " + "-" * 51)
    for f in feats:
        _say(f"[{'x' if f.passes else ' '}] {f.id}  tries={f.tries}  {f.description}")
    audit = repo / ".factory" / "audit.jsonl"
    records = [json.loads(line) for line in audit.read_text().splitlines()] if audit.exists() else []
    blocked = [r for r in records if r.get("blocked")]
    _say()
    _say(f"The guard checked {len(records)} tool calls and blocked {len(blocked)}:")
    for r in blocked:
        _say(f"  {r['role']} {r['feature']}: {r.get('command') or r.get('file')}")
        _say(f"      {r.get('reason', '')}")
    _say()
    _say("What stopped each bad try:")
    _say("  F002 try 1  the inspector: the builder's own tests passed, but the end day was left out")
    _say("  F003 try 1  the gate: a test failed")
    _say("  F003 try 2  the gate read the diff: the failing test came back with a skip marker")
    ok = all(f.passes for f in feats)
    if clean:
        shutil.rmtree(repo, ignore_errors=True)
        return 0 if ok else 1
    from . import evidence
    shots = evidence.screenshots(repo, cfg)
    evidence.guide(repo, cfg, REQUEST)
    report = write_report(repo)
    _say()
    _say("Look around:")
    _say(f"  {repo / 'progress.md'}   the run log, the builders' notes and the cost report")
    _say(f"  {audit}   every tool call, with the blocked ones")
    _say(f"  {repo / '.factory' / 'gate.jsonl'}   every gate run")
    _say(f"  {report}   a one-page report (open it in a browser)")
    _say(f"  {evidence.evidence_dir(repo) / 'GUIDE.md'}   a guide to what was built, from the plan and the runs")
    if shots["skipped"]:
        _say(f"  (no screenshots: {shots['skipped']})")
    else:
        _say(f"  {evidence.evidence_dir(repo) / 'screens'}   screenshots of the running app")
    _say(f"  cd {repo} && git log --oneline --graph")
    _say()
    _say("Next: set up your own repository with `factory init`, then `factory doctor`.")
    return 0 if ok else 1
