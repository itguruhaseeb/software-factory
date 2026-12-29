"""Requests that come from outside the browser: Slack, and any tool that can send JSON.

Slack: a slash command (`/factory ...`) sends a request in, and the plan comes back to the same
channel with Approve and Reject buttons. The outcome is posted in the same thread.

JSON: `POST /api/requests` with a bearer token. A ticket system, a meeting-notes tool or a
script can send requests this way.

Standard library only. Every Slack call is checked with the app's signing secret.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import threading
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from .. import features as F

SLACK_API = "https://slack.com/api/"
MAX_SKEW = 300          # seconds: Slack's own limit for a replayed request
TITLE_MAX = 200


def split_request(text: str) -> tuple[str, str]:
    """`title :: details`, or a first line and the rest, or one line for both."""
    text = text.strip()
    if "::" in text:
        title, body = (p.strip() for p in text.split("::", 1))
    elif "\n" in text:
        title, body = (p.strip() for p in text.split("\n", 1))
    else:
        title, body = text, text
    title = title[:TITLE_MAX] or body[:TITLE_MAX]
    return title, body or title


@dataclass
class Settings:
    """Read from the environment by `factory serve`. An empty value turns that intake off."""
    slack_signing_secret: str = ""
    slack_bot_token: str = ""
    slack_approvers: frozenset[str] = field(default_factory=frozenset)   # Slack user ids; empty means anyone
    api_token: str = ""
    base_url: str = ""

    @classmethod
    def from_env(cls, env: dict | None = None) -> "Settings":
        env = os.environ if env is None else env
        return cls(
            slack_signing_secret=env.get("SLACK_SIGNING_SECRET", ""),
            slack_bot_token=env.get("SLACK_BOT_TOKEN", ""),
            slack_approvers=frozenset(x.strip() for x in env.get("SLACK_APPROVERS", "").split(",") if x.strip()),
            api_token=env.get("FACTORY_API_TOKEN", ""),
            base_url=env.get("FACTORY_BASE_URL", "").rstrip("/"),
        )


def slack_signature_ok(secret: str, timestamp: str, body: bytes, signature: str, now: float | None = None) -> bool:
    if not secret or not timestamp or not signature:
        return False
    try:
        ts = int(timestamp)
    except ValueError:
        return False
    if abs((now or time.time()) - ts) > MAX_SKEW:
        return False
    base = b"v0:" + timestamp.encode() + b":" + body
    want = "v0=" + hmac.new(secret.encode(), base, hashlib.sha256).hexdigest()
    return hmac.compare_digest(want, signature)


def token_ok(expected: str, header: str) -> bool:
    if not expected or not header.startswith("Bearer "):
        return False
    return hmac.compare_digest(expected.encode(), header[len("Bearer "):].strip().encode())


def _post_json(url: str, token: str, payload: dict) -> dict:
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), method="POST", headers={
        "Content-Type": "application/json; charset=utf-8", "Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read() or b"{}")


class Slack:
    """Slash command in, plan with buttons out, outcome in the same thread."""

    OUTCOMES = {
        "done": "Done. {note}",
        "needs_attention": "Built, but not everything passes. {note}",
        "failed": "Stopped. {note}",
        "rejected": "Rejected by {decided_by}. {note}",
    }

    def __init__(self, app, settings: Settings, post=None, post_url=None, background: bool = True):
        self.app, self.s = app, settings
        self._post = post or (lambda method, payload: _post_json(SLACK_API + method, self.s.slack_bot_token, payload))
        self._post_url = post_url or (lambda url, payload: _post_json(url, self.s.slack_bot_token, payload))
        self._background = background
        app.store.listeners.append(self.on_status)

    @property
    def enabled(self) -> bool:
        return bool(self.s.slack_signing_secret)

    def verify(self, headers, body: bytes) -> bool:
        return slack_signature_ok(self.s.slack_signing_secret, headers.get("X-Slack-Request-Timestamp", ""),
                                  body, headers.get("X-Slack-Signature", ""))

    def link(self, rid: int) -> str:
        return f"{self.s.base_url}/requests/{rid}" if self.s.base_url else f"request #{rid}"

    # ------------------------------------------------------------ in

    def command(self, form: dict) -> dict:
        text = form.get("text", "").strip()
        if not text:
            return {"response_type": "ephemeral",
                    "text": "Tell me what to build, for example: `/factory Expense totals :: Show totals for each category.`"}
        title, body = split_request(text)
        who = form.get("user_name") or form.get("user_id") or "someone on Slack"
        reply_to = json.dumps({"kind": "slack", "channel": form.get("channel_id", ""), "thread_ts": ""})
        rid = self.app.add_request(title, body, "slack", who[:100], reply_to)
        return {"response_type": "in_channel",
                "text": f"Got it. Request #{rid}, *{title}*. I'll post the plan here for approval. {self.link(rid)}"}

    def action(self, payload: dict) -> dict | None:
        """A press of Approve or Reject. Returns the text that replaces the buttons, or None if not ours."""
        acts = payload.get("actions") or []
        if payload.get("type") != "block_actions" or not acts:
            return None
        act = acts[0]
        decision = {"factory_approve": "approve", "factory_reject": "reject"}.get(act.get("action_id", ""))
        if not decision:
            return None
        try:
            rid = int(act.get("value", ""))
        except ValueError:
            return None
        user = payload.get("user") or {}
        uid, name = user.get("id", ""), user.get("username") or user.get("name") or user.get("id", "someone")
        if self.s.slack_approvers and uid not in self.s.slack_approvers:
            self.app.store.event(rid, "step", f"{name} pressed {decision} in Slack but is not an approver.")
            return {"text": f"Only an approver can decide on request #{rid}. Ask one of them.", "keep": True}
        moved = self.app.apply_decision(rid, decision, f"{name} (Slack)", "")
        if not moved:
            r = self.app.store.get(rid)
            return {"text": f"Request #{rid} is already {r['status'].replace('_', ' ') if r else 'gone'}."}
        verb = "approved" if decision == "approve" else "rejected"
        return {"text": f"{name} {verb} the plan for request #{rid}."}

    def respond(self, payload: dict, result: dict) -> None:
        """Answer a button press through Slack's response_url: replace the buttons, or tell only the presser."""
        url = payload.get("response_url", "")
        if not url.startswith("https://hooks.slack.com/"):
            return
        body = ({"response_type": "ephemeral", "replace_original": False, "text": result["text"]} if result.get("keep")
                else {"replace_original": True, "text": result["text"]})
        if self._background:
            threading.Thread(target=self._post_url, args=(url, body), daemon=True).start()
        else:
            self._post_url(url, body)

    # ------------------------------------------------------------ out

    def on_status(self, rid: int, status: str) -> None:
        if not self.s.slack_bot_token:
            return
        r = self.app.store.get(rid)
        if not r or not r["reply_to"]:
            return
        to = json.loads(r["reply_to"])
        if to.get("kind") != "slack" or not to.get("channel"):
            return
        if status == "plan_ready":
            msg = self._plan_message(r)
        elif status in self.OUTCOMES:
            msg = {"text": f"Request #{rid}, {r['title']}: " +
                   self.OUTCOMES[status].format(note=r["note"], decided_by=r["decided_by"] or "someone") +
                   f" {self.link(rid)}"}
        else:
            return
        msg["channel"] = to["channel"]
        if to.get("thread_ts"):
            msg["thread_ts"] = to["thread_ts"]
        self._send(rid, msg, to)

    def _send(self, rid: int, msg: dict, to: dict) -> None:
        def go():
            res = self._post("chat.postMessage", msg)
            if not res.get("ok"):
                self.app.store.event(rid, "error", f"Slack refused the message: {res.get('error', 'no reason given')}")
                return
            if not to.get("thread_ts") and res.get("ts"):   # later notices go in the plan's thread
                to["thread_ts"] = res["ts"]
                self.app.store.set(rid, reply_to=json.dumps(to))
        if self._background:
            threading.Thread(target=go, daemon=True).start()
        else:
            go()

    def _plan_message(self, r: dict) -> dict:
        repo = Path(r["workspace"])
        feats = F.load(repo) if (repo / F.FILE).exists() else []
        lines = "\n".join(f"• *{f.id}* {f.description}" for f in feats[:15])
        more = f"\n…and {len(feats) - 15} more" if len(feats) > 15 else ""
        head = f"The plan for request #{r['id']}, *{r['title']}*, has {len(feats)} features. Approve it to start the build."
        return {
            "text": head,
            "blocks": [
                {"type": "section", "text": {"type": "mrkdwn", "text": f"{head}\n{lines}{more}"}},
                {"type": "actions", "elements": [
                    {"type": "button", "style": "primary", "action_id": "factory_approve", "value": str(r["id"]),
                     "text": {"type": "plain_text", "text": "Approve"}},
                    {"type": "button", "style": "danger", "action_id": "factory_reject", "value": str(r["id"]),
                     "text": {"type": "plain_text", "text": "Reject"}},
                ]},
                {"type": "context", "elements": [{"type": "mrkdwn", "text": self.link(r["id"])}]},
            ],
        }
