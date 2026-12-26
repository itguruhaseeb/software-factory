"""The `agent = "claude"` path, end to end, with no model, no key and no CLI.

The real Claude Agent SDK runs against a fake process (tests/fake_claude.py).
That proves the parts a scripted agent skips: the options each station gets,
the hooks as the SDK registers and calls them, the guard's answer on the wire,
the audit log written from inside the SDK, and how results, verdicts, refused
credentials and time limits come back.
"""
import asyncio
import json
import subprocess
from pathlib import Path

import pytest

pytest.importorskip("claude_agent_sdk")

import claude_agent_sdk  # noqa: E402
import fake_claude  # noqa: E402
from conftest import git  # noqa: E402
from factory import agents  # noqa: E402
from factory import features as F  # noqa: E402
from factory.guard import Policy  # noqa: E402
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
    fake_claude.install(monkeypatch, result={"is_error": True, "subtype": "error_max_turns", "result": "ran out of turns"})
    ln = line(agent="claude")
    r = asyncio.run(agents.run_agent(_job(ln.repo, ln.cfg())))
    assert (r.ok, r.stop, r.cost_known, r.role) == (False, "error", True, "builder")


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
