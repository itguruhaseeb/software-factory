# Roadmap

The goal: a factory that a team of any size can install in minutes, connect to the tools it already uses, and trust to run without a person watching each step.

This file says what is planned and in what order. Each item links to an issue where one exists. Dates are not promises.

## Now (0.4)

- **Work with a fully protected base branch.** Keep the run log and the tries on a state branch that the factory owns, and open the plan as a pull request, so nothing but reviewed pull requests lands on the base branch.
- **Hidden tests as a gate setting.** A second test suite that no builder can read, copied in only at the gate. The eval kit shows it is the strongest check.
- **Intake from issue trackers.** `factory intake` turns labeled GitHub issues into features with done rules (#12). Linear and Jira after that.
- **Publish to PyPI** as `claude-software-factory`, and a container image on GHCR.
- **Expected test ids at the gate** (#7): fail when a test that ran before did not run this time.

## Needs a model key

The project's own CI has no model key. Everything above is built and tested without one: scripted agents drive the line, and a fake Claude Code process drives the real Agent SDK.

- **A live-model evaluation run for each release.** `python eval/run.py line --builder factory` runs the ten tasks and writes success, false acceptance, cost and time to a result file. If you have a key, run it and send the result file as a pull request. `eval/RESULTS.md` lists a run only when that run happened, with the date, the commit and who ran it.

## Next (0.5)

- **Run-scoped state** (#16): a database copy per run, swept at the start of the next run.
- **Flaky test tracking** (#26): counts per test name, one issue for the owner.
- **A spend limit for a whole day**, across runs, and cost by outcome. The limit for one run is in place (`run_budget_usd`).
- **A browser-based inspector** for web apps.
- **An example project** with its feature list, progress file and audit log from a real run (#2).
- **Status file** generated from the feature list for dashboards (#6).
- **GitLab CI and Bitbucket Pipelines** templates.
- **Outbound requests denied by default** as an option, and reading script files before they run (#27).

## Later

- A hosted dashboard for many repositories: one view of features, spend and guard blocks across teams.
- Roles and approvals: who may add features, raise budgets and change the allow lists.
- Policy packs for regulated teams (change records, evidence export for audits).
- Other agent runtimes behind the same guard and gate.

## How to move an item up

Open an issue, or add a comment to the one that exists, and say how you would use it. Real use decides the order. Pull requests are welcome: see [CONTRIBUTING.md](CONTRIBUTING.md).
