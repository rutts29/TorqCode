#!/usr/bin/env python3
"""Check a scale run: invariants from the event log and trunk, and the numbers.

Reads the stopped fleetd's events.db (read-only), trunk.git, and the driver's
outputs. Every invariant is an explicit assertion; the script exits 1 if any
fails and prints which. Writes check.json (invariants + metrics) to --out.

    python3 bench/scale/check.py --work .work/scale/<run> --out <dir>
"""

import argparse
import datetime as dt
import json
import sqlite3
import statistics
import subprocess
import sys
from collections import Counter, defaultdict
from pathlib import Path

LANDER_JOB = {"job_checked", "job_rebased", "job_verify_started", "job_verify_result", "job_parked", "job_landing",
              "job_landed", "job_rejected", "job_restarted"}


def ts(s):
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def pct(xs, q):
    if not xs:
        return None
    xs = sorted(xs)
    k = min(len(xs) - 1, max(0, round(q / 100 * (len(xs) - 1))))
    return xs[k]


def git(trunk, *args):
    return subprocess.run(["git", "--git-dir", str(trunk), *args], check=True, capture_output=True, text=True,
                          env={"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null", "PATH": "/usr/bin:/bin"}).stdout


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--safety-only", action="store_true", help="overload stress: only safety invariants must hold (no landings required)")
    a = ap.parse_args()
    work, out = Path(a.work), Path(a.out)
    setup = json.loads((work / "setup.json").read_text())
    fdir = Path(setup["fleet_dir"])
    drv = json.loads((out / "driver.json").read_text())
    faults = json.loads((out / "faults.json").read_text())
    db = sqlite3.connect(f"file:{fdir / 'events.db'}?mode=ro", uri=True)
    rows = db.execute("SELECT id, type, idempotency_key, actor, payload, created_at FROM events ORDER BY id").fetchall()
    evs = [{"id": r[0], "type": r[1], "key": r[2], "actor": r[3], "p": json.loads(r[4]), "t": ts(r[5])} for r in rows]
    res = {}  # invariant -> (ok, detail)

    def inv(name, ok, detail=""):
        res[name] = {"ok": bool(ok), "detail": detail}

    # 1. event ids strictly increasing, no gaps
    ids = [e["id"] for e in evs]
    inv("event_ids_contiguous", ids == list(range(1, len(ids) + 1)), f"{len(ids)} events, max id {ids[-1] if ids else 0}")

    # 2. lane serial: the lander's events for each job form one contiguous block
    seq = [e["p"]["job"] for e in evs if e["type"] in LANDER_JOB]
    done, cur, interleaved = set(), None, []
    for j in seq:
        if j != cur:
            if j in done:
                interleaved.append(j)
            if cur is not None:
                done.add(cur)
            cur = j
    inv("lane_serial", not interleaved, f"{len(set(seq))} jobs worked; interleaved: {interleaved[:5]}")

    # Replay leases and the queue the way fleetd does, at each event's time.
    leases = {}  # id -> dict(agent, paths(set), epoch, expires, status)
    max_epoch, epoch_bad = 0, []
    overlap_bad = []
    jobs = {}  # id -> dict
    trunk = None
    chain_bad = []
    landed_order = []  # (job, new)
    fence_bad = []
    expired, released_by = [], {}
    lane = []  # non-terminal job ids
    batches = Counter(e["key"].rsplit("#", 1)[0] for e in evs)

    def live(l, now):
        return l["status"] == "frozen" or (l["status"] == "active" and l["expires"] > now)

    for e in evs:
        p, t, typ = e["p"], e["t"], e["type"]
        if typ in ("lease_granted", "lease_extended"):
            L = p["lease"]
            if L["epoch"] <= max_epoch:
                epoch_bad.append((e["id"], L["epoch"], max_epoch))
            max_epoch = max(max_epoch, L["epoch"])
            ps = set((L.get("paths") or []) + (L.get("new_paths") or []))
            for oid, o in leases.items():
                if oid != L["id"] and live(o, t) and o["paths"] & ps:
                    overlap_bad.append((e["id"], L["id"], oid, sorted(o["paths"] & ps)[:3]))
            leases[L["id"]] = {"agent": L["agent"], "paths": ps, "epoch": L["epoch"], "expires": ts(L["expires_at"]), "status": "active"}
        elif typ == "lease_renewed":
            for lid in p.get("lease_ids") or []:  # 0.0.2: a renewal may renew only a ticket
                leases[lid]["expires"] = ts(p["expires_at"])
        elif typ == "lease_frozen":
            leases[p["lease_id"]]["status"] = "frozen"
        elif typ == "lease_unfrozen":
            leases[p["lease_id"]].update(status="active", expires=ts(p["expires_at"]))
        elif typ == "lease_released":
            leases[p["lease_id"]]["status"] = "released"
            released_by[p["lease_id"]] = e["actor"]
        elif typ == "lease_expired":
            leases[p["lease_id"]]["status"] = "expired"
            expired.append((p["lease_id"], leases[p["lease_id"]]["expires"], t))
        elif typ == "trunk_initialized":
            trunk = p["tip"]
            init_tip = p["tip"]
        elif typ == "job_submitted":
            l = leases[p["lease_id"]]
            jobs[p["job"]] = {"agent": p["agent"], "lease": p["lease_id"], "epoch": p["epoch"], "cand": p["candidate"],
                              "submitted": ts(p["at"]), "lane_ahead": len(lane), "key": e["key"].rsplit("#", 1)[0], "vstart": [], "vend": []}
            lane.append(p["job"])
            # the fence at submit: frozen in the same batch, by its holder, at its epoch
            same_batch = [x for x in evs[max(0, e["id"] - 4):e["id"] + 3] if x["key"].rsplit("#", 1)[0] == jobs[p["job"]]["key"]]
            if not any(x["type"] == "lease_frozen" and x["p"]["lease_id"] == p["lease_id"] for x in same_batch) \
                    or l["agent"] != p["agent"] or l["epoch"] != p["epoch"]:
                fence_bad.append(("submit", p["job"]))
        elif typ == "job_checked":
            jobs[p["job"]]["checked"] = t
        elif typ == "job_verify_started":
            jobs[p["job"]]["vstart"].append(ts(p["at"]))
        elif typ == "job_verify_result":
            jobs[p["job"]]["vend"].append(ts(p["at"]))
        elif typ == "job_landing":
            if p["old"] != trunk:
                chain_bad.append((p["job"], p["old"], trunk))
            jobs[p["job"]]["new"] = p["new"]
        elif typ == "job_landed":
            j = jobs[p["job"]]
            l = leases[j["lease"]]
            # the fence at landing: the lease is still frozen, its holder's, at the job's epoch
            if l["status"] != "frozen" or l["epoch"] != j["epoch"] or l["agent"] != j["agent"]:
                fence_bad.append(("land", p["job"], l["status"], l["epoch"], j["epoch"]))
            trunk = j["new"]
            landed_order.append((p["job"], j["new"], j["cand"]))
            j.update(state="landed", done=t)
            lane.remove(p["job"])
        elif typ == "job_rejected":
            jobs[p["job"]].update(state="rejected", done=t, reason=p["rejection"]["reason"])
            lane.remove(p["job"])
    inv("epoch_monotone", not epoch_bad, f"max epoch {max_epoch}; bad: {epoch_bad[:3]}")
    inv("grant_paths_disjoint_from_live_leases", not overlap_bad, f"{len(leases)} leases checked; overlaps: {overlap_bad[:3]}")
    inv("landing_lease_live_and_fenced", not fence_bad, f"{len(landed_order)} landings; bad: {fence_bad[:3]}")
    inv("landing_chain_cas", not chain_bad, f"bad: {chain_bad[:3]}")
    cands = [c for _, _, c in landed_order]
    news = [n for _, n, _ in landed_order]
    jl = [j for j, _, _ in landed_order]
    inv("no_two_landings_share_a_candidate", len(set(cands)) == len(cands) and len(set(news)) == len(news) and len(set(jl)) == len(jl),
        f"{len(cands)} landings, {len(set(cands))} distinct candidates, {len(set(news))} distinct commits, {len(set(jl))} distinct jobs")

    # trunk's first-parent history is the ordered landings, each carrying its job
    tip = git(fdir / "trunk.git", "rev-parse", "refs/heads/main").strip()
    hist = git(fdir / "trunk.git", "rev-list", "--first-parent", "--reverse", "refs/heads/main").split()
    trailers = dict(line.split(" ", 1) for line in git(fdir / "trunk.git", "log", "--first-parent", "--format=%H %(trailers:key=Fleet-Job,valueonly,separator=)",
                                                          f"{init_tip}..refs/heads/main").splitlines() if " " in line)
    expect = [init_tip] + news
    i0 = hist.index(init_tip) if init_tip in hist else -1
    trailer_bad = [(j, n) for j, n, _ in landed_order if trailers.get(n, "").strip() != j]
    inv("trunk_first_parent_equals_landed_events", i0 >= 0 and hist[i0:] == expect and tip == trunk and not trailer_bad,
        f"trunk has {len(hist) - i0 - 1 if i0 >= 0 else '?'} commits after init, log has {len(news)} landings; trailer mismatches {trailer_bad[:2]}")
    inv("work_happened", len(news) > 0 and tip != init_tip, f"{len(news)} landings on trunk")

    # faults
    F = faults["faults"]
    kinds = Counter(f["kind"] for f in F)
    dups = [f for f in F if f["kind"] in ("dup_submit", "dup_acquire")]
    inv("duplicate_keys_deduped", all(f["ok"] for f in dups) and len(dups) > 0,
        f"{len(dups)} duplicate requests ({kinds['dup_submit']} concurrent submits, {kinds['dup_acquire']} sequential acquires); bad: {[f for f in dups if not f['ok']][:2]}")
    # every job_submitted batch key is unique to one job (no second job for a replayed key)
    sub_keys = Counter(j["key"] for j in jobs.values())
    inv("one_job_per_submit_key", all(n == 1 for n in sub_keys.values()), f"{len(sub_keys)} submit keys")
    died = {f["lease"]: f for f in F if f["kind"] == "die"}
    zombies = [f for f in F if f["kind"] == "zombie_submit"]
    exp_ids = {x[0] for x in expired}
    stop_wall = drv["wall_stop"]
    down = faults["down"]
    ttl = 1800.0 / setup["compression"]
    restart_windows = [(drv["wall_start"] + k, drv["wall_start"] + b + ttl) for k, b in down]
    in_restart = lambda when: any(lo <= when <= hi for lo, hi in restart_windows)
    # a death is checked if the run lasted past its lease's expiry
    dead_checked = [lid for lid in died if leases[lid]["expires"] < stop_wall]
    inv("dead_holder_lease_expires", all(lid in exp_ids for lid in dead_checked) and len(dead_checked) > 0,
        f"{len(died)} agents died holding a lease; {len(dead_checked)} expired before the run ended; missing: {[l for l in dead_checked if l not in exp_ids][:3]}")
    inv("zombie_submit_refused", all(z["ok"] for z in zombies) and len(zombies) > 0,
        f"{len(zombies)} zombie submits on lapsed leases; refused: {sum(z['ok'] for z in zombies)}; statuses {Counter((z['status'], z['reason']) for z in zombies)}")
    zombie_jobs = [jid for jid, j in jobs.items() if j["lease"] in died]
    inv("no_job_on_a_dead_lease", not zombie_jobs, f"jobs on dead leases: {zombie_jobs[:3]}")
    stray = [(lid, exp_at) for lid, exp_at, _ in expired if lid not in died and exp_at < stop_wall - 0.001 and not in_restart(exp_at)]
    restart_exp = [lid for lid, exp_at, _ in expired if lid not in died and in_restart(exp_at)]
    inv("only_dead_holders_expire", not stray,
        f"{len(expired)} expiries: {len(exp_ids & set(died))} dead holders, {len(restart_exp)} during a fleetd restart window, "
        f"{len(expired) - len(stray) - len(restart_exp) - len(exp_ids & set(died))} after the driver stopped; stray (driver lag): {len(stray)} {stray[:3]}")
    starts = sum(1 for e in evs if e["type"] == "daemon_started")
    inv("restart_replayed", starts == len(down) + 1,
        f"{starts} daemon starts for {len(down)} kill -9s")
    crashed = [f for f in F if f["kind"] == "agent_crashed"]
    lapsed = [f for f in F if f["kind"] in ("submit_refused", "extend_refused") and "not_active" in f.get("body", "")]
    unexpected = [f for f in F if f["kind"] in ("unexpected_rejection", "submit_refused", "extend_refused", "malformed_200") and f not in lapsed]
    inv("no_driver_errors", not crashed and not unexpected, f"agent crashes {len(crashed)}: {crashed[:2]}; unexpected answers {len(unexpected)}: {unexpected[:2]}; "
        f"refused because the agent's own lease had lapsed: {len(lapsed)}")

    # each false out_of_lease at submit: another agent's landing of exactly those paths
    # reached the log just after the refusal (the ref had moved, job_landed not yet appended)
    landed_files = [(e["t"], {fc["path"] for fc in e["p"]["digest"]["files"]}) for e in evs if e["type"] == "job_landed"]
    fol = [f for f in F if f["kind"] == "false_out_of_lease"]
    explained = sum(1 for f in fol if any(set(f["paths"]) <= fs and f["wall"] - 1 <= t <= f["wall"] + 30 for t, fs in landed_files))
    inv("false_out_of_lease_explained_by_landing_window", explained == len(fol), f"{explained}/{len(fol)} matched to a job_landed of those paths within 30 s after the refusal")
    # what the log holds for each blocked acquire cut by the kill -9, by idempotency key
    bykey = defaultdict(list)
    for e in evs:
        bykey[e["key"].rsplit("#", 1)[0]].append(e["type"] + ("(" + e["p"].get("reason", "") + ")" if e["type"] == "wait_ended" else ""))
    cut_events = Counter(" ".join(bykey.get(f.get("key"), [])) for f in F if f["kind"] == "cut_wait_same_key")
    # ---------------------------------------------------------------- metrics
    run_lo, run_hi = drv["wall_start"], drv["wall_stop"]
    dur = run_hi - run_lo
    in_run = [e for e in evs if run_lo <= e["t"] <= run_hi]
    landed_in_run = [j for j in jobs.values() if j.get("state") == "landed" and run_lo <= j["done"] <= run_hi]
    waits = [j["vstart"][0] - j["submitted"] for j in jobs.values() if j["vstart"]]
    verify = [b - a for j in jobs.values() for a, b in zip(j["vstart"], j["vend"])]
    # lane cycle: time between consecutive job completions while the lane had work
    done_t = sorted(j["done"] for j in jobs.values() if "done" in j and run_lo <= j["done"] <= run_hi)
    gaps = [b - a for a, b in zip(done_t, done_t[1:])]
    # lander overhead per job: busy time (checked -> done) minus time inside the verifier
    over = [(j["done"] - j["checked"]) - sum(b - a for a, b in zip(j["vstart"], j["vend"])) for j in jobs.values()
            if "done" in j and "checked" in j and len(j["vstart"]) == len(j["vend"])]
    ahead = [j["lane_ahead"] for j in jobs.values()]
    S = statistics.fmean(gaps) if gaps else None
    stub = json.loads(Path(setup["stub"]).read_text())
    mean_stub = sum(stub["verdict"][k] * (statistics.fmean(stub["samples"][k]) / stub["compression"] if k != "timeout" else stub["timeout_s"])
                    for k in stub["verdict"])
    met = {
        "events_total": len(evs),
        "events_in_run": len(in_run),
        "events_per_s": round(len(in_run) / dur, 1),
        "batches_per_s": round(len({e["key"].rsplit("#", 1)[0] for e in in_run}) / dur, 1),
        "event_types": dict(Counter(e["type"] for e in in_run).most_common()),
        "db_bytes": (fdir / "events.db").stat().st_size,
        "jobs": len(jobs),
        "landed_in_run": len(landed_in_run),
        "landings_per_hour": round(len(landed_in_run) / dur * 3600),
        "landed_hub": sum(1 for j in landed_in_run if any(p.startswith("pkg/hub/") for p in leases[j["lease"]]["paths"])),
        "grants": sum(1 for e in in_run if e["type"] == "lease_granted"),
        "grants_hub": sum(1 for e in in_run if e["type"] == "lease_granted" and any(x.startswith("pkg/hub/") for x in e["p"]["lease"].get("paths") or [])),
        "rejected": dict(Counter(j.get("reason") for j in jobs.values() if j.get("state") == "rejected")),
        "queue_wait_s": {"n": len(waits), "p50": pct(waits, 50), "p99": pct(waits, 99), "max": max(waits) if waits else None},
        "jobs_ahead_at_submit": {"p50": pct(ahead, 50), "p99": pct(ahead, 99), "max": max(ahead) if ahead else None},
        "verify_s": {"n": len(verify), "mean": statistics.fmean(verify) if verify else None, "p50": pct(verify, 50)},
        "stub_mean_s": mean_stub,
        "V_stub_per_hour": round(3600 / mean_stub),
        "lane_cycle_s": S,
        "V_measured_per_hour": round(3600 / S) if S else None,
        "lander_overhead_s": {"n": len(over), "mean": statistics.fmean(over) if over else None, "p50": pct(over, 50), "p99": pct(over, 99)},
        "flaky_reruns": sum(1 for e in in_run if e["type"] == "job_verify_result" and "pass_to_pass_failed" in (e["p"]["verdict"].get("codes") or [])),
        "expired": len(expired),
        "lease_waits": sum(1 for e in in_run if e["type"] == "wait_started"),
        "wait_timeouts": sum(1 for e in in_run if e["type"] == "lease_denied" and e["p"]["denial"]["reason"] == "timeout"),
        "fault_counts": dict(kinds),
        "false_out_of_lease": len(fol),
        "cut_wait_logged_events": dict(cut_events),
        "fleetd_down_s": [round(b - k, 3) for k, b in down],
        "duration_s": dur,
    }
    # Liveness, not safety: a lease that lapsed because its holder's renewals were
    # answered late is the protocol working (the fence then refuses its submit),
    # so these are reported, and do not fail the run.
    liveness = {k: res.pop(k) for k in ("only_dead_holders_expire",) + (("work_happened", "dead_holder_lease_expires", "zombie_submit_refused") if a.safety_only else ())}
    # validity gate (pre-registered): leases that lapsed for a reason other than an
    # injected death are under 1% of grants, else the run's latency rows are flagged
    met["stray_expiries"] = len(stray)
    met["valid"] = len(stray) < 0.01 * max(1, sum(1 for e in evs if e["type"] == "lease_granted"))
    liveness["stray_expiries_under_1pct_of_grants"] = {"ok": met["valid"], "detail": f"{len(stray)} stray expiries"}
    report = {"invariants": res, "liveness": liveness, "metrics": met}
    (out / "check.json").write_text(json.dumps(report, indent=1) + "\n")
    bad = [k for k, v in res.items() if not v["ok"]]
    for k, v in res.items():
        print(f"{'PASS' if v['ok'] else 'FAIL'}  {k}: {v['detail']}")
    for k, v in liveness.items():
        print(f"{'ok  ' if v['ok'] else 'note'}  (liveness) {k}: {v['detail']}")
    if bad:
        print("INVARIANTS FAILED:", ", ".join(bad))
        sys.exit(1)


if __name__ == "__main__":
    main()
