"""Background jobs: plan a request, then build it after a person approves the plan.

One worker thread runs jobs one at a time. Each request gets its own workspace,
a fresh copy of the project, so requests never step on each other's files.
"""
from __future__ import annotations

import asyncio
import contextlib
import io
import os
import queue
import shutil
import subprocess
import sys
import threading
import traceback
from dataclasses import dataclass
from pathlib import Path

from .. import features as F
from ..config import Config
from .store import Store


def workspace_config(repo: Path) -> Config:
    """The settings of one request's workspace.

    A workspace is this request's own copy of the project. Nothing is pushed from it, and a person approves
    the plan in the app. So its run log stays in the workspace, whatever the project sets for its CI runs.
    """
    cfg = Config.load(repo)
    if cfg.state == "branch":
        # The workspace is a clone of the project, so its remote is the project. The guard still keeps
        # every agent off the branch that holds the project's own run log.
        cfg.state, cfg.guarded_branch = "base", cfg.state_branch
    return cfg


@dataclass
class Workspaces:
    """Where each request's copy of the project lives, and what it is copied from."""
    root: Path
    source: Path | None = None   # a git repository to clone; None means the sample project (demo mode)

    @property
    def demo(self) -> bool:
        return self.source is None

    def path(self, rid: int) -> Path:
        return self.root / f"request-{rid}"

    def create(self, rid: int) -> Path:
        target = self.path(rid)
        if target.exists():
            shutil.rmtree(target)
        self.root.mkdir(parents=True, exist_ok=True)
        if self.demo:
            from ..demo import prepare
            return prepare(target)
        subprocess.run(["git", "clone", "-q", str(self.source), str(target)], check=True, capture_output=True, text=True)
        return target

    def config(self, repo: Path) -> Config:
        if self.demo:
            from ..demo import demo_config
            return demo_config(repo)
        return workspace_config(repo)


class _Lines(io.TextIOBase):
    """A stream that turns each printed line into an event."""

    def __init__(self, emit):
        self._emit, self._buf = emit, ""

    def write(self, s: str) -> int:
        self._buf += s
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            if line.strip():
                self._emit(line)
        return len(s)

    def flush(self) -> None:
        if self._buf.strip():
            self._emit(self._buf)
        self._buf = ""


class Runner:
    def __init__(self, store: Store, spaces: Workspaces):
        self.store, self.spaces = store, spaces
        self._q: queue.Queue[tuple[str, int]] = queue.Queue()
        self._thread = threading.Thread(target=self._loop, name="factory-jobs", daemon=True)
        if spaces.demo:   # the sample project calls python3: use the interpreter that runs the factory
            os.environ["PATH"] = str(Path(sys.executable).parent) + os.pathsep + os.environ.get("PATH", "")

    def start(self) -> None:
        self._thread.start()

    def submit_plan(self, rid: int) -> None:
        self._q.put(("plan", rid))

    def submit_build(self, rid: int) -> None:
        self._q.put(("build", rid))

    def wait(self) -> None:
        """Block until every queued job is done. For tests and the command line."""
        self._q.join()

    def _loop(self) -> None:
        while True:
            kind, rid = self._q.get()
            try:
                (self.plan if kind == "plan" else self.build)(rid)
            except Exception as e:  # one broken job must not stop the worker
                self.store.event(rid, "error", f"{type(e).__name__}: {e}")
                self.store.event(rid, "trace", traceback.format_exc()[-2000:])
                self.store.set(rid, status="failed", note=f"The factory hit an error: {e}")
            finally:
                self._q.task_done()

    @contextlib.contextmanager
    def _capture(self, rid: int):
        out = _Lines(lambda line: self.store.event(rid, "log", line))
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                yield
            finally:
                out.flush()

    def plan(self, rid: int) -> None:
        from ..agents import AgentUnavailable
        from ..limits import RunBudget
        from ..orchestrator import PlanError, intake_and_plan, missing_test_setup, not_ready

        if not self.store.claim(rid, "new", "planning"):
            return
        req = self.store.get(rid)
        repo = self.spaces.create(rid)
        self.store.set(rid, workspace=str(repo))
        self.store.event(rid, "step", "Copied the project into a fresh workspace.")
        cfg = self.spaces.config(repo)
        problems = not_ready(repo, cfg) + ([] if (repo / F.FILE).exists() else missing_test_setup(repo, cfg, planning=True))
        if problems:
            self.store.set(rid, status="failed", note="The project is not ready: " + "; ".join(problems))
            return
        if (repo / F.FILE).exists():
            self.store.set(rid, status="failed",
                           note=f"The project already has a {F.FILE}. Phase 1 plans only projects that have none yet.")
            return
        self.store.event(rid, "step", "The planner is turning the request into features with done rules.")
        try:
            with self._capture(rid):
                asyncio.run(intake_and_plan(repo, f"{req['title']}\n\n{req['body']}", cfg, RunBudget(cfg.run_budget_usd)))
        except (PlanError, AgentUnavailable) as e:
            self.store.set(rid, status="failed", note=str(e))
            return
        feats = F.load(repo)
        self.store.event(rid, "step", f"The plan has {len(feats)} features. It waits for approval.")
        self.store.set(rid, status="plan_ready")

    def build(self, rid: int) -> None:
        from ..orchestrator import EXIT_AGENT_UNAVAILABLE, EXIT_NOT_READY, run

        if not self.store.claim(rid, "approved", "building"):
            return
        repo = Path(self.store.get(rid)["workspace"])
        cfg = self.spaces.config(repo)
        rounds = cfg.max_tries + 1
        for n in range(1, rounds + 1):
            self.store.event(rid, "step", f"Build round {n}: builders, gate and inspector.")
            with self._capture(rid):
                code = asyncio.run(run(repo, None, cfg))
            if code in (EXIT_NOT_READY, EXIT_AGENT_UNAVAILABLE):
                self.store.set(rid, status="failed", note="The build could not start. See the log.")
                return
            feats = F.load(repo)
            if all(f.passes for f in feats):
                break
            if not F.next_failing(feats, len(feats), cfg.max_tries):
                break   # what is left is out of tries: a person has to look
            self.store.event(rid, "step", "The harness found problems. The failing features go back to a builder.")
        self._evidence(rid, repo, cfg)
        feats = F.load(repo)
        done = sum(f.passes for f in feats)
        if done == len(feats):
            self.store.set(rid, status="done", note=f"All {done} features pass.")
        else:
            self.store.set(rid, status="needs_attention",
                           note=f"{done} of {len(feats)} features pass. The rest need a person.")

    def _evidence(self, rid: int, repo: Path, cfg: Config) -> None:
        """Screenshots of the running app and the guide. A failure here never fails the build."""
        from .. import evidence

        try:
            self.store.event(rid, "step", "The harness is taking screenshots of the running app.")
            shots = evidence.screenshots(repo, cfg)
            ok = [p for p in shots["pages"] if p["ok"]]
            if shots["skipped"]:
                self.store.event(rid, "step", f"No screenshots: {shots['skipped']}")
            else:
                self.store.event(rid, "step", f"{len(ok)} of {len(shots['pages'])} pages photographed.")
                for p in shots["pages"]:
                    if not p["ok"]:
                        self.store.event(rid, "log", f"{p['page']}: {p['error']}")
            req = self.store.get(rid)
            evidence.guide(repo, cfg, f"{req['title']}\n\n{req['body']}")
            self.store.event(rid, "step", "The harness wrote a guide to what was built.")
        except Exception as e:  # noqa: BLE001 - evidence is extra; the build result stands without it
            self.store.event(rid, "error", f"The evidence step failed: {type(e).__name__}: {e}")
