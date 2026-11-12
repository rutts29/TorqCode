"""Time in which the whole run stalled on the login: at least one agent start was held for the host to renew it, and no agent
was working. Only this is taken out of the times the gate prints (pilot_rules.py); run.json keeps every wait as it happened.

Why not every held moment (reviews/2026-11-12/gate-review.md, finding 2): while agent A is held, agents B to D go on working
and the lane goes on verifying. Subtracting every moment in which at least one start was held erased that work, and more of
it from the longer arm. The example of the review: A held from 100 to 200 s while B works from 100 to 150 s; 50 s are
stalled (150 to 200), not 100.

"Working" is wider than an invocation: an agent works from the moment it takes a task (assigned_s) to the moment the task
ends (ended_s), minus its own held starts. That covers S2's landing step, which runs in the harness after the session ends
(budget.py), as well as S3's, which runs inside the session, so both arms are read alike. Its own wait is not work; the
other agents' tasks are. Before 2026-11-12 runs waited before starting and record no waits: zero.

Inputs are run.json's own records: wall.token_waits ({agent, start_s, end_s}, seconds from the run's start) and the task rows
({agent, assigned_s, ended_s}).
"""
from __future__ import annotations

Span = tuple[float, float]


def _merge(spans: list[Span]) -> list[Span]:
    out: list[Span] = []
    for a, b in sorted(s for s in spans if s[1] > s[0]):
        if out and a <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def _minus(spans: list[Span], cut: list[Span]) -> list[Span]:
    """spans with every part covered by cut removed (both merged)."""
    out: list[Span] = []
    cut = _merge(cut)
    for a, b in _merge(spans):
        cur = a
        for c, d in cut:
            if d <= cur or c >= b:
                continue
            if c > cur:
                out.append((cur, c))
            cur = max(cur, d)
            if cur >= b:
                break
        if cur < b:
            out.append((cur, b))
    return out


def working(waits: list[dict], tasks: list[dict]) -> list[Span]:
    """When at least one agent was working: each task from assigned_s to ended_s, minus its own agent's held starts."""
    held: dict[str, list[Span]] = {}
    for w in waits:
        held.setdefault(w.get("agent"), []).append((w["start_s"], w["end_s"]))
    spans: list[Span] = []
    for t in tasks:
        a, e = t.get("assigned_s"), t.get("ended_s")
        if a is None or e is None:
            continue
        spans += _minus([(a, e)], held.get(t.get("agent"), []))
    return _merge(spans)


def stalls(waits: list[dict], tasks: list[dict]) -> list[Span]:
    """When at least one start was held and no agent was working."""
    return _minus([(w["start_s"], w["end_s"]) for w in waits], working(waits, tasks))


def total(spans: list[Span]) -> float:
    return sum(b - a for a, b in spans)


def before(spans: list[Span], t: float) -> float:
    """Stalled seconds before t."""
    return sum(min(b, t) - a for a, b in spans if a < t)


def of_run(run: dict) -> list[Span]:
    tasks = run.get("tasks") or []
    tasks = list(tasks.values()) if isinstance(tasks, dict) else tasks
    return stalls((run.get("wall") or {}).get("token_waits") or [], tasks)
