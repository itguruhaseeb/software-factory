# The web app

The web app puts the factory in front of people who never open a terminal. Someone describes what they need, the factory writes a plan, a person approves it, and agents build and test it. Everyone watches the run in the browser.

It is phase 1 of the plan to make the factory a self-hosted product. To send requests from Slack, a ticket system or meeting notes, see [integrations](integrations.md).

## Start it

```
pip install "claude-software-factory @ git+https://github.com/itguruhaseeb/software-factory"
factory serve
```

Open http://127.0.0.1:8420. With no `--project`, the app runs in demo mode: scripted agents on the sample project, no model key and no cost. Send any request to see the whole flow.

To build in your own repository:

```
factory serve --project /path/to/your/repo
```

The repository needs what `factory doctor` checks for: a `factory.toml`, a committed test command, and an `ANTHROPIC_API_KEY` for real agents. Each request gets its own copy of the repository under `--data` (default `.factory-web`), so requests never touch each other's files or your working copy.

The app listens on this machine only. Use `--host 0.0.0.0` only behind your own sign-in proxy: phase 1 has no accounts.

## What happens to a request

1. **Intake.** A title and a description in plain words, from the browser, [Slack or the JSON API](integrations.md).
2. **Plan.** The planner turns it into features, each with done rules a tester can check.
3. **Review.** A person approves the plan or rejects it, with a note. Nothing is built before approval.
4. **Build.** Builders work in parallel under the guard. The gate runs the tests and a read-only inspector checks the done rules.
5. **Fix loop.** A feature that fails goes back to a builder with the reason, up to `max_tries`.
6. **Harness report.** For each feature: what was tested, a confidence level, and the checks behind it.

## The confidence level

Each feature gets a score from 0 to 100. Every point comes from a fact the factory recorded, never from a model's opinion:

| Check | Points |
| --- | --- |
| Passed the gate and the inspector | 40 |
| Tests passed on every gate run | 10 |
| Diff check clean on the last try | 10 |
| No earlier try deleted, skipped or weakened a test | 10 |
| No guard blocks | 10 |
| Done on the first try | 10 |
| Done within two tries | 10 |

85 or more is high, 60 to 84 is medium, below 60 is low. The report lists each check next to the score.

Not in phase 1 yet: screenshots of the running app and generated user docs.

## Limits of phase 1

- No accounts or roles. Anyone who can reach the page can approve. In Slack, `SLACK_APPROVERS` limits who can.
- Jobs run one at a time.
- A project that already has a `feature_list.json` cannot take new requests yet.
