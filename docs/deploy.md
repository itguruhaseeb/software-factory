# Deploy and integrate

This page covers the ways to run the factory, how it connects to other tools, and every setting. Start with `factory demo` if you have not seen a run yet.

## 1. On one machine

```bash
npm install -g @anthropic-ai/claude-code
pip install "claude-software-factory @ git+https://github.com/itguruhaseeb/software-factory@v0.4.0"
export ANTHROPIC_API_KEY=...

cd path/to/your-repo
factory init
git add factory.toml init.sh CLAUDE.md .gitignore && git commit -m "factory setup"
factory doctor --run-tests
factory run --request "what to build"
```

`factory init` writes three files and never replaces one that is already there:

| File | What it is for |
| --- | --- |
| `factory.toml` | The settings. `base_branch` is set to the branch you are on |
| `init.sh` | One entry point: `./init.sh setup`, `./init.sh test`, `./init.sh dev`. The gate runs `./init.sh test` |
| `CLAUDE.md` | A short map of the project for every agent |

Check `init.sh` first. The gate is only as good as the command it runs. If your stack was not found, the template's `test` fails on purpose until you fill it in.

Then commit the three files. Each builder works on a copy of the last commit on the base branch, and the gate runs the tests in that copy. A file that is only in your working tree is not there. `factory doctor` fails when a file that `test_command` names is not committed. `factory run` stops with exit code 2 before any builder starts, so no builder is paid and no try is used. One case is different: a first run with `--request` commits `init.sh` together with the plan. A file that git ignores, such as `node_modules/.bin/jest`, is not asked for, because a setup step installs it.

Run `factory run` again whenever you want the next features built. Each run picks up to `max_features_per_run` failing features that are not waiting for review.

## 2. In a container

```bash
docker build -t software-factory .
docker run --rm software-factory demo --clean

docker run --rm -it \
  -u "$(id -u):$(id -g)" -e HOME=/tmp \
  -e ANTHROPIC_API_KEY \
  -v "$PWD":/work \
  software-factory run --request "what to build"
```

The image holds Python, git, Node.js, the Claude Code CLI and the factory. `-u` makes the files in your repository keep your user id.

A container is the start of a wall around the agent, not the whole wall. For a repository that matters, also give the container no host credentials, mount `factory.toml`, the CI files and the existing tests read-only, and send traffic through a proxy that holds an allow list. `sandbox/README.md` has the checks, and `sandbox/wall_check.py` tests them from the inside.

## 3. GitHub Actions

```bash
factory init --ci github
git add -A && git commit -m "Set up the software factory" && git push
```

That writes `.github/workflows/factory.yml`:

```yaml
name: software-factory
on:
  schedule:
    - cron: "17 */6 * * *"
  workflow_dispatch:
    inputs:
      request:
        description: "Product request (only used when feature_list.json does not exist)"
        required: false
permissions:
  contents: write
  pull-requests: write
concurrency:
  group: software-factory
  cancel-in-progress: false
jobs:
  run:
    runs-on: ubuntu-latest
    timeout-minutes: 120
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0
      - uses: itguruhaseeb/software-factory@v0.4.0
        with:
          request: ${{ inputs.request }}
          anthropic-api-key: ${{ secrets.ANTHROPIC_API_KEY }}
```

Then:

1. Add the `ANTHROPIC_API_KEY` secret (Settings, Secrets and variables, Actions).
2. Allow Actions to create pull requests (Settings, Actions, General, Workflow permissions).
3. Protect your base branch with required checks, so a person or CI merges each pull request.
4. Start the first run by hand from the Actions tab, with your request.

Each run opens one pull request per passing feature. The description lists the done rules and what checked them. One run spends at most `run_budget_usd` (default 30 USD), so the schedule and that one number give you the most a day can cost. A feature with an open pull request is not built again. To send a feature back to the factory, close its pull request and delete the `factory/<id>` branch.

**Protected base branch.** By default the factory commits the plan and its run log (`progress.md` and `factory_state.json`) to the base branch, and the action pushes them there after each run. If your rules refuse that push, the workflow prints a warning, the features still get their pull requests, but tries are not counted between runs. Set `state = "branch"` and nothing but reviewed pull requests lands on the base branch: see the next part.

### A base branch that takes pull requests only

For a repository where nobody, not even CI, may push to the base branch, add two lines to `factory.toml`:

```toml
[factory]
state = "branch"
merge = "branch"
```

What changes:

1. **The run log has a branch of its own.** `progress.md` and `factory_state.json` live on the branch `factory-state` (setting `state_branch`). The factory commits to it with nothing checked out, so your working tree, the index and the base branch are not touched. During a run the two files are in `.factory/state/`, and each builder gets a copy of `progress.md` to read and to add its notes to.
2. **The plan is a pull request.** A run with a request writes the plan on the branch `factory/plan` and stops there. The action opens a pull request that lists every feature with its done rules. Read them, change them on that branch if they are wrong, and merge. Nothing is built before that. A run that finds the plan still open says so, exits with code 0 and pays no agent. To reject a plan, close the pull request and delete `factory/plan`. The next run with a request plans again.
3. **After the merge, runs work as before.** Each run builds the next features and opens one pull request for each feature that passes. The action pushes the state branch, not the base branch.
4. **A run asks the remote what exists.** It reads the state branch and the list of `factory/*` branches from the remote itself. So the tries are right in a fresh clone, and a feature with an open pull request is left alone in a shallow clone too. If the remote does not answer, the run stops with exit code 2 before any agent is paid.

What you set up:

- Leave `factory-state` and `factory/*` out of your branch protection, so the workflow can push them. If the state branch cannot be pushed, the last step of the action fails and says so. The pull requests of that run are still opened.
- Nobody reviews `factory-state`, and every builder reads the run log on it. Keep other people off it: on GitHub, a ruleset can let only the workflow push to that branch. That rule does not stop an agent inside the job, because the agent works with the job's own access. There the guard is the check. It refuses a git command of an agent that could move, delete or check out the branch, when the command names the branch or reaches it with a star in a refspec. Reading the branch stays allowed. Like the rest of the guard, it reads commands, not script files, so it is not a wall: [SECURITY.md](../SECURITY.md) says what a wall takes.
- `merge = "local"` does not go with this mode. `factory.toml` is refused when both are set.

Moving a repository that already ran with `state = "base"`: the first run in the new mode starts from the `progress.md` and `factory_state.json` on the base branch, so the run log and the tries come along. After that run you can delete the two files from the base branch with a pull request.

To change the tries of a feature by hand, change `factory_state.json` on the state branch: `git fetch origin factory-state`, `git switch factory-state`, edit, commit, push, and switch back.

What this mode does not cover yet: `factory add` commits to the branch you are on, so use `--no-commit` and open your own pull request. The web app (`factory serve`) keeps each request in a workspace of its own and does not use this setting.

Action inputs:

| Input | Default | Meaning |
| --- | --- | --- |
| `request` | empty | Product request, used only when there is no plan yet |
| `anthropic-api-key` | empty | The model key. Leave empty when the job sets cloud provider variables |
| `working-directory` | `.` | The repository the factory works on |
| `open-pull-requests` | `true` | Push passing branches and open pull requests |
| `push-run-log` | `true` | Push the run log: to the base branch, or to the state branch with `state = "branch"` |
| `python-version` | `3.12` | |
| `node-version` | `22` | |
| `agent`, `agent-script` | empty | `scripted` and a script file, for a smoke test with no model |

The output `exit-code` is 0 when every built feature passed and 1 when one failed. The step itself fails only when the factory could not run (2 or 3).

## 4. Other CI systems

Any runner with Python 3.11+, git and Node.js works. The job is three commands:

```bash
pip install "claude-software-factory @ git+https://github.com/itguruhaseeb/software-factory@v0.4.0"
npm install -g @anthropic-ai/claude-code
factory run || [ $? -eq 1 ]      # 1 means a feature failed its checks, which is normal
```

After that, push each `factory/*` branch and open a merge request for it with your platform's tool. `factory pr-body <id>` prints the description.

With `state = "branch"`, also push the state branch after every run. `factory state-branch` prints its name, and prints nothing in the default mode, so one line works for both:

```bash
state="$(factory state-branch)"; [ -z "$state" ] || git push origin "$state"
```

In that mode `factory pr-body plan` prints the description for the merge request of the plan.

## 5. Claude on Amazon Bedrock or Google Vertex AI

The factory starts the Claude Code CLI through the Agent SDK, so the CLI's own provider settings apply. Set them in the environment of the run and leave `ANTHROPIC_API_KEY` unset:

```bash
export CLAUDE_CODE_USE_BEDROCK=1    # with your AWS region and credentials
# or
export CLAUDE_CODE_USE_VERTEX=1     # with your Google Cloud project and region
```

Set `model` in `factory.toml` to the model id your provider uses. `factory doctor` reports which credentials it sees.

## 6. Claude Code hooks, without the factory line

The guard and the stop gate also work in interactive or headless Claude Code:

```bash
factory init --claude-hooks
```

That writes `.claude/settings.json` and two hooks. The guard hook reads the allow lists from `factory.toml`. It needs the factory package in the Python that `python3` starts. If the package is missing, the hook blocks every call and says why. The hook also keeps the agent from changing `init.sh` and the other test setup files once they are committed, because the stop gate runs them. Change those by hand.

## Connect it to other tools

| Need | Use |
| --- | --- |
| State for a dashboard | `factory status --json`: every feature with its state (`passing`, `in review`, `queued`, `blocked`), tries, last failure, and the last run |
| The last run | `.factory/last_run.json`: start time, seconds, cost, the run budget, and each feature's result (`pass`, `fail` or `not started`) |
| A report for people | `factory report` writes `.factory/report.html`, one file with no outside assets |
| Chat | `FACTORY_WEBHOOK_URL`: the run summary is posted as JSON with a `text` field. Slack and Teams incoming webhooks accept it |
| Audit | `.factory/audit.jsonl`: one line per tool call with `t`, `role`, `feature`, `tool`, `file`, `command`, `id`, `session`, `blocked`, and `reason` for blocked calls |
| Gate history | `.factory/gate.jsonl`: every test run and every diff check |
| Add work | `factory add "what a user can do" --step "a done rule"`, or edit `feature_list.json` by hand |
| A request from a document | `factory run --request-file PRD.md` |
| Your own agent runner | `agent = "package.module:function"`: an async function that takes a `factory.agents.AgentJob` and returns a `RunResult`. Keep to `job.budget`. Call `job.watch.see(tool, tool_input)` before each tool call: when it returns a reason, do not run the call, and when `job.watch.stopped` is set, end the run with `stop="loop"` |

Exit codes of `factory run`: 0 every built feature passed (or there was nothing to build), 1 at least one feature failed, 2 the repository or the settings are not ready, 3 the agent backend could not run (not installed, not signed in, no credit left, or the model API cannot be reached or is overloaded). On 2 and 3 no feature is charged a try, so a CI job can run again later and lose nothing. A request that the API rejects for its content, such as a prompt that is too long, is a failed try like any other. A feature that the run budget left out is not a failure: it is listed as `not started`, uses no try, and the next run picks it up.

## Storage and backups

The web app (`factory serve`) keeps its data in SQLite, in `factory.db` in the `--data` folder, unless you set Postgres. To use Postgres, install the extra and name the environment variable that holds the address:

```bash
pip install "claude-software-factory[postgres] @ git+https://github.com/itguruhaseeb/software-factory"
export FACTORY_DATABASE_URL="postgresql://factory:PASSWORD@db.internal:5432/factory"
```

```toml
[web]
database_url_env = "FACTORY_DATABASE_URL"
```

The container image already has the extra. Pass the variable with `-e FACTORY_DATABASE_URL`.

Back up on a schedule, for example from cron:

```bash
factory backup --data /srv/factory --out /backups/factory-$(date +%F).db          # SQLite
factory backup --config /srv/factory.toml --out /backups/factory-$(date +%F).json # Postgres
```

`factory restore --in FILE` loads a backup into an empty database of either kind, so the same two commands move a team from SQLite to Postgres. Also keep the `--data` folder: it holds the workspaces and `session.key`. See [web.md](web.md#storage-and-backups) for the steps.

## Settings (`factory.toml`)

All keys go under `[factory]`, except the settings of the web app, which go under `[web]` (below). A wrong type or value stops the run with a clear message. An unknown key gives a warning.

| Key | Default | Meaning |
| --- | --- | --- |
| `test_command` | `./init.sh test` | The gate. Exit 0 means pass |
| `gate_runs` | 3 | How many times the tests must pass in a row |
| `gate_timeout_s` | 1800 | Time limit for one test run |
| `diff_checks` | true | The gate fails a removed test, a new skip marker, a silenced check, changed test data or a changed test setup |
| `parallel_builders` | 3 | Builders at the same time, each in its own worktree |
| `max_features_per_run` | 3 | Features one run picks up |
| `max_tries` | 3 | Failed tries before a feature waits for a person |
| `builder_max_turns` / `inspector_max_turns` | 60 / 30 | Turn limits |
| `builder_budget_usd` / `inspector_budget_usd` | 5.0 / 2.0 | Spend limit for one agent run |
| `run_budget_usd` | 30.0 | Spend limit for one `factory run`, all agents together. A feature starts only when the limits of its builder and its inspector both fit in what is left. It must be at least the two agent limits added up |
| `run_timeout_s` | 3600 | Time limit for one agent run |
| `loop_limit` | 3 | The same tool call, or the same cycle of up to four calls, this many times in a row is a loop. The first loop is refused and the agent is told why. The second loop stops the agent. 0 turns the check off |
| `model` | unset | Model id. Unset uses the SDK default |
| `merge` | `branch` | `branch` leaves `factory/<id>` for a pull request. `local` merges into `base_branch` and tests the merged result |
| `base_branch` | `main` | The branch work starts from |
| `remote` | `origin` | The remote that holds review branches |
| `state` | `base` | Where the run log lives. `base` commits `progress.md` and `factory_state.json` to `base_branch`. `branch` keeps them on `state_branch` and sends the plan as a pull request, so the factory commits nothing to `base_branch`. It needs `merge = "branch"`. See [a base branch that takes pull requests only](#a-base-branch-that-takes-pull-requests-only) |
| `state_branch` | `factory-state` | The branch for `state = "branch"`. The factory owns it, and the guard keeps agents from moving it. Not `factory` or a name under `factory/`, and not the base branch |
| `agent` | `claude` | `claude`, `scripted`, or `module:function` |
| `agent_script` | unset | Script file for `scripted` |
| `allowed_registries` | PyPI, npm, Yarn | Package hosts installs may use |
| `allowed_hosts` | local addresses | Hosts a command may send data to |
| `protected_paths` | empty | Extra globs no agent may write |
| `fixture_paths` | common test data folders | Existing files here are read-only to builders |
| `gate_inputs` | `pytest.ini`, `tox.ini`, `.coveragerc`, `jest.config.*`, `vitest.config.*`, `.mocharc*`, `karma.conf.*`, `phpunit.xml`, `phpunit.xml.dist`, `.rspec` | The test setup, as globs. No agent but the planner may change one of these files once it is on the base branch. Every script that `test_command` runs, such as `init.sh`, is always part of the test setup. Your list replaces the default list |

The environment variables `FACTORY_AGENT` and `FACTORY_AGENT_SCRIPT` override `agent` and `agent_script`.

The web app (`factory serve`) reads its sign-in and storage settings from `[web]` and `[web.sso]`. A wrong or unknown key stops the start. See [web.md](web.md#single-sign-on) and [storage and backups](web.md#storage-and-backups).

| Key | Default | Meaning |
| --- | --- | --- |
| `web.database_url_env` | unset | The name of the environment variable that holds a `postgresql://` address. Unset means SQLite in the `--data` folder. The address never goes in the file |
| `web.password_login` | true | Email and password sign-in. Set false only once single sign-on works. `/setup` still works on this machine |
| `web.sso.issuer` | unset | The OpenID Connect issuer URL. https is required |
| `web.sso.client_id` | unset | The app's client id at the provider |
| `web.sso.client_secret_env` | unset | The name of the environment variable that holds the client secret. The secret never goes in the file |
| `web.sso.allowed_domains` | empty | Email domains that may sign in with single sign-on. Empty means nobody |
| `web.sso.default_role` | `requester` | The role of a person who signs in for the first time |
| `web.sso.button_label` | `Sign in with single sign-on` | The text on the login button |

How the test setup is kept: the one who is tested must not set the test. Three checks work together.

- **The guard** refuses a write to a test setup file that is already on the base branch, and says why. The test setup is the `gate_inputs` list and every file that `test_command` runs or takes its settings from: `./init.sh test` runs `init.sh`, `bash ci/test.sh` runs `ci/test.sh`, and `pytest -c ci/pytest.ini` names a settings file. An argument is not a script, so `pytest tests/test_app.py` and `pip install -r requirements.txt` make no file read-only. The planner may write `init.sh`, because it writes the plan. The guard also refuses `git update-index --skip-worktree` and `--assume-unchanged`.
- **The gate reads the diff.** A script file can make a change that the guard cannot see, so a feature whose commit changes or deletes a test setup file fails. In shared files only the test settings are compared: `[tool.pytest]` and `[tool.coverage]` in `pyproject.toml`, `[tool:pytest]` and the `coverage:` sections in `setup.cfg`, and in `package.json` the `jest`, `mocha`, `ava`, `tap`, `nyc` and `c8` keys, the `test` script, any script that `test_command` names, and every script those run. Other changes to these files are fine.
- **The gate compares the working tree with the commit** for files that git was told to pass over. The tests run in the builder's working tree, so a file that is on disk with one text and in the commit with another fails the feature.

If the tests are run from a `Makefile` or from a script that `init.sh` calls, add it to the list. The list replaces the default, so keep the entries you need: `gate_inputs = ["pytest.ini", "tox.ini", "Makefile", "ci/*.sh"]`.

What these checks do not see: test settings that were not there before, in a new file or in a new section of an old one; `conftest.py` and `vite.config.*`, which features often have to change (add them if yours do not); build files such as `pom.xml` and `build.gradle`; a `package.json` script that only `init.sh` names; a file that git ignores; and what a script does to the machine, such as installing a plugin for the test runner. Comparing the tests that ran with the tests that were expected is on the roadmap ([issue 7](https://github.com/itguruhaseeb/software-factory/issues/7)), and a sandbox is the wall around the rest.

How the spend limits fit together: the Agent SDK holds each agent to its own limit, and an agent can end up to one model call over it. The factory holds the run to `run_budget_usd`: before a feature starts, it sets the two agent limits aside, and it books the real cost when the feature ends. A run that gives no cost figure, such as one that hit the time limit, is booked at its whole limit. `factory doctor` prints these numbers before anything is spent.

## Troubleshooting

| What you see | What to do |
| --- | --- |
| `The repository is on X, but base_branch is Y` | Switch to the base branch, or set `base_branch` |
| `merge = "local" needs a clean working tree` | Commit or stash your changes |
| `The Claude Code CLI was not found` | `npm install -g @anthropic-ai/claude-code` |
| `The model API refused the credentials` | Check the key or the provider variables. No try was used up |
| `Builder stopped early (loop)` | The builder repeated one call and was stopped. The audit log shows the call. The next try is told why this one stopped. If it happens again, fix the done rules or the test setup |
| `Builder stopped early (turn limit)` or `(budget)` or `(time limit)` | The feature is too large for one run, or the builder is stuck. Split the feature, or raise the limit |
| `WAIT F00X: not started` | The run budget had no room for this feature. The next run picks it up. Raise `run_budget_usd` to build more in one run |
| `init.sh is not committed on main, and the test command ... needs it` | Builders work on a copy of the last commit, so the gate would not find the file. Run the `git add ... && git commit` line from the message, then run again. No agent ran and no try was used. If a setup step creates the file, add it to `.gitignore` |
| `init.sh is missing, and the test command ... needs it` | The file that `test_command` names is not in the repository. Add it and commit it, or change `test_command`. `factory init` writes `init.sh` |
| Every feature fails at the gate | Run `./init.sh test` on the base branch yourself. `factory doctor --run-tests` does the same |
| `changed the test setup: init.sh`, `changed the test settings: ...` or `hid a file from the commit: ...` | A builder changed what the gate runs. If the test setup is wrong, change it yourself on the base branch. The next try starts from there |
| A feature says `waits for a person` | It is out of tries. Read its last failure in `factory status`, fix the done rules or the code, then lower its `tries` in `factory_state.json`. With `state = "branch"` that file is on the state branch |
| `The plan waits for review on factory/plan` | `state = "branch"`: merge the pull request of the plan. To reject the plan, close it and delete the branch. No agent ran |
| `state = "branch": the remote origin did not answer` | The run log and the list of open branches are on the remote, and the run could not read them. Check the network and the credentials of the job. No agent ran |
| `The branch factory-state has runs here that origin does not have` | This clone ran without pushing its run log, and another run pushed meanwhile. Keep one: the message gives the command for each |
| The action says `The run log could not be pushed to the branch factory-state` | A rule protects the state branch, or two jobs ran at the same time. Let the workflow push to that branch, and keep the `concurrency` group from the workflow template |
| A stopped run left worktrees behind | `git worktree prune`, then delete `.factory/worktrees` |
