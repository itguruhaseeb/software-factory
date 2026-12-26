"""Limits that stop a run that is going wrong, before it spends more.

LoopWatch   sees every tool call one agent asks for. The same call, or the same
            short cycle of calls, `loop_limit` times in a row is a loop. The call
            that completes the first loop is refused and the agent is told why.
            A second loop in the same run stops the run.
RunBudget   holds the money for one `factory run`. Work starts only when its
            whole limit fits in what is left, so agents that run at the same
            time cannot spend more than the run limit between them.

Both are plain code. No prompt can change them.
"""
from __future__ import annotations

import asyncio
import json

MAX_CYCLE = 4   # the longest cycle of calls the loop check looks for (A B C D, A B C D, ...)
_CENT = 1e-9    # float noise, far below one cent


def _short(tool: str, tool_input: dict) -> str:
    """A few words that name one call, for messages and the audit log."""
    what = tool_input.get("command") or tool_input.get("file_path") or tool_input.get("pattern") or ""
    what = " ".join(str(what).split())
    return f"{tool}: {what[:120]}" if what else tool


class LoopWatch:
    """Counts repeated tool calls in one agent run. One watch per run."""

    def __init__(self, limit: int = 3):
        self.limit = int(limit)             # 0 turns the check off
        self.loops = 0                      # how many times the check fired in this run
        self.stopped = ""                   # why the run must stop. Empty while it may go on.
        self.notify = None                  # called once when the run must stop (the SDK runner sets it)
        self._calls: list[str] = []
        self._names: list[str] = []

    def _cycle(self) -> int:
        """The length of the cycle that the last calls repeat `limit` times in a row, or 0."""
        for size in range(1, MAX_CYCLE + 1):
            need = size * self.limit
            if len(self._calls) < need:
                return 0
            tail = self._calls[-need:]
            if tail == tail[:size] * self.limit:
                return size
        return 0

    def see(self, tool: str, tool_input: dict | None) -> str:
        """Record one call the agent asks for. Returns "" when it may run, or the reason it is refused.

        Every asked call counts, also one that the guard refuses: an agent that
        asks for a blocked command again and again is in a loop too.
        """
        if self.limit < 2:
            return ""
        tool_input = tool_input or {}
        self._calls.append(json.dumps([tool, tool_input], sort_keys=True, default=str))
        self._names.append(_short(tool, tool_input))
        keep = MAX_CYCLE * self.limit   # older calls cannot be part of a loop that ends now
        del self._calls[:-keep], self._names[:-keep]
        size = self._cycle()
        if not size:
            return ""
        self.loops += 1
        what = self._names[-1] if size == 1 else " then ".join(self._names[-size:])
        shape = "the same call" if size == 1 else f"the same {size} calls"
        if self.loops == 1:
            return (f"Loop: {shape} {self.limit} times in a row, with nothing else in between ({what}). "
                    "The call was not run again. Change your approach. If you are waiting for something, "
                    "wait inside one command. The next loop stops this run.")
        self.stopped = f"{shape} again and again, after one warning ({what})"
        if self.notify is not None:
            self.notify()
        return f"Loop: {shape} again ({what}). This run is stopped."


class RunBudget:
    """The money for one `factory run`, shared by every agent in it."""

    def __init__(self, limit: float):
        self.limit = float(limit)
        self.held = 0.0      # set aside for work that is running now
        self.counted = 0.0   # booked against the limit: real cost, or the agent's whole limit when the cost is unknown
        self._changed = asyncio.Condition()

    @property
    def left(self) -> float:
        return max(0.0, self.limit - self.counted - self.held)

    async def reserve(self, amount: float) -> bool:
        """Set `amount` aside before work starts. Waits while running work may still give money back.

        Returns False when the amount cannot fit in this run any more. The caller
        must then not start the work.
        """
        async with self._changed:
            while True:
                if self.counted + self.held + amount <= self.limit + _CENT:
                    self.held += amount
                    return True
                if self.held <= _CENT:   # nothing is running, so nothing more comes back
                    return False
                await self._changed.wait()

    async def settle(self, amount: float, counted: float) -> None:
        """Give a reservation back and book what the work cost."""
        async with self._changed:
            self.held = max(0.0, self.held - amount)
            self.counted += max(0.0, counted)
            self._changed.notify_all()
