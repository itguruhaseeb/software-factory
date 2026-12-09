#!/usr/bin/env python3
"""Claude Code PreToolUse hook. Exit 2 blocks the tool call; stderr goes back to Claude.

Uses the same rules as the Agent SDK factory (factory/guard.py).
"""
import json
import os
import sys

sys.path.insert(0, os.environ.get("CLAUDE_PROJECT_DIR", "."))
try:
    from pathlib import Path

    from factory.config import Config
    from factory.guard import check_tool
except ImportError:  # the guard file was not copied with the hook
    sys.exit(0)

cfg = Config.load(Path(os.environ.get("CLAUDE_PROJECT_DIR", ".")))
data = json.load(sys.stdin)
verdict = check_tool(data.get("tool_name", ""), data.get("tool_input", {}) or {},
                     allowed_registries=cfg.allowed_registries)
if not verdict.allowed:
    print(verdict.reason, file=sys.stderr)
    sys.exit(2)
sys.exit(0)
