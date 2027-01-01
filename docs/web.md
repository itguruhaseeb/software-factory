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

The app listens on this machine only. To open it to your team, first turn on sign-in (below), then use `--host 0.0.0.0` behind a proxy that serves HTTPS.

## People and sign-in

Until the first account exists, the app is open to anyone who can reach it, and every page says so. To turn on sign-in, open `/setup` on the machine that runs the factory and create the admin account. That page works only from this machine, so nobody else can claim it first.

After that, every page needs a signed-in person. The admin adds the rest of the team in **Settings > People**:

| Role | Can |
|---|---|
| Requester | Send requests and follow every request, plan and report. |
| Approver | Also approve or reject plans. Nothing is built without this. |
| Admin | Also add people, set roles and passwords. |

The name on a request and on a decision comes from the account, not from the form. Slack keeps its own list of approvers (`SLACK_APPROVERS`) and the JSON API keeps its token.

How it is kept safe:

- Passwords are stored as PBKDF2-SHA256 hashes (310,000 rounds), at least 10 characters.
- A session is an HttpOnly, SameSite=Lax cookie, signed with a key in the data folder (`session.key`, readable by its owner only). It lasts 7 days. It is marked Secure when `FACTORY_BASE_URL` starts with `https://` or the proxy sends `X-Forwarded-Proto: https`.
- A change of role or password, or removing a person, ends that person's sessions at once.
- Five wrong passwords for one email lock it for five minutes.
- A form post must come from a page of the app (its `Origin` or `Referer` must match the host), so another site cannot send one in a signed-in person's name.
- There must always be at least one admin.

![Settings > People](img/people.png)

Single sign-on (SAML or OIDC) is next on the plan.

## The pages

![The overview: plans waiting for review, work in progress, finished requests with their confidence, and the guard's count](img/overview.png)

- **Overview.** What waits for your review, what is building, what finished this week, and the average confidence. A first-run checklist until the setup is done.
- **Requests.** Every request with its stage, progress and confidence, filtered by waiting for review, in progress, done, needs attention or rejected.
- **New request.** Pick what you have (an idea, a ticket, meeting notes), describe it in plain words, and send it.
- **Request page.** A stepper from request to report, the plan with its done rules, Approve and Reject, the build and fix loop round by round, the harness report with a confidence ring per feature, screenshots and the guide.
- **Agents.** Which agents are running on which request, what each one did last, and every action the guard stopped, with the reason.
- **Integrations.** The Slack and JSON endpoints, whether each is on, and how to turn it on.
- **Get started.** Eight setup steps and how the factory works.
- **Settings.** What `factory.toml` says, where the app keeps its data, and **People**, where an admin adds the team and sets roles.

![A plan waiting for review](img/plan-review.png)

![A finished request: the fix loop, the harness report and the screenshots](img/request-done.png)

## What happens to a request

1. **Intake.** A title and a description in plain words, from the browser, [Slack or the JSON API](integrations.md).
2. **Plan.** The planner turns it into features, each with done rules a tester can check.
3. **Review.** A person approves the plan or rejects it, with a note. Nothing is built before approval.
4. **Build.** Builders work in parallel under the guard. The gate runs the tests and a read-only inspector checks the done rules.
5. **Fix loop.** A feature that fails goes back to a builder with the reason, up to `max_tries`.
6. **Harness report.** For each feature: what was tested, a confidence level, and the checks behind it.
7. **Screenshots and guide.** The harness starts the built app, photographs its pages, and writes a guide to what was built.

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

## Screenshots and the guide

After the build, the harness starts the app and opens each page in a headless browser. Set it up in `factory.toml`:

```toml
[factory]
app_command = "./init.sh serve"          # starts the built app in the workspace
app_url = "http://127.0.0.1:8000"        # where it answers; this machine only
screenshot_pages = ["/", "/reports"]     # one picture per path
```

The machine needs Chrome, Chromium or Edge, or a command in `FACTORY_BROWSER`. `FACTORY_BROWSER=off` turns screenshots off. With no `app_command` or no browser, the report says why there are no pictures. The app is stopped after the last picture, and what it printed is in `.factory/evidence/app.log`.

The guide is written from the plan, the test runs and the screenshots. For each feature it lists the done rules as "how to check it", what the factory checked, the confidence level, and what is still open. No model writes it, so every line traces to a record. Read it on the request page, or as `.factory/evidence/GUIDE.md`.

Without the web app, `factory evidence` does the same in any workspace. `factory demo` does it for the sample project, which has a one-page app on port 8765.

## Limits today

- Sign-in is by email and password only. Single sign-on is next.
- Jobs run one at a time.
- A project that already has a `feature_list.json` cannot take new requests yet.
- Data lives in SQLite on one machine. Postgres comes later.
