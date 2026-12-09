"""Factory settings, read from factory.toml in the target repo."""
from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from .guard import DEFAULT_REGISTRIES


@dataclass
class Config:
    test_command: str = "./init.sh test"   # the gate runs this. Exit 0 means pass.
    parallel_builders: int = 3              # builders at the same time, each in its own worktree
    max_features_per_run: int = 3           # how many failing features one run picks up
    max_tries: int = 3                      # tries per feature before it waits for a person
    builder_max_turns: int = 60
    inspector_max_turns: int = 30
    builder_budget_usd: float = 5.0         # hard spend limit per builder run (SDK max_budget_usd)
    inspector_budget_usd: float = 2.0
    run_timeout_s: int = 3600               # wall-clock limit per agent run
    model: str | None = None                # None uses the SDK default (the latest model)
    merge: str = "branch"                   # "branch": leave a branch for a PR. "local": merge into the base branch.
    base_branch: str = "main"
    allowed_registries: list[str] = field(default_factory=lambda: list(DEFAULT_REGISTRIES))  # package hosts installs may use

    @classmethod
    def load(cls, repo: Path) -> "Config":
        path = repo / "factory.toml"
        if not path.exists():
            return cls()
        raw = tomllib.loads(path.read_text()).get("factory", {})
        known = {k: v for k, v in raw.items() if k in cls.__dataclass_fields__}
        return cls(**known)
