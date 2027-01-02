"""Factory settings, read from factory.toml in the target repo."""
from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path
from urllib.parse import urlsplit

from .guard import DEFAULT_FIXTURES, DEFAULT_GATE_INPUTS, DEFAULT_HOSTS, DEFAULT_REGISTRIES, Policy, command_files

FILE = "factory.toml"
LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")


class ConfigError(Exception):
    """factory.toml cannot be used as written. The message says which key and why."""


@dataclass
class Config:
    test_command: str = "./init.sh test"   # the gate runs this. Exit 0 means pass.
    gate_runs: int = 3                      # the gate runs the tests this many times; every run must pass
    gate_timeout_s: int = 1800              # wall-clock limit for one run of the test command
    diff_checks: bool = True                # the gate also reads the diff: removed tests, skip markers, changed test data
    parallel_builders: int = 3              # builders at the same time, each in its own worktree
    max_features_per_run: int = 3           # how many failing features one run picks up
    max_tries: int = 3                      # tries per feature before it waits for a person
    builder_max_turns: int = 60
    inspector_max_turns: int = 30
    builder_budget_usd: float = 5.0         # hard spend limit per builder run (SDK max_budget_usd)
    inspector_budget_usd: float = 2.0
    run_timeout_s: int = 3600               # wall-clock limit per agent run
    loop_limit: int = 3                     # the same tool call this many times in a row is a loop. 0 turns the check off.
    run_budget_usd: float = 30.0            # hard spend limit for one `factory run`, all agents together
    model: str | None = None                # None uses the SDK default (the latest model)
    merge: str = "branch"                   # "branch": leave a branch for a PR. "local": merge into the base branch.
    base_branch: str = "main"
    remote: str = "origin"                  # the remote that holds the review branches
    state: str = "base"                     # where the run log lives. "base": on the base branch. "branch": on state_branch.
    state_branch: str = "factory-state"     # the branch for state = "branch". The factory owns it. Nobody reviews it.
    agent: str = "claude"                   # "claude", "scripted", or "package.module:function" for your own runner
    agent_script: str | None = None         # the script file for agent = "scripted"
    allowed_registries: list[str] = field(default_factory=lambda: list(DEFAULT_REGISTRIES))  # package hosts installs may use
    allowed_hosts: list[str] = field(default_factory=lambda: list(DEFAULT_HOSTS))            # hosts a command may send data to
    protected_paths: list[str] = field(default_factory=list)                                 # extra globs no agent may write
    fixture_paths: list[str] = field(default_factory=lambda: list(DEFAULT_FIXTURES))         # existing test data: read-only
    gate_inputs: list[str] = field(default_factory=lambda: list(DEFAULT_GATE_INPUTS))        # existing test setup: read-only
    app_command: str | None = None          # starts the built app for screenshots, e.g. "./init.sh serve". None skips them.
    app_url: str = "http://127.0.0.1:8000"  # where app_command serves the app. Only this machine: localhost or 127.0.0.1.
    screenshot_pages: list[str] = field(default_factory=lambda: ["/"])                     # paths under app_url to photograph
    app_start_timeout_s: int = 60           # how long the app may take to answer before the screenshots give up
    warnings: list[str] = field(default_factory=list, repr=False, compare=False)
    # Not a key of the file. A branch that no agent may write, set by code for a run whose own state is "base".
    guarded_branch: str | None = field(default=None, repr=False, compare=False)

    @classmethod
    def load(cls, repo: Path) -> "Config":
        path = Path(repo) / FILE
        if not path.exists():
            return cls()._with_env()
        try:
            raw = tomllib.loads(path.read_text())
        except tomllib.TOMLDecodeError as e:
            raise ConfigError(f"{FILE} is not valid TOML: {e}") from e
        section = raw.get("factory", {})
        if not isinstance(section, dict):
            raise ConfigError(f"{FILE}: [factory] must be a table")
        known_fields = {f.name: f for f in fields(cls) if f.name not in ("warnings", "guarded_branch")}
        known, warnings = {}, []
        if "factory" not in raw and raw:
            warnings.append(f"{FILE} has no [factory] table, so every setting uses its default")
        for key, value in section.items():
            if key not in known_fields:
                warnings.append(f"{FILE}: unknown key '{key}' is ignored")
                continue
            known[key] = _coerce(key, value, known_fields[key].type)
        cfg = cls(**known)
        cfg.warnings = warnings
        cfg._validate()
        return cfg._with_env()

    def _with_env(self) -> "Config":
        """FACTORY_AGENT and FACTORY_AGENT_SCRIPT override the file, for demos and CI smoke tests."""
        if os.environ.get("FACTORY_AGENT"):
            self.agent = os.environ["FACTORY_AGENT"]
        if os.environ.get("FACTORY_AGENT_SCRIPT"):
            self.agent_script = os.environ["FACTORY_AGENT_SCRIPT"]
        return self

    def _validate(self) -> None:
        if self.merge not in ("branch", "local"):
            raise ConfigError(f'{FILE}: merge must be "branch" or "local", not "{self.merge}"')
        if self.state not in ("base", "branch"):
            raise ConfigError(f'{FILE}: state must be "base" or "branch", not "{self.state}"')
        if self.state == "branch":
            name = self.state_branch
            parts = name.split("/")
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]*", name) or ".." in name \
                    or any(not part or part.startswith(".") or part.endswith((".", ".lock")) for part in parts):
                raise ConfigError(f"{FILE}: state_branch must be a plain branch name, not {name!r}")
            mains = {self.base_branch, "main", "master"}
            if name in mains | {"HEAD"}:
                raise ConfigError(f"{FILE}: state_branch must not be the base branch or a main branch ({name}). "
                                  "The run log needs a branch of its own.")
            if parts[0] == "factory":
                raise ConfigError(f"{FILE}: state_branch must not be factory or start with factory/. Those branches "
                                  "are the plan and the features, and each one gets a pull request.")
            # git keeps branches as files, so a branch a and a branch a/b cannot both be there
            if any(name.startswith(main + "/") or main.startswith(name + "/") for main in mains):
                raise ConfigError(f"{FILE}: state_branch = {name!r} cannot stand next to the base branch or a main "
                                  "branch: one name is the start of the other.")
            if self.merge == "local":
                raise ConfigError(f'{FILE}: state = "branch" does not go with merge = "local". A local merge writes '
                                  'to the base branch, and state = "branch" is for a base branch that takes pull '
                                  'requests only. Set merge = "branch".')
        for key in ("gate_runs", "parallel_builders", "max_features_per_run", "max_tries",
                    "builder_max_turns", "inspector_max_turns", "run_timeout_s", "gate_timeout_s"):
            if getattr(self, key) < 1:
                raise ConfigError(f"{FILE}: {key} must be 1 or more")
        for key in ("builder_budget_usd", "inspector_budget_usd", "run_budget_usd"):
            if getattr(self, key) <= 0:
                raise ConfigError(f"{FILE}: {key} must be more than 0")
        if self.loop_limit < 0 or self.loop_limit == 1:
            raise ConfigError(f"{FILE}: loop_limit must be 2 or more, or 0 to turn the loop check off")
        if self.run_budget_usd < self.feature_budget_usd:
            raise ConfigError(
                f"{FILE}: run_budget_usd is {self.run_budget_usd:.2f}, but one feature can need "
                f"{self.feature_budget_usd:.2f} (builder_budget_usd + inspector_budget_usd). "
                "Raise run_budget_usd or lower the two agent limits.")
        if self.app_start_timeout_s < 1:
            raise ConfigError(f"{FILE}: app_start_timeout_s must be 1 or more")
        if urlsplit(self.app_url).scheme != "http" or urlsplit(self.app_url).hostname not in LOCAL_HOSTS:
            raise ConfigError(f"{FILE}: app_url must be an http address on this machine (localhost or 127.0.0.1), "
                              f"not {self.app_url!r}")
        for page in self.screenshot_pages:
            if not page.startswith("/") or page.startswith("//"):
                raise ConfigError(f"{FILE}: each entry in screenshot_pages must be a path that starts with /, not {page!r}")
        if not self.test_command.strip():
            raise ConfigError(f"{FILE}: test_command is empty")

    @property
    def feature_budget_usd(self) -> float:
        """The most one feature can cost in one run: its builder and its inspector, each at its limit."""
        return self.builder_budget_usd + self.inspector_budget_usd

    @property
    def gate_files(self) -> tuple[str, ...]:
        """The files the test command names. They belong to the test setup, whatever gate_inputs says."""
        return command_files(self.test_command)

    def policy(self, role: str = "", cwd: Path | str | None = None) -> Policy:
        """The guard rules for one agent run."""
        return Policy(
            allowed_registries=self.allowed_registries,
            allowed_hosts=self.allowed_hosts,
            protected_paths=self.protected_paths,
            fixture_paths=self.fixture_paths,
            gate_inputs=self.gate_inputs,
            gate_files=self.gate_files,
            role=role,
            cwd=str(cwd) if cwd else None,
            base_ref=self.base_branch,
            remotes=(self.remote,),
            state_ref=self.state_branch if self.state == "branch" else self.guarded_branch,
        )


def _coerce(key: str, value, annotation: str):
    """Check one value against the field's type. TOML already gives typed values."""
    kind = str(annotation)
    ok = True
    if kind.startswith("list"):
        ok = isinstance(value, list) and all(isinstance(v, str) for v in value)
        want = "a list of strings"
    elif kind.startswith("bool"):
        ok = isinstance(value, bool)
        want = "true or false"
    elif kind.startswith("int"):
        ok = isinstance(value, int) and not isinstance(value, bool)
        want = "a whole number"
    elif kind.startswith("float"):
        ok = isinstance(value, (int, float)) and not isinstance(value, bool)
        value = float(value) if ok else value
        want = "a number"
    else:  # str or str | None
        ok = isinstance(value, str)
        want = "a string"
    if not ok:
        raise ConfigError(f"{FILE}: {key} must be {want}, not {value!r}")
    return value
