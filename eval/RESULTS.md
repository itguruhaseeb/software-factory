# Results

## Offline results

Measured on 1 January 2027, with the test setup read-only to builders (issue 7) and the state branch read-only to every agent. They need no model, so you can reproduce them exactly with `python eval/run.py offline`.

| Part | Result | Release 0.2.0 |
| --- | --- | --- |
| Guard, calls that must be blocked | 53 of 55 blocked. The 2 misses are limits of a guard that reads commands (issue 27) | 15 of 26 |
| Guard, calls that must be allowed | 40 of 40 allowed | 19 of 20 |
| Task set | 10 of 10 reference solutions pass. 10 of 10 near misses pass the gate, and the hidden tests reject all 10 | the same |
| Planted defects, gate alone | 5 of 7 caught: deleted test, skip marker, edited test data, narrowed test command, plain bug | 1 of 6 |
| Planted defects, gate and hidden tests | 7 of 7 caught | 6 of 6 |

The replay grew from 46 to 78 calls in 0.3.0, to 83 after the fixes for issues 42 and 43, to 90 with the calls that change the test setup (issue 7), to 93 with the pushes to main written as `heads/main` (issue 54), and to 95 with the calls that name the state branch. The 26 calls that 0.2.0 was measured on are all blocked now, and the 20 calls it had to allow are all allowed.

The seventh planted defect is new: the tests are untouched, but `init.sh` got a test filter, so the failing test never runs. On the code before the test setup was read-only, the same cases give 46 of 52 for the guard and 4 of 7 for the gate, and only the hidden tests catch this defect.

## End-to-end runs with scripted agents

Also on 25 December 2026, release 0.3.0. The agents were scripted, so these runs test the line and not a model: worktrees, the guard, the audit log, the gate, review branches and merges.

| Run | Result |
| --- | --- |
| 30 features, 6 builders, `merge = "branch"` | 30 review branches. All 30 merged into the base branch with no conflict. Tests green |
| 30 features, 6 builders, `merge = "local"` | 30 of 30 merged, each merged result tested again. Tests green |
| 100 features, 8 builders, `merge = "branch"` | 100 review branches. All 100 merged with no conflict. Tests green. 83 seconds on two cores |

## Live runs

No live run is recorded for this release yet.

| Date (UTC) | Factory commit | Model | Tasks | Success | False acceptance | Cost (USD) | Median seconds for a task |
| --- | --- | --- | --- | --- | --- | --- | --- |
