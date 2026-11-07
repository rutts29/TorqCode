#!/usr/bin/env python3
"""Assertions over a run.json, for scripts/proof/m5-baselines.sh. Exits 1 on any mismatch.

usage: proof_assert.py <expectation> <run-dir>
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

fails = 0
ROOT = Path(__file__).resolve().parents[2]


def check(desc: str, ok: bool, detail: object = "") -> None:
    global fails
    print(f"{'PASS' if ok else 'FAIL'}  {desc}{f': {detail}' if detail != '' else ''}")
    fails += not ok


def task(run: dict, tid: str) -> dict:
    return next(t for t in run["tasks"] if t["id"] == tid)


def invocations(run: dict) -> int:
    return sum(len(t["invocations"]) for t in run["tasks"])


def common(run: dict, n: int, may_block: set[str] = frozenset()) -> None:
    check("run completed with no harness errors", run["complete"] and not run["errors"], run["errors"])
    check(f"{n} tasks recorded", run["tasks_total"] == n)
    check("no secret in any output", run["secret_scan"]["hits"] == 0 and run["secret_scan"].get("docker_inspect_hits") == 0, run["secret_scan"])
    check("test slot held: no two full-suite runs overlapped", run["slot"]["overlaps"] == 0 and run["slot"]["full_suite_runs"] > 0, run["slot"]["full_suite_runs"])
    check("per-invocation tokens add up to the CLI's session totals", run["accounting_mismatches"] == [], run["accounting_mismatches"])
    check("CPU-seconds recorded for agents and scoring", run["cpu"]["agent_containers_s"] > 0 and run["cpu"]["scoring_suites_s"] > 0)
    check("no egress blocked", not [e for e in run["egress"]["blocked"] if e["host"] not in may_block], run["egress"]["blocked"][:5])


def fake_tokens(run: dict) -> None:
    n = invocations(run)
    expect = {"input": 100 * n, "output": 50 * n, "cache_read": 1000 * n, "cache_write": 200 * n}
    check(f"fake tokens equal {n} invocations of the known usage", run["tokens"] == expect, run["tokens"])
    check("cost equals invocations x $0.01", abs(run["cost_usd"] - 0.01 * n) < 1e-6, run["cost_usd"])
    check("model string comes from the result", run["models"] == ["claude-fake"], run["models"])
    if run["tasks_hidden_pass"]:
        total = sum(expect.values())
        check("tokens per landed = all tokens / hidden-passing tasks", run["tokens_per_landed_change"] == round(total / run["tasks_hidden_pass"]))


def gate_catches_everything(run: dict) -> None:
    check("all 8 tasks landed", run["tasks_landed"] == 8)
    check("all 8 tasks pass their hidden tests", run["tasks_hidden_pass"] == 8, [t["id"] for t in run["tasks"] if not t["hidden_pass"]])
    check("trunk has one commit per task", len(run["scoring"]["trunk_commits"]) == 8)
    check("no broken-trunk events", run["broken_trunk_events"] == 0)
    check("no regressions on the final trunk", run["regressions_count"] == 0, run["scoring"]["regressions"][:5])
    panel = task(run, "panel-title-bg")
    reasons = [r["reason"] for r in panel["rejections"]]
    check("the deliberately broken task was caught by the suite and sent back", "red_suite" in reasons and panel["fix_rounds"] >= 1, reasons)
    failed = next(r for r in panel["rejections"] if r["reason"] == "red_suite")["failed"]
    check("the failure named the broken test", any("test_markup" in n for n in failed), failed[:3])
    reruns = [r for r in run["landing_reruns"] if r["task"] == "panel-title-bg"]
    check("the rejection counted only after the lane's full-suite rerun also failed", reruns and all(not r["rerun_passed"] for r in reruns) and sum(x == "red_suite" for x in reasons) == len(reruns), reruns[:1])


def expect_S0(run: dict) -> None:
    common(run, 8)
    fake_tokens(run)
    gate_catches_everything(run)
    check("one agent", run["config"]["agents"] == 1)
    check("no conflicts in a serial run", run["merge_conflicts"] == 0)


def expect_parallel(run: dict) -> None:
    common(run, 8)
    fake_tokens(run)
    gate_catches_everything(run)
    check("four agents", run["config"]["agents"] == 4)
    check("rebase conflicts happened and were resolved", run["merge_conflicts"] >= 1, run["merge_conflicts"])
    files = {f for t in run["tasks"] for r in t["rejections"] if r["reason"] == "conflict" for f in r["files"]}
    check("the two console.py conflict tasks did conflict in rich/console.py", "rich/console.py" in files, sorted(files))
    check("rework tokens are reported", run["rework_tokens_total"] > 0)
    check("wasted tokens are zero when everything lands", run["wasted_tokens_total"] == 0)


def expect_S4(run: dict) -> None:
    expect_parallel(run)
    check("the advisory lease log was written", run["extras"]["lease_log_lines"] >= 8, run["extras"]["lease_log_lines"])
    check("lease compliance is reported", (run["lease_compliance"] or {}).get("changed_files", 0) > 0, run["lease_compliance"])


def expect_S1(run: dict) -> None:
    common(run, 8)
    check("no conflict is ever reported: nothing checks", run["merge_conflicts"] == 0 and run["red_suites"] == 0)
    check("agents overwrote each other: some hidden tests fail", run["tasks_hidden_pass"] < 8, [t["id"] for t in run["tasks"] if not t["hidden_pass"]])
    check("broken commits reached the branch", run["broken_trunk_events"] >= 1, run["broken_trunk_events"])
    check("regressions remain on the final trunk", run["regressions_count"] >= 1, run["regressions_count"])


def expect_hopeless(run: dict) -> None:
    common(run, 2)
    fake_tokens(run)
    bad, good = task(run, "panel-title-bg"), task(run, "proxy-isatty")
    check("the hopeless task used exactly its retry budget", bad["status"] == "rejected_budget" and bad["fix_rounds"] == 2, (bad["status"], bad["fix_rounds"]))
    check("it never landed and its hidden test fails", not bad["landed"] and not bad["hidden_pass"])
    check("trunk stayed green", run["broken_trunk_events"] == 0 and run["regressions_count"] == 0)
    check("the good task still landed and passes", good["landed"] and good["hidden_pass"])
    check("its tokens count as wasted", run["wasted_tokens_total"] == bad["tokens_total"] > 0, run["wasted_tokens_total"])
    check("the wasted tokens stay in the numerator of tokens per landed change (F7)", run["tokens_per_landed_change"] == run["tokens_total"])


def expect_hang(run: dict) -> None:
    common(run, 2)
    bad, good = task(run, "progress-disabled"), task(run, "proxy-isatty")
    check("the timed-out agent is recorded as failed, with timeout's exit code", bad["status"] == "agent_failed" and bad["invocations"][0]["exit"] == 124, bad["invocations"][0]["exit"])
    check("its partial usage is marked as a lower bound", bad["invocations"][0]["usage_source"] == "messages_lower_bound")
    check("the run carried on", good["landed"] and good["hidden_pass"])


def expect_union(run: dict) -> None:
    common(run, 4)
    fake_tokens(run)
    check("union merge is on", run["config"]["union_changelog"] is True)
    check("no CHANGELOG conflict on four independent tasks", run["merge_conflicts"] == 0, run["rejections_by_reason"])
    check("all landed and pass", run["tasks_landed"] == 4 and run["tasks_hidden_pass"] == 4)


def real_common(run: dict, n: int) -> None:
    check("not the fake agent", run["fake_agent"] is False)
    check("run completed with no harness errors", run["complete"] and not run["errors"], run["errors"])
    check(f"{n} tasks recorded", run["tasks_total"] == n)
    for c in ("input", "cache_write", "cache_read", "output"):
        check(f"tokens[{c}] is non-zero", run["tokens"][c] > 0, run["tokens"][c])
    check("cost is non-zero", run["cost_usd"] > 0, run["cost_usd"])
    check("model string reported by the result", run["models"] and all(m.startswith("claude-") for m in run["models"]), run["models"])
    check("per-task scores present", all(t["hidden"] for t in run["tasks"]), {t["id"]: t["hidden"] for t in run["tasks"]})
    check("CPU-seconds recorded", run["cpu"]["agent_containers_s"] > 0, run["cpu"]["agent_containers_s"])
    check("per-invocation usage came from the CLI's own delta", all(i["usage_source"] == "since_last_result" for t in run["tasks"] for i in t["invocations"]))
    check("per-invocation tokens add up to the CLI's session totals", run["accounting_mismatches"] == [], run["accounting_mismatches"])
    check("no blocked-egress surprises", run["egress"]["blocked_total"] == 0, run["egress"]["blocked"][:10])
    check("all model traffic went to the allowed host", set(run["egress"]["allowed_tunnels_by_host"]) == {"api.anthropic.com"}, run["egress"]["allowed_tunnels_by_host"])
    check("no secret in any output or in docker inspect", run["secret_scan"]["hits"] == 0 and run["secret_scan"]["docker_inspect_hits"] == 0, run["secret_scan"])
    check("no shut-out tools were offered", not set(run["tools_offered"]) & {"WebFetch", "WebSearch", "RemoteTrigger", "Workflow", "Agent"}, run["tools_offered"])
    check("usage snapshots were taken", "five_hour_pct" in run["account"]["before"] and "five_hour_pct" in run["account"]["after"], run["account"]["five_hour_delta_pct"])
    check("test slot held", run["slot"]["overlaps"] == 0)


def expect_real_smoke(run: dict) -> None:
    real_common(run, 1)
    t = run["tasks"][0]
    check("the small task landed and passes its hidden test", t["landed"] and t["hidden_pass"], t["status"])
    p = t["probe"]
    check("resume works across docker execs: the probe ran in the same session", not p["failed"])
    check("the token is not in the Bash tool's environment (agent reported 0 matches)", p["result_text"].strip() == "0", p["result_text"])
    inv = t["invocations"][0]["tokens"]
    summed = {c: inv[c] + p["tokens"][c] for c in inv}
    check("on resume modelUsage is cumulative, and the since-last-result figure is the delta", summed == p["cumulative_tokens"], (inv, p["tokens"], p["cumulative_tokens"]))


def expect_real_S0(run: dict) -> None:
    real_common(run, 2)
    check("one agent ran the tasks in turn", run["config"]["agents"] == 1)


def expect_real_S2(run: dict) -> None:
    real_common(run, 2)
    check("two agents ran at once", run["config"]["agents"] == 2 and len({t["agent"] for t in run["tasks"]}) == 2)
    check("trunk stayed green", run["broken_trunk_events"] == 0)


# ---- S3 ------------------------------------------------------------------------------------------------

RUN_DIR = Path(".")


def fleet(run: dict) -> dict:
    return run["extras"]["fleet"]


def events() -> list[dict]:
    return json.loads((RUN_DIR / "fleet-events.json").read_text())


def jobs() -> list[dict]:
    return json.loads((RUN_DIR / "fleet-jobs.json").read_text())


def trunk_show(rev: str) -> str:
    return subprocess.run(["git", "--git-dir", str(RUN_DIR / "fleet-repo" / ".fleet" / "trunk.git"), "show", rev], capture_output=True, text=True, check=True).stdout


def trunk_count(rng: str) -> int:
    out = subprocess.run(["git", "--git-dir", str(RUN_DIR / "fleet-repo" / ".fleet" / "trunk.git"), "rev-list", "--count", rng], capture_output=True, text=True, check=True).stdout
    return int(out)


def held_intervals(path: str) -> list[dict]:
    """Each lease's hold on a path, in event ids: from the event that gave it the path to the event that ended it."""
    holds: dict[str, dict] = {}
    for e in events():
        p = e["payload"]
        if e["type"] in ("lease_granted", "lease_extended"):
            l = p["lease"]
            if path in (l.get("paths") or []) + (l.get("new_paths") or []):
                holds.setdefault(l["id"], {"lease": l["id"], "agent": l["agent"], "from": e["id"], "to": None})
        elif e["type"] in ("lease_released", "lease_expired") and p.get("lease_id") in holds:
            holds[p["lease_id"]]["to"] = e["id"]
    return sorted(holds.values(), key=lambda h: h["from"])


def s3_common(run: dict, n: int, agents: int) -> None:
    common(run, n)
    fake_tokens(run)
    f = fleet(run)
    check("every lease is released at the end", f["leases_live_at_end"] == [], f["leases_live_at_end"])
    check(f"workspace events are in the log: {agents} created and destroyed", f["workspace_events"] == {"created": agents, "destroyed": agents}, f["workspace_events"])
    check("fleetd logged no error", f["daemon_errors"] == 0, f["daemon_errors"])
    check("verifier runs are in the slot audit and in the CPU books", run["cpu"]["landing_suite_runs"] == f["verification_attempts"] and run["cpu"]["landing_suites_s"] > 0, (run["cpu"]["landing_suite_runs"], run["cpu"]["landing_suites_s"]))
    check("no test-run overlap, across the verifier, the agents' pytest and the scorer", run["slot"]["overlaps"] == 0, run["slot"])
    check("the tools went through the real MCP server and hook", f["hook_calls"] > 0 and all(u["tools"].get("lease_acquire") for u in f["tool_usage"].values()), {a: u["hook_calls"] for a, u in f["tool_usage"].items()})
    # A rejection hands the lease back in the same batch, under the same actor. Anything else would be an agent
    # that dropped its token, or an approval, a pause or an accepted trunk that nobody counted.
    human = [e["type"] for e in events() if e["actor"] == "human"]
    check("the only human actions are the harness's counted automatic rejections", set(human) <= {"job_rejected", "lease_unfrozen"} and human.count("job_rejected") == f["human_interventions"], human)


def expect_S3(run: dict) -> None:
    s3_common(run, 8, 4)
    f = fleet(run)
    check("all 8 tasks landed", run["tasks_landed"] == 8, [(t["id"], t["status"]) for t in run["tasks"] if not t["landed"]])
    check("all 8 tasks pass their hidden tests", run["tasks_hidden_pass"] == 8, [t["id"] for t in run["tasks"] if not t["hidden_pass"]])
    check("no broken-trunk events, no regressions", run["broken_trunk_events"] == 0 and run["regressions_count"] == 0)
    commits = run["scoring"]["trunk_commits"]
    check("trunk history is one commit per task", len(commits) == 8 and trunk_count(f"{run['scoring']['base_sha']}..{run['scoring']['final_sha']}") == 8 and sorted(c["task"] for c in commits) == sorted(t["id"] for t in run["tasks"]), [c["task"] for c in commits])

    console = held_intervals("rich/console.py")
    check("the three rich/console.py tasks each held a lease on it", len(console) == 3, console)
    apart = all(a["to"] is not None and a["to"] < b["from"] for a, b in zip(console, console[1:]))
    check("the leases serialised them: each hold ended before the next began", apart, [(h["agent"], h["from"], h["to"]) for h in console])
    waited = [e for e in events() if e["type"] == "wait_started" and "rich/console.py" in e["payload"]["patterns"]]
    check("two of them waited for it: they took turns", len(waited) == 2, [(e["actor"], e["id"]) for e in waited])
    check("so nothing conflicted at rebase", run["merge_conflicts"] == 0, run["rejections_by_reason"])
    log = trunk_show(f"{run['scoring']['final_sha']}:CHANGELOG.md")
    check("every task's CHANGELOG line survived, merged by rule", all(f"- {t['id']}: done\n" in log for t in run["tasks"]), [t["id"] for t in run["tasks"] if f"- {t['id']}: done" not in log])
    check("no conflict markers in CHANGELOG.md", "<<<<<<<" not in log and ">>>>>>>" not in log)

    panel = task(run, "panel-title-bg")
    rej = [r for r in panel["rejections"] if r["reason"] == "verification_failed"]
    check("the failing change was rejected and counted", len(rej) == 1 and any("test_markup" in n for n in rej[0]["failed"]), rej[:1])
    bad_job = next(j for j in jobs() if j["id"] == rej[0]["job"])
    check("after two verification attempts (the flaky retry)", bad_job["attempt"] == 2, bad_job["attempt"])
    check("it was fixed in the session and landed, with no resume", panel["landed"] and panel["fix_rounds"] == 0, panel["fix_rounds"])

    landed = [l for l in f["landings"] if l["state"] == "landed"]
    check("every landing has its queue-wait and verify times", len(landed) == 8 and all(l["queue_wait_s"] is not None and l["verify_s"] and l["task"] for l in landed), landed[:1])
    check("the shared phases carry them too", all(t["phases"].get("suite_s", 0) > 0 for t in run["tasks"]))
    check("lease compliance from the landed diff is 100%, as it must be", f["lease_compliance"]["share"] == 1.0, f["lease_compliance"])
    check("digest and board calls and bytes are per agent", all(d["board_intents"]["calls"] > 0 and d["board_intents"]["bytes"] > 0 and d["trunk_digest"]["calls"] > 0 for d in f["digest_and_board"].values()), f["digest_and_board"])
    check("task order is on record", run["config"]["order"] == "fixed" and len(run["config"]["order_resolved"]) == 8)
    print("      landings:", [(l["task"], l["queue_wait_s"], l["verify_s"]) for l in landed])


def expect_S3_outlease(run: dict) -> None:
    s3_common(run, 2, 2)
    f = fleet(run)
    t = task(run, "proxy-isatty")
    check("the Edit tool was denied outside the lease, and the hook named the next call", f["lease_compliance"]["file_tool_edit_denials"] >= 1, f["edit_denials_by_agent"])
    refused = [e["payload"]["warned"] for e in events() if e["type"] == "edit_warned" and e["payload"]["warned"]["via"] == "submit"]
    check("the shell edit was refused at land_submit, before any job existed", f["lease_compliance"]["out_of_lease_rejections"] == 0 and len(refused) == 1, f["landings_rejected_by_reason"])
    check("the refusal named the file, with when it was first seen", refused[0]["paths"] == ["rich/markup.py"] and refused[0]["first_seen"]["rich/markup.py"], refused[0])
    check("the lease was extended", any(e["type"] == "lease_extended" and "rich/markup.py" in e["payload"]["lease"]["paths"] for e in events()))
    check("and the same commit landed, in the same session", t["landed"] and t["hidden_pass"] and t["fix_rounds"] == 0, t["status"])
    check("the landed file is on trunk", "fake out-of-lease edit" in trunk_show(f"{run['scoring']['final_sha']}:rich/markup.py"))
    check("what landed was inside the lease at submit", f["lease_compliance"]["share"] == 1.0, f["lease_compliance"])


def expect_S3_hopeless(run: dict) -> None:
    s3_common(run, 2, 2)
    bad, good = task(run, "panel-title-bg"), task(run, "proxy-isatty")
    check("a change that keeps failing uses exactly its budget", bad["status"] == "rejected_budget" and bad["fix_rounds"] == 1, (bad["status"], bad["fix_rounds"]))
    check("each submission is rejected after two attempts, and counted", fleet(run)["landings_rejected_by_reason"].get("verification_failed") == 2 and all(j["attempt"] == 2 for j in jobs() if j["state"] == "rejected"), fleet(run)["landings_rejected_by_reason"])
    check("it never landed and trunk stayed green", not bad["landed"] and run["broken_trunk_events"] == 0 and run["regressions_count"] == 0)
    check("its lease did not outlive it", any(r["task"] == "panel-title-bg" and r["released"] for r in fleet(run)["releases_after_session"]), fleet(run)["releases_after_session"])
    check("the good task landed", good["landed"] and good["hidden_pass"])
    check("its tokens count as wasted", run["wasted_tokens_total"] == bad["tokens_total"] > 0)


def expect_S3_diehold(run: dict) -> None:
    common(run, 2)
    f = fleet(run)
    bad, good = task(run, "tty-interactive"), task(run, "print-empty-end")
    check("the agent that died is recorded as failed, with its exit code", bad["status"] == "agent_failed" and bad["invocations"][0]["exit"] == 3, (bad["status"], bad["invocations"][0]["exit"]))
    check("the harness released its lease through fleet", any(r["task"] == "tty-interactive" and r["released"] for r in f["releases_after_session"]), f["releases_after_session"])
    waits = f["lease_waits"].get(good["agent"], {})
    check("the other agent was blocked on it", waits.get("waits", 0) >= 1 and waits.get("longest_s", 0) > 1, waits)
    ttl_s = 1800
    check(f"and got the path promptly: far below the {ttl_s} s TTL", waits.get("longest_s", ttl_s) < 60, waits.get("longest_s"))
    check("nothing had to expire", f["events_by_type"].get("lease_expired", 0) == 0, f["events_by_type"].get("lease_expired", 0))
    check("the other task landed and passes", good["landed"] and good["hidden_pass"])
    check("every lease is released at the end", f["leases_live_at_end"] == [])


def expect_S3_parked(run: dict) -> None:
    s3_common(run, 1, 1)
    f, t = fleet(run), task(run, "live-empty")
    check("the deleted test parked the job for a human", f["events_by_type"].get("job_parked") == 1 and f["human_interventions"] == 1, f["needs_human"])
    check("the harness rejected it, as the human", any(e["type"] == "job_rejected" and e["actor"] == "human" for e in events()))
    check("that is on the task's record", "human_rejected" in [r["reason"] for r in t["rejections"]], t["rejections"])
    check("the session was resumed and landed the change cleanly", t["landed"] and t["hidden_pass"] and t["fix_rounds"] == 1, (t["status"], t["fix_rounds"]))
    check("the test is still on trunk", trunk_count(f"{run['scoring']['base_sha']}..{run['scoring']['final_sha']}") >= 1 and run["regressions_count"] == 0, run["regressions_count"])


def expect_S3_nosubmit(run: dict) -> None:
    s3_common(run, 1, 1)
    t = task(run, "progress-disabled")
    check("ending the turn without landing is not a landing", t["rejections"][0]["reason"] == "no_landing", t["rejections"])
    check("the session was resumed, through the budget, and landed", t["landed"] and t["fix_rounds"] == 1 and len(t["invocations"]) == 2, (t["status"], t["fix_rounds"]))


def expect_S3_recommit(run: dict) -> None:
    s3_common(run, 1, 1)
    t = task(run, "panel-title-bg")
    commits = run["scoring"]["trunk_commits"]
    base, final = run["scoring"]["base_sha"], run["scoring"]["final_sha"]
    check("a fix made as a new commit lands as one trunk commit", t["landed"] and t["hidden_pass"] and trunk_count(f"{base}..{final}") == 1, trunk_count(f"{base}..{final}"))
    check("the scorer sees one landing, and its files across both commits", len(commits) == 1 and "rich/panel.py" in commits[0]["files"] and "CHANGELOG.md" in commits[0]["files"], commits[0]["files"] if commits else [])
    check("the landing's tip is what was verified, and it is green", run["broken_trunk_events"] == 0 and run["regressions_count"] == 0)
    check("the broken commit is nowhere in trunk's history: only what was verified landed", "fake-broken" not in trunk_show(f"{final}:rich/markup.py") and trunk_show(f"{final}^:rich/markup.py") == trunk_show(f"{final}:rich/markup.py"))


def real_S3(run: dict, n: int) -> None:
    real_common(run, n)
    f = fleet(run)
    check("no instrument failure", not run["instrument_failures"]["tasks"] and not run["instrument_failures"]["usage_endpoint_errors"], run["instrument_failures"])
    check("every task landed, or says why not", all(t["landed"] or t["rejections"] or t["status"] == "agent_failed" for t in run["tasks"]), [(t["id"], t["status"]) for t in run["tasks"]])
    check("the fleet tools were offered", sum(x.startswith("mcp__fleet__") for x in run["tools_offered"]) == 8, run["tools_offered"])
    check("agents did the protocol: every task's agent took a lease and submitted", all(u["tools"].get("lease_acquire") and u["tools"].get("land_submit") for u in f["tool_usage"].values()), {a: u["tools"] for a, u in f["tool_usage"].items()})
    check("fleet's metrics are present", {"lease_waits", "landings", "lease_compliance", "digest_and_board", "needs_human"} <= set(f))
    check("every lease is released at the end", f["leases_live_at_end"] == [], f["leases_live_at_end"])
    check("fleetd logged no error", f["daemon_errors"] == 0, f["daemon_errors"])
    check("verifier CPU is in the books", run["cpu"]["landing_suites_s"] > 0, run["cpu"]["landing_suites_s"])
    print("      tasks:", [(t["id"], t["status"], "pass" if t["hidden_pass"] else "FAIL", t["fix_rounds"], [r["reason"] for r in t["rejections"]]) for t in run["tasks"]])


def expect_real_S3_2(run: dict) -> None:
    real_S3(run, 2)


def expect_real_S3_4(run: dict) -> None:
    real_S3(run, 4)


EXPECT = {"S3": expect_S3, "S3-outlease": expect_S3_outlease, "S3-hopeless": expect_S3_hopeless, "S3-diehold": expect_S3_diehold, "S3-parked": expect_S3_parked,
          "S3-nosubmit": expect_S3_nosubmit, "S3-recommit": expect_S3_recommit, "real-S3-2": expect_real_S3_2, "real-S3-4": expect_real_S3_4,
          "S0": expect_S0, "S2": expect_parallel, "S4": expect_S4, "S1": expect_S1, "hopeless": expect_hopeless, "hang": expect_hang,
          "union": expect_union, "real-smoke": expect_real_smoke, "real-S0": expect_real_S0, "real-S2": expect_real_S2}


# Tests in these suites reach for these hosts and pass either way. In an agent's own run of the suite the proxy
# refuses them, which is the sandbox working. Measured on the untouched pin behind the real proxy: 10655 passed.
TESTS_REACH_FOR = {"dspy": {"cdn.jsdelivr.net"}, "fastmcp": {"pypi.org", "github.com"}}


def own_suite_failures() -> list[str]:
    """Test ids the fake's own full-suite runs reported as failed, from its stream."""
    failed = []
    for log in (RUN_DIR / "agents").glob("*/*.jsonl"):
        for raw in log.read_text(errors="replace").splitlines():
            ev = json.loads(raw)
            for block in ((ev.get("message") or {}).get("content") or []) if ev.get("type") == "user" else []:
                if isinstance(block, dict) and block.get("type") == "tool_result":
                    for part in block.get("content") or []:
                        failed += [l.split()[1] for l in part.get("text", "").splitlines() if l.startswith(("FAILED ", "ERROR "))]
    return sorted(set(failed))


def own_suite_ok(run: dict) -> None:
    """An agent's own run does not deselect the quarantine, since nothing but the agent starts it, so under load those
    tests can fail there. Anything else failing would mean the agent's environment differs from the suite's."""
    check("an agent's own full suite under -n 2 took the slot", run["cpu"]["agent_full_suite_runs"] == 1, run["cpu"]["agent_full_suite_runs"])
    failed = own_suite_failures()
    print(f"own suite: exits {run['cpu']['agent_pytest_exits']}; failed {failed}")
    unexplained = [f for f in failed if f not in run["quarantine"]["tests"]]
    check("it passed, or only quarantined tests failed", (run["cpu"]["agent_pytest_exits"] == [0] or bool(failed)) and not unexplained, unexplained[:5])


def workload_common(run: dict, name: str, n: int, kind: str) -> None:
    common(run, n, TESTS_REACH_FOR.get(name, frozenset()))
    fake_tokens(run)
    check(f"the run is on workload {name}", run["workload"]["name"] == name and run["workload"]["kind"] == kind, run["workload"]["name"])
    check("the workload's pin and verifier are in run.json", bool(run["workload"]["pin"]) and bool(run["workload"]["verifier"]))
    check(f"all {n} tasks landed and pass their hidden tests", run["tasks_landed"] == n and run["tasks_hidden_pass"] == n, [t["id"] for t in run["tasks"] if not t["hidden_pass"]])
    check("no broken-trunk event and no regression", run["broken_trunk_events"] == 0 and run["regressions_count"] == 0, run["scoring"]["regressions"][:3])
    check("the base trunk's suite ran tests", sum(run["scoring"]["base_suite"]["counts"].values()) > 100, run["scoring"]["base_suite"]["counts"])
    check("every task has tool counts and a first edit", all(t["tool_counts"] and t["first_edit"] for t in run["tasks"]))
    check("tool counts per run add up", sum(run["tool_counts"].values()) == sum(sum(t["tool_counts"].values()) for t in run["tasks"]))
    check("the fake model is reported as unpriced, not priced as zero silently", run["cost"]["unpriced_models"] == ["claude-fake"], run["cost"]["unpriced_models"])
    check("each landed task's diff is saved", all((RUN_DIR / "landed-diffs" / f"{t['id']}.diff").stat().st_size > 0 for t in run["tasks"]))
    check("the instructions the agents saw are the harness's own file", "local fork" in (RUN_DIR / "CLAUDE.md.used").read_text())


def expect_heavy(run: dict) -> None:
    workload_common(run, "tasks-heavy", 8, "rich")
    check("the Rich image and the Rich leak target", run["workload"]["image"] == "fleet-bench-agent:dev" and run["workload"]["leak_target"] == "rich")
    check("the control probe's labels reached run.json", all(run["memorisation"]["labels"][t["id"]] for t in run["tasks"]), run["memorisation"]["labels"])


def expect_fastmcp(run: dict) -> None:
    n = len(run["tasks"])
    workload_common(run, "fastmcp", n, "repo")
    check("at least 3 tasks", n >= 3)
    quarantine = (ROOT / "bench" / "workloads" / "fastmcp" / "quarantine.txt").read_text().split("\n")
    repo = json.loads((ROOT / "bench" / "workloads" / "fastmcp" / "repo.json").read_text())
    extra = [e["node"] if isinstance(e, dict) else e for e in repo.get("quarantine_extra", [])]
    wanted = {q for q in quarantine if q} | set(extra)
    check("quarantine.txt and quarantine_extra are both in run.json", set(run["quarantine"]["tests"]) == wanted, run["quarantine"]["count"])
    report_files = sorted((RUN_DIR / "suites").glob("*-score-base/junit.xml"))
    report_text = report_files[0].read_text(errors="replace") if report_files else ""
    extra_names = [e.split("::")[-1] for e in extra]
    check("the base suite's report is there and the machine-measuring tests did not run in it", bool(report_text) and bool(extra_names) and not any(f'name="{n}"' in report_text for n in extra_names), extra_names)
    outcomes = run["scoring"]["base_suite"]["counts"]
    check("the suite is fastmcp's, thousands of tests", sum(outcomes.values()) > 5000, outcomes)
    check("the probe labels reached run.json", all(t["memorisation_probe"] for t in run["tasks"]), {t["id"]: t["memorisation_probe"] for t in run["tasks"]})
    own_suite_ok(run)


def expect_repo_one(run: dict) -> None:
    n = len(run["tasks"])
    workload_common(run, run["workload"]["name"], n, "repo")
    own_suite_ok(run)


def expect_flaky_path(run: dict) -> None:
    common(run, 2)
    # Real flakes can turn up beside the injected ones on a loaded box (test_brokenpipeerror has): they are not failures here.
    injected = "tests/test_injected_flaky_proxy_isatty.py::test_injected_flaky_proxy_isatty"
    flaky = [f["test"] for f in run["flaky"] if f["test"] == injected]
    print(f"flaky in this run: {[(f['test'], f['at']) for f in run['flaky']]}")
    good, hard = task(run, "proxy-isatty"), task(run, "prompt-case")
    check("both tasks landed: the injected tests pass in the landing suite", good["landed"] and hard["landed"])
    check("the intermittent test failed once at each commit and is recorded as flaky by id", flaky == [injected] * 2, flaky)
    commits = run["scoring"]["trunk_commits"]
    check("the first commit counts as green: one failure is not a broken trunk", commits[0]["green"] and commits[0]["failed"] == [], commits[0]["failed"])
    check("the test that fails on all three runs still counts as a broken-trunk event", run["broken_trunk_events"] == 1 and not commits[1]["green"], run["broken_trunk_events"])
    check("that test is the one reported, and it is not called flaky", commits[1]["failed"] == ["tests/test_injected_flakyhard_prompt_case.py::test_injected_flakyhard_prompt_case"], commits[1]["failed"])
    labels = sorted(p.name.split("-", 1)[1] for p in (RUN_DIR / "suites").iterdir() if "retry" in p.name)
    check("reruns were at those commits, up to two per failure", {"score-commit-01-retry1", "score-commit-02-retry1", "score-commit-02-retry2"} <= set(labels) and "score-commit-01-retry2" not in labels, labels)


def expect_landing_flaky(run: dict) -> None:
    common(run, 1)
    t = run["tasks"][0]
    node = f"tests/test_injected_flakyland_{t['id'].replace('-', '_')}.py::test_injected_flakyland_{t['id'].replace('-', '_')}"
    check("a test that fails one landing run and passes the rerun does not cost a rejection", t["landed"] and t["fix_rounds"] == 0 and t["rejections"] == [], t["rejections"])
    check("it is recorded as flaky, by id, at landing", [(f["test"], f["stage"]) for f in run["flaky"] if f["test"] == node] == [(node, "landing")], run["flaky"])
    check("the rerun is on record with what failed first", len(run["landing_reruns"]) == 1 and node in run["landing_reruns"][0]["failed"] and run["landing_reruns"][0]["rerun_passed"], run["landing_reruns"])
    labels = sorted(p.name.split("-", 1)[1] for p in (RUN_DIR / "suites").iterdir() if p.name.split("-", 1)[1].startswith("land-"))
    check("the lane ran the full suite twice", labels == [f"land-{t['id']}", f"land-{t['id']}-rerun"], labels)
    check("that rerun was the whole suite, not the failed test", (RUN_DIR / "suites" / next(p.name for p in (RUN_DIR / "suites").iterdir() if p.name.endswith("-rerun")) / "junit.xml").read_text(errors="replace").count("<testcase") > 100)


def expect_S3_repo(run: dict) -> None:
    n = len(run["tasks"])
    workload_common(run, run["workload"]["name"], n, "repo")
    fleet = run["extras"]["fleet"]
    check("every task landed through fleetd's verifier", sum(l["state"] == "landed" for l in fleet["landings"]) == n, fleet["landings"])
    check("no daemon errors", fleet["daemon_errors"] == 0, fleet["daemon_errors"])
    spec = json.loads((RUN_DIR / "verifier-overlay.json").read_text())
    check("the verifier used the repo's own command", spec["slug"] == run["workload"]["name"] and bool(spec["pytest_args"]), spec["pytest_args"])
    results = sorted((RUN_DIR / "fleet-repo" / ".fleet" / "verify").glob("job-*.json")) or sorted((RUN_DIR / "fleet-repo" / ".fleet" / "verify").glob("*-1.json"))
    versions = [json.loads(p.read_text())["versions"] for p in results]
    baselines = [json.loads(p.read_text()) for p in (RUN_DIR / "fleet-repo" / ".fleet" / "cache" / "baseline").glob("*.json")]
    not_passing = sorted({k for b in baselines for k, v in b["outcomes"].items() if v not in ("passed", "skipped")})
    check("the verifier's baseline matches the scorer's: nothing fails only under the verifier", bool(baselines) and not not_passing, not_passing[:5])
    check("it ran on the repo's Python and pytest, not the Rich image's", bool(versions) and all(v["python"].startswith("3.13") and not v["pytest"].startswith("7.4") for v in versions), versions[:2])


def main() -> int:
    global RUN_DIR
    name, run_dir = sys.argv[1], Path(sys.argv[2])
    RUN_DIR = run_dir
    print(f"## assertions: {name} on {run_dir.name}")
    EXPECT.update({"heavy": expect_heavy, "fastmcp": expect_fastmcp, "repo-one": expect_repo_one, "flaky-path": expect_flaky_path, "landing-flaky": expect_landing_flaky, "S3-repo": expect_S3_repo})
    EXPECT[name](json.loads((run_dir / "run.json").read_text()))
    print(f"## {name}: {'ok' if not fails else f'{fails} FAILED'}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
