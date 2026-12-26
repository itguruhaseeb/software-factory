"""Agent SDK hook callbacks: the control plane around each agent.

PreToolUse  -> the loop check and factory.guard decide. A deny is final; the prompt
               cannot undo it. Every deny is written to the audit log with blocked: true.
               A second loop in one run also tells the process to stop.
PostToolUse -> every tool call that ran is written to the audit log.

The audit log lives in the main repository (.factory/audit.jsonl), not in the
builder's worktree, so it outlives the worktree and no agent can edit it.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from .guard import Policy, check_tool
from .limits import LoopWatch


def audit_record(role: str, feature_id: str, tool_name, tool_input: dict, tool_use_id=None,
                 session_id=None, blocked: bool = False, reason: str = "") -> dict:
    record = {
        "t": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "role": role,
        "feature": feature_id,
        "tool": tool_name,
        "file": tool_input.get("file_path") or tool_input.get("notebook_path"),
        "command": tool_input.get("command"),
        "id": tool_use_id,
        "session": session_id,
        "blocked": blocked,
    }
    if blocked:
        record["reason"] = reason
    return record


def write_audit(audit_file: Path | None, record: dict) -> None:
    if audit_file is None:
        return
    audit_file.parent.mkdir(parents=True, exist_ok=True)
    with audit_file.open("a") as f:
        f.write(json.dumps(record) + "\n")


def make_pre_tool_use(read_only: bool, allowed_registries: list[str] | None = None, policy: Policy | None = None,
                      audit_file: Path | None = None, role: str = "", feature_id: str = "",
                      watch: LoopWatch | None = None):
    async def pre_tool_use(input_data, tool_use_id, context):
        tool_name = input_data.get("tool_name", "")
        tool_input = input_data.get("tool_input", {}) or {}

        def deny(reason: str, stop: bool = False) -> dict:
            write_audit(audit_file, audit_record(role, feature_id, tool_name, tool_input, tool_use_id,
                                                 input_data.get("session_id"), blocked=True, reason=reason))
            out = {
                "hookSpecificOutput": {
                    "hookEventName": input_data.get("hook_event_name", "PreToolUse"),
                    "permissionDecision": "deny",
                    "permissionDecisionReason": reason,
                }
            }
            if stop:  # the SDK sends continue_ as "continue": the process ends the session
                out["continue_"] = False
                out["stopReason"] = reason
            return out

        loop = watch.see(tool_name, tool_input) if watch is not None else ""
        if loop:
            return deny(loop, stop=bool(watch.stopped))
        verdict = check_tool(tool_name, tool_input, read_only, allowed_registries, policy)
        if verdict.allowed:
            return {}
        return deny(verdict.reason)

    return pre_tool_use


def make_post_tool_use(audit_file: Path, role: str, feature_id: str):
    audit_file.parent.mkdir(parents=True, exist_ok=True)

    async def post_tool_use(input_data, tool_use_id, context):
        tool_input = input_data.get("tool_input", {}) or {}
        write_audit(audit_file, audit_record(role, feature_id, input_data.get("tool_name"), tool_input, tool_use_id,
                                             input_data.get("session_id")))
        return {}

    return post_tool_use


def build_hooks(audit_file: Path, role: str, feature_id: str, read_only: bool,
                allowed_registries: list[str] | None = None, policy: Policy | None = None,
                watch: LoopWatch | None = None):
    from claude_agent_sdk import HookMatcher  # imported late so tests run without the SDK

    pre = make_pre_tool_use(read_only, allowed_registries, policy, audit_file, role, feature_id, watch)
    return {
        "PreToolUse": [HookMatcher(matcher=None, hooks=[pre])],
        "PostToolUse": [HookMatcher(matcher=None, hooks=[make_post_tool_use(audit_file, role, feature_id)])],
    }
