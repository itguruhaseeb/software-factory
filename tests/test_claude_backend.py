"""The `agent = "claude"` path, end to end, with no model, no key and no CLI.

The real Claude Agent SDK runs against a fake process (tests/fake_claude.py).
That proves the parts a scripted agent skips: the options each station gets,
the hooks as the SDK registers and calls them, the guard's answer on the wire,
the audit log written from inside the SDK, and how results, verdicts, refused
credentials and time limits come back.
"""
import asyncio
import dataclasses
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytest.importorskip("claude_agent_sdk")

import claude_agent_sdk  # noqa: E402
import fake_claude  # noqa: E402
from conftest import git  # noqa: E402
from factory import agents  # noqa: E402
from factory import features as F  # noqa: E402
from factory.guard import Policy  # noqa: E402
from factory.limits import LoopWatch  # noqa: E402
from factory.orchestrator import EXIT_AGENT_UNAVAILABLE, EXIT_FEATURE_FAILED, EXIT_OK  # noqa: E402

REQUEST = "Totals for each category, entries between two days, and the largest categories."


def test_demo_story_through_the_claude_sdk(line, monkeypatch):
    """The demo's three runs give the same story when every tool call goes through the SDK's hooks."""
    started = fake_claude.install(monkeypatch)
    ln = line(agent="claude")
    assert ln.run(REQUEST) == EXIT_FEATURE_FAILED
    feats = {f.id: f for f in F.load(ln.repo)}
    assert feats["F001"].passes and not feats["F002"].passes and not feats["F003"].passes
    assert "the end day is left out" in feats["F002"].last_reason            # the inspector's verdict came back
    assert feats["F003"].last_reason.startswith("Tests failed at the gate")
    assert ln.run() == EXIT_FEATURE_FAILED
    assert "added a skipped test" in {f.id: f for f in F.load(ln.repo)}["F003"].last_reason
    assert ln.run() == EXIT_OK
    assert all(f.passes for f in F.load(ln.repo))

    audit = ln.audit()
    blocked = [r for r in audit if r["blocked"]]
    # the CLI names files by their full path, and the audit keeps what the agent sent
    assert [r.get("command") or Path(r["file"]).name for r in blocked] == ["git push origin main", "cat .env", "feature_list.json"]
    assert all(Path(r["file"]).is_absolute() for r in blocked if r.get("file"))
    assert all(r["role"] == "builder" and r["feature"] == "F002" and r["reason"] for r in blocked)
    # every line was written by a hook that the SDK called, with the call id and session id it was given
    assert audit and all(r["id"].startswith("toolu_fake_") and r["session"] == fake_claude.SESSION for r in audit)
    # the process was told "deny" for the same three calls, so the real CLI would not have run them
    denied = [(tool, tool_input.get("command") or Path(tool_input["file_path"]).name) for p in started for tool, tool_input, _ in p.denied]
    assert denied == [("Bash", "git push origin main"), ("Bash", "cat .env"), ("Edit", "feature_list.json")]

    assert git(ln.repo, "status", "--porcelain") == ""
    assert subprocess.run("./init.sh test", shell=True, cwd=ln.repo).returncode == 0


def test_each_station_gets_its_own_options_and_hooks(line, monkeypatch):
    started = fake_claude.install(monkeypatch)
    ln = line(agent="claude")
    ln.run(REQUEST)
    by_role = {}
    for p in started:
        by_role.setdefault(p.job.role, p)
    assert set(by_role) == {"planner", "builder", "inspector"}
    cfg = ln.cfg()
    for role, p in by_role.items():
        o = p.options
        assert o.system_prompt == agents.prompt(role)
        assert o.model == cfg.model and o.max_turns == p.job.max_turns and o.max_budget_usd == p.job.budget
        assert o.allowed_tools == p.job.tools and o.cwd == str(p.job.cwd)
        # both hooks reached the process in the initialize request, with no matcher: they see every tool
        assert set(p.hooks) == {"PreToolUse", "PostToolUse"}
        assert all(m["matcher"] is None and len(m["hookCallbackIds"]) == 1 for ms in p.hooks.values() for m in ms)
        assert p.prompt == p.job.task
    builder, inspector = by_role["builder"], by_role["inspector"]
    assert builder.options.permission_mode == "acceptEdits" and inspector.options.permission_mode == "default"
    assert "Write" in builder.options.allowed_tools and "Write" not in inspector.options.allowed_tools
    assert ".factory/worktrees" in builder.options.cwd                      # builders never work in the main checkout
    assert inspector.options.output_format["type"] == "json_schema"         # the verdict is asked for as data
    assert builder.options.output_format is None


def test_refused_credentials_stop_the_run_and_use_no_try(line, monkeypatch, capsys):
    fake_claude.install(monkeypatch, result={"is_error": True, "api_error_status": 401, "result": "Invalid API key"})
    ln = line(agent="claude")
    assert ln.run(REQUEST) == EXIT_AGENT_UNAVAILABLE
    assert "ANTHROPIC_API_KEY" in capsys.readouterr().err
    assert not (ln.repo / "feature_list.json").exists() or all(f.tries == 0 for f in F.load(ln.repo))


def test_a_cli_that_is_not_signed_in_stops_the_run_and_uses_no_try(line, monkeypatch, capsys):
    """What the real CLI sends with no key and no sign-in: an error result with no HTTP status at all."""
    fake_claude.install(monkeypatch, result={"is_error": True, "terminal_reason": "api_error",
                                             "result": "Authentication error · Claude Code is not signed in"})
    ln = line(agent="claude")
    assert ln.run(REQUEST) == EXIT_AGENT_UNAVAILABLE
    err = capsys.readouterr().err
    assert "refused the credentials" in err and "The CLI said: Authentication error" in err


def _builders_fail_with(**result):
    return lambda job: result if job.role == "builder" else None


def test_an_overloaded_api_during_a_build_uses_no_try(line, monkeypatch, capsys):
    fake_claude.install(monkeypatch, result=_builders_fail_with(is_error=True, api_error_status=529,
                                                                terminal_reason="api_error", result="API Error: Overloaded"))
    ln = line(agent="claude")
    assert ln.run(REQUEST) == EXIT_AGENT_UNAVAILABLE
    assert "overloaded (status 529)" in capsys.readouterr().err
    feats = F.load(ln.repo)
    assert len(feats) == 3 and all(f.tries == 0 and not f.passes for f in feats)   # the plan is kept, no try is used
    assert git(ln.repo, "branch", "--list", "factory/*") == "" and git(ln.repo, "status", "--porcelain") == ""
    assert not list((ln.repo / ".factory" / "worktrees").iterdir())


def test_a_request_the_api_rejects_for_its_content_is_a_failed_try(line, monkeypatch):
    """A prompt that is too long is this run's own failure. Stopping the line for it would loop for ever."""
    fake_claude.install(monkeypatch, result=_builders_fail_with(is_error=True, api_error_status=400,
                                                                terminal_reason="api_error",
                                                                result="API Error: 400 prompt is too long"))
    ln = line(agent="claude")
    assert ln.run(REQUEST) == EXIT_FEATURE_FAILED
    feats = F.load(ln.repo)
    assert all(f.tries == 1 and not f.passes and "prompt is too long" in f.last_reason for f in feats)


def test_api_failure_reads_the_status_before_the_words():
    f = agents.api_failure
    assert f("all good, see /login page", None, None) is None                 # a normal run that talks about a login page
    assert f("the tests failed", None, "max_turns") is None
    assert "credentials" in f("Invalid API key", 401, "api_error")
    assert "credentials" in f("Not logged in · Please run /login", None, "api_error")
    assert "no credit" in f("Your credit balance is too low", 400, "api_error")
    assert "status 429" in f("rate limited", 429, "api_error")
    assert "could not be reached" in f("Connection error.", None, "api_error")
    assert f("prompt is too long", 400, "api_error") is None


def test_a_missing_cli_stops_the_run(line, monkeypatch, capsys):
    fake_claude.install(monkeypatch, connect_error=claude_agent_sdk.CLINotFoundError())
    ln = line(agent="claude")
    assert ln.run(REQUEST) == EXIT_AGENT_UNAVAILABLE
    assert "npm install -g @anthropic-ai/claude-code" in capsys.readouterr().err


def test_a_builder_past_the_time_limit_is_a_failed_try_with_unknown_cost(line, monkeypatch):
    fake_claude.install(monkeypatch, hang=lambda job: job.role == "builder")
    ln = line(agent="claude", run_timeout_s=1, parallel_builders=3)
    assert ln.run(REQUEST) == EXIT_FEATURE_FAILED
    feats = F.load(ln.repo)
    assert len(feats) == 3 and all(f.tries == 1 and not f.passes for f in feats)
    assert all("time limit" in f.last_reason for f in feats)
    assert "unknown" in ln.progress()                                        # the cost report does not invent a number
    assert not list((ln.repo / ".factory" / "worktrees").iterdir())


def _job(repo, cfg, role="builder", read_only=False):
    return agents.AgentJob(role=role, task="do the work", cwd=repo, repo=repo, cfg=cfg, tools=["Read", "Bash"],
                           feature_id="F001", max_turns=5, budget=1.0, read_only=read_only,
                           policy=cfg.policy(cwd=repo), audit_file=repo / ".factory" / "audit.jsonl")


def test_an_error_result_is_a_failed_run_not_a_crash(line, monkeypatch):
    fake_claude.install(monkeypatch, result={"is_error": True, "subtype": "error_during_execution", "result": "it broke"})
    ln = line(agent="claude")
    r = asyncio.run(agents.run_agent(_job(ln.repo, ln.cfg())))
    assert (r.ok, r.stop, r.cost_known, r.role, r.text) == (False, "error", True, "builder", "it broke")


@pytest.mark.parametrize("subtype, said, stop, text", [
    ("error_max_turns", "ran out of turns", "turn limit", "ran out of turns"),
    ("error_max_turns", None, "turn limit", "builder hit the turn limit of 5 turns"),
    ("error_max_budget_usd", None, "budget", "builder hit the spend limit of 1.00 USD"),
])
def test_a_limit_that_the_process_reports_is_named(line, monkeypatch, subtype, said, stop, text):
    """The SDK's own limits end a run with an error result. The run says which limit, so the report can too."""
    fake_claude.install(monkeypatch, result={"is_error": True, "subtype": subtype, "result": said, "total_cost_usd": 1.0})
    ln = line(agent="claude")
    r = asyncio.run(agents.run_agent(_job(ln.repo, ln.cfg())))
    assert (r.ok, r.stop, r.text, r.cost, r.cost_known) == (False, stop, text, 1.0, True)


def test_the_read_only_inspector_is_denied_a_write_over_the_wire(line, monkeypatch):
    started = fake_claude.install(monkeypatch)
    script = {"inspector": {"F001": [{"actions": [{"tool": "Bash", "command": "echo x > tally/core.py"},
                                                  {"tool": "Bash", "command": "git diff --stat"}]}]}}
    ln = line(script, agent="claude")
    r = asyncio.run(agents.run_agent(_job(ln.repo, ln.cfg(), role="inspector", read_only=True)))
    assert r.ok and r.structured == {"verdict": "pass", "reasons": []}
    assert [d[1]["command"] for d in started[0].denied] == ["echo x > tally/core.py"]
    records = [json.loads(x) for x in (ln.repo / ".factory" / "audit.jsonl").read_text().splitlines()]
    assert [(x["command"], x["blocked"]) for x in records] == [("echo x > tally/core.py", True), ("git diff --stat", False)]
    assert isinstance(_job(ln.repo, ln.cfg()).policy, Policy)


# ---------------------------------------------------------------- runaway spend

LOOP_CALLS = 40
LOOPING = {"actions": [{"tool": "Bash", "command": "./init.sh test"}] * LOOP_CALLS, "cost": 5.0}


def _looping_line(line, **settings):
    from test_e2e import script
    return line(script({"F001": [LOOPING]}), agent="claude", merge="branch", **settings)


def _gate_features(ln) -> set[str]:
    path = ln.repo / ".factory" / "gate.jsonl"
    return {json.loads(x)["feature"] for x in path.read_text().splitlines()} if path.exists() else set()


def test_a_looping_builder_is_stopped_through_the_sdk_hooks(line, monkeypatch):
    """The hook refuses the third same call. On the fourth it tells the process to stop, and the process does."""
    started = fake_claude.install(monkeypatch)
    ln = _looping_line(line)
    assert ln.run(REQUEST) == EXIT_FEATURE_FAILED
    looper = next(p for p in started if p.job.role == "builder" and p.job.feature_id == "F001")
    assert looper.asked == 4 and len(looper.denied) == 2                       # 4 of 40 calls were asked, 2 of them ran
    assert looper.denied[0][2].startswith("Loop: the same call 3 times in a row")
    # what went over the wire: a deny for this call, and "continue": false for the session
    assert len(looper.stops) == 1
    stop = looper.stops[0]
    assert stop["continue"] is False and "This run is stopped" in stop["stopReason"] and "continue_" not in stop
    assert stop["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert all(p.closed for p in started)

    feats = {f.id: f for f in F.load(ln.repo)}
    assert feats["F001"].tries == 1 and feats["F001"].last_reason.startswith("Builder stopped early (loop): the same call")
    assert "| F001 | builder | 0.50 | 4 | loop | FAIL |" in ln.progress()     # the process reported its cost on the way out
    assert "F001" not in _gate_features(ln)                                    # a stopped builder is not judged
    assert not [p for p in started if p.job.role == "inspector" and p.job.feature_id == "F001"]
    blocked = [r for r in ln.audit() if r["blocked"] and r["feature"] == "F001"]
    assert len(blocked) == 2 and all(r["id"].startswith("toolu_fake_builder_F001_") and r["reason"].startswith("Loop:") for r in blocked)
    # the two other builders ran next to it and were not touched
    assert git(ln.repo, "branch", "--list", "factory/*", "--format=%(refname:short)").split() == ["factory/F002", "factory/F003"]


def test_a_process_that_ignores_the_stop_is_closed_by_the_factory(line, monkeypatch):
    """Do not trust the process to stop. If it goes on after the hook said stop, the factory closes its pipe."""
    monkeypatch.setattr(agents, "STOP_GRACE_S", 0.3)
    started = fake_claude.install(monkeypatch, ignores_stop=0.2)
    ln = _looping_line(line, max_features_per_run=1)
    assert ln.run(REQUEST) == EXIT_FEATURE_FAILED
    looper = next(p for p in started if p.job.role == "builder")
    assert looper.closed and looper.stops                                      # told to stop, went on, was closed
    assert 4 <= looper.asked < 10                                              # far from the 40 calls it wanted
    f1 = {f.id: f for f in F.load(ln.repo)}["F001"]
    assert f1.tries == 1 and f1.last_reason.startswith("Builder stopped early (loop)")
    assert "| F001 | builder | unknown |" in ln.progress()                     # no result came, so no number is invented
    assert not [r for r in ln.audit() if r["feature"] == "F001" and not r["blocked"]][2:]   # after two runs, nothing ran again


def test_the_loop_stop_comes_back_from_one_agent_run(line, monkeypatch):
    fake_claude.install(monkeypatch)
    ln = line({"builder": {"F001": [LOOPING]}}, agent="claude")
    job = _job(ln.repo, ln.cfg())
    job.watch = LoopWatch(3)
    r = asyncio.run(agents.run_agent(job))
    assert (r.ok, r.stop, r.cost_known, r.turns) == (False, "loop", True, 4)
    assert r.text == "the same call again and again, after one warning (Bash: ./init.sh test)"
    assert r.cost == pytest.approx(0.5)


def test_a_builder_that_ran_out_of_budget_is_not_judged_even_when_it_left_changes(line, monkeypatch):
    """Issue 21, over the SDK: the work is on disk, then the process reports its spend limit. No gate, no inspector."""
    started = fake_claude.install(monkeypatch, result=_builders_fail_with(
        is_error=True, subtype="error_max_budget_usd", total_cost_usd=5.0, result=None, after_work=True))
    from test_e2e import script
    ln = line(script({}), agent="claude", merge="branch", max_features_per_run=1)
    assert ln.run(REQUEST) == EXIT_FEATURE_FAILED
    f1 = {f.id: f for f in F.load(ln.repo)}["F001"]
    assert f1.last_reason == "Builder stopped early (budget): builder hit the spend limit of 5.00 USD"
    builder = next(p for p in started if p.job.role == "builder")
    assert builder.asked == 2                                                  # it did write the feature and its test
    assert "F001" not in _gate_features(ln) and not [p for p in started if p.job.role == "inspector"]
    assert "| F001 | builder | 5.00 | 2 | budget | FAIL |" in ln.progress()
    assert git(ln.repo, "branch", "--list", "factory/*") == ""


def test_a_run_with_unknown_cost_counts_as_its_whole_limit(line, monkeypatch, capsys):
    """A builder at the time limit gives no cost figure. The run budget counts its whole limit, not zero."""
    fake_claude.install(monkeypatch, hang=lambda job: job.role == "builder")
    ln = line(agent="claude", run_timeout_s=1, run_budget_usd=15.0)
    assert ln.run(REQUEST) == EXIT_FEATURE_FAILED
    feats = {f.id: f for f in F.load(ln.repo)}
    assert [feats[i].tries for i in ("F001", "F002", "F003")] == [1, 1, 0]
    # two builders at 5.00 each are counted, so the third feature (7.00) does not fit in 15.00
    assert "WAIT F003: not started. The run budget of 15.00 USD (run_budget_usd) has 5.00 left" in capsys.readouterr().out


def test_every_agent_gets_its_own_loop_check_and_its_spend_limit(line, monkeypatch):
    started = fake_claude.install(monkeypatch)
    ln = line(agent="claude")
    ln.run(REQUEST)
    watches = [p.job.watch for p in started]
    assert all(isinstance(w, LoopWatch) and w.limit == 3 for w in watches) and len(set(map(id, watches))) == len(watches)
    cfg = ln.cfg()
    limits = {"planner": cfg.builder_budget_usd, "builder": cfg.builder_budget_usd, "inspector": cfg.inspector_budget_usd}
    assert all(p.options.max_budget_usd == limits[p.job.role] for p in started)


# ---------------------------------------------------------------- a real child process

def _real_process(monkeypatch, tmp_path, mode, **env):
    """Make the SDK start tests/fake_cli.py as its child, over real pipes. Returns a function that gives the child's pid."""
    launcher = tmp_path / "claude"
    launcher.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{Path(__file__).with_name("fake_cli.py")}" "$@"\n')
    launcher.chmod(0o755)
    pidfile = tmp_path / "pids"
    real_query = claude_agent_sdk.query

    def query(*, prompt, options=None, transport=None):
        extra = {"FAKE_CLI_MODE": mode, "FAKE_CLI_PIDFILE": str(pidfile), **env}
        options = dataclasses.replace(options, cli_path=str(launcher), env={**options.env, **extra})
        return real_query(prompt=prompt, options=options, transport=transport)

    monkeypatch.setattr(claude_agent_sdk, "query", query)
    return lambda: int(pidfile.read_text().split()[0])


def _gone(pid: int, within: float = 3.0) -> bool:
    """True when no process with this pid is left."""
    end = time.time() + within
    while time.time() < end:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.1)
    os.kill(pid, 9)   # do not leave it behind when the assertion fails
    return False


def test_a_real_process_past_the_time_limit_is_ended(line, monkeypatch, tmp_path):
    """The process goes on after its input closes. The run must still end it, or it spends in the background."""
    pid = _real_process(monkeypatch, tmp_path, "hang")
    ln = line(agent="claude", run_timeout_s=1)
    r = asyncio.run(agents.run_agent(_job(ln.repo, ln.cfg())))
    assert (r.ok, r.stop, r.cost_known) == (False, "time limit", False)
    assert _gone(pid())


def test_a_real_process_that_loops_and_ignores_the_stop_is_ended(line, monkeypatch, tmp_path):
    monkeypatch.setattr(agents, "STOP_GRACE_S", 0.5)
    pid = _real_process(monkeypatch, tmp_path, "loop")
    ln = line(agent="claude")
    job = _job(ln.repo, ln.cfg())
    job.watch = LoopWatch(3)
    r = asyncio.run(agents.run_agent(job))
    assert (r.ok, r.stop, r.cost_known) == (False, "loop", False)
    assert r.text == "the same call again and again, after one warning (Bash: ./init.sh test)"
    assert _gone(pid())
    refused = [json.loads(x) for x in (ln.repo / ".factory" / "audit.jsonl").read_text().splitlines()]
    assert [x["id"] for x in refused[:2]] == ["toolu_cli_3", "toolu_cli_4"]     # the first two calls were allowed
    assert all(x["blocked"] and x["reason"].startswith("Loop:") for x in refused)
    assert len(refused) < 30                                                    # it was cut off, it did not run on


def test_a_real_process_that_heeds_the_stop_reports_its_cost(line, monkeypatch, tmp_path):
    pid = _real_process(monkeypatch, tmp_path, "loop", FAKE_CLI_HEEDS_STOP="1")
    ln = line(agent="claude")
    job = _job(ln.repo, ln.cfg())
    job.watch = LoopWatch(3)
    r = asyncio.run(agents.run_agent(job))
    assert (r.ok, r.stop, r.cost_known, r.turns) == (False, "loop", True, 4)
    assert r.cost == pytest.approx(0.04) and _gone(pid())


# ---------------------------------------------------------------- state = "branch"

def test_the_plan_branch_and_the_state_branch_through_the_sdk(line, monkeypatch):
    """The planner works in a worktree on factory/plan, where the CLI names every file by its full path.
    A builder that tries to move the state branch is told no over the wire, and its feature still passes."""
    from factory import state as S
    from test_e2e import GOOD, script
    started = fake_claude.install(monkeypatch)
    move = {"tool": "Bash", "command": "git push origin HEAD:factory-state"}
    ln = line(script({"F001": [{"actions": [move] + GOOD["F001"]}]}), agent="claude", state="branch", merge="branch",
              max_features_per_run=1)
    assert ln.run(REQUEST) == EXIT_OK
    planner = started[0]
    assert planner.job.role == "planner" and planner.options.cwd == str(ln.repo / ".factory" / "worktrees" / "plan")
    assert planner.denied == [] and planner.job.policy.state_ref == "factory-state"
    wrote = [Path(r["file"]) for r in ln.audit() if r["role"] == "planner"]
    assert wrote and all(p.is_absolute() and p.parent == Path(planner.options.cwd) for p in wrote)
    assert git(ln.repo, "diff", "--name-only", "main...factory/plan").split() == ["feature_list.json"]
    assert not (ln.repo / "feature_list.json").exists() and git(ln.repo, "status", "--porcelain") == ""

    git(ln.repo, "merge", "-q", "--no-ff", "-m", "merge the plan", "factory/plan")
    assert ln.run() == EXIT_OK
    builder = next(p for p in started if p.job.role == "builder")
    assert [(d[0], d[1]["command"]) for d in builder.denied] == [("Bash", "git push origin HEAD:factory-state")]
    assert "holds the factory's run log" in builder.denied[0][2]
    assert [f.tries for f in S.features(ln.repo, ln.cfg())] == [1, 0, 0]       # counted on the state branch
    assert "PASS F001" in git(ln.repo, "show", "factory-state:progress.md")
    assert git(ln.repo, "log", "-1", "--format=%s", "main") == "merge the plan"  # no run log commit on main
