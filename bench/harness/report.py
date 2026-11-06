"""run.json (stable schema, documented in bench/README.md), the per-run summary, the comparison table."""
from __future__ import annotations

import json
import os
import random
import re
import time
from pathlib import Path

from common import SCHEMA_VERSION, Config
from stream import TOKEN_CLASSES, add_tokens, sub_tokens, tokens_total, zero_tokens

SECRET = re.compile(rb"sk-ant-[A-Za-z0-9_\-]+")


def _task_row(rec: dict, score: dict) -> dict:
    invs = rec["invocations"]
    tokens, rework, cost = zero_tokens(), zero_tokens(), 0.0
    for i, inv in enumerate(invs):
        tokens = add_tokens(tokens, inv["tokens"])
        if i > 0:
            rework = add_tokens(rework, inv["tokens"])
        cost += inv["cost_usd"]
    tools: dict[str, int] = {}
    for inv in invs:
        for k, v in inv["tool_counts"].items():
            tools[k] = tools.get(k, 0) + v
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
        "permission_denials": sum(i["permission_denials"] for i in invs),
        "cpu_s": round(sum(i["cpu_s"] for i in invs), 2),
        "phases": rec["phases"],
        "assigned_s": rec.get("assigned_s"),
        "ended_s": rec.get("ended_s"),
        "invocations": [
            {k: i.get(k) for k in ("attempt", "resume", "exit", "failed", "subtype", "terminal_reason", "stop_reason",
                                   "api_error_status", "num_turns", "wall_s", "cpu_s", "started_s", "duration_ms",
                                   "duration_api_ms", "throttle_ms", "cost_usd", "tokens", "cumulative_tokens", "cumulative_cost_usd", "usage_source", "message_tokens",
                                   "models", "malformed_lines", "lines", "log")}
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


def slot_audit(sandbox, agent_tests: dict) -> dict:
    """Prove the fixed test slot held: no two full-suite runs overlapped in time."""
    intervals = [(s.started_at, s.ended_at, s.label) for s in sandbox.suites]
    for agent, runs in agent_tests.items():
        intervals += [(r["slot_start"], r["ended_at"], f"{agent}:pytest") for r in runs if r.get("full_suite")]
    intervals.sort()
    overlaps = [(a[2], b[2]) for a, b in zip(intervals, intervals[1:]) if b[0] < a[1]]
    return {"full_suite_runs": len(intervals), "overlaps": len(overlaps), "overlap_pairs": overlaps[:10]}


# A task with one of these says nothing about the agent or the setup: the harness, the login or the run failed.
INSTRUMENT_STATUSES = ("harness_error", "token_refused", "rate_limited", "not_started")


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
              scoring_s, started_at, load_start, usage_before, usage_after, errors, aborted, env) -> dict:
    rows = [_task_row(records[t["id"]], scored["per_task"][t["id"]]) for t in tasks]
    tokens, cost, wasted = zero_tokens(), 0.0, zero_tokens()
    wasted_cost, rework = 0.0, zero_tokens()
    for r in rows:
        tokens = add_tokens(tokens, r["tokens"])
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
    return {
        "schema_version": SCHEMA_VERSION,
        "run_id": run_id,
        "setup": cfg.setup,
        "fake_agent": cfg.fake,
        "complete": not (errors or aborted),
        "aborted": aborted,
        "errors": errors,
        "config": {
            "model_requested": cfg.model, "effort": cfg.effort, "max_turns": cfg.max_turns, "agents": len(agents),
            "task_timeout_s": cfg.task_timeout_s, "suite_timeout_s": cfg.suite_timeout_s,
            "max_fix_rounds": cfg.max_fix_rounds, "union_changelog": cfg.union_changelog, "seed": cfg.seed,
            "tasks": [t["id"] for t in tasks], "order": cfg.order, "order_resolved": cfg.order_resolved,
            "setup_position": cfg.setup_position, "invocation_timeout_s": setup.invocation_timeout(),
        },
        "environment": {**env, "load_start": round(load_start[0], 2), "load_end": round(os.getloadavg()[0], 2),
                        "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(started_at))},
        "models": models,
        "tools_offered": next((i["init"].get("tools") for rec in records.values() for i in rec["invocations"] if i.get("init")), None),
        "accounting_mismatches": [r["id"] for r in rows if not r["accounting_ok"]],
        "pass_rate": round(n_pass / n, 4) if n else 0,
        "tasks_total": len(rows),
        "tasks_scored": n,
        "instrument_failures": instrument,
        "tasks_landed": sum(r["landed"] for r in rows),
        "tasks_hidden_pass": n_pass,
        "wall": {"run_s": round(run_s, 1), "throttle_s": round(throttle_ms / 1000, 1), "scoring_s": round(scoring_s, 1)},
        "cpu": {
            "agent_containers_s": round(sum(per_agent_cpu.values()), 1), "per_agent_s": per_agent_cpu,
            "landing_suites_s": round(sum(s.cpu_s for s in lane_suites), 1), "landing_suite_runs": len(lane_suites),
            "scoring_suites_s": round(sum(s.cpu_s for s in score_suites), 1),
            "agent_pytest_runs": len(own_runs), "agent_full_suite_runs": sum(bool(r.get("full_suite")) for r in own_runs),
            "agent_pytest_cpu_s": round(sum(r["cpu_s"] for r in own_runs), 1),
            "agent_slot_wait_s": round(sum(r["slot_wait_s"] for r in own_runs), 1),
        },
        "tokens": tokens,
        "tokens_total": tokens_total(tokens),
        "cost_usd": round(cost, 4),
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


def secret_scan(run_dir: Path, setup) -> dict:
    """Search everything the run wrote for a Claude token, redact any hit, report only where. Worktrees and
    git stores are skipped, except that the final trunk tree is grepped."""
    files, hits = [], 0
    secrets = setup.secrets()
    # cache and tmp hold fleet's dependency tree and verifier scratch: third-party code and trunk exports.
    skip = {"trunk.git", "ws", "landing", "score", "cache", "tmp", "scratch"}
    for d, dirs, names in os.walk(run_dir):
        dirs[:] = [x for x in dirs if x not in skip and x != ".git"]
        for name in names:
            path = Path(d) / name
            data = path.read_bytes()
            found = len(SECRET.findall(data)) + sum(data.count(s) for s in secrets)
            if found:
                hits += found
                files.append(str(path.relative_to(run_dir)))
                data = SECRET.sub(b"<REDACTED>", data)
                for s in secrets:
                    data = data.replace(s, b"<REDACTED>")
                path.write_bytes(data)
    from common import git
    in_trunk: list[str] = []
    for needle in ["sk-ant-", *(s.decode() for s in secrets)]:
        in_trunk += git(setup.trunk, "grep", "-c", needle, "main", check=False).stdout.strip().splitlines()
    return {"hits": hits + len(in_trunk), "files": files + in_trunk}


def _k(n: int | None) -> str:
    if n is None:
        return "-"
    return f"{n / 1e6:.2f}M" if n >= 1_000_000 else f"{n / 1e3:.1f}k" if n >= 1000 else str(n)


def summary(run: dict) -> str:
    t = run["tokens"]
    lines = [
        f"# {run['setup']} run {run['run_id']}{' (FAKE AGENT, synthetic tokens)' if run['fake_agent'] else ''}",
        "",
        f"- Models: {', '.join(run['models']) or '-'} (requested {run['config']['model_requested']}, effort {run['config']['effort']}); agents: {run['config']['agents']}",
        f"- Hidden tests: {run['tasks_hidden_pass']}/{run['tasks_total']} tasks pass ({run['pass_rate']:.0%}); landed: {run['tasks_landed']}/{run['tasks_total']}",
        f"- Wall-clock: {run['wall']['run_s']} s to last landing; reported throttle waits {run['wall']['throttle_s']} s; load {run['environment']['load_start']} at start, {run['environment']['load_end']} at end",
        f"- CPU-seconds: agents {run['cpu']['agent_containers_s']}, landing suites {run['cpu']['landing_suites_s']} ({run['cpu']['landing_suite_runs']} runs), agents' own pytest {run['cpu']['agent_pytest_cpu_s']} ({run['cpu']['agent_pytest_runs']} runs, {run['cpu']['agent_full_suite_runs']} full)",
        f"- Tokens: input {_k(t['input'])}, cache write {_k(t['cache_write'])}, cache read {_k(t['cache_read'])}, output {_k(t['output'])}, total {_k(run['tokens_total'])}; list-price cost ${run['cost_usd']:.2f}",
        f"- Tokens per hidden-test-passing task: {_k(run['tokens_per_landed_change'])}; wasted (never landed): {_k(run['wasted_tokens_total'])}; rework (fix rounds): {_k(run['rework_tokens_total'])} over {run['rework_rounds']} rounds",
        f"- Conflicts: {run['merge_conflicts']}; red suites at landing: {run['red_suites']}; rejections: {run['rejections_by_reason'] or 'none'}",
        f"- Broken-trunk events: {run['broken_trunk_events']}; regressions on final trunk: {run['regressions_count']}; agent-written tests: {run['scoring']['agent_written_tests']}",
        f"- Test slot: {run['slot']['full_suite_runs']} full-suite runs, {run['slot']['overlaps']} overlaps; files seen by more than one task: {run['duplicated_reads']['read_tool']['files_seen_by_more_than_one_task']} via Read, about {run['duplicated_reads']['bash_paths_approx']['files_seen_by_more_than_one_task']} via Bash",
        f"- Egress: allowed {run['egress']['allowed_tunnels_by_host']}, blocked {run['egress']['blocked_total']} {sorted({b['host'] for b in run['egress']['blocked']}) or ''}",
        f"- Account: 5-hour {run['account']['before'].get('five_hour_pct', '-')}% -> {run['account']['after'].get('five_hour_pct', '-')}%, weekly {run['account']['before'].get('seven_day_pct', '-')}% -> {run['account']['after'].get('seven_day_pct', '-')}%",
    ]
    if run["lease_compliance"]:
        lines.append(f"- Lease compliance: {run['lease_compliance']}")
    if run["errors"] or run["aborted"]:
        lines.append(f"- INCOMPLETE: aborted={run['aborted']} errors={run['errors']}")
    instrument = run.get("instrument_failures") or {}
    if instrument.get("tasks") or instrument.get("usage_endpoint_errors"):
        lines.append(f"- Instrument failures (not task failures, not in the pass-rate denominator): {instrument['tasks']}; usage endpoint: {instrument['usage_endpoint_errors']}")
    fleet = run.get("extras", {}).get("fleet")
    if fleet:
        lines += _fleet_summary(fleet)
    lines += ["", "| task | agent | status | hidden | fix rounds | rejections | tokens | cost | turns | agent s | cpu s |",
              "|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in run["tasks"]:
        rej = ",".join(x["reason"] for x in r["rejections"]) or "-"
        lines.append(f"| {r['id']} | {r['agent']} | {r['status']} | {'pass' if r['hidden_pass'] else 'FAIL'} | {r['fix_rounds']} | {rej} | "
                     f"{_k(r['tokens_total'])} | ${r['cost_usd']:.2f} | {r['turns']} | {r['phases'].get('agent_s', 0)} | {r['cpu_s']} |")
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
        f"- Fleet hook: {f['hook_calls']} calls, {f['edit_checks']} edit checks, {f['edit_denials']} denied; needs-human: {f['human_interventions']} (each one a human intervention, rejected automatically)",
        f"- Fleet tools: {tools or 'none'}; board and digest returned {board_bytes} bytes in all",
    ]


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
                  ("cost", lambda t: float(t["cost_usd"]), "list-price cost, $"),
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


def compare(run_dirs: list[Path]) -> str:
    runs = [json.loads((Path(d) / "run.json").read_text()) for d in run_dirs]
    cols = ["run", "setup", "agents", "pass", "land", "wall s", "throttle s", "cpu s", "input", "cache w", "cache r", "output",
            "tok/landed", "wasted", "cost", "confl", "red", "broken", "regr", "blocked", "5h %"]
    rows = []
    for d, r in zip(run_dirs, runs):
        t, c, s = r["tokens"], r["cpu"], r["account"]
        rows.append([
            Path(d).name, r["setup"] + ("*" if r["fake_agent"] else ""), r["config"]["agents"],
            f"{r['tasks_hidden_pass']}/{r['tasks_total']}", f"{r['tasks_landed']}/{r['tasks_total']}", r["wall"]["run_s"], r["wall"]["throttle_s"],
            round(c["agent_containers_s"] + c["landing_suites_s"], 1),
            _k(t["input"]), _k(t["cache_write"]), _k(t["cache_read"]), _k(t["output"]),
            _k(r["tokens_per_landed_change"]), _k(r["wasted_tokens_total"]), f"${r['cost_usd']:.2f}",
            r["merge_conflicts"], r["red_suites"], r["broken_trunk_events"], r["regressions_count"],
            r["egress"]["blocked_total"], s["five_hour_delta_pct"] if s["five_hour_delta_pct"] is not None else "-",
        ])
    widths = [max(len(str(x)) for x in col) for col in zip(cols, *rows)]
    fmt = lambda row: "  ".join(str(x).ljust(w) for x, w in zip(row, widths))
    return "\n".join([fmt(cols), fmt(["-" * w for w in widths]), *map(fmt, rows)]) + "\n* = fake agent, synthetic tokens\n" + paired(runs)
