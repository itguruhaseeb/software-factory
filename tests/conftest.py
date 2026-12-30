"""Shared helpers: a throwaway git repository with the demo project and a scripted agent."""
import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from factory import demo
from factory.config import Config
from factory.orchestrator import run

# the sample project calls python3: make that the interpreter running the tests
os.environ["PATH"] = str(Path(sys.executable).parent) + os.pathsep + os.environ.get("PATH", "")
# screenshots use a stand-in browser, so the tests never need Chrome and never open a real one
os.environ["FACTORY_BROWSER"] = f"{sys.executable} {Path(__file__).parent / 'fake_browser.py'}"


def git(repo: Path, *args: str) -> str:
    out = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
                         cwd=repo, capture_output=True, text=True)
    assert out.returncode == 0, f"git {' '.join(args)}: {out.stderr}"
    return out.stdout.strip()


class Line:
    """One factory installation under test."""

    def __init__(self, repo: Path, script: dict | None = None, **settings):
        self.repo = repo
        self.script_file = repo.parent / f"{repo.name}-script.json"
        if script is None:
            self.script_file = demo.package_dir() / "script.json"
        else:
            # scripts written by a test may point at the demo's files with "from": "files/..."
            self.script_file.write_text(json.dumps(script))
            link = self.script_file.parent / "files"
            if not link.exists():
                link.symlink_to(demo.package_dir() / "files")
        self.settings = settings

    def cfg(self) -> Config:
        cfg = Config.load(self.repo)
        cfg.agent, cfg.agent_script = "scripted", str(self.script_file)
        for key, value in self.settings.items():
            setattr(cfg, key, value)
        return cfg

    def run(self, request: str | None = None) -> int:
        return asyncio.run(run(self.repo, request, self.cfg()))

    def audit(self) -> list[dict]:
        path = self.repo / ".factory" / "audit.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def progress(self) -> str:
        return (self.repo / "progress.md").read_text()


@pytest.fixture
def line(tmp_path):
    """The demo project in a new git repository, driven by the demo script."""
    def make(script: dict | None = None, **settings) -> Line:
        repo = demo.prepare(tmp_path / "project")
        return Line(repo, script, **settings)
    return make
