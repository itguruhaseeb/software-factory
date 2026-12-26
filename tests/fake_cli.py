#!/usr/bin/env python3
"""A stand-in for the `claude` executable: a real child process for the real SDK transport.

tests/fake_claude.py replaces the SDK's pipe inside the test process. That
proves the protocol, but there is no process to end. This file is the process:
the SDK starts it, talks to it over real pipes, and has to end it for real.

It speaks just enough of the stream-json protocol: it answers `initialize`, takes
the prompt, and then does what FAKE_CLI_MODE says.

  hang    never answers, and goes on after its input closes (a run past the time limit)
  loop    asks for the same Bash call again and again, through the PreToolUse hook.
          With FAKE_CLI_HEEDS_STOP=1 it ends the session when a hook says
          "continue": false. Without it, it goes on, as a process that ignores the stop.

FAKE_CLI_PIDFILE gets one line per process: its pid. FAKE_CLI_IGNORE_TERM=1 makes
it ignore SIGTERM, so only SIGKILL ends it.
"""
import json
import os
import signal
import sys
import time

MODE = os.environ.get("FAKE_CLI_MODE", "hang")
SESSION = "fake-cli-session"


def send(msg: dict) -> None:
    sys.stdout.write(json.dumps(msg) + "\n")
    sys.stdout.flush()


def read():
    """The next message from the SDK, or None when the input is closed."""
    while True:
        line = sys.stdin.readline()
        if not line:
            return None
        if line.strip():
            return json.loads(line)


def result(turns: int, cost: float, text: str) -> None:
    send({"type": "result", "subtype": "success", "is_error": False, "duration_ms": 1, "duration_api_ms": 1,
          "num_turns": turns, "session_id": SESSION, "total_cost_usd": cost, "result": text})


def main() -> int:
    if os.environ.get("FAKE_CLI_PIDFILE"):
        with open(os.environ["FAKE_CLI_PIDFILE"], "a") as f:
            f.write(f"{os.getpid()}\n")
    if os.environ.get("FAKE_CLI_IGNORE_TERM"):
        signal.signal(signal.SIGTERM, signal.SIG_IGN)

    hooks: dict = {}
    while True:                                   # until the prompt arrives
        msg = read()
        if msg is None:
            return 0
        if msg.get("type") == "control_request":
            request = msg.get("request", {})
            if request.get("subtype") == "initialize":
                hooks = request.get("hooks") or {}
            send({"type": "control_response",
                  "response": {"subtype": "success", "request_id": msg["request_id"], "response": {}}})
        elif msg.get("type") == "user":
            break

    if MODE == "hang":
        while True:                               # a turn that never ends, whatever happens to the input
            time.sleep(0.2)

    callback = hooks["PreToolUse"][0]["hookCallbackIds"][0]
    n = 0
    while True:
        n += 1
        call = {"hook_event_name": "PreToolUse", "session_id": SESSION, "cwd": os.getcwd(), "tool_name": "Bash",
                "tool_input": {"command": "./init.sh test"}, "tool_use_id": f"toolu_cli_{n}"}
        send({"type": "control_request", "request_id": f"cli_{n}",
              "request": {"subtype": "hook_callback", "callback_id": callback, "tool_use_id": call["tool_use_id"],
                          "input": call}})
        reply = read()
        if reply is None:                         # the SDK closed the input: a stubborn process still goes on
            while True:
                time.sleep(0.2)
        answer = (reply.get("response") or {}).get("response") or {}
        if answer.get("continue") is False and os.environ.get("FAKE_CLI_HEEDS_STOP"):
            result(n, 0.01 * n, "stopped by a hook")
            return 0
        time.sleep(0.05)                          # the next model call


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BrokenPipeError:
        os._exit(1)
