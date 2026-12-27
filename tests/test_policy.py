"""The guard with a working tree: test data, factory-owned files, extra protected paths, and the audit log."""
import asyncio
import json
import subprocess

import pytest

from conftest import git
from factory.config import Config, ConfigError
from factory.guard import Policy, check_tool
from factory.hooks import make_post_tool_use, make_pre_tool_use


@pytest.fixture
def repo(tmp_path):
    subprocess.run(["git", "init", "-q", "-b", "main", str(tmp_path)], check=True)
    (tmp_path / "tests" / "data").mkdir(parents=True)
    (tmp_path / "tests" / "data" / "expected.csv").write_text("a,b\n")
    (tmp_path / "tests" / "__snapshots__").mkdir()
    (tmp_path / "tests" / "__snapshots__" / "page.snap").write_text("snap\n")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-q", "-m", "base")
    return tmp_path


def test_existing_test_data_is_read_only_new_files_are_fine(repo):
    policy = Config().policy("builder", repo)
    for path in ["tests/data/expected.csv", str(repo / "tests" / "data" / "expected.csv"), "tests/__snapshots__/page.snap"]:
        verdict = check_tool("Write", {"file_path": path}, policy=policy)
        assert not verdict.allowed and "existing test data" in verdict.reason, path
    assert not check_tool("Bash", {"command": "echo x > tests/data/expected.csv"}, policy=policy).allowed
    assert not check_tool("Bash", {"command": "rm tests/data/expected.csv"}, policy=policy).allowed
    assert check_tool("Write", {"file_path": "tests/data/new_case.csv"}, policy=policy).allowed
    assert check_tool("Edit", {"file_path": "tests/test_app.py"}, policy=policy).allowed
    # no fixture rule when the list is empty
    assert check_tool("Write", {"file_path": "tests/data/expected.csv"},
                      policy=Config(fixture_paths=[]).policy("builder", repo)).allowed


def test_existing_test_setup_is_read_only_a_new_settings_file_is_fine(repo):
    (repo / "init.sh").write_text("#!/usr/bin/env bash\npython -m pytest -q\n")
    (repo / "web").mkdir()
    (repo / "web" / "jest.config.js").write_text("module.exports = {}\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "test setup")
    policy = Config().policy("builder", repo)
    for path in ["init.sh", str(repo / "init.sh"), "web/jest.config.js"]:
        verdict = check_tool("Edit", {"file_path": path}, policy=policy)
        assert not verdict.allowed and "test setup" in verdict.reason, path
    assert not check_tool("Bash", {"command": "sed -i 's/-q/-q -k smoke/' init.sh"}, policy=policy).allowed
    assert check_tool("Bash", {"command": "./init.sh test"}, policy=policy).allowed
    # not on the base branch yet: a builder may add it
    assert check_tool("Write", {"file_path": "pytest.ini"}, policy=policy).allowed
    assert check_tool("Write", {"file_path": "api/jest.config.js"}, policy=policy).allowed
    # the planner writes init.sh with the plan
    assert check_tool("Write", {"file_path": "init.sh"}, policy=Config().policy("planner", repo)).allowed


def test_gate_inputs_from_config(tmp_path):
    (tmp_path / "factory.toml").write_text(
        '[factory]\ntest_command = "make test"\ngate_inputs = ["Makefile", "ci/*.sh"]\n')
    policy = Config.load(tmp_path).policy("builder")
    assert not check_tool("Edit", {"file_path": "Makefile"}, policy=policy).allowed
    assert not check_tool("Bash", {"command": "echo 'exit 0' > ci/unit.sh"}, policy=policy).allowed
    assert check_tool("Edit", {"file_path": "pytest.ini"}, policy=policy).allowed     # the list was replaced
    assert check_tool("Edit", {"file_path": "init.sh"}, policy=policy).allowed        # make test names no script
    (tmp_path / "factory.toml").write_text('[factory]\ngate_inputs = "init.sh"\n')
    with pytest.raises(ConfigError, match="gate_inputs must be a list of strings"):
        Config.load(tmp_path)


def test_only_the_planner_writes_the_feature_list():
    assert check_tool("Write", {"file_path": "feature_list.json"}, policy=Policy(role="planner")).allowed
    for role in ("builder", "inspector"):
        assert not check_tool("Write", {"file_path": "feature_list.json"}, policy=Policy(role=role)).allowed
        assert not check_tool("Bash", {"command": "echo {} > factory_state.json"}, policy=Policy(role=role)).allowed
    assert check_tool("Read", {"file_path": "feature_list.json"}, policy=Policy(role="builder")).allowed


def test_extra_protected_paths_from_config(tmp_path):
    (tmp_path / "factory.toml").write_text('[factory]\nprotected_paths = ["migrations/**", "infra/*.tf"]\n')
    policy = Config.load(tmp_path).policy("builder")
    assert not check_tool("Write", {"file_path": "migrations/0002_add.sql"}, policy=policy).allowed
    assert not check_tool("Bash", {"command": "sed -i s/a/b/ infra/main.tf"}, policy=policy).allowed
    assert check_tool("Write", {"file_path": "src/migrations_helper.py"}, policy=policy).allowed


def test_the_audit_log_and_the_factory_folder_are_protected():
    for path in [".factory/audit.jsonl", ".factory/gate.jsonl", "/repo/.factory/last_run.json"]:
        assert not check_tool("Write", {"file_path": path}).allowed, path


def test_denied_calls_are_logged_with_the_reason(tmp_path):
    log = tmp_path / ".factory" / "audit.jsonl"
    pre = make_pre_tool_use(False, policy=Policy(role="builder"), audit_file=log, role="builder", feature_id="F1")
    post = make_post_tool_use(log, "builder", "F1")
    denied = asyncio.run(pre({"tool_name": "Bash", "tool_input": {"command": "git push origin main"},
                              "session_id": "s1"}, "call-1", None))
    assert denied["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert asyncio.run(pre({"tool_name": "Bash", "tool_input": {"command": "pytest -q"}}, "call-2", None)) == {}
    asyncio.run(post({"tool_name": "Bash", "tool_input": {"command": "pytest -q"}, "session_id": "s1"}, "call-2", None))
    rows = [json.loads(line) for line in log.read_text().splitlines()]
    assert [(r["id"], r["blocked"]) for r in rows] == [("call-1", True), ("call-2", False)]
    assert rows[0]["reason"].startswith("Blocked by the factory guard") and rows[0]["session"] == "s1"
    assert "reason" not in rows[1]


def test_config_checks_types_and_warns_on_unknown_keys(tmp_path):
    toml = tmp_path / "factory.toml"
    toml.write_text('[factory]\ngate_runs = "three"\n')
    with pytest.raises(ConfigError, match="gate_runs must be a whole number"):
        Config.load(tmp_path)
    toml.write_text('[factory]\nmerge = "rebase"\n')
    with pytest.raises(ConfigError, match='merge must be "branch" or "local"'):
        Config.load(tmp_path)
    toml.write_text('[factory]\nparallel_builders = 0\n')
    with pytest.raises(ConfigError, match="parallel_builders must be 1 or more"):
        Config.load(tmp_path)
    toml.write_text("[factory\n")
    with pytest.raises(ConfigError, match="not valid TOML"):
        Config.load(tmp_path)
    toml.write_text('[factory]\nparalel_builders = 5\nbuilder_budget_usd = 3\n')
    cfg = Config.load(tmp_path)
    assert cfg.warnings == ["factory.toml: unknown key 'paralel_builders' is ignored"]
    assert cfg.parallel_builders == 3 and cfg.builder_budget_usd == 3.0


def test_environment_can_pick_the_agent_backend(tmp_path, monkeypatch):
    monkeypatch.setenv("FACTORY_AGENT", "scripted")
    monkeypatch.setenv("FACTORY_AGENT_SCRIPT", "/tmp/s.json")
    cfg = Config.load(tmp_path)
    assert (cfg.agent, cfg.agent_script) == ("scripted", "/tmp/s.json")
