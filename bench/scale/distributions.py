#!/usr/bin/env python3
"""Derive the synthetic agent's distributions from the pilot's S3 event logs.

Reads docs/proof/pilot/<repo>/<S3 dir>/fleet-events.json (the event log as fleetd
wrote it) and fleetd.log (one line per API request), and writes
bench/scale/distributions.json: empirical samples in real seconds, plus the
rates they imply. The driver resamples these (bootstrap) and divides every time
by the compression factor. Stdlib only.

    python3 bench/scale/distributions.py [--out bench/scale/distributions.json]
"""

import argparse
import datetime as dt
import json
import re
import statistics
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RUNS = ["langchain_v1/S3", "dspy/S3-rerun", "fastmcp-v2/S3"]


def ts(s):
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))


def one_run(name):
    d = ROOT / "docs/proof/pilot" / name
    events = json.loads((d / "fleet-events.json").read_text())
    out = defaultdict(list)
    cnt = Counter()
    grant_at, lease_paths, lease_agent = {}, {}, {}
    last_settle = {}  # agent -> time its last lease ended (landed/released)
    started = None
    wait_start = {}
    requests = []  # (agent, set of paths) for every lease request: grants and waits
    rejected_at = {}  # lease -> time of its last rejection
    submits_per_lease = Counter()
    for e in events:
        p, t, typ = e["payload"], ts(e["created_at"]), e["type"]
        cnt[typ] += 1
        if typ == "daemon_started" and started is None:
            started = t
        if typ == "lease_granted":
            L = p["lease"]
            grant_at[L["id"]] = t
            lease_agent[L["id"]] = L["agent"]
            lease_paths[L["id"]] = (len(L.get("paths") or []), len(L.get("new_paths") or []))
            out["paths_per_lease"].append(len(L.get("paths") or []))
            out["new_paths_per_lease"].append(len(L.get("new_paths") or []))
            requests.append((L["agent"], set((L.get("paths") or []) + (L.get("new_paths") or []))))
            a = L["agent"]
            if a not in wait_start:  # a granted wait is measured below, from its start
                out["gap_before_request_s"].append((t - last_settle.get(a, started)).total_seconds())
        elif typ == "wait_started":
            a = p["agent"]
            # the first try of a request: a re-wait after a timeout is counted as retry
            if a not in wait_start:
                out["gap_before_request_s"].append((t - last_settle.get(a, started)).total_seconds())
            wait_start[a] = t
            requests.append((a, set(p.get("patterns") or [])))
        elif typ == "wait_ended":
            a = p["agent"]
            dur = (t - wait_start[a]).total_seconds()
            out["wait_" + p["reason"] + "_s"].append(dur)
            if p["reason"] == "granted":
                del wait_start[a]
        elif typ == "lease_denied" and (p.get("denial") or {}).get("reason") == "timeout":
            out["_timeout_denials"].append(p["agent"])
        elif typ == "job_submitted":
            lid = p["lease_id"]
            submits_per_lease[lid] += 1
            if lid in rejected_at:
                out["fix_after_reject_s"].append((t - rejected_at.pop(lid)).total_seconds())
            else:
                out["lease_to_submit_s"].append((t - grant_at[lid]).total_seconds())
        elif typ == "job_verify_started":
            out["_vstart"].append((p["job"], p["attempt"], t))
        elif typ == "job_verify_result":
            st = [x for x in out["_vstart"] if x[0] == p["job"] and x[1] == p["attempt"]][-1][2]
            v = p["verdict"]
            dur = (t - st).total_seconds()
            codes = v.get("codes") or []
            if v["verdict"] == "pass":
                kind = "pass"
            elif v["verdict"] == "error" and "timeout" in codes:
                kind = "timeout"
            elif v["verdict"] == "fail" and p.get("attempt", 1) == 1 and any(c in ("pass_to_pass_failed", "new_test_fails_on_candidate", "candidate_run_crashed") for c in codes):
                kind = "fail_retryable"
            elif v["verdict"] == "fail":
                kind = "fail_static"
            else:
                kind = "error"
            out["verify_s_" + kind].append(dur)
            out["verdicts"].append(kind)
        elif typ == "job_rejected":
            rejected_at[p["lease_id"]] = t
        elif typ in ("job_landed",):
            last_settle[p["agent"]] = t
        elif typ == "lease_released":
            lid = p["lease_id"]
            if e["actor"] != "fleetd":  # released by the agent after giving up
                out["_released_after_reject"].append(lid)
                last_settle[lease_agent.get(lid, p.get("agent"))] = t
    # rejections followed by no resubmit: the agent released (or the run ended)
    out["_rejections"] = cnt["job_rejected"]
    out["_resubmits"] = sum(n - 1 for n in submits_per_lease.values())
    # Hub files: paths that two or more different agents asked for (granted or
    # waited on). A task is a hub task if its granted lease names one of them.
    askers = defaultdict(set)
    for a, ps in requests:
        for x in ps:
            askers[x].add(a)
    hubs = {x for x, who in askers.items() if len(who) > 1}
    hub_tasks = 0
    for e in events:
        if e["type"] == "lease_granted":
            L = e["payload"]["lease"]
            k = len(hubs & set((L.get("paths") or []) + (L.get("new_paths") or [])))
            if k:
                hub_tasks += 1
                out["hub_paths_per_hub_task"].append(k)
    # popularity: how many requests named each hub path, most asked first
    pop = Counter()
    for a, ps in requests:
        for x in ps & hubs:
            pop[x] += 1
    out["_hub_popularity"] = sorted(pop.values(), reverse=True)
    out["_hub_paths"] = len(hubs)
    out["_hub_tasks"] = hub_tasks
    out["_requests"] = len(requests)
    out["_grants"] = cnt["lease_granted"]
    out["_extends"] = cnt["lease_extended"]
    out["_wait_episodes"] = len(out["wait_granted_s"]) + len(wait_start)  # granted + never granted
    out["_counts"] = dict(cnt)
    # calls per task from the request log (agent calls only; GET /v1/land is the harness polling)
    calls = Counter()
    for line in (d / "fleetd.log").read_text().splitlines():
        m = re.search(r"msg=request method=(\w+) path=(\S+) status=(\d+)", line)
        if not m:
            continue
        meth, path = m.group(1), re.sub(r"/(J|L)\d+", r"/\1", m.group(2))
        calls[f"{meth} {path}"] += 1
    out["_calls"] = dict(calls)
    return out


def summary(xs):
    if not xs:
        return None
    xs = sorted(xs)
    return {"n": len(xs), "min": xs[0], "p50": statistics.median(xs), "mean": round(statistics.fmean(xs), 1), "max": xs[-1]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "bench/scale/distributions.json"))
    args = ap.parse_args()
    pooled = defaultdict(list)
    per_run = {}
    for r in RUNS:
        o = one_run(r)
        per_run[r] = {k: v for k, v in o.items() if k.startswith("_") and not k.startswith("_v")}
        for k, v in o.items():
            if isinstance(v, list) and not k.startswith("_"):
                pooled[k].extend(v)
    tasks = sum(per_run[r]["_grants"] for r in RUNS)
    calls = Counter()
    for r in RUNS:
        calls.update(per_run[r]["_calls"])
    verdicts = Counter(pooled["verdicts"])
    nv = sum(verdicts.values())
    rejections = sum(per_run[r]["_rejections"] for r in RUNS)
    resubmits = sum(per_run[r]["_resubmits"] for r in RUNS)
    requests = sum(per_run[r]["_requests"] for r in RUNS)
    hub = sum(per_run[r]["_hub_tasks"] for r in RUNS)
    nhub = round(statistics.fmean(per_run[r]["_hub_paths"] for r in RUNS))
    # weight of the i-th most asked hub path, averaged over the runs that have one
    pops = [per_run[r]["_hub_popularity"] for r in RUNS]
    weights = [round(statistics.fmean(p[i] for p in pops if len(p) > i), 3) for i in range(nhub)]
    waits = sum(per_run[r]["_wait_episodes"] for r in RUNS)
    first_requests = len(pooled["gap_before_request_s"])
    dist = {
        "source": RUNS,
        "note": "times in real seconds from the pilot; the driver divides them by the compression factor",
        "samples": {k: [round(x, 3) for x in pooled[k]] for k in (
            "gap_before_request_s", "lease_to_submit_s", "fix_after_reject_s", "paths_per_lease", "new_paths_per_lease",
            "verify_s_pass", "verify_s_fail_static", "verify_s_timeout", "wait_granted_s", "wait_timeout_s",
            "hub_paths_per_hub_task")},
        "rates": {
            "verdict": {k: round(v / nv, 4) for k, v in sorted(verdicts.items())},
            "verdict_counts": dict(verdicts),
            "resubmit_after_reject": round(resubmits / rejections, 4) if rejections else 0.0,
            "rejections": rejections,
            "resubmits": resubmits,
            "hub_share": round(hub / tasks, 4),
            "hub_tasks": hub,
            "hub_paths": nhub,
            "hub_weights": weights,
            "lease_requests": requests,
            "wait_share": round(waits / first_requests, 4),
            "wait_episodes": waits,
            "first_requests": first_requests,
            "extend_per_task": round(sum(per_run[r]["_extends"] for r in RUNS) / tasks, 4),
            "tasks": tasks,
            # agent calls per task from fleetd.log (the edit hook was off in the pilot's S3 except two calls)
            "board_per_task": round(calls["GET /v1/board"] / tasks, 3),
            "digest_per_task": round(calls["GET /v1/digest"] / tasks, 3),
            "activity_per_task": round(calls["POST /v1/activity"] / tasks, 3),
            "land_wait_per_submit": round(calls["GET /v1/land/J/wait"] / max(1, calls["POST /v1/land"]), 3),
        },
        "summaries": {k: summary(v) for k, v in pooled.items() if k != "verdicts"},
        "per_run": {r: {k: v for k, v in per_run[r].items() if k != "_calls"} | {"calls": per_run[r]["_calls"]} for r in RUNS},
    }
    Path(args.out).write_text(json.dumps(dist, indent=1) + "\n")
    json.dump({"rates": dist["rates"], "summaries": dist["summaries"]}, sys.stdout, indent=1)
    print()


if __name__ == "__main__":
    main()
