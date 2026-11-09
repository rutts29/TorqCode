"""The 0.1.0 release gate as counts: what a run did to the agent, from data the run already recorded.

`compute(run, run_dir)` returns the `agent_friendliness` block that goes in run.json (and in the summary). Nothing here
changes a measured quantity or an existing field; every number is read from one named place:

  run.json                                           task rows (`rejections`, `tool_counts`, `invocations`),
                                                     `merge_conflicts`, `broken_trunk_events`, `regressions_count`,
                                                     `cpu.landing_suite_runs`, `tasks_landed`, `extras.fleet`
  extras.fleet (S3 only; from fleet's event log)     `lease_waits`, `lease_wait_total_s`, `events_by_type`,
                                                     `verification_attempts`, `landings`
  <run_dir>/{agents,logs}/<agent>/<task>.<n>.jsonl   the stream-json session logs: the timestamp of every fleet tool
                                                     call and of its result
  <run_dir>/fleet-repo/.fleet/verify/                slots.jsonl (`containers` per verification attempt) and
                                                     <job>-<attempt>.json (`timings`): which full-suite runs happened
  <run_dir>/fleet-repo/.fleet/config.json            `lease_wait`: the configured wait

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
LEASE_CALLS = ("lease_acquire", "lease_extend")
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
    """Every fleet tool call of one session, in order: name, start, end (None if the session ended first) and
    whether the result was an error. The session log carries a timestamp on each assistant and user line."""
    calls: dict[str, dict] = {}
    for raw in log.read_text(errors="replace").splitlines():
        try:
            ev = json.loads(raw)
        except ValueError:
            continue
        if ev.get("type") not in ("assistant", "user"):
            continue
        content = (ev.get("message") or {}).get("content")
        for block in content if isinstance(content, list) else []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use" and str(block.get("name", "")).startswith(FLEET_TOOL):
                calls.setdefault(block["id"], {"name": block["name"][len(FLEET_TOOL):], "t0": _when(ev.get("timestamp")), "t1": None, "error": False})
            elif block.get("type") == "tool_result" and block.get("tool_use_id") in calls:
                c = calls[block["tool_use_id"]]
                c["t1"], c["error"] = _when(ev.get("timestamp")), bool(block.get("is_error"))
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
    `tests`/`paths`, and for S2/S4 the failing tests and conflicting files): a test named, only files named, or nothing."""
    named = files = nothing = 0
    for t in run["tasks"]:
        for r in t.get("rejections") or []:
            if r.get("failed") or r.get("tests"):
                named += 1
            elif r.get("files") or r.get("paths"):
                files += 1
            else:
                nothing += 1
    return {"total": named + files + nothing, "naming_a_test": named, "naming_files_only": files, "naming_nothing": nothing}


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
        attempts[(s["job"], int(s["attempt"]))] = {"containers": s.get("containers"), "inline_baseline": False}
    for p in sorted(verify_dir.glob("J*-*.json")):
        m = re.fullmatch(r"(J\d+)-(\d+)\.json", p.name)
        try:
            timings = json.loads(p.read_text()).get("timings") or {}
        except ValueError:
            continue
        a = attempts.setdefault((m.group(1), int(m.group(2))), {"containers": None, "inline_baseline": False})
        a["inline_baseline"] = "baseline_seconds" in timings
        a["candidate_ran"] = "tree_a_seconds" in timings
    return attempts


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
    verify_dir = run_dir / "fleet-repo" / ".fleet" / "verify" if run_dir else None
    per = _attempt_suite_runs(verify_dir) if verify_dir and verify_dir.is_dir() else {}
    if per and all(a["containers"] is not None or "candidate_ran" in a for a in per.values()):
        suites = baselines = 0
        for a in per.values():
            if a["containers"] is not None:
                runs = a["containers"] + a["inline_baseline"]
                baselines += max(0, a["containers"] - 1) + a["inline_baseline"]
            else:
                runs = a.get("candidate_ran", False) + a["inline_baseline"]
                baselines += a["inline_baseline"]
            suites += runs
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


def _configured_wait(run_dir: Path | None) -> float | None:
    path = run_dir / "fleet-repo" / ".fleet" / "config.json" if run_dir else None
    try:
        return parse_duration(json.loads(path.read_text()).get("lease_wait")) if path and path.exists() else None
    except ValueError:
        return None


def _blocked(fleet: dict | None, run_dir: Path | None) -> dict:
    if fleet is None:
        return {"longest_s": 0.0, "total_s": 0.0, "calls": 0, "unfinished": 0, "configured_wait_s": None,
                "source": "no lease calls: this setup has no fleet"}
    waits = fleet["lease_waits"].values()
    by_type = fleet.get("events_by_type") or {}
    return {"longest_s": max((w["longest_s"] for w in waits), default=0.0), "total_s": fleet["lease_wait_total_s"],
            "calls": sum(w["waits"] for w in waits), "unfinished": by_type.get("wait_started", 0) - by_type.get("wait_ended", 0),
            "configured_wait_s": _configured_wait(run_dir),
            "source": "extras.fleet.lease_waits (wait_started/wait_ended in fleet's event log); configured wait: fleet-repo/.fleet/config.json"}


def compute(run: dict, run_dir: Path | str | None = None) -> dict:
    """The block. `run_dir` is the run's directory (session logs, verifier records, fleet's config); without it the
    fields that need a file read None."""
    run_dir = Path(run_dir) if run_dir is not None else None
    fleet = (run.get("extras") or {}).get("fleet")
    timeouts = _timeouts(run, run_dir) if run_dir else {"sessions_timed_out": None, "after_lease_wait": None, "blocked_at_timeout": None, "tasks": [], "without_log": []}
    if fleet is None and timeouts["after_lease_wait"] is not None:
        timeouts["after_lease_wait"] = timeouts["blocked_at_timeout"] = 0  # no lease calls, so none was waited on
    return {
        "setup": run["setup"],
        "fleet": fleet is not None,
        "blocked_lease_calls": _blocked(fleet, run_dir),
        "lease_wait_timeouts": {
            "sessions_timed_out": timeouts["sessions_timed_out"],
            "after_lease_wait": timeouts["after_lease_wait"],
            "blocked_at_timeout": timeouts["blocked_at_timeout"],
            "tasks": timeouts["tasks"], "timed_out_without_log": timeouts["without_log"],
            "source": "run.json task invocations (exit 124) and each session's log: lease calls blocked >= 1 s, or last fleet call a lease call that never returned",
        },
        "rejections": {**_rejections(run), "source": "run.json task rejections: failed/tests (a test named), files/paths (files only), neither (nothing)"},
        "verifications": _verifications(run, run_dir, fleet),
        "protocol_turns": {**_protocol_turns(run), "source": "run.json task tool_counts, mcp__* tools, over tasks that started a session"},
        "conflicts": run.get("merge_conflicts"),
        "broken_trunk_events": run.get("broken_trunk_events"),
        "regressions": run.get("regressions_count"),
        "source": "bench/harness/friendliness.py",
    }


def of(run: dict, run_dir: Path | str | None = None) -> dict:
    """The block as the run recorded it, or computed now from the run's directory when it predates the block."""
    return run.get("agent_friendliness") or compute(run, run_dir)


def _n(v, fmt="{}"):
    return "-" if v is None else fmt.format(v)


def summary_lines(b: dict) -> list[str]:
    bl, to, rj, vf, pt = b["blocked_lease_calls"], b["lease_wait_timeouts"], b["rejections"], b["verifications"], b["protocol_turns"]
    return [
        f"- Agent-friendliness (0.1.0 gate counts): longest blocked lease call {_n(bl['longest_s'])} s (configured wait {_n(bl['configured_wait_s'])} s), {_n(bl['total_s'])} s blocked in all; "
        f"sessions timed out {_n(to['sessions_timed_out'])}, of them after a lease wait {_n(to['after_lease_wait'])} (blocked on a lease call at the kill: {_n(to['blocked_at_timeout'])})",
        f"- Rejections: {rj['total']}; naming a test {rj['naming_a_test']}, naming files only {rj['naming_files_only']}, naming nothing {rj['naming_nothing']}; "
        f"verification attempts per landing {_n(vf['attempts_per_landing'])}, full-suite runs per attempt {_n(vf['full_suite_runs_per_attempt'])}, per landing {_n(vf['full_suite_runs_per_landing'])} ({_n(vf['full_suite_runs'])} runs, {_n(vf['baseline_runs'])} of them baselines); "
        f"protocol turns per task {_n(pt['per_task_mean'])} (max {_n(pt['per_task_max'])}); conflicts {_n(b['conflicts'])}, broken-trunk events {_n(b['broken_trunk_events'])}, regressions {_n(b['regressions'])}",
    ]


COLUMNS = ["run", "setup", "longest blocked s", "blocked s", "timed out", "after lease wait", "rej test", "rej files", "rej none",
           "verif/landing", "suites/attempt", "turns/task", "max turns", "confl", "broken", "regr"]


def table_row(name: str, b: dict) -> list:
    bl, to, rj, vf, pt = b["blocked_lease_calls"], b["lease_wait_timeouts"], b["rejections"], b["verifications"], b["protocol_turns"]
    return [name, b["setup"], _n(bl["longest_s"]), _n(bl["total_s"]), _n(to["sessions_timed_out"]), _n(to["after_lease_wait"]), rj["naming_a_test"],
            rj["naming_files_only"], rj["naming_nothing"], _n(vf["attempts_per_landing"]), _n(vf["full_suite_runs_per_attempt"]),
            _n(pt["per_task_mean"]), _n(pt["per_task_max"]), _n(b["conflicts"]), _n(b["broken_trunk_events"]), _n(b["regressions"])]


def table(named_blocks: list[tuple[str, dict]]) -> str:
    rows = [COLUMNS, *[table_row(n, b) for n, b in named_blocks]]
    widths = [max(len(str(x)) for x in col) for col in zip(*rows)]
    fmt = lambda row: "  ".join(str(x).ljust(w) for x, w in zip(row, widths))  # noqa: E731
    return "\n".join([fmt(rows[0]), fmt(["-" * w for w in widths]), *map(fmt, rows[1:])])
