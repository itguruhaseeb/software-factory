"""factory init: set up a repository for the factory in one command."""
from __future__ import annotations

import json
import re
from importlib import resources
from pathlib import Path

from . import gitops as G

# (marker file, name, setup, test, dev)
STACKS = [
    ("package.json", "Node.js", "npm install", "npm test", "npm run dev"),
    ("pyproject.toml", "Python", "python -m pip install --quiet -e . pytest", "python -m pytest -q", 'echo "start the app here"'),
    ("requirements.txt", "Python", "python -m pip install --quiet -r requirements.txt pytest", "python -m pytest -q", 'echo "start the app here"'),
    ("setup.py", "Python", "python -m pip install --quiet -e . pytest", "python -m pytest -q", 'echo "start the app here"'),
    ("go.mod", "Go", "go mod download", "go test ./...", "go run ."),
    ("Cargo.toml", "Rust", "cargo fetch", "cargo test", "cargo run"),
    ("pom.xml", "Java (Maven)", "mvn -q -B -DskipTests package", "mvn -q -B test", 'echo "start the app here"'),
    ("build.gradle", "Java (Gradle)", "./gradlew --quiet assemble", "./gradlew --quiet test", "./gradlew run"),
    ("build.gradle.kts", "Kotlin (Gradle)", "./gradlew --quiet assemble", "./gradlew --quiet test", "./gradlew run"),
    ("Gemfile", "Ruby", "bundle install --quiet", "bundle exec rake test", 'echo "start the app here"'),
]


def template(name: str) -> str:
    return resources.files("factory.templates").joinpath(name).read_text()


def detect_stack(repo: Path) -> tuple[str, str, str, str] | None:
    for marker, name, setup, test, dev in STACKS:
        if not (repo / marker).exists():
            continue
        if marker == "package.json":
            try:
                scripts = json.loads((repo / marker).read_text()).get("scripts", {})
            except (json.JSONDecodeError, OSError):
                scripts = {}
            if (repo / "package-lock.json").exists():
                setup = "npm ci"
            if "test" not in scripts:
                continue
            dev = "npm run dev" if "dev" in scripts else "npm start" if "start" in scripts else 'echo "start the app here"'
        return name, setup, test, dev
    if (repo / "Makefile").exists() and re.search(r"^test:", (repo / "Makefile").read_text(), re.M):
        return "Make", "true", "make test", 'echo "start the app here"'
    return None


def init_sh(stack: tuple[str, str, str, str] | None) -> str:
    if stack is None:
        return template("init.sh")
    name, setup, test, dev = stack
    return f"""#!/usr/bin/env bash
# One entry point for every agent and every person. Detected stack: {name}. Adjust the three commands.
set -euo pipefail
case "${{1:-test}}" in
  setup) {setup} ;;
  test)  {test} ;;   # the gate: must exit 0 only when every test passes
  dev)   {dev} ;;
  *) echo "usage: ./init.sh setup|test|dev"; exit 2 ;;
esac
"""


def init(repo: Path, ci: str = "none", claude_hooks: bool = False, force: bool = False) -> int:
    repo = repo.resolve()
    if not repo.is_dir():
        print(f"error: {repo} is not a folder")
        return 2
    is_git = G.is_repo(repo)
    branch = (G.current_branch(repo) if is_git else "") or "main"
    stack = detect_stack(repo)

    toml = template("factory.toml").replace('base_branch = "main"', f'base_branch = "{branch}"')
    files: list[tuple[str, str, bool]] = [
        ("factory.toml", toml, False),
        ("init.sh", init_sh(stack), True),
        ("CLAUDE.md", template("CLAUDE.md"), False),
    ]
    if ci == "github":
        files.append((".github/workflows/factory.yml", template("factory.yml"), False))
    if claude_hooks:
        files += [
            (".claude/settings.json", template("claude/settings.json"), False),
            (".claude/hooks/guard.py", template("claude/hooks/guard.py"), True),
            (".claude/hooks/stop_gate.py", template("claude/hooks/stop_gate.py"), True),
        ]

    for rel, content, executable in files:
        path = repo / rel
        if path.exists() and not force:
            print(f"  kept     {rel} (already there; use --force to replace it)")
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        if executable:
            path.chmod(0o755)
        print(f"  wrote    {rel}")

    ignore = repo / ".gitignore"
    lines = ignore.read_text().splitlines() if ignore.exists() else []
    if ".factory/" not in lines:
        ignore.write_text("\n".join(lines + [".factory/"]) + "\n")
        print("  updated  .gitignore (.factory/ holds worktrees and logs)")

    print()
    if not is_git:
        print(f"This folder is not a git repository yet. Run: git init -b {branch}")
    if stack:
        print(f"Detected {stack[0]}. The gate runs `./init.sh test`, which runs `{stack[2]}`.")
    else:
        print("No known stack found. Open init.sh and fill in the setup, test and dev commands.")
    print("Next:")
    print("  1. Read factory.toml and init.sh, then commit the setup. Builders work on a copy of the last commit:")
    print(f"       git add {' '.join(rel for rel, _, _ in files)} .gitignore && git commit -m \"factory setup\"")
    print("  2. factory doctor")
    print('  3. factory run --request "what to build"')
    if ci == "github":
        print("  4. Add the ANTHROPIC_API_KEY secret in the repository settings, and protect your base branch.")
    return 0
