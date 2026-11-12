"""run.json (stable schema, documented in bench/README.md), the per-run summary, the comparison table."""
from __future__ import annotations

import difflib
import itertools
import json
import os
import random
import re
import time
from pathlib import Path

import budget
import conflicts
import login_stall
import friendliness
import pricing
from common import SCHEMA_VERSION, Config, concurrency
from stream import TOKEN_CLASSES, add_tokens, sub_tokens, tokens_total, zero_tokens

# The shape of a real key or login token, sk-ant-oat01-... A repo's docs and an agent's test fixtures may hold
# placeholders like sk-ant-... or sk-ant-test, and those are not secrets (langchain's trunk has one).
SECRET_PATTERN = r"sk-ant-[a-z]+[0-9]*-[A-Za-z0-9_-]{20,}"
SECRET = re.compile(SECRET_PATTERN.encode())



def last_landing_s(rows) -> float | None:
    """Seconds from the run's start to the last landing: the protocol's wall-clock measure. None when nothing landed.
    A task that never lands spends its budget after that moment; `run_s` has the whole run."""
    ends = [r["ended_s"] for r in rows if r.get("landed") and r.get("ended_s") is not None]
    return round(max(ends), 1) if ends else None

def _add_usage(into: dict, usage_by_model: dict) -> dict:
    for model, usage in usage_by_model.items():
        slot = into.setdefault(model, pricing.zero_usage())
        for c in pricing.CLASSES:
            slot[c] += usage.get(c, 0)
    return into


def _exploration(invs: list[dict]) -> tuple[dict, dict | None]:
    """Tokens before the task's first edit, and that edit. A session may spend whole invocations without one."""
    tokens = zero_tokens()
    for inv in invs:
        tokens = add_tokens(tokens, inv["exploration_tokens"])
        if inv["first_edit"]:
            return tokens, {**inv["first_edit"], "attempt": inv.get("attempt")}
    return tokens, None


def cost_measures(usage: dict, reported: float) -> dict:
    """The plan's primary measure with its cross-check: tokens by class x the official price, against the CLI's
    own reported cost, and how much of the computed cost is cache writes."""
    computed, unpriced = pricing.cost(usage)
    writes_only = {m: {"cache_write_5m": u.get("cache_write_5m", 0), "cache_write_1h": u.get("cache_write_1h", 0)} for m, u in usage.items()}
    write_cost, _ = pricing.cost(writes_only)
    diff = computed - reported
    return {"computed_usd": round(computed, 6), "reported_usd": round(reported, 6), "difference_usd": round(diff, 6),
            "difference_pct": round(100 * diff / reported, 3) if reported else None, "unpriced_models": unpriced,
            "cache_write_cost_share": round(write_cost / computed, 4) if computed else None, "price_source": pricing.source()}


def _task_row(rec: dict, score: dict, probe: str | None = None) -> dict:
    invs = rec["invocations"]
    tokens, rework, cost = zero_tokens(), zero_tokens(), 0.0
    for i, inv in enumerate(invs):
        tokens = add_tokens(tokens, inv["tokens"])
        if i > 0:
            rework = add_tokens(rework, inv["tokens"])
        cost += inv["cost_usd"]
    tools: dict[str, int] = {}
    usage: dict[str, dict[str, int]] = {}
    for inv in invs:
        _add_usage(usage, inv["usage_by_model"])
        for k, v in inv["tool_counts"].items():
            tools[k] = tools.get(k, 0) + v
    exploration, edit = _exploration(invs)
    # The per-invocation figures must add up to the CLI's own running total for the session.
    finished = [i for i in invs if i["has_result"]]
    accounting_ok = not finished or finished[-1]["cumulative_tokens"] == tokens or len(finished) != len(invs)
    row = {
        "id": rec["id"],
        "agent": rec["agent"],
        "status": rec["status"],
        "landed": rec["landed"],
        "landed_sha": rec["landed_sha"],
        "hidden_pass": score["hidden_pass"],
        "hidden": score["hidden"],
        "regressions_at_commit": score["regressions_at_commit"],
        "fix_rounds": rec["fix_rounds"],
        "rejections": rec["rejections"],
        "session_id": rec.get("session_id"),
        "tokens": tokens,
        "tokens_total": tokens_total(tokens),
        "rework_tokens": rework,
        "cost_usd": round(cost, 4),
        "cost_computed_usd": round(pricing.cost(usage)[0], 4),
        "usage_by_model": usage,
        "exploration_tokens": exploration,
        "exploration_tokens_total": tokens_total(exploration),
        "first_edit": edit,
        "memorisation_probe": probe,
        "turns": sum(i["num_turns"] for i in invs),
        "duration_ms": sum(i["duration_ms"] for i in invs),
        "duration_api_ms": sum(i["duration_api_ms"] for i in invs),
        "throttle_ms": sum(i["throttle_ms"] for i in invs),
        "api_retries": [r for i in invs for r in i["api_retries"]],
        "rate_limit_events": sum(len(i["rate_limit_events"]) for i in invs),
        "tool_counts": tools,
        "files_read": sorted({f for i in invs for f in i["files_read"]}),
        "files_edited": sorted({f for i in invs for f in i["files_edited"]}),
        "files_in_bash": sorted({f for i in invs for f in i["files_in_bash"]}),
        "files_changed": score["files_changed"],
        "accounting_ok": accounting_ok,
        "tokens_truncated": any(i.get("tokens_truncated") for i in invs),  # a killed session whose last message the API's usage record does not cover
        "active_s": round(sum(i.get("active_s") or 0 for i in invs), 2),
        "blocked_s": round(sum(i.get("blocked_s") or 0 for i in invs), 2),
        "permission_denials": sum(i["permission_denials"] for i in invs),
        "cpu_s": round(sum(i["cpu_s"] for i in invs), 2),
        "phases": rec["phases"],
        "assigned_s": rec.get("assigned_s"),
        "ended_s": rec.get("ended_s"),
        # A session the harness stopped because the login would have ended under it (driver.Runner.invoke; impossible since the
        # start is checked against the whole safety stop). Kept on the row even when the task's job landed afterwards, so the
        # gate can refuse the run whatever the outcome (pilot_rules.refuse_token_cut).
        "token_cut": bool(rec.get("token_cut")),
        "invocations": [
            {k: i.get(k) for k in ("attempt", "resume", "exit", "failed", "subtype", "terminal_reason", "stop_reason",
                                   "api_error_status", "num_turns", "wall_s", "cpu_s", "started_s", "duration_ms",
                                   "duration_api_ms", "throttle_ms", "cost_usd", "cost_computed_usd", "first_edit", "exploration_tokens", "tokens", "cumulative_tokens", "cumulative_cost_usd", "usage_source", "message_tokens",
                                   "models", "malformed_lines", "lines", "log", "active_s", "blocked_s", "killed_by", "tokens_truncated",
                                   "hard_stop_s", "hard_lowered_by_token", "token_cut")}
            for i in invs
        ],
    }
    if "probe" in rec:
        p = rec["probe"]
        row["probe"] = {k: p.get(k) for k in ("tokens", "cumulative_tokens", "usage_source", "cost_usd", "cumulative_cost_usd",
                                              "num_turns", "failed", "result_text", "tool_counts")}
    return row


def duplicated_reads(rows: list[dict]) -> dict:
    """Files two or more tasks looked at. Read-tool calls are exact; paths named in Bash commands are the
    approximate view, needed because real agents mostly read with `cat`."""
    def shared(key: str) -> dict:
        by_file: dict[str, int] = {}
        for r in rows:
            for f in r[key]:
                by_file[f] = by_file.get(f, 0) + 1
        dup = {f: n for f, n in by_file.items() if n > 1}
        return {"files": len(by_file), "files_seen_by_more_than_one_task": len(dup),
                "duplicates": sum(n - 1 for n in dup.values()), "top": sorted(dup.items(), key=lambda kv: -kv[1])[:10]}

    return {"read_tool": shared("files_read"), "bash_paths_approx": shared("files_in_bash")}


def audit_intervals(intervals, slots: int = 1) -> dict:
    """The slot audit over (start, end, label) intervals of every full-suite run. `overlaps` counts neighbours in start order
    that overlap, which is zero exactly when no two runs overlapped; with one slot that is the whole test. With N slots the
    test is the peak: never more than N runs at once. `over_limit_s` is the time spent above N; both are kept at one slot too."""
    intervals = sorted(intervals)
    overlaps = [(a[2], b[2]) for a, b in zip(intervals, intervals[1:]) if b[0] < a[1]]
    peak, spent = concurrency(intervals)
    over = round(sum(v for k, v in spent.items() if int(k) > slots), 3)
    return {"full_suite_runs": len(intervals), "overlaps": len(overlaps), "overlap_pairs": overlaps[:10], "slots": slots,
            "peak": peak, "held": peak <= slots, "over_limit_s": over, "time_at_concurrency_s": spent,
            "intervals": [[round(s, 3), round(e, 3), label] for s, e, label in intervals]}


def slot_audit(sandbox, agent_tests: dict) -> dict:
    """Prove the test slots held: never more full-suite runs at once than there are slots (one, unless --test-slots), across
    the harness's suites (the landing lane, the scorer), fleet's verifier (imported into sandbox.suites) and the agents' own."""
    intervals = [(s.started_at, s.ended_at, s.label) for s in sandbox.suites]
    for agent, runs in agent_tests.items():
        intervals += [(r["slot_start"], r["ended_at"], f"{agent}:pytest") for r in runs if r.get("full_suite")]
    return audit_intervals(intervals, getattr(sandbox, "test_slots", 1))


def slot_line(slot: dict) -> str:
    """The summary's words for the audit. One slot: the words it always had."""
    n = slot.get("slots", 1)
    if n == 1:
        return f"{slot['full_suite_runs']} full-suite runs, {slot['overlaps']} overlaps"
    return (f"{slot['full_suite_runs']} full-suite runs on {n} slots, at most {slot['peak']} at once"
            f"{'' if slot['held'] else ' (MORE THAN THE SLOTS)'}; seconds at each level {slot['time_at_concurrency_s']}")


# A task with one of these says nothing about the agent or the setup: the harness, the login or the run failed.
INSTRUMENT_STATUSES = ("harness_error", "token_refused", "rate_limited", "not_started", "token_cut")


def instrument_failures(rows: list[dict], errors: list[str], aborted: str | None, usage_before: dict, usage_after: dict) -> dict:
    """Reported apart from task failures and left out of the pass-rate denominator (eval notes, item 6)."""
    usage_errors = [u["error"] for u in (usage_before, usage_after) if "error" in u]
    return {"tasks": {r["id"]: r["status"] for r in rows if r["status"] in INSTRUMENT_STATUSES},
            "usage_endpoint_errors": usage_errors, "errors": errors, "aborted": aborted}


def lease_compliance(rows: list[dict], extras: dict) -> dict | None:
    """S4: share of files in a task's landed diff that it had recorded a lease on. From the diff, not from
    tool calls, because real agents edit through Bash as well. S3 computes its own from fleet's log."""
    if "fleet" in extras:
        return extras["fleet"]["lease_compliance"]
    if "acquired" not in extras:
        return None
    acquired = {tuple(a) for a in extras["acquired"]}
    changed = [(r["id"], f) for r in rows for f in r["files_changed"]]
    inside = sum((t, f) in acquired or (t, f"/workspace/{f}") in acquired for t, f in changed)
    return {"changed_files": len(changed), "inside_lease": inside, "share": round(inside / len(changed), 3) if changed else None}


def build_run(*, cfg: Config, run_id, setup, agents, tasks, records, scored, agent_tests, egress, sandbox, run_s,
              scoring_s, started_at, load_start, usage_before, usage_after, errors, aborted, env,
              token_waits: list[dict] | None = None, pre_run_token_wait_s: float = 0.0) -> dict:
    workload = cfg.workload
    probes = workload.probe_labels()
    rows = [_task_row(records[t["id"]], scored["per_task"][t["id"]], probes["labels"].get(t["id"])) for t in tasks]
    tokens, cost, wasted = zero_tokens(), 0.0, zero_tokens()
    wasted_cost, rework = 0.0, zero_tokens()
    usage: dict[str, dict[str, int]] = {}
    tool_counts: dict[str, int] = {}
    exploration = zero_tokens()
    for r in rows:
        tokens = add_tokens(tokens, r["tokens"])
        exploration = add_tokens(exploration, r["exploration_tokens"])
        _add_usage(usage, r["usage_by_model"])
        for k, v in r["tool_counts"].items():
            tool_counts[k] = tool_counts.get(k, 0) + v
        rework = add_tokens(rework, r["rework_tokens"])
        cost += r["cost_usd"]
        if not r["landed"]:
            wasted = add_tokens(wasted, r["tokens"])
            wasted_cost += r["cost_usd"]
    instrument = instrument_failures(rows, errors, aborted, usage_before, usage_after)
    n = len(rows) - len(instrument["tasks"])
    n_pass = sum(r["hidden_pass"] for r in rows)
    reasons: dict[str, int] = {}
    for r in rows:
        for rej in r["rejections"]:
            reasons[rej["reason"]] = reasons.get(rej["reason"], 0) + 1
    lane_suites = [s for s in sandbox.suites if s.label.startswith("land-")]
    score_suites = [s for s in sandbox.suites if s.label.startswith("score-")]
    per_agent_cpu = {a.name: round((a.cpu_at_stop or 0) - a.cpu_at_start, 2) for a in agents}
    own_runs = [r for runs in agent_tests.values() for r in runs]
    extras = setup.extras()
    u0, u1 = usage_before, usage_after
    throttle_ms = sum(r["throttle_ms"] for r in rows)
    models = sorted({m for r in rows for i in r["invocations"] for m in (i["models"] or [])})
    input_side = tokens["input"] + tokens["cache_write"] + tokens["cache_read"]
    result = {
        "schema_version": SCHEMA_VERSION,
        "run_id": run_id,
        "workload": workload.describe(),
        "setup": cfg.setup,
        "fake_agent": cfg.fake,
        "label": cfg.label,
        # A run whose scoring could not finish (a suite timed out twice) is not usable either: protocol A12 item 5, a cut run.
        "complete": not (errors or aborted or scored.get("scoring_incomplete")),
        "aborted": aborted,
        "scoring_incomplete": scored.get("scoring_incomplete"),
        "errors": errors,
        "config": {
            "model_requested": cfg.model, "effort": cfg.effort, "max_turns": cfg.max_turns, "agents": len(agents),
            "task_timeout_s": cfg.task_timeout_s, "suite_timeout_s": cfg.suite_timeout_s,
            "max_fix_rounds": cfg.max_fix_rounds, "union_changelog": cfg.union_changelog, "seed": cfg.seed,
            "tasks": [t["id"] for t in tasks], "order": cfg.order, "order_resolved": cfg.order_resolved,
            "setup_position": cfg.setup_position, "invocation_timeout_s": setup.invocation_timeout(),
            "active_time_budget": True, "hard_stop_s": int(setup.invocation_timeout() * budget.HARD_FACTOR), "order_seed": cfg.order_seed,
            "test_slots": cfg.test_slots, "verify_width": setup.verify_width() if hasattr(setup, "verify_width") else None,
            "lease_mode": setup.lease_mode() if hasattr(setup, "lease_mode") else None,
            "token_source": getattr(cfg, "token_source", "host"),
            "forced_conflict": getattr(cfg, "forced_conflict", None),
        },
        "environment": {**env, "load_start": round(load_start[0], 2), "load_end": round(os.getloadavg()[0], 2),
                        "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(started_at))},
        "models": models,
        "tools_offered": next((i["init"].get("tools") for rec in records.values() for i in rec["invocations"] if i.get("init")), None),
        "accounting_mismatches": [r["id"] for r in rows if not r["accounting_ok"]],
        "tokens_truncated_tasks": [r["id"] for r in rows if r["tokens_truncated"]],
        "pass_rate": round(n_pass / n, 4) if n else 0,
        "tasks_total": len(rows),
        "tasks_scored": n,
        "instrument_failures": instrument,
        "tasks_landed": sum(r["landed"] for r in rows),
        "tasks_hidden_pass": n_pass,
        "wall": {"run_s": round(run_s, 1), "last_landing_s": last_landing_s(rows), "throttle_s": round(throttle_ms / 1000, 1), "scoring_s": round(scoring_s, 1),
                 # Agent starts held for the host to renew the login (driver.Runner.token_for). token_wait_s is the union of those
                 # intervals (seconds when at least one start was held), recorded and NOT taken out of any time: other agents and the
                 # lane may have been working then. login_stall_s is the part in which no agent was working at all (the whole run
                 # stalled on the login, login_stall.py); pilot_rules.py takes only that out of its times and prints the raw beside.
                 "token_wait_s": round(budget._union_s([(w["start_s"], w["end_s"]) for w in token_waits or []]), 1),
                 "login_stall_s": round(login_stall.total(login_stall.stalls(token_waits or [], rows)), 1),
                 "token_waits": token_waits or [], "pre_run_token_wait_s": round(pre_run_token_wait_s, 1)},
        "cpu": {
            "agent_containers_s": round(sum(per_agent_cpu.values()), 1), "per_agent_s": per_agent_cpu,
            "landing_suites_s": round(sum(s.cpu_s for s in lane_suites), 1), "landing_suite_runs": len(lane_suites),
            "scoring_suites_s": round(sum(s.cpu_s for s in score_suites), 1),
            "agent_pytest_runs": len(own_runs), "agent_full_suite_runs": sum(bool(r.get("full_suite")) for r in own_runs),
            "agent_pytest_cpu_s": round(sum(r["cpu_s"] for r in own_runs), 1),
            "agent_pytest_exits": [r["exit"] for r in own_runs],
            "agent_slot_wait_s": round(sum(r["slot_wait_s"] for r in own_runs), 1),
        },
        "tokens": tokens,
        "tokens_total": tokens_total(tokens),
        "cost_usd": round(cost, 4),
        "cost": cost_measures(usage, cost),
        "cost_computed_usd": round(pricing.cost(usage)[0], 4),
        "usage_by_model": usage,
        "cache_write_share": round(tokens["cache_write"] / input_side, 4) if input_side else None,
        "tool_counts": dict(sorted(tool_counts.items(), key=lambda kv: -kv[1])),
        "exploration_tokens": exploration,
        "exploration_tokens_total": tokens_total(exploration),
        "memorisation": {"source": probes["source"], "labels": {t["id"]: probes["labels"].get(t["id"]) for t in tasks}},
        "quarantine": {"count": len(workload.quarantine()), "tests": workload.quarantine(), "source": "the workload's quarantine.txt and repo.json quarantine_extra"},
        "flaky": [*setup.landing_flaky(), *scored["flaky"]],
        "landing_reruns": setup.landing_reruns,
        "tokens_per_landed_change": round(tokens_total(tokens) / n_pass) if n_pass else None,
        "tokens_per_landed_change_by_class": {c: round(tokens[c] / n_pass) for c in TOKEN_CLASSES} if n_pass else None,
        "wasted_tokens": wasted,
        "wasted_tokens_total": tokens_total(wasted),
        "wasted_cost_usd": round(wasted_cost, 4),
        "rework_tokens": rework,
        "rework_tokens_total": tokens_total(rework),
        "rework_rounds": sum(r["fix_rounds"] for r in rows),
        # S3's names for the same two events: fleet rejects with its own fixed vocabulary.
        "merge_conflicts": reasons.get("conflict", 0) + reasons.get("rebase_conflict", 0),
        "red_suites": reasons.get("red_suite", 0) + reasons.get("verification_failed", 0),
        "rejections_by_reason": reasons,
        "broken_trunk_events": scored["broken_trunk_events"],
        "regressions_count": scored["regressions_count"],
        "duplicated_reads": duplicated_reads(rows),
        "slot": slot_audit(sandbox, agent_tests),
        "lease_compliance": lease_compliance(rows, extras),
        "egress": egress,
        "account": {
            "before": u0, "after": u1,
            "five_hour_delta_pct": (u1["five_hour_pct"] - u0["five_hour_pct"]) if "five_hour_pct" in u0 and "five_hour_pct" in u1 else None,
            "seven_day_delta_pct": (u1["seven_day_pct"] - u0["seven_day_pct"]) if "seven_day_pct" in u0 and "seven_day_pct" in u1 else None,
        },
        "tasks": rows,
        "scoring": {k: v for k, v in scored.items() if k != "per_task"},
        "extras": extras,
    }
    result["agent_friendliness"] = friendliness.compute(result, Path(cfg.out).resolve())  # the 0.1.0 gate counts, from the same run's own data
    result["conflicts"] = conflicts.compute(result, Path(cfg.out).resolve())  # markers on trunk, unresolved conflicts, resolve rounds
    return result


def secret_scan(run_dir: Path, setup) -> dict:
    """Search everything the run wrote for a Claude token, redact any hit, report only where. Worktrees and
    git stores are skipped, except that the final trunk tree is grepped."""
    files, hits = [], 0
    secrets = setup.secrets()
    from common import git
    # A repository may carry token-shaped test fixtures of its own (pydantic-ai's secret-detector tests do). A string
    # that is already in the workload's first commit, the pin, is the repository's and not a leak of this run; the
    # run's real secrets are searched for by value below whatever they look like.
    root = git(setup.trunk, "rev-list", "--max-parents=0", "main", check=False).stdout.split()
    known = set()
    if root:
        known = set(SECRET.findall(git(setup.trunk, "grep", "-hoE", SECRET_PATTERN, root[-1], check=False).stdout.encode()))
    # cache and tmp hold fleet's dependency tree and verifier scratch: third-party code and trunk exports.
    skip = {"trunk.git", "ws", "landing", "score", "cache", "tmp", "scratch"}
    for d, dirs, names in os.walk(run_dir):
        dirs[:] = [x for x in dirs if x not in skip and x != ".git"]
        for name in names:
            path = Path(d) / name
            data = path.read_bytes()
            found = sum(m not in known for m in SECRET.findall(data)) + sum(data.count(s) for s in secrets)
            if found:
                hits += found
                files.append(str(path.relative_to(run_dir)))
                data = SECRET.sub(lambda m: m.group(0) if m.group(0) in known else b"<REDACTED>", data)
                for s in secrets:
                    data = data.replace(s, b"<REDACTED>")
                path.write_bytes(data)
    in_trunk: list[str] = []
    for line in git(setup.trunk, "grep", "-oE", SECRET_PATTERN, "main", check=False).stdout.strip().splitlines():
        if line.rsplit(":", 1)[-1].encode() not in known:  # main:path:match
            in_trunk.append(line.rsplit(":", 1)[0])
    for needle in (s.decode() for s in secrets):
        in_trunk += git(setup.trunk, "grep", "-c", needle, "main", check=False).stdout.strip().splitlines()
    return {"hits": hits + len(in_trunk), "files": files + in_trunk}


def _k(n: int | None) -> str:
    if n is None:
        return "-"
    return f"{n / 1e6:.2f}M" if n >= 1_000_000 else f"{n / 1e3:.1f}k" if n >= 1000 else str(n)


LABELS = {"development-rerun": "development rerun (in-sample, A7): never pooled with the pilot"}


def label_lines(label: str | None) -> list[str]:
    """The header every summary of a labelled run carries."""
    return [f"**{LABELS.get(label, 'label: ' + label)}**", ""] if label else []


def summary(run: dict) -> str:
    t = run["tokens"]
    c = run["cost"]
    lines = [
        f"# {run['setup']} run {run['run_id']}{' (FAKE AGENT, synthetic tokens)' if run['fake_agent'] else ''}",
        "",
        *label_lines(run.get("label")),
        f"- Workload: {run['workload']['name']} at {str(run['workload']['pin'])[:12]}; suite: {run['workload']['verifier']}; quarantined tests: {run['quarantine']['count']}; flaky (passed on a rerun): {len(run['flaky'])} {[(f['stage'], f['test']) for f in run['flaky']] or ''}; landing suites rerun: {len(run['landing_reruns'])}",
        f"- Models: {', '.join(run['models']) or '-'} (requested {run['config']['model_requested']}, effort {run['config']['effort']}); agents: {run['config']['agents']}",
        f"- Hidden tests: {run['tasks_hidden_pass']}/{run['tasks_total']} tasks pass ({run['pass_rate']:.0%}); landed: {run['tasks_landed']}/{run['tasks_total']}",
        f"- Wall-clock: {run['wall']['run_s']} s until every agent stopped; {run['wall'].get('last_landing_s', last_landing_s(run['tasks'].values() if isinstance(run['tasks'], dict) else run['tasks']))} s to the last landing (protocol §3); reported throttle waits {run['wall']['throttle_s']} s; load {run['environment']['load_start']} at start, {run['environment']['load_end']} at end",
        f"- CPU-seconds: agents {run['cpu']['agent_containers_s']}, landing suites {run['cpu']['landing_suites_s']} ({run['cpu']['landing_suite_runs']} runs), agents' own pytest {run['cpu']['agent_pytest_cpu_s']} ({run['cpu']['agent_pytest_runs']} runs, {run['cpu']['agent_full_suite_runs']} full)",
        f"- Tokens: input {_k(t['input'])}, cache write {_k(t['cache_write'])}, cache read {_k(t['cache_read'])}, output {_k(t['output'])}, total {_k(run['tokens_total'])}; cache writes {run['cache_write_share'] if run['cache_write_share'] is None else f"{run['cache_write_share']:.1%}"} of input-side tokens and {c['cache_write_cost_share'] if c['cache_write_cost_share'] is None else f"{c['cache_write_cost_share']:.1%}"} of cost",
        f"- Cost: computed ${c['computed_usd']:.2f} (tokens by class x official price, {c['price_source']['url']}, fetched {c['price_source']['fetched']}); Claude Code reported ${c['reported_usd']:.2f}; difference ${c['difference_usd']:+.4f} ({c['difference_pct']}%){f"; no price for {c['unpriced_models']}" if c['unpriced_models'] else ''}",
        f"- Tools: {run['tool_counts'] or 'none'}; exploration before the first edit: {_k(run['exploration_tokens_total'])} tokens",
        f"- Tokens per hidden-test-passing task: {_k(run['tokens_per_landed_change'])}; wasted (never landed): {_k(run['wasted_tokens_total'])}; rework (fix rounds): {_k(run['rework_tokens_total'])} over {run['rework_rounds']} rounds",
        f"- Conflicts: {run['merge_conflicts']}; red suites at landing: {run['red_suites']}; rejections: {run['rejections_by_reason'] or 'none'}",
        f"- Broken-trunk events: {run['broken_trunk_events']}; regressions on final trunk: {run['regressions_count']}; agent-written tests: {run['scoring']['agent_written_tests']}",
        f"- Test slot: {slot_line(run['slot'])}; files seen by more than one task: {run['duplicated_reads']['read_tool']['files_seen_by_more_than_one_task']} via Read, about {run['duplicated_reads']['bash_paths_approx']['files_seen_by_more_than_one_task']} via Bash",
        f"- Egress: allowed {run['egress']['allowed_tunnels_by_host']}, blocked {run['egress']['blocked_total']} {sorted({b['host'] for b in run['egress']['blocked']}) or ''}",
        f"- Account: 5-hour {run['account']['before'].get('five_hour_pct', '-')}% -> {run['account']['after'].get('five_hour_pct', '-')}%, weekly {run['account']['before'].get('seven_day_pct', '-')}% -> {run['account']['after'].get('seven_day_pct', '-')}%",
    ]
    if run["lease_compliance"]:
        lines.append(f"- Lease compliance: {run['lease_compliance']}")
    if run.get("tokens_truncated_tasks"):
        lines.append(f"- Tokens truncated (a session was killed mid-turn; its output is the API's last usage record, or the stream's opening snapshot where the transcript lacked it): {run['tokens_truncated_tasks']}")
    if run["errors"] or run["aborted"]:
        lines.append(f"- INCOMPLETE: aborted={run['aborted']} errors={run['errors']}")
    if run.get("scoring_incomplete"):
        si = run["scoring_incomplete"]
        lines.append(f"- SCORING INCOMPLETE, DO NOT USE THIS RUN (a cut run: discard it whole and repeat it once, protocol A12 item 5): "
                     f"suite {si['suite']} {si['reason']} at {si['timeouts_s']} s; hidden-test results and regressions were not scored")
    instrument = run.get("instrument_failures") or {}
    if instrument.get("tasks") or instrument.get("usage_endpoint_errors"):
        lines.append(f"- Instrument failures (not task failures, not in the pass-rate denominator): {instrument['tasks']}; usage endpoint: {instrument['usage_endpoint_errors']}")
    fleet = run.get("extras", {}).get("fleet")
    if fleet:
        lines += _fleet_summary(fleet)
    if run.get("agent_friendliness"):
        lines += friendliness.summary_lines(run["agent_friendliness"])
    if run.get("conflicts"):
        lines.append(conflicts.summary_line(run["conflicts"]))
    if (run["wall"].get("token_wait_s") or 0) > 0:
        lines.append(f"- Agent starts held for the login: {run['wall']['token_wait_s']} s over {len(run['wall']['token_waits'])} waits (at least one start held); "
                     f"of it the whole run stalled, no agent working, {run['wall'].get('login_stall_s', 0)} s: only that is left out of the gate's times")
    lines += ["", "| task | agent | status | hidden | fix rounds | rejections | tokens | explore | cost | turns | agent s | cpu s | tools | probe |",
              "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in run["tasks"]:
        rej = ",".join(x["reason"] for x in r["rejections"]) or "-"
        lines.append(f"| {r['id']} | {r['agent']} | {r['status']} | {'pass' if r['hidden_pass'] else 'FAIL'} | {r['fix_rounds']} | {rej} | "
                     f"{_k(r['tokens_total'])} | {_k(r['exploration_tokens_total'])} | ${(r['cost_computed_usd'] or r['cost_usd']):.2f} | {r['turns']} | {r['phases'].get('agent_s', 0)} | {r['cpu_s']} | "
                     f"{' '.join(f'{k}:{v}' for k, v in sorted(r['tool_counts'].items(), key=lambda kv: -kv[1]))} | {r['memorisation_probe'] or '-'} |")
    return "\n".join(lines) + "\n"


def _fleet_summary(f: dict) -> list[str]:
    done = [l for l in f["landings"] if l["state"] == "landed"]
    mean = lambda key: round(sum(l[key] or 0 for l in done) / len(done), 1) if done else 0
    tools: dict[str, int] = {}
    for u in f["tool_usage"].values():
        for k, v in u["tools"].items():
            tools[k] = tools.get(k, 0) + v
    board_bytes = sum(d["board_intents"]["bytes"] + d["trunk_digest"]["bytes"] for d in f["digest_and_board"].values())
    return [
        f"- Fleet leases: waited {f['lease_wait_total_s']} s in all, per agent { {a: w['total_s'] for a, w in f['lease_waits'].items()} }; denials {f['lease_denials_by_reason'] or 'none'}; live at the end: {len(f['leases_live_at_end'])}",
        f"- Fleet landings: rejected {f['landings_rejected_by_reason'] or 'none'}; {f['verification_attempts']} verification attempts, {f['flaky_passes']} flaky passes; on average {mean('queue_wait_s')} s in the queue, {mean('verify_s')} s verifying",
        f"- Fleet early warnings: {(f.get('edit_warnings') or {}).get('by_via') or 'none'}; cleared {(f.get('edit_warnings') or {}).get('cleared', 0)}; out-of-lease rejections at the fence: {f['lease_compliance']['out_of_lease_rejections']}",
        f"- Fleet hook: {f['hook_calls']} calls, {f['edit_checks']} edit checks, {f['edit_denials']} denied; needs-human: {f['human_interventions']} (each one a human intervention, rejected automatically)",
        f"- Fleet tools: {tools or 'none'}; board and digest returned {board_bytes} bytes in all",
        *_batched_line(f.get("batched")),
    ]


def _batched_line(b: dict | None) -> list[str]:
    if not b:
        return []  # a run from before the batched lane's measures
    inv = b["invalidations"]
    return [f"- Fleet lane: {b['landings_behind_head']} landings verified behind the head; {inv['count']} invalidated verifications ({inv['seconds']} s); "
            f"baselines handed off {b['baselines']['handed_off']}, cached {b['baselines']['cached']}, computed {b['baselines']['computed']}; "
            f"full suites per verification {b['full_suites_per_verification']}; at most {b['peak_verifications']} verifications at once {b['time_at_verifications_s']}"]


def _bootstrap_ci(pairs_a: dict[str, list[float]], pairs_b: dict[str, list[float]], draws: int = 4000, seed: int = 20261106) -> tuple[float, float]:
    """95% interval of the mean paired difference (B - A). Resampling unit: tasks, with replacement; inside
    each drawn task, that setup's runs, with replacement, separately for each setup. Runs of one setup
    on one task are grouped, so repeats never pass for more tasks."""
    rng = random.Random(seed)
    tasks = sorted(pairs_a)
    means = []
    for _ in range(draws):
        total = 0.0
        for _ in tasks:
            t = rng.choice(tasks)
            a, b = pairs_a[t], pairs_b[t]
            total += sum(rng.choice(b) for _ in b) / len(b) - sum(rng.choice(a) for _ in a) / len(a)
        means.append(total / len(tasks))
    means.sort()
    return means[int(0.025 * draws)], means[int(0.975 * draws)]


PAIRED_METRICS = (("hidden_pass", lambda t: float(t["hidden_pass"]), "hidden tests pass (1/0)"),
                  ("tokens", lambda t: float(t["tokens_total"]), "tokens"),
                  ("cost", lambda t: float(t.get("cost_computed_usd") or t["cost_usd"]), "computed cost, $"),
                  ("rejections", lambda t: float(len(t["rejections"])), "rejections"))


def paired(runs: list[dict]) -> str:
    """Per-task paired differences of each later setup against the first, runs grouped within setup. Tasks an
    instrument failure touched are left out of the pair and named."""
    by_setup: dict[str, list[dict]] = {}
    for r in runs:
        by_setup.setdefault(r["setup"], []).append(r)
    if len(by_setup) < 2:
        return ""
    setups = list(by_setup)
    base = setups[0]
    out = ["", f"Paired per-task differences against {base}, mean over each setup's runs (B - {base}):"]
    for other in setups[1:]:
        a_runs, b_runs = by_setup[base], by_setup[other]
        tasks = sorted(set.intersection(*[{t["id"] for t in r["tasks"]} for r in a_runs + b_runs]))
        excluded = sorted({i for r in a_runs + b_runs for i in (r.get("instrument_failures") or {}).get("tasks", {})} & set(tasks))
        tasks = [t for t in tasks if t not in excluded]
        out.append(f"\n{other} - {base}: {len(a_runs)} vs {len(b_runs)} run(s), {len(tasks)} common task(s)" + (f"; left out for instrument failures: {excluded}" if excluded else ""))
        if not tasks:
            continue
        rows = [["task", *[f"{key} {side}" for key, _, _ in PAIRED_METRICS for side in (base, other, "diff")]]]
        collected: dict[str, tuple[dict, dict]] = {}
        for key, get, _ in PAIRED_METRICS:
            collected[key] = ({t: [get(next(x for x in r["tasks"] if x["id"] == t)) for r in a_runs] for t in tasks},
                              {t: [get(next(x for x in r["tasks"] if x["id"] == t)) for r in b_runs] for t in tasks})
        fmt = lambda key, v: _k(int(v)) if key == "tokens" else f"{v:.2f}"
        for t in tasks:
            row = [t]
            for key, _, _ in PAIRED_METRICS:
                a, b = collected[key][0][t], collected[key][1][t]
                ma, mb = sum(a) / len(a), sum(b) / len(b)
                row += [fmt(key, ma), fmt(key, mb), ("+" if mb >= ma else "-") + fmt(key, abs(mb - ma))]
            rows.append(row)
        widths = [max(len(str(x)) for x in col) for col in zip(*rows)]
        out += ["  ".join(str(x).ljust(w) for x, w in zip(row, widths)) for row in rows]
        for key, _, label in PAIRED_METRICS:
            a, b = collected[key]
            diffs = [sum(b[t]) / len(b[t]) - sum(a[t]) / len(a[t]) for t in tasks]
            mean = sum(diffs) / len(diffs)
            if max(len(a_runs), len(b_runs)) > 1:
                lo, hi = _bootstrap_ci(a, b)
                out.append(f"  {label}: mean paired difference {mean:+.3f}, 95% paired bootstrap [{lo:+.3f}, {hi:+.3f}] (resampling tasks, then runs within each setup)")
            else:
                out.append(f"  {label}: mean paired difference {mean:+.3f}; one run per setup, so no interval")
    instrument = [(Path(r["run_id"]).name, r["instrument_failures"]) for r in runs if (r.get("instrument_failures") or {}).get("tasks") or (r.get("instrument_failures") or {}).get("usage_endpoint_errors")]
    if instrument:
        out += ["", "Instrument failures, not counted as task failures:"] + [f"  {name}: {inst['tasks']} usage endpoint: {inst['usage_endpoint_errors']}" for name, inst in instrument]
    orders = sorted({(r["setup"], (r["config"].get("order") or "fixed")) for r in runs})
    out += ["", f"Task order per setup: {orders}"]
    return "\n".join(out) + "\n"


def _changed_lines(diff: str) -> list[str]:
    """Which file, and what was added and removed. Blob ids, hunk offsets and context lines are left out: they
    change with whatever else landed first, even when two setups made the same change."""
    return [l for l in diff.splitlines() if l.startswith(("diff --git", "+", "-"))]


def diff_similarity(a: str, b: str) -> float:
    """difflib's ratio over changed lines: 1.0 when two landed diffs make the same change."""
    return difflib.SequenceMatcher(None, _changed_lines(a), _changed_lines(b), autojunk=False).ratio()


def landed_similarity(runs: list[tuple[Path, dict]]) -> str:
    """Pairwise similarity of landed diffs across setups, per task, for tasks both runs landed. Runs of the same
    setup are compared as well: that is the floor, what the same setup differs from itself by."""
    pairs: dict[tuple[str, str], dict[str, list[float]]] = {}
    for (da, ra), (db, rb) in itertools.combinations(runs, 2):
        key = tuple(sorted((ra["setup"], rb["setup"])))
        for t in {x["id"] for x in ra["tasks"]} & {x["id"] for x in rb["tasks"]}:
            fa, fb = Path(da) / "landed-diffs" / f"{t}.diff", Path(db) / "landed-diffs" / f"{t}.diff"
            if fa.exists() and fb.exists():
                pairs.setdefault(key, {}).setdefault(t, []).append(diff_similarity(fa.read_text(errors="replace"), fb.read_text(errors="replace")))
    if not pairs:
        return ""
    out = ["", "Similarity of landed diffs (difflib ratio over changed lines), per task, by pair of setups:"]
    for (a, b), per_task in sorted(pairs.items()):
        cells = ", ".join(f"{t} {sum(v) / len(v):.2f}" for t, v in sorted(per_task.items()))
        mean = sum(sum(v) / len(v) for v in per_task.values()) / len(per_task)
        out.append(f"  {a} vs {b}: mean {mean:.2f} over {len(per_task)} tasks: {cells}")
    return "\n".join(out) + "\n"


def comparison_label(name: str, runs: list[dict]) -> str:
    """What every comparison must say about itself: which workload, how many runs, and whether its runs saw the
    same load and the same day. Fake and real runs are flagged too."""
    loads = [r["environment"].get("load_start") for r in runs]
    dates = sorted({str(r["environment"].get("started_at", ""))[:10] for r in runs})
    setups: dict[str, int] = {}
    for r in runs:
        setups[r["setup"]] = setups.get(r["setup"], 0) + 1
    known = [x for x in loads if x is not None]
    load_differs = bool(known) and max(known) - min(known) > 2
    models = sorted({m for r in runs for m in r["models"]})
    fake = sorted({r["fake_agent"] for r in runs})
    return (f"Workload {name}: {len(runs)} run(s), {setups}; load at start {loads}, {'DIFFERS' if load_differs else 'similar'}; "
            f"dates {dates}, {'DIFFER' if len(dates) > 1 else 'same day'}; models {models}"
            f"{'; MIXES FAKE AND REAL RUNS' if len(fake) > 1 else '; fake agent' if fake == [True] else ''}")


def _workload_of(run: dict) -> str:
    return (run.get("workload") or {}).get("name", "tasks")  # runs from before workloads were all on bench/tasks


def compare(run_dirs: list[Path]) -> str:
    runs = [json.loads((Path(d) / "run.json").read_text()) for d in run_dirs]
    unscored = [Path(d).name for d, r in zip(run_dirs, runs) if r.get("scoring_incomplete")]
    if unscored:  # a cut run (protocol A12 item 5) is not compared: its trunk was never scored
        raise SystemExit(f"scoring incomplete, not compared (discard and repeat, protocol A12 item 5): {unscored}")
    cols = ["run", "workload", "setup", "agents", "pass", "land", "wall s", "throttle s", "cpu s", "input", "cache w", "cache r", "output",
            "tok/landed", "wasted", "explore", "cost", "reported", "cw share", "confl", "red", "broken", "flaky", "regr", "blocked", "5h %"]
    rows = []
    for d, r in zip(run_dirs, runs):
        t, c, s = r["tokens"], r["cpu"], r["account"]
        share = r.get("cache_write_share")
        rows.append([
            Path(d).name, _workload_of(r), r["setup"] + ("*" if r["fake_agent"] else ""), r["config"]["agents"],
            f"{r['tasks_hidden_pass']}/{r['tasks_total']}", f"{r['tasks_landed']}/{r['tasks_total']}", r["wall"]["run_s"], r["wall"]["throttle_s"],
            round(c["agent_containers_s"] + c["landing_suites_s"], 1),
            _k(t["input"]), _k(t["cache_write"]), _k(t["cache_read"]), _k(t["output"]),
            _k(r["tokens_per_landed_change"]), _k(r["wasted_tokens_total"]), _k(r.get("exploration_tokens_total")),
            f"${r['cost_computed_usd']:.2f}" if "cost_computed_usd" in r else "-", f"${r['cost_usd']:.2f}", f"{share:.0%}" if share is not None else "-",
            r["merge_conflicts"], r["red_suites"], r["broken_trunk_events"], len(r.get("flaky", [])), r["regressions_count"],
            r["egress"]["blocked_total"], s["five_hour_delta_pct"] if s["five_hour_delta_pct"] is not None else "-",
        ])
    widths = [max(len(str(x)) for x in col) for col in zip(cols, *rows)]
    fmt = lambda row: "  ".join(str(x).ljust(w) for x, w in zip(row, widths))
    out = "\n".join([fmt(cols), fmt(["-" * w for w in widths]), *map(fmt, rows)]) + "\n* = fake agent, synthetic tokens\n"
    by_workload: dict[str, list[tuple[Path, dict]]] = {}
    for d, r in zip(run_dirs, runs):
        by_workload.setdefault(_workload_of(r), []).append((Path(d), r))
    # Tasks only pair within one workload, so no comparison ever crosses two.
    for name, members in by_workload.items():
        group = [r for _, r in members]
        out += "\n" + comparison_label(name, group) + "\n" + paired(group) + landed_similarity(members)
    tools = {f"{_workload_of(r)}/{r['setup']}": r.get("tool_counts") for r in runs}
    # The block as the run recorded it; a run from before the block gets it computed from its directory, and is not rewritten.
    blocks = [(f"{_workload_of(r)}/{Path(d).name}", friendliness.of(r, d)) for d, r in zip(run_dirs, runs)]
    out += ("\nAgent-friendliness per run (0.1.0 gate counts; sources named in bench/harness/friendliness.py; '-' = not recorded):\n"
            + friendliness.table(blocks) + "\n")
    return out + "\nTool calls per run (workload/setup): " + json.dumps(tools) + "\n"
