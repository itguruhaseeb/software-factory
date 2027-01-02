"""The web app end to end: a request goes from intake to plan, approval, build and harness report.

Demo mode drives it, so no model, key or network is needed. The HTTP layer runs on a real
socket on this machine.
"""
import json
import threading
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from factory.web.harness import level, score
from factory.web.server import App, handler
from factory.web.store import Store


@pytest.fixture
def site(tmp_path):
    app = App(tmp_path / "data", None)
    app.runner.start()
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler(app))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield app, f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def origin(url: str) -> str:
    return "/".join(url.split("/")[:3])


def post(url: str, form: dict, headers: dict | None = None) -> tuple[int, str]:
    data = urllib.parse.urlencode(form).encode()
    opener = urllib.request.build_opener(NoRedirect)
    try:
        r = opener.open(urllib.request.Request(url, data=data, method="POST",
                                               headers={"Origin": origin(url), **(headers or {})}))
        return r.status, r.headers.get("Location", "")
    except urllib.error.HTTPError as err:
        return err.code, err.headers.get("Location", "")


def get(url: str) -> str:
    return urllib.request.urlopen(url).read().decode()


def test_a_request_goes_from_intake_to_a_harness_report(site):
    app, base = site
    code, where = post(base + "/requests", {"title": "Expense totals", "requester": "Dana",
                                            "body": "Totals for each category and entries between two days."})
    assert code == 303 and where == "/requests/1"
    app.runner.wait()
    api = json.loads(get(base + "/api/requests/1"))
    assert api["request"]["status"] == "plan_ready"
    assert len(api["plan"]) == 3 and not any(f["passes"] for f in api["plan"])
    page = get(base + "/requests/1")
    assert "Plan ready for review" in page and "Approve and build" in page

    code, _ = post(base + "/requests/1/decide", {"decision": "approve", "who": "Lee"})
    assert code == 303
    app.runner.wait()
    api = json.loads(get(base + "/api/requests/1"))
    assert api["request"]["status"] == "done", api["request"]["note"]
    assert api["request"]["decided_by"] == "Lee"
    h = {f["id"]: f for f in api["harness"]["features"]}
    assert set(h) == {"F001", "F002", "F003"} and all(f["passes"] for f in h.values())
    assert (h["F001"]["confidence"], h["F001"]["level"]) == (100, "high")
    assert h["F002"]["confidence"] > h["F003"]["confidence"]    # F003 took three tries and one tried to skip a test
    assert h["F003"]["level"] == "medium"
    assert api["harness"]["blocked"] == 3
    page = get(base + "/requests/1")
    assert "Harness report" in page and "confidence" in page and "Approve and build" not in page
    texts = [e["text"] for e in api["events"]]
    assert "Lee approved the plan." in texts
    assert any(t.startswith("Build round 2") for t in texts)    # bugs went back to a builder

    # the harness started the sample app, photographed it and wrote a guide
    assert "1 of 1 pages photographed." in texts and "The harness wrote a guide to what was built." in texts
    shot = api["harness"]["screens"]["pages"][0]
    assert shot["ok"] and shot["file"] == "01-home.png"
    assert "Screenshots and guide" in page and "/requests/1/evidence/screens/01-home.png" in page
    assert urllib.request.urlopen(base + "/requests/1/evidence/screens/01-home.png").read()[:8] == b"\x89PNG\r\n\x1a\n"
    guide = get(base + "/requests/1/guide")
    assert "What was built" in guide and "Categories that differ only by letter case" in guide
    assert get(base + "/requests/1/evidence/GUIDE.md").startswith("# What was built")
    for bad in ("../factory.db", "screens/../../factory.toml", "guide.json", "app.log", "screens/x.png"):
        try:
            urllib.request.urlopen(base + "/requests/1/evidence/" + bad)
            raise AssertionError(f"served {bad}")
        except urllib.error.HTTPError as err:
            assert err.code == 404


def test_a_rejected_plan_never_builds(site):
    app, base = site
    post(base + "/requests", {"title": "Totals", "body": "Category totals."})
    app.runner.wait()
    post(base + "/requests/1/decide", {"decision": "reject", "who": "Lee", "note": "Not now"})
    app.runner.wait()
    r = app.store.get(1)
    assert r["status"] == "rejected" and r["note"] == "Not now"
    post(base + "/requests/1/decide", {"decision": "approve", "who": "Sam"})   # too late: no build
    app.runner.wait()
    assert app.store.get(1)["status"] == "rejected"
    assert "harness" not in json.loads(get(base + "/api/requests/1"))


def test_a_request_needs_a_title_and_a_description(site):
    _, base = site
    code, _ = post(base + "/requests", {"title": "", "body": "x"})
    assert code == 400
    with pytest.raises(urllib.error.HTTPError):
        get(base + "/requests/99")


def test_text_from_a_request_is_escaped(site):
    app, base = site
    post(base + "/requests", {"title": "<script>alert(1)</script>", "body": "<b>x</b>"})
    app.runner.wait()
    page = get(base + "/")
    assert "<script>alert(1)</script>" not in page and "&lt;script&gt;" in page


def test_a_plan_can_be_approved_only_once(tmp_path):
    s = Store(tmp_path / "db.sqlite")
    rid = s.create("t", "b")
    s.set(rid, status="plan_ready")
    assert s.claim(rid, "plan_ready", "approved")
    assert not s.claim(rid, "plan_ready", "approved")


def test_confidence_comes_only_from_checks_that_held():
    sig = [{"points": 50, "held": True}, {"points": 20, "held": False}, {"points": 10, "held": True}]
    assert score(sig) == 60 and level(60) == "medium" and level(59) == "low"
    assert level(85) == "high" and level(10) == "low"


def test_every_page_of_the_app_opens(site):
    app, base = site
    post(base + "/requests", {"title": "Budget alerts", "body": "Warn over budget.", "kind": "ticket", "requester": "Priya"})
    app.runner.wait()
    pages = {"/": ["Overview", "Waiting for your review", "Budget alerts", "Review plan"],
             "/requests": ["Needs review", "Budget alerts"],
             "/requests?view=review": ["Budget alerts"], "/requests?view=done": ["No requests here yet"],
             "/requests/new": ["What should we build?", "Paste meeting notes"],
             "/requests/1": ["Approve and build", "How it will be checked", "Planner"],
             "/agents": ["Recent agent actions"], "/integrations": ["Slack", "/integrations/slack/commands"],
             "/welcome": ["How it works", "Send a first request"], "/settings": ["test_command", "factory.toml"]}
    for path, words in pages.items():
        html = get(base + path)
        for w in words:
            assert w in html, (path, w)
    assert app.store.get(1)["source"] == "ticket"
    assert "Priya · Ticket" in get(base + "/")


def test_a_bad_request_keeps_what_was_typed(site):
    _, base = site
    try:
        urllib.request.urlopen(urllib.request.Request(base + "/requests", data=b"title=&body=Keep+me&kind=ticket", method="POST",
                                                      headers={"Origin": base}))
        raise AssertionError("accepted")
    except urllib.error.HTTPError as err:
        page = err.read().decode()
        assert err.code == 400 and "Keep me" in page and 'value="ticket" checked' in page


def test_a_request_keeps_its_run_log_in_its_workspace_when_the_project_has_a_state_branch(tmp_path, monkeypatch):
    """The project's CI runs with state = "branch". A request in the app has a workspace and an approval of its own:
    the plan is written there, not on a branch, and the tries of the CI runs are not read as its own."""
    import subprocess

    from factory import demo
    from factory import gitops as G
    project = demo.prepare(tmp_path / "project")
    (project / "factory.toml").write_text('[factory]\nstate = "branch"\nmerge = "branch"\n')
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-am", "settings"],
                   cwd=project, check=True)
    ci_state = json.dumps({"features": {"F001": {"tries": 3, "last_reason": "a failure in CI"}}})
    G.commit_files(project, "factory-state", {"factory_state.json": ci_state, "progress.md": "# The log of CI\n"}, "ci")
    monkeypatch.setenv("FACTORY_AGENT", "scripted")
    monkeypatch.setenv("FACTORY_AGENT_SCRIPT", str(demo.package_dir() / "script.json"))

    app = App(tmp_path / "data", project)
    app.runner.start()
    rid = app.store.create("Expense totals", "Totals for each category and entries between two days.")
    app.runner.submit_plan(rid)
    app.runner.wait()
    request = app.store.get(rid)
    assert request["status"] == "plan_ready", request["note"]
    space = app.spaces.path(rid)
    assert (space / "feature_list.json").exists() and not G.branch_exists(space, "factory/plan")
    assert G.ref_sha(space, "refs/remotes/origin/factory-state")                # the clone does hold the CI branch

    assert app.store.claim(rid, "plan_ready", "approved")
    app.runner.submit_build(rid)
    app.runner.wait()
    api = app.api(rid, 0)
    assert api["request"]["status"] in ("done", "needs_attention"), api["request"]["note"]
    tries = {f["id"]: f["tries"] for f in api["harness"]["features"]}
    assert tries == {"F001": 1, "F002": 2, "F003": 3}                           # its own tries, not the 3 of CI
    assert [f["tries"] for f in api["plan"]] == [1, 2, 3]
    assert "PLAN wrote 3 features" in (space / "progress.md").read_text()       # the log is a file in the workspace
    assert not G.branch_exists(space, "factory-state") and G.show(project, "factory-state", "progress.md") == "# The log of CI\n"
    # the workspace's remote is the project, so the guard still keeps agents off the project's state branch
    from factory.guard import check_tool
    from factory.web.jobs import workspace_config
    policy = workspace_config(space).policy("builder", space)
    assert policy.state_ref == "factory-state"
    assert not check_tool("Bash", {"command": "git push origin HEAD:factory-state"}, policy=policy).allowed
