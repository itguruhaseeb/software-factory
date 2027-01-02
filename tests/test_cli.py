"""The factory command: init, doctor, add, status, pr-body, report, demo."""
import json
import subprocess
from pathlib import Path

from conftest import git
from factory import features as F
from factory import scaffold
from factory.cli import main
from factory.orchestrator import EXIT_OK, run_gate

ROOT = Path(__file__).parents[1]
REQUEST = "Totals for each category, entries between two days, and the largest categories."


def new_repo(path: Path, branch: str = "main") -> Path:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", "-b", branch, str(path)], check=True)
    return path


def test_init_writes_a_working_setup(tmp_path, capsys):
    repo = new_repo(tmp_path / "app", branch="develop")
    (repo / "pyproject.toml").write_text("[project]\nname = 'x'\n")
    assert main(["init", "--repo", str(repo), "--ci", "github", "--claude-hooks"]) == 0
    out = capsys.readouterr().out
    assert "Detected Python" in out
    for rel in ["factory.toml", "init.sh", "CLAUDE.md", ".github/workflows/factory.yml", ".claude/settings.json",
                ".claude/hooks/guard.py", ".claude/hooks/stop_gate.py", ".gitignore"]:
        assert (repo / rel).exists(), rel
    assert 'base_branch = "develop"' in (repo / "factory.toml").read_text()       # the branch you are on
    assert "python -m pytest -q" in (repo / "init.sh").read_text()
    assert (repo / "init.sh").stat().st_mode & 0o111
    assert ".factory/" in (repo / ".gitignore").read_text().splitlines()
    from factory.config import Config
    assert Config.load(repo).warnings == []                                        # the template is valid

    (repo / "init.sh").write_text("mine\n")
    assert main(["init", "--repo", str(repo)]) == 0                                # a second run keeps your files
    assert (repo / "init.sh").read_text() == "mine\n"
    assert main(["init", "--repo", str(repo), "--force"]) == 0
    assert "pytest" in (repo / "init.sh").read_text()


def test_stack_detection(tmp_path):
    cases = {"package.json": ('{"scripts": {"test": "vitest run", "dev": "vite"}}', "npm test"),
             "go.mod": ("module x\n", "go test ./..."), "Cargo.toml": ("[package]\n", "cargo test"),
             "requirements.txt": ("flask\n", "python -m pytest -q")}
    for marker, (content, test_cmd) in cases.items():
        d = tmp_path / marker.replace(".", "_")
        d.mkdir()
        (d / marker).write_text(content)
        assert scaffold.detect_stack(d)[2] == test_cmd, marker
    assert scaffold.detect_stack(tmp_path) is None
    assert "exit 1" in scaffold.init_sh(None)                                      # an unknown stack must not pass the gate


def test_doctor_finds_what_is_wrong(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("FACTORY_AGENT", "scripted")
    monkeypatch.setenv("FACTORY_AGENT_SCRIPT", str(ROOT / "factory" / "demo_project" / "script.json"))
    assert main(["doctor", "--repo", str(tmp_path)]) == 1
    assert "is a git repository" in capsys.readouterr().out
    repo = new_repo(tmp_path / "app")
    main(["init", "--repo", str(repo)])
    (repo / "factory.toml").write_text('[factory]\nbase_branch = "trunk"\ntest_comand = "x"\n')
    assert main(["doctor", "--repo", str(repo)]) == 1
    out = capsys.readouterr().out
    assert "base_branch is trunk" in out and "unknown key 'test_comand'" in out
    (repo / "factory.toml").write_text('[factory]\nbase_branch = "main"\n')
    (repo / "init.sh").write_text("#!/usr/bin/env bash\nexit 0\n")
    (repo / "init.sh").chmod(0o755)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "setup")
    assert main(["doctor", "--repo", str(repo), "--run-tests"]) == 0
    assert "Ready." in capsys.readouterr().out


def test_doctor_fails_when_the_test_setup_is_not_committed(tmp_path, capsys, monkeypatch):
    """Issue 48: after `factory init` with nothing committed, doctor said Ready. No builder would have had init.sh."""
    monkeypatch.setenv("FACTORY_AGENT", "scripted")
    monkeypatch.setenv("FACTORY_AGENT_SCRIPT", str(ROOT / "factory" / "demo_project" / "script.json"))
    repo = new_repo(tmp_path / "app")
    (repo / "pyproject.toml").write_text("[project]\nname = 'x'\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "the app")
    assert main(["init", "--repo", str(repo)]) == 0
    setup = 'git add factory.toml init.sh CLAUDE.md .gitignore && git commit -m "factory setup"'
    assert setup in capsys.readouterr().out                                        # init gives the exact command

    assert main(["doctor", "--repo", str(repo)]) == 1
    out = capsys.readouterr().out
    assert "[ FAIL ] init.sh is not committed on main, so no builder will have it" in out
    assert 'Run: git add init.sh && git commit -m "factory setup"' in out
    assert "[ warn ] factory.toml and CLAUDE.md are not committed on main" in out
    assert "1 problem(s) to fix before a run" in out

    git(repo, "add", "factory.toml", "init.sh", "CLAUDE.md", ".gitignore")
    git(repo, "commit", "-q", "-m", "factory setup")
    assert main(["doctor", "--repo", str(repo)]) == 0
    out = capsys.readouterr().out
    assert "[  ok  ] the test setup is committed on main: init.sh" in out and "not committed" not in out

    (repo / "factory.toml").write_text('[factory]\ntest_command = "bash ci/test.sh"\n')
    assert main(["doctor", "--repo", str(repo)]) == 1                              # a script that is not there at all
    assert "[ FAIL ] ci/test.sh is missing, and the test command `bash ci/test.sh` needs it" in capsys.readouterr().out


def test_add_status_pr_body_and_report(line, capsys):
    ln = line(merge="branch", max_features_per_run=1)
    repo = str(ln.repo)
    assert ln.run(REQUEST) == EXIT_OK
    capsys.readouterr()

    assert main(["add", "A user can export entries as CSV", "--step", "to_csv(entries) returns text",
                 "--step", "fields with a comma are quoted", "--repo", repo]) == 0
    assert main(["add", "no rules", "--repo", repo]) == 2                          # a feature needs a done rule
    feats = F.load(ln.repo)
    assert feats[-1].id == "F004" and len(feats[-1].steps) == 2 and not feats[-1].passes
    assert git(ln.repo, "status", "--porcelain", "--untracked-files=no") == ""    # committed
    capsys.readouterr()

    assert main(["status", "--repo", repo, "--json"]) == 0
    status = json.loads(capsys.readouterr().out)
    assert status["counts"] == {"passing": 0, "in review": 1, "queued": 3, "blocked": 0}
    assert status["features"][0]["branch"] == "factory/F001" and status["last_run"]["passed"] == 1

    assert main(["status", "--repo", repo]) == 0
    assert "[r] F001" in capsys.readouterr().out

    assert main(["pr-body", "factory/F001", "--repo", repo]) == 0
    body = capsys.readouterr().out
    assert "F001: A user can get the total amount for each category" in body
    assert "passed 3 of 3 runs in a row" in body and "- [ ] An empty list gives an empty dict" in body
    assert main(["pr-body", "F404", "--repo", repo]) == 2
    capsys.readouterr()

    assert main(["report", "--repo", repo]) == 0
    html = (ln.repo / ".factory" / "report.html").read_text()
    assert "In review" in html and "factory/F001" in html and "<script" not in html


def test_report_escapes_text_from_the_repository(line):
    from factory.report import render, collect
    ln = line(merge="branch", max_features_per_run=1)
    ln.run(REQUEST)
    main(["add", "<script>alert(1)</script>", "--step", "x", "--repo", str(ln.repo)])
    html = render(collect(ln.repo))
    assert "<script>alert(1)</script>" not in html and "&lt;script&gt;" in html


def test_gate_time_limit(tmp_path):
    ok, tail = run_gate(tmp_path, "sleep 5", runs=2, timeout_s=1, log_file=tmp_path / "gate.jsonl")
    assert not ok and "time limit of 1s" in tail
    assert json.loads((tmp_path / "gate.jsonl").read_text().splitlines()[0])["exit"] == 124


def test_demo_runs_green(tmp_path, capsys):
    assert main(["demo", "--dir", str(tmp_path / "demo")]) == 0
    out = capsys.readouterr().out
    assert "blocked 3" in out and "[x] F003  tries=3" in out
    assert (tmp_path / "demo" / ".factory" / "report.html").exists()


def test_packaged_hooks_match_the_ones_in_this_repository():
    for name in ["hooks/guard.py", "hooks/stop_gate.py"]:
        assert (ROOT / ".claude" / name).read_text() == (ROOT / "factory" / "templates" / "claude" / name).read_text(), name
    # One difference is on purpose: agents that work on this repository may push their own branches, so the
    # repository's settings drop the git push deny. The guard still refuses pushes to main, force pushes and
    # deletes, and GitHub protects main. The template that `factory init` installs keeps the deny.
    repo = json.loads((ROOT / ".claude" / "settings.json").read_text())
    packaged = json.loads((ROOT / "factory" / "templates" / "claude" / "settings.json").read_text())
    assert "Bash(git push:*)" in packaged["permissions"]["deny"]
    packaged["permissions"]["deny"].remove("Bash(git push:*)")
    assert repo == packaged


def test_claude_code_hook_blocks_and_allows(tmp_path):
    hook = ROOT / ".claude" / "hooks" / "guard.py"
    env = {"CLAUDE_PROJECT_DIR": str(ROOT), "PATH": "/usr/bin:/bin:/usr/local/bin"}

    def call(tool, tool_input):
        return subprocess.run(["python3", str(hook)], input=json.dumps({"tool_name": tool, "tool_input": tool_input}),
                              capture_output=True, text=True, env=env)

    blocked = call("Bash", {"command": "git push origin main"})
    assert blocked.returncode == 2 and "push to the main branch" in blocked.stderr
    assert call("Bash", {"command": "python -m pytest -q"}).returncode == 0
    assert call("Read", {"file_path": ".env"}).returncode == 2
    # a hook without the factory package blocks, and says so
    lonely = subprocess.run(["python3", "-S", str(hook)], input="{}", capture_output=True, text=True,
                            env={"CLAUDE_PROJECT_DIR": str(tmp_path), "PATH": "/usr/bin:/bin"}, cwd=tmp_path)
    assert lonely.returncode == 2 and "not installed" in lonely.stderr


def test_state_branch_settings_are_checked(tmp_path, capsys):
    repo = new_repo(tmp_path / "app")
    toml = repo / "factory.toml"
    toml.write_text('[factory]\nstate = "branch"\n')
    assert main(["state-branch", "--repo", str(repo)]) == 0 and capsys.readouterr().out == "factory-state\n"
    toml.write_text('[factory]\nstate = "branch"\nstate_branch = "ops/factory-log"\n')
    assert main(["state-branch", "--repo", str(repo)]) == 0 and capsys.readouterr().out == "ops/factory-log\n"
    toml.write_text('[factory]\nmerge = "local"\nstate_branch = "main"\n')        # state = "base": the name is not used
    assert main(["state-branch", "--repo", str(repo)]) == 0 and capsys.readouterr().out == ""
    for lines, why in [('state = "remote"', 'state must be "base" or "branch"'),
                       ('state = "branch"\nmerge = "local"', 'does not go with merge = "local"'),
                       ('state = "branch"\nstate_branch = "main"', "must not be the base branch"),
                       ('state = "branch"\nbase_branch = "trunk"\nstate_branch = "trunk"', "must not be the base branch"),
                       ('state = "branch"\nstate_branch = "factory/state"', "must not be factory or start with factory/"),
                       ('state = "branch"\nstate_branch = "factory"', "must not be factory or start with factory/"),
                       ('state = "branch"\nstate_branch = "main/log"', "one name is the start of the other"),
                       ('state = "branch"\nbase_branch = "ops/trunk"\nstate_branch = "ops"', "one name is the start of the other"),
                       ('state = "branch"\nstate_branch = "logs/.state"', "must be a plain branch name"),
                       ('state = "branch"\nstate_branch = "x.lock/y"', "must be a plain branch name"),
                       ('state = "branch"\nstate_branch = "a//b"', "must be a plain branch name"),
                       ('state = "branch"\nstate_branch = "-force"', "must be a plain branch name"),
                       ('state = "branch"\nstate_branch = "a..b"', "must be a plain branch name"),
                       ('state = "branch"\nstate_branch = "two words"', "must be a plain branch name"),
                       ('state = "branch"\nstate_branch = "x.lock"', "must be a plain branch name")]:
        toml.write_text(f"[factory]\n{lines}\n")
        assert main(["state-branch", "--repo", str(repo)]) == 2, lines
        assert why in capsys.readouterr().err, lines
    toml.write_text('[factory]\nstate = "branch"\n')
    assert main(["pr-body", "plan", "--repo", str(repo)]) == 2                    # no plan was written yet
    assert "there is no plan on factory/plan" in capsys.readouterr().err


def test_doctor_asks_the_remote_for_the_state_branch(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("FACTORY_AGENT", "scripted")
    monkeypatch.setenv("FACTORY_AGENT_SCRIPT", str(ROOT / "factory" / "demo_project" / "script.json"))
    repo = new_repo(tmp_path / "app")
    main(["init", "--repo", str(repo)])
    (repo / "factory.toml").write_text('[factory]\nstate = "branch"\n')
    (repo / "init.sh").write_text("#!/usr/bin/env bash\nexit 0\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "setup")
    capsys.readouterr()

    assert main(["doctor", "--repo", str(repo)]) == 0
    out = capsys.readouterr().out
    assert '[  ok  ] state = "branch": the run log is kept on the branch factory-state' in out
    assert "[ warn ] no remote named origin, so the branch factory-state stays on this machine" in out

    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)
    git(repo, "remote", "add", "origin", str(remote))
    git(repo, "push", "-q", "origin", "main")
    assert main(["doctor", "--repo", str(repo)]) == 0
    assert "[  ok  ] origin has no branch factory-state yet: the first run makes it" in capsys.readouterr().out
    git(repo, "push", "-q", "origin", "main:factory-state", "main:factory/plan")
    assert main(["doctor", "--repo", str(repo)]) == 0
    out = capsys.readouterr().out
    assert "[  ok  ] origin has the branch factory-state" in out and "[ warn ] a plan waits for review on factory/plan" in out

    git(repo, "config", "remote.origin.url", str(tmp_path / "gone.git"))
    assert main(["doctor", "--repo", str(repo)]) == 1                             # a run would stop here too
    out = capsys.readouterr().out
    assert "[ FAIL ] the remote origin did not answer" in out and "would stop before any agent starts" in out


def test_docs_and_the_workflow_template_name_one_release_tag():
    """A team copies these lines. They must all pin the same released version, never a moving branch."""
    import re
    root = Path(__file__).resolve().parent.parent
    files = ["README.md", "docs/deploy.md", "factory/templates/factory.yml"]
    refs = {f: set(re.findall(r"itguruhaseeb/software-factory@([\w.\-]+)", (root / f).read_text())) for f in files}
    assert all(refs.values()), refs
    tags = set().union(*refs.values())
    assert len(tags) == 1 and re.fullmatch(r"v\d+\.\d+\.\d+", next(iter(tags))), refs
