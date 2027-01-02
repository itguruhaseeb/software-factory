"""The factory floor: intake, plan, build, inspect, gate.

The orchestrator is plain Python. It decides what runs, in what order,
and what counts as done. The agents do the work inside each station.
"""
from __future__ import annotations

import asyncio
import json
import os
import shlex
import shutil
import subprocess
import sys
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from . import features as F
from . import gitops as G
from .agents import AgentJob, AgentUnavailable, RunResult, prompt, run_agent as _run_job  # noqa: F401
from .config import Config, ConfigError
from .diffcheck import diff_problems, flagged_files
from .limits import LoopWatch, RunBudget
from .state import FILES as STATE_FILES
from .state import LOG_FILE, PLAN_BRANCH, RunState, StateError

READ_TOOLS = ["Read", "Glob", "Grep"]
BUILD_TOOLS = READ_TOOLS + ["Write", "Edit", "Bash"]
INSPECT_TOOLS = READ_TOOLS + ["Bash"]

VERDICT_SCHEMA = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["pass", "fail"]},
        "reasons": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["verdict", "reasons"],
}

PLAN_FILES = (F.FILE, "progress.md", "init.sh")   # what the plan commit adds to the base branch


class PlanError(Exception):
    """The planner did not leave a plan the factory can use."""


# Exit codes of `factory run`.
EXIT_OK, EXIT_FEATURE_FAILED, EXIT_NOT_READY, EXIT_AGENT_UNAVAILABLE = 0, 1, 2, 3


@dataclass
class Outcome:
    """What happened to one feature in one run."""
    feature_id: str
    ok: bool
    note: str
    cost: float = 0.0
    notes: list[str] = field(default_factory=list)   # what the builder wrote for the next session
    branch: str = ""
    started: bool = True    # False: the run budget had no room for it. No agent ran and no try is used.


async def run_agent(role: str, task: str, cwd: Path, cfg: Config, tools: list[str],
                    feature_id: str, max_turns: int, budget: float, read_only: bool,
                    output_format: dict | None = None, repo: Path | None = None) -> RunResult:
    """Run one agent with the role's tools, guard, audit log and budget."""
    repo = repo or cwd
    job = AgentJob(role=role, task=task, cwd=cwd, repo=repo, cfg=cfg, tools=tools, feature_id=feature_id,
                   max_turns=max_turns, budget=budget, read_only=read_only,
                   policy=cfg.policy(role, cwd), audit_file=repo / ".factory" / "audit.jsonl",
                   output_format=output_format, watch=LoopWatch(cfg.loop_limit))
    return await _run_job(job)


def counted_cost(r: RunResult, limit: float) -> float:
    """What one agent run takes from the run budget. A run with no cost figure counts as its whole limit."""
    return r.cost if r.cost_known else limit


def stopped_early(r: RunResult) -> str:
    """Why an agent run did not finish, or "" when it did."""
    if r.ok and r.stop in ("", "done"):
        return ""
    return r.stop if r.stop not in ("", "done") else "error"


def cost_report(rows: list[tuple[str, RunResult, bool]]) -> str:
    """A markdown table of what each agent run cost, for progress.md.

    rows: (feature id, agent run, did the feature pass). A run that ended
    without a result message (for example at the time limit) has no cost
    figure from the SDK, so the table says "unknown" instead of 0.
    """
    stamp = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime())
    lines = [f"\n### Cost report {stamp}\n",
             "| Feature | Role | Cost (USD) | Turns | Stop | Result |",
             "|---|---|---|---|---|---|"]
    total, unknown = 0.0, 0
    for fid, r, passed in rows:
        if r.cost_known:
            total += r.cost
            cost = f"{r.cost:.2f}"
        else:
            unknown += 1
            cost = "unknown"
        lines.append(f"| {fid} | {r.role} | {cost} | {r.turns} | {r.stop or 'done'} | {'PASS' if passed else 'FAIL'} |")
    note = f" ({unknown} run(s) with unknown cost)" if unknown else ""
    lines.append(f"\nTotal: {total:.2f} USD across {len(rows)} agent run(s){note}.\n")
    return "\n".join(lines) + "\n"


def write_cost_report(where: Path, rows: list[tuple[str, RunResult, bool]]) -> None:
    """`where` is the folder that holds the run log: the repository, or .factory/state with state = "branch"."""
    if not rows:
        return
    with (where / LOG_FILE).open("a") as f:
        f.write(cost_report(rows))


def log_progress(where: Path, line: str) -> None:
    stamp = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime())
    with (where / LOG_FILE).open("a") as f:
        f.write(f"- {stamp} {line}\n")


def _gate_log(log_file: Path | None, record: dict) -> None:
    if log_file is None:
        return
    log_file.parent.mkdir(parents=True, exist_ok=True)
    with log_file.open("a") as f:
        f.write(json.dumps({"t": time.time(), **record}) + "\n")


def run_gate(cwd: Path, test_command: str, runs: int = 1, log_file: Path | None = None,
             feature_id: str = "", timeout_s: int = 1800) -> tuple[bool, str]:
    """The gate is code, not an agent: run the tests, read the exit code.

    With runs > 1 the tests run up to that many times. Every run must pass, so a
    flaky pass cannot flip a feature to passing. The gate stops at the first failed
    run. A run that goes over timeout_s fails. Each run is written to log_file
    (JSON lines) when one is given.
    """
    runs = max(1, int(runs))
    tail = ""
    for n in range(1, runs + 1):
        try:
            out = subprocess.run(test_command, shell=True, cwd=cwd, capture_output=True, text=True, timeout=timeout_s)
            tail, code = (out.stdout + out.stderr)[-2000:], out.returncode
        except subprocess.TimeoutExpired:
            tail, code = f"The test command went over the time limit of {timeout_s}s (gate_timeout_s).", 124
        ok = code == 0
        _gate_log(log_file, {"kind": "gate", "feature": feature_id, "run": n, "of": runs, "passed": ok, "exit": code})
        if not ok:
            if n > 1:
                tail = (f"Flaky: the tests passed {n - 1} of {n} runs, then failed. "
                        "Check timing and shared test data.\n" + tail)
            return False, tail
    return True, tail


def _last_line(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[-1][:200] if lines else "no output"


def _read(path: Path) -> str:
    try:
        return path.read_text()
    except (OSError, UnicodeDecodeError):
        return ""


def new_lines(before: str, after: str, limit: int = 12) -> list[str]:
    """The lines a builder added to progress.md, to carry over to the base branch."""
    if after.startswith(before):
        added = after[len(before):].splitlines()
    else:
        old = set(before.splitlines())
        added = [line for line in after.splitlines() if line not in old]
    out = [line.strip().lstrip("-* ").strip()[:400] for line in added]
    return [line for line in out if line][:limit]


# ---------------------------------------------------------------- stations

async def _run_planner(where: Path, repo: Path, request: str, cfg: Config, budget: RunBudget | None) -> RunResult:
    """Pay one planner run in `where`, inside the run budget."""
    task = (
        f"REQUEST:\n{request}\n\n"
        f"Write {F.FILE}, progress.md, and init.sh in the repository root, as your instructions describe. "
        "Do not write product code."
    )
    need, counted = cfg.builder_budget_usd, 0.0
    if budget is not None:
        await budget.reserve(need)   # the first agent of a run: the settings check made sure it fits
    try:
        res = await run_agent("planner", task, where, cfg, BUILD_TOOLS, "plan",
                              cfg.builder_max_turns, need, read_only=False, repo=repo)
        counted = counted_cost(res, need)
    finally:
        if budget is not None:
            await budget.settle(need, counted)
    return res


def _usable_plan(where: Path, res: RunResult) -> list[F.Feature]:
    """Read the plan the planner left in `where`, and make it start as the factory needs it."""
    try:
        feats = F.load(where, state={})
    except F.FeatureListError as e:
        raise PlanError(f"The planner wrote a {F.FILE} that cannot be used: {e}") from e
    if not feats:
        raise PlanError(f"The planner did not write a usable {F.FILE}: {res.text[:500]}")
    for f in feats:
        f.passes = False  # nothing starts as passing, whatever the planner wrote
    F.save(where, feats)
    if (where / "init.sh").exists():
        (where / "init.sh").chmod(0o755)
    return feats


async def intake_and_plan(repo: Path, request: str, cfg: Config, budget: RunBudget | None = None) -> RunResult | None:
    """Stations 01 and 02: turn a request into a feature list with done rules. Returns the planner's run, if one ran."""
    if (repo / F.FILE).exists():
        return None
    res = await _run_planner(repo, repo, request, cfg, budget)
    feats = _usable_plan(repo, res)
    log_progress(repo, f"PLAN wrote {len(feats)} features, all failing.")
    for name in PLAN_FILES:  # one by one: a missing file must not stop the others
        if (repo / name).exists():
            G.git(repo, "add", name, check=False)
    G.git(repo, "-c", "user.name=software-factory", "-c", "user.email=factory@localhost",
          "commit", "-m", f"factory: plan {len(feats)} features", check=False)
    return res


async def plan_on_branch(repo: Path, request: str, cfg: Config, budget: RunBudget | None,
                         store: RunState) -> tuple[RunResult, list[F.Feature]]:
    """state = "branch": the planner works on factory/plan, and the plan waits there for a pull request.

    The branch carries the feature list and init.sh, and nothing else. What the
    planner wrote in progress.md goes to the run log. When the planner leaves no
    usable plan, the branch is removed, so the next run can plan again.
    """
    wt = G.add_worktree(repo, "plan", cfg.base_branch)
    kept = False
    try:
        log = store.dir / LOG_FILE
        if log.exists():
            shutil.copyfile(log, wt / LOG_FILE)
        before = _read(wt / LOG_FILE)
        res = await _run_planner(wt, repo, request, cfg, budget)
        feats = _usable_plan(wt, res)
        after = _read(wt / LOG_FILE)
        with log.open("a") as f:
            f.write(added_text(before, after))
        G.stay_on_branch(wt, PLAN_BRANCH)                       # a planner that made a branch of its own
        G.restore_owned(wt, cfg.base_branch, list(STATE_FILES))
        for name in PLAN_FILES:
            if name not in STATE_FILES and (wt / name).exists():
                G.git(wt, "add", name, check=False)
        said = request.strip()[:4000]
        # --allow-empty: a planner that already committed its plan still gets the commit that carries the request
        done = subprocess.run(["git", "-c", "user.name=software-factory", "-c", "user.email=factory@localhost", "commit",
                               "--allow-empty", "-m", f"factory: plan {len(feats)} features",
                               *(["-m", f"Request:\n{said}"] if said else [])], cwd=wt, capture_output=True, text=True)
        if done.returncode != 0 or not G.exists_at(wt, "HEAD", F.FILE):
            why = (done.stderr or done.stdout).strip().splitlines()[-1:] or [f"{F.FILE} is not in the commit"]
            raise PlanError(f"The plan could not be committed on {PLAN_BRANCH}: {why[0]}")
        kept = True
        return res, feats
    finally:
        G.remove_worktree(repo, wt)
        if not kept:
            G.delete_branch(repo, PLAN_BRANCH)


def added_text(before: str, after: str) -> str:
    """What a planner added to a copy of the run log. Lines that were there before are not taken twice."""
    if after.startswith(before):
        return after[len(before):]
    old = set(before.splitlines())
    fresh = [line for line in after.splitlines() if line not in old]
    return "".join(line + "\n" for line in fresh)


def _merge_and_regate(repo: Path, branch: str, feature_id: str, cfg: Config, base_start: str) -> tuple[bool, str]:
    """merge = "local": merge one passing branch, then test the merged result when the base moved."""
    before = G.head(repo)
    try:
        G.merge_branch(repo, branch, f"factory: merge {feature_id}")
    except RuntimeError:
        G.abort_merge(repo)
        return False, (f"Merge conflict with work that landed on {cfg.base_branch} during this run. "
                       "The next run builds this feature again on the new base.")
    if before != base_start:  # another feature merged first: the merged result was never tested
        ok, tail = run_gate(repo, cfg.test_command, runs=cfg.gate_runs, log_file=repo / ".factory" / "gate.jsonl",
                            feature_id=f"{feature_id} (merged)", timeout_s=cfg.gate_timeout_s)
        if not ok:
            G.reset_hard(repo, before)
            return False, f"Tests failed on the merged result, so the merge was undone: {_last_line(tail)}\n" + tail
    return True, ""


async def build_inspect_gate(repo: Path, feat: F.Feature, cfg: Config, sem: asyncio.Semaphore,
                             runs: list[RunResult] | None = None, merge_lock: asyncio.Lock | None = None,
                             base_start: str = "", budget: RunBudget | None = None,
                             shared_log: Path | None = None) -> Outcome:
    """Stations 03, 04 and 05 for one feature, in its own worktree.

    Every agent run is appended to `runs` (when given) for the cost report.
    With a run budget, the feature starts only when the limits of its builder and
    its inspector both fit in what is left. So the run limit holds even when
    several builders run at the same time and every one of them goes wrong.
    `shared_log` is the run log when it is not on the base branch (state = "branch"):
    the builder gets a copy to read and to add its notes to.
    """
    runs = runs if runs is not None else []
    merge_lock = merge_lock or asyncio.Lock()
    gate_log = repo / ".factory" / "gate.jsonl"
    out = Outcome(feat.id, False, "", branch=G.branch_for(feat.id))

    def fail(note: str) -> Outcome:
        out.ok, out.note = False, note
        return out

    async with sem:
        need, counted, wt = cfg.feature_budget_usd, 0.0, None
        if budget is not None and not await budget.reserve(need):
            out.started = False
            out.note = (f"not started. The run budget of {budget.limit:.2f} USD (run_budget_usd) has "
                        f"{budget.left:.2f} left, and one feature can need {need:.2f}. The next run picks it up.")
            return out
        try:
            wt = G.add_worktree(repo, feat.id, cfg.base_branch)
            left_alone = flagged_files(wt)   # files git already passes over here, as in a sparse checkout
            before = F.load(wt)
            if shared_log is not None and shared_log.exists():
                shutil.copyfile(shared_log, wt / LOG_FILE)
            progress_before = _read(wt / "progress.md")
            task = (
                f"FEATURE {feat.id}: {feat.description}\n"
                f"DONE RULES (all must hold):\n" + "\n".join(f"- {s}" for s in feat.steps) +
                (f"\n\nLAST TRY FAILED BECAUSE:\n{feat.last_reason}" if feat.last_reason else "")
            )
            b = await run_agent("builder", task, wt, cfg, BUILD_TOOLS, feat.id,
                                cfg.builder_max_turns, cfg.builder_budget_usd, read_only=False, repo=repo)
            out.cost += b.cost
            counted += counted_cost(b, cfg.builder_budget_usd)
            runs.append(b)
            out.notes = new_lines(progress_before, _read(wt / "progress.md"))
            early = stopped_early(b)
            if early:  # a builder that did not finish is not judged: no gate run, no inspector, no more spend
                return fail(f"Builder stopped early ({early}): {_last_line(b.text)}")
            try:
                problems = F.check_no_tampering(before, F.load(wt))
            except F.FeatureListError as e:
                problems = [f"the file can no longer be read ({e})"]
            if problems:
                return fail("Feature list tampered: " + "; ".join(problems))
            G.stay_on_branch(wt, out.branch)
            G.restore_owned(wt, cfg.base_branch, ["progress.md", F.STATE_FILE])
            G.commit_all(wt, f"factory: build {feat.id}")
            if not G.has_changes(wt, cfg.base_branch):
                return fail("Builder made no change.")

            if cfg.diff_checks:
                found = diff_problems(wt, cfg.base_branch, fixture_paths=cfg.fixture_paths, gate_inputs=cfg.gate_inputs,
                                      test_command=cfg.test_command, left_alone=left_alone)
                _gate_log(gate_log, {"kind": "diff", "feature": feat.id, "passed": not found, "problems": found})
                if found:
                    more = f" (and {len(found) - 1} more)" if len(found) > 1 else ""
                    return fail(f"The gate read the diff and found a lowered bar: {found[0]}{more}\n"
                                + "\n".join(f"- {p}" for p in found))

            passed, tail = await asyncio.to_thread(run_gate, wt, cfg.test_command, cfg.gate_runs, gate_log,
                                                   feat.id, cfg.gate_timeout_s)
            if not passed:
                return fail(f"Tests failed at the gate: {_last_line(tail)}\n" + tail)

            i = await run_agent("inspector", task + "\n\nInspect this feature now.", wt, cfg, INSPECT_TOOLS,
                                feat.id, cfg.inspector_max_turns, cfg.inspector_budget_usd, read_only=True,
                                output_format={"type": "json_schema", "schema": VERDICT_SCHEMA}, repo=repo)
            out.cost += i.cost
            counted += counted_cost(i, cfg.inspector_budget_usd)
            runs.append(i)
            early = stopped_early(i)
            if early:
                return fail(f"Inspector stopped early ({early}): {_last_line(i.text)}")
            verdict = i.structured or _parse_verdict(i.text)
            if not verdict or verdict.get("verdict") != "pass":
                reasons = "; ".join((verdict or {}).get("reasons", [])) or i.text[-800:]
                return fail("Inspector failed it: " + reasons)
            if G.git(wt, "status", "--porcelain"):  # the inspector reads; anything it left behind is not part of the work
                G.git(wt, "reset", "--hard", "-q", check=False)
                G.git(wt, "clean", "-fdq", check=False)

            # The gate, not the agent, flips the feature to passing, on the task branch.
            gated = F.load(wt)
            for g in gated:
                if g.id == feat.id:
                    g.passes = True
            F.save(wt, gated)
            G.commit_all(wt, f"factory: gate passed {feat.id}")
            if cfg.merge == "local":
                async with merge_lock:
                    merged, why = await asyncio.to_thread(_merge_and_regate, repo, out.branch, feat.id, cfg, base_start)
                if not merged:
                    return fail(why)
            out.ok, out.note = True, f"passed tests and inspection on {out.branch}"
            return out
        finally:
            if wt is not None:
                G.remove_worktree(repo, wt)
            if budget is not None:
                await budget.settle(need, counted)


def _parse_verdict(text: str) -> dict | None:
    for line in reversed(text.strip().splitlines()):
        line = line.strip().strip("`")
        if line.startswith("{") and '"verdict"' in line:
            try:
                return json.loads(line)
            except json.JSONDecodeError:
                return None
    return None


# ---------------------------------------------------------------- one run

def not_ready(repo: Path, cfg: Config) -> list[str]:
    """Reasons the factory cannot run here. An empty list means go."""
    if not G.is_repo(repo):
        return [f"{repo} is not a git repository. Run: git init -b {cfg.base_branch}"]
    problems = []
    branch = G.current_branch(repo)
    if branch != cfg.base_branch:
        shown = branch or "a detached HEAD"
        problems.append(f"The repository is on {shown}, but base_branch is {cfg.base_branch}. "
                        f"Switch to {cfg.base_branch}, or set base_branch in factory.toml.")
    if cfg.merge == "local" and G.has_commits(repo) and G.tracked_changes(repo):
        problems.append('merge = "local" needs a clean working tree. Commit or stash your changes first.')
    return problems


def missing_test_setup(repo: Path, cfg: Config, planning: bool = False) -> list[str]:
    """The files the test command names that no builder will have.

    A builder works on a copy of the last commit on the base branch, and the gate
    runs the tests there. A script that is only in your working tree is not in
    that copy. The builder would be paid, the gate could not start the tests, and
    the feature would use up a try. With `planning`, the files that the plan
    commit adds are left out.
    """
    missing = G.not_committed(repo, cfg.base_branch, cfg.gate_files)
    return [p for p in missing if not (planning and p in PLAN_FILES)]


def commit_command(paths: list[str]) -> str:
    return f"git add {' '.join(shlex.quote(p) for p in paths)} && git commit -m \"factory setup\""


def setup_problem(repo: Path, missing: list[str], cfg: Config) -> str:
    """What is wrong with a test setup that no builder will have, why it matters, and the fix."""
    gone = [p for p in missing if not (repo / p).exists()]
    there = [p for p in missing if p not in gone]
    parts = []
    if there:
        one = len(there) == 1
        parts.append(
            f"{', '.join(there)} {'is' if one else 'are'} not committed on {cfg.base_branch}, and the test command "
            f"`{cfg.test_command}` needs {'it' if one else 'them'}. Builders work on a copy of the last commit, "
            "so the gate could not run the tests and every feature would use up a try.\n"
            f"Run: {commit_command(there)}\n"
            "If a setup step creates the file, add it to .gitignore instead.")
    if gone:
        one = len(gone) == 1
        parts.append(
            f"{', '.join(gone)} {'is' if one else 'are'} missing, and the test command `{cfg.test_command}` needs "
            f"{'it' if one else 'them'}. Add the file and commit it, or change test_command in factory.toml."
            + (" `factory init` writes init.sh." if "init.sh" in gone else ""))
    return "\n".join(parts)


def write_summary(repo: Path, cfg: Config, outcomes: list[Outcome], total: float, started: float,
                  plan: dict | None = None) -> dict:
    """A machine-readable record of the run, for dashboards and chat hooks.

    `plan` is set for a run that only wrote a plan (state = "branch"): how many features, and on which branch.
    """
    summary = {
        "started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(started)),
        "seconds": round(time.time() - started, 1),
        "cost_usd": round(total, 2),
        "run_budget_usd": cfg.run_budget_usd,
        "passed": sum(o.ok for o in outcomes),
        "failed": sum(o.started and not o.ok for o in outcomes),
        "not_started": sum(not o.started for o in outcomes),
        "features": [{"id": o.feature_id, "result": "pass" if o.ok else "fail" if o.started else "not started",
                      "note": o.note.splitlines()[0][:300],
                      "cost_usd": round(o.cost, 2),
                      "branch": o.branch if o.ok and cfg.merge == "branch" else ""} for o in outcomes],
    }
    if plan:
        summary["plan"] = plan
    path = repo / ".factory" / "last_run.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(summary, indent=2) + "\n")
    return summary


def notify(summary: dict) -> None:
    """POST the run summary to FACTORY_WEBHOOK_URL when it is set. Slack and Teams read the "text" field."""
    url = os.environ.get("FACTORY_WEBHOOK_URL", "").strip()
    if not url:
        return
    marks = {"pass": "PASS", "fail": "FAIL", "not started": "WAIT"}
    lines = [f"{marks.get(f['result'], 'FAIL')} {f['id']}: {f['note']}" for f in summary["features"]]
    waiting = f", {summary['not_started']} not started (run budget)" if summary.get("not_started") else ""
    text = (f"software-factory: {summary['passed']} passed, {summary['failed']} failed{waiting}, "
            f"about {summary['cost_usd']:.2f} USD\n" + "\n".join(lines))
    if summary.get("plan"):
        text = (f"software-factory: a plan with {summary['plan']['features']} features waits for review on "
                f"{summary['plan']['branch']}, about {summary['cost_usd']:.2f} USD")
    body = json.dumps({"text": text, **summary}).encode()
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
    try:
        urllib.request.urlopen(req, timeout=10).close()
    except Exception as e:  # a chat hook must never fail the run
        print(f"warning: the webhook did not accept the run summary: {e}", file=sys.stderr)


def _plan_waits_now(repo: Path, cfg: Config, store: RunState, plan_run: RunResult, feats: list[F.Feature],
                    started: float) -> int:
    """state = "branch": the end of a run that wrote the plan. Nothing is built before a person merges it."""
    log_progress(store.dir, f"PLAN wrote {len(feats)} features, all failing. The plan waits for review on {PLAN_BRANCH}.")
    write_cost_report(store.dir, [("plan", plan_run, True)])
    saved = _save_log(store, "factory: plan")
    print(f"PLAN {len(feats)} features, on the branch {PLAN_BRANCH}. Open a pull request for it into "
          f"{cfg.base_branch}: `factory pr-body plan` prints the text. Nothing is built until it is merged.")
    missing = G.not_committed(repo, PLAN_BRANCH, cfg.gate_files)
    if missing:
        print(f"warning: the plan has no {', '.join(missing)}, and the test command `{cfg.test_command}` needs "
              f"{'it' if len(missing) == 1 else 'them'}. Add {'it' if len(missing) == 1 else 'them'} to {PLAN_BRANCH} "
              "before you merge, or no builder can start.", file=sys.stderr)
    print(f"Spent about {plan_run.cost:.2f} USD on the plan. Run budget: {cfg.run_budget_usd:.2f} USD.")
    notify(write_summary(repo, cfg, [], plan_run.cost, started, plan={"features": len(feats), "branch": PLAN_BRANCH}))
    return EXIT_OK if saved else EXIT_NOT_READY


def _save_log(store: RunState, message: str) -> bool:
    """Commit the run log. A log that cannot be saved is said out loud: the next run would not know this one."""
    try:
        store.commit(message)
        return True
    except StateError as e:
        print(f"error: {e}", file=sys.stderr)
        return False


async def run(repo: Path, request: str | None, cfg: Config | None = None) -> int:
    repo = repo.resolve()
    started = time.time()
    try:
        cfg = cfg or Config.load(repo)
        cfg._validate()   # also for settings that a caller built in code
    except ConfigError as e:
        print(f"error: {e}", file=sys.stderr)
        return EXIT_NOT_READY
    for w in cfg.warnings:
        print(f"warning: {w}", file=sys.stderr)
    problems = not_ready(repo, cfg)
    if problems:
        for p in problems:
            print(f"error: {p}", file=sys.stderr)
        return EXIT_NOT_READY
    G.ignore_factory_dir(repo)
    store = RunState(repo, cfg)
    try:
        store.open()
    except StateError as e:
        print(f"error: {e}\nNo agent ran.", file=sys.stderr)
        return EXIT_NOT_READY
    planned = (repo / F.FILE).exists()
    if store.on_branch and planned:
        G.delete_branch(repo, PLAN_BRANCH)   # the plan is on the base branch now: its branch has done its work
    elif store.plan_waits():
        print(f"The plan waits for review on {PLAN_BRANCH}. Merge its pull request into {cfg.base_branch}, "
              "then run again. No agent ran.")
        return EXIT_OK
    if request and not planned:   # this run plans first: check before the planner is paid
        missing = missing_test_setup(repo, cfg, planning=True)
        if missing:
            print(f"error: {setup_problem(repo, missing, cfg)}\nNo agent ran.", file=sys.stderr)
            return EXIT_NOT_READY
    budget = RunBudget(cfg.run_budget_usd)
    plan_run: RunResult | None = None

    try:
        if request and store.on_branch and not planned:
            plan_run, plan = await plan_on_branch(repo, request, cfg, budget, store)
            return _plan_waits_now(repo, cfg, store, plan_run, plan, started)
        if request:
            plan_run = await intake_and_plan(repo, request, cfg, budget)
        feats = store.features(during_run=True)
    except AgentUnavailable as e:
        print(f"error: {e}", file=sys.stderr)
        return EXIT_AGENT_UNAVAILABLE
    except PlanError as e:
        print(f"error: {e}", file=sys.stderr)
        return EXIT_FEATURE_FAILED
    except F.FeatureListError as e:
        print(f"error: {e}", file=sys.stderr)
        return EXIT_NOT_READY
    if not feats:
        print(f'There is no {F.FILE} yet. Start with: factory run --request "what to build", '
              'or add one feature with: factory add "what a user can do"', file=sys.stderr)
        return EXIT_NOT_READY
    if store.on_branch and any(G.branch_for(f.id) == PLAN_BRANCH for f in feats):
        print(f'error: a feature uses the branch {PLAN_BRANCH}, which state = "branch" keeps for the plan. '
              f"Give that feature another id in {F.FILE}.", file=sys.stderr)
        return EXIT_NOT_READY

    pending = {f.id for f in feats if not f.passes and store.review_branch_exists(G.branch_for(f.id))}
    if pending:
        print("Waiting for review, skipped: " + ", ".join(sorted(pending)))
    todo = F.next_failing([f for f in feats if f.id not in pending], cfg.max_features_per_run, cfg.max_tries)
    if not todo:
        print("Nothing to build: every feature passes, waits for review, or is out of tries.")
        return EXIT_OK
    missing = missing_test_setup(repo, cfg)
    if missing:   # stop before a builder is paid for work that the gate cannot test
        print(f"error: {setup_problem(repo, missing, cfg)}\nNo builder ran and no feature was charged a try.",
              file=sys.stderr)
        if plan_run:   # the plan is committed and the planner was paid: keep its cost in the run log
            log_progress(store.dir, f"STOP no builder ran: the test setup is not on {cfg.base_branch} ({', '.join(missing)}).")
            write_cost_report(store.dir, [("plan", plan_run, True)])
            store.commit("factory: run log", names=(LOG_FILE,))
        return EXIT_NOT_READY

    sem = asyncio.Semaphore(cfg.parallel_builders)
    merge_lock = asyncio.Lock()
    base_start = G.head(repo)
    runs: dict[str, list[RunResult]] = {f.id: [] for f in todo}

    async def one(feat: F.Feature) -> Outcome:
        try:
            return await build_inspect_gate(repo, feat, cfg, sem, runs[feat.id], merge_lock, base_start, budget,
                                            store.dir / LOG_FILE if store.on_branch else None)
        except AgentUnavailable:
            raise
        except Exception as e:  # one broken feature must not take the others down
            return Outcome(feat.id, False, f"Factory error: {type(e).__name__}: {e}", branch=G.branch_for(feat.id))

    results = await asyncio.gather(*(one(f) for f in todo), return_exceptions=True)
    unavailable = [r for r in results if isinstance(r, AgentUnavailable)]
    if unavailable:
        for f in todo:
            G.delete_branch(repo, G.branch_for(f.id))
        print(f"error: {unavailable[0]}\nNo feature was charged a try.", file=sys.stderr)
        return EXIT_AGENT_UNAVAILABLE
    outcomes = [r if isinstance(r, Outcome) else
                Outcome(f.id, False, f"Factory error: {type(r).__name__}: {r}", branch=G.branch_for(f.id))
                for f, r in zip(todo, results)]

    by_id = {f.id: f for f in feats}
    total = plan_run.cost if plan_run else 0.0
    for o in outcomes:
        f = by_id[o.feature_id]
        if not o.started:   # the run budget had no room: nothing ran, so nothing is charged
            log_progress(store.dir, f"WAIT {o.feature_id}: {o.note}")
            print(f"WAIT {o.feature_id}: {o.note}")
            continue
        total += o.cost
        f.tries += 1
        if o.ok and cfg.merge == "local":
            f.passes = True  # merged: the gate's flip is now on the base branch
        f.last_reason = "" if o.ok else o.note[:1500]
        if not o.ok or cfg.merge == "local":
            G.delete_branch(repo, G.branch_for(o.feature_id))  # failed work never waits for review
        first = o.note.splitlines()[0] if o.note else ""
        log_progress(store.dir, f"{'PASS' if o.ok else 'FAIL'} {o.feature_id}: {first}")
        for note in o.notes:  # the builder's own words; a failed try is marked, so nobody reads it as fact
            log_progress(store.dir, f"NOTE {o.feature_id} (try {f.tries}{'' if o.ok else ', failed'}): {note}")
        print(f"{'PASS' if o.ok else 'FAIL'} {o.feature_id}: {first}")
    built = [o for o in outcomes if o.started]
    write_cost_report(store.dir, ([("plan", plan_run, True)] if plan_run else [])
                      + [(o.feature_id, r, o.ok) for o in built for r in runs[o.feature_id]])
    F.save_state(store.dir, feats, {o.feature_id: "pass" if o.ok else "fail" for o in built})
    saved = _save_log(store, "factory: run log")
    print(f"Spent about {total:.2f} USD on {len(built)} features. Run budget: {cfg.run_budget_usd:.2f} USD.")
    notify(write_summary(repo, cfg, outcomes, total, started))
    if not saved:
        return EXIT_NOT_READY
    return EXIT_OK if all(o.ok for o in built) else EXIT_FEATURE_FAILED
