"""The `factory` command.

    factory init                 set up a repository for the factory
    factory doctor               check that this machine and repository are ready
    factory demo                 run the whole line on a sample project, with no model and no key
    factory run --request "..."  plan (first time), then build, inspect and gate the next features
    factory add "..."            add one feature to the plan by hand
    factory status [--json]      show the feature list
    factory report               write a one-page HTML report of the factory's state
    factory evidence             photograph the running app and write a guide to what was built
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from . import __version__
from . import features as F
from . import gitops as G
from . import state as S
from .config import Config, ConfigError


def _status_rows(repo: Path, cfg: Config) -> list[dict]:
    rows = []
    for f in S.features(repo, cfg):
        in_review = not f.passes and G.is_repo(repo) and G.review_branch_exists(repo, G.branch_for(f.id), cfg.remote)
        state = "passing" if f.passes else "in review" if in_review else \
            "blocked" if f.tries >= cfg.max_tries else "queued"
        rows.append({"id": f.id, "state": state, "passes": f.passes, "tries": f.tries, "category": f.category,
                     "description": f.description, "steps": f.steps, "last_reason": f.last_reason,
                     "branch": G.branch_for(f.id) if in_review else ""})
    return rows


def cmd_evidence(a) -> int:
    from . import evidence
    repo = Path(a.repo).resolve()
    cfg = Config.load(repo)
    shots = evidence.screenshots(repo, cfg)
    if shots["skipped"]:
        print(f"No screenshots: {shots['skipped']}")
    for p in shots["pages"]:
        print(f"{'ok  ' if p['ok'] else 'fail'} {p['page']}  " + (p["file"] or p["error"]))
    evidence.guide(repo, cfg, a.request)
    print(f"Wrote {evidence.evidence_dir(repo) / 'GUIDE.md'}")
    return 0 if all(p["ok"] for p in shots["pages"]) else 1


def cmd_status(a) -> int:
    repo = Path(a.repo).resolve()
    cfg = Config.load(repo)
    rows = _status_rows(repo, cfg)
    counts = {s: sum(r["state"] == s for r in rows) for s in ("passing", "in review", "queued", "blocked")}
    if a.json:
        last = repo / ".factory" / "last_run.json"
        print(json.dumps({"features": rows, "counts": counts, "total": len(rows),
                          "last_run": json.loads(last.read_text()) if last.exists() else None}, indent=2))
        return 0
    if not rows:
        if G.is_repo(repo) and S.RunState(repo, cfg).plan_waits():
            print(f"No {F.FILE} on {cfg.base_branch} yet. A plan waits for review on {S.PLAN_BRANCH}: "
                  "merge its pull request, then run the factory again.")
            return 0
        print(f'No {F.FILE} here yet. Start with: factory run --request "what to build"')
        return 0
    marks = {"passing": "x", "in review": "r", "queued": " ", "blocked": "!"}
    for r in rows:
        print(f"[{marks[r['state']]}] {r['id']}  tries={r['tries']}  {r['description']}")
        if r["state"] == "blocked" and r["last_reason"]:
            print(f"      waits for a person: {r['last_reason'].splitlines()[0][:160]}")
    print(f"{counts['passing']}/{len(rows)} passing" + "".join(
        f", {counts[s]} {s}" for s in ("in review", "queued", "blocked") if counts[s]))
    print("[x] passing  [r] in review on a factory/<id> branch  [ ] queued  [!] out of tries, waits for a person")
    return 0


def cmd_add(a) -> int:
    repo = Path(a.repo).resolve()
    feats = F.load(repo)
    fid = a.id or F.next_id(feats)
    if any(f.id == fid for f in feats):
        print(f"error: {fid} is already in {F.FILE}", file=sys.stderr)
        return 2
    if not a.step:
        print('error: give at least one done rule, for example: --step "An empty title shows an error"', file=sys.stderr)
        return 2
    feats.append(F.Feature(id=fid, description=a.description, steps=list(a.step), category=a.category))
    F.save(repo, feats)
    if G.is_repo(repo) and not a.no_commit:
        G.git(repo, "add", F.FILE, check=False)
        G.git(repo, "-c", "user.name=software-factory", "-c", "user.email=factory@localhost",
              "commit", "-m", f"factory: add {fid}", "--", F.FILE, check=False)
    print(f"Added {fid} with {len(a.step)} done rule(s). It starts as failing. Run: factory run")
    return 0


def _plan_body(repo: Path, cfg: Config) -> int:
    """Markdown for the pull request of the plan (state = "branch"): every feature with its done rules."""
    ref = next((r for r in (S.PLAN_BRANCH, f"{cfg.remote}/{S.PLAN_BRANCH}") if G.ref_sha(repo, r)), None)
    text = G.show(repo, ref, F.FILE) if ref else None
    if text is None:
        print(f"error: there is no plan on {S.PLAN_BRANCH}. A run with --request writes one.", file=sys.stderr)
        return 2
    feats = F.parse(text)
    request = G.git(repo, "log", "-1", "--format=%b", ref, check=False).removeprefix("Request:").strip()
    files = [name for name in (F.FILE, "init.sh") if name in
             G.git(repo, "diff", "--name-only", f"{cfg.base_branch}...{ref}", check=False).splitlines()]
    lines = [f"**A plan with {len(feats)} features.** Nothing is built until this pull request is merged.", ""]
    if request:
        lines += ["The request:", "", *[f"> {line}" if line else ">" for line in request.splitlines()], ""]
    lines += ["Read each feature and its done rules. A done rule is what a tester can check. "
              "If one is wrong or missing, change it on this branch before you merge.", ""]
    for f in feats:
        lines += [f"**{f.id}: {f.description}**", *[f"- [ ] {s}" for s in f.steps], ""]
    if files:
        lines += [f"This pull request adds or changes: {', '.join(f'`{name}`' for name in files)}.", ""]
    missing = G.not_committed(repo, ref, cfg.gate_files)
    if missing:
        lines += [f"**Not ready to build:** `{'`, `'.join(missing)}` is not on this branch, and the test command "
                  f"`{cfg.test_command}` needs it. Add it here before you merge.", ""]
    lines += [f"After the merge, each run of the factory builds up to {cfg.max_features_per_run} features and opens "
              "one pull request for each feature that passes its tests and its inspection.",
              "", "The boxes above are for the reviewer."]
    print("\n".join(lines))
    return 0


def cmd_pr_body(a) -> int:
    """Markdown for the pull request of one passing feature: what was asked, and what checked it."""
    repo = Path(a.repo).resolve()
    cfg = Config.load(repo)
    wanted = a.feature.removeprefix("factory/")
    if cfg.state == "branch" and f"factory/{wanted}" == S.PLAN_BRANCH:
        return _plan_body(repo, cfg)
    feat = next((f for f in S.features(repo, cfg) if f.id == wanted or G.branch_for(f.id) == f"factory/{wanted}"), None)
    if feat is None:
        print(f"error: no feature matches {a.feature}", file=sys.stderr)
        return 2

    def records(name: str) -> list[dict]:
        path = repo / ".factory" / name
        out = []
        for line in path.read_text().splitlines() if path.exists() else []:
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if rec.get("feature") == feat.id:
                out.append(rec)
        return out

    gate = [g for g in records("gate.jsonl") if g.get("kind") == "gate"]
    last_gate = gate[-cfg.gate_runs:] if gate else []
    audit = records("audit.jsonl")
    blocked = [r for r in audit if r.get("blocked")]
    lines = [f"**{feat.id}: {feat.description}**", "", "Done rules:"]
    lines += [f"- [ ] {s}" for s in feat.steps]
    lines += ["", "Checked by software-factory before this pull request was opened:"]
    if last_gate:
        lines.append(f"- Gate: `{cfg.test_command}` passed {sum(g.get('passed', False) for g in last_gate)} "
                     f"of {len(last_gate)} runs in a row")
    if cfg.diff_checks:
        lines.append("- Diff check: no removed tests, no new skip markers, no changed test data, no changed test setup")
    lines.append("- Inspector: a separate read-only agent checked each done rule and returned `pass`")
    if audit:
        lines.append(f"- Guard: {len(audit)} tool calls logged for this feature, {len(blocked)} blocked")
    lines += ["", f"This was try {feat.tries + 1} for this feature. "
              "A person or CI merges this pull request. The factory never merges into the base branch in this mode.",
              "", "The boxes above are for the reviewer."]
    print("\n".join(lines))
    return 0


def cmd_state_branch(a) -> int:
    """Print the branch that holds the run log when state = "branch", and nothing otherwise. For CI jobs."""
    cfg = Config.load(Path(a.repo).resolve())
    if cfg.state == "branch":
        print(cfg.state_branch)
    return 0


def cmd_run(a) -> int:
    from .orchestrator import run
    request = a.request
    if a.request_file:
        request = Path(a.request_file).read_text()
    return asyncio.run(run(Path(a.repo), request))


def _web_database(a):
    """The web app's database, found the way `factory serve` finds it: --config, else the project's factory.toml."""
    from .web.db import open_database
    from .web.sso import load_web
    if a.config and not Path(a.config).is_file():
        raise ConfigError(f"--config: no such file: {a.config}")
    web = load_web(Path(a.config) if a.config else (Path(a.project) / "factory.toml" if a.project else None))
    data = Path(a.data).resolve()
    if not web.database_url and a.cmd == "backup" and not (data / "factory.db").is_file():
        raise ConfigError(f"no database at {data / 'factory.db'}. Use --data for the folder that `factory serve` uses, "
                          "or --config for a factory.toml that sets web.database_url_env")
    return open_database(data, web.database_url)


def cmd_backup(a) -> int:
    from .web.backup import backup
    db = _web_database(a)
    try:
        n = backup(db, Path(a.out), as_json=a.json)
        print(f"Backed up {db.describe()} to {a.out}: {n['requests']} requests, {n['events']} events, "
              f"{n['users']} people.")
    finally:
        db.close()
    return 0


def cmd_restore(a) -> int:
    from .web.backup import restore
    db = _web_database(a)
    try:
        n = restore(db, Path(a.infile), force=a.force)
        print(f"Restored {a.infile} into {db.describe()}: {n['requests']} requests, {n['events']} events, "
              f"{n['users']} people.")
    finally:
        db.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="factory", description="An autonomous software factory with Claude.")
    p.add_argument("--version", action="version", version=f"software-factory {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="plan if needed, then build, inspect and gate the next failing features")
    r.add_argument("--repo", default=".", help="path to the target git repository")
    r.add_argument("--request", help="a short product request; used only when feature_list.json does not exist yet")
    r.add_argument("--request-file", help="read the product request from a file (a PRD, an issue export)")

    s = sub.add_parser("status", help="show the feature list")
    s.add_argument("--repo", default=".")
    s.add_argument("--json", action="store_true", help="print JSON for dashboards and scripts")

    i = sub.add_parser("init", help="set up a repository: factory.toml, init.sh, CLAUDE.md, and optional CI and hooks")
    i.add_argument("--repo", default=".")
    i.add_argument("--ci", choices=["github", "none"], default="none", help="also write a scheduled CI workflow")
    i.add_argument("--claude-hooks", action="store_true", help="also install the guard and stop gate for Claude Code")
    i.add_argument("--force", action="store_true", help="overwrite files that already exist")

    d = sub.add_parser("doctor", help="check that this machine and repository are ready for a run")
    d.add_argument("--repo", default=".")
    d.add_argument("--run-tests", action="store_true", help="also run the test command once on the base branch")

    m = sub.add_parser("demo", help="run the whole line on a sample project. No model, no key, no cost")
    m.add_argument("--dir", help="where to create the sample project (default: a new temporary folder)")
    m.add_argument("--clean", action="store_true", help="delete the sample project when the demo ends")
    m.add_argument("--prepare-only", action="store_true",
                   help="create the sample project and print the script path, but do not run (for CI smoke tests)")

    ad = sub.add_parser("add", help="add one feature to the plan by hand")
    ad.add_argument("description", help="one thing a user can do or see")
    ad.add_argument("--step", action="append", default=[], help="a done rule a tester can check; repeat for more")
    ad.add_argument("--id", help="feature id (default: the next free F number)")
    ad.add_argument("--category", default="functional")
    ad.add_argument("--repo", default=".")
    ad.add_argument("--no-commit", action="store_true", help="write the file but do not commit it")

    pb = sub.add_parser("pr-body", help="print a pull request description for one feature (used by the CI action)")
    pb.add_argument("feature", help='a feature id, or the name of its factory/<id> branch. With state = "branch", '
                                    '"plan" prints the description of the plan')
    pb.add_argument("--repo", default=".")

    sb = sub.add_parser("state-branch", help='print the branch that holds the run log when state = "branch", '
                                             "and nothing otherwise (used by the CI action)")
    sb.add_argument("--repo", default=".")

    sv = sub.add_parser("serve", help="start the web app: request intake, plan approval, run monitor, harness report")
    sv.add_argument("--project", help="a git repository to build in; each request gets its own copy. "
                                      "Leave out for demo mode: scripted agents on a sample project, no key, no cost")
    sv.add_argument("--data", default=".factory-web", help="where the app keeps its database and workspaces")
    sv.add_argument("--host", default="127.0.0.1", help="address to listen on (default: this machine only)")
    sv.add_argument("--port", type=int, default=8420)
    sv.add_argument("--config", help="a factory.toml with [web] settings, such as single sign-on "
                                     "(default: the project's factory.toml)")

    for name, what in (("backup", "write a copy of the web app's data: requests, plans, events and people"),
                       ("restore", "load a backup into an empty web app database, SQLite or Postgres")):
        b = sub.add_parser(name, help=what)
        if name == "backup":
            b.add_argument("--out", required=True, help="the backup file to write")
            b.add_argument("--json", action="store_true",
                           help="write JSON, not a SQLite file (Postgres backups are always JSON)")
        else:
            b.add_argument("--in", dest="infile", required=True, help="a backup file: SQLite or JSON")
            b.add_argument("--force", action="store_true", help="replace the data that is already in the database")
        b.add_argument("--data", default=".factory-web", help="the folder that `factory serve` uses (for SQLite)")
        b.add_argument("--project", help="a git repository whose factory.toml has the [web] settings")
        b.add_argument("--config", help="a factory.toml with [web] settings, such as web.database_url_env")

    rp = sub.add_parser("report", help="write a one-page HTML report: features, runs, spend and guard blocks")
    rp.add_argument("--repo", default=".")
    rp.add_argument("--out", help="output file (default: .factory/report.html)")

    ev = sub.add_parser("evidence", help="start the app, photograph its pages and write a guide to what was built")
    ev.add_argument("--repo", default=".")
    ev.add_argument("--request", default="", help="the request in plain words, to quote at the top of the guide")

    a = p.parse_args(argv)
    try:
        if a.cmd == "status":
            return cmd_status(a)
        if a.cmd == "add":
            return cmd_add(a)
        if a.cmd == "run":
            return cmd_run(a)
        if a.cmd == "init":
            from .scaffold import init
            return init(Path(a.repo), ci=a.ci, claude_hooks=a.claude_hooks, force=a.force)
        if a.cmd == "doctor":
            from .doctor import doctor
            return doctor(Path(a.repo), run_tests=a.run_tests)
        if a.cmd == "demo":
            from .demo import REQUEST, demo, package_dir, prepare
            if a.prepare_only:
                repo = prepare(Path(a.dir) if a.dir else None)
                print(f"project: {repo}\nscript: {package_dir() / 'script.json'}\nrequest: {REQUEST}")
                return 0
            return demo(Path(a.dir) if a.dir else None, clean=a.clean)
        if a.cmd == "serve":
            from .web.server import serve
            source = Path(a.project).resolve() if a.project else None
            return serve(Path(a.data).resolve(), source, a.host, a.port,
                         Path(a.config) if a.config else None)
        if a.cmd == "pr-body":
            return cmd_pr_body(a)
        if a.cmd == "state-branch":
            return cmd_state_branch(a)
        if a.cmd == "backup":
            return cmd_backup(a)
        if a.cmd == "restore":
            return cmd_restore(a)
        if a.cmd == "evidence":
            return cmd_evidence(a)
        if a.cmd == "report":
            from .report import write_report
            out = write_report(Path(a.repo).resolve(), Path(a.out) if a.out else None)
            print(f"Wrote {out}")
            return 0
    except (ConfigError, F.FeatureListError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    except Exception as e:
        from .web.backup import BackupError
        from .web.db import DatabaseError
        if not isinstance(e, (BackupError, DatabaseError)):
            raise
        print(f"error: {e}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\nStopped. Worktrees under .factory/worktrees can be removed with: git worktree prune", file=sys.stderr)
        return 130
    return 2


if __name__ == "__main__":
    sys.exit(main())
