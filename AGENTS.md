# Guide for coding agents that work on this repository

This file is for any AI agent, and any person who drives one, that changes software-factory itself. `factory/templates/CLAUDE.md` is a different file: it is the template that `factory init` writes into other repositories.

## Before you change anything

1. Start from a fresh clone or `git pull`. Do not work from an old copy: release 0.3.0 moved and rewrote most files.
2. Read `CHANGELOG.md` (what exists) and `ROADMAP.md` (what is planned, in order).
3. Run the checks. All three must pass before and after your change:

```bash
pip install -e ".[test]"
python -m pytest -q          # about 220 tests, a few minutes, no model needed
python eval/run.py offline   # must end with: every result matches eval/expected_offline.json
factory demo --clean         # must end with three features passing
```

## Which issues you may take

- Leave an issue alone if it has the `claimed` label, has an assignee, or has a comment that offers it to a person. Outside contributors come first on those.
- Do not open a pull request, push a branch or post a patch for such an issue, even if you can fix it. Pick another issue.
- Issues with the `good first issue` label are kept for people who are new to the project. Take one only when the maintainer asks you to.

## How to deliver a change

- Work on a branch and open a pull request. Never push to `main`, and never replace single files on `main` through an API: CI runs on pull requests, and it is the only proof that the whole line still works.
- Merge only when every required check is green: tests on three Python versions, package, action, docker, `dco` and `cla/signed`.
- One topic per pull request. Fill in the pull request template.
- Add a line to `CHANGELOG.md` under `## [Unreleased]`. The version number and a new version heading change only in a release pull request that the maintainer asked for. After the release is published, a second pull request moves the release tag in `README.md`, `docs/deploy.md` and `factory/templates/factory.yml`, because a tag must exist before the docs name it. A test keeps the three the same. Keep `README.md` and `docs/deploy.md` in step with any change to a command, a setting, a hook or a station.

## Rules of the code

- Hard rules live in code (`factory/guard.py`, `factory/diffcheck.py`, `factory/limits.py`, `factory/orchestrator.py`), never in prompts.
- There is no model key in CI and none is needed. Test the Claude path with the fake process in `tests/fake_claude.py` (see `tests/test_claude_backend.py`): the real SDK runs, only the far end of its pipe is replaced. When a test must prove that a process is really ended, use `tests/fake_cli.py`: the SDK starts it as a real child process.
- A change to the line needs an end-to-end case in `tests/test_e2e.py`. The scripted agent backend (`agent = "scripted"`) makes that a few lines: see the helpers at the top of that file.
- A change to the guard needs both sides: a call that is now blocked and a call that must still be allowed, in `tests/test_guard.py`. Add the case to `eval/guard_replay.jsonl` when it shows a new kind of call.
- If a number in the offline eval moves, run `python eval/run.py offline --update`, and update the numbers in `README.md`, `eval/README.md` and `eval/RESULTS.md`. Say why in the pull request.
- Never weaken a test, the guard or the gate to make a change pass.
- `.claude/hooks/` and `factory/templates/claude/` must stay identical. A test checks it.
- Publish numbers only from runs you made. No live-model result goes into `eval/RESULTS.md` unless that run happened.

## Writing

Plain English. Short sentences, one idea in each. No marketing words. Do not use long dashes.

## What needs the maintainer

Release tags, GitHub releases, PyPI, repository settings, and any post outside this repository. Prepare the text or the file, and ask.
