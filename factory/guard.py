"""Hard rules that no agent can talk its way past.

These are plain functions, so the same rules run in three places:
the Agent SDK hooks (factory/hooks.py), the Claude Code command hooks
(.claude/hooks/*.py), and the unit tests.

The guard reads each shell command as a list of words, not as one string.
So `git -C . push origin main`, `rm -r -f /` and `git push origin +HEAD:x`
are caught the same way as their plain spellings.

The guard stops accidents and explains each refusal. It is not a security
boundary. Run the factory inside a sandbox (see sandbox/README.md).
"""
from __future__ import annotations

import fnmatch
import os
import re
import shlex
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

PREFIX = "Blocked by the factory guard: "

# Shell commands no agent may run, matched on the raw text. Each entry is (pattern, reason).
# Commands that need a closer look (git, rm, curl and file writes) are read word by word below.
BLOCKED_COMMANDS: list[tuple[str, str]] = [
    (r"\b(curl|wget)\b[^\n]*\|\s*(sudo\s+)?(ba|z|da)?sh\b", "pipe a download into a shell"),
    (r"\|\s*(sudo\s+)?(ba|z|da|k)?sh\s*(-s\b[^\n;|&]*)?\s*($|[;&|)\n])", "pipe text into a shell"),
    (r"\b((ba|z|da|k)?sh|source|\.)\s+<\(\s*(curl|wget)\b", "pipe a download into a shell"),
    (r"\bchmod\s+(-[a-zA-Z]*R[a-zA-Z]*\s+777|777\s+-[a-zA-Z]*R)\b", "open permissions on a whole tree"),
    (r"\b(mkfs|dd\s+if=|shutdown|reboot)\b", "machine-level command"),
    (r"\b(npm|pnpm|yarn|cargo|poetry|uv)\s+publish\b", "publish a package"),
    (r"\b(twine\s+upload|gem\s+push|docker\s+push)\b", "publish a package"),
    (r"\bkubectl\b[^\n]*\b(delete|apply|patch|scale|replace|drain)\b", "change a live cluster"),
    (r"\bhelm\s+(install|upgrade|uninstall|delete|rollback)\b", "change a live cluster"),
    (r"\b(terraform|tofu)\s+(apply|destroy)\b", "change live infrastructure"),
    (r"\bpulumi\s+(up|destroy)\b", "change live infrastructure"),
]

# Files that hold secrets. No agent may read them, write them or name them in a shell command.
SECRET_PATHS: list[str] = [
    r"(^|/)\.env(\.(?!(example|sample|template|dist)$)[^/]*)?$",
    r"\.(pem|key|p12|pfx)$",
    r"(^|/)id_(rsa|dsa|ecdsa|ed25519)$",
    r"(^|/)\.ssh/",
    r"(^|/)\.aws/credentials$",
    r"(^|/)\.(netrc|git-credentials|pypirc|npmrc)$",
]

# Paths no agent may write. Reading them is fine. Matched against the end of the path.
PROTECTED_PATHS: list[str] = [
    r"(^|/)\.env(\..*)?$",
    r"(^|/)\.git(/|$)",
    r"(^|/)\.github/workflows/",
    r"(^|/)\.claude/(settings(\.local)?\.json|hooks/)",
    r"(^|/)factory\.toml$",
    r"(^|/)\.factory(/|$)",
    r"(^|/)(pip\.conf|\.yarnrc(\.yml)?)$",
    r"\.(pem|key|p12|pfx)$",
    r"(^|/)id_(rsa|ed25519)",
] + SECRET_PATHS[3:]

# Files the factory owns. A builder or inspector may read them, never write them.
FACTORY_OWNED: list[str] = [
    r"(^|/)feature_list\.json$",
    r"(^|/)factory_state\.json$",
]

# Package registries a builder may install from. factory.toml can replace this
# list with allowed_registries = [...]. A host matches itself and its subdomains.
DEFAULT_REGISTRIES: tuple[str, ...] = (
    "pypi.org",
    "files.pythonhosted.org",
    "registry.npmjs.org",
    "registry.yarnpkg.com",
)

# Hosts a command may send data to (POST, upload, scp and so on). factory.toml can
# add more with allowed_hosts = [...]. Reads (plain GET) are not limited here.
DEFAULT_HOSTS: tuple[str, ...] = ("localhost", "127.0.0.1", "::1", "0.0.0.0")

# Existing test data. A builder may add new files here, but may not change a file
# that is already on the base branch: a failing test must not be fixed by editing its data.
DEFAULT_FIXTURES: tuple[str, ...] = (
    "tests/data/**", "tests/fixtures/**", "test/data/**", "test/fixtures/**",
    "testdata/**", "**/__snapshots__/**", "**/*.snap", "**/*.golden",
)

# The test setup: files that decide which tests run and what counts as a pass. A builder may add
# one that is not there yet, but may not change one that is already on the base branch: the one
# who is tested must not set the test. factory.toml can replace this list with gate_inputs = [...].
# The script that the test command names (init.sh by default) is always part of the test setup.
DEFAULT_GATE_INPUTS: tuple[str, ...] = (
    "pytest.ini", "tox.ini", ".coveragerc", "jest.config.*", "vitest.config.*", ".mocharc*",
    "karma.conf.*", "phpunit.xml", "phpunit.xml.dist", ".rspec",
)

# Ways a command can point an installer at another registry. Group 1 is the URL.
REGISTRY_SOURCES: list[re.Pattern[str]] = [
    re.compile(r"--(?:extra-)?index-url(?:\s+|=)(\S+)", re.IGNORECASE),
    re.compile(r"--registry(?:\s+|=)(\S+)", re.IGNORECASE),
    re.compile(r"\bpip3?\b[^\n;&|]*?\s-i\s+(\S+)", re.IGNORECASE),
    re.compile(r"\b(?:PIP_INDEX_URL|PIP_EXTRA_INDEX_URL|NPM_CONFIG_REGISTRY|YARN_REGISTRY)=(\S+)", re.IGNORECASE),
    re.compile(r"\bconfig\s+set\s+registry\s+(\S+)", re.IGNORECASE),
]

SECRET_HINTS = re.compile(r"(PROD|PRODUCTION)_[A-Z_]*(KEY|TOKEN|SECRET)|AKIA[0-9A-Z]{16}|sk-ant-[A-Za-z0-9-]{10,}")
SECRET_VARS = re.compile(r"\$\{?[A-Z0-9_]*(API_?KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIALS?|PRIVATE_KEY)[A-Z0-9_]*")

MAIN_BRANCHES = {"main", "master"}
SAFE_ENV_NAMES = {"HOME", "PATH", "PWD", "USER", "SHELL", "LANG", "TERM", "TMPDIR", "CI"}
WRAPPERS = {"sudo", "nohup", "time", "command", "exec", "nice", "ionice", "stdbuf", "timeout", "xargs", "env", "builtin"}
KEYWORDS = {"if", "then", "else", "elif", "fi", "do", "done", "while", "until", "!", "{", "}"}
FIND_EXEC = {"-exec", "-execdir", "-ok", "-okdir"}
SHELLS = {"sh", "bash", "zsh", "dash", "ksh"}
SCRIPT_FLAGS = {"python": "-c", "python3": "-c", "node": "-e", "perl": "-e", "ruby": "-e", "php": "-r", "deno": "eval"}
SEPARATORS = {";", "&&", "||", "|", "&", "|&", "(", ")", ";;"}
REDIRECTS = {">", ">>", ">|", "&>", "&>>"}
# Commands whose arguments name files they change.
FILE_CHANGERS = {"tee", "cp", "mv", "install", "ln", "rsync", "truncate", "touch", "chmod", "chown", "chgrp",
                 "rm", "unlink", "shred", "patch", "rmdir"}
GIT_FILE_CHANGERS = {"rm", "mv", "apply", "restore", "clean", "checkout"}
INSPECTOR_REPO_CHANGERS = {"rm", "unlink", "shred", "rmdir", "truncate", "patch"}
INSPECTOR_COPIERS = {"cp", "mv", "install", "ln", "rsync", "touch", "chmod", "chown", "mkdir"}
INSPECTOR_GIT = {"commit", "add", "push", "reset", "stash", "restore", "clean", "merge", "rebase", "apply",
                 "rm", "mv", "tag", "cherry-pick", "revert", "am", "checkout", "switch"}
READ_ONLY_MSG = "Blocked: the inspector only reads. Report the problem, do not fix it."


@dataclass
class Verdict:
    allowed: bool
    reason: str = ""


@dataclass
class Policy:
    """What one agent run may do. The orchestrator builds one for each role."""
    allowed_registries: tuple[str, ...] | list[str] = DEFAULT_REGISTRIES
    allowed_hosts: tuple[str, ...] | list[str] = DEFAULT_HOSTS
    protected_paths: tuple[str, ...] | list[str] = ()     # extra globs that no agent may write
    fixture_paths: tuple[str, ...] | list[str] = DEFAULT_FIXTURES
    gate_inputs: tuple[str, ...] | list[str] = DEFAULT_GATE_INPUTS   # globs: the test setup
    gate_files: tuple[str, ...] | list[str] = ("init.sh",)           # the files the test command names, by exact path
    role: str = ""                                         # "planner", "builder", "inspector" or "" (unknown)
    cwd: str | None = None                                 # the agent's working tree, to look files up
    base_ref: str | None = None                            # the branch the work started from
    remotes: tuple[str, ...] | list[str] = ("origin",)     # git remotes a push may name
    state_ref: str | None = None                           # the branch with the run log (state = "branch"): read-only
    extra_main_branches: set[str] = field(default_factory=set)

    def hosts(self) -> list[str]:
        return list(DEFAULT_HOSTS) + [h for h in self.allowed_hosts if h not in DEFAULT_HOSTS]

    def main_branches(self) -> set[str]:
        names = set(MAIN_BRANCHES) | set(self.extra_main_branches)
        if self.base_ref:
            names.add(self.base_ref)
        return names


def _block(reason: str) -> Verdict:
    return Verdict(False, PREFIX + reason + ("" if reason.endswith(".") else "."))


# ------------------------------------------------------------------ hosts and registries

def _host(url: str) -> str:
    url = url.strip("'\"")
    if "://" not in url:
        url = "//" + url
    try:
        return (urlparse(url).hostname or "").lower()
    except ValueError:
        return ""


def _host_allowed(host: str, allowed: tuple[str, ...] | list[str]) -> bool:
    for entry in allowed:
        entry = entry.lower().strip().rstrip(".")
        if host == entry or host.endswith("." + entry):
            return True
    return False


def check_registries(command: str, allowed_registries: tuple[str, ...] | list[str] | None = None) -> Verdict:
    """Block installs that point at a registry host not on the allow list."""
    allowed = DEFAULT_REGISTRIES if allowed_registries is None else allowed_registries
    for pattern in REGISTRY_SOURCES:
        for match in pattern.finditer(command):
            host = _host(match.group(1))
            if not host or not _host_allowed(host, allowed):
                shown = host or match.group(1)
                return Verdict(
                    False,
                    f"{PREFIX}package registry {shown} is not on the allow list "
                    "(allowed_registries in factory.toml).",
                )
    return Verdict(True)


# ------------------------------------------------------------------ paths

def _glob_to_regex(glob: str) -> str:
    out, i = "", 0
    while i < len(glob):
        if glob.startswith("**/", i):
            out, i = out + r"(?:.*/)?", i + 3
        elif glob.startswith("**", i):
            out, i = out + r".*", i + 2
        elif glob[i] == "*":
            out, i = out + r"[^/]*", i + 1
        elif glob[i] == "?":
            out, i = out + r"[^/]", i + 1
        else:
            out, i = out + re.escape(glob[i]), i + 1
    return r"(^|/)" + out + r"$"


def _matches(path: str, patterns) -> bool:
    return any(re.search(p, path) for p in patterns)


def _norm(path: str) -> str:
    p = path.strip().strip("'\"").replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    return p


# Programs that run the file named by their first plain argument, unless one of these options is there.
RUNS_A_FILE: dict[str, set[str]] = {
    "python": {"-m", "-c"}, "node": {"-e", "-p", "--eval", "--print", "--test"}, "ruby": {"-e"},
    "perl": {"-e"}, "php": {"-r"}, "source": set(), ".": set(),
}
SETTINGS_OPTIONS = {"--config", "--configuration", "--rcfile"}   # jest, vitest, mocha, phpunit, pylint and others
SHORT_C_NAMES_SETTINGS = {"pytest", "py.test", "tox", "phpunit"}  # for these, -c names the settings file
LOOKS_LIKE_A_TEST = re.compile(r"(^|/)(test_[^/]*|[^/]*_test)\.[a-z]+$|\.(test|spec)\.[^/]+$|_spec\.rb$")


def _repo_path(word: str, folder: str = "") -> str | None:
    """A word of a command as a path from the repository root. None when it points somewhere else."""
    w = re.sub(r"^\$(PWD|\{PWD\})/", "", word.strip("'\""))
    if not w or w.startswith(("/", "~", "-")) or w.endswith("/") or "$" in w or "`" in w:
        return None
    p = os.path.normpath(os.path.join(folder, w)).replace("\\", "/")
    return None if p == "." or p.startswith("..") else p


def command_files(command: str, depth: int = 0) -> tuple[str, ...]:
    """The files that a test command runs or takes its settings from, as paths from the repository root.

    `./init.sh test` runs init.sh. `bash ci/test.sh`, `python run_tests.py` and `cd web && ./check.sh`
    run a script. `pytest -c ci/pytest.ini` and `jest --config jest.ci.js` name a settings file.
    An argument is not a script: `pip install -r requirements.txt && pytest tests/test_app.py`
    names no file, and neither do `python -m pytest`, `npm test` or `make test`.
    """
    out: list[str] = []
    folders = [""]              # the folder the command is in, one entry for each open bracket
    seg: list[str] = []

    def end_of_command() -> bool:
        """Read one simple command. False when it moves to a folder the guard cannot follow."""
        cmd = _without_redirects(_strip_wrappers(seg))
        seg.clear()
        if not cmd:
            return True
        head, rest = cmd[0], cmd[1:]
        name, found = _name(head), []
        if name == "cd":
            target = next((w for w in rest if not w.startswith("-")), None)
            folders[-1] = _repo_path(target, folders[-1]) if target else folders[-1]
            return folders[-1] is not None
        if name in SHELLS:
            if "-c" in rest:
                if depth < 3 and rest.index("-c") + 1 < len(rest):
                    found += command_files(rest[rest.index("-c") + 1], depth + 1)
            else:
                found.append(_repo_path(next((w for w in rest if not w.startswith("-")), ""), folders[-1]))
        elif name in RUNS_A_FILE:
            if not RUNS_A_FILE[name] & set(rest):
                script = next((w for w in rest if not w.startswith("-") and ("." in w or "/" in w)), "")
                found.append(_repo_path(script, folders[-1]))
        elif "/" in head:
            found.append(_repo_path(head, folders[-1]))
        short_c = any(_name(w) in SHORT_C_NAMES_SETTINGS for w in cmd)
        for i, w in enumerate(rest):
            option, _, value = w.partition("=")
            if option in SETTINGS_OPTIONS and value:
                found.append(_repo_path(value, folders[-1]))
            elif (w in SETTINGS_OPTIONS or (w == "-c" and short_c)) and i + 1 < len(rest):
                found.append(_repo_path(rest[i + 1], folders[-1]))
        out.extend(p for p in found if p and p not in out and not LOOKS_LIKE_A_TEST.search(p))
        return True

    for w in _words(command.replace("`", " ; ").replace("\n", " ; ")):
        if w not in SEPARATORS:
            seg.append(w)
            continue
        if not end_of_command():
            return tuple(out)
        if w == "(":
            folders.append(folders[-1])
        elif w == ")" and len(folders) > 1:
            folders.pop()
    end_of_command()
    return tuple(out)


def is_test_setup(path: str, gate_inputs=DEFAULT_GATE_INPUTS, gate_files=("init.sh",)) -> bool:
    """Is this file part of the test setup? `path` is a path from the repository root."""
    return path in gate_files or _matches(path, [_glob_to_regex(g) for g in gate_inputs])


SECRET_NAMES = (".env", ".env.local", ".env.production", ".netrc", ".npmrc", ".pypirc", ".git-credentials",
                "id_rsa", "id_ed25519", "server.key", "cert.pem", "key.p12")


def is_secret_path(path: str) -> bool:
    """True for a secrets file, and for a glob such as .env* that the shell would expand to one."""
    p = _norm(path)
    if _matches(p, SECRET_PATHS):
        return True
    name = p.rsplit("/", 1)[-1]
    if any(ch in name for ch in "*?[") and len(re.sub(r"[*?\[\]]", "", name)) >= 3:
        for secret in SECRET_NAMES:
            if fnmatch.fnmatchcase(secret, name) and (not secret.startswith(".") or name.startswith(".")):
                return True
    return False


def _relative(path: str, cwd: str | None) -> str | None:
    """The path inside the working tree, or None when it points outside."""
    p = _norm(path)
    if not p.startswith("/"):
        return None if p.startswith("../") or p == ".." else p
    if not cwd:
        return p.lstrip("/")
    try:
        return Path(p).resolve().relative_to(Path(cwd).resolve()).as_posix()
    except (ValueError, OSError):
        return None


def _exists_at_base(path: str, policy: Policy) -> bool:
    """Was this file already on the base branch? With no working tree to ask, say yes."""
    if not policy.cwd:
        return True
    rel = _relative(path, policy.cwd)
    if rel is None:
        return False
    try:
        out = subprocess.run(["git", "cat-file", "-e", f"{policy.base_ref or 'HEAD'}:{rel}"],
                             cwd=policy.cwd, capture_output=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return True
    return out.returncode == 0


def _place(path: str, policy: Policy) -> str:
    """The path as the rules read it.

    A file inside the agent's working tree is read by its place in that tree, so a
    full path into a worktree under .factory/ is not taken for the factory's own
    files. A file outside the tree is read by its full path, so ../../audit.jsonl
    from a worktree is seen as the audit log it is. With no working tree, the path
    is read as written.
    """
    p = _norm(path)
    if not policy.cwd or not p:
        return p
    full = Path(os.path.normpath(p if p.startswith("/") else os.path.join(policy.cwd, p)))
    try:
        return full.resolve().relative_to(Path(policy.cwd).resolve()).as_posix()
    except (ValueError, OSError):
        return full.resolve().as_posix() if full.is_absolute() else full.as_posix()


def check_path(path: str, policy: Policy | None = None) -> Verdict:
    """Return a Verdict for one file the agent wants to write or edit."""
    policy = policy or Policy()
    p = _place(path, policy)
    if _matches(p, PROTECTED_PATHS) or _matches(p, [_glob_to_regex(g) for g in policy.protected_paths]):
        return _block(f"{path} is a protected file")
    if policy.role in ("builder", "inspector") and _matches(p, FACTORY_OWNED):
        return _block(f"{path} belongs to the factory. Only the gate changes it")
    if policy.role != "planner" and _matches(p, [_glob_to_regex(g) for g in policy.fixture_paths]) \
            and _exists_at_base(p, policy):
        return _block(f"{path} is existing test data, and it is read-only here. "
                      "Add a new file, or ask a person to change the expected data")
    # The planner writes the test script with the plan. The inspector is read-only by its own rules.
    if policy.role not in ("planner", "inspector") and is_test_setup(p, policy.gate_inputs, policy.gate_files) \
            and _exists_at_base(p, policy):
        return _block(f"{path} is part of the test setup that the gate runs, and it is read-only here. "
                      "If it is wrong, say so and stop: a person changes it on the base branch")
    return Verdict(True)


def check_read(path: str) -> Verdict:
    """Return a Verdict for one file the agent wants to read."""
    if is_secret_path(path):
        return _block(f"{path} is a secrets file")
    return Verdict(True)


# ------------------------------------------------------------------ shell commands, word by word

# Shell operators, longest first. shlex hands back a run of punctuation as one
# word (");", ")&&", ";(" ...), so each run is cut into these before the split.
OPERATORS = ("&>>", "<<<", ";;", "&&", "||", "|&", ">>", ">|", "&>", ">&", "<&", "<<", "<>",
             ";", "&", "|", "(", ")", "<", ">")
PUNCT_RUN = re.compile(r"^[;&|()<>]+$")


def _cut_operators(word: str) -> list[str]:
    """Cut a run of shell punctuation into the operators it holds, longest match first."""
    if word in OPERATORS or not PUNCT_RUN.match(word):
        return [word]
    out, i = [], 0
    while i < len(word):
        op = next(o for o in OPERATORS if word.startswith(o, i))
        out.append(op)
        i += len(op)
    return out


def _words(command: str) -> list[str]:
    lex = shlex.shlex(command, posix=True, punctuation_chars=True)
    lex.whitespace_split = True
    lex.commenters = ""
    try:
        words = list(lex)
    except ValueError:  # an open quote or a here-document: fall back to a plain split
        words = re.findall(r"[^\s;|&()<>]+|[;|&()<>]+", command)
    return [part for w in words for part in _cut_operators(w)]


def _segments(command: str) -> list[list[str]]:
    """Split a command line into simple commands. Keeps redirect words inside each one."""
    segments: list[list[str]] = []
    for line in command.replace("`", " ; ").splitlines() or [""]:
        current: list[str] = []
        for w in _words(line):
            if w in SEPARATORS:
                if current:
                    segments.append(current)
                current = []
            else:
                current.append(w)
        if current:
            segments.append(current)
    return segments


def _inner_commands(command: str) -> list[str]:
    """Commands inside $( ... ) that sit inside quotes, where the word split cannot see them."""
    return re.findall(r"\$\(([^()]*)\)", command)


def _name(word: str) -> str:
    name = word.rsplit("/", 1)[-1]
    return re.sub(r"(?<=[a-z])[\d.]+$", "", name) if re.match(r"^(python|node|ruby|perl|php)[\d.]+$", name) else name


def _options_and_args(words: list[str]) -> tuple[list[str], list[str]]:
    opts, args, only_args = [], [], False
    for w in words:
        if only_args:
            args.append(w)
        elif w == "--":
            only_args = True
        elif w.startswith("-") and len(w) > 1:
            opts.append(w)
        else:
            args.append(w)
    return opts, args


def _short_flags(opts: list[str]) -> str:
    return "".join(o[1:] for o in opts if not o.startswith("--"))


def _redirect_targets(seg: list[str]) -> list[str]:
    targets = []
    for i, w in enumerate(seg[:-1]):
        if w in REDIRECTS:
            targets.append(seg[i + 1])
    return targets


def _dangerous_delete_target(t: str) -> bool:
    t = t.strip("'\"")
    if t in {"/", "~", ".", "./", "..", "*", "./*", ".*", "/*", "~/", "~/*"} or t.startswith(".."):
        return True
    if t.startswith("~") or t.startswith("$HOME") or t.startswith("${HOME}"):
        return True
    if t.startswith("$"):
        return not re.match(r"^\$\{?(TMPDIR|PWD)\}?/+[^/*]", t)
    if t.startswith("/"):
        return not re.match(r"^/(tmp|var/tmp)/+[^/*]", t)
    return False


def _check_rm(words: list[str]) -> Verdict:
    opts, args = _options_and_args(words)
    flags = _short_flags(opts)
    recursive = "r" in flags or "R" in flags or "--recursive" in opts
    if "--no-preserve-root" in opts:
        return _block("recursive delete of a root, home or whole tree")
    if recursive and any(_dangerous_delete_target(a) for a in args):
        return _block("recursive delete of a root, home or whole tree")
    return Verdict(True)


GIT_GLOBAL_WITH_VALUE = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--super-prefix",
                         "--config-env"}
PUSH_WITH_VALUE = {"-o", "--push-option", "--receive-pack", "--exec", "--repo", "--recurse-submodules"}


# git commands that can move, delete, rewrite or check out a branch that they name
GIT_BRANCH_WRITERS = {"push", "send-pack", "http-push", "fetch", "pull", "branch", "update-ref", "symbolic-ref",
                      "checkout", "switch", "worktree", "rebase", "subtree", "replace", "filter-branch", "filter-repo"}
GIT_TRANSFERS = {"fetch", "pull"}   # these write only what stands after the colon of a refspec


def _names_branch(word: str, branch: str, remotes: tuple[str, ...] | list[str] = ()) -> bool:
    """Does this word of a git command point at `branch`?

    The branch may be written as x, origin/x, refs/heads/x, HEAD:x, +x, x~1, main..x or --opt=x, and a
    refspec may reach it with a star, as in refs/heads/fac*. A longer name that only holds the
    same letters, such as x-notes, fix/x or docs/x.md, is another branch or a file.
    """
    spaces = ["refs/heads/", "heads/"]
    for remote in remotes:
        spaces += [f"refs/remotes/{remote}/", f"remotes/{remote}/", f"{remote}/"]
    spellings = [branch] + [space + branch for space in spaces]
    for part in re.split(r"\.{2,3}|[:+^=]", word):           # the sides of a refspec, of a range or of an option
        name = re.split(r"[~@]", part, maxsplit=1)[0]        # x~1 and x@{1} are still x
        if "*" in name:
            star = re.compile(".*".join(re.escape(piece) for piece in name.split("*")))
            if any(star.fullmatch(spelling) for spelling in spellings):
                return True
        elif name in spellings:
            return True
    return False


def _check_state_branch(sub: str, rest: list[str], policy: Policy) -> Verdict:
    """state = "branch": no agent may move, delete, rewrite or check out the branch that holds the run log.

    An agent that could do that could give itself new tries, or hand the next builder a run log of its own.
    Reading the branch is fine, and so is any git command that cannot touch a branch by naming it.
    """
    ref = policy.state_ref
    if sub == "fast-import" or (sub == "update-ref" and "--stdin" in rest):
        return _block(f"git {sub} that takes its orders from a pipe, which the guard cannot read. "
                      f"The branch {ref} holds the factory's run log and must stay as it is")
    if sub not in GIT_BRANCH_WRITERS:
        return Verdict(True)
    words = rest[:rest.index("--")] if "--" in rest else rest   # after a bare -- come file paths
    for word in words:
        if "$" in word or "`" in word:
            return _block(f"git {sub} with a variable in it, which the guard cannot read. Write the branch out: "
                          f"the branch {ref} holds the factory's run log and must stay as it is")
        if sub in GIT_TRANSFERS:
            if ":" not in word:
                continue
            word = word.partition(":")[2]
        if _names_branch(word, ref, policy.remotes):
            return _block(f"the branch {ref} holds the factory's run log. "
                          "Read it with git show or git log, and leave it as it is")
    return Verdict(True)


def _git_subcommand(words: list[str]) -> tuple[str, list[str]]:
    """Skip git's own options (-C path, -c key=value, --git-dir=...) and return (subcommand, rest)."""
    i = 0
    while i < len(words):
        w = words[i]
        if w in GIT_GLOBAL_WITH_VALUE:
            i += 2
        elif w.startswith("-"):
            i += 1
        else:
            return w, words[i + 1:]
    return "", []


def _check_git(words: list[str], policy: Policy, read_only: bool) -> Verdict:
    sub, rest = _git_subcommand(words)
    if not sub:
        return Verdict(True)
    if read_only and sub in INSPECTOR_GIT:
        return Verdict(False, READ_ONLY_MSG)
    if policy.state_ref:
        verdict = _check_state_branch(sub, rest, policy)
        if not verdict.allowed:
            return verdict
    mains = policy.main_branches()
    if sub == "push":
        opts, args, i = [], [], 0
        while i < len(rest):
            w = rest[i]
            if w in PUSH_WITH_VALUE:
                i += 2
                continue
            (opts if w.startswith("-") and len(w) > 1 else args).append(w)
            i += 1
        long_opts = {o.split("=", 1)[0] for o in opts if o.startswith("--")}
        if long_opts & {"--force", "--force-with-lease", "--force-if-includes"} or "f" in _short_flags(opts):
            return _block("force push")
        if long_opts & {"--all", "--mirror"}:
            return _block("push to the main branch")
        if long_opts & {"--delete"} or "d" in _short_flags(opts):
            return _block("delete of a remote branch")
        remote, refspecs = (args[0], args[1:]) if args else ("", [])
        if any("$" in a for a in args):
            return _block("push with a variable in it, which the guard cannot read. Write the remote and branch out")
        if remote and (("://" in remote) or ("@" in remote) or remote not in policy.remotes):
            return _block(f"push to {remote}, which is not the project remote")
        for spec in refspecs:
            if spec.startswith("+"):
                return _block("force push")
            src, _, dst = spec.partition(":")
            dst = dst if ":" in spec else src
            if ":" in spec and not src:
                return _block("delete of a remote branch")
            if dst.removeprefix("refs/").removeprefix("heads/") in mains:
                return _block("push to the main branch")
        return Verdict(True)
    if sub == "reset" and "--hard" in rest and any(a.startswith("origin") for a in rest):
        return _block("reset over the remote")
    if sub in ("checkout", "switch"):
        _, args = _options_and_args(rest)
        if args and args[0] in mains and not any(o in rest for o in ("-b", "-B", "-c", "-C")):
            return _block("leaving the task branch")
    if sub == "update-index" and any(o in ("--skip-worktree", "--assume-unchanged") for o in rest):
        return _block("telling git to leave a file's changes out of the commit")
    if sub == "remote" and rest and rest[0] in ("add", "set-url", "rename", "remove", "rm"):
        return _block("change to the git remotes")
    if sub == "config" and any(re.match(r"(remote\.|url\.|credential\.|core\.(hookspath|sshcommand))", a, re.I)
                               for a in rest):
        return _block("change to the git remotes or credentials")
    return Verdict(True)


CURL_WITH_VALUE = {"-X", "--request", "-d", "--data", "--data-raw", "--data-binary", "--data-urlencode", "--json",
                   "-H", "--header", "-o", "--output", "-u", "--user", "-A", "--user-agent", "-e", "--referer",
                   "-b", "--cookie", "-c", "--cookie-jar", "-F", "--form", "--form-string", "-T", "--upload-file",
                   "-m", "--max-time", "--connect-timeout", "-w", "--write-out", "--retry", "-x", "--proxy",
                   "--cacert", "--cert", "--key", "-K", "--config", "--resolve", "--connect-to", "--url"}
CURL_SENDS = {"-d", "--data", "--data-raw", "--data-binary", "--data-urlencode", "--json", "-F", "--form",
              "--form-string", "-T", "--upload-file"}
READ_METHODS = {"GET", "HEAD", "OPTIONS"}


def _check_hosts(hosts: list[str], policy: Policy, what: str) -> Verdict:
    for h in hosts:
        if not h or not _host_allowed(h, policy.hosts()):
            return _block(f"{what} to {h or 'an unknown host'}, which is not on the allow list "
                          "(allowed_hosts in factory.toml)")
    return Verdict(True)


def _check_curl(words: list[str], policy: Policy) -> Verdict:
    sends, urls, i = False, [], 0
    while i < len(words):
        w = words[i]
        key = w.split("=", 1)[0]
        if key in CURL_SENDS or re.match(r"^-[dFT].+", w):
            sends = True
        if key in ("-X", "--request"):
            method = w.split("=", 1)[1] if "=" in w else (words[i + 1] if i + 1 < len(words) else "")
            sends = sends or method.upper() not in READ_METHODS
        elif re.match(r"^-X.+", w):
            sends = sends or w[2:].upper() not in READ_METHODS
        if key == "--url" and "=" not in w and i + 1 < len(words):
            urls.append(words[i + 1])
        if key in CURL_WITH_VALUE and "=" not in w:
            i += 2
            continue
        if not w.startswith("-"):
            urls.append(w)
        i += 1
    if not sends:
        dynamic = [u for u in urls if "$" in u]  # a variable or a command in the address carries data out
        return _check_hosts([_host(u.split("$")[0]) for u in dynamic], policy, "outbound send") if dynamic \
            else Verdict(True)
    return _check_hosts([_host(u) for u in urls] or [""], policy, "outbound send")


def _check_wget(words: list[str], policy: Policy) -> Verdict:
    sends = any(re.match(r"--(post-data|post-file|body-data|body-file)\b", w) for w in words) or any(
        re.match(r"--method=(?!GET|HEAD|OPTIONS)", w, re.I) for w in words)
    if not sends:
        return Verdict(True)
    urls = [w for w in words if not w.startswith("-")]
    return _check_hosts([_host(u) for u in urls] or [""], policy, "outbound send")


def _remote_host(spec: str) -> str | None:
    """host from user@host:path or host:path. None for a local path."""
    if "://" in spec:
        return _host(spec)
    m = re.match(r"^(?:[^@/\s]+@)?([A-Za-z0-9.-]+):", spec)
    return m.group(1).lower() if m else None


def _check_network(name: str, words: list[str], policy: Policy) -> Verdict:
    if name == "curl":
        return _check_curl(words, policy)
    if name == "wget":
        return _check_wget(words, policy)
    if name in ("mail", "mailx", "sendmail", "mutt"):
        return _block("send of mail")
    _, args = _options_and_args(words)
    if name in ("scp", "sftp", "rsync"):
        hosts = [h for h in (_remote_host(a) for a in args) if h]
        return _check_hosts(hosts, policy, "outbound copy") if hosts else Verdict(True)
    if name == "ssh":
        return _check_hosts([(args[0].split("@")[-1] if args else "")], policy, "outbound connection")
    if name in ("nc", "ncat", "netcat", "telnet", "socat"):
        opts, _ = _options_and_args(words)
        if "l" in _short_flags(opts) or name == "socat":
            return Verdict(True)  # a listener is local; socat addresses are not read here
        return _check_hosts([args[0] if args else ""], policy, "outbound connection")
    return Verdict(True)


SCRIPT_SENDS = re.compile(r"requests\.(post|put|patch|delete)|urllib\.request|http\.client|socket\.socket|smtplib"
                          r"|fetch\(|XMLHttpRequest|net\.connect|https?\.request")
SCRIPT_PROTECTED = re.compile(r"\.env\b|factory\.toml|\.claude/|\.github/workflows|\.factory/|feature_list\.json"
                              r"|factory_state\.json|os\.environ\b(?!\.get\(['\"](HOME|PATH|PWD|USER)['\"])|process\.env\b(?!\.(HOME|PATH|PWD|USER)\b)")


def _check_script(text: str, policy: Policy, read_only: bool = False, depth: int = 0) -> Verdict:
    """A one-line program given to python -c, node -e, awk and the like."""
    if SCRIPT_PROTECTED.search(text):
        return _block("a one-line script that touches a protected file or the environment")
    if SCRIPT_SENDS.search(text):
        hosts = [_host(u) for u in re.findall(r"https?://[^\s'\"\\)]+", text)]
        if hosts:
            v = _check_hosts(hosts, policy, "outbound send")
            if not v.allowed:
                return v
    if depth < 3:  # a string inside the program may be a shell command (os.system, subprocess, awk system())
        for quoted in re.findall(r"\"([^\"]{4,})\"|'([^']{4,})'", text):
            inner = quoted[0] or quoted[1]
            if " " in inner:
                v = _check_command(inner, policy, read_only, depth + 1)
                if not v.allowed:
                    return v
    return Verdict(True)


def _strip_wrappers(seg: list[str]) -> list[str]:
    """Drop shell keywords, leading NAME=value words and wrappers such as sudo, env, timeout 30, xargs."""
    i = 0
    while i < len(seg):
        w = seg[i]
        if w in KEYWORDS or re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", w):
            i += 1
        elif _name(w) in WRAPPERS and i + 1 < len(seg):
            i += 1
            while i < len(seg) and (seg[i].startswith("-") or re.match(r"^\d+[smhd]?$", seg[i])
                                    or re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", seg[i])):
                i += 1
        else:
            break
    return seg[i:]


def _commands(seg: list[str]) -> list[list[str]]:
    """The simple commands in one segment: its head, and whatever find -exec would run."""
    out = []
    head = _strip_wrappers(seg)
    if head:
        out.append(head)
    for i, w in enumerate(seg):
        if w in FIND_EXEC and i + 1 < len(seg):
            sub = _strip_wrappers(seg[i + 1:])
            if sub:
                out.append(sub)
    return out


def _without_redirects(seg: list[str]) -> list[str]:
    out, skip = [], False
    for w in seg:
        if skip:
            skip = False
        elif w in REDIRECTS or w in ("<", "<<", "<<<", ">&", "<&"):
            skip = True
        else:
            out.append(w)
    return out


def _check_env_dump(seg: list[str]) -> Verdict:
    head = _strip_wrappers(seg)
    bare = _without_redirects([w for w in seg if w not in KEYWORDS])
    name = _name(head[0]) if head else ""
    dump = False
    if name == "printenv":
        _, args = _options_and_args(_without_redirects(head[1:]))
        dump = not args or any(a not in SAFE_ENV_NAMES for a in args)
    elif bare and _name(bare[0]) == "env":
        dump = all(w.startswith("-") or re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", w) for w in bare[1:])
    elif name in ("export", "set") and len(_without_redirects(head)) == 1:
        dump = True
    elif name == "export" and head[1:2] == ["-p"]:
        dump = True
    elif name in ("declare", "typeset") and any(o in ("-x", "-p", "-px", "-xp") for o in head[1:]):
        dump = True
    elif name == "compgen" and any(o in ("-e", "-v") for o in head[1:]):
        dump = True
    if any("/proc/" in w and w.endswith("environ") for w in seg):
        dump = True
    return _block("dump of the environment, which holds secrets") if dump else Verdict(True)


def _write_targets(seg: list[str]) -> list[str]:
    """Files this segment changes, as far as its words show."""
    targets = _redirect_targets(seg)
    for cmd in _commands(seg):
        name = _name(cmd[0])
        rest = _without_redirects(cmd[1:])
        opts, args = _options_and_args(rest)
        if name in FILE_CHANGERS:
            targets += args
        elif name in ("sed", "perl", "ruby") and any(re.match(r"^(-[a-zA-Z]*i|--in-place)", o) for o in opts):
            targets += args
        elif name == "dd":
            targets += [a[3:] for a in rest if a.startswith("of=")]
        elif name == "git":
            sub, sub_rest = _git_subcommand(rest)
            if sub in GIT_FILE_CHANGERS:
                targets += _options_and_args(sub_rest)[1]
    return targets


NETWORK_COMMANDS = {"curl", "wget", "scp", "sftp", "rsync", "ssh", "nc", "ncat", "netcat", "telnet", "socat",
                    "mail", "mailx", "sendmail", "mutt"}
MAY_NAME_SECRETS = {"ls", "test", "[", "stat", "echo", "printf"}
TMP_PATH = re.compile(r"^(/tmp/|/var/tmp/|\$TMPDIR/|\$\{TMPDIR\}/)")


def _check_read_only(seg: list[str]) -> Verdict:
    """The inspector may run checks. It may not change the work it inspects."""
    if any(not re.match(r"^(\d+|/dev/null|/dev/std(out|err))$", t) and not TMP_PATH.match(t)
           for t in _redirect_targets(seg)):
        return Verdict(False, READ_ONLY_MSG)
    for cmd in _commands(seg):
        name = _name(cmd[0])
        opts, args = _options_and_args(_without_redirects(cmd[1:]))
        if name == "tee" and any(not TMP_PATH.match(a) for a in args):
            return Verdict(False, READ_ONLY_MSG)
        if name in INSPECTOR_REPO_CHANGERS and any(not TMP_PATH.match(a) for a in args):
            return Verdict(False, READ_ONLY_MSG)
        if name in ("sed", "perl", "ruby") and any(re.match(r"^(-[a-zA-Z]*i|--in-place)", o) for o in opts):
            return Verdict(False, READ_ONLY_MSG)
        if name in INSPECTOR_COPIERS and args and not TMP_PATH.match(args[-1]):
            return Verdict(False, READ_ONLY_MSG)
    return Verdict(True)


def _check_segment(seg: list[str], policy: Policy, read_only: bool, depth: int) -> Verdict:
    v = _check_env_dump(seg)
    if not v.allowed:
        return v

    commands = _commands(seg)
    head_name = _name(commands[0][0]) if commands else ""
    if not (head_name in MAY_NAME_SECRETS or (head_name == "git" and "check-ignore" in seg)):
        for w in _without_redirects(seg):
            for part in [w] + (w.split("=", 1)[1:] if "=" in w else []):
                if is_secret_path(part.lstrip("@<")):
                    return _block(f"{part} is a secrets file")
    for w in seg:  # a redirect from a secrets file reads it, whatever the command is
        if is_secret_path(w) and w not in _redirect_targets(seg) and head_name not in MAY_NAME_SECRETS:
            return _block(f"{w} is a secrets file")

    for cmd in commands:
        name, rest = _name(cmd[0]), cmd[1:]
        v = Verdict(True)
        if name == "rm":
            v = _check_rm(rest)
        elif name == "git":
            v = _check_git(rest, policy, read_only)
        elif name in NETWORK_COMMANDS:
            v = _check_network(name, rest, policy)
        elif name in SHELLS and "-c" in rest and depth < 3:
            idx = rest.index("-c")
            if idx + 1 < len(rest):
                v = _check_command(rest[idx + 1], policy, read_only, depth + 1)
        elif name == "eval" and rest and depth < 3:
            v = _check_command(" ".join(rest), policy, read_only, depth + 1)
        elif name in SCRIPT_FLAGS and SCRIPT_FLAGS[name] in rest:
            idx = rest.index(SCRIPT_FLAGS[name])
            if idx + 1 < len(rest):
                v = _check_script(rest[idx + 1], policy, read_only, depth)
        elif name in ("awk", "gawk", "mawk", "nawk"):
            program = next((w for w in rest if not w.startswith("-")), "")
            v = _check_script(program, policy, read_only, depth)
        if not v.allowed:
            return v

    if read_only:
        v = _check_read_only(seg)
        if not v.allowed:
            return v
    for t in _write_targets(seg):
        v = check_path(t, policy)
        if not v.allowed:
            return v
    return Verdict(True)


def _check_command(command: str, policy: Policy, read_only: bool, depth: int = 0) -> Verdict:
    for pattern, reason in BLOCKED_COMMANDS:
        if re.search(pattern, command, flags=re.IGNORECASE):
            return _block(reason)
    if SECRET_HINTS.search(command):
        return _block("the command touches a production secret")
    if SECRET_VARS.search(command):
        return _block("the command uses a secret from the environment")
    for seg in _segments(command):
        v = _check_segment(seg, policy, read_only, depth)
        if not v.allowed:
            return v
    if depth < 3:
        for inner in _inner_commands(command):
            v = _check_command(inner, policy, read_only, depth + 1)
            if not v.allowed:
                return v
    return check_registries(command, policy.allowed_registries)


def check_command(command: str, allowed_registries: tuple[str, ...] | list[str] | None = None,
                  policy: Policy | None = None, read_only: bool = False) -> Verdict:
    """Return a Verdict for one shell command."""
    policy = policy or Policy(allowed_registries=DEFAULT_REGISTRIES if allowed_registries is None else allowed_registries)
    return _check_command(command, policy, read_only)


WRITE_TOOLS = {"Write", "Edit", "MultiEdit", "NotebookEdit"}
READ_TOOLS = {"Read", "NotebookRead"}


def check_tool(tool_name: str, tool_input: dict, read_only: bool = False,
               allowed_registries: tuple[str, ...] | list[str] | None = None,
               policy: Policy | None = None) -> Verdict:
    """One entry point for every tool call.

    read_only=True is the inspector role: it may read and run checks, but it may
    not change files. policy carries the allow lists and the working tree; without
    one, the defaults apply (allowed_registries stays as a short form for old callers).
    """
    if policy is None:
        policy = Policy(allowed_registries=DEFAULT_REGISTRIES if allowed_registries is None else allowed_registries)
    if tool_name in WRITE_TOOLS:
        if read_only:
            return Verdict(False, READ_ONLY_MSG)
        return check_path(str(tool_input.get("file_path") or tool_input.get("notebook_path") or ""), policy)
    if tool_name in READ_TOOLS:
        return check_read(str(tool_input.get("file_path") or tool_input.get("notebook_path") or ""))
    if tool_name == "Grep":
        for key in ("path", "glob"):
            if tool_input.get(key) and is_secret_path(str(tool_input[key])):
                return _block(f"{tool_input[key]} is a secrets file")
        return Verdict(True)
    if tool_name == "Bash":
        return _check_command(str(tool_input.get("command", "")), policy, read_only)
    return Verdict(True)
