# Changelog

All notable changes to this project are listed here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Versions follow [Semantic Versioning](https://semver.org/). Before 1.0, a minor version may change behavior.

## [Unreleased]

### Added

- **The factory works on a base branch that takes pull requests only.** Set `state = "branch"` in `factory.toml`. The run log and the tries then live on a branch that the factory owns (`state_branch`, default `factory-state`). The factory commits to it with nothing checked out, so the working tree and the base branch are not touched. A run with a request writes the plan on `factory/plan` and stops. `factory pr-body plan` prints its pull request, with every feature and its done rules, and nothing is built until a person merges it. A run asks the remote for the state branch and the `factory/*` branches, so the tries are right in a fresh clone and a feature with an open pull request is left alone in a shallow clone. A remote that does not answer stops the run with exit code 2 before any agent is paid. The GitHub Action pushes the state branch in this mode, and its last step fails when that push is refused. `factory state-branch` prints the branch name for other CI systems, and `factory doctor` asks the remote the same question as a run. The guard refuses a git command that could move, delete or check out the state branch, when the command names the branch or reaches it with a star in a refspec. Reading the branch stays allowed. A repository that ran with `state = "base"` keeps its run log and its tries. `merge = "local"` is refused in this mode. The default, `state = "base"`, behaves as before ([#33](https://github.com/itguruhaseeb/software-factory/issues/33)). The offline eval replays 95 tool calls: the guard blocks 53 of 55 and allows 40 of 40. See `docs/deploy.md`.
- Postgres storage for the web app, as an option. SQLite stays the default and needs nothing new. Set `[web] database_url_env` to the name of an environment variable that holds a `postgresql://` address, and install the `postgres` extra (`psycopg`). The address never goes in the file, and the app never prints its user or password. `factory backup --out FILE` writes a consistent copy of the data: a SQLite file from SQLite, or JSON from Postgres, with no `pg_dump`. `factory restore --in FILE` loads either kind into an empty database of either kind, so a team can move from SQLite to Postgres. It refuses a database with data unless `--force`, and a failed restore changes nothing. A new CI job, `postgres`, runs the storage tests on Postgres 16. See `docs/web.md`.
- Single sign-on in the web app, with any OpenID Connect provider, such as Okta, Microsoft Entra ID or Google. It uses the authorization code flow with PKCE, `state` and `nonce`, and gets the person's email from the userinfo endpoint. A new person from an allowed email domain gets an account with the default role. A person who already has an account keeps their role. An unverified email is refused. Set it in `[web.sso]` in `factory.toml`; the client secret comes from an environment variable, and a missing one stops `factory serve` with a clear message. `[web] password_login = false` turns password sign-in off. The People page shows how each person signs in. Standard library only. See `docs/web.md`.

### Changed

- The README, the deploy guide and the workflow template point at the release tag `v0.4.0`.
- `CONTRIBUTING.md` says how to claim an issue, and `AGENTS.md` tells coding agents to leave claimed issues and good first issues to people.
- Agents that work on this repository may push their own branches. The repository's `.claude/settings.json` no longer denies `git push`; the guard still refuses pushes to main, force pushes and branch deletes, and GitHub protects main. The settings that `factory init` installs in your project keep the deny.

## [0.4.0] - 2026-12-31

The factory becomes a self-hosted product: a web app with sign-in and roles, requests from Slack, tickets and meeting notes, and a harness report with screenshots and a guide.

### Added

- Sign-in and roles in the web app. The first account is made at `/setup`, from the machine that runs the factory only. After that every page needs a signed-in person. Requesters send and follow requests, approvers also approve or reject plans, and admins also manage people. Passwords are PBKDF2 hashes, sessions are signed cookies that end when a role or password changes, five wrong passwords lock an email for five minutes, and a form post must come from a page of the app. Until the first account exists the app stays open, as before, and says so on every page. See `docs/web.md`.
- A full web app in place of the single page. A sidebar leads to an overview, a list of requests with filters, a new-request form for an idea, a ticket or meeting notes, a request page with a stepper, plan review, the build and fix loop round by round and a confidence ring per feature, a live view of the agents and of every action the guard stopped, integrations, a first-run checklist and settings. It still needs no JavaScript framework and no packages. See `docs/web.md`.
- Screenshots and a guide in the harness report. After the build, the harness starts the app (`app_command`), photographs each page in `screenshot_pages` with a headless Chrome, Chromium or Edge, and stops it. It then writes a guide to what was built from the plan, the test runs and the screenshots: done rules, what was checked, confidence and what is still open. No model writes the guide. Both show on the request page in the web app, and `factory evidence` makes them from the command line. `app_url` must be on this machine. See `docs/web.md`.
- A contributor agreement and a sign-off on every commit. Each new contributor signs `CLA.md` once, by a comment on their first pull request, and every commit carries a `Signed-off-by:` line (`DCO`). Two checks, `cla/signed` and `dco`, gate every pull request. See `CONTRIBUTING.md`.
- Requests from Slack and from a JSON endpoint. `/factory` in a channel sends a request, the plan comes back with Approve and Reject buttons, and the result is posted in the same thread. `SLACK_APPROVERS` limits who can decide. `POST /api/requests` with a bearer token takes requests from ticket systems, meeting-notes tools and scripts. Both are off until configured. See `docs/integrations.md`.
- `factory serve`: a web app for people who do not use a terminal. Send a request in plain words, review and approve the plan, watch the build, and read a harness report with a confidence level for each feature. Demo mode needs no model key. Standard library only. See `docs/web.md`.

### Changed

- The README, the deploy guide and the workflow template point at the release tag `v0.3.2`.
- The `cla` check now runs when a pull request's `dco` run finishes (`workflow_run`), not on `pull_request_target`, which GitHub blocks on public repositories by default. It still runs from the default branch and never runs code from the pull request. A pull request from a fork is found by its branch, and only if its head is the commit that was checked.
- The `dco` and `cla` checks now run in two separate workflows. Before, each pull request also got a skipped copy of each check, which a required-check rule could read as a pass.

### Fixed

- **The harness could wait forever for its screenshots.** A browser that left helper processes behind held the output pipe open, so the timeout never fired and the request stayed in Building. The browser now writes to a file, runs in its own process group, and the whole group is stopped after 60 seconds.
- **The guard let `git push origin HEAD:heads/main` through.** Git reads `heads/main` as `refs/heads/main`, so the push moved main. The push check now strips both prefixes ([#54](https://github.com/itguruhaseeb/software-factory/issues/54)). The offline eval replays 93 tool calls: the guard blocks 52 of 54 and allows 39 of 39.

## [0.3.2] - 2026-12-26

- The guard now reads a command that comes right after a closing bracket, as in `x=$(pwd); git push origin main` ([#43](https://github.com/itguruhaseeb/software-factory/issues/43)).
- The guard reads a file by its place in the agent's working tree. The Claude Code CLI names every file by its full path, and worktrees live under `.factory/`, so before this fix every write a builder made through the SDK was refused as a factory file. A path that climbs out of the tree, such as `../../audit.jsonl`, is still refused ([#42](https://github.com/itguruhaseeb/software-factory/issues/42)). The test double for the CLI now sends full paths, as the real CLI does.
- The offline eval replays 83 tool calls, three of them from inside a worktree; the guard blocks 46 of 48 and allows 35 of 35.
- Every release is now archived on Zenodo with a DOI. The README badge and `CITATION.cff` carry the DOI that stands for all versions: `10.5281/zenodo.25641571`.
- The README, the deploy guide and the workflow template point at the release tag `v0.3.1`.

The `v0.3.2` tag was made after three more pull requests ([#47](https://github.com/itguruhaseeb/software-factory/pull/47), [#49](https://github.com/itguruhaseeb/software-factory/pull/49), [#50](https://github.com/itguruhaseeb/software-factory/pull/50)) were merged, so it also carries these changes:

### Fixed

- **A builder that repeated one call was not stopped.** It ran until it reached its turn limit or its spend limit. With three builders at the same time, three loops ran side by side. The new loop check sees every tool call an agent asks for. The same call, or the same cycle of up to four calls, `loop_limit` times in a row (default 3) is refused, and the agent is told why. A second loop in the same run stops the agent. In a test with scripted agents, three builders that each repeat one call 40 times made 120 calls before the fix and make 12 now. The script prices a full builder run at 5.00 USD, so the run total falls from 15.00 to 1.50. No model ran in this test. A call that the guard refuses counts too, so an agent that asks for a blocked command again and again is stopped as well.
- **A stopped run could go on in the background.** The hook tells the Claude Code process to end the session. If the process goes on anyway, the factory closes its pipe after five seconds. The scripted backend stops at once. Your own runner gets the same check as `job.watch`.
- **One run had no spend limit of its own.** Only each agent had one, so the most a run could spend grew with `max_features_per_run`. `run_budget_usd` (default 30.00) is a hard limit for one `factory run`, the planner included. A feature starts only when the limits of its builder and its inspector both fit in what is left, so builders that run at the same time cannot pass the limit between them. A feature that does not fit is listed as `not started`, uses no try, and waits for the next run. A run with no cost figure, such as one that hit the time limit, counts as its whole limit.
- **A builder that did not finish was still judged.** A builder that hit its turn, spend or time limit and left changes went on to the gate and the inspector, which cost more money and could pass partial work. It now fails the try at once, with the reason in the message. The same holds for an inspector that did not finish ([#21](https://github.com/itguruhaseeb/software-factory/issues/21)).
- The planner's cost was missing from the cost report and from the total of the run.
- **`factory doctor` said Ready when `init.sh` was not committed.** After `factory init` with no commit, then `factory add` and `factory run`, every builder ran and was paid. Then the gate failed with `./init.sh: not found`, because a builder works on a copy of the last commit. Each run used up a try for each feature. `factory doctor` now fails when a file that `test_command` names is not on the base branch, and warns when `factory.toml` or `CLAUDE.md` is not committed. `factory run` stops with exit code 2 before any builder starts, and uses no try. A first run with `--request` works as before: the plan commit adds `init.sh`. When the test command names another script, that run stops before the planner is paid. A file that git ignores, or a file inside a submodule, is not asked for ([#48](https://github.com/itguruhaseeb/software-factory/issues/48)).
- **A builder could change what the gate runs.** `init.sh` and the settings of the test runner were not protected. A builder could add a filter to the test command, so that its failing test never ran, and pass the gate with every test file untouched. The guard now refuses a write to a test setup file that is already on the base branch, and says why. A script file can still make the change, so the gate also reads the diff and fails the feature ([#7](https://github.com/itguruhaseeb/software-factory/issues/7)). The test setup is every script that `test_command` runs, the settings files of the test runner, and the test settings in `pyproject.toml`, `setup.cfg` and `package.json`. A file that is not on the base branch yet can still be added. `docs/deploy.md` lists what these checks do not see.

### Added

- Setting `gate_inputs`: the files of the test setup, as globs. The default list holds the usual settings files of pytest, tox, coverage, Jest, Vitest, Mocha, Karma, PHPUnit and RSpec. Add `Makefile` or your own scripts when the tests are run from there.
- The gate fails a feature when a file was hidden from the commit with `git update-index --skip-worktree` or `--assume-unchanged`. The tests run in the builder's working tree, so such a file was tested with one text and sent to review with another. The guard refuses both commands. A sparse checkout is not affected.
- The gate reads a file that becomes a link, or changes its kind in another way, as a changed file. This holds for test data too.
- A file that is not UTF-8, or a path with letters outside ASCII, no longer hides a change from the diff check.
- A seventh planted defect in the eval kit, a test filter in `init.sh`, and seven replay calls that change or keep the test setup. The offline eval replays 90 tool calls: the guard blocks 50 of 52 and allows 38 of 38. The gate catches 5 of 7 planted defects. On the code before this fix the same cases give 46 of 52 and 4 of 7.
- Settings `loop_limit` and `run_budget_usd`. A `run_budget_usd` that is smaller than one feature's two agent limits stops the run before anything is spent.
- `factory doctor` prints what a run can spend at most, and warns when the run budget is too small for the builders that run at the same time.
- The cost report names the limit that ended a run: `loop`, `turn limit`, `budget` or `time limit`, not only `error`.
- `.factory/last_run.json` and the webhook carry `run_budget_usd` and `not_started`.
- `factory init` prints the `git add ... && git commit` line for the files it wrote, and `factory doctor` says when the test setup is committed.

### Changed

- With the default settings a run behaves as before. If you raised `max_features_per_run` or `parallel_builders`, raise `run_budget_usd` too: `factory doctor` says to what.
- A builder that changes `init.sh`, `pytest.ini`, or the `test` script in `package.json` now fails its try. If the test setup is wrong, change it yourself on the base branch. The planner still writes `init.sh` with the plan. With the Claude Code hooks installed, the agent cannot change a committed `init.sh` either.

## [0.3.1] - 2026-12-25

- The README, the deploy guide and the workflow that `factory init --ci github` writes now point at a release tag. Before, they pointed at `main`, because no tag existed. A test keeps the three files on one tag.
- `CITATION.cff` and `.zenodo.json` carry the author's ORCID and the current description, so that each release can be archived with a DOI.

## [0.3.0] - 2026-12-25

The first release that was tested end to end as a whole line, with scripted agents, at up to 100 features in one run.

### Fixed

- **Review branches conflicted with the base branch on every pull request.** Each `factory/<id>` branch carried the builder's lines in `progress.md`, and the base branch appends to the same file on every run. Branches now carry the feature only. The builder's notes are copied to the base branch, tagged with the feature id and the try (#11).
- **A fresh clone built features that already had an open pull request.** The factory only looked for local `factory/*` branches. It now also sees branches on the remote, so a CI run does not spend money on work that waits for review.
- A test command that went over the time limit crashed the whole run. It now fails that feature (`gate_timeout_s`).
- An error in one feature stopped every other feature in the run. Each feature now fails or passes alone.
- With `merge = "local"`, a merge conflict between two features in one run crashed the run and left a half-finished merge. The merge is now undone and the feature fails with the reason.
- A plan without `init.sh` or `progress.md` was never committed, so builders could not see the feature list.
- Test leftovers (`__pycache__`, `.pytest_cache`, `node_modules`) could be committed into a feature branch.
- The gate blocked the event loop, so builders did not run in parallel while a gate ran.
- The package version was `0.1.0` in code and `0.2.0` in `pyproject.toml`.
- **A CLI that was not signed in looked like a failed feature.** With no key and no sign-in, the Claude Code CLI ends the run with an error and no HTTP status. The planner reported a bad feature list, and a build would have used up a try for each feature. The run now stops with exit code 3 and says what to fix. The same holds when the account has no credit left, or when the API cannot be reached or is overloaded (statuses 408, 409, 429, 5xx, 529). A request that the API rejects for its content (status 400) is still a failed try.

### Added

- **`factory` command** with `init`, `doctor`, `demo`, `run`, `add`, `status --json`, `report` and `pr-body`.
- **`factory demo`**: the whole line on a bundled sample project, with scripted agents. No model, no key, no cost.
- **`factory init`**: writes `factory.toml`, `init.sh` and `CLAUDE.md`, finds the stack (Python, Node.js, Go, Rust, Java, Ruby, Make) and the base branch. `--ci github` adds a scheduled workflow, `--claude-hooks` installs the Claude Code hooks.
- **`factory doctor`**: checks git, the base branch, `factory.toml`, the test command, the agent backend and credentials before a run spends money.
- **`factory report`**: a one-page HTML report of features, spend, gate runs and guard blocks.
- **Agent backends** (`agent` in `factory.toml`): `claude`, `scripted`, or your own `module:function`. Every backend runs behind the same guard and audit log.
- **GitHub Action** (`action.yml`) and a **Dockerfile**.
- **Diff check at the gate** (`diff_checks`): a removed test, a new skip marker, a silenced check or changed test data fails the feature (#7 in part, #17, #19).
- **Merged result is tested again** with `merge = "local"` when another feature landed first (#20 for local merges).
- **Guard, word by word**: git options, split flags and `+` refspecs (#22); shell writes to protected files (#13); reads of secrets and the environment (#14); sends to hosts that are not on `allowed_hosts` (#5); existing test data is read-only (#17); the audit log and `.factory/` are protected (#23); a task branch whose name contains `main` is no longer blocked.
- **Audit log** in the main repository, with the call id, the session id, and blocked calls with their reason (#18, #23).
- **Tamper check** also fails a feature when the builder adds features (#10).
- **`factory_state.json`** holds tries and the last failure. `feature_list.json` holds the plan and the pass marks only. Old files with `tries` and `last_reason` still load.
- **Run summary** in `.factory/last_run.json`, and a webhook (`FACTORY_WEBHOOK_URL`) for Slack, Teams or your own service.
- **Exit codes**: 0 passed, 1 a feature failed, 2 not ready, 3 the agent backend is not available. No try is used up on 2 or 3.
- `factory.toml` is checked on load: wrong types and values give a clear error, unknown keys give a warning.
- New settings: `gate_timeout_s`, `diff_checks`, `remote`, `agent`, `agent_script`, `allowed_hosts`, `protected_paths`, `fixture_paths`.
- End-to-end tests of the whole line (`tests/test_e2e.py`).
- **Tests of the Claude Agent SDK path with no model and no key** (`tests/test_claude_backend.py`). The real SDK runs against a fake Claude Code process (`tests/fake_claude.py`), so the options of each station, the hooks as the SDK calls them, the guard's answer on the wire, the audit log, verdicts, refused credentials and time limits are all checked in CI. 92 tests in total.

### Changed

- The package is named `claude-software-factory` (the name `software-factory` on PyPI belongs to another project). The import name is still `factory`.
- `templates/` moved to `factory/templates/`, so `factory init` works from an installed package.
- The Claude Code guard hook blocks when the factory package cannot be imported. Before, it allowed every call.
- The offline eval now replays 78 tool calls (was 46). The guard blocks 42 of 44 (was 15 of 26) and allows 34 of 34 (was 19 of 20). The gate catches 4 of 6 planted defects (was 1 of 6).

## [0.2.0] - 2026-12-23

- Repeated gate runs: `gate_runs` (default 3), each run logged to `.factory/gate.jsonl` (#15).
- Cost report per run in `progress.md` (#1).
- Registry allow list for package installs (#3).
- Evaluation kit and the wall check (second edition companion).

## [0.1.0] - 2026-12-07

- First release with the Blast Radius essay: planner, parallel builders in git worktrees, the gate, the read-only inspector, guard hooks for the Agent SDK and for Claude Code.

[Unreleased]: https://github.com/itguruhaseeb/software-factory/compare/v0.4.0...main
[0.4.0]: https://github.com/itguruhaseeb/software-factory/releases/tag/v0.4.0
[0.3.2]: https://github.com/itguruhaseeb/software-factory/releases/tag/v0.3.2
[0.3.1]: https://github.com/itguruhaseeb/software-factory/releases/tag/v0.3.1
[0.3.0]: https://github.com/itguruhaseeb/software-factory/releases/tag/v0.3.0
