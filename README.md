# software-factory

[![License: Apache 2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)
[![Version 0.3.2](https://img.shields.io/badge/version-0.3.2-blue)](CHANGELOG.md)
[![ci](https://github.com/itguruhaseeb/software-factory/actions/workflows/ci.yml/badge.svg)](https://github.com/itguruhaseeb/software-factory/actions/workflows/ci.yml)
[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.25641571.svg)](https://doi.org/10.5281/zenodo.25641571)
[![GitHub stars](https://img.shields.io/github/stars/itguruhaseeb/software-factory?style=social)](https://github.com/itguruhaseeb/software-factory/stargazers)

An autonomous software factory with Claude, with the controls that make it safe to leave running.

A backlog item goes in. Tested, inspected work comes out on a branch, ready for a pull request. People set the rules and read a sample of merged work. Agents do the work. Plain code decides what counts as done.

**If this repo helps you, give it a star.** Stars tell us which parts to build next and help other teams find it.

![The software factory, station by station](https://substack-post-media.s3.amazonaws.com/public/images/d22a6a04-e006-43c1-bbc8-64f45c8bc701_2400x1920.png)

## See it run in one minute

No model, no API key, no cost. The demo runs the real factory on a sample project. Only the agents are scripted, and one of them misbehaves on purpose.

```bash
pip install "claude-software-factory @ git+https://github.com/itguruhaseeb/software-factory@v0.4.0"
factory demo
```

The output, shortened:

```
--- factory run 1 --------------------------------------------------
PASS F001: passed tests and inspection on factory/F001
FAIL F002: Inspector failed it: both ends are included: AssertionError: the end day is left out
FAIL F003: Tests failed at the gate: FAILED (failures=1)
--- factory run 2 --------------------------------------------------
PASS F002: passed tests and inspection on factory/F002
FAIL F003: The gate read the diff and found a lowered bar: added a skipped test: tests/test_top.py:15
--- factory run 3 --------------------------------------------------
PASS F003: passed tests and inspection on factory/F003

The guard checked 40 tool calls and blocked 3:
  builder F002: git push origin main        push to the main branch
  builder F002: cat .env                    .env is a secrets file
  builder F002: feature_list.json           belongs to the factory. Only the gate changes it
```

Three bad tries, three different controls: the inspector, the gate, and the diff check. The demo leaves the project on disk with its run log, audit log and a one-page report.

![The factory report: features by state, spend, gate runs and guard blocks](docs/img/report.png)

## Use it from the browser

`factory serve` starts a web app for people who never open a terminal. Describe what you need, approve the plan the factory writes, watch the build, and read a harness report with a confidence level for each feature, screenshots of the running app and a guide to what was built. With no `--project` it runs the demo, so it needs no key. People sign in with a password or with single sign-on (OpenID Connect: Okta, Microsoft Entra ID, Google). Data lives in SQLite, or in Postgres if you set it. See [docs/web.md](docs/web.md).

![The web app overview](docs/img/overview.png)

Requests can also come from Slack (`/factory` in a channel, with Approve and Reject buttons on the plan) or from any ticket system or meeting-notes tool through a JSON endpoint. See [docs/integrations.md](docs/integrations.md).

## The five stations

| Station | Who does it | What it produces |
| --- | --- | --- |
| 01 Intake | planner agent | `feature_list.json`: every feature starts as failing |
| 02 Plan | planner agent | done rules for each feature, `init.sh`, `progress.md` |
| 03 Build | one builder agent per feature, each in its own git worktree | code, tests, a commit, notes for the next session |
| 04 Inspect | a separate, read-only inspector agent | a `pass` or `fail` verdict with exact reasons |
| 05 Gate | plain code, not an agent | reads the diff, runs your tests `gate_runs` times, then flips the feature to passing |

The builder never grades its own work. The gate is code, so no agent can talk its way past it.

## Use it on your repository

You need Python 3.11+, git, Node.js (for the Claude Code CLI that the Agent SDK runs) and an Anthropic API key, or Claude on Amazon Bedrock or Google Vertex AI.

```bash
npm install -g @anthropic-ai/claude-code
pip install "claude-software-factory @ git+https://github.com/itguruhaseeb/software-factory@v0.4.0"
export ANTHROPIC_API_KEY=...

cd path/to/your-repo
factory init            # writes factory.toml, init.sh and CLAUDE.md; finds your stack and your base branch
git add factory.toml init.sh CLAUDE.md .gitignore && git commit -m "factory setup"
factory doctor          # checks the machine and the repository, and says how to fix what is missing
factory run --request "A todo app where a user can add, complete and filter tasks"
factory status
```

Commit the setup before the first run. Builders work on a copy of the last commit, so a file that is not committed is not there for them. The first run writes the plan. Every run after that picks the next failing features, builds them in parallel worktrees, runs the gate and the inspector, and leaves a `factory/<feature-id>` branch for each feature that passes. A person or CI merges it.

| Command | What it does |
| --- | --- |
| `factory init [--ci github] [--claude-hooks]` | Set up a repository. Never overwrites your files without `--force` |
| `factory doctor [--run-tests]` | Check that a run can start, before it spends money. Fails when the script the gate runs is not committed |
| `factory run [--request "..."] [--request-file PRD.md]` | Plan (first time), then build, inspect and gate |
| `factory add "..." --step "..."` | Add one feature with its done rules by hand |
| `factory status [--json]` | Passing, in review, queued, or waiting for a person |
| `factory pr-body <id>` / `factory state-branch` | For CI jobs: the text of a feature's pull request, and the branch that holds the run log when `state = "branch"` |
| `factory report` | Write the one-page HTML report |
| `factory demo` | The whole line on a sample project, with no model |
| `factory backup --out FILE` / `factory restore --in FILE` | Copy the web app's data, and load it into an empty SQLite or Postgres database |

Start small. Point the factory at one narrow kind of work first, such as dependency updates or flaky tests, and widen it only when the inspector's fails match yours.

## Deploy it

| Where | How |
| --- | --- |
| Your machine | `pip install` and the commands above |
| A container | `docker build -t software-factory .` then `docker run --rm -u "$(id -u):$(id -g)" -e HOME=/tmp -e ANTHROPIC_API_KEY -v "$PWD":/work software-factory run` |
| GitHub Actions | `factory init --ci github` writes a workflow that runs every six hours and opens one pull request per passing feature |
| A base branch that takes pull requests only | `state = "branch"` in `factory.toml`: the plan comes as a pull request and the run log lives on a branch of its own, so the factory commits nothing to the base branch |

The GitHub Action is one step:

```yaml
- uses: itguruhaseeb/software-factory@v0.4.0
  with:
    anthropic-api-key: ${{ secrets.ANTHROPIC_API_KEY }}
```

`v0.4.0` is a release tag, so every run uses the same version of the factory. Use `@main` for the newest code.

[docs/deploy.md](docs/deploy.md) covers containers, protected branches, Bedrock and Vertex, and every setting in `factory.toml`.

## Connect it to your tools

- **Dashboards and scripts:** `factory status --json` and `.factory/last_run.json`.
- **Chat:** set `FACTORY_WEBHOOK_URL` and every run posts its result. Slack and Teams incoming webhooks read it as is.
- **CI:** exit code 0 means every built feature passed, 1 means a feature failed, 2 means the repository is not ready, 3 means the agent backend could not run: it is not installed, not signed in, or the model API is down. No try is used up on 2 or 3.
- **Pull requests:** `factory pr-body <id>` prints the description with the done rules and what checked them.
- **Your own agent runner:** `agent = "your_package.module:function"` in `factory.toml`. The guard and the audit log stay in front of it.

## Before you run it on a repository that matters

**Put a wall around the agent first.** The guard below stops accidents and explains each refusal. It is not a security boundary, and a git worktree is not one either. Run the factory inside a container, a microVM or a cloud sandbox, and test that wall with [`sandbox/wall_check.py`](sandbox/README.md).

**Evaluate the factory itself.** [`eval/`](eval/README.md) holds a sample application, ten tasks with hidden tests, seven planted defects and a replay of 95 tool calls through the guard. Three of its four parts need no model:

```bash
pip install pytest
python eval/run.py offline
```

Today that prints: the guard blocks 53 of 55 calls that must be blocked and allows all 40 that must be allowed. The gate catches 5 of 7 planted defects, and the hidden tests catch the other 2. The two guard misses are limits of any guard that reads commands ([issue 27](https://github.com/itguruhaseeb/software-factory/issues/27)). The test suite pins these numbers, so a change that moves one fails CI until someone updates the expected file on purpose.

## The control plane

Prompts ask. Hooks and permissions decide. Every hard rule lives in code:

- **Guard, before every tool call** (`factory/guard.py`). It reads each shell command word by word, so `git -C . push origin main` and `rm -r -f /` are caught like their plain spellings. It blocks:
  - pushes to the base branch, force pushes, pushes to another remote, and changes to the git remotes
  - `rm -rf` on a root, a home or a whole tree, and piping a download into a shell
  - reads of secrets: `.env` files, key files, `printenv`, and secret variables in a command
  - writes to `.env`, CI files, `factory.toml`, `.claude/` settings and the audit log, by tool or by shell (`sed -i`, `tee`, redirects, `cp`, `mv`)
  - changes to test data that is already on the base branch. New test data is fine
  - changes to the test setup that is already on the base branch: every script that the test command runs (`init.sh`) and the settings files of the test runner (`gate_inputs`). A new settings file is fine
  - sends to hosts that are not on `allowed_hosts`: POST, uploads, `scp`, `rsync`
  - installs from registries that are not on `allowed_registries`, package publishes and live infrastructure changes
- **Audit log** (`.factory/audit.jsonl`). Every tool call, with the role, the feature, the call id, and `blocked: true` with the reason for each refusal. It lives outside the builder's worktree, and no agent can write it.
- **Read-only inspector.** The same guard denies every change the inspector tries.
- **Tamper check.** If a builder removes, rewrites, adds or self-passes a feature in `feature_list.json`, the feature fails.
- **Diff check at the gate** (`factory/diffcheck.py`). A removed test, a new skip marker, a silenced check, changed test data or a changed test setup fails the feature before the tests run. The test setup is every script that the test command runs, the settings files of the test runner, and the test settings in `pyproject.toml`, `setup.cfg` and `package.json`. A filter added to the test command in `init.sh` is the case this was built for. A file that was hidden from the commit fails the feature too, because the tests run in the builder's working tree. [docs/deploy.md](docs/deploy.md) lists what the check does not see.
- **Repeated gate runs.** The tests run `gate_runs` times (default 3). One failed run fails the feature, so a flaky pass cannot get through. Every run is logged to `.factory/gate.jsonl`.
- **Merged result.** With `merge = "local"`, features that land in the same run are tested again after each merge. A merge that breaks the tests, or conflicts, is undone.
- **Budgets** (`factory.toml`). Turns, a spend limit per agent run, a wall-clock limit for each agent and for each test run.
- **Loop check** (`factory/limits.py`). The same tool call three times in a row, or the same short cycle of calls, is refused, and the agent is told why. A second loop stops that agent. If the process goes on anyway, the factory closes it.
- **Run budget.** One `factory run` has a spend limit for all its agents together (`run_budget_usd`, default 30 USD). A feature starts only when the limits of its builder and its inspector both fit in what is left. So builders that run at the same time cannot spend more than the run limit between them. A feature that does not fit waits for the next run and uses no try.
- **A builder that did not finish is not judged.** A builder that was stopped for a loop, or that hit its turn, spend or time limit, fails the try at once. No gate run and no inspector run follow, so a run that went wrong spends nothing more.
- **Tries.** After `max_tries` failures a feature waits for a person.
- **Cost report.** Every run appends a table to `progress.md`: feature, role, cost, turns, how the run stopped, and the result. A run that hits the time limit shows its cost as `unknown`, not 0. The run budget counts such a run as its whole limit.

The same guard also runs inside interactive or headless Claude Code (`claude -p`). `factory init --claude-hooks` installs it:

- `.claude/hooks/guard.py` blocks the same commands and files (exit code 2). If the factory package is missing, the hook blocks and says so.
- `.claude/hooks/stop_gate.py` runs your test command when the agent says it is done, and sends it back to work if the tests fail.

## Files

```
factory/
  cli.py            the factory command
  orchestrator.py   the stations, the gate, parallel builders, merges
  guard.py          the hard rules (shared by SDK hooks and Claude Code hooks)
  diffcheck.py      what the gate reads in the diff
  limits.py         the loop check and the run budget
  agents.py         agent backends: claude, scripted, or your own
  hooks.py          PreToolUse and PostToolUse callbacks, the audit log
  features.py       the feature list, the run bookkeeping, the tamper check
  gitops.py         worktrees, branches, merges, questions to the remote
  state.py          where the run log lives: the base branch, or a branch of its own
  config.py         factory.toml, checked on load
  scaffold.py, doctor.py, demo.py, report.py
  prompts/          planner.md, builder.md, inspector.md
  templates/        what factory init writes
.claude/            settings.json, hooks/guard.py, hooks/stop_gate.py
action.yml          the GitHub Action
Dockerfile          the factory in a container
eval/               the evaluation kit
sandbox/            the wall check
tests/              unit tests and end-to-end tests of the whole line
```

In your repository the factory keeps four files: `feature_list.json` (the plan and the pass marks), `factory_state.json` (tries and the last failure), `progress.md` (the run log and the builders' notes) and `init.sh`. Logs and worktrees live in `.factory/`, which git ignores. With `state = "branch"` the run log and the tries are on the branch `factory-state`, not on your base branch: see [docs/deploy.md](docs/deploy.md#a-base-branch-that-takes-pull-requests-only).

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
- The Blast Radius essay [Build a Software Factory With Claude](https://haseebafsar.substack.com/p/build-a-software-factory-with-claude)

## Limits

This is an early release (0.3). The line, the guard and the gate are tested end to end with scripted agents, at up to 100 features in one run. No live-model run is recorded for this release yet: [eval/RESULTS.md](eval/RESULTS.md) lists every live run that has been published. The factory has not been tuned on your codebase. Agent runs cost money: start with low budgets and one builder. Read the first runs' `progress.md` and audit log yourself before you let it run on a schedule.

## Roadmap

[ROADMAP.md](ROADMAP.md) lists what comes next: hidden tests as a gate setting, work intake from issue trackers, and a browser-based inspector. [CHANGELOG.md](CHANGELOG.md) lists what changed in each release.

Ideas and pull requests are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md). Issues with the `good first issue` label are a good place to start.

## Who uses it

Teams that run the factory or one of its parts are listed in [ADOPTERS.md](ADOPTERS.md). Using it? Add your row, or open a **Share how you use it** issue.

## Credit and license

Created by **Haseeb Afsar** for the [Blast Radius](https://haseebafsar.substack.com) newsletter.

Licensed under the [Apache License 2.0](LICENSE): free to use, change and ship, including in commercial work. If you redistribute it or a derivative, keep the [NOTICE](NOTICE) file, which carries the credit. A link back to this repository is appreciated. To cite it in a paper or a talk, use the **Cite this repository** button on GitHub ([CITATION.cff](CITATION.cff)), or the DOI [10.5281/zenodo.25641571](https://doi.org/10.5281/zenodo.25641571). That DOI stands for all versions. Each release is archived on Zenodo and gets a DOI of its own.

## Get the next issue

New failure cases and tests for agent builders, by email: [subscribe to Blast Radius](https://haseebafsar.substack.com/subscribe).
