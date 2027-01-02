"""factory doctor: check that this machine and this repository are ready for a run."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from . import features as F
from . import gitops as G
from .config import FILE as CONFIG_FILE
from .config import Config, ConfigError
from .orchestrator import commit_command, missing_test_setup
from .state import PLAN_BRANCH

OK, WARN, FAIL = "ok", "warn", "FAIL"


def _line(level: str, text: str, fix: str = "") -> tuple[str, str, str]:
    return level, text, fix


def checks(repo: Path, run_tests: bool = False) -> list[tuple[str, str, str]]:
    out = []
    v = sys.version_info
    out.append(_line(OK if v >= (3, 11) else FAIL, f"Python {v.major}.{v.minor}", "Python 3.11 or later is needed."))
    git = shutil.which("git")
    out.append(_line(OK if git else FAIL, "git is installed", "Install git."))
    if not git:
        return out

    if not G.is_repo(repo):
        out.append(_line(FAIL, f"{repo} is a git repository", "Run: git init -b main"))
        return out
    out.append(_line(OK, "the folder is a git repository"))

    try:
        cfg = Config.load(repo)
    except ConfigError as e:
        out.append(_line(FAIL, str(e), "Fix the key, or start again from: factory init --force"))
        return out
    if (repo / CONFIG_FILE).exists():
        out.append(_line(OK, f"{CONFIG_FILE} is valid"))
    else:
        out.append(_line(WARN, f"no {CONFIG_FILE}, so every setting uses its default", "Run: factory init"))
    for w in cfg.warnings:
        out.append(_line(WARN, w, "Check the spelling against the template."))

    branch = G.current_branch(repo)
    if branch == cfg.base_branch:
        out.append(_line(OK, f"on the base branch ({cfg.base_branch})"))
    else:
        out.append(_line(FAIL, f"on {branch or 'a detached HEAD'}, but base_branch is {cfg.base_branch}",
                         f"Run: git switch {cfg.base_branch}, or set base_branch in {CONFIG_FILE}."))
    if not G.has_commits(repo):
        out.append(_line(WARN, "no commits yet", "Commit your code first, so that builders can see it."))
    elif G.tracked_changes(repo):
        level = FAIL if cfg.merge == "local" else WARN
        out.append(_line(level, "the working tree has changes that are not committed",
                         "Commit or stash them. Builders start from the last commit."))
    else:
        out.append(_line(OK, "the working tree is clean"))

    out.extend(spend_lines(cfg))
    out.extend(state_lines(repo, cfg))

    if cfg.test_command.startswith("./init.sh"):
        init = repo / "init.sh"
        if not init.exists():
            out.append(_line(FAIL, "init.sh is missing, and the gate runs ./init.sh test", "Run: factory init"))
        elif not os.access(init, os.X_OK):
            out.append(_line(FAIL, "init.sh is not executable", "Run: chmod +x init.sh"))
        else:
            out.append(_line(OK, "init.sh is there and executable"))
    out.extend(commit_lines(repo, cfg))
    if run_tests:
        res = subprocess.run(cfg.test_command, shell=True, cwd=repo, capture_output=True, text=True)
        out.append(_line(OK if res.returncode == 0 else FAIL,
                         f"the test command `{cfg.test_command}` passes on {cfg.base_branch}"
                         if res.returncode == 0 else f"the test command `{cfg.test_command}` fails on {cfg.base_branch}",
                         "Make the base branch green first. The gate cannot tell a new failure from an old one."))

    try:
        feats = F.load(repo)
        if feats:
            done = sum(f.passes for f in feats)
            out.append(_line(OK, f"{F.FILE}: {len(feats)} features, {done} passing"))
        else:
            out.append(_line(WARN, f"no {F.FILE} yet", 'Start with: factory run --request "what to build"'))
    except F.FeatureListError as e:
        out.append(_line(FAIL, str(e), f"Fix {F.FILE} by hand, or restore it from git."))

    if cfg.agent == "claude":
        try:
            import claude_agent_sdk  # noqa: F401
            out.append(_line(OK, "the Claude Agent SDK is installed"))
        except ImportError:
            out.append(_line(FAIL, "the Claude Agent SDK is not installed", "Run: pip install claude-agent-sdk"))
        if shutil.which("claude"):
            out.append(_line(OK, "the Claude Code CLI is on the PATH"))
        else:
            out.append(_line(FAIL, "the Claude Code CLI is not on the PATH",
                             "Run: npm install -g @anthropic-ai/claude-code"))
        keys = ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX",
                "ANTHROPIC_AUTH_TOKEN")
        if any(os.environ.get(k) for k in keys):
            out.append(_line(OK, "model credentials are set in the environment"))
        else:
            out.append(_line(WARN, "no model credentials in the environment",
                             "Set ANTHROPIC_API_KEY, or the Bedrock or Vertex variables, unless the CLI is signed in."))
    elif cfg.agent == "scripted":
        script = Path(cfg.agent_script or "")
        script = script if script.is_absolute() else repo / script
        out.append(_line(OK if cfg.agent_script and script.exists() else FAIL,
                         f'agent = "scripted" with {cfg.agent_script or "no script"}',
                         "Set agent_script to a script file."))
    else:
        out.append(_line(OK, f'agent = "{cfg.agent}" (your own runner)'))

    walled = Path("/.dockerenv").exists() or os.environ.get("container") or os.environ.get("CODESPACES") \
        or os.environ.get("GITHUB_ACTIONS")
    out.append(_line(OK if walled else WARN,
                     "running inside a container or a CI runner" if walled else "not inside a container",
                     "The guard is not a security boundary. Run the factory in a container or a sandbox: "
                     "see sandbox/README.md."))
    return out


def commit_lines(repo: Path, cfg: Config) -> list[tuple[str, str, str]]:
    """Will a builder have what the gate needs? A builder works on a copy of the last commit on the base branch."""
    out = []
    missing = missing_test_setup(repo, cfg)
    for path in missing:
        if (repo / path).exists():
            out.append(_line(FAIL, f"{path} is not committed on {cfg.base_branch}, so no builder will have it "
                                   f"and the gate cannot run `{cfg.test_command}`",
                             f"Run: {commit_command([path])}. If a setup step creates the file, add it to .gitignore."))
        elif path != "init.sh" or not cfg.test_command.startswith("./init.sh"):   # that one is reported above
            out.append(_line(FAIL, f"{path} is missing, and the test command `{cfg.test_command}` needs it",
                             f"Add the file and commit it, or change test_command in {CONFIG_FILE}."))
    have = [p for p in cfg.gate_files if G.exists_at(repo, cfg.base_branch, p)]
    if have and not missing:
        out.append(_line(OK, f"the test setup is committed on {cfg.base_branch}: {', '.join(have)}"))
    loose = [name for name in (CONFIG_FILE, "CLAUDE.md")
             if (repo / name).exists() and not G.exists_at(repo, cfg.base_branch, name)]
    if loose and G.has_commits(repo):   # with no commit at all, "no commits yet" already says so
        one = len(loose) == 1
        why = "Builders, and a fresh clone as in CI, do not have " + ("it" if one else "them")
        if CONFIG_FILE in loose:
            why += f". A fresh clone runs with the default settings, not with your {CONFIG_FILE}"
        out.append(_line(WARN, f"{' and '.join(loose)} {'is' if one else 'are'} not committed on {cfg.base_branch}",
                         f"Run: {commit_command(loose)}. {why}."))
    return out


def state_lines(repo: Path, cfg: Config) -> list[tuple[str, str, str]]:
    """state = "branch": can a run read its run log? It asks the remote, as a run does, and fetches nothing."""
    if cfg.state != "branch":
        return []
    branch, remote = cfg.state_branch, cfg.remote
    out = [_line(OK, f'state = "branch": the run log is kept on the branch {branch}, and the plan waits on '
                     f"{PLAN_BRANCH} for a pull request. Nothing is committed to {cfg.base_branch}")]
    if not G.has_remote(repo, remote):
        out.append(_line(WARN, f"no remote named {remote}, so the branch {branch} stays on this machine",
                         f"Add the remote, or set remote in {CONFIG_FILE}. A run in CI reads the run log from there."))
        return out
    heads, why = G.remote_heads(repo, remote, [f"refs/heads/{branch}", f"refs/heads/{PLAN_BRANCH}"])
    if heads is None:
        out.append(_line(FAIL, f"the remote {remote} did not answer ({why or 'no reason given'}), so a run cannot "
                               "read its tries and would stop before any agent starts",
                         "Check the network and the credentials, then run the doctor again."))
    elif branch in heads:
        out.append(_line(OK, f"{remote} has the branch {branch}"))
    else:
        out.append(_line(OK, f"{remote} has no branch {branch} yet: the first run makes it, and your CI job pushes it"))
    if heads and PLAN_BRANCH in heads and not G.exists_at(repo, cfg.base_branch, F.FILE):
        out.append(_line(WARN, f"a plan waits for review on {PLAN_BRANCH}",
                         f"Merge its pull request into {cfg.base_branch}. No feature is built before that."))
    return out


def spend_lines(cfg: Config) -> list[tuple[str, str, str]]:
    """What a run can spend at most, worked out from the settings before any money is spent."""
    one = cfg.feature_budget_usd
    loops = (f"the same tool call {cfg.loop_limit} times in a row is refused, and a second loop stops that agent"
             if cfg.loop_limit else "the loop check is off (loop_limit = 0)")
    out = [_line(OK, f"spend limits: one run {cfg.run_budget_usd:.2f} USD, one feature {one:.2f} "
                     f"(builder {cfg.builder_budget_usd:.2f}, inspector {cfg.inspector_budget_usd:.2f}); {loops}")]
    if not cfg.loop_limit:
        out.append(_line(WARN, "nothing stops an agent that repeats one call until it reaches its turn or spend limit",
                         "Set loop_limit to 3, unless you have a reason to keep it off."))
    at_once = min(cfg.parallel_builders, cfg.max_features_per_run)
    fits = int(cfg.run_budget_usd // one)
    if at_once * one > cfg.run_budget_usd:
        out.append(_line(WARN, f"{at_once} features at the same time can need {at_once * one:.2f} USD, but run_budget_usd "
                               f"is {cfg.run_budget_usd:.2f}: at most {fits} will run at the same time",
                         f"Raise run_budget_usd to {at_once * one:.2f} or more, or lower parallel_builders."))
    elif cfg.max_features_per_run * one > cfg.run_budget_usd:
        out.append(_line(OK, f"a run starts at most {fits} features if each one spends its whole limit; "
                             "the rest wait for the next run and use no try"))
    return out


def doctor(repo: Path, run_tests: bool = False) -> int:
    repo = repo.resolve()
    rows = checks(repo, run_tests)
    marks = {OK: "  ok  ", WARN: " warn ", FAIL: " FAIL "}
    for level, text, fix in rows:
        print(f"[{marks[level]}] {text}")
        if level != OK and fix:
            print(f"         {fix}")
    fails = sum(level == FAIL for level, _, _ in rows)
    warns = sum(level == WARN for level, _, _ in rows)
    print()
    if fails:
        print(f"{fails} problem(s) to fix before a run" + (f", {warns} warning(s)." if warns else "."))
        return 1
    print("Ready." + (f" {warns} warning(s)." if warns else ""))
    return 0
