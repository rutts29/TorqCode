"""Conflicts under the 0.1.0 promise: no unresolved conflict ever reaches trunk, and a conflict costs its author a resolve round.

`compute(run, run_dir)` returns the `conflicts` block that goes in run.json; `of(run, run_dir)` reads it back, or computes it
for a run from before it existed. It works the same for every setup, so S2's conflict rounds and S3's are read side by side.

What is checked (gate lines, pilot_rules.py):
  markers          every landed change's diff (<run_dir>/landed-diffs/<task>.diff, written by scoring.py from trunk for every
                   landing, in every setup) is searched for added lines that begin with a conflict marker: `<<<<<<< `,
                   `>>>>>>> `, `||||||| ` at column 0, and a bare `=======` in a file that also gained one of those. A git tree
                   cannot hold an unmerged index entry (the stages exist only in an index), so a landed commit's "unmerged
                   state" can only show as these lines. Not caught: a resolution without markers that drops one side's change
                   (only the tests can catch that: the verifier, the hidden tests, the regression count), markers indented
                   or inside a binary file, and a fixture that adds marker text on purpose (named in `where`, for a reader to judge).
  unresolved       a task that did not land and whose last state is a conflict: its last rejection was one, or a conflict round
                   it opened (a rejection, or a workspace_sync that stopped on markers) never reached a resubmission.

What is reported, not judged:
  rounds           one per conflict the author had to resolve. S0/S2/S4: each `conflict` rejection, which the harness finds
                   after the session ends; the round is the resumed invocation that follows (its tokens, cost and wall time are
                   that invocation's, exact from its result line), and it is resolved when the task then landed. S3: each
                   `rebase_conflict` rejection, normally answered inside the session by land_submit or land_wait, and each
                   workspace_sync that stopped on conflict markers before any rejection (`sync`: the agent found the conflict
                   before submitting). The round runs from that tool result to the agent's next land_submit, across a resume
                   if the session ended first, counting only time inside sessions: the gap between two sessions (the harness's
                   step and any wait for the login) is left out, as it is from S2's round, which is one invocation's own time
                   (version 2; version 1 counted the gap); its tokens are the assistant messages in that span, costed from each message's
                   final usage (<log>.usage.json, from the session transcript) when the run kept it, else from the stream's
                   snapshot at the message's start, whose output is a lower bound (`token_basis` says which). A round closes
                   at a land_submit that queued a job (one refused before queueing leaves it open), at the time of that call.
                   A `sync` round counts every message in its span, so its cost is an upper bound on the resolving itself, and
                   its conflict need not be another agent's overlap: in the measured run's exclusive-mode fastmcp-sec S3 both
                   were edits an agent made to server.py while queued for its lease, met at the sync after the grant.
  calls_by_tool    S3: the fleet tool calls made inside rounds, the closing land_submit included, so the protocol-turns line
                   can show what calls were for.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pricing
from stream import add_tokens, tokens_total, zero_tokens

VERSION = 2  # 2: an S3 round that spans a resume counts only time inside sessions (the gap, login waits included, is left out)

# What a round is in each arm, and what each cannot see: printed with every comparison of the two (pilot_rules.py), because
# the arms' rounds are not like for like (gate review, finding 5). Same start and end where the data allows: from the moment
# the agent is shown the conflict to its next queued submission, with no time between sessions.
ROUND_DEFINITIONS = {
    "S2": ("a `conflict` rejection from the lane's rebase, found by the harness after the session ended; the round is the whole "
           "resumed invocation that follows (start: the resume, when the agent is shown the conflict; end: the session's end, which "
           "is its next submission), tokens exact from its result line, including the reload of the session's context; no time "
           "before the resume (harness, login wait). Cannot see: the agent works on a trunk bundled at the task's start, and the "
           "harness has no record of a conflict the agent meets and fixes inside a session; only the lane's rebase after it is a round"),
    "S3": ("a `rebase_conflict` rejection (answered in the session by land_submit/land_wait, or after it) or a workspace_sync that "
           "stopped on markers before any rejection (`sync`); start: that answer, or the first message of the resume after a "
           "rejection the session never saw; end: the next land_submit that queued a job; only time inside sessions; tokens: the "
           "messages in that span (the closing submit's own session goes on after it uncounted; a sync round counts every message "
           "in its span, an upper bound, and its conflict need not be another agent's). Cannot see: the harness has no record of a "
           "conflict the agent resolves without a fleet call (its own git in the shell)"),
}
CONFLICT_REASONS = ("conflict", "rebase_conflict")  # S0/S2/S4's word, and fleet's
FLEET_TOOL = "mcp__fleet__"
SUBMIT = "land_submit"
OUTCOME_CALLS = ("land_submit", "land_wait")
SYNC = "workspace_sync"
LOG_DIRS = ("agents", "logs")

_MARKER = re.compile(r"^\+(<{7}|>{7}|\|{7})(?: |$)")
_SEPARATOR = re.compile(r"^\+={7}$")


# ---- markers on trunk ---------------------------------------------------------------------------------------------------

def markers(run: dict, run_dir: Path | None) -> dict:
    """Conflict-marker lines added by landed changes, from the landed diffs."""
    landed = [t["id"] for t in run["tasks"] if t.get("landed")]
    out = {"landed": len(landed), "diffs": 0, "missing": [], "marker_lines": 0, "where": [],
           "source": "landed-diffs/<task>.diff: added lines starting with <<<<<<< >>>>>>> ||||||| (and ======= beside them)"}
    if run_dir is None:
        out["missing"] = landed
        return out
    for tid in landed:
        path = run_dir / "landed-diffs" / f"{tid}.diff"
        if not path.is_file():
            out["missing"].append(tid)
            continue
        out["diffs"] += 1
        for f, lines in _added_by_file(path.read_text(errors="replace")).items():
            hits = [l for l in lines if _MARKER.match(l)]
            if hits:
                hits += [l for l in lines if _SEPARATOR.match(l)]
                out["marker_lines"] += len(hits)
                out["where"].append(f"{tid}:{f} ({len(hits)})")
    return out


def _added_by_file(diff: str) -> dict[str, list[str]]:
    files: dict[str, list[str]] = {}
    current = None
    for line in diff.splitlines():
        if line.startswith("diff --git "):
            current = line.split(" b/", 1)[-1]
            files.setdefault(current, [])
        elif line.startswith("+++ "):
            continue
        elif line.startswith("+") and current is not None:
            files[current].append(line)
    return files


# ---- the session logs, as a timeline ------------------------------------------------------------------------------------

def _when(stamp: str | None) -> float | None:
    import datetime
    try:
        return datetime.datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp() if stamp else None
    except (ValueError, AttributeError):
        return None


def _result_data(block: dict) -> dict:
    """The JSON a fleet tool returned (its text content is the same JSON as its structured content), or {}."""
    content = block.get("content")
    if isinstance(content, list):
        content = "".join(c.get("text", "") for c in content if isinstance(c, dict))
    try:
        data = json.loads(content) if isinstance(content, str) else None
    except ValueError:
        data = None
    if isinstance(data, dict):
        return data
    text = content if isinstance(content, str) else ""
    return {"reason": "rebase_conflict", "state": "rejected"} if '"rebase_conflict"' in text else {}


def timeline(log: Path) -> list[dict]:
    """One session log in order: assistant messages (id, model, usage, t) and fleet tool calls and results."""
    out: list[dict] = []
    seen: set[str] = set()
    names: dict[str, str] = {}
    last = None
    for raw in log.read_text(errors="replace").splitlines():
        try:
            ev = json.loads(raw)
        except ValueError:
            continue
        if ev.get("type") not in ("assistant", "user"):
            continue
        t = _when(ev.get("timestamp")) or last
        last = t
        msg = ev.get("message") or {}
        if ev["type"] == "assistant" and msg.get("id") and msg["id"] not in seen:
            seen.add(msg["id"])
            out.append({"kind": "message", "id": msg["id"], "model": msg.get("model") or "?", "usage": msg.get("usage") or {}, "t": t})
        content = msg.get("content")
        for block in content if isinstance(content, list) else []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use" and str(block.get("name", "")).startswith(FLEET_TOOL):
                name = block["name"][len(FLEET_TOOL):]
                names[block.get("id")] = name
                out.append({"kind": "call", "name": name, "t": t})
            elif block.get("type") == "tool_result" and block.get("tool_use_id") in names:
                out.append({"kind": "result", "name": names[block["tool_use_id"]], "data": _result_data(block), "t": t})
    return out


def _final_usage(log: Path) -> dict | None:
    path = log.with_name(log.name.removesuffix(".jsonl") + ".usage.json")
    try:
        return json.loads(path.read_text()) if path.is_file() else None
    except ValueError:
        return None


def _priced(usage: dict) -> dict:
    split = usage.get("cache_creation") or {}
    one_hour = int(split.get("ephemeral_1h_input_tokens", 0) or 0)
    total = int(usage.get("cache_creation_input_tokens", 0) or 0)
    return {"input": int(usage.get("input_tokens", 0) or 0), "output": int(usage.get("output_tokens", 0) or 0),
            "cache_read": int(usage.get("cache_read_input_tokens", 0) or 0), "cache_write_1h": one_hour,
            "cache_write_5m": max(0, total - one_hour)}


def _tokens_of(priced: dict) -> dict:
    return {"input": priced["input"], "output": priced["output"], "cache_read": priced["cache_read"],
            "cache_write": priced["cache_write_1h"] + priced["cache_write_5m"]}


def _task_logs(run_dir: Path, task: dict) -> list[tuple[int, Path]]:
    """(attempt, log) of each invocation of the task, in order (the probe invocation of smoke runs left out)."""
    found = []
    for n, inv in enumerate(task.get("invocations") or []):
        attempt = inv.get("attempt") if inv.get("attempt") is not None else n
        rel = inv.get("log")
        cands = [run_dir / rel] if rel else []
        cands += [run_dir / base / (task.get("agent") or "*") / f"{task['id']}.{attempt}.jsonl" for base in LOG_DIRS]
        for c in cands:
            hits = [c] if "*" not in str(c) else sorted(c.parent.parent.glob(f"*/{c.name}"))
            hit = next((h for h in hits if h.is_file()), None)
            if hit is None and rel:  # a published copy under docs/proof keeps agents/ as logs/
                alt = run_dir / rel.replace("agents/", "logs/", 1)
                hit = alt if alt.is_file() else None
            if hit:
                found.append((attempt, hit))
                break
    return found


# ---- rounds -------------------------------------------------------------------------------------------------------------

def _is_conflict(r: dict) -> bool:
    return r.get("reason") in CONFLICT_REASONS


def _record_rounds(task: dict) -> list[dict]:
    """Rounds from the task record alone: a conflict rejection the harness found after a session, the next invocation its round.
    S0/S2/S4, and an S3 run with no session logs."""
    rounds = []
    invs = {(i.get("attempt") if i.get("attempt") is not None else n): i for n, i in enumerate(task.get("invocations") or [])}
    for r in task.get("rejections") or []:
        if not _is_conflict(r) or r.get("attempt") is None:
            continue
        nxt = invs.get(r["attempt"] + 1)
        tokens = dict(nxt["tokens"]) if nxt and nxt.get("tokens") else zero_tokens()
        rounds.append({"task": task["id"], "kind": "rejection", "seen": "after_session", "job": r.get("job"),
                       "resubmitted": nxt is not None and not nxt.get("failed"), "tokens": tokens, "tokens_total": tokens_total(tokens),
                       "cost_usd": round(float((nxt or {}).get("cost_computed_usd") or 0.0), 4),
                       "wall_s": round(float((nxt or {}).get("wall_s") or 0.0), 2), "calls_by_tool": {},
                       "token_basis": "the resumed invocation's result line (exact)" if nxt else "no resumed invocation"})
    return rounds


def _stream_rounds(task: dict, logs: list[tuple[int, Path]]) -> list[dict]:
    """S3 rounds from the session logs: open at a conflict (a rejection's tool result, or a sync that stopped on markers, or the
    start of a resume that follows a conflict rejection the session never saw), closed at the next land_submit."""
    after_session = {r["attempt"]: r for r in task.get("rejections") or [] if _is_conflict(r) and r.get("attempt") is not None}
    rounds: list[dict] = []
    seen_jobs: set = set()
    cur: dict | None = None
    finals: dict = {}
    exact = True

    def open_round(kind: str, seen: str, job, t) -> dict:
        return {"task": task["id"], "kind": kind, "seen": seen, "job": job, "resubmitted": False, "t0": t, "t1": t, "acc": 0.0,
                "usage": {}, "calls_by_tool": {}}

    for attempt, log in logs:
        final = _final_usage(log)
        if final:
            finals.update(final)
        events = timeline(log)
        if cur is not None:  # a round still open when the last session ended: its time so far is kept, the gap is not counted
            if cur["t0"] is not None and cur["t1"] is not None:
                cur["acc"] += cur["t1"] - cur["t0"]
            cur["t0"] = cur["t1"] = None
            cur.pop("submit_t", None)
        prev = after_session.get(attempt - 1)
        if cur is None and prev is not None and prev.get("job") not in seen_jobs:
            first_t = next((e["t"] for e in events if e["t"] is not None), None)
            cur = open_round("rejection", "after_session", prev.get("job"), first_t)
            seen_jobs.add(prev.get("job"))
        for e in events:
            if cur is not None and e["t"] is not None and "submit_t" not in cur:
                if cur["t0"] is None:
                    cur["t0"] = e["t"]
                cur["t1"] = e["t"]
            if e["kind"] == "message" and cur is not None:
                f = finals.get(e["id"])
                exact = exact and f is not None
                cur["usage"][e["id"]] = (f[0], f[1]) if f else (e["model"], _priced(e["usage"]))
            elif e["kind"] == "call" and cur is not None:
                cur["calls_by_tool"][e["name"]] = cur["calls_by_tool"].get(e["name"], 0) + 1
                if e["name"] == SUBMIT:
                    cur["submit_t"] = e["t"]
            elif e["kind"] == "result":
                d = e["data"]
                if cur is not None and e["name"] == SUBMIT and d.get("job"):
                    # The resubmission is a land_submit that queued a job: one refused before any job exists (a rebase still in
                    # progress, out of lease) leaves the round open. Its time is the call's, not the answer's, which blocks
                    # through verification.
                    cur["resubmitted"], cur["t1"] = True, cur.pop("submit_t", e["t"])
                    rounds.append(cur)
                    cur = None
                if e["name"] in OUTCOME_CALLS and d.get("state") == "rejected" and d.get("reason") == "rebase_conflict" and cur is None:
                    cur = open_round("rejection", "in_session", d.get("job"), e["t"])
                    seen_jobs.add(d.get("job"))
                elif e["name"] == SYNC and d.get("status") == "conflict" and cur is None:
                    cur = open_round("sync", "in_session", None, e["t"])
    if cur is not None:
        cur.pop("submit_t", None)
        rounds.append(cur)
    out = []
    for r in rounds:
        usage: dict = {}
        tokens = zero_tokens()
        for model, priced in r.pop("usage").values():
            into = usage.setdefault(model, pricing.zero_usage())
            for c in pricing.CLASSES:
                into[c] += priced[c]
            tokens = add_tokens(tokens, _tokens_of(priced))
        t0, t1, acc = r.pop("t0"), r.pop("t1"), r.pop("acc")
        out.append({**r, "tokens": tokens, "tokens_total": tokens_total(tokens), "cost_usd": round(pricing.cost(usage)[0], 4),
                    "wall_s": round(acc + ((t1 - t0) if t0 is not None and t1 is not None else 0.0), 2),
                    "token_basis": ("each message's final usage (transcript)" if exact else
                                    "the stream's per-message usage: input classes exact, output a lower bound")})
    return out


def compute(run: dict, run_dir: Path | str | None = None) -> dict:
    run_dir = Path(run_dir) if run_dir is not None else None
    fleet = (run.get("extras") or {}).get("fleet") is not None or run.get("setup") == "S3"
    rounds: list[dict] = []
    unresolved = []
    rejections = 0
    for t in run["tasks"]:
        rejections += sum(_is_conflict(r) for r in t.get("rejections") or [])
        logs = _task_logs(run_dir, t) if (fleet and run_dir is not None) else []
        mine = _stream_rounds(t, logs) if logs else _record_rounds(t)
        for r in mine:
            r["resolved_and_landed"] = bool(r["resubmitted"] and t.get("landed"))
        rounds += mine
        if not t.get("landed") and t.get("invocations"):
            last = (t.get("rejections") or [{}])[-1]
            if _is_conflict(last):
                unresolved.append({"task": t["id"], "why": f"its last rejection was {last.get('reason')}", "status": t.get("status")})
            elif mine and not mine[-1]["resubmitted"]:
                unresolved.append({"task": t["id"], "why": f"a {mine[-1]['kind']} conflict round never reached a resubmission", "status": t.get("status")})
    tokens = zero_tokens()
    calls: dict[str, int] = {}
    for r in rounds:
        tokens = add_tokens(tokens, r["tokens"])
        for k, v in r["calls_by_tool"].items():
            calls[k] = calls.get(k, 0) + v
    bases = sorted({r["token_basis"] for r in rounds})
    return {
        "version": VERSION,
        "setup": run.get("setup"),
        "lease_mode": lease_mode(run, run_dir),
        "conflict_rejections": rejections,
        "rounds_total": len(rounds),
        "rejection_rounds": sum(r["kind"] == "rejection" for r in rounds),
        "sync_rounds": sum(r["kind"] == "sync" for r in rounds),
        "resolved_and_landed": sum(r["resolved_and_landed"] for r in rounds),
        "rework": {"tokens": tokens, "tokens_total": tokens_total(tokens), "cost_usd": round(sum(r["cost_usd"] for r in rounds), 4),
                   "wall_s": round(sum(r["wall_s"] for r in rounds), 2), "token_basis": bases},
        "calls_by_tool": dict(sorted(calls.items())),
        "unresolved_at_end": unresolved,
        "markers": markers(run, run_dir),
        "rounds": rounds,
        "source": "bench/harness/conflicts.py",
    }


def of(run: dict, run_dir: Path | str | None = None) -> dict:
    """The block as the run recorded it, or computed now from the run's directory (a run from before it). Never rewrites the run."""
    recorded = run.get("conflicts")
    return recorded if isinstance(recorded, dict) and recorded.get("version") == VERSION else compute(run, run_dir)


def lease_mode(run: dict, run_dir: Path | None) -> str | None:
    """S3's lease mode: run.json config.lease_mode, else fleetd's config in the run directory (absent key: exclusive, fleet's
    rule for a config from before lease modes), else exclusive for a run that predates them. None for a setup without fleet."""
    if run.get("setup") != "S3":
        return None
    mode = (run.get("config") or {}).get("lease_mode")
    if mode:
        return mode
    path = run_dir / "fleet-repo" / ".fleet" / "config.json" if run_dir else None
    if path and path.is_file():
        try:
            return json.loads(path.read_text()).get("lease_mode") or "exclusive"
        except ValueError:
            return "unknown"
    return "exclusive"


def summary_line(c: dict) -> str:
    rw, m = c["rework"], c["markers"]
    return (f"- Conflicts{' (lease mode ' + c['lease_mode'] + ')' if c.get('lease_mode') else ''}: {c['conflict_rejections']} conflict rejections, "
            f"{c['sync_rounds']} found at workspace_sync first; {c['rounds_total']} resolve rounds, {c['resolved_and_landed']} resolved and landed; "
            f"rework {rw['tokens_total']:,} tokens, ${rw['cost_usd']:.4f}, {rw['wall_s'] / 60:.1f} min; "
            f"left unresolved {len(c['unresolved_at_end'])}; conflict-marker lines on trunk {m['marker_lines']} "
            f"({m['diffs']} of {m['landed']} landed diffs read)")


def totals(blocks: list[dict]) -> dict:
    """Sum of several runs' blocks (one arm)."""
    out = {"runs": len(blocks), "conflict_rejections": 0, "rejection_rounds": 0, "sync_rounds": 0, "rounds_total": 0, "resolved_and_landed": 0,
           "unresolved": 0, "tokens_total": 0, "cost_usd": 0.0, "wall_s": 0.0, "marker_lines": 0}
    for c in blocks:
        out["conflict_rejections"] += c["conflict_rejections"]
        out["sync_rounds"] += c["sync_rounds"]
        out["rejection_rounds"] += c.get("rejection_rounds", c["rounds_total"] - c["sync_rounds"])
        out["rounds_total"] += c["rounds_total"]
        out["resolved_and_landed"] += c["resolved_and_landed"]
        out["unresolved"] += len(c["unresolved_at_end"])
        out["tokens_total"] += c["rework"]["tokens_total"]
        out["cost_usd"] += c["rework"]["cost_usd"]
        out["wall_s"] += c["rework"]["wall_s"]
        out["marker_lines"] += c["markers"]["marker_lines"]
    return out

