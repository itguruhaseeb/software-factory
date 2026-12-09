# software-factory

[![License: Apache 2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)
[![GitHub stars](https://img.shields.io/github/stars/itguruhaseeb/software-factory?style=social)](https://github.com/itguruhaseeb/software-factory/stargazers)

A starter kit for an autonomous software factory with Claude.

A backlog item goes in. Tested, inspected work comes out on a branch, ready for a pull request. People set the rules and read a sample of merged work.

**If this repo helps you, give it a star.** Stars tell us which parts to build next and help other teams find it.

This repository is the working code for the Blast Radius essay [Build a Software Factory With Claude](https://haseebafsar.substack.com/p/build-a-software-factory-with-claude).

![The software factory, station by station](https://substack-post-media.s3.amazonaws.com/public/images/d22a6a04-e006-43c1-bbc8-64f45c8bc701_2400x1920.png)

## The five stations

| Station | Who does it | What it produces |
| --- | --- | --- |
| 01 Intake | planner agent | `feature_list.json`: every feature starts as failing |
| 02 Plan | planner agent | done rules for each feature, `init.sh`, `progress.md` |
| 03 Build | one builder agent per feature, each in its own git worktree | code, tests, a commit, a progress note |
| 04 Inspect | a separate, read-only inspector agent | a `pass` or `fail` verdict with exact reasons |
| 05 Gate | plain code, not an agent | runs your test command, then flips the feature to passing |

The builder never grades its own work. The gate is code, so no agent can talk its way past it.

## Quick start

You need Python 3.11+, git, Node.js (for the Claude Code CLI that the Agent SDK runs) and an Anthropic API key.

```bash
npm install -g @anthropic-ai/claude-code
pip install "software-factory @ git+https://github.com/itguruhaseeb/software-factory"
export ANTHROPIC_API_KEY=...

cd path/to/your-repo                  # a git repo with a main branch
git clone https://github.com/itguruhaseeb/software-factory /tmp/software-factory
cp /tmp/software-factory/templates/factory.toml .
python -m factory run --request "A todo app where a user can add, complete and filter tasks"
python -m factory status
```

The first run writes the plan (`feature_list.json`, `init.sh`, `progress.md`). Every run after that picks the next failing features, builds them in parallel worktrees, runs the gate, runs the inspector, and leaves a `factory/<feature-id>` branch for each feature that passes.

Start small. Point the factory at one narrow kind of work first, such as dependency updates or flaky tests, and widen it only when the inspector's fails match yours.

## The control plane

Prompts ask. Hooks and permissions decide. Every hard rule lives in code:

- **PreToolUse** (`factory/guard.py`): blocks pushes to main, force pushes, `rm -rf` on a root or home, piping a download into a shell, package installs from registries not on the `allowed_registries` list, live infrastructure changes, production secrets, and writes to `.env`, CI files, `factory.toml` and `.claude/` settings.
- **PostToolUse** (`factory/hooks.py`): writes every tool call to `.factory/audit.jsonl` with the role, feature, file and command.
- **Read-only inspector**: the same guard denies every write the inspector tries.
- **Tamper check**: if a builder removes, rewrites or self-passes a feature in `feature_list.json`, the run fails.
- **Budgets** (`factory.toml`): turns, a spend limit per agent run (`max_budget_usd` in the Agent SDK), and a wall-clock timeout. At the limit the agent stops and the run reports it.
- **Tries**: after `max_tries` failures a feature waits for a person.

The same rules also run inside interactive or headless Claude Code (`claude -p`), through `.claude/settings.json`:

- `.claude/hooks/guard.py` blocks the same commands and files (exit code 2).
- `.claude/hooks/stop_gate.py` runs your test command when the agent says it is done, and sends it back to work if the tests fail.

## Run it on a schedule

Copy `templates/factory.yml` into your repository as `.github/workflows/factory.yml`. It runs the factory every six hours and opens one pull request per passing feature. Add the `ANTHROPIC_API_KEY` secret, and protect `main` with required checks, so a person or CI merges and never the agent.

## Files

```
factory/
  orchestrator.py   the stations, the gate, parallel builders
  guard.py          the hard rules (shared by SDK hooks and Claude Code hooks)
  hooks.py          Agent SDK PreToolUse / PostToolUse callbacks
  features.py       feature list load, save, next failing, tamper check
  gitops.py         worktrees and branches
  config.py         factory.toml
  prompts/          planner.md, builder.md, inspector.md
.claude/            settings.json, hooks/guard.py, hooks/stop_gate.py
templates/          factory.toml, factory.yml (CI), feature_list.example.json, CLAUDE.md, init.sh
tests/              unit tests for the guard, the feature list and the gate
```

## Score your factory

1. **Spec.** Every task has written done rules before code starts.
2. **Memory.** Each run reads the progress file and the git log first.
3. **Isolation.** Each builder works on one task in its own worktree.
4. **Inspector.** A separate agent tests the running app.
5. **Gate.** Merge needs checks that no agent can skip.
6. **Budget.** Every run has a token, time and retry limit.

Six yes: a factory. Four or five: a workshop. Three or fewer: a demo.

## What the design is based on

- Anthropic, [Building effective agents](https://www.anthropic.com/research/building-effective-agents) (Dec 2024)
- Anthropic, [Effective harnesses for long-running agents](https://www.anthropic.com/engineering/effective-harnesses-for-long-running-agents) (Nov 2025): the feature list, the progress file, `init.sh`
- Anthropic, [Harness design for long-running application development](https://www.anthropic.com/engineering/harness-design-long-running-apps) (Mar 2026): planner, generator and a separate evaluator
- Claude blog, [A harness for every task: dynamic workflows in Claude Code](https://claude.com/blog/a-harness-for-every-task-dynamic-workflows-in-claude-code) (Jun 2026): worktree isolation, adversarial verification, quarantine
- [Claude Agent SDK hooks](https://code.claude.com/docs/en/agent-sdk/hooks)

## Limits

This is a starter kit, not a product. It has not been tuned on your codebase. Agent runs cost money: start with low budgets and one builder. Read the first runs' `progress.md` and audit log yourself before you let it run on a schedule.

## Roadmap

- An example project that runs end to end, with its feature list, progress file and audit log.
- A cost report per run in `progress.md`.
- A browser-based inspector for web apps.

Ideas and pull requests are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md).

## Credit and license

Created by **Haseeb Afsar** for the [Blast Radius](https://haseebafsar.substack.com) newsletter.

Licensed under the [Apache License 2.0](LICENSE): free to use, change and ship, including in commercial work. If you redistribute it or a derivative, keep the [NOTICE](NOTICE) file, which carries the credit. A link back to this repository is appreciated. To cite it in a paper or a talk, use the **Cite this repository** button on GitHub ([CITATION.cff](CITATION.cff)).

## Get the next issue

New failure cases and tests for agent builders, by email: [subscribe to Blast Radius](https://haseebafsar.substack.com/subscribe).
