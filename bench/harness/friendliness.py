"""The 0.1.0 release gate as counts: what a run did to the agent, from data the run already recorded.

`compute(run, run_dir)` returns the `agent_friendliness` block that goes in run.json (and in the summary). Nothing here
changes a measured quantity or an existing field; every number is read from one named place:

  run.json                                           task rows (`rejections`, `tool_counts`, `invocations`),
                                                     `merge_conflicts`, `broken_trunk_events`, `regressions_count`,
                                                     `cpu.landing_suite_runs`, `tasks_landed`, `extras.fleet`
  extras.fleet (S3 only; from fleet's event log)     `lease_waits`, `lease_wait_total_s`, `events_by_type` (the ticket
                                                     queue), `verification_attempts`, `landings`
  <run_dir>/{agents,logs}/<agent>/<task>.<n>.jsonl   the stream-json session logs: the timestamp of every fleet tool
                                                     call and of its result. The blocked-call figures are these durations,
                                                     tool_use to tool_result, of what the agent's tool call experienced
  <run_dir>/fleet-repo/.fleet/verify/                slots.jsonl (`containers` per verification attempt) and
                                                     <job>-<attempt>.json (`timings`): which full-suite runs happened
  <run_dir>/fleet-repo/.fleet/config.json            `lease_wait`: the configured wait of lease_acquire and lease_extend;
                                                     `ticket_wait`: that of lease_wait (absent before it existed, when
                                                     lease_wait capped all three)

Three different times are kept apart (version 2 of the block). A *lease call* (`lease_acquire`, `lease_extend`, `lease_wait`)
is capped at its configured wait, and is what the gate's "no blocked call longer than the configured wait" measures:
`acquire_extend` against `lease_wait`, `ticket_wait` (the lease_wait tool) against `ticket_wait`, each kept apart. A
*landing call* (`land_submit`, `land_wait`) blocks through verification, which is the lane's work and not a lease wait. The
*ticket queue* is fleet's own record, from `wait_started` to `wait_ended`: with tickets an agent is queued for minutes
while each of its calls is capped, so that figure is informational and not a gate line. Before tickets (the pilot) a lease
call and its wait were one thing, and the lease-call and ticket-queue figures agree to within the stream's timestamp lag.
With shared leases (fleet init's default since 0.1.0) a lease call is answered at once and nobody queues, unless a lease is
asked for with `exclusive: true` or the fleet is set to exclusive mode: then these lines read near zero, and what an overlap
costs shows up instead as conflict rounds at landing (conflicts.py), which the gate reports beside these counts.

A setup without fleet (S0, S2, S4) has no lease calls, so its fleet fields read zero and `fleet` is false; it still has
rejections, conflicts, verification runs and timed-out sessions. A field whose source is missing reads None, never 0:
a count that was not recorded is not a count of zero.
"""
from __future__ import annotations

import datetime
import json
import re
from pathlib import Path

FLEET_TOOL = "mcp__fleet__"
LEASE_CALLS = ("lease_acquire", "lease_extend", "lease_wait")
LANDING_CALLS = ("land_submit", "land_wait")
VERSION = 2  # of the block: 2 splits lease calls, landing calls and the ticket queue (1 took the ticket queue for the lease call)
TIMEOUT_EXIT = 124  # GNU timeout's exit status, which the container's entry point returns when the invocation limit fires
BLOCKED_MIN_S = 1.0  # a lease call that took at least this long was blocked; a denial or a grant answers in milliseconds
LOG_DIRS = ("agents", "logs")  # a run's own directory, and the name the published copies under docs/proof use

_DURATION = re.compile(r"(\d+(?:\.\d+)?)(ms|h|m|s)")
_UNIT_S = {"h": 3600.0, "m": 60.0, "s": 1.0, "ms": 0.001}


def parse_duration(text: str | None) -> float | None:
    """Go's Duration string ('10m0s', '600s', '1m30.5s') in seconds."""
    parts = _DURATION.findall(text or "")
    return round(sum(float(n) * _UNIT_S[u] for n, u in parts), 3) if parts else None


def _when(stamp: str | None) -> float | None:
    try:
        return datetime.datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp() if stamp else None
    except (ValueError, AttributeError):
        return None


when = _when  # the stream log's timestamps, for budget.py


def session_calls(log: Path) -> list[dict]:
    """Every fleet tool call of one session, in order: name, start, end (None if the session ended first),
    `end_at` (the log's last timestamp) and whether the result was an error. The session log carries a timestamp on each assistant and user line."""
    calls: dict[str, dict] = {}
    order: dict[str, int] = {}  # every tool call of the session, fleet's or not, in the order it was issued
    last = None
    for raw in log.read_text(errors="replace").splitlines():
        try:
            ev = json.loads(raw)
        except ValueError:
            continue
        last = _when(ev.get("timestamp")) or last
        if ev.get("type") not in ("assistant", "user"):
            continue
        content = (ev.get("message") or {}).get("content")
        for block in content if isinstance(content, list) else []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use":
                order.setdefault(block.get("id"), len(order))
            if block.get("type") == "tool_use" and str(block.get("name", "")).startswith(FLEET_TOOL):
                calls.setdefault(block["id"], {"name": block["name"][len(FLEET_TOOL):], "t0": _when(ev.get("timestamp")), "t1": None, "error": False})
            elif block.get("type") == "tool_result":
                done, at = block.get("tool_use_id"), _when(ev.get("timestamp"))
                if done in calls:
                    calls[done]["t1"], calls[done]["error"] = at, bool(block.get("is_error"))
                # A session that issues several calls in one step runs them one after another: a fleet call issued after
                # this one and still open has only now started. Without this a 2-minute shell command issued beside a
                # lease_wait read as 2 more minutes blocked in fleet (617 s against a 600 s cap, smoke of 2026-11-11).
                for cid, c in calls.items():
                    if at is not None and c["t1"] is None and cid != done and order.get(done, -1) < order.get(cid, -1) and (c["t0"] is None or at > c["t0"]):
                        c["t0"] = at
    for c in calls.values():
        c["end_at"] = last  # the last moment the log shows: where a call that never returned stopped
    return list(calls.values())


def _session_logs(run_dir: Path, task: str) -> dict[int, Path]:
    """The task's session logs by invocation number: `<task>.<n>.jsonl` under agents/ or logs/."""
    pattern = re.compile(re.escape(task) + r"\.(\d+)\.jsonl")
    found: dict[int, Path] = {}
    for base in LOG_DIRS:
        for p in sorted((run_dir / base).glob("*/*.jsonl")):
            m = pattern.fullmatch(p.name)
            if m:
                found[int(m.group(1))] = p
    return found


def _all_logs(run_dir: Path | None) -> list[Path]:
    """Every session log of the run (agents/ or logs/)."""
    if run_dir is None:
        return []
    return [p for base in LOG_DIRS for p in sorted((run_dir / base).glob("*/*.jsonl"))]


def _call_durations(run_dir: Path | None) -> dict[str, list[float]] | None:
    """Per fleet tool name, how long each call took as the session saw it: tool_use to tool_result, or to the log's end for a
    call the kill cut off. None when the run has no session logs."""
    logs = _all_logs(run_dir)
    if not logs:
        return None
    out: dict[str, list[float]] = {}
    for log in logs:
        for c in session_calls(log):
            end = c["t1"] if c["t1"] is not None else c["end_at"]
            if c["t0"] is not None and end is not None:
                out.setdefault(c["name"], []).append(max(0.0, end - c["t0"]))
    return out


def _timeouts(run: dict, run_dir: Path | None) -> dict:
    """Sessions (invocations) the container's limit killed, and which of them were waiting on fleet's lease lane.

    after_lease_wait: the session had at least one lease call blocked for BLOCKED_MIN_S or more: the lease wait cost it
    time it was then killed for lacking. blocked_at_timeout: the stricter case, the session's last fleet call was a
    lease call that had not returned (or returned the error the kill leaves behind)."""
    out = {"sessions_timed_out": 0, "after_lease_wait": 0, "blocked_at_timeout": 0, "tasks": [], "without_log": []}
    for t in run["tasks"]:
        logs = _session_logs(run_dir, t["id"]) if run_dir else {}
        for n, inv in enumerate(t.get("invocations") or []):
            if inv.get("exit") != TIMEOUT_EXIT:
                continue
            out["sessions_timed_out"] += 1
            log = logs.get(inv.get("attempt") if inv.get("attempt") is not None else n)
            if log is None:
                out["without_log"].append(t["id"])
                continue
            calls = session_calls(log)
            leases = [c for c in calls if c["name"] in LEASE_CALLS]
            blocked = [c for c in leases if c["t0"] is not None and c["t1"] is not None and c["t1"] - c["t0"] >= BLOCKED_MIN_S]
            at_end = bool(calls) and calls[-1]["name"] in LEASE_CALLS and (calls[-1]["t1"] is None or calls[-1]["error"])
            out["after_lease_wait"] += bool(blocked or at_end)
            out["blocked_at_timeout"] += at_end
            if blocked or at_end:
                out["tasks"].append(t["id"])
    return out


def _rejections(run: dict) -> dict:
    """What each rejection told the agent, from the task rows' `rejections` (the harness copies fleet's job_rejected
    `tests`/`paths`/`conflicts`, and for S2/S4 the failing tests and conflicting files): a test named, the conflict's cause
    named (fleet's rebase_conflict lists per file the landings that touched it since the agent's base, queue.Overlap, from
    lander.overlaps), only files named, or nothing. A conflict rejection that names files and no landing counts as files only."""
    named = cause = files = nothing = 0
    for t in run["tasks"]:
        for r in t.get("rejections") or []:
            if r.get("failed") or r.get("tests"):
                named += 1
            elif any(o.get("job") or o.get("sha") for o in r.get("conflicts") or []):
                cause += 1
            elif r.get("files") or r.get("paths"):
                files += 1
            else:
                nothing += 1
    return {"total": named + cause + files + nothing, "naming_a_test": named, "naming_conflict_cause": cause,
            "naming_files_only": files, "naming_nothing": nothing}


def _attempt_suite_runs(verify_dir: Path) -> dict[tuple[str, int], dict]:
    """Per verification attempt, the full-suite runs fleet's verifier started. slots.jsonl's `containers` counts the
    containers it started (the baseline when none was cached for trunk's SHA, and the candidate's check); a baseline the
    check ran inline shows as timings.baseline_seconds in <job>-<attempt>.json."""
    attempts: dict[tuple[str, int], dict] = {}
    slots = verify_dir / "slots.jsonl"
    for line in slots.read_text().splitlines() if slots.exists() else []:
        try:
            s = json.loads(line)
        except ValueError:
            continue
        # a job named warm-<sha> is fleetd computing trunk's baseline ahead of the first submission: all of it is baseline
        attempts[(s["job"], int(s["attempt"]))] = {"containers": s.get("containers"), "inline_baseline": False,
                                                   "warm": str(s["job"]).startswith("warm-")}
    for p in sorted(verify_dir.glob("J*-*.json")):
        m = re.fullmatch(r"(J\d+)-(\d+)\.json", p.name)
        try:
            timings = json.loads(p.read_text()).get("timings") or {}
        except ValueError:
            continue
        a = attempts.setdefault((m.group(1), int(m.group(2))), {"containers": None, "inline_baseline": False})
        a["inline_baseline"] = "baseline_seconds" in timings
        a["candidate_ran"] = "tree_a_seconds" in timings
        # a failing test that passed alone makes the check run the whole suite again in the same container
        # (timings.full_rerun_seconds): a second full suite of this attempt, counted
        a["full_rerun"] = "full_rerun_seconds" in timings
    return attempts


def suite_runs(verify_dir: Path) -> tuple[int, int] | None:
    """(full-suite runs, of them baselines) fleet's verifier started, over every verification attempt on record, or None when an
    attempt's count is not recorded. The one count: the 0.1.0 gate's runs per attempt and extras.fleet.batched both use it."""
    per = _attempt_suite_runs(verify_dir) if verify_dir.is_dir() else {}
    if not (per and all(a["containers"] is not None or "candidate_ran" in a for a in per.values())):
        return None
    suites = baselines = 0
    for a in per.values():
        if a.get("warm"):
            runs = a["containers"] if a["containers"] is not None else 1
            baselines += runs
        elif a["containers"] is not None:
            runs = a["containers"] + a["inline_baseline"] + a.get("full_rerun", False)
            baselines += max(0, a["containers"] - 1) + a["inline_baseline"]
        else:
            runs = a.get("candidate_ran", False) + a["inline_baseline"] + a.get("full_rerun", False)
            baselines += a["inline_baseline"]
        suites += runs
    return suites, baselines


def _verifications(run: dict, run_dir: Path | None, fleet: dict | None) -> dict:
    if fleet is None:
        # S0/S2/S4: each landing-lane suite run is a verification and a full suite.
        n, landed = (run.get("cpu") or {}).get("landing_suite_runs"), run.get("tasks_landed") or 0
        return {"attempts": n, "landings": landed, "attempts_per_landing": round(n / landed, 3) if n is not None and landed else None,
                "full_suite_runs": n, "full_suite_runs_per_landing": round(n / landed, 3) if n is not None and landed else None,
                "full_suite_runs_per_attempt": 1.0 if n else None, "baseline_runs": None, "source": "run.json cpu.landing_suite_runs (the lane's suite runs; one per landing attempt)"}
    attempts, landed = fleet["verification_attempts"], sum(l["state"] == "landed" for l in fleet["landings"])
    out = {"attempts": attempts, "landings": landed, "attempts_per_landing": round(attempts / landed, 3) if landed else None,
           "full_suite_runs": None, "full_suite_runs_per_landing": None, "full_suite_runs_per_attempt": None, "baseline_runs": None,
           "source": "extras.fleet.verification_attempts; suite runs: not recorded in this run"}
    counted = suite_runs(run_dir / "fleet-repo" / ".fleet" / "verify") if run_dir else None
    if counted:
        suites, baselines = counted
        out.update(full_suite_runs=suites, baseline_runs=baselines, full_suite_runs_per_landing=round(suites / landed, 3) if landed else None,
                   full_suite_runs_per_attempt=round(suites / attempts, 3) if attempts else None,
                   source="verify/slots.jsonl containers (+ timings.baseline_seconds of verify/<job>-<attempt>.json) over extras.fleet landings")
    return out


def _protocol_turns(run: dict) -> dict:
    """MCP tool calls per task, from the task rows' `tool_counts` (the same session logs, summed per task), over the
    tasks that started a session. A turn of protocol is a call to a tool the agent did not need to finish the work."""
    per_task: dict[str, dict[str, int]] = {}
    for t in run["tasks"]:
        if not t.get("invocations"):
            continue
        per_task[t["id"]] = {k.split("__", 2)[-1]: v for k, v in (t.get("tool_counts") or {}).items() if k.startswith("mcp__")}
    totals = {k: sum(c.get(k, 0) for c in per_task.values()) for k in sorted({k for c in per_task.values() for k in c})}
    sums = {t: sum(c.values()) for t, c in per_task.items()}
    return {"tasks_started": len(per_task), "calls_total": sum(sums.values()),
            "per_task_mean": round(sum(sums.values()) / len(per_task), 2) if per_task else None,
            "per_task_max": max(sums.values()) if sums else None, "by_tool": totals, "per_task": sums}


def _configured_wait(run_dir: Path | None, key: str = "lease_wait") -> float | None:
    path = run_dir / "fleet-repo" / ".fleet" / "config.json" if run_dir else None
    try:
        return parse_duration(json.loads(path.read_text()).get(key)) if path and path.exists() else None
    except ValueError:
        return None


def _stream_blocked(durations: dict[str, list[float]], names: tuple[str, ...]) -> dict:
    """Calls to `names` that took BLOCKED_MIN_S or more: the longest, the total, the count."""
    blocked = [d for n in names for d in durations.get(n, []) if d >= BLOCKED_MIN_S]
    return {"longest_s": round(max(blocked, default=0.0), 2), "total_s": round(sum(blocked), 2), "calls": len(blocked)}


def _ticket_queue(fleet: dict | None) -> dict:
    """Fleet's own record of waiting for a lease: wait_started to wait_ended in the event log, the life of a ticket. Informational."""
    if fleet is None:
        return {"longest_s": 0.0, "total_s": 0.0, "tickets": 0, "unfinished": 0,
                "source": "no tickets: this setup has no fleet"}
    waits = fleet["lease_waits"].values()
    by_type = fleet.get("events_by_type") or {}
    return {"longest_s": max((w["longest_s"] for w in waits), default=0.0), "total_s": fleet["lease_wait_total_s"],
            "tickets": sum(w["waits"] for w in waits), "unfinished": by_type.get("wait_started", 0) - by_type.get("wait_ended", 0),
            "source": "extras.fleet.lease_waits (wait_started/wait_ended in fleet's event log): how long an agent held a ticket, informational"}


def _blocked(fleet: dict | None, run_dir: Path | None) -> tuple[dict, dict]:
    """(blocked in lease calls, blocked in landing calls). Lease calls come from the session logs; a run without logs falls back to
    the ticket-queue figures for the lease side (`from_stream` false), which is exact for a run from before tickets."""
    if fleet is None:
        zero = {"longest_s": 0.0, "total_s": 0.0, "calls": 0}
        return ({**zero, "configured_wait_s": None, "from_stream": False, "source": "no lease calls: this setup has no fleet"},
                {**zero, "source": "no landing calls: this setup has no fleet"})
    durations = _call_durations(run_dir)
    cfg = _configured_wait(run_dir)
    if durations is None:
        q = _ticket_queue(fleet)
        return ({"longest_s": q["longest_s"], "total_s": q["total_s"], "calls": q["tickets"], "configured_wait_s": cfg, "from_stream": False,
                 "source": "no session logs in this run: the ticket-queue figures stand in (extras.fleet.lease_waits), which overstate a lease call when tickets queue"},
                {"longest_s": None, "total_s": None, "calls": None, "source": "no session logs in this run: not recorded"})
    ticket_cfg = _configured_wait(run_dir, "ticket_wait")
    if ticket_cfg is None:
        ticket_cfg = cfg  # a run from before ticket_wait: lease_wait capped the ticket wait too
    return ({**_stream_blocked(durations, LEASE_CALLS), "configured_wait_s": cfg, "from_stream": True,
             "acquire_extend": {**_stream_blocked(durations, LEASE_CALLS[:2]), "configured_wait_s": cfg},
             "ticket_wait": {**_stream_blocked(durations, LEASE_CALLS[2:]), "configured_wait_s": ticket_cfg},
             "source": "session logs: mcp__fleet__lease_acquire/lease_extend/lease_wait, tool_use to tool_result, calls of 1 s or more; "
                       "configured waits: fleet-repo/.fleet/config.json lease_wait (acquire, extend) and ticket_wait (lease_wait)"},
            {**_stream_blocked(durations, LANDING_CALLS),
             "source": "session logs: mcp__fleet__land_submit/land_wait, tool_use to tool_result, calls of 1 s or more (verification, not a lease wait)"})


def compute(run: dict, run_dir: Path | str | None = None) -> dict:
    """The block. `run_dir` is the run's directory (session logs, verifier records, fleet's config); without it the
    fields that need a file read None."""
    run_dir = Path(run_dir) if run_dir is not None else None
    fleet = (run.get("extras") or {}).get("fleet")
    timeouts = _timeouts(run, run_dir) if run_dir else {"sessions_timed_out": None, "after_lease_wait": None, "blocked_at_timeout": None, "tasks": [], "without_log": []}
    if fleet is None and timeouts["after_lease_wait"] is not None:
        timeouts["after_lease_wait"] = timeouts["blocked_at_timeout"] = 0  # no lease calls, so none was waited on
    lease_calls, landing_calls = _blocked(fleet, run_dir)
    return {
        "version": VERSION,
        "setup": run["setup"],
        "fleet": fleet is not None,
        "blocked_lease_calls": lease_calls,
        "blocked_landing_calls": landing_calls,
        "ticket_queue": _ticket_queue(fleet),
        "lease_wait_timeouts": {
            "sessions_timed_out": timeouts["sessions_timed_out"],
            "after_lease_wait": timeouts["after_lease_wait"],
            "blocked_at_timeout": timeouts["blocked_at_timeout"],
            "tasks": timeouts["tasks"], "timed_out_without_log": timeouts["without_log"],
            "source": "run.json task invocations (exit 124) and each session's log: lease calls blocked >= 1 s, or last fleet call a lease call that never returned",
        },
        "rejections": {**_rejections(run), "source": "run.json task rejections: failed/tests (a test named), conflicts with a landing (the conflict's cause), files/paths (files only), neither (nothing)"},
        "verifications": _verifications(run, run_dir, fleet),
        "protocol_turns": {**_protocol_turns(run), "source": "run.json task tool_counts, mcp__* tools, over tasks that started a session"},
        "conflicts": run.get("merge_conflicts"),
        "broken_trunk_events": run.get("broken_trunk_events"),
        "regressions": run.get("regressions_count"),
        "source": "bench/harness/friendliness.py",
    }


def of(run: dict, run_dir: Path | str | None = None) -> dict:
    """The block as the run recorded it, or computed now from the run's directory when the run predates the block or recorded
    an older version of it (version 1 took the ticket queue for the lease call). The run's file is never rewritten."""
    recorded = run.get("agent_friendliness")
    if not (recorded and recorded.get("version") == VERSION):
        return compute(run, run_dir)
    if "rejections" in recorded and "naming_conflict_cause" not in recorded["rejections"]:  # recorded before conflict rejections named their landings: from run.json alone
        recorded = {**recorded, "rejections": {**recorded["rejections"], **_rejections(run)}}
    return recorded


def _n(v, fmt="{}"):
    return "-" if v is None else fmt.format(v)


def summary_lines(b: dict) -> list[str]:
    bl, to, rj, vf, pt = b["blocked_lease_calls"], b["lease_wait_timeouts"], b["rejections"], b["verifications"], b["protocol_turns"]
    ld, tq = b["blocked_landing_calls"], b["ticket_queue"]
    return [
        f"- Agent-friendliness (0.1.0 gate counts): longest blocked lease call {_n(bl['longest_s'])} s (configured wait {_n(bl['configured_wait_s'])} s), {_n(bl['total_s'])} s blocked in lease calls, "
        f"{_n(ld['total_s'])} s blocked in landing calls (longest {_n(ld['longest_s'])} s); ticket queue, informational: longest {_n(tq['longest_s'])} s, {_n(tq['total_s'])} s in all; "
        f"sessions timed out {_n(to['sessions_timed_out'])}, of them after a lease wait {_n(to['after_lease_wait'])} (blocked on a lease call at the kill: {_n(to['blocked_at_timeout'])})",
        f"- Rejections: {rj['total']}; naming a test {rj['naming_a_test']}, naming the conflicting landings {rj.get('naming_conflict_cause', 0)}, naming files only {rj['naming_files_only']}, naming nothing {rj['naming_nothing']}; "
        f"verification attempts per landing {_n(vf['attempts_per_landing'])}, full-suite runs per attempt {_n(vf['full_suite_runs_per_attempt'])}, per landing {_n(vf['full_suite_runs_per_landing'])} ({_n(vf['full_suite_runs'])} runs, {_n(vf['baseline_runs'])} of them baselines); "
        f"protocol turns per task {_n(pt['per_task_mean'])} (max {_n(pt['per_task_max'])}); conflicts {_n(b['conflicts'])}, broken-trunk events {_n(b['broken_trunk_events'])}, regressions {_n(b['regressions'])}",
    ]


COLUMNS = ["run", "setup", "longest lease call s", "in lease calls s", "in landing calls s", "ticket queue s", "timed out", "after lease wait", "rej test", "rej files", "rej none",
           "verif/landing", "suites/attempt", "turns/task", "max turns", "confl", "broken", "regr"]


def table_row(name: str, b: dict) -> list:
    bl, to, rj, vf, pt = b["blocked_lease_calls"], b["lease_wait_timeouts"], b["rejections"], b["verifications"], b["protocol_turns"]
    return [name, b["setup"], _n(bl["longest_s"]), _n(bl["total_s"]), _n(b["blocked_landing_calls"]["total_s"]), _n(b["ticket_queue"]["total_s"]), _n(to["sessions_timed_out"]), _n(to["after_lease_wait"]), rj["naming_a_test"],
            rj["naming_files_only"], rj["naming_nothing"], _n(vf["attempts_per_landing"]), _n(vf["full_suite_runs_per_attempt"]),
            _n(pt["per_task_mean"]), _n(pt["per_task_max"]), _n(b["conflicts"]), _n(b["broken_trunk_events"]), _n(b["regressions"])]


def table(named_blocks: list[tuple[str, dict]]) -> str:
    rows = [COLUMNS, *[table_row(n, b) for n, b in named_blocks]]
    widths = [max(len(str(x)) for x in col) for col in zip(*rows)]
    fmt = lambda row: "  ".join(str(x).ljust(w) for x, w in zip(row, widths))  # noqa: E731
    return "\n".join([fmt(rows[0]), fmt(["-" * w for w in widths]), *map(fmt, rows[1:])])
