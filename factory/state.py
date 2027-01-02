"""Where the run log and the tries live.

state = "base" (the default): progress.md and factory_state.json are files on
the base branch, and every run commits them there.

state = "branch": they live on a branch that the factory owns (state_branch).
A run reads them from that branch into .factory/state/, works on those copies,
and commits them back with git plumbing. Nothing is checked out and nothing is
committed to the base branch. The plan is written on its own branch too, and
waits there for a pull request. So the factory works on a repository where
nobody, not even CI, may push to the base branch.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from . import features as F
from . import gitops as G
from .config import Config

LOG_FILE = "progress.md"
FILES = (LOG_FILE, F.STATE_FILE)
PLAN_BRANCH = "factory/plan"


class StateError(Exception):
    """The run log cannot be read. The message says why, and what to do."""


@dataclass
class RunState:
    """The run log and the tries of one repository, for one command."""
    repo: Path
    cfg: Config
    heads: dict[str, str] | None = None   # the branches on the remote, once a run has asked it (state = "branch")

    @property
    def on_branch(self) -> bool:
        return self.cfg.state == "branch"

    @property
    def dir(self) -> Path:
        """The folder that holds the two files during a run."""
        return self.repo / ".factory" / "state" if self.on_branch else self.repo

    # ------------------------------------------------------------ reading

    def saved(self, name: str) -> str | None:
        """One file as it was last committed. For commands that only read: nothing is fetched or written."""
        if not self.on_branch:
            path = self.repo / name
            return path.read_text() if path.exists() else None
        mine = G.ref_sha(self.repo, f"refs/heads/{self.cfg.state_branch}")
        theirs = G.ref_sha(self.repo, f"refs/remotes/{self.cfg.remote}/{self.cfg.state_branch}")
        if theirs and (not mine or G.is_ancestor(self.repo, mine, theirs)):
            mine = theirs   # this clone fetched runs that it has not taken over yet
        if mine:
            return G.show(self.repo, mine, name)
        # no state branch yet: a repository that used state = "base" before keeps its run log and its tries
        return G.show(self.repo, self.cfg.base_branch, name)

    def features(self, during_run: bool = False) -> list[F.Feature]:
        """The feature list with its tries. During a run they come from the working copies."""
        if not self.on_branch:
            return F.load(self.repo)
        path = self.dir / F.STATE_FILE
        text = (path.read_text() if path.exists() else None) if during_run else self.saved(F.STATE_FILE)
        return F.load(self.repo, state=F.parse_state(text))

    def review_branch_exists(self, branch: str) -> bool:
        """Does this branch wait for review? Once the remote was asked, its own answer counts."""
        if self.heads is None:
            return G.review_branch_exists(self.repo, branch, self.cfg.remote)
        return G.branch_exists(self.repo, branch) or branch in self.heads

    def plan_waits(self) -> bool:
        """Is there a plan that no one has merged yet? Only asked when the base branch has no feature list."""
        return self.on_branch and self.review_branch_exists(PLAN_BRANCH)

    # ------------------------------------------------------------ one run

    def open(self) -> None:
        """Get ready for a run. With state = "branch": ask the remote, take its state branch, write the working copies."""
        if not self.on_branch:
            return
        branch, remote = self.cfg.state_branch, self.cfg.remote
        if G.has_remote(self.repo, remote):
            heads, why = G.remote_heads(self.repo, remote, [f"refs/heads/{branch}", "refs/heads/factory/*"])
            if heads is None:
                raise StateError(
                    f'state = "branch": the remote {remote} did not answer ({why or "no reason given"}). The tries '
                    f"and the branches that wait for review are kept there, so a run without them could build a "
                    f"feature again. Check the network and the credentials of this job, then run again.")
            self.heads = heads
            theirs = heads.get(branch, "")
            if theirs:
                self._take(theirs)
        self.dir.mkdir(parents=True, exist_ok=True)
        for name in FILES:
            text = self.saved(name)
            if text is None:
                (self.dir / name).unlink(missing_ok=True)
            else:
                (self.dir / name).write_text(text)

    def _take(self, theirs: str) -> None:
        """Move the local state branch to the remote one, unless this clone holds runs that were not pushed yet."""
        branch, remote = self.cfg.state_branch, self.cfg.remote
        local = f"refs/heads/{branch}"
        if not G.ref_sha(self.repo, theirs):
            ok, why = G.fetch_branch(self.repo, remote, branch)
            theirs = G.ref_sha(self.repo, f"refs/remotes/{remote}/{branch}") if ok else ""
            if not theirs:
                raise StateError(f'state = "branch": the branch {branch} could not be fetched from {remote} '
                                 f'({why or "no reason given"}). Run again when the remote can be reached.')
        mine = G.ref_sha(self.repo, local)
        if not mine or G.is_ancestor(self.repo, mine, theirs):
            G.git(self.repo, "update-ref", local, theirs)
        elif not G.is_ancestor(self.repo, theirs, mine):
            raise StateError(
                f"The branch {branch} has runs here that {remote} does not have, and {remote} has runs that are "
                f"not here. Keep one of the two. To keep the remote one: git branch -f {branch} {remote}/{branch}. "
                f"To keep this one, push it over the remote one by hand.")

    def commit(self, message: str) -> None:
        """Save the run log: a commit on the base branch, or on the state branch with nothing checked out."""
        if not self.on_branch:
            for name in FILES:   # one by one: a file that is not there yet must not stop the other
                if (self.repo / name).exists():
                    G.git(self.repo, "add", name, check=False)
            G.git(self.repo, "-c", "user.name=software-factory", "-c", "user.email=factory@localhost",
                  "commit", "-m", message, check=False)
            return
        files = {name: (self.dir / name).read_text() for name in FILES if (self.dir / name).exists()}
        if files:
            G.commit_files(self.repo, self.cfg.state_branch, files, message)


def features(repo: Path, cfg: Config) -> list[F.Feature]:
    """The feature list with its tries as they were last saved, wherever the run log lives."""
    return RunState(repo, cfg).features()
