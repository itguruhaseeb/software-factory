# Contributing

Thanks for helping. Small, focused pull requests are the fastest to merge.

## Set up

```bash
git clone https://github.com/itguruhaseeb/software-factory
cd software-factory
pip install -e ".[test]"
python -m pytest -q          # unit tests and end-to-end tests, about one minute, no model needed
python eval/run.py offline   # the guard replay, the task set and the planted defects
factory demo                 # the whole line on a sample project
```

## Before your first pull request

Two checks run on every pull request. A pull request merges only when both are green.

1. **Contributor agreement (`cla/signed`).** Read [CLA.md](CLA.md). On your first pull request, a bot asks you to sign: post the line it shows as a comment. You sign once, and it covers all your later contributions. You keep the copyright in your work. The agreement lets the project use and relicense it.
2. **Sign-off on every commit (`dco`).** Each commit carries a `Signed-off-by: Your Name <your@email>` line for the email the commit is made with. It certifies the [Developer Certificate of Origin](DCO). Add it with `git commit -s`. To fix commits you already made: `git rebase --signoff main`, then push again.

The commit email must be linked to your GitHub account, so the check can tell who wrote each commit.

## Rules of the project

1. Open an issue first for anything larger than a bug fix, so we agree on the shape.
2. Hard rules live in code (`factory/guard.py`, `factory/diffcheck.py`, `factory/limits.py`, the orchestrator), not in prompts.
3. Add or update a test in `tests/` for every change. A change to the line needs an end-to-end case in `tests/test_e2e.py`: the scripted agent backend makes that a few lines. A change to how the factory talks to the Claude Agent SDK needs a case in `tests/test_claude_backend.py`, which runs the real SDK against a fake process and needs no key.
4. A change to the guard needs both sides: a call that is now blocked and a call that must still be allowed. Add them to `tests/test_guard.py`, and to `eval/guard_replay.jsonl` when they show a new kind of call.
5. If a number in the offline eval moves, run `python eval/run.py offline --update` and say why in the pull request.
6. Keep the README, `docs/deploy.md` and `CHANGELOG.md` in sync with any change to a station, a hook, a command or a setting.
7. Write plain English: short sentences, one idea in each.

## Claim an issue

Comment on the issue to say you want it, and the maintainer adds the `claimed` label. If you stop, say so, and the label comes off. An issue with no activity for two weeks goes back to the pool.

## Good places to start

- Issues with the [`good first issue`](https://github.com/itguruhaseeb/software-factory/labels/good%20first%20issue) label. Each one says what is wanted and when it is done.
- The web app (`factory/web/`): pages, styles and routes, with no agent code. Try it with `factory serve`, which runs a demo with no model key.
- A guard miss you found: open a **Guard miss** issue, or send the replay case and the fix together.
- A stack that `factory init` does not find yet (`factory/scaffold.py`).
- A skip marker or a test naming style that the diff check does not know yet (`factory/diffcheck.py`).

## Review

Every pull request is tested on a clean checkout: the test suite, the offline eval and the demo. Expect questions about the failing case, not about style.

By contributing, you agree to the [contributor agreement](CLA.md). The project is distributed under the Apache License 2.0.
