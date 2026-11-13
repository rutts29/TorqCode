"""S3's own numbers, from fleet's event log, its job list and the agents' stream logs. They go in run.json
under extras.fleet; the shared schema does not change."""
from __future__ import annotations

import collections
import datetime
import fnmatch
import json
from pathlib import Path

import friendliness
from common import concurrency

FLEET_TOOL = "mcp__fleet__"


def _when(stamp: str | None) -> float | None:
    return datetime.datetime.fromisoformat(stamp).timestamp() if stamp else None


def covers(pattern: str, path: str) -> bool:
    """Lease coverage as fleet decides it: a literal file or directory, or a glob."""
    if any(c in pattern for c in "*?[{"):
        return fnmatch.fnmatchcase(path, pattern)
    return path == pattern or path.startswith(pattern + "/")


def tool_usage(run_dir: Path) -> dict:
    """Fleet tool calls and the bytes their results carried back to the model, per agent, from the same logs
    the token accounting reads, and PreToolUse hook runs. Real agents and the fake write the same lines."""
    agents: dict = {}
    for log in sorted((run_dir / "agents").glob("*/*.jsonl")):
        agent = log.parent.name
        a = agents.setdefault(agent, {"tools": collections.Counter(), "result_bytes": collections.Counter(), "hook_calls": 0})
        names: dict[str, str] = {}
        for raw in log.read_text(errors="replace").splitlines():
            try:
                ev = json.loads(raw)
            except ValueError:
                continue
            if ev.get("type") == "system" and ev.get("subtype") == "hook_started" and ev.get("hook_event") == "PreToolUse":
                a["hook_calls"] += 1
            for block in ((ev.get("message") or {}).get("content") or []) if ev.get("type") in ("assistant", "user") else []:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "tool_use" and block.get("name", "").startswith(FLEET_TOOL):
                    name = block["name"][len(FLEET_TOOL):]
                    names[block.get("id")] = name
                    a["tools"][name] += 1
                elif block.get("type") == "tool_result" and block.get("tool_use_id") in names:
                    c = block.get("content")
                    text = c if isinstance(c, str) else "".join(b.get("text", "") for b in c or [] if isinstance(b, dict))
                    a["result_bytes"][names[block["tool_use_id"]]] += len(text.encode())
    return {k: {"tools": dict(v["tools"]), "result_bytes": dict(v["result_bytes"]), "hook_calls": v["hook_calls"]}
            for k, v in sorted(agents.items())}


def _waits(events: list[dict]) -> dict:
    """Time blocked in lease_acquire and lease_extend, per agent (exclusive leases only: a shared one is granted at once). The log
    records each wait's start and end."""
    open_at: dict[str, float] = {}
    out: dict = {}
    for e in events:
        agent = e["payload"].get("agent") or e["actor"]
        if e["type"] == "wait_started":
            open_at[agent] = _when(e["created_at"])
        elif e["type"] == "wait_ended" and agent in open_at:
            w = out.setdefault(agent, {"waits": 0, "total_s": 0.0, "longest_s": 0.0, "by_reason": collections.Counter()})
            took = _when(e["created_at"]) - open_at.pop(agent)
            w["waits"] += 1
            w["total_s"] = round(w["total_s"] + took, 2)
            w["longest_s"] = round(max(w["longest_s"], took), 2)
            w["by_reason"][e["payload"].get("reason") or "?"] += 1
    return {k: {**v, "by_reason": dict(v["by_reason"])} for k, v in sorted(out.items())}


def _landings(jobs: list[dict], claimed: dict) -> list[dict]:
    rows = []
    for j in jobs:
        t = j.get("times") or {}
        submitted, start = _when(t.get("submitted")), _when(t.get("verify_start"))
        landing, done = _when(t.get("landing")), _when(t.get("done"))
        rows.append({
            "job": j["id"], "task": claimed.get(j["id"]), "agent": j["agent"], "state": j["state"],
            "reason": (j.get("rejection") or {}).get("reason"),
            "queue_wait_s": round(start - submitted, 2) if submitted and start else None,
            "verify_s": round((landing or done) - start, 2) if start and (landing or done) else None,
            "total_s": round(done - submitted, 2) if submitted and done else None,
            "verify_attempts": j.get("attempt") or 0, "flaky": j.get("flaky") or [],
        })
    return rows


def _lease_compliance(events: list[dict], jobs: list[dict], hot: set[str]) -> dict:
    """From the landed diff: of the paths each landed job touched, how many were inside the lease it was
    submitted under. fleet refuses anything else, so this is 100% by construction for what landed, and the
    numbers that say something are the early warnings, fence rejections and file-tool denials."""
    versions: dict[str, list] = {}  # lease id -> (event id, patterns), in order
    for e in events:
        if e["type"] in ("lease_granted", "lease_extended"):
            lease = e["payload"]["lease"]
            versions.setdefault(lease["id"], []).append((e["id"], (lease.get("paths") or []) + (lease.get("new_paths") or [])))
    submitted = {e["payload"]["job"]: e["id"] for e in events if e["type"] == "job_submitted"}
    changed = inside = 0
    for j in jobs:
        if j["state"] != "landed":
            continue
        patterns = next((p for eid, p in reversed(versions.get(j["lease_id"], [])) if eid < submitted[j["id"]]), [])
        for path in j.get("paths") or []:
            if path in hot:
                continue
            changed += 1
            inside += any(covers(p, path) for p in patterns)
    return {"changed_files": changed, "inside_lease": inside, "share": round(inside / changed, 3) if changed else None}


def edit_warnings(events: list[dict]) -> dict:
    """The early warning, which works for any agent: fleetd checks the workspace against its lease at commit, on any
    fleet tool call and at land_submit. `via` says which one found it. A submit is refused before any job exists, so
    these are not job rejections. `seen_to_warned_s` is from a path's first sighting to this event."""
    warned = []
    for e in (x for x in events if x["type"] == "edit_warned"):
        w = e["payload"]["warned"]
        at = _when(e["created_at"])
        warned.append({"agent": e["payload"].get("agent") or e["actor"], "via": w["via"], "paths": w["paths"], "at": e["created_at"],
                       "seen_to_warned_s": {p: round(max(0.0, at - _when(t)), 2) for p, t in (w.get("first_seen") or {}).items()}})
    return {"by_via": dict(collections.Counter(w["via"] for w in warned)), "warnings": warned,
            "cleared": sum(e["type"] == "edit_warn_cleared" for e in events)}


def batched(events: list[dict], jobs: list[dict], verify_dir: Path) -> dict:
    """The batched lane (verify_width > 1, docs/design/0.1.0-batched-verification.md) from fleet's log, its jobs and the
    verifier's slots.jsonl. At width 1 every figure here is the serial lane's: nothing behind the head, no invalidation,
    no hand-off, at most one verification at once.
      landings_behind_head   landed jobs whose verification was built on a job ahead of them (speculative_on)
      invalidations          job_verify_invalidated: a verification thrown away because the job it built on did not land
      baselines              where each verification's trunk baseline came from (slots.jsonl `baseline`): handoff from
                             the job ahead, cached, or computed by its own containers ("handoff unavailable: computed" too)
      full_suites_per_verification   the 0.1.0 gate's count (friendliness.suite_runs) over job_verify_started
      peak_verifications     most verifications holding a test slot at once, and the seconds at each level"""
    slots_path = verify_dir / "slots.jsonl"
    slots = [json.loads(l) for l in slots_path.read_text().splitlines() if l.strip()] if slots_path.exists() else []
    inval = [e["payload"] for e in events if e["type"] == "job_verify_invalidated"]
    behind = [j["id"] for j in jobs if j["state"] == "landed" and j.get("speculative_on")]
    sources = collections.Counter(s.get("baseline") or "none recorded" for s in slots)
    attempts = sum(e["type"] == "job_verify_started" for e in events)
    counted = friendliness.suite_runs(verify_dir)
    peak, spent = concurrency([(s["started_at"], s["ended_at"]) for s in slots])
    return {
        "landings_behind_head": len(behind), "landings_behind_head_jobs": behind,
        "invalidations": {"count": len(inval), "seconds": round(sum(p.get("seconds") or 0 for p in inval), 2),
                          "by_reason": dict(collections.Counter(p.get("reason") or "?" for p in inval)),
                          "jobs": [{k: p.get(k) for k in ("job", "attempt", "built_on", "reason", "seconds")} for p in inval]},
        "baselines": {"handed_off": sources.get("handoff", 0), "cached": sources.get("cached", 0),
                      "computed": sum(n for k, n in sources.items() if "computed" in k), "by_source": dict(sources)},
        "verification_attempts": attempts,
        "verifications_holding_a_slot": sum(not str(s["job"]).startswith("warm-") for s in slots),
        "warm_baseline_runs": sum(str(s["job"]).startswith("warm-") for s in slots),
        "full_suite_runs": counted[0] if counted else None, "baseline_runs": counted[1] if counted else None,
        "full_suites_per_verification": round(counted[0] / attempts, 3) if counted and attempts else None,
        "peak_verifications": peak, "time_at_verifications_s": spent,
    }


def compute(events: list[dict], jobs: list[dict], run_dir: Path, *, claimed: dict, parked: list[dict], releases: list[dict],
            live_at_end: list[dict], daemon_errors: int) -> dict:
    by_type = collections.Counter(e["type"] for e in events)
    denials = collections.Counter(e["payload"]["denial"]["reason"] for e in events if e["type"] == "lease_denied")
    rejected = collections.Counter(e["payload"]["rejection"]["reason"] for e in events if e["type"] == "job_rejected")
    edits = [e for e in events if e["type"] == "edit_checked"]
    edit_denied = collections.Counter(e["actor"] for e in edits if not e["payload"]["edit"]["allowed"])
    hot: set[str] = {f for e in events if e["type"] == "lease_granted" for f in (e["payload"].get("dropped") or [])}
    hot.add("CHANGELOG.md")
    compliance = _lease_compliance(events, jobs, hot)
    usage = tool_usage(run_dir)
    warnings = edit_warnings(events)
    return {
        "lease_denials_by_reason": dict(denials),
        "lease_waits": _waits(events),
        "lease_wait_total_s": round(sum(w["total_s"] for w in _waits(events).values()), 2),
        "landings_rejected_by_reason": dict(rejected),
        "verification_attempts": by_type["job_verify_started"],
        "flaky_passes": sum(1 for j in jobs if j.get("flaky")),
        "landings": _landings(jobs, claimed),
        "hook_calls": sum(u["hook_calls"] for u in usage.values()),
        "edit_checks": len(edits),
        "edit_denials": sum(edit_denied.values()),
        "edit_denials_by_agent": dict(edit_denied),
        "lease_compliance": {**compliance, "out_of_lease_rejections": rejected.get("out_of_lease", 0),
                             "file_tool_edit_denials": sum(edit_denied.values())},
        "edit_warnings": warnings,
        "tool_usage": usage,
        "digest_and_board": {a: {t: {"calls": u["tools"].get(t, 0), "bytes": u["result_bytes"].get(t, 0)}
                                 for t in ("board_intents", "trunk_digest")} for a, u in usage.items()},
        "needs_human": parked,
        "human_interventions": len(parked),
        "releases_after_session": releases,
        "leases_live_at_end": [{"id": l["id"], "agent": l["agent"], "status": l["status"]} for l in live_at_end],
        "workspace_events": {"created": by_type["workspace_created"], "destroyed": by_type["workspace_destroyed"]},
        "batched": batched(events, jobs, run_dir / "fleet-repo" / ".fleet" / "verify"),
        "events_by_type": dict(by_type),
        "daemon_errors": daemon_errors,
    }
