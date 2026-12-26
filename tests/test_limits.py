"""The limits that stop a run that is going wrong: the loop check and the run budget."""
import asyncio
import json
import random

import pytest

from factory.config import Config, ConfigError
from factory.hooks import make_pre_tool_use
from factory.limits import MAX_CYCLE, LoopWatch, RunBudget

TEST = {"command": "./init.sh test"}


def bash(command):
    return ("Bash", {"command": command})


def edit(n):
    return ("Edit", {"file_path": "tally/core.py", "old_string": f"v{n}", "new_string": f"v{n + 1}"})


# ---------------------------------------------------------------- the loop check

def test_the_third_same_call_in_a_row_is_refused_and_the_next_loop_stops_the_run():
    w = LoopWatch(3)
    assert w.see("Bash", TEST) == "" and w.see("Bash", TEST) == ""
    warning = w.see("Bash", TEST)
    assert warning.startswith("Loop: the same call 3 times in a row") and "Bash: ./init.sh test" in warning
    assert not w.stopped                                  # one warning: the agent may change its approach
    last = w.see("Bash", TEST)
    assert "This run is stopped" in last
    assert w.stopped == "the same call again and again, after one warning (Bash: ./init.sh test)"


def test_work_between_two_calls_is_not_a_loop():
    """Edit, test, edit, test is how a builder works. The test command repeats, but something changed each time."""
    w = LoopWatch(3)
    for n in range(40):
        assert w.see(*edit(n)) == ""
        assert w.see("Bash", TEST) == ""
    assert w.loops == 0 and not w.stopped


def test_the_same_tool_with_another_input_is_another_call():
    w = LoopWatch(3)
    for n in range(40):
        assert w.see("Read", {"file_path": f"src/file_{n}.py"}) == ""
    assert w.loops == 0


@pytest.mark.parametrize("size", range(2, MAX_CYCLE + 1))
def test_a_short_cycle_of_calls_is_a_loop_too(size):
    """Read a, read b, read a, read b: no call repeats the one before it, but the run goes nowhere."""
    w = LoopWatch(3)
    cycle = [("Read", {"file_path": f"f{k}.py"}) for k in range(size)]
    answers = [w.see(*call) for _ in range(3) for call in cycle]
    assert all(a == "" for a in answers[:-1])
    assert answers[-1].startswith(f"Loop: the same {size} calls 3 times in a row") and not w.stopped
    assert "This run is stopped" in w.see(*cycle[0]) and w.stopped


def test_a_loop_after_a_warning_stops_the_run_even_with_work_in_between():
    w = LoopWatch(3)
    for _ in range(3):
        w.see("Bash", TEST)
    assert w.loops == 1 and not w.stopped
    assert w.see(*edit(1)) == "" and w.see(*bash("git status")) == ""     # the agent moved on: fine
    assert [w.see(*bash("git status")) for _ in range(2)][-1] != ""        # and then looped again
    assert w.loops == 2 and "Bash: git status" in w.stopped


def test_the_limit_is_a_setting_and_zero_turns_the_check_off():
    w = LoopWatch(5)
    assert [bool(w.see("Bash", TEST)) for _ in range(5)] == [False] * 4 + [True]
    off = LoopWatch(0)
    assert all(off.see("Bash", TEST) == "" for _ in range(100)) and not off.stopped


def test_the_watch_tells_the_runner_once_when_the_run_must_stop():
    told = []
    w = LoopWatch(3)
    w.notify = lambda: told.append(1)
    for _ in range(3):
        w.see("Bash", TEST)
    assert told == []
    w.see("Bash", TEST)
    assert told == [1]


def test_the_watch_keeps_only_the_calls_a_loop_can_use():
    w = LoopWatch(3)
    for n in range(1000):
        w.see("Read", {"file_path": f"f{n}.py"})
    assert len(w._calls) == MAX_CYCLE * 3


def _hook(tmp_path, watch, read_only=False):
    audit = tmp_path / "audit.jsonl"
    hook = make_pre_tool_use(read_only, audit_file=audit, role="builder", feature_id="F001", watch=watch)

    def ask(tool, tool_input, n):
        return asyncio.run(hook({"tool_name": tool, "tool_input": tool_input, "session_id": "s"}, f"id{n}", None))

    return ask, lambda: [json.loads(x) for x in audit.read_text().splitlines()] if audit.exists() else []


def test_the_hook_refuses_the_loop_then_tells_the_process_to_stop(tmp_path):
    ask, audit = _hook(tmp_path, LoopWatch(3))
    assert ask("Bash", TEST, 1) == {} and ask("Bash", TEST, 2) == {}
    third = ask("Bash", TEST, 3)
    assert third["hookSpecificOutput"]["permissionDecision"] == "deny" and "continue_" not in third
    fourth = ask("Bash", TEST, 4)
    assert fourth["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert fourth["continue_"] is False and "This run is stopped" in fourth["stopReason"]
    assert [(r["id"], r["blocked"], r["reason"].split(":")[0]) for r in audit()] == [("id3", True, "Loop"), ("id4", True, "Loop")]


def test_a_blocked_call_that_is_asked_again_and_again_is_a_loop(tmp_path):
    """The guard refuses the push each time. The agent that keeps asking still burns a turn each time."""
    ask, audit = _hook(tmp_path, LoopWatch(3))
    push = {"command": "git push origin main"}
    first, second, third = (ask("Bash", push, n) for n in (1, 2, 3))
    assert "Loop" not in first["hookSpecificOutput"]["permissionDecisionReason"]      # the guard's own reason
    assert "Loop" not in second["hookSpecificOutput"]["permissionDecisionReason"]
    assert third["hookSpecificOutput"]["permissionDecisionReason"].startswith("Loop:")
    assert ask("Bash", push, 4)["continue_"] is False
    assert all(r["blocked"] for r in audit()) and len(audit()) == 4


def test_the_hook_without_a_watch_works_as_before(tmp_path):
    ask, audit = _hook(tmp_path, None)
    assert all(ask("Bash", TEST, n) == {} for n in range(10)) and audit() == []


# ---------------------------------------------------------------- the run budget

def test_work_starts_only_when_its_whole_limit_fits():
    async def story():
        b = RunBudget(15.0)
        assert await b.reserve(7.0) and await b.reserve(7.0)        # two features, 14 set aside
        third = asyncio.ensure_future(b.reserve(7.0))               # the third does not fit yet: it waits
        await asyncio.sleep(0.01)
        assert not third.done() and b.left == pytest.approx(1.0)
        await b.settle(7.0, 2.0)                                    # one feature ends, 2 spent, 5 comes back
        await asyncio.sleep(0.01)
        assert not third.done()                                     # 2 + 7 held + 7 is still over 15
        await b.settle(7.0, 3.0)                                    # the other ends: 5 spent, nothing held
        assert await third is True                                  # 5 + 7 fits
        return b
    b = asyncio.run(story())
    assert (b.counted, b.held) == (5.0, 7.0)


def test_work_is_refused_when_nothing_more_can_come_back():
    async def story():
        b = RunBudget(15.0)
        assert await b.reserve(7.0)
        await b.settle(7.0, 7.0)
        assert await b.reserve(7.0)
        await b.settle(7.0, 7.0)
        return b, await b.reserve(7.0)                              # 14 spent, nothing running, 7 can never fit
    b, started = asyncio.run(story())
    assert started is False and b.left == pytest.approx(1.0) and b.held == 0.0


def test_a_waiting_feature_is_refused_when_the_running_ones_spend_everything():
    async def story():
        b = RunBudget(15.0)
        await b.reserve(7.0), await b.reserve(7.0)
        third = asyncio.ensure_future(b.reserve(7.0))
        await asyncio.sleep(0.01)
        await b.settle(7.0, 7.0)
        await b.settle(7.0, 7.0)
        return await asyncio.wait_for(third, 1)
    assert asyncio.run(story()) is False


def test_the_run_limit_holds_with_many_features_at_once():
    """Forty features, eight at a time, each spending up to its limit. The sum never passes the run limit."""
    limit, each = 60.0, 7.0
    rng = random.Random(7)

    async def story():
        b, most, started = RunBudget(limit), 0.0, 0

        async def feature():
            nonlocal most, started
            if not await b.reserve(each):
                return
            started += 1
            spent = 0.0
            for _ in range(5):                                      # the feature spends in steps while others run
                spent += rng.uniform(0, each / 5)
                most = max(most, b.counted + b.held)
                await asyncio.sleep(0)
            await b.settle(each, spent)

        sem = asyncio.Semaphore(8)

        async def gated():
            async with sem:
                await feature()

        await asyncio.gather(*(gated() for _ in range(40)))
        return b, most, started
    b, most, started = asyncio.run(story())
    assert most <= limit + 1e-6 and b.counted <= limit + 1e-6 and b.held == pytest.approx(0.0)
    assert 8 <= started < 40                                        # some ran, and the limit kept the rest out


# ---------------------------------------------------------------- settings

def _load(tmp_path, body):
    (tmp_path / "factory.toml").write_text("[factory]\n" + body)
    return Config.load(tmp_path)


def test_defaults_bound_a_run(tmp_path):
    cfg = Config()
    assert (cfg.loop_limit, cfg.run_budget_usd, cfg.feature_budget_usd) == (3, 30.0, 7.0)
    # the default run fits: a plan and three features, every agent at its limit
    assert cfg.builder_budget_usd + cfg.max_features_per_run * cfg.feature_budget_usd <= cfg.run_budget_usd
    assert _load(tmp_path, "loop_limit = 0\nrun_budget_usd = 12\n").run_budget_usd == 12.0


@pytest.mark.parametrize("body, message", [
    ("loop_limit = 1\n", "loop_limit must be 2 or more, or 0"),
    ("loop_limit = -3\n", "loop_limit must be 2 or more, or 0"),
    ("run_budget_usd = 0\n", "run_budget_usd must be more than 0"),
    ("run_budget_usd = 6.5\n", "one feature can need 7.00"),
    ("builder_budget_usd = 40\n", "one feature can need 42.00"),
])
def test_settings_that_cannot_work_are_refused(tmp_path, body, message):
    with pytest.raises(ConfigError, match=message):
        _load(tmp_path, body)


# ---------------------------------------------------------------- factory doctor

def test_doctor_says_what_a_run_can_spend_before_it_spends(tmp_path):
    import subprocess

    from factory.doctor import OK, WARN, checks, spend_lines
    assert spend_lines(Config()) == [(OK, "spend limits: one run 30.00 USD, one feature 7.00 (builder 5.00, inspector 2.00); "
                                          "the same tool call 3 times in a row is refused, and a second loop stops that agent", "")]
    level, text, fix = spend_lines(Config(parallel_builders=10, max_features_per_run=10))[1]
    assert level == WARN and "10 features at the same time can need 70.00 USD" in text and "at most 4 will run" in text
    assert "Raise run_budget_usd to 70.00" in fix
    level, text, _ = spend_lines(Config(max_features_per_run=10))[1]
    assert level == OK and "a run starts at most 4 features if each one spends its whole limit" in text
    off = spend_lines(Config(loop_limit=0))
    assert "the loop check is off" in off[0][1] and off[1][0] == WARN
    subprocess.run(["git", "init", "-q", "-b", "main", str(tmp_path)], check=True)
    assert any(text.startswith("spend limits: one run 30.00 USD") for _, text, _ in checks(tmp_path))
