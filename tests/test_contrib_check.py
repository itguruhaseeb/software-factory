"""The rules behind the dco and cla/signed checks on pull requests (.github/scripts/contrib_check.py)."""
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("contrib_check", ROOT / ".github/scripts/contrib_check.py")
cc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cc)

ALLOW = {"itguruhaseeb"}


def commit(sha, login, email, message, parents=1):
    return {"sha": sha * 7, "author": {"login": login} if login else None, "parents": [{}] * parents,
            "commit": {"author": {"name": login or "someone", "email": email}, "message": message}}


def test_dco_wants_a_sign_off_for_the_author_email():
    ok = commit("a", "nilay", "n@x.dev", "Fix try count\n\nSigned-off-by: Nilay <n@x.dev>")
    other_email = commit("b", "nilay", "n@x.dev", "Fix\n\nSigned-off-by: Nilay <someone@else.dev>")
    none = commit("c", "nilay", "n@x.dev", "Fix")
    case = commit("d", "nilay", "N@X.dev", "Fix\n\nsigned-off-by: Nilay <n@x.DEV>")
    problems = cc.dco_problems([ok, other_email, none, case], ALLOW)
    assert [p[:7] for p in problems] == ["bbbbbbb", "ccccccc"]


def test_dco_skips_the_maintainer_bots_and_merge_commits():
    commits = [commit("a", "itguruhaseeb", "h@x.dev", "Work"),
               commit("b", "dependabot[bot]", "bot@x.dev", "Bump"),
               commit("c", "nilay", "n@x.dev", "Merge main", parents=2)]
    assert cc.dco_problems(commits, ALLOW) == []


def test_cla_lists_each_unsigned_author_once():
    commits = [commit("a", "nilay", "n@x.dev", "1"), commit("b", "Nilay", "n@x.dev", "2"),
               commit("c", "sam", "s@x.dev", "3"), commit("d", "itguruhaseeb", "h@x.dev", "4"),
               commit("e", None, "ghost@x.dev", "5")]
    need, unlinked = cc.cla_missing(commits, {"sam"}, ALLOW)
    assert need == ["nilay"]
    assert unlinked == ["eeeeeee (ghost@x.dev)"]


def test_the_sign_line_is_matched_on_its_own_line():
    assert cc.is_sign_comment("I have read the CLA and I agree to it.")
    assert cc.is_sign_comment("Thanks!\n  i have read the cla and i agree to it  \n")
    assert cc.is_sign_comment("I have read the CLA and I agree to it")
    assert not cc.is_sign_comment("I have not read the CLA and I agree to it.")
    assert not cc.is_sign_comment("Do I say: I have read the CLA and I agree to it.?")


def test_the_allowlist_and_agreement_files_agree_with_the_check():
    assert "itguruhaseeb" in cc.load_allowlist()
    assert cc.cla_version() == "1.0"
    assert cc.SIGN_LINE in (ROOT / "CLA.md").read_text()
    assert cc.SIGN_LINE.rstrip(".") in (ROOT / ".github/scripts/contrib_check.py").read_text()


class FakeGitHub:
    """Stands in for the GitHub API: a pull request by nilay, comments, statuses and the signatures file."""

    def __init__(self, sigs=None):
        self.sigs, self.comments, self.statuses, self.writes = sigs, [], [], 0

    def call(self, method, path, body=None):
        if path.startswith("pulls/7/commits"):
            return [commit("a", "nilay", "n@x.dev", "Fix\n\nSigned-off-by: Nilay <n@x.dev>")]
        if path == "pulls/7":
            return {"state": "open", "head": {"sha": "f" * 40}}
        if path.startswith("pulls?"):   # lookup by branch, for a pull request from a fork
            self.lookups = getattr(self, "lookups", []) + [path]
            return [{"number": 7}] if "head=nilay%3Afix" in path else []
        if path.startswith("contents/signatures.json"):
            if method == "PUT":
                import base64, json
                self.sigs = json.loads(base64.b64decode(body["content"]))
                self.writes += 1
                return {}
            if self.sigs is None:
                return None
            import base64, json
            return {"content": base64.b64encode(json.dumps(self.sigs).encode()).decode(), "sha": "s1"}
        if path.startswith("git/ref/heads/cla-signatures"):
            return {"object": {"sha": "x"}} if self.sigs is not None else None
        if path == "":
            return {"default_branch": "main"}
        if path.startswith("git/ref/heads/main"):
            return {"object": {"sha": "m" * 40}}
        if path == "git/refs":
            return {}
        if path.startswith("statuses/"):
            self.statuses.append(body)
            return {}
        if path.startswith("issues/7/comments"):
            if method == "POST":
                self.comments.append({"id": len(self.comments) + 1, "body": body["body"]})
                return {}
            return self.comments
        if path.startswith("issues/comments/"):
            cid = int(path.rsplit("/", 1)[1])
            self.comments[cid - 1]["body"] = body["body"]
            return {}
        raise AssertionError(f"unexpected call {method} {path}")


def run(monkeypatch, tmp_path, fake, event):
    import json
    p = tmp_path / "event.json"
    p.write_text(json.dumps(event))
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(p))
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    monkeypatch.setattr(cc.GitHub, "call", lambda self, *a, **k: fake.call(*a, **k))
    return cc.run_cla()


def test_a_new_contributor_is_asked_then_signs_by_comment(monkeypatch, tmp_path):
    fake = FakeGitHub()
    pr_event = {"pull_request": {"number": 7, "head": {"sha": "f" * 40}}}
    assert run(monkeypatch, tmp_path, fake, pr_event) == 0
    assert fake.statuses[-1]["state"] == "failure" and fake.statuses[-1]["context"] == "cla/signed"
    assert "@nilay" in fake.comments[0]["body"] and cc.SIGN_LINE in fake.comments[0]["body"]

    # someone else cannot sign for nilay
    other = {"issue": {"number": 7, "pull_request": {}}, "comment": {
        "body": cc.SIGN_LINE, "user": {"login": "mallory", "id": 9}, "created_at": "t", "html_url": "u"}}
    run(monkeypatch, tmp_path, fake, other)
    assert fake.writes == 0 and fake.statuses[-1]["state"] == "failure"

    sign = {"issue": {"number": 7, "pull_request": {}}, "comment": {
        "body": cc.SIGN_LINE, "user": {"login": "nilay", "id": 42}, "created_at": "2026-12-30T00:00:00Z",
        "html_url": "https://github.com/o/r/pull/7#issuecomment-1"}}
    run(monkeypatch, tmp_path, fake, sign)
    assert fake.writes == 1 and fake.sigs[0]["login"] == "nilay" and fake.sigs[0]["cla_version"] == "1.0"
    assert fake.statuses[-1]["state"] == "success"
    assert len(fake.comments) == 1 and "has signed" in fake.comments[0]["body"]

    # signing again changes nothing; a later pull request is green from the start
    run(monkeypatch, tmp_path, fake, sign)
    assert fake.writes == 1
    run(monkeypatch, tmp_path, fake, pr_event)
    assert fake.statuses[-1]["state"] == "success"


def test_a_comment_on_a_plain_issue_is_ignored(monkeypatch, tmp_path):
    fake = FakeGitHub()
    assert run(monkeypatch, tmp_path, fake, {"issue": {"number": 7}, "comment": {"body": cc.SIGN_LINE}}) == 0
    assert fake.statuses == [] and fake.comments == []


def test_a_finished_dco_run_sets_the_status_on_its_pull_request(monkeypatch, tmp_path):
    fake = FakeGitHub()
    same_repo = {"workflow_run": {"head_sha": "f" * 40, "pull_requests": [{"number": 7}]}}
    run(monkeypatch, tmp_path, fake, same_repo)
    assert fake.statuses[-1]["state"] == "failure" and "@nilay" in fake.comments[0]["body"]


def test_a_pull_request_from_a_fork_is_found_by_its_branch(monkeypatch, tmp_path):
    fake = FakeGitHub()
    fork = {"workflow_run": {"head_sha": "f" * 40, "pull_requests": [], "head_branch": "fix",
                             "head_repository": {"owner": {"login": "nilay"}}}}
    run(monkeypatch, tmp_path, fake, fork)
    assert fake.lookups == ["pulls?state=open&head=nilay%3Afix"]
    assert fake.statuses[-1]["context"] == "cla/signed"


def test_a_run_for_an_old_commit_or_no_pull_request_changes_nothing(monkeypatch, tmp_path):
    fake = FakeGitHub()
    old = {"workflow_run": {"head_sha": "0" * 40, "pull_requests": [{"number": 7}]}}
    assert run(monkeypatch, tmp_path, fake, old) == 0
    push = {"workflow_run": {"head_sha": "f" * 40, "pull_requests": [], "head_branch": "main",
                             "head_repository": {"owner": {"login": "o"}}}}
    assert run(monkeypatch, tmp_path, fake, push) == 0
    assert fake.statuses == [] and fake.comments == []
