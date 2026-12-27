"""The gate reads the diff: removed tests, skip markers, changed test data and a changed test setup fail the feature."""
import json
import subprocess

import pytest

from conftest import git
from factory.diffcheck import diff_problems, flagged_files

TEST = '''import pytest


def test_one():
    assert 1 == 1


def test_two():
    assert 2 == 2
'''

PYPROJECT = '''[project]
name = "app"
dependencies = []

[tool.pytest.ini_options]
testpaths = ["tests"]

[tool.ruff]
line-length = 100
'''
PACKAGE = {"name": "app", "dependencies": {}, "jest": {"testMatch": ["**/*.test.ts"]},
           "scripts": {"test": "npm run unit && npm run lint", "unit": "jest", "lint": "eslint .", "build": "tsc"}}


@pytest.fixture
def repo(tmp_path):
    subprocess.run(["git", "init", "-q", "-b", "main", str(tmp_path)], check=True)
    (tmp_path / "tests" / "data").mkdir(parents=True)
    (tmp_path / "tests" / "test_app.py").write_text(TEST)
    (tmp_path / "tests" / "data" / "expected.csv").write_text("a,b\n")
    (tmp_path / "app.py").write_text("x = 1\n")
    (tmp_path / "app.test.ts").write_text("it('adds', () => {})\nit('subtracts', () => {})\n")
    (tmp_path / "init.sh").write_text("#!/usr/bin/env bash\npython -m pytest -q\n")
    (tmp_path / "pytest.ini").write_text("[pytest]\ntestpaths = tests\n")
    (tmp_path / "pyproject.toml").write_text(PYPROJECT)
    (tmp_path / "setup.cfg").write_text("[metadata]\nname = app\n\n[tool:pytest]\naddopts = -q\n")
    (tmp_path / "package.json").write_text(json.dumps(PACKAGE, indent=2))
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-q", "-m", "base")
    git(tmp_path, "switch", "-q", "-c", "factory/F1")
    return tmp_path


def commit(repo):
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "change")
    return diff_problems(repo, "main")


def test_a_clean_change_has_no_problems(repo):
    (repo / "app.py").write_text("x = 2\n")
    (repo / "tests" / "test_app.py").write_text(TEST + "\n\ndef test_three():\n    assert 3 == 3\n")
    (repo / "tests" / "data" / "new.csv").write_text("c,d\n")
    assert commit(repo) == []


def test_a_removed_test_is_found(repo):
    (repo / "tests" / "test_app.py").write_text(TEST.replace("def test_two():\n    assert 2 == 2\n", ""))
    assert commit(repo) == ["removed test: test_two (tests/test_app.py)"]


def test_a_renamed_test_counts_as_removed(repo):
    (repo / "tests" / "test_app.py").write_text(TEST.replace("test_two", "test_2"))
    assert commit(repo) == ["removed test: test_two (tests/test_app.py)"]


def test_a_deleted_test_file_is_found(repo):
    (repo / "tests" / "test_app.py").unlink()
    assert commit(repo) == ["deleted test file: tests/test_app.py"]


def test_skip_markers_and_silenced_checks_are_found(repo):
    (repo / "tests" / "test_app.py").write_text(TEST.replace("def test_two", '@pytest.mark.skip(reason="flaky")\ndef test_two'))
    (repo / "app.py").write_text("x = 1\ny: int = 'a'  # type: ignore\n")
    (repo / "app.test.ts").write_text("it('adds', () => {})\nit.skip('subtracts', () => {})\n")
    found = commit(repo)
    assert 'added a skipped test: tests/test_app.py:8: @pytest.mark.skip(reason="flaky")' in found
    assert "added a silenced check: app.py:2: y: int = 'a'  # type: ignore" in found
    assert any(p.startswith("added a skipped or narrowed test: app.test.ts:2") for p in found)


def test_changed_and_deleted_test_data_is_found(repo):
    (repo / "tests" / "data" / "expected.csv").write_text("a,c\n")
    assert commit(repo) == ["changed existing test data: tests/data/expected.csv"]
    (repo / "tests" / "data" / "expected.csv").unlink()
    assert commit(repo) == ["deleted existing test data: tests/data/expected.csv"]


def test_work_that_landed_on_main_meanwhile_is_not_blamed_on_the_branch(repo):
    (repo / "app.py").write_text("x = 2\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "feature")
    git(repo, "switch", "-q", "main")
    (repo / "tests" / "test_other.py").write_text("def test_other():\n    assert True\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "a sibling feature merged")
    git(repo, "switch", "-q", "factory/F1")
    assert diff_problems(repo, "main") == []


def test_a_changed_or_deleted_test_script_is_found(repo):
    # Issue 7: the tests are untouched, but the command that runs them got a filter.
    (repo / "init.sh").write_text("#!/usr/bin/env bash\npython -m pytest -q -k one\n")
    assert commit(repo) == ["changed the test setup: init.sh"]
    (repo / "init.sh").unlink()
    (repo / "pytest.ini").unlink()
    assert commit(repo) == ["deleted the test setup: init.sh", "deleted the test setup: pytest.ini"]


def test_changed_test_settings_in_shared_files_are_found(repo):
    (repo / "pyproject.toml").write_text(PYPROJECT.replace('testpaths = ["tests"]', 'testpaths = ["tests"]\naddopts = "-k one"'))
    (repo / "setup.cfg").write_text("[metadata]\nname = app\n")
    scripts = {**PACKAGE["scripts"], "unit": "jest --testPathPattern one"}        # npm test runs it
    (repo / "package.json").write_text(json.dumps({**PACKAGE, "scripts": scripts, "jest": {"testMatch": ["**/one.test.ts"]}}))
    assert commit(repo) == ["changed the test settings: package.json scripts.unit",
                            "changed the test settings: package.json jest",
                            "changed the test settings: pyproject.toml [tool.pytest]",
                            "changed the test settings: setup.cfg [tool:pytest]"]
    (repo / "package.json").write_text("{not json")
    assert commit(repo)[0] == "changed the test settings: package.json scripts.test"


def test_every_script_that_the_test_script_runs_is_compared(repo):
    package = {"scripts": {"test": "run-s lint test:*", "pretest": "tsc --noEmit", "lint": "eslint .", "test:unit": "jest",
                           "test:api": "npm run --silent api", "api": "jest --config api.config.js",
                           "ci": "npm test -- --coverage", "build": "tsc", "dev": "vite"}}
    (repo / "package.json").write_text(json.dumps(package))
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "more scripts")
    git(repo, "branch", "-f", "main")
    for name in ("pretest", "lint", "test:unit", "api"):                           # each one runs when the gate runs npm test
        scripts = {**package["scripts"], name: "true"}
        (repo / "package.json").write_text(json.dumps({"scripts": scripts}))
        assert commit(repo) == [f"changed the test settings: package.json scripts.{name}"], name
    for name in ("build", "dev", "ci"):                                            # npm test does not run these
        scripts = {**package["scripts"], name: "true"}
        (repo / "package.json").write_text(json.dumps({"scripts": scripts}))
        assert commit(repo) == [], name
    # a test command that names another script makes that script part of the test setup
    assert diff_problems(repo, "main", test_command="npm run ci") == ["changed the test settings: package.json scripts.ci"]


def test_a_file_that_becomes_a_link_is_a_change(repo):
    (repo / "easy.sh").write_text("exit 0\n")
    (repo / "easy.csv").write_text("a,c\n")
    for path in ("init.sh", "tests/data/expected.csv"):
        (repo / path).unlink()
    (repo / "init.sh").symlink_to("easy.sh")
    (repo / "tests" / "data" / "expected.csv").symlink_to("../../easy.csv")
    assert commit(repo) == ["changed the test setup: init.sh", "changed existing test data: tests/data/expected.csv"]


def test_a_change_that_is_hidden_from_the_commit_is_found(repo):
    for flag, path in (("--skip-worktree", "init.sh"), ("--assume-unchanged", "tests/test_app.py")):
        git(repo, "update-index", flag, path)
        (repo / path).write_text("exit 0\n")
    (repo / "app.py").write_text("x = 2\n")
    assert commit(repo) == ["hid a file from the commit: init.sh", "hid a file from the commit: tests/test_app.py"]
    assert git(repo, "diff", "--name-only", "main...HEAD") == "app.py"              # the commit looks clean


def test_a_file_that_git_left_alone_before_the_build_is_no_problem(repo):
    git(repo, "update-index", "--skip-worktree", "init.sh", "pytest.ini")
    (repo / "pytest.ini").unlink()                                                  # as a sparse checkout leaves it out
    before = flagged_files(repo)
    assert before == ["init.sh", "pytest.ini"]
    (repo / "app.py").write_text("x = 2\n")
    assert len(commit(repo)) == 2                                                   # nobody said they were marked before
    assert diff_problems(repo, "main", left_alone=before) == []
    (repo / "pytest.ini").write_text("[pytest]\naddopts = -k one\n")              # it comes back with other text
    assert diff_problems(repo, "main", left_alone=before) == ["hid a file from the commit: pytest.ini"]


def test_files_that_are_not_utf8_or_have_odd_names_do_not_stop_the_check(repo):
    (repo / "setup.cfg").write_bytes("[metadata]\nauthor = Jos\xe9\n\n[tool:pytest]\naddopts = -q\n".encode("latin-1"))
    (repo / "caf\u00e9").mkdir()
    (repo / "caf\u00e9" / "pytest.ini").write_text("[pytest]\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "odd files")
    git(repo, "branch", "-f", "main")
    (repo / "setup.cfg").write_bytes("[metadata]\nauthor = Jos\xe9\nurl = x\n\n[tool:pytest]\naddopts = -q\n".encode("latin-1"))
    assert commit(repo) == []                                                       # only the metadata changed
    (repo / "setup.cfg").write_bytes("[metadata]\nauthor = Jos\xe9\n\n[tool:pytest]\naddopts = -q -k one\n".encode("latin-1"))
    (repo / "caf\u00e9" / "pytest.ini").write_text("[pytest]\naddopts = -k one\n")
    assert commit(repo) == ["changed the test setup: caf\u00e9/pytest.ini", "changed the test settings: setup.cfg [tool:pytest]"]
    (repo / "package.json").write_text("\ufeff" + json.dumps(PACKAGE))               # a byte order mark, same settings
    (repo / "pyproject.toml").write_text("[" * 5000)                                # cannot be read
    found = commit(repo)
    assert "changed the test settings: pyproject.toml [tool.pytest]" in found
    assert not any("package.json" in p for p in found)


def test_new_test_setup_and_other_settings_are_not_problems(repo):
    (repo / "tox.ini").write_text("[tox]\nenvlist = py312\n")                       # was not on the base branch
    (repo / "web").mkdir()
    (repo / "web" / "package.json").write_text('{"scripts": {"test": "vitest run"}}')
    (repo / "pyproject.toml").write_text(PYPROJECT.replace("dependencies = []", 'dependencies = ["requests"]')
                                         .replace("100", "120") + '\n[tool.coverage.report]\nfail_under = 80\n')
    (repo / "setup.cfg").write_text("[metadata]\nname = app2\n\n[tool:pytest]\naddopts = -q\n")
    scripts = {**PACKAGE["scripts"], "build": "tsc -p .", "e2e": "playwright test"}
    (repo / "package.json").write_text(json.dumps({**PACKAGE, "scripts": scripts, "dependencies": {"left-pad": "1.3.0"}}))
    assert commit(repo) == []


def test_the_test_setup_list_comes_from_the_settings(repo):
    (repo / "init.sh").write_text("exit 0\n")
    (repo / "pytest.ini").write_text("[pytest]\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "change")
    assert diff_problems(repo, "main", gate_inputs=[], test_command="python -m pytest -q") == []
    assert diff_problems(repo, "main", gate_inputs=["*.ini"], test_command="python -m pytest -q") == [
        "changed the test setup: pytest.ini"]
    assert diff_problems(repo, "main", gate_inputs=[]) == ["changed the test setup: init.sh"]
    assert diff_problems(repo, "main", gate_inputs=[], test_command="bash ./init.sh") == ["changed the test setup: init.sh"]
