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

To let people sign in with their company account, set up single sign-on (below).

## Single sign-on

The app can sign people in with any OpenID Connect provider, such as Okta, Microsoft Entra ID or Google. SAML is not supported.

How it works:

- The login page shows a button for the provider above the password form.
- A person from an allowed email domain who has no account yet gets one at the first sign-in, with the default role. An admin can change the role later.
- A person who already has an account keeps their role. Their email must match, in any case.
- The provider must say that the email address is verified. If it does not, the sign-in is refused.
- The first single sign-on links the account to the provider's id for that person. A later sign-in with the same email but another id is refused. To reset the link, remove the person and add them again.
- Single sign-on works only after the admin account exists. Make it at `/setup` first.

### Set it up

1. Register the app with your provider as a web app. The redirect URI is `<address of the app>/login/sso/callback`, for example `https://factory.example.com/login/sso/callback`. The scopes are `openid email profile`.
2. Put the client secret in an environment variable on the machine that runs the factory. Never put it in `factory.toml`.
3. Add the settings to `factory.toml` in the project, and commit it:

```toml
[web.sso]
issuer = "https://example.okta.com"        # the provider's issuer URL; https is required
client_id = "0oa1b2c3d4"
client_secret_env = "FACTORY_SSO_SECRET"   # the name of the variable, not the secret
allowed_domains = ["example.com"]          # email domains that may sign in; empty means nobody
default_role = "requester"                 # for people who sign in for the first time
button_label = "Sign in with Okta"
```

4. Set `FACTORY_BASE_URL` to the address people use, so the redirect URI is right behind a proxy. Without it, the app uses the host of the request.
5. Start the app. If the variable is not set, `factory serve` stops at once and names it.

Once single sign-on works, an admin can turn password sign-in off:

```toml
[web]
password_login = false
```

The login page then shows only the single sign-on button, and a password sign-in is refused. `/setup` still works on the machine that runs the factory, so the first admin can always be made. With single sign-on on, an admin can also add a person with no password in **Settings > People**. That person can sign in only with single sign-on. The People page shows how each person signs in.

`factory serve --config path/to/factory.toml` reads the `[web]` settings from another file, for example in demo mode.

**Okta.** Create an app integration: OIDC, Web Application. Add the redirect URI as a sign-in redirect URI. The issuer is your Okta domain, such as `https://example.okta.com`, or an authorization server, such as `https://example.okta.com/oauth2/default`.

**Microsoft Entra ID.** Register an application with a Web redirect URI, and add a client secret. The issuer is `https://login.microsoftonline.com/<tenant id>/v2.0`. Entra ID does not send `email_verified`. In Token configuration, add the optional claims `email` and `xms_edov` to the ID token. The app takes `xms_edov` as proof that the email is verified.

**Google.** In Google Cloud, create an OAuth client ID of type Web application, with the redirect URI. The issuer is `https://accounts.google.com`. Set `allowed_domains` to your Google Workspace domain. Only addresses in that domain can then sign in.

### How the tokens are checked

The sign-in uses the authorization code flow with PKCE (S256), a random `state` and a random `nonce`.

- The `state` is kept in memory and in a short cookie in the browser that started the sign-in. The callback must bring the same state in the same browser. Each state works once, and for ten minutes only. A restart of the app ends the sign-ins in progress.
- The app trades the code at the token endpoint and authenticates with the client secret (`client_secret_basic` or `client_secret_post`, as the provider's discovery document allows).
- The standard library cannot check an RS256 signature, so the app does not verify the signature of the id_token. OpenID Connect Core 1.0, section 3.1.3.7, allows this when the token comes straight from the token endpoint over TLS and the client has authenticated. That is why the issuer must use https. Only an issuer on this machine may use http, for tests.
- The app still checks the id_token's `iss`, `aud`, `azp`, `exp` and `nonce`.
- It then asks the userinfo endpoint, with the access token, for the email and whether it is verified. The userinfo answer must be for the same person (`sub`) as the id_token.
- A sign-in that fails shows a plain message on the login page, never a stack trace.

## Storage and backups

The app keeps requests, plans, decisions, events and people in a database. By default this is SQLite: one file, `factory.db`, in the `--data` folder. It needs nothing to install. For a team that wants a database server, with the backups and monitoring it already runs, the app can use Postgres instead. The pages and the commands are the same on both.

### Use Postgres

1. Install the Postgres extra. It adds the `psycopg` package. Without it, a start with Postgres stops and says what to install.

```bash
pip install "claude-software-factory[postgres] @ git+https://github.com/itguruhaseeb/software-factory"
```

2. Make an empty database and a user that owns it.
3. Put the database address in an environment variable, and name that variable in `factory.toml`:

```toml
[web]
database_url_env = "FACTORY_DATABASE_URL"
```

```bash
export FACTORY_DATABASE_URL="postgresql://factory:PASSWORD@db.internal:5432/factory"
factory serve --project /path/to/your/repo
```

The address holds a password, so it never goes in the file. `database_url` in the file stops the start with a message. The app makes its tables at the first start, and adds new columns when a newer version needs them. It prints the host and database it uses, never the user or password.

`--data` is still used with Postgres. It holds the workspaces (copies of the project, screenshots and guides) and `session.key`, which signs the sign-in cookies.

### Back up

```bash
factory backup --data .factory-web --out backups/factory-2026-12-31.db                          # SQLite
factory backup --config factory.toml --out backups/factory-2026-12-31.json                      # Postgres
```

`factory backup` finds the database the way `factory serve` does: `--config`, or the `factory.toml` of `--project`, else `factory.db` in `--data`. It is safe while the app runs.

- From SQLite it writes a SQLite file, made with SQLite's own backup API. `--json` writes JSON instead.
- From Postgres it writes JSON: every row of every table, read in one transaction, so the rows agree with each other. It needs no `pg_dump`. You can still use `pg_dump` if you prefer.

The file holds every request, event and account, with the password hashes, so it is made readable by its owner only. Keep it as you keep the database. A backup does not hold the workspaces folder or `session.key`. Copy those too if you want the screenshots and guides, and if people should stay signed in after a restore.

### Restore, or move from SQLite to Postgres

```bash
factory restore --in backups/factory-2026-12-31.db --data .factory-web-new
```

`factory restore` reads either kind of backup file and writes into either kind of database. It refuses a database that already has data. `--force` replaces that data. A restore happens in one transaction: if one row fails, nothing changes. New requests and people get ids after the restored ones.

To move a team from SQLite to Postgres:

1. Stop `factory serve`.
2. `factory backup --data .factory-web --out move.db`
3. Set `database_url_env` and the variable, as above.
4. `factory restore --config factory.toml --in move.db`
5. Start `factory serve` with the same `--data` folder, so the workspaces and `session.key` stay.

The same steps, the other way round, move a team back to SQLite.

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

- Single sign-on has been tested against a provider on this machine only, not yet against a live Okta, Entra ID or Google tenant.
- Jobs run one at a time.
- A project that already has a `feature_list.json` cannot take new requests yet.
- With Postgres, the app keeps one connection, shared by all its threads. That suits one team, not many.
