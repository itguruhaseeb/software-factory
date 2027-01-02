"""Small git helpers. Each builder gets its own worktree and branch."""
from __future__ import annotations

import os
import signal
import subprocess
from pathlib import Path

REMOTE_TIMEOUT_S = 120   # how long one question to the remote may take


def git(repo: Path, *args: str, check: bool = True) -> str:
    out = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True)
    if check and out.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {out.stderr.strip()}")
    return out.stdout.strip()


def branch_for(feature_id: str) -> str:
    safe = "".join(c if c.isalnum() or c in "-_" else "-" for c in feature_id).strip("-")
    return f"factory/{safe}"


def add_worktree(repo: Path, feature_id: str, base: str) -> Path:
    wt = repo / ".factory" / "worktrees" / branch_for(feature_id).split("/", 1)[1]
    branch = branch_for(feature_id)
    if wt.exists():
        git(repo, "worktree", "remove", "--force", str(wt), check=False)
    git(repo, "branch", "-D", branch, check=False)
    wt.parent.mkdir(parents=True, exist_ok=True)
    git(repo, "worktree", "add", "-b", branch, str(wt), base)
    return wt


def remove_worktree(repo: Path, wt: Path) -> None:
    git(repo, "worktree", "remove", "--force", str(wt), check=False)


def has_changes(wt: Path, base: str) -> bool:
    return bool(git(wt, "status", "--porcelain")) or bool(git(wt, "log", f"{base}..HEAD", "--oneline", check=False))


def commit_all(wt: Path, message: str) -> None:
    git(wt, "add", "-A")
    if git(wt, "status", "--porcelain"):
        git(wt, "-c", "user.name=software-factory", "-c", "user.email=factory@localhost", "commit", "-m", message)


def merge_branch(repo: Path, branch: str, message: str) -> None:
    git(repo, "-c", "user.name=software-factory", "-c", "user.email=factory@localhost",
        "merge", "--no-ff", "-m", message, branch)


def branch_exists(repo: Path, branch: str) -> bool:
    return bool(git(repo, "branch", "--list", branch, check=False))


def review_branch_exists(repo: Path, branch: str, remote: str = "origin") -> bool:
    """Is this feature waiting for review? True for a local branch or a branch on the remote.

    A fresh clone in CI has no local factory/* branches, only the remote ones.
    Without this check the factory would build the same feature again on every run.
    """
    if branch_exists(repo, branch):
        return True
    return bool(git(repo, "branch", "--remotes", "--list", f"{remote}/{branch}", check=False))


def is_repo(path: Path) -> bool:
    out = subprocess.run(["git", "rev-parse", "--is-inside-work-tree"], cwd=path, capture_output=True, text=True)
    return out.returncode == 0 and out.stdout.strip() == "true"


def current_branch(repo: Path) -> str:
    """The checked-out branch. Works before the first commit. Empty for a detached HEAD."""
    return git(repo, "symbolic-ref", "--short", "-q", "HEAD", check=False)


def has_commits(repo: Path) -> bool:
    return subprocess.run(["git", "rev-parse", "--verify", "-q", "HEAD"], cwd=repo, capture_output=True).returncode == 0


def head(repo: Path) -> str:
    return git(repo, "rev-parse", "HEAD", check=False)


def tracked_changes(repo: Path) -> list[str]:
    """Changed files that git tracks (untracked files are not listed)."""
    return [line for line in git(repo, "status", "--porcelain", "--untracked-files=no", check=False).splitlines() if line]


def exists_at(repo: Path, ref: str, path: str) -> bool:
    return subprocess.run(["git", "cat-file", "-e", f"{ref}:{path}"], cwd=repo, capture_output=True).returncode == 0


def is_ignored(repo: Path, path: str) -> bool:
    """Does git pass over this path? True for a match in .gitignore, and for a folder in LOCAL_IGNORES."""
    if any(f"{part}/" in LOCAL_IGNORES for part in path.split("/")[:-1]):
        return True
    return subprocess.run(["git", "check-ignore", "-q", "--", path], cwd=repo, capture_output=True).returncode == 0


def in_submodule(repo: Path, ref: str, path: str) -> bool:
    """Is this path inside a submodule of `ref`? Its files are in another repository, so `ref` cannot show them."""
    parts = path.split("/")
    for n in range(1, len(parts)):
        kind = subprocess.run(["git", "cat-file", "-t", f"{ref}:{'/'.join(parts[:n])}"],
                              cwd=repo, capture_output=True, text=True)
        if kind.returncode == 0 and kind.stdout.strip() == "commit":
            return True
    return False


def not_committed(repo: Path, ref: str, paths) -> list[str]:
    """The paths that a new worktree of `ref` will not have, and that a commit would put there.

    A file that git ignores is left out. It is not meant to be committed: a setup
    step installs it, as with node_modules/.bin/jest. A file inside a submodule
    is left out too, because this repository cannot say whether it is there.
    """
    return [p for p in paths
            if not exists_at(repo, ref, p) and not is_ignored(repo, p) and not in_submodule(repo, ref, p)]


def restore_owned(wt: Path, base: str, paths: list[str]) -> None:
    """Put the factory's own files back as they are on the base branch.

    The review branch must carry the feature only. progress.md and
    factory_state.json change on the base branch on every run, so a branch
    that also changed them would conflict when a person merges it.
    """
    for path in paths:
        if exists_at(wt, base, path):
            git(wt, "checkout", base, "--", path, check=False)
        else:
            git(wt, "rm", "-q", "--cached", "--ignore-unmatch", path, check=False)
            (wt / path).unlink(missing_ok=True)


def stay_on_branch(wt: Path, branch: str) -> None:
    """If the builder made its own branch and worked there, move the task branch to that work."""
    if current_branch(wt) != branch:
        git(wt, "checkout", "-q", "-B", branch, check=False)


def abort_merge(repo: Path) -> None:
    git(repo, "merge", "--abort", check=False)


def reset_hard(repo: Path, ref: str) -> None:
    git(repo, "reset", "--hard", ref, check=False)


def delete_branch(repo: Path, branch: str) -> None:
    git(repo, "branch", "-D", branch, check=False)


# Files that test runs and tools leave behind. They must not end up in a feature commit.
LOCAL_IGNORES = [".factory/", "__pycache__/", "*.py[cod]", ".pytest_cache/", ".mypy_cache/", ".ruff_cache/",
                 ".coverage", "node_modules/", ".venv/", ".DS_Store"]


def ignore_factory_dir(repo: Path) -> None:
    """Keep worktrees, logs and test leftovers out of git status and out of feature commits.

    The patterns go to .git/info/exclude, which is local: your .gitignore is not changed.
    """
    exclude = Path(git(repo, "rev-parse", "--git-common-dir"))
    if not exclude.is_absolute():
        exclude = repo / exclude
    exclude = exclude / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    lines = exclude.read_text().splitlines() if exclude.exists() else []
    missing = [p for p in LOCAL_IGNORES if p not in lines]
    if missing:
        exclude.write_text("\n".join(lines + missing) + "\n")


# ---------------------------------------------------------------- a branch that the factory owns

def ref_sha(repo: Path, ref: str) -> str:
    """The commit a ref points at, or "" when there is no such ref."""
    out = subprocess.run(["git", "rev-parse", "--verify", "-q", f"{ref}^{{commit}}"], cwd=repo,
                         capture_output=True, text=True)
    return out.stdout.strip() if out.returncode == 0 else ""


def blob(repo: Path, ref: str, path: str) -> bytes | None:
    """One file at a ref, byte for byte as it was committed. None when the ref or the file is not there."""
    out = subprocess.run(["git", "cat-file", "blob", f"{ref}:{path}"], cwd=repo, capture_output=True)
    return out.stdout if out.returncode == 0 else None


def show(repo: Path, ref: str, path: str) -> str | None:
    """The text of one file at a ref. None when the ref or the file is not there."""
    data = blob(repo, ref, path)
    return None if data is None else data.decode("utf-8", errors="replace")


def is_ancestor(repo: Path, older: str, newer: str) -> bool:
    return subprocess.run(["git", "merge-base", "--is-ancestor", older, newer], cwd=repo,
                          capture_output=True).returncode == 0


def branch_problem(repo: Path, branch: str) -> str:
    """Why git cannot keep a branch of this name here, or "" when it can.

    A name can be well formed and still not fit: git keeps branches as files, so
    a branch `a` and a branch `a/b` cannot both be there.
    """
    if subprocess.run(["git", "check-ref-format", "--branch", branch], cwd=repo, capture_output=True).returncode != 0:
        return f"git does not take {branch!r} as a branch name"
    if ref_sha(repo, f"refs/heads/{branch}"):
        return ""
    for other in git(repo, "for-each-ref", "--format=%(refname:short)", "refs/heads", check=False).splitlines():
        if other.startswith(branch + "/") or branch.startswith(other + "/"):
            return f"the branch {other} is in the way: git cannot keep {other} and {branch} side by side"
    return ""


def commit_files(repo: Path, branch: str, files: dict[str, bytes | str], message: str) -> str:
    """Commit these files, and nothing else, to a branch, and return the new commit.

    The commit is built with git plumbing. Nothing is checked out, so the working
    tree, the index and HEAD stay as they are. The branch is made when it is not
    there. When the files are the same as in the last commit, no commit is made.
    """
    def plumb(*args: str, data: bytes | None = None) -> str:
        out = subprocess.run(["git", "-c", "user.name=software-factory", "-c", "user.email=factory@localhost", *args],
                             cwd=repo, input=data, capture_output=True)
        if out.returncode != 0:
            raise RuntimeError(f"git {args[0]} failed: {out.stderr.decode(errors='replace').strip()}")
        return out.stdout.decode().strip()

    ref = f"refs/heads/{branch}"
    parent = ref_sha(repo, ref)
    rows = []
    for name, content in sorted(files.items()):
        content = content.encode() if isinstance(content, str) else content
        rows.append(f"100644 blob {plumb('hash-object', '-w', '--stdin', data=content)}\t{name}\n")
    tree = plumb("mktree", data="".join(rows).encode())
    if parent and plumb("rev-parse", f"{parent}^{{tree}}") == tree:
        return parent
    commit = plumb("commit-tree", tree, "-m", message, *(["-p", parent] if parent else []))
    plumb("update-ref", ref, commit, parent)   # an empty old value means: the branch must not be there yet
    return commit


# ---------------------------------------------------------------- the remote

def has_remote(repo: Path, remote: str) -> bool:
    return subprocess.run(["git", "remote", "get-url", remote], cwd=repo, capture_output=True).returncode == 0


def ask_remote(repo: Path, *args: str, timeout: float = REMOTE_TIMEOUT_S) -> tuple[bool, str, str]:
    """Run a git command that talks to the remote. Returns (it worked, its output, what went wrong).

    The command cannot stop to ask for a name or a password, and it is ended after
    `timeout` seconds, together with the helper programs that git started.
    """
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    proc = subprocess.Popen(["git", *args], cwd=repo, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, env=env, start_new_session=True)
    def end() -> None:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (AttributeError, OSError):
            proc.kill()
        proc.communicate()

    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        end()
        return False, "", f"no answer after {timeout:.0f} seconds"
    except BaseException:   # Ctrl-C does not reach a process in its own session: end it before going on
        end()
        raise
    lines = [line.strip() for line in err.splitlines() if line.strip()]
    said = next((line for line in lines if line.startswith(("fatal:", "error:"))), lines[-1] if lines else "")
    return proc.returncode == 0, out.strip(), said[:300]


def remote_heads(repo: Path, remote: str, patterns: list[str]) -> tuple[dict[str, str] | None, str]:
    """The branches on the remote that match, as {name: commit}. (None, why) when the remote did not answer.

    This asks the remote itself and fetches nothing. So it also gives the right answer
    in a shallow clone and in a clone of one branch, which hold no other branches.
    """
    ok, out, err = ask_remote(repo, "ls-remote", "--heads", remote, *patterns)
    if not ok:
        return None, err
    heads = {}
    for line in out.splitlines():
        sha, _, ref = line.partition("\t")
        if ref.startswith("refs/heads/"):
            heads[ref.removeprefix("refs/heads/")] = sha
    return heads, ""


def fetch_branch(repo: Path, remote: str, branch: str) -> tuple[bool, str]:
    """Fetch one branch, with its whole history, into refs/remotes/<remote>/<branch>."""
    ok, _, err = ask_remote(repo, "fetch", "--quiet", "--no-tags", remote,
                            f"+refs/heads/{branch}:refs/remotes/{remote}/{branch}")
    return ok, err
