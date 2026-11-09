"""The session budget is the agent's active time (protocol amendment A7, item 4).

An invocation is killed when its *active* time exceeds `task_timeout_s`: wall-clock since it started, minus the time it spent
blocked inside fleet calls (lease waits, land_submit, land_wait, any `mcp__fleet__*` call), read from the stream-json
`tool_use` and `tool_result` timestamps. The container's own `timeout` is only a safety stop at HARD_FACTOR times the budget.
Setups without fleet have no such calls, so their active time is their wall time; their landing step runs in the harness
after the session ends and is never inside an invocation.

`Budget` reads the log as it grows and is pure apart from that (the clock is passed in); `watch` drives it against a process.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Callable

import friendliness

FLEET_TOOL = friendliness.FLEET_TOOL
HARD_FACTOR = 4          # the safety stop: four budgets of wall time, however much of it was blocked
POLL_S = 1.0
KILL_GRACE_S = 20.0      # after TERM, how long before KILL

# Run inside the agent container to signal an invocation. The entry script is `exec timeout ... claude -p ... --session-id|--resume SESSION`,
# so the processes whose command line names the session are timeout and claude; the shell running this script is skipped by name.
KILL_SCRIPT = (
    'S="$1"; SIG="$2"; for d in /proc/[0-9]*; do p=${d#/proc/}; c=$(tr "\\000" " " < $d/cmdline 2>/dev/null) || continue; '
    'case "$c" in "sh "*|"tr "*|"") continue;; *"$S"*) kill -$SIG $p 2>/dev/null;; esac; done; true'
)


def _union_s(intervals: list[tuple[float, float]]) -> float:
    """Total length covered by the intervals: parallel fleet calls are blocked once, not twice."""
    total, end = 0.0, None
    for a, b in sorted(intervals):
        if end is None or a > end:
            total += b - a
            end = b
        elif b > end:
            total += b - end
            end = b
    return total


class Budget:
    def __init__(self, log: Path, started: float, limit_s: float, hard_s: float | None = None) -> None:
        self.log, self.started, self.limit_s = log, started, limit_s
        self.hard_s = hard_s if hard_s is not None else limit_s * HARD_FACTOR
        self._offset, self._tail = 0, b""
        self._open: dict[str, float] = {}
        self._closed: list[tuple[float, float]] = []

    def poll(self, now: float) -> None:
        """Read what the log gained since the last poll. A call whose timestamp is missing counts from when it was first read."""
        try:
            with open(self.log, "rb") as f:
                f.seek(self._offset)
                data = f.read()
        except OSError:
            return
        self._offset += len(data)
        *lines, self._tail = (self._tail + data).split(b"\n")
        for raw in lines:
            try:
                ev = json.loads(raw)
            except ValueError:
                continue
            if ev.get("type") not in ("assistant", "user"):
                continue
            at = friendliness.when(ev.get("timestamp"))
            at = now if at is None else min(at, now)
            content = (ev.get("message") or {}).get("content")
            for block in content if isinstance(content, list) else []:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "tool_use" and str(block.get("name", "")).startswith(FLEET_TOOL):
                    self._open[block["id"]] = max(at, self.started)
                elif block.get("type") == "tool_result" and block.get("tool_use_id") in self._open:
                    t0 = self._open.pop(block["tool_use_id"])
                    self._closed.append((t0, max(at, t0)))

    def blocked_s(self, now: float) -> float:
        return _union_s([*self._closed, *((t0, max(now, t0)) for t0 in self._open.values())])

    def active_s(self, now: float) -> float:
        return max(0.0, (now - self.started) - self.blocked_s(now))

    def expired(self, now: float) -> str | None:
        """Why the invocation must stop now: its active budget is spent, or the safety stop has come."""
        if now - self.started >= self.hard_s:
            return "hard_stop"
        return "active_budget" if self.active_s(now) > self.limit_s else None


def watch(alive: Callable[[], bool], wait: Callable[[float], None], budget: Budget, kill: Callable[[str], None],
          clock: Callable[[], float] = time.time) -> dict:
    """Poll until the process ends; stop it (TERM, then KILL after a grace) the moment the budget says so.
    `wait(seconds)` returns early when the process ends. Returns active_s, blocked_s and who ended it."""
    killed_by, term_at = None, None
    while alive():
        now = clock()
        budget.poll(now)
        if killed_by is None:
            killed_by = budget.expired(now)
            if killed_by:
                kill("TERM")
                term_at = now
        elif now - term_at >= KILL_GRACE_S:
            kill("KILL")
            term_at = now
        wait(POLL_S)
    end = clock()
    budget.poll(end)
    return {"active_s": round(budget.active_s(end), 2), "blocked_s": round(budget.blocked_s(end), 2), "killed_by": killed_by,
            "active_limit_s": budget.limit_s, "hard_stop_s": budget.hard_s}
