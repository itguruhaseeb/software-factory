"""Small git helpers. Each builder gets its own worktree and branch."""
from __future__ import annotations

import subprocess
from pathlib import Path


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


