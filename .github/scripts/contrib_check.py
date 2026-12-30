"""Checks every pull request from an outside contributor before it can merge.

  dco  Every commit carries a `Signed-off-by:` line for its author (see DCO).
  cla  Every commit author has signed the contributor agreement (see CLA.md).

A contributor signs the agreement once, by commenting the sign line on a pull request.
Signatures live on the `cla-signatures` branch, one JSON file, with who signed, when and where.

Standard library only. The `cla` check runs when a pull request's `dco` run finishes
(`workflow_run`) and on `issue_comment`, from the default branch: it never checks out or runs
code from the pull request.
"""
from __future__ import annotations

import base64
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

SIGN_LINE = "I have read the CLA and I agree to it."
STATUS_CONTEXT = "cla/signed"
SIG_BRANCH = "cla-signatures"
SIG_FILE = "signatures.json"
MARKER = "<!-- contributor-agreement-check -->"
HERE = Path(__file__).resolve().parent
ALLOWLIST = HERE.parent / "cla" / "allowlist.txt"
SIGNOFF = re.compile(r"^Signed-off-by:\s*(.+?)\s*<([^<>\s]+)>\s*$", re.M | re.I)


# ------------------------------------------------------------------ pure rules (tested in tests/)

def allowlisted(login: str, allow: set[str]) -> bool:
    return login.lower() in allow or login.lower().endswith("[bot]")


def load_allowlist(path: Path = ALLOWLIST) -> set[str]:
    if not path.exists():
        return set()
    return {ln.strip().lower() for ln in path.read_text().splitlines() if ln.strip() and not ln.startswith("#")}


def is_sign_comment(body: str) -> bool:
    return any(ln.strip().rstrip(".").lower() == SIGN_LINE.rstrip(".").lower() for ln in body.splitlines())


def dco_problems(commits: list[dict], allow: set[str]) -> list[str]:
    """One line per commit that lacks a sign-off for its own author email."""
    out = []
    for c in commits:
        login = (c.get("author") or {}).get("login") or ""
        if login and allowlisted(login, allow):
            continue
        info = c["commit"]
        if len(c.get("parents") or []) > 1:   # a merge commit carries no new work of its own
            continue
        email = (info["author"].get("email") or "").lower()
        signed = {m[1].lower() for m in SIGNOFF.findall(info.get("message") or "")}
        if email not in signed:
            out.append(f"{c['sha'][:7]} by {info['author'].get('name') or login or 'unknown'} <{email}> "
                       f"has no `Signed-off-by:` line for that email")
    return out


def cla_missing(commits: list[dict], signed: set[str], allow: set[str]) -> tuple[list[str], list[str]]:
    """(logins that still have to sign, commits whose author has no GitHub account)."""
    need, unlinked = [], []
    for c in commits:
        login = (c.get("author") or {}).get("login")
        if not login:
            unlinked.append(f"{c['sha'][:7]} ({c['commit']['author'].get('email') or 'no email'})")
            continue
        if allowlisted(login, allow) or login.lower() in signed or login.lower() in {n.lower() for n in need}:
            continue
        need.append(login)
    return need, unlinked


# ------------------------------------------------------------------ GitHub calls

class GitHub:
    def __init__(self):
        self.api = os.environ.get("GITHUB_API_URL", "https://api.github.com")
        self.repo = os.environ["GITHUB_REPOSITORY"]
        self.token = os.environ["GITHUB_TOKEN"]

    def call(self, method: str, path: str, body: dict | None = None):
        url = path if path.startswith("http") else f"{self.api}/repos/{self.repo}/{path}"
        req = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": f"Bearer {self.token}",
                                              "Accept": "application/vnd.github+json",
                                              "X-GitHub-Api-Version": "2022-11-28"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                raw = r.read()
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            raise

    def commits(self, pr: int) -> list[dict]:
        out, page = [], 1
        while True:
            batch = self.call("GET", f"pulls/{pr}/commits?per_page=100&page={page}") or []
            out += batch
            if len(batch) < 100:
                return out
            page += 1

    def signatures(self) -> tuple[list[dict], str | None]:
        got = self.call("GET", f"contents/{SIG_FILE}?ref={SIG_BRANCH}")
        if not got:
            return [], None
        return json.loads(base64.b64decode(got["content"])), got["sha"]

    def save_signatures(self, sigs: list[dict], sha: str | None, who: str) -> None:
        if self.call("GET", f"git/ref/heads/{SIG_BRANCH}") is None:
            base = self.call("GET", "")["default_branch"]
            head = self.call("GET", f"git/ref/heads/{base}")["object"]["sha"]
            self.call("POST", "git/refs", {"ref": f"refs/heads/{SIG_BRANCH}", "sha": head})
        body = {"message": f"Contributor agreement signed by {who}", "branch": SIG_BRANCH,
                "content": base64.b64encode((json.dumps(sigs, indent=2) + "\n").encode()).decode()}
        if sha:
            body["sha"] = sha
        self.call("PUT", f"contents/{SIG_FILE}", body)

    def status(self, sha: str, ok: bool, text: str, pr: int) -> None:
        self.call("POST", f"statuses/{sha}", {
            "state": "success" if ok else "failure", "context": STATUS_CONTEXT, "description": text[:139],
            "target_url": f"https://github.com/{self.repo}/blob/main/CLA.md"})

    def note(self, pr: int, text: str, only_update: bool = False) -> None:
        """Keep one bot comment on the pull request up to date. only_update: never start a new one."""
        mine = [c for c in (self.call("GET", f"issues/{pr}/comments?per_page=100") or []) if MARKER in (c.get("body") or "")]
        if only_update and not mine:
            return
        body = f"{MARKER}\n{text}"
        if mine:
            if mine[0]["body"] != body:
                self.call("PATCH", f"issues/comments/{mine[0]['id']}", {"body": body})
        else:
            self.call("POST", f"issues/{pr}/comments", {"body": body})


# ------------------------------------------------------------------ the two checks

def run_dco() -> int:
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    gh = GitHub()
    problems = dco_problems(gh.commits(event["pull_request"]["number"]), load_allowlist())
    if not problems:
        print("Every commit is signed off.")
        return 0
    print("These commits need a sign-off (see the DCO file and CONTRIBUTING.md):")
    for p in problems:
        print("  " + p)
    print("\nFix: git commit --amend -s for the last commit, or git rebase --signoff main for all of them, then push.")
    return 1


def pr_for_run(gh, run: dict) -> tuple[int, str] | None:
    """The open pull request a finished dco run was for, and its head commit.

    GitHub leaves run["pull_requests"] empty for a pull request from a fork, so then the
    pull request is looked up by its branch. Either way, it counts only if its head is the
    commit the run checked."""
    head = run["head_sha"]
    numbers = [p["number"] for p in run.get("pull_requests") or []]
    if not numbers:
        owner = ((run.get("head_repository") or {}).get("owner") or {}).get("login", "")
        branch = run.get("head_branch") or ""
        if not owner or not branch:
            return None
        query = urllib.parse.urlencode({"state": "open", "head": f"{owner}:{branch}"})
        numbers = [p["number"] for p in gh.call("GET", f"pulls?{query}")]
    for number in numbers:
        pull = gh.call("GET", f"pulls/{number}")
        if pull["state"] == "open" and pull["head"]["sha"] == head:
            return number, head
    return None


def run_cla() -> int:
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    gh = GitHub()
    if "pull_request" in event:
        pr = event["pull_request"]["number"]
        head = event["pull_request"]["head"]["sha"]
    elif "pull_request" in (event.get("issue") or {}):
        pr = event["issue"]["number"]
        head = gh.call("GET", f"pulls/{pr}")["head"]["sha"]
    elif "workflow_run" in event:
        found = pr_for_run(gh, event["workflow_run"])
        if not found:
            return 0   # the run was not for an open pull request
        pr, head = found
    else:
        return 0   # a comment on a plain issue
    allow = load_allowlist()
    commits = gh.commits(pr)
    sigs, sha = gh.signatures()
    signed = {s["login"].lower() for s in sigs}

    comment = event.get("comment")
    if comment and is_sign_comment(comment.get("body") or ""):
        login = comment["user"]["login"]
        authors = {((c.get("author") or {}).get("login") or "").lower() for c in commits}
        if login.lower() in authors:
            for attempt in range(5):   # two signatures at once: the second write sees a stale file and retries
                if login.lower() in signed:
                    break
                sigs.append({"login": login, "id": comment["user"]["id"], "signed_at": comment["created_at"],
                             "pull_request": pr, "comment": comment["html_url"], "cla_version": cla_version()})
                try:
                    gh.save_signatures(sigs, sha, login)
                    signed.add(login.lower())
                    print(f"Recorded the agreement for {login}.")
                    break
                except urllib.error.HTTPError as e:
                    if e.code not in (409, 422) or attempt == 4:
                        raise
                    sigs, sha = gh.signatures()
                    signed = {s["login"].lower() for s in sigs}

    need, unlinked = cla_missing(commits, signed, allow)
    if not need and not unlinked:
        gh.status(head, True, "Every author has signed the contributor agreement.", pr)
        gh.note(pr, "Thanks. Every author of this pull request has signed the contributor agreement.", only_update=True)
        return 0
    lines = ["Thanks for the pull request. Before it can be merged, each author signs the "
             "[contributor agreement](../blob/main/CLA.md) once."]
    if need:
        lines += ["", "Still to sign: " + ", ".join(f"@{n}" for n in need), "",
                  "To sign, read [CLA.md](../blob/main/CLA.md), then post this line as a comment here:", "",
                  "```", SIGN_LINE, "```"]
    if unlinked:
        lines += ["", "These commits use an email that is not linked to a GitHub account, so the check cannot tell who "
                      "wrote them. Add the email to your GitHub account, or recommit with one that is: "
                  + ", ".join(unlinked)]
    gh.note(pr, "\n".join(lines))
    gh.status(head, False, f"Contributor agreement not signed yet by {len(need) + len(unlinked)} author(s).", pr)
    return 0   # the status is the gate; the job itself stays green


def cla_version() -> str:
    m = re.search(r"Version\s+([0-9.]+)", (HERE.parent.parent / "CLA.md").read_text())
    return m[1] if m else "unknown"


if __name__ == "__main__":
    sys.exit({"dco": run_dco, "cla": run_cla}[sys.argv[1]]())
