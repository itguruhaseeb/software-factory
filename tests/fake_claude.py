"""A stand-in for the Claude Code process. It lets the tests drive `agent = "claude"` with no model and no key.

The real Claude Agent SDK runs. Only the process at the far end of its pipe is
replaced. This transport answers the SDK's `initialize` request, asks the SDK
to run the registered hooks around every tool call, carries the call out when
the hooks allow it, and ends with a result message. When a hook answers
"continue": false, it ends the session there, as the hooks reference says the
real process does. `ignores_stop=True` gives a process that goes on anyway, to
prove that the factory then closes it.

The tool calls come from the same script files that drive `agent = "scripted"`.
So one script can be replayed two ways: straight through the guard, and through
the SDK's hook protocol. Both must tell the same story.

The SDK calls its transport interface internal. If a new SDK release breaks this
file, fix the fake first, then check that `factory/agents.py` still reads results
and errors the way the new release sends them.
"""
from __future__ import annotations

import asyncio
import contextvars
import json

import claude_agent_sdk
from claude_agent_sdk import Transport

from factory import agents

CURRENT_JOB: contextvars.ContextVar = contextvars.ContextVar("fake_claude_job", default=None)
SESSION = "fake-session"


class StopSession(Exception):
    """A hook answered "continue": false. The process ends the session."""


class FakeClaudeCode(Transport):
    def __init__(self, job, options, result=None, hang=None, connect_error=None, ignores_stop=False):
        self.job, self.options = job, options
        self.result_override = dict((result(job) if callable(result) else result) or {})
        # an error result normally means the model never answered. With after_work the work is done first.
        self.after_work = bool(self.result_override.pop("after_work", False))
        self.hang = bool(hang(job)) if callable(hang) else bool(hang)
        self.connect_error = connect_error
        self.ignores_stop = ignores_stop     # seconds per call for a process that goes on after a hook told it to stop
        self.hooks: dict = {}
        self.prompt = None
        self.denied: list[tuple[str, dict, str]] = []
        self.stops: list[dict] = []          # every hook answer that told the process to stop, as it came over the wire
        self.asked = 0                       # tool calls the process asked for
        self.closed = False                  # the SDK closed the pipe: a real process would be gone now
        self._out: asyncio.Queue = asyncio.Queue()
        self._waiting: dict[str, asyncio.Future] = {}
        self._task: asyncio.Task | None = None
        self._ready = False
        self._n = 0

    # ---------------------------------------------------------------- what the SDK calls

    async def connect(self) -> None:
        if self.connect_error is not None:
            raise self.connect_error
        self._ready = True

    def is_ready(self) -> bool:
        return self._ready

    async def write(self, data: str) -> None:
        for raw in data.splitlines():
            if not raw.strip():
                continue
            msg = json.loads(raw)
            kind = msg.get("type")
            if kind == "control_request":
                request = msg.get("request", {})
                if request.get("subtype") == "initialize":
                    self.hooks = request.get("hooks") or {}
                await self._send({"type": "control_response",
                                  "response": {"subtype": "success", "request_id": msg["request_id"], "response": {}}})
            elif kind == "control_response":
                response = msg.get("response", {})
                waiting = self._waiting.pop(response.get("request_id"), None)
                if waiting is not None and not waiting.done():
                    waiting.set_result(response)
            elif kind == "user":
                self.prompt = msg["message"]["content"]
                self._task = asyncio.create_task(self._run())

    async def read_messages(self):
        while True:
            msg = await self._out.get()
            if msg is None:
                return
            yield msg

    async def end_input(self) -> None:
        await self._out.put(None)  # the process exits when its input closes

    async def close(self) -> None:
        self._ready = False
        self.closed = True
        if self._task is not None and not self._task.done():
            self._task.cancel()
        await self._out.put(None)

    # ---------------------------------------------------------------- the pretend process

    async def _send(self, msg: dict) -> None:
        await self._out.put(msg)

    async def _hook(self, event: str, tool: str, tool_input: dict, tool_use_id: str) -> dict:
        """Ask the SDK to run every hook registered for this event, as the real process does."""
        reply: dict = {}
        for matcher in self.hooks.get(event, []):
            for callback_id in matcher.get("hookCallbackIds", []):
                self._n += 1
                request_id = f"fake_{self._n}"
                answer = self._waiting[request_id] = asyncio.get_running_loop().create_future()
                await self._send({
                    "type": "control_request", "request_id": request_id,
                    "request": {"subtype": "hook_callback", "callback_id": callback_id, "tool_use_id": tool_use_id,
                                "input": {"hook_event_name": event, "session_id": SESSION, "cwd": str(self.job.cwd),
                                          "tool_name": tool, "tool_input": tool_input, "tool_use_id": tool_use_id}},
                })
                response = await answer
                if response.get("subtype") == "error":
                    raise RuntimeError(f"the SDK could not run the {event} hook: {response.get('error')}")
                reply = response.get("response") or {}
                if reply.get("continue") is False:
                    self.stops.append(reply)
                if reply.get("hookSpecificOutput", {}).get("permissionDecision") == "deny":
                    return reply
        return reply

    async def _run(self) -> None:
        job = self.job
        base = {"type": "result", "duration_ms": 1, "duration_api_ms": 1, "session_id": SESSION}
        try:
            if self.hang:
                await asyncio.Event().wait()
            script, script_dir = agents.load_script(job.cfg, job.repo)
            entry = agents._pick(script, job) or {}
            lines: list[str] = []
            n = 0

            async def call(action: dict) -> tuple[bool, str]:
                nonlocal n
                n += 1
                tool, tool_input = action.get("tool", ""), agents._tool_input(action)
                tool_input = _as_the_cli_sends(tool, tool_input, job.cwd)
                tool_use_id = f"toolu_fake_{job.role}_{job.feature_id}_{n}"
                self.asked = n
                reply = await self._hook("PreToolUse", tool, tool_input, tool_use_id)
                decision = reply.get("hookSpecificOutput", {})
                if decision.get("permissionDecision") == "deny":
                    reason = decision.get("permissionDecisionReason", "")
                    self.denied.append((tool, tool_input, reason))
                    lines.append(f"DENIED {tool}: {reason}")
                    if reply.get("continue") is False and not self.ignores_stop:
                        raise StopSession(reply.get("stopReason", ""))
                    if self.ignores_stop:   # it goes on: the next model call takes this long
                        await asyncio.sleep(float(self.ignores_stop))
                    return False, lines[-1]
                ok, line = await asyncio.to_thread(agents._do, action, job, script_dir)
                await self._hook("PostToolUse", tool, tool_input, tool_use_id)
                lines.append(line)
                return ok, line

            # an error result with no work: the model never answered, so no tool call ran
            failed_at_once = bool(self.result_override.get("is_error")) and not self.after_work
            structured = None
            try:
                for action in ([] if failed_at_once else entry.get("actions", [])):
                    await call(action)
                if job.role == "inspector":
                    reasons = list(entry.get("reasons", []))
                    for check in ([] if failed_at_once else entry.get("checks", [])):
                        ok, line = await call({"tool": "Bash", "command": check["command"]})
                        if not ok:
                            reasons.append(f"{check.get('name', check['command'])}: {line.splitlines()[-1][:300]}")
                    structured = {"verdict": "fail" if reasons else entry.get("verdict", "pass"), "reasons": reasons}
            except StopSession:
                structured = None   # the session ended where the hook stopped it: no more calls, no verdict
            result = {**base, "subtype": "success", "is_error": False, "num_turns": n,
                      "total_cost_usd": agents.script_cost(entry, n), "result": "\n".join(lines),
                      "structured_output": structured}
            result.update(self.result_override)
            await self._send(result)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # show the cause in the run text instead of hanging the test
            await self._send({**base, "subtype": "error_during_execution", "is_error": True, "num_turns": 0,
                              "result": f"the fake process failed: {type(e).__name__}: {e}"})


PATH_KEYS = ("file_path", "notebook_path")


def _as_the_cli_sends(tool: str, tool_input: dict, cwd) -> dict:
    """The Claude Code CLI names every file by its full path (Write and Edit take no other kind)."""
    out = dict(tool_input)
    for key in PATH_KEYS:
        value = out.get(key)
        if isinstance(value, str) and value and not value.startswith("/"):
            out[key] = f"{str(cwd).rstrip('/')}/{value}"
    return out


def install(monkeypatch, **faults) -> list[FakeClaudeCode]:
    """Make `agent = "claude"` talk to the fake process. Returns the list of processes started, in order."""
    real_query, real_run = claude_agent_sdk.query, agents._run_claude
    started: list[FakeClaudeCode] = []

    async def run_with_job(job):
        token = CURRENT_JOB.set(job)
        try:
            return await real_run(job)
        finally:
            CURRENT_JOB.reset(token)

    def query(*, prompt, options=None, transport=None):
        fake = FakeClaudeCode(CURRENT_JOB.get(), options, **faults)
        started.append(fake)
        return real_query(prompt=prompt, options=options, transport=fake)

    monkeypatch.setattr(agents, "_run_claude", run_with_job)
    monkeypatch.setattr(claude_agent_sdk, "query", query)
    return started
