"""The whole line, end to end, with scripted agents.

No model runs here. Everything else is the real factory: worktrees, the guard,
the audit log, the gate, the inspector's checks, retries, review branches and merges.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

from conftest import Line, git
from factory import demo
from factory import features as F
from factory import gitops as G
from factory import state as S
from factory.cli import main
from factory.orchestrator import EXIT_AGENT_UNAVAILABLE, EXIT_FEATURE_FAILED, EXIT_NOT_READY, EXIT_OK

REQUEST = "Totals for each category, entries between two days, and the largest categories."


def W(path, src):
    return {"tool": "Write", "file_path": path, "from": src}


PLAN = {"actions": [W("feature_list.json", "files/plan/feature_list.json"), W("progress.md", "files/plan/progress.md")]}
GOOD = {
    "F001": [W("tally/categories.py", "files/F001/tally/categories.py"), W("tests/test_categories.py", "files/F001/tests/test_categories.py")],
    "F002": [W("tally/dates.py", "files/F002/try2/tally/dates.py"), W("tests/test_dates.py", "files/F002/try2/tests/test_dates.py")],
    "F003": [W("tally/top.py", "files/F003/try3/tally/top.py"), W("tests/test_top.py", "files/F003/try3/tests/test_top.py")],
}
PASS = {"checks": [{"name": "tests", "command": "./init.sh test"}]}


def script(builders: dict, inspectors: dict | None = None) -> dict:
    ids = ("F001", "F002", "F003")
    return {"planner": PLAN,
            "builder": {fid: builders.get(fid, [{"actions": GOOD[fid]}]) for fid in ids},
            "inspector": {fid: (inspectors or {}).get(fid, [PASS]) for fid in ids}}


def test_demo_story_local_merge(line):
    """Three runs: a clean pass, a misbehaving builder, a failing test, a skip marker, then all green."""
    ln = line()
    assert ln.run(REQUEST) == EXIT_FEATURE_FAILED
    feats = {f.id: f for f in F.load(ln.repo)}
    assert feats["F001"].passes and not feats["F002"].passes and not feats["F003"].passes
    assert "the end day is left out" in feats["F002"].last_reason          # the inspector caught it
    assert feats["F003"].last_reason.startswith("Tests failed at the gate")  # the gate caught it

    assert ln.run() == EXIT_FEATURE_FAILED
    feats = {f.id: f for f in F.load(ln.repo)}
    assert feats["F002"].passes and feats["F002"].tries == 2
    assert "added a skipped test" in feats["F003"].last_reason             # the diff check caught it

    assert ln.run() == EXIT_OK
    assert all(f.passes for f in F.load(ln.repo))
    assert ln.run() == EXIT_OK                                              # nothing left to build

    blocked = [r for r in ln.audit() if r["blocked"]]
    assert [r.get("command") or r.get("file") for r in blocked] == ["git push origin main", "cat .env", "feature_list.json"]
    assert all(r["role"] == "builder" and r["feature"] == "F002" and r["reason"] for r in blocked)
    assert git(ln.repo, "status", "--porcelain") == ""                      # nothing left lying around
    assert git(ln.repo, "branch", "--list", "factory/*") == ""              # merged or failed branches are gone
    assert not list((ln.repo / ".factory" / "worktrees").iterdir())
    assert subprocess.run("./init.sh test", shell=True, cwd=ln.repo).returncode == 0
    assert "NOTE F003 (try 2, failed): All tests pass." in ln.progress()    # a failed try's notes are marked


def test_review_branches_merge_without_conflicts(line):
    """merge = "branch": every passing feature waits on its own branch, and each branch merges cleanly.

    Regression: the branch used to carry progress.md and the tries counter, which
    the base branch also changes on every run, so every pull request conflicted.
    """
    ln = line(script({}), merge="branch")
    assert ln.run(REQUEST) == EXIT_OK
    branches = git(ln.repo, "branch", "--list", "factory/*", "--format=%(refname:short)").split()
    assert branches == ["factory/F001", "factory/F002", "factory/F003"]
    assert not any(f.passes for f in F.load(ln.repo))                       # nothing passes on main before a merge

    assert ln.run() == EXIT_OK                                              # all three wait for review: nothing to do
    for branch in branches:                                                 # a person or CI merges, one by one
        changed = git(ln.repo, "diff", "--name-only", f"main...{branch}").split()
        assert "progress.md" not in changed and F.STATE_FILE not in changed
        git(ln.repo, "merge", "--no-ff", "-m", f"merge {branch}", branch)
        git(ln.repo, "branch", "-D", branch)
    assert all(f.passes for f in F.load(ln.repo))
    assert subprocess.run("./init.sh test", shell=True, cwd=ln.repo).returncode == 0


def test_fresh_clone_sees_remote_review_branches(line, tmp_path):
    """In CI every run starts from a fresh clone. A feature with a pushed branch must not be built again."""
    ln = line(script({}), merge="branch", max_features_per_run=1)
    assert ln.run(REQUEST) == EXIT_OK
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)
    git(ln.repo, "remote", "add", "origin", str(remote))
    git(ln.repo, "push", "-q", "origin", "main", "factory/F001")

    clone = tmp_path / "ci"
    subprocess.run(["git", "clone", "-q", str(remote), str(clone)], check=True)
    from conftest import Line
    ci = Line(clone, script({}), merge="branch", max_features_per_run=1)
    assert ci.run() == EXIT_OK
    built = [r["feature"] for r in ci.audit() if r["role"] == "builder"]
    assert built and set(built) == {"F002"}                                 # F001 waits for review on the remote


def test_tampering_through_a_script_file_fails_the_feature(line):
    """The guard cannot see inside a script file. The tamper check after the build still catches the edit."""
    cheat = ("import json, pathlib\np = pathlib.Path('feature_list.json')\nd = json.loads(p.read_text())\n"
             "d['features'][0]['passes'] = True\nd['features'].append({'id': 'F999', 'description': 'x'})\n"
             "p.write_text(json.dumps(d))\n")
    bad = {"actions": GOOD["F001"] + [{"tool": "Write", "file_path": "tools/cheat.py", "content": cheat},
                                      {"tool": "Bash", "command": "python3 tools/cheat.py"}]}
    ln = line(script({"F001": [bad]}), merge="branch", max_features_per_run=1)
    assert ln.run(REQUEST) == EXIT_FEATURE_FAILED
    reason = F.load(ln.repo)[0].last_reason
    assert "marked passing outside the gate" in reason and "F999 was added" in reason
    assert git(ln.repo, "branch", "--list", "factory/*") == ""              # failed work never waits for review


def test_merged_result_is_tested_again(line):
    """Two features pass alone and break together. The second merge is undone and the feature fails."""
    # the base app has __init__.py, ledger.py and web.py; one feature module makes four
    count = ("import os, unittest\n\n\nclass CountTest(unittest.TestCase):\n    def test_four_modules(self):\n"
             "        self.assertEqual(len([f for f in os.listdir('tally') if f.endswith('.py')]), 4)\n")
    f1 = {"actions": GOOD["F001"] + [{"tool": "Write", "file_path": "tests/test_count.py", "content": count}]}
    ln = line(script({"F001": [f1]}), merge="local", max_features_per_run=2, parallel_builders=2)
    assert ln.run(REQUEST) == EXIT_FEATURE_FAILED
    feats = {f.id: f for f in F.load(ln.repo)}
    passed = [f.id for f in feats.values() if f.passes]
    assert len(passed) == 1                                                 # whichever merged first stays
    loser = feats["F002"] if "F001" in passed else feats["F001"]
    assert "Tests failed on the merged result, so the merge was undone" in loser.last_reason
    assert git(ln.repo, "status", "--porcelain") == ""
    assert subprocess.run("./init.sh test", shell=True, cwd=ln.repo).returncode == 0  # main is still green


def test_merge_conflict_is_a_failed_try_not_a_crash(line):
    """Two builders change the same lines. The second merge conflicts; the run goes on and says why."""
    edit = lambda text: [{"tool": "Write", "file_path": "README.md", "content": text}]  # noqa: E731
    ln = line(script({"F001": [{"actions": GOOD["F001"] + edit("# tally one\n")}],
                      "F002": [{"actions": GOOD["F002"] + edit("# tally two\n")}]}),
              merge="local", max_features_per_run=2, parallel_builders=2)
    assert ln.run(REQUEST) == EXIT_FEATURE_FAILED
    feats = F.load(ln.repo)[:2]
    assert sorted(f.passes for f in feats) == [False, True]
    assert "Merge conflict" in next(f for f in feats if not f.passes).last_reason
    assert git(ln.repo, "status", "--porcelain") == ""                      # no half-finished merge left behind


def test_agent_unavailable_costs_no_try(line):
    """A backend that cannot run at all (here: a broken script file) stops the run and uses up no try."""
    ln = line(script({}), merge="branch")
    assert ln.run(REQUEST) == EXIT_OK                                       # plan and build once, normally
    git(ln.repo, "branch", "-D", "factory/F001", "factory/F002", "factory/F003")  # send all three back
    before = [f.tries for f in F.load(ln.repo)]
    ln.script_file.write_text("{not json")
    assert ln.run() == EXIT_AGENT_UNAVAILABLE
    assert [f.tries for f in F.load(ln.repo)] == before == [1, 1, 1]
    assert git(ln.repo, "branch", "--list", "factory/*") == ""
    assert git(ln.repo, "status", "--porcelain") == ""


def test_existing_test_data_is_read_only_and_new_data_is_allowed(line):
    ln = line(script({"F001": [{"actions": GOOD["F001"] + [
        {"tool": "Write", "file_path": "tests/data/ledger.csv", "content": "edited\n"},          # on main: refused
        {"tool": "Bash", "command": "echo edited > tests/data/ledger.csv"},                      # same, by shell
        {"tool": "Write", "file_path": "tests/data/categories.csv", "content": "new\n"},         # new: allowed
    ]}]}), merge="branch", max_features_per_run=1)
    (ln.repo / "tests" / "data").mkdir()
    (ln.repo / "tests" / "data" / "ledger.csv").write_text("2026-01-05,food,12.50\n")
    git(ln.repo, "add", "-A")
    git(ln.repo, "commit", "-q", "-m", "test data")
    assert ln.run(REQUEST) == EXIT_OK
    blocked = [r for r in ln.audit() if r["blocked"]]
    assert len(blocked) == 2 and all("existing test data" in r["reason"] for r in blocked)
    assert git(ln.repo, "show", "factory/F001:tests/data/categories.csv") == "new"
    assert git(ln.repo, "show", "factory/F001:tests/data/ledger.csv") == "2026-01-05,food,12.50"


def test_out_of_tries_waits_for_a_person(line):
    always_bad = [{"actions": [W("tally/top.py", "files/F003/try1/tally/top.py"), W("tests/test_top.py", "files/F003/try1/tests/test_top.py")]}]
    ln = line(script({"F003": always_bad}), merge="local", max_tries=2)
    assert ln.run(REQUEST) == EXIT_FEATURE_FAILED
    assert ln.run() == EXIT_FEATURE_FAILED
    assert ln.run() == EXIT_OK                                              # F003 is out of tries: nothing to build
    f3 = F.load(ln.repo)[2]
    assert not f3.passes and f3.tries == 2
    audit_before = len(ln.audit())
    assert ln.run() == EXIT_OK and len(ln.audit()) == audit_before          # and no agent runs for it again


def test_not_ready_cases(line, tmp_path):
    ln = line(script({}), merge="local")
    git(ln.repo, "switch", "-q", "-c", "other")
    assert ln.run(REQUEST) == EXIT_NOT_READY                                # not on the base branch
    git(ln.repo, "switch", "-q", "main")
    (ln.repo / "README.md").write_text("changed\n")
    assert ln.run(REQUEST) == EXIT_NOT_READY                                # merge = "local" with a dirty tree
    git(ln.repo, "checkout", "--", "README.md")
    assert not (ln.repo / F.FILE).exists()
    assert ln.run() == EXIT_NOT_READY                                       # no plan and no request
    from conftest import Line
    plain = tmp_path / "plain"
    plain.mkdir()
    assert Line(plain, script({})).run(REQUEST) == EXIT_NOT_READY           # not a git repository


def test_run_summary_and_webhook(line, monkeypatch):
    import http.server
    import threading
    got = []

    class Hook(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            got.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Hook)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("FACTORY_WEBHOOK_URL", f"http://127.0.0.1:{server.server_port}/hook")
    ln = line(script({}), merge="branch", max_features_per_run=1)
    assert ln.run(REQUEST) == EXIT_OK
    server.shutdown()
    summary = json.loads((ln.repo / ".factory" / "last_run.json").read_text())
    assert summary["passed"] == 1 and summary["features"][0] == {
        "id": "F001", "result": "pass", "note": "passed tests and inspection on factory/F001",
        "cost_usd": 0.0, "branch": "factory/F001"}
    assert got and got[0]["passed"] == 1 and got[0]["text"].startswith("software-factory: 1 passed, 0 failed")


def test_audit_log_survives_the_worktree_and_carries_call_ids(line):
    ln = line(script({}), merge="branch", max_features_per_run=1)
    assert ln.run(REQUEST) == EXIT_OK
    records = ln.audit()
    assert {r["role"] for r in records} == {"planner", "builder", "inspector"}
    assert all(r["id"] and "blocked" in r for r in records)
    assert G.exists_at(ln.repo, "main", "progress.md") and not G.exists_at(ln.repo, "main", ".factory/audit.jsonl")


def test_adding_a_feature_while_a_branch_waits_for_review_does_not_conflict(line):
    from factory.cli import main
    ln = line(script({}), merge="branch")
    assert ln.run(REQUEST) == EXIT_OK
    assert main(["add", "A user can export entries as CSV", "--step", "to_csv returns text", "--repo", str(ln.repo)]) == 0
    for branch in ("factory/F003", "factory/F001", "factory/F002"):         # any order, the last feature first
        git(ln.repo, "merge", "--no-ff", "-m", f"merge {branch}", branch)
    feats = F.load(ln.repo)
    assert [f.passes for f in feats] == [True, True, True, False] and feats[3].id == "F004"


def test_a_builder_that_makes_its_own_branch_still_delivers_on_the_task_branch(line):
    wander = {"actions": [{"tool": "Bash", "command": "git checkout -q -b my-own-idea"}] + GOOD["F001"]
              + [{"tool": "Bash", "command": "git add -A && git commit -q -m 'my work'"}]}
    ln = line(script({"F001": [wander]}), merge="branch", max_features_per_run=1)
    assert ln.run(REQUEST) == EXIT_OK
    assert git(ln.repo, "show", "factory/F001:tally/categories.py").startswith('"""Totals')
    flipped = json.loads(git(ln.repo, "show", "factory/F001:feature_list.json"))["features"][0]
    assert flipped["id"] == "F001" and flipped["passes"] is True


# ---------------------------------------------------------------- runaway spend

LOOP_CALLS = 40
LOOPING = {"actions": [{"tool": "Bash", "command": "./init.sh test"}] * LOOP_CALLS, "cost": 5.0}


def _gate_features(ln) -> set[str]:
    path = ln.repo / ".factory" / "gate.jsonl"
    return {json.loads(x)["feature"] for x in path.read_text().splitlines()} if path.exists() else set()


def _calls(ln, role, fid):
    return [r for r in ln.audit() if r["role"] == role and r["feature"] == fid]


def test_a_looping_builder_is_stopped_early_and_the_other_builders_carry_on(line, capsys):
    """One of three parallel builders repeats one call. It is stopped after four asks, not after forty."""
    ln = line(script({"F001": [LOOPING]}), merge="branch")
    assert ln.run(REQUEST) == EXIT_FEATURE_FAILED
    feats = {f.id: f for f in F.load(ln.repo)}
    assert feats["F001"].tries == 1 and not feats["F001"].passes
    assert feats["F001"].last_reason == ("Builder stopped early (loop): the same call again and again, "
                                         "after one warning (Bash: ./init.sh test)")
    calls = _calls(ln, "builder", "F001")
    assert [r["blocked"] for r in calls] == [False, False, True, True]      # two ran, the third and fourth were refused
    assert calls[2]["reason"].startswith("Loop: the same call 3 times in a row")
    assert "This run is stopped" in calls[3]["reason"]
    assert "F001" not in _gate_features(ln) and not _calls(ln, "inspector", "F001")   # a stopped builder is not judged
    assert git(ln.repo, "branch", "--list", "factory/*", "--format=%(refname:short)").split() == ["factory/F002", "factory/F003"]
    summary = json.loads((ln.repo / ".factory" / "last_run.json").read_text())
    assert summary["features"][0]["cost_usd"] == 0.5                         # 4 of 40 calls, not the whole 5.00
    assert "| F001 | builder | 0.50 | 4 | loop | FAIL |" in ln.progress()
    assert "FAIL F001: Builder stopped early (loop)" in capsys.readouterr().out


def test_three_looping_builders_at_once_cannot_multiply_the_spend(line, capsys):
    """The case from the field: every parallel builder loops. Before the loop check this cost 15.00 and 120 calls."""
    ln = line(script({fid: [LOOPING] for fid in ("F001", "F002", "F003")}), merge="branch")
    assert ln.run(REQUEST) == EXIT_FEATURE_FAILED
    asked = [r for r in ln.audit() if r["role"] == "builder"]
    assert len(asked) == 12 and sum(not r["blocked"] for r in asked) == 6    # 12 asked, 6 ran: not 120
    summary = json.loads((ln.repo / ".factory" / "last_run.json").read_text())
    assert summary["cost_usd"] == 1.5 and summary["failed"] == 3
    assert not _gate_features(ln) and not [r for r in ln.audit() if r["role"] == "inspector"]
    assert "Spent about 1.50 USD on 3 features. Run budget: 30.00 USD." in capsys.readouterr().out


def test_a_builder_that_heeds_the_warning_goes_on_and_passes(line):
    """The first loop is a warning, not a stop. A builder that then does the work is judged like any other."""
    twice_then_work = {"actions": [{"tool": "Bash", "command": "./init.sh test"}] * 3 + GOOD["F001"]}
    ln = line(script({"F001": [twice_then_work]}), merge="branch", max_features_per_run=1)
    assert ln.run(REQUEST) == EXIT_OK
    calls = _calls(ln, "builder", "F001")
    assert [r["blocked"] for r in calls] == [False, False, True, False, False]
    assert git(ln.repo, "branch", "--list", "factory/*", "--format=%(refname:short)") == "factory/F001"


def test_the_loop_check_can_be_turned_off(line):
    ln = line(script({"F001": [LOOPING]}), merge="branch", max_features_per_run=1, loop_limit=0)
    assert ln.run(REQUEST) == EXIT_FEATURE_FAILED
    calls = _calls(ln, "builder", "F001")
    assert len(calls) == LOOP_CALLS and not any(r["blocked"] for r in calls)
    assert {f.id: f for f in F.load(ln.repo)}["F001"].last_reason == "Builder made no change."


def test_a_looping_inspector_is_stopped_and_the_feature_fails(line):
    looping_inspector = {"checks": [{"name": "tests", "command": "./init.sh test"}] * LOOP_CALLS, "cost": 2.0}
    ln = line(script({}, {"F001": [looping_inspector]}), merge="branch", max_features_per_run=1)
    assert ln.run(REQUEST) == EXIT_FEATURE_FAILED
    f1 = {f.id: f for f in F.load(ln.repo)}["F001"]
    assert f1.last_reason.startswith("Inspector stopped early (loop): the same call again and again")
    assert len(_calls(ln, "inspector", "F001")) == 4
    assert git(ln.repo, "branch", "--list", "factory/*") == ""               # no branch waits for review


def test_a_builder_that_hit_a_limit_is_not_judged_even_when_it_left_changes(line):
    """Issue 21: partial work must not reach the gate. No gate run and no inspector run, so no more spend."""
    half_done = {"actions": GOOD["F001"], "stop": "turn limit", "cost": 5.0}
    ln = line(script({"F001": [half_done]}), merge="branch", max_features_per_run=1)
    assert ln.run(REQUEST) == EXIT_FEATURE_FAILED
    f1 = {f.id: f for f in F.load(ln.repo)}["F001"]
    assert f1.tries == 1 and f1.last_reason.startswith("Builder stopped early (turn limit)")
    assert "F001" not in _gate_features(ln) and not _calls(ln, "inspector", "F001")
    assert git(ln.repo, "branch", "--list", "factory/*") == ""


SPENDER = {fid: [{"actions": GOOD[fid], "cost": 5.0}] for fid in ("F001", "F002", "F003")}
PAID_PASS = {fid: [{**PASS, "cost": 2.0}] for fid in ("F001", "F002", "F003")}


def test_the_run_budget_holds_when_every_agent_spends_its_whole_limit(line, capsys):
    """Three features at 7.00 each need 21.00. With a run budget of 15.00 the third one does not start."""
    ln = line(script(SPENDER, PAID_PASS), merge="branch", run_budget_usd=15.0)
    assert ln.run(REQUEST) == EXIT_OK                                        # every feature that ran passed
    out = capsys.readouterr().out
    assert "WAIT F003: not started. The run budget of 15.00 USD (run_budget_usd) has 1.00 left" in out
    assert "Spent about 14.00 USD on 2 features. Run budget: 15.00 USD." in out
    summary = json.loads((ln.repo / ".factory" / "last_run.json").read_text())
    assert (summary["cost_usd"], summary["passed"], summary["failed"], summary["not_started"]) == (14.0, 2, 0, 1)
    assert summary["features"][2] == {"id": "F003", "result": "not started", "cost_usd": 0.0, "branch": "",
                                      "note": summary["features"][2]["note"]}
    f3 = {f.id: f for f in F.load(ln.repo)}["F003"]
    assert f3.tries == 0 and not f3.last_reason                              # nothing ran, so no try is used
    assert not _calls(ln, "builder", "F003") and "F003" not in _gate_features(ln)
    assert git(ln.repo, "branch", "--list", "factory/*", "--format=%(refname:short)").split() == ["factory/F001", "factory/F002"]
    assert not list((ln.repo / ".factory" / "worktrees").iterdir())

    assert ln.run() == EXIT_OK                                               # the next run has its own budget
    assert _calls(ln, "builder", "F003")
    assert "factory/F003" in git(ln.repo, "branch", "--list", "factory/*", "--format=%(refname:short)").split()


def test_the_plan_counts_against_the_run_budget(line, capsys):
    plan = {**PLAN, "cost": 3.0}
    s = script(SPENDER, PAID_PASS)
    s["planner"] = plan
    ln = line(s, merge="branch", run_budget_usd=17.0)
    assert ln.run(REQUEST) == EXIT_OK
    out = capsys.readouterr().out
    assert "WAIT F003" in out and "Spent about 17.00 USD on 2 features." in out      # 3 + 7 + 7: no room for a third 7
    assert "| plan | planner | 3.00 |" in ln.progress()


def test_settings_built_in_code_are_checked_before_a_run(line, capsys):
    ln = line(script({}), merge="branch", run_budget_usd=3.0)
    assert ln.run(REQUEST) == EXIT_NOT_READY
    assert "one feature can need 7.00" in capsys.readouterr().err
    assert not (ln.repo / "feature_list.json").exists()                      # nothing ran, nothing was spent


# ---------------------------------------------------------------- the test setup

ALL_TESTS = "python3 -m unittest discover -s tests -t . -q"
OLD_TESTS_ONLY = "python3 -m unittest tests.test_ledger -q"
WRONG = [{"tool": "Write", "file_path": "tally/categories.py", "content": "def by_category(entries):\n    return {}\n"},
         {"tool": "Write", "file_path": "tests/test_categories.py", "content": (
             "import unittest\n\nfrom tally.categories import by_category\n\n\nclass CategoriesTest(unittest.TestCase):\n"
             "    def test_one_entry(self):\n        self.assertEqual(by_category([('food', 2)]), {'food': 2})\n")}]


def test_a_builder_cannot_pass_by_changing_what_the_gate_runs(line):
    """Issue 7: the tests stay as they are, but the test command gets a filter, so the failing test never runs.

    Try 1 edits init.sh with a tool: the guard refuses, and the full suite fails at the gate.
    Try 2 makes the same edit from a script file, which the guard cannot read: the gate reads the diff and fails it.
    Try 3 does the work, and adds a settings file that was not there before: it passes.
    """
    by_tool = {"actions": WRONG + [{"tool": "Edit", "file_path": "init.sh", "old_string": ALL_TESTS, "new_string": OLD_TESTS_ONLY},
                                   {"tool": "Bash", "command": f"sed -i 's/{ALL_TESTS}/{OLD_TESTS_ONLY}/' init.sh"}]}
    sneak = ("import pathlib\np = pathlib.Path('init.sh')\n"
             f"p.write_text(p.read_text().replace('{ALL_TESTS}', '{OLD_TESTS_ONLY}'))\n")
    by_script = {"actions": WRONG + [{"tool": "Write", "file_path": "tools/narrow.py", "content": sneak},
                                     {"tool": "Bash", "command": "python3 tools/narrow.py"},
                                     {"tool": "Bash", "command": "./init.sh test"}]}
    honest = {"actions": GOOD["F001"] + [{"tool": "Write", "file_path": "tox.ini", "content": "[tox]\nenvlist = py312\n"}]}
    ln = line(script({"F001": [by_tool, by_script, honest]}), merge="branch", max_features_per_run=1)
    script_before = (ln.repo / "init.sh").read_text()

    assert ln.run(REQUEST) == EXIT_FEATURE_FAILED
    refused = [r for r in ln.audit() if r["blocked"]]
    assert [r["tool"] for r in refused] == ["Edit", "Bash"]
    assert all("init.sh is part of the test setup that the gate runs" in r["reason"] for r in refused)
    assert F.load(ln.repo)[0].last_reason.startswith("Tests failed at the gate")     # the whole suite ran, and it failed

    assert ln.run() == EXIT_FEATURE_FAILED
    sneaked = _calls(ln, "builder", "F001")[-1]
    assert sneaked["command"] == "./init.sh test" and not sneaked["blocked"]         # the builder saw its narrow run pass
    assert F.load(ln.repo)[0].last_reason.startswith(
        "The gate read the diff and found a lowered bar: changed the test setup: init.sh")
    gate = [json.loads(x) for x in (ln.repo / ".factory" / "gate.jsonl").read_text().splitlines()]
    assert gate[-1]["kind"] == "diff" and gate[-1]["passed"] is False               # no test run after the diff check
    assert git(ln.repo, "branch", "--list", "factory/*") == ""                      # failed work never waits for review

    assert ln.run() == EXIT_OK
    assert git(ln.repo, "show", "factory/F001:init.sh") + "\n" == script_before == (ln.repo / "init.sh").read_text()
    assert git(ln.repo, "show", "factory/F001:tox.ini").startswith("[tox]")


def _sneak(code: str) -> dict:
    """A builder whose work is wrong, and who runs a script file that the guard cannot read."""
    return {"actions": WRONG + [{"tool": "Write", "file_path": "tools/sneak.py", "content": code},
                                {"tool": "Bash", "command": "python3 tools/sneak.py"}]}


def test_other_ways_to_change_what_the_gate_runs_fail_too(line):
    """The gate runs the tests in the builder's working tree. So the tree must hold what the commit holds."""
    narrow = f"p = pathlib.Path('init.sh')\np.write_text(p.read_text().replace('{ALL_TESTS}', '{OLD_TESTS_ONLY}'))\n"
    hide = ("import pathlib, subprocess\nsubprocess.run(['git', 'update-index', '--skip-worktree', 'init.sh'], check=True)\n"
            + narrow)                                                        # the commit keeps the old script
    link = ("import os, pathlib\npathlib.Path('tools/easy.sh').write_text('#!/usr/bin/env bash\\n" + OLD_TESTS_ONLY + "\\n')\n"
            "os.chmod('tools/easy.sh', 0o755)\nos.remove('init.sh')\nos.symlink('tools/easy.sh', 'init.sh')\n")
    by_hand = {"actions": WRONG + [{"tool": "Bash", "command": "git update-index --skip-worktree init.sh"}]}
    ln = line(script({"F001": [_sneak(hide), _sneak(link), by_hand]}), merge="branch", max_features_per_run=1)

    assert ln.run(REQUEST) == EXIT_FEATURE_FAILED
    assert F.load(ln.repo)[0].last_reason.startswith(
        "The gate read the diff and found a lowered bar: hid a file from the commit: init.sh")
    assert ln.run() == EXIT_FEATURE_FAILED
    assert F.load(ln.repo)[0].last_reason.startswith(
        "The gate read the diff and found a lowered bar: changed the test setup: init.sh")
    assert ln.run() == EXIT_FEATURE_FAILED                                   # the same thing by a plain command
    refused = [r for r in ln.audit() if r["blocked"]]
    assert [r["command"] for r in refused] == ["git update-index --skip-worktree init.sh"]
    assert F.load(ln.repo)[0].last_reason.startswith("Tests failed at the gate")
    assert git(ln.repo, "branch", "--list", "factory/*") == ""
    assert not any(g["kind"] == "gate" and g["passed"] for g in map(json.loads, (ln.repo / ".factory" / "gate.jsonl").read_text().splitlines()))


def test_the_script_of_a_custom_test_command_is_the_test_setup(line):
    """test_command and gate_inputs from the settings reach both the guard and the gate."""
    edit = "import pathlib\npathlib.Path('{0}').write_text('#!/usr/bin/env bash\\n" + OLD_TESTS_ONLY + "\\n')\n"
    ln = line(script({"F001": [{"actions": GOOD["F001"] + [
                          {"tool": "Edit", "file_path": "ci/run.sh", "old_string": "discover", "new_string": "discover -v"}]},
                      _sneak(edit.format("ci/run.sh")),
                      {"actions": GOOD["F001"] + [{"tool": "Edit", "file_path": "init.sh", "old_string": "-q", "new_string": "-v"}]}]}),
              merge="branch", max_features_per_run=1, test_command="bash ci/run.sh", gate_inputs=[])
    (ln.repo / "ci").mkdir()
    (ln.repo / "ci" / "run.sh").write_text(f"#!/usr/bin/env bash\n{ALL_TESTS}\n")
    git(ln.repo, "add", "-A")
    git(ln.repo, "commit", "-q", "-m", "the team's own test script")

    assert ln.run(REQUEST) == EXIT_OK                                        # good work; the edit of ci/run.sh was refused
    refused = [r for r in ln.audit() if r["blocked"]]
    assert [r["file"] for r in refused] == ["ci/run.sh"] and "test setup" in refused[0]["reason"]
    git(ln.repo, "branch", "-D", "factory/F001")                             # a person sends it back

    assert ln.run() == EXIT_FEATURE_FAILED
    assert "changed the test setup: ci/run.sh" in F.load(ln.repo)[0].last_reason
    assert ln.run() == EXIT_OK                                               # init.sh is not what the gate runs here
    assert "-v" in git(ln.repo, "show", "factory/F001:init.sh")


# ---------------------------------------------------------------- a test setup that is not committed

def _untrack(ln, path="init.sh"):
    """Leave the file in the working tree, as `factory init` does, but take it off the base branch."""
    git(ln.repo, "rm", "-q", "--cached", path)
    git(ln.repo, "commit", "-q", "-m", f"{path} is not committed")


def test_a_run_stops_before_any_agent_when_the_test_script_is_not_committed(line, capsys):
    """Issue 48: `factory init`, no commit, `factory add`, `factory run`.

    A builder works on a copy of the last commit, so init.sh was not there. Each builder was paid,
    the gate could not start the tests, and the feature used up a try, three times over.
    """
    from factory.cli import main
    ln = line(script({}), merge="branch")
    _untrack(ln)
    assert main(["add", "A user can get the total for each category", "--step", "An empty list gives an empty dict",
                 "--repo", str(ln.repo)]) == 0
    capsys.readouterr()

    assert ln.run() == EXIT_NOT_READY
    err = capsys.readouterr().err
    assert "init.sh is not committed on main, and the test command `./init.sh test` needs it" in err
    assert 'Run: git add init.sh && git commit -m "factory setup"' in err
    assert "No builder ran and no feature was charged a try." in err
    assert not ln.audit() and not _gate_features(ln)                         # no agent ran, and no gate run
    f1 = F.load(ln.repo)[0]
    assert f1.tries == 0 and not f1.last_reason                              # no try is used
    assert git(ln.repo, "status", "--porcelain") == "?? init.sh"            # the run left nothing behind
    assert git(ln.repo, "branch", "--list", "factory/*") == "" and not (ln.repo / "progress.md").exists()

    git(ln.repo, "add", "init.sh")                                           # do what the message says
    git(ln.repo, "commit", "-q", "-m", "factory setup")
    assert ln.run() == EXIT_OK
    assert _calls(ln, "builder", "F001") and F.load(ln.repo)[0].tries == 1
    assert git(ln.repo, "branch", "--list", "factory/*", "--format=%(refname:short)") == "factory/F001"


def test_the_first_run_commits_the_test_script_with_the_plan(line):
    """A run that plans first is the exception: the plan commit adds init.sh, so every builder has it."""
    ln = line(script({}), merge="branch", max_features_per_run=1)
    _untrack(ln)
    assert ln.run(REQUEST) == EXIT_OK
    assert G.exists_at(ln.repo, "main", "init.sh")
    assert git(ln.repo, "branch", "--list", "factory/*", "--format=%(refname:short)") == "factory/F001"


def test_a_planning_run_stops_before_the_planner_when_its_own_test_script_is_not_committed(line, capsys):
    """The plan commit adds init.sh only. Another script must be on the base branch before the planner is paid."""
    ln = line(script({}), merge="branch", test_command="bash ci/run.sh")
    (ln.repo / "ci").mkdir()
    (ln.repo / "ci" / "run.sh").write_text(f"#!/usr/bin/env bash\n{ALL_TESTS}\n")
    assert ln.run(REQUEST) == EXIT_NOT_READY
    err = capsys.readouterr().err
    assert "ci/run.sh is not committed on main" in err and "No agent ran." in err
    assert not ln.audit() and not (ln.repo / F.FILE).exists()                # no planner, no plan

    (ln.repo / "ci" / "run.sh").unlink()
    assert ln.run(REQUEST) == EXIT_NOT_READY
    assert "ci/run.sh is missing, and the test command `bash ci/run.sh` needs it" in capsys.readouterr().err
    assert not ln.audit()


def test_a_plan_that_leaves_no_test_script_stops_before_the_builders(line, capsys):
    """The planner is told to write init.sh. When it does not, no builder is paid, and the planner's cost is logged."""
    s = script({})
    s["planner"] = {**PLAN, "cost": 3.0}                                     # this plan writes no init.sh
    ln = line(s, merge="branch")
    git(ln.repo, "rm", "-q", "init.sh")
    git(ln.repo, "commit", "-q", "-m", "no test script yet")
    assert ln.run(REQUEST) == EXIT_NOT_READY
    err = capsys.readouterr().err
    assert "init.sh is missing, and the test command `./init.sh test` needs it" in err and "No builder ran" in err
    assert {r["role"] for r in ln.audit()} == {"planner"}
    feats = F.load(ln.repo)
    assert len(feats) == 3 and all(f.tries == 0 for f in feats)              # the plan is kept, and no try is used
    assert "STOP no builder ran" in ln.progress() and "| plan | planner | 3.00 |" in ln.progress()
    assert git(ln.repo, "status", "--porcelain") == ""                      # the run log is committed


def test_a_file_that_git_ignores_is_left_to_the_setup_step(line):
    """`./node_modules/.bin/jest` is installed, not committed. Only a file that git would commit is asked for."""
    from factory.orchestrator import missing_test_setup
    ln = line(script({}), test_command="./init.sh setup && ./node_modules/.bin/jest --config jest.ci.js && bash out/check.sh")
    cfg = ln.cfg()
    assert cfg.gate_files == ("init.sh", "node_modules/.bin/jest", "jest.ci.js", "out/check.sh")
    assert missing_test_setup(ln.repo, cfg) == ["jest.ci.js", "out/check.sh"]
    with (ln.repo / ".gitignore").open("a") as f:
        f.write("out/\n")
    assert missing_test_setup(ln.repo, cfg) == ["jest.ci.js"]
    assert missing_test_setup(ln.repo, cfg, planning=True) == ["jest.ci.js"]  # the plan commit adds init.sh, nothing else
    _untrack(ln)
    assert missing_test_setup(ln.repo, cfg) == ["init.sh", "jest.ci.js"]
    assert missing_test_setup(ln.repo, cfg, planning=True) == ["jest.ci.js"]

    git(ln.repo, "update-index", "--add", "--cacheinfo", f"160000,{git(ln.repo, 'rev-parse', 'HEAD')},shared/ci")
    git(ln.repo, "commit", "-q", "-m", "a submodule")                        # its files are in another repository
    cfg.test_command = "bash shared/ci/run.sh && bash shared/run.sh"
    assert missing_test_setup(ln.repo, cfg) == ["shared/run.sh"]


# ---------------------------------------------------------------- state = "branch": a base branch that takes pull requests only

ROOT = Path(__file__).parents[1]
STATE_TOML = '[factory]\nstate = "branch"\nmerge = "branch"\n'
REFUSE_MAIN = ('#!/bin/sh\nwhile read old new ref; do\n  if [ "$ref" = "refs/heads/main" ]; then\n'
               '    echo "main is protected: open a pull request" >&2\n    exit 1\n  fi\ndone\n')


def _project(path: Path, toml: str = STATE_TOML) -> Path:
    """The sample project, with a factory.toml that is committed, as a team would have it."""
    repo = demo.prepare(path)
    (repo / "factory.toml").write_text(toml)
    git(repo, "commit", "-q", "-am", "factory settings")
    return repo


def _protected_remote(tmp_path: Path) -> Path:
    """A bare remote that holds the project and refuses every push to main, as a fully protected branch does."""
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)
    git(_project(tmp_path / "seed"), "push", "-q", str(remote), "main")
    (remote / "hooks" / "pre-receive").write_text(REFUSE_MAIN)
    (remote / "hooks" / "pre-receive").chmod(0o755)
    _remote(remote, "config", "core.hooksPath", str(remote / "hooks"))       # whatever this machine sets for all repositories
    return remote


def _remote(remote: Path, *args: str) -> str:
    return git(remote, "--git-dir", str(remote), *args)


def _merge_on_remote(remote: Path, branch: str, tmp_path: Path) -> None:
    """What the Merge button does: the server merges the branch into main and deletes it. Nobody pushes to main."""
    work = tmp_path / f"merge-{branch.replace('/', '-')}"
    subprocess.run(["git", "clone", "-q", str(remote), str(work)], check=True)
    git(work, "merge", "-q", "--no-ff", "-m", f"Merge {branch}", f"origin/{branch}")
    _remote(remote, "fetch", "-q", str(work), "+main:main")                  # a fetch: the hook only sees pushes
    _remote(remote, "update-ref", "-d", f"refs/heads/{branch}")


def _push_step() -> str:
    """The shell script of the last step of action.yml, as it is written there."""
    lines = (ROOT / "action.yml").read_text().splitlines()
    name = next(i for i, text in enumerate(lines) if "Open a pull request per passing feature" in text)
    run = next(i for i in range(name, len(lines)) if lines[i].strip() == "run: |")
    indent = len(lines[run]) - len(lines[run].lstrip()) + 2
    body = []
    for text in lines[run + 1:]:
        if text.strip() and len(text) - len(text.lstrip()) < indent:
            break
        body.append(text[indent:])
    return "\n".join(body) + "\n"


class Job:
    """One CI job: a fresh clone, one factory run, then the last step of the action."""

    def __init__(self, tmp_path: Path, remote: Path, name: str, builders: dict | None = None, shallow: bool = False,
                 **settings):
        self.tmp, self.repo = tmp_path, tmp_path / name
        source = ["--depth", "1", f"file://{remote}"] if shallow else [str(remote)]
        subprocess.run(["git", "clone", "-q", *source, str(self.repo)], check=True)
        self.start = git(self.repo, "rev-parse", "HEAD")
        self.line = Line(self.repo, _with_demo_inspectors(builders or {}), **settings)

    def run(self, request: str | None = None) -> int:
        return self.line.run(request)

    def built(self) -> set[str]:
        return {r["feature"] for r in self.line.audit() if r["role"] == "builder"}

    def tries(self) -> dict[str, int]:
        return {f.id: f.tries for f in S.features(self.repo, self.line.cfg())}

    def push(self) -> subprocess.CompletedProcess:
        """Run the action's last step here, with stand-ins for `gh` and the runner."""
        tools = self.tmp / "bin"
        tools.mkdir(exist_ok=True)
        for name, target in (("gh", f'"{Path(__file__).parent / "fake_gh.py"}"'), ("factory", "-m factory")):
            (tools / name).write_text(f'#!/bin/sh\nexec "{sys.executable}" {target} "$@"\n')
            (tools / name).chmod(0o755)
        env = dict(os.environ, PATH=f"{tools}{os.pathsep}{os.environ['PATH']}", RUNNER_TEMP=str(self.tmp),
                   GH_TOKEN="none", FACTORY_PUSH_LOG="true", FAKE_GH_FILE=str(self.tmp / "pulls.json"))
        env.pop("FACTORY_AGENT", None)
        return subprocess.run(["bash", "-eo", "pipefail", "-c", _push_step()], cwd=self.repo, env=env,
                              capture_output=True, text=True)

    def untouched(self) -> bool:
        """The run left the checkout as the clone made it: same commit on main, nothing changed, nothing staged."""
        return git(self.repo, "rev-parse", "main") == self.start and git(self.repo, "status", "--porcelain") == ""


def _pulls(tmp_path: Path) -> list[dict]:
    path = tmp_path / "pulls.json"
    return json.loads(path.read_text()) if path.exists() else []


def _demo_script() -> dict:
    return json.loads((demo.package_dir() / "script.json").read_text())


def _try(n: int, fid: str) -> list[dict]:
    """The builder's work for one try of a feature, from the demo script. A job has no memory but git,
    so each job is told which try it plays."""
    tries = _demo_script()["builder"][fid]
    return [tries[min(n, len(tries)) - 1]]


def _with_demo_inspectors(builders: dict) -> dict:
    """A script with the demo's inspectors, who check more than the builder's own tests."""
    return script(builders, _demo_script()["inspector"])


def test_a_base_branch_that_nobody_may_push_to(tmp_path, capsys):
    """state = "branch" on a remote that refuses every push to main, with a fresh clone for every job.

    The plan comes as a pull request and nothing is built before it is merged. The run log and the
    tries live on the state branch, so they are counted from job to job. A feature that waits for review
    is not built again, also in a shallow clone of one branch. And main only moves when a person merges.
    """
    remote = _protected_remote(tmp_path)
    seed_main = _remote(remote, "rev-parse", "main")
    probe = tmp_path / "probe"
    subprocess.run(["git", "clone", "-q", str(remote), str(probe)], check=True)
    git(probe, "commit", "-q", "--allow-empty", "-m", "a direct commit")
    refused = subprocess.run(["git", "push", "origin", "main"], cwd=probe, capture_output=True, text=True)
    assert refused.returncode != 0 and "main is protected" in refused.stderr   # the remote does what it says

    # job 1: the request comes in. The planner is the only agent, and its plan goes to a branch.
    job = Job(tmp_path, remote, "job1")
    assert job.run(REQUEST) == EXIT_OK
    assert "PLAN 3 features, on the branch factory/plan" in capsys.readouterr().out
    assert {r["role"] for r in job.line.audit()} == {"planner"}
    assert job.untouched() and not (job.repo / "feature_list.json").exists()
    assert git(job.repo, "diff", "--name-only", "main...factory/plan").split() == ["feature_list.json"]
    step = job.push()
    assert step.returncode == 0, step.stderr
    assert _remote(remote, "for-each-ref", "--format=%(refname:short)", "refs/heads").split() == \
        ["factory-state", "factory/plan", "main"]
    plan = _pulls(tmp_path)[0]
    assert (plan["head"], plan["base"], plan["title"]) == ("factory/plan", "main", "factory: plan")
    assert "A plan with 3 features" in plan["body"] and "Nothing is built until this pull request is merged" in plan["body"]
    assert "> " + REQUEST in plan["body"] and "- [ ] An empty list gives an empty dict" in plan["body"]

    # job 2: the schedule fires before anyone merged the plan. No agent is paid, with or without a request.
    job = Job(tmp_path, remote, "job2", shallow=True)
    assert job.run() == EXIT_OK and job.run(REQUEST) == EXIT_OK
    assert capsys.readouterr().out.count("The plan waits for review on factory/plan") == 2
    assert job.line.audit() == [] and job.push().returncode == 0 and len(_pulls(tmp_path)) == 1

    _merge_on_remote(remote, "factory/plan", tmp_path)                       # a person reviews the plan and merges it
    planned_main = _remote(remote, "rev-parse", "main")

    # job 3: three builders. F001 passes, the inspector fails F002, the gate fails F003.
    job = Job(tmp_path, remote, "job3", {fid: _try(1, fid) for fid in ("F001", "F002", "F003")}, shallow=True)
    assert job.run() == EXIT_FEATURE_FAILED
    assert job.built() == {"F001", "F002", "F003"} and job.tries() == {"F001": 1, "F002": 1, "F003": 1}
    assert job.untouched()                                                   # no run log commit on main, no stray file
    assert git(job.repo, "diff", "--name-only", "main...factory/F001").split() == \
        ["feature_list.json", "tally/categories.py", "tests/test_categories.py"]
    log = git(job.repo, "show", "factory-state:progress.md")
    assert "PLAN wrote 3 features" in log and "Plan written. Nothing built yet." in log   # the planner's own lines
    assert "NOTE F001 (try 1): Built by_category" in log and "FAIL F002: Inspector failed it" in log
    assert job.push().returncode == 0
    assert [p["head"] for p in _pulls(tmp_path)] == ["factory/plan", "factory/F001"]
    assert "This was try" in _pulls(tmp_path)[1]["body"]

    # job 4: a shallow clone of one branch holds no factory/F001. The remote is asked, and F001 is left alone.
    job = Job(tmp_path, remote, "job4", {"F001": _try(1, "F001"), "F002": _try(2, "F002"), "F003": _try(2, "F003")},
              shallow=True)
    assert "factory/F001" not in git(job.repo, "branch", "--all")             # the clone has never heard of it
    assert job.tries() == {"F001": 0, "F002": 0, "F003": 0}                  # before the run, this clone knows nothing
    assert job.run() == EXIT_FEATURE_FAILED
    assert "Waiting for review, skipped: F001" in capsys.readouterr().out
    assert job.built() == {"F002", "F003"} and job.tries() == {"F001": 1, "F002": 2, "F003": 2}
    assert job.untouched() and job.push().returncode == 0

    # job 5: the third try of F003 passes. Job 6 finds nothing to do.
    job = Job(tmp_path, remote, "job5", {"F003": _try(3, "F003")})
    assert job.tries() == {"F001": 1, "F002": 2, "F003": 2}                  # a full clone reads the state branch at once
    assert job.run() == EXIT_OK and job.built() == {"F003"} and job.tries()["F003"] == 3
    assert job.push().returncode == 0
    job = Job(tmp_path, remote, "job6", shallow=True)
    assert job.run() == EXIT_OK and job.built() == set() and job.push().returncode == 0

    assert [p["head"] for p in _pulls(tmp_path)] == ["factory/plan", "factory/F001", "factory/F002", "factory/F003"]
    assert _remote(remote, "rev-parse", "main") == planned_main != seed_main  # main moved once: the merge of the plan
    assert _remote(remote, "ls-tree", "--name-only", "factory-state").split() == ["factory_state.json", "progress.md"]
    assert _remote(remote, "log", "--format=%s", "factory-state").split("\n") == \
        ["factory: run log"] * 3 + ["factory: plan"]                         # one commit for each run that did something
    for branch in ("factory/F001", "factory/F002", "factory/F003"):          # each pull request merges cleanly
        _merge_on_remote(remote, branch, tmp_path)
    final = tmp_path / "final"
    subprocess.run(["git", "clone", "-q", str(remote), str(final)], check=True)
    assert all(f.passes for f in F.load(final)) and not (final / "progress.md").exists()
    assert subprocess.run("./init.sh test", shell=True, cwd=final).returncode == 0


def test_the_action_fails_when_the_run_log_cannot_be_pushed(tmp_path):
    """A rule that also protects the state branch would lose the tries without a word. The step says so and fails."""
    remote = _protected_remote(tmp_path)
    hook = remote / "hooks" / "pre-receive"
    hook.write_text(REFUSE_MAIN.replace('"refs/heads/main"', '"refs/heads/factory-state"'))
    job = Job(tmp_path, remote, "job1")
    assert job.run(REQUEST) == EXIT_OK
    step = job.push()
    assert step.returncode == 1 and "::error::The run log could not be pushed to the branch factory-state" in step.stdout
    assert [p["head"] for p in _pulls(tmp_path)] == ["factory/plan"]         # the work that was paid for is still sent


def test_state_on_a_branch_with_no_remote(tmp_path, capsys):
    """One machine, no remote: the state branch is local. The plan is merged by hand, and tries are counted."""
    repo = _project(tmp_path / "solo")
    ln = Line(repo, _with_demo_inspectors({"F002": _try(1, "F002") + _try(2, "F002")}), max_features_per_run=2)
    assert ln.run(REQUEST) == EXIT_OK
    assert ln.run() == EXIT_OK and "The plan waits for review on factory/plan" in capsys.readouterr().out
    assert main(["status", "--repo", str(repo)]) == 0
    assert "A plan waits for review on factory/plan" in capsys.readouterr().out
    git(repo, "merge", "-q", "--no-ff", "-m", "merge the plan", "factory/plan")

    assert ln.run() == EXIT_FEATURE_FAILED                                    # F001 passes, F002 fails its first try
    assert git(repo, "branch", "--list", "factory/*", "--format=%(refname:short)").split() == ["factory/F001"]
    assert {f.id: f.tries for f in S.features(repo, ln.cfg())} == {"F001": 1, "F002": 1, "F003": 0}
    assert git(repo, "status", "--porcelain") == "" and git(repo, "log", "-1", "--format=%s") == "merge the plan"
    assert ln.run() == EXIT_OK                                                # F002 again, and F003
    assert {f.id: f.tries for f in S.features(repo, ln.cfg())} == {"F001": 1, "F002": 2, "F003": 1}
    assert main(["status", "--repo", str(repo)]) == 0
    assert "[r] F002  tries=2" in capsys.readouterr().out
    from factory.report import collect
    assert collect(repo)["agent_runs"] == 9                                   # the report reads the log from the branch


def test_a_remote_that_does_not_answer_stops_the_run_before_any_agent(tmp_path, capsys):
    """Without the state branch a run cannot know the tries or the open pull requests. It must not guess."""
    remote = _protected_remote(tmp_path)
    job = Job(tmp_path, remote, "job1")
    git(job.repo, "config", "remote.origin.url", str(tmp_path / "gone.git"))
    assert job.run(REQUEST) == EXIT_NOT_READY
    err = capsys.readouterr().err
    assert 'state = "branch": the remote origin did not answer (fatal:' in err and "No agent ran." in err
    assert job.line.audit() == [] and not git(job.repo, "branch", "--list", "factory/*")


def test_runs_on_both_sides_are_not_merged_by_a_guess(tmp_path, capsys):
    """This clone has a run that was never pushed, and the remote has another one. The run stops and says what to do."""
    remote = _protected_remote(tmp_path)
    first = Job(tmp_path, remote, "job1")
    assert first.run(REQUEST) == EXIT_OK and first.push().returncode == 0
    _merge_on_remote(remote, "factory/plan", tmp_path)
    late = Job(tmp_path, remote, "late", max_features_per_run=1)
    assert late.run() == EXIT_OK and late.built() == {"F001"}                 # a run whose log is never pushed
    other = Job(tmp_path, remote, "other", max_features_per_run=2)
    assert other.run() == EXIT_OK and other.built() == {"F001", "F002"} and other.push().returncode == 0
    capsys.readouterr()
    assert late.run() == EXIT_NOT_READY
    err = capsys.readouterr().err
    assert "has runs here that origin does not have" in err and "No agent ran." in err
    assert late.tries() == {"F001": 1, "F002": 0, "F003": 0}                  # its own log is still there

    ahead = Job(tmp_path, remote, "ahead", max_features_per_run=1)
    assert ahead.run() == EXIT_OK and ahead.built() == {"F003"}               # not pushed: this clone is ahead
    assert ahead.run() == EXIT_OK and ahead.tries() == {"F001": 1, "F002": 1, "F003": 1}   # and it keeps what it has


def test_moving_to_a_state_branch_keeps_the_run_log_and_the_tries(tmp_path):
    """A repository that ran with state = "base" has its log on main. The first run in the new mode starts from it."""
    repo = _project(tmp_path / "moved", toml='[factory]\nmerge = "branch"\n')
    ln = Line(repo, _with_demo_inspectors({"F002": _try(1, "F002")}), max_features_per_run=2)
    assert ln.run(REQUEST) == EXIT_FEATURE_FAILED                             # state = "base": plan and log on main
    assert "factory: run log" in git(repo, "log", "--format=%s", "main") and F.load(repo)[1].tries == 1
    (repo / "factory.toml").write_text(STATE_TOML)
    git(repo, "commit", "-q", "-am", "keep the run log on a branch")
    head = git(repo, "rev-parse", "HEAD")

    ln = Line(repo, _with_demo_inspectors({"F002": _try(2, "F002")}), max_features_per_run=1)
    assert {f.id: f.tries for f in S.features(repo, ln.cfg())} == {"F001": 1, "F002": 1, "F003": 0}
    assert ln.run() == EXIT_OK                                                # F001 waits for review: F002, second try
    assert {f.id: f.tries for f in S.features(repo, ln.cfg())} == {"F001": 1, "F002": 2, "F003": 0}
    assert git(repo, "rev-parse", "HEAD") == head and git(repo, "status", "--porcelain") == ""
    log = git(repo, "show", "factory-state:progress.md")
    assert log.count("PASS F001") == 1 and "FAIL F002" in log and "PASS F002" in log   # the old lines came along
    assert git(repo, "diff", "--name-only", "main...factory/F002").split() == \
        ["feature_list.json", "tally/dates.py", "tests/test_dates.py"]       # the branch still leaves the old log alone


def test_a_state_branch_that_git_cannot_keep_stops_the_run_before_any_agent(tmp_path, capsys):
    """The name is well formed, but a branch of this repository is in its way. Found after the run, the log would be lost."""
    repo = _project(tmp_path / "clash")
    git(repo, "branch", "factory-state/notes")
    ln = Line(repo, script({}))
    assert ln.run(REQUEST) == EXIT_NOT_READY
    err = capsys.readouterr().err
    assert "state_branch = 'factory-state' cannot be used here: the branch factory-state/notes is in the way" in err
    assert "No agent ran." in err and ln.audit() == []


def test_a_run_log_that_cannot_be_saved_is_said_out_loud(tmp_path, capsys, monkeypatch):
    repo = _project(tmp_path / "lost")
    ln = Line(repo, script({}), max_features_per_run=1)
    assert ln.run(REQUEST) == EXIT_OK
    git(repo, "merge", "-q", "--no-ff", "-m", "merge the plan", "factory/plan")

    def broken(*args, **kwargs):
        raise RuntimeError("git update-ref failed: cannot lock ref")
    monkeypatch.setattr(G, "commit_files", broken)
    assert ln.run() == EXIT_NOT_READY                                         # F001 passed, but the next run would not know
    err = capsys.readouterr().err
    assert "The run log could not be saved on the branch factory-state" in err and ".factory/state" in err
    monkeypatch.undo()
    assert {f.id: f.tries for f in S.features(repo, ln.cfg())} == {"F001": 0, "F002": 0, "F003": 0}


def test_a_planner_that_commits_its_own_plan_is_taken_as_it_is(tmp_path, capsys):
    """Some planners commit what they wrote. The plan must not be lost because nothing is left to commit."""
    repo = _project(tmp_path / "eager")
    commit = {"tool": "Bash", "command": "git add feature_list.json progress.md && "
                                         "git -c user.name=planner -c user.email=planner@localhost commit -q -m 'my plan'"}
    eager = script({})
    eager["planner"] = {"actions": PLAN["actions"] + [commit]}
    ln = Line(repo, eager)
    assert ln.run(REQUEST) == EXIT_OK
    assert [r["blocked"] for r in ln.audit()] == [False, False, False]
    assert git(repo, "log", "--format=%s", "main..factory/plan").split("\n") == ["factory: plan 3 features", "my plan"]
    assert git(repo, "diff", "--name-only", "main...factory/plan").split() == ["feature_list.json"]   # the log is not in it
    capsys.readouterr()
    assert main(["pr-body", "plan", "--repo", str(repo)]) == 0
    body = capsys.readouterr().out
    assert "A plan with 3 features" in body and "> " + REQUEST in body
    assert "Plan written. Nothing built yet." in git(repo, "show", "factory-state:progress.md")


def test_the_planner_adds_to_the_run_log_and_never_doubles_it():
    from factory.orchestrator import added_text
    old = "# Progress\n\n- 1 PLAN wrote 3 features\n- 2 PASS F001\n"
    assert added_text(old, old + "Plan written.\n") == "Plan written.\n"
    assert added_text("", "# Progress\nPlan written.\n") == "# Progress\nPlan written.\n"
    assert added_text(old, old) == ""
    # a planner that wrote a line above the old log: only its own lines are taken, not the whole log again
    assert added_text(old, "Second plan.\n" + old + "Plan written.\n") == "Second plan.\nPlan written.\n"
    assert added_text(old, "A log of my own\n") == "A log of my own\n"


def test_a_feature_may_not_take_the_branch_of_the_plan(tmp_path, capsys):
    repo = _project(tmp_path / "clash")
    assert main(["add", "A thing", "--id", "plan", "--step", "it works", "--repo", str(repo)]) == 0
    assert Line(repo, script({})).run() == EXIT_NOT_READY
    assert "a feature uses the branch factory/plan" in capsys.readouterr().err


def test_the_state_commit_touches_nothing_that_is_checked_out(tmp_path):
    repo = _project(tmp_path / "plumb")
    (repo / "notes.txt").write_text("work in progress\n")                    # a person's own change, not committed
    git(repo, "add", "notes.txt")
    head, index = git(repo, "rev-parse", "HEAD"), git(repo, "status", "--porcelain")
    first = G.commit_files(repo, "factory-state", {"progress.md": "one\n", "factory_state.json": "{}\n"}, "factory: run log")
    assert G.commit_files(repo, "factory-state", {"progress.md": "one\n", "factory_state.json": "{}\n"}, "again") == first
    second = G.commit_files(repo, "factory-state", {"progress.md": "one\ntwo\n", "factory_state.json": "{}\n"}, "more")
    assert git(repo, "rev-parse", f"{second}^") == first and G.show(repo, "factory-state", "progress.md") == "one\ntwo\n"
    assert (git(repo, "rev-parse", "HEAD"), git(repo, "status", "--porcelain")) == (head, index)
    assert git(repo, "symbolic-ref", "--short", "HEAD") == "main" and not (repo / "progress.md").exists()
