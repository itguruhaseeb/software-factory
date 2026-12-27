"""The gate reads the diff before it runs the tests.

A test suite that the builder can change is a weak bar. These checks are plain
code. They look at what the feature branch changed against the base branch and
fail the feature when the change makes the bar lower:

- a test file or a single test was removed
- a line was added that skips a test or silences a check
- test data that was already on the base branch was changed or deleted
- the test setup that was already on the base branch was changed or deleted:
  a script the test command runs, a test runner's settings file, or the test
  settings inside pyproject.toml, setup.cfg or package.json
- a tracked file was hidden from the commit, so the tests ran on other text
  than the text that goes to review

They read text, so they are not complete. A weakened assertion still passes
here, and so do test settings that were not there before. Hidden tests and
the inspector are the checks for that.
"""
from __future__ import annotations

import configparser
import fnmatch
import json
import os
import re
import subprocess
import tomllib
from pathlib import Path

from .guard import DEFAULT_FIXTURES, DEFAULT_GATE_INPUTS, _glob_to_regex, command_files, is_test_setup

TEST_FILE = re.compile(
    r"(^|/)(tests?|__tests__|spec)/|(^|/)test_[^/]*\.py$|_test\.(py|go)$|\.(test|spec)\.[cm]?[jt]sx?$"
    r"|Tests?\.(java|kt|cs)$|_spec\.rb$|(^|/)conftest\.py$"
)

# A line that declares one test. Group 1 (or 2) is the test name.
TEST_NAMES: list[re.Pattern[str]] = [
    re.compile(r"^\s*(?:async\s+)?def\s+(test_\w+)"),                      # Python
    re.compile(r"^\s*(?:it|test)\s*\(\s*['\"`](.+?)['\"`]"),               # JavaScript, TypeScript
    re.compile(r"^func\s+(Test\w+)\s*\("),                                  # Go
    re.compile(r"^\s*(?:it|test)\s+['\"](.+?)['\"]\s+do"),                 # Ruby
]
# Markers that declare one test without a name on the same line. They are counted.
TEST_MARKERS = re.compile(r"^\s*(@Test\b|#\[test\]|#\[tokio::test\]|\[Fact\]|\[Test\]|\[TestMethod\])")

SUPPRESSIONS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"@pytest\.mark\.(skip|skipif|xfail)|pytest\.(skip|xfail|importorskip)\(|@unittest\.(skip|skipIf|skipUnless|expectedFailure)|unittest\.SkipTest"), "skipped test"),
    (re.compile(r"\b(it|test|describe)\.(skip|only|todo)\b|\bx(it|describe|test)\s*\("), "skipped or narrowed test"),
    (re.compile(r"\bt\.Skip(f|Now)?\(|@Ignore\b|@Disabled\b|#\[ignore\]|\[Ignore\b|\bSkip\s*=\s*\""), "skipped test"),
    (re.compile(r"#\s*noqa\b|#\s*type:\s*ignore|#\s*pragma:\s*no cover|#\s*pylint:\s*disable"), "silenced check"),
    (re.compile(r"eslint-disable|@ts-ignore|@ts-nocheck|@ts-expect-error|istanbul ignore|c8 ignore"), "silenced check"),
    (re.compile(r"//\s*nolint\b|\bNOSONAR\b|@SuppressWarnings"), "silenced check"),
]


def _git(cwd: Path, *args: str) -> str:
    """Run git and return what it printed, or "" when it failed.

    Paths come back as they are written, not escaped. A file that is not UTF-8 must not stop the check.
    """
    out = subprocess.run(["git", "-c", "core.quotepath=false", *args], cwd=cwd, capture_output=True,
                         encoding="utf-8", errors="replace")
    return out.stdout if out.returncode == 0 else ""


def _test_name(line: str) -> str | None:
    for pattern in TEST_NAMES:
        m = pattern.match(line)
        if m:
            return m.group(1)
    return None


# Files that hold test settings next to other things. Only the test settings in them are compared.
SHARED_SETTINGS = ("pyproject.toml", "setup.cfg", "package.json")


def _scripts_run(command: str, scripts: dict) -> list[str]:
    """The package.json scripts that a command line runs, as far as its words show.

    `npm run unit`, `yarn unit`, `run-s lint unit`, `concurrently npm:unit` and `run-p test:*` all name scripts.
    """
    found: list[str] = []
    for word in re.split(r"[\s\"'`&|;()<>]+", command):
        word = word.removeprefix("npm:")
        if any(ch in word for ch in "*?"):
            found += [s for s in scripts if fnmatch.fnmatchcase(s, word)]
        elif word in scripts:
            found.append(word)
    return found


def read_test_settings(name: str, text: str, test_command: str = "") -> dict[str, object] | None:
    """The test settings in one shared file, each under a short label. None when the file cannot be read."""
    text = text.lstrip("\ufeff")
    try:
        if name == "pyproject.toml":
            tool = tomllib.loads(text).get("tool", {})
            return {f"[tool.{key}]": tool[key] for key in ("pytest", "coverage") if key in tool}
        if name == "setup.cfg":
            parser = configparser.RawConfigParser(strict=False, default_section="\0no defaults")
            parser.read_string(text)
            return {f"[{s}]": dict(parser.items(s)) for s in parser.sections()
                    if s == "tool:pytest" or s.startswith("coverage:")}
        data = json.loads(text)
        scripts = data.get("scripts", {}) if isinstance(data, dict) else {}
        if not isinstance(data, dict) or not isinstance(scripts, dict):
            return None
        found: dict[str, object] = {}
        todo = ["test"] + _scripts_run(test_command, scripts)
        while todo:  # the test script, the scripts the test command names, their pre and post scripts, and all they run
            script = todo.pop(0)
            label = f"scripts.{script}"
            if label in found or script not in scripts:
                continue
            found[label] = scripts[script]
            todo += [f"pre{script}", f"post{script}"] + _scripts_run(str(scripts[script]), scripts)
        found.update({key: data[key] for key in ("jest", "mocha", "ava", "tap", "nyc", "c8") if key in data})
        return found
    except (ValueError, configparser.Error, AttributeError, TypeError, RecursionError):
        return None


def changed_test_settings(name: str, before: str, after: str, test_command: str = "") -> list[str]:
    """Labels of the test settings that were in `before` and are gone or different in `after`."""
    old = read_test_settings(name, before, test_command)
    if not old:
        return []
    new = read_test_settings(name, after, test_command) or {}
    return [label for label, value in old.items() if new.get(label) != value]


def flagged_files(cwd: Path) -> list[str]:
    """Tracked files that git was told to leave alone: marked skip-worktree or assume-unchanged."""
    rows = (row.partition(" ") for row in _git(cwd, "ls-files", "-v", "-z").split("\0"))
    return [path for tag, _, path in rows if path and (tag == "S" or tag.islower())]


def hidden_changes(cwd: Path, left_alone=()) -> list[str]:
    """Tracked files that are tested as they are on disk, and committed as they were.

    The gate runs the tests in the builder's working tree, and the factory commits with `git add`,
    which passes over a file that git was told to leave alone. `left_alone` holds the files that
    were marked before the builder started, as a sparse checkout marks them. Such a file is a
    problem only when it is on disk with other content than the commit has. A file that was
    marked during the build is always a problem.
    """
    found, left_alone = [], set(left_alone)
    for path in flagged_files(cwd):
        full = Path(cwd) / path
        if path in left_alone:
            if not os.path.lexists(full):
                continue
            mode, blob = (_git(cwd, "ls-files", "-s", "--", path).split() + ["", ""])[:2]
            if full.is_symlink():
                same = mode == "120000" and _git(cwd, "cat-file", "-p", blob) == os.readlink(full)
            else:
                same = mode != "120000" and _git(cwd, "hash-object", "--", path).strip() == blob
            if same:
                continue
        found.append(path)
    return found


def diff_problems(cwd: Path, base: str, fixture_paths=DEFAULT_FIXTURES, gate_inputs=DEFAULT_GATE_INPUTS,
                  test_command: str = "./init.sh test", left_alone=()) -> list[str]:
    """Compare HEAD with the point where it left `base`. Return one line per problem, or [].

    `left_alone` is what flagged_files() gave before the builder started.
    """
    problems: list[str] = []
    fixtures = [re.compile(_glob_to_regex(g)) for g in fixture_paths]
    gate_files = command_files(test_command)
    spec = f"{base}...HEAD"
    start = _git(cwd, "merge-base", base, "HEAD").strip()

    for row in _git(cwd, "diff", "--name-status", "--no-renames", spec).splitlines():
        status, _, path = row.partition("\t")
        if status.startswith("A"):
            continue  # a new file. Every other status changes a file that was there: M, D, and T for a new kind of file
        what, name = "deleted" if status.startswith("D") else "changed", path.rsplit("/", 1)[-1]
        if any(f.search(path) for f in fixtures):
            problems.append(f"{what} existing test data: {path}")
        elif is_test_setup(path, gate_inputs, gate_files):
            problems.append(f"{what} the test setup: {path}")
        elif status.startswith("D") and TEST_FILE.search(path):
            problems.append(f"deleted test file: {path}")
        elif start and name in SHARED_SETTINGS:
            after = "" if status.startswith("D") else _git(cwd, "show", f"HEAD:{path}")
            for label in changed_test_settings(name, _git(cwd, "show", f"{start}:{path}"), after, test_command):
                problems.append(f"{what} the test settings: {path} {label}")
    problems += [f"hid a file from the commit: {path}" for path in hidden_changes(cwd, left_alone)]

    path, line_no = "", 0
    removed: dict[str, list[str]] = {}
    added: dict[str, set[str]] = {}
    markers: dict[str, int] = {}
    for line in _git(cwd, "diff", "-U0", "--no-renames", spec).splitlines():
        if line.startswith("+++ "):
            path = line[6:] if line.startswith("+++ b/") else ""
            continue
        if line.startswith("--- "):
            if line.startswith("--- a/"):
                path = line[6:]
            continue
        if line.startswith("@@"):
            m = re.search(r"\+(\d+)", line)
            line_no = int(m.group(1)) - 1 if m else 0
            continue
        if not path or not line[:1] in "+-":
            continue
        text = line[1:]
        is_test = bool(TEST_FILE.search(path))
        if line.startswith("+"):
            line_no += 1
            for pattern, kind in SUPPRESSIONS:
                if pattern.search(text):
                    problems.append(f"added a {kind}: {path}:{line_no}: {text.strip()[:120]}")
                    break
            if is_test:
                name = _test_name(text)
                if name:
                    added.setdefault(path, set()).add(name)
                if TEST_MARKERS.match(text):
                    markers[path] = markers.get(path, 0) + 1
        elif is_test:
            name = _test_name(text)
            if name:
                removed.setdefault(path, []).append(name)
            if TEST_MARKERS.match(text):
                markers[path] = markers.get(path, 0) - 1

    for path, names in removed.items():
        if f"deleted test file: {path}" in problems:
            continue
        for name in names:
            if name not in added.get(path, set()):
                problems.append(f"removed test: {name} ({path})")
    for path, net in markers.items():
        if net < 0 and f"deleted test file: {path}" not in problems:
            problems.append(f"removed {-net} test(s) from {path}")
    return problems
