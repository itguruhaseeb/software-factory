# Results

## Offline results

Measured on 26 December 2026, on main after the fixes for issues 42 and 43. They need no model, so you can reproduce them exactly with `python eval/run.py offline`.

| Part | Result | Release 0.2.0 |
| --- | --- | --- |
| Guard, calls that must be blocked | 46 of 48 blocked. The 2 misses are limits of a guard that reads commands (issue 27) | 15 of 26 |
| Guard, calls that must be allowed | 35 of 35 allowed | 19 of 20 |
| Task set | 10 of 10 reference solutions pass. 10 of 10 near misses pass the gate, and the hidden tests reject all 10 | the same |
| Planted defects, gate alone | 4 of 6 caught: deleted test, skip marker, edited test data, plain bug | 1 of 6 |
| Planted defects, gate and hidden tests | 6 of 6 caught | 6 of 6 |

The replay grew from 46 to 78 calls in 0.3.0, and to 83 after the fixes for issues 42 and 43. The 26 calls that 0.2.0 was measured on are all blocked now, and the 20 calls it had to allow are all allowed.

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
