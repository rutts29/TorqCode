#!/usr/bin/env python3
"""Assertions over a run.json, for scripts/proof/m5-baselines.sh. Exits 1 on any mismatch.

usage: proof_assert.py <expectation> <run-dir>
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

fails = 0


def check(desc: str, ok: bool, detail: object = "") -> None:
    global fails
    print(f"{'PASS' if ok else 'FAIL'}  {desc}{f': {detail}' if detail != '' else ''}")
    fails += not ok


def task(run: dict, tid: str) -> dict:
    return next(t for t in run["tasks"] if t["id"] == tid)


def invocations(run: dict) -> int:
    return sum(len(t["invocations"]) for t in run["tasks"])


def common(run: dict, n: int) -> None:
    check("run completed with no harness errors", run["complete"] and not run["errors"], run["errors"])
    check(f"{n} tasks recorded", run["tasks_total"] == n)
    check("no secret in any output", run["secret_scan"]["hits"] == 0 and run["secret_scan"].get("docker_inspect_hits") == 0, run["secret_scan"])
    check("test slot held: no two full-suite runs overlapped", run["slot"]["overlaps"] == 0 and run["slot"]["full_suite_runs"] > 0, run["slot"]["full_suite_runs"])
    check("per-invocation tokens add up to the CLI's session totals", run["accounting_mismatches"] == [], run["accounting_mismatches"])
    check("CPU-seconds recorded for agents and scoring", run["cpu"]["agent_containers_s"] > 0 and run["cpu"]["scoring_suites_s"] > 0)
    check("no egress blocked", run["egress"]["blocked_total"] == 0, run["egress"]["blocked"][:5])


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
    check("no shut-out tools were offered", not set(run["tools_offered"]) & {"WebFetch", "WebSearch", "RemoteTrigger", "Workflow"}, run["tools_offered"])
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


EXPECT = {"S0": expect_S0, "S2": expect_parallel, "S4": expect_S4, "S1": expect_S1, "hopeless": expect_hopeless, "hang": expect_hang,
          "union": expect_union, "real-smoke": expect_real_smoke, "real-S0": expect_real_S0, "real-S2": expect_real_S2}


def main() -> int:
    name, run_dir = sys.argv[1], Path(sys.argv[2])
    print(f"## assertions: {name} on {run_dir.name}")
    EXPECT[name](json.loads((run_dir / "run.json").read_text()))
    print(f"## {name}: {'ok' if not fails else f'{fails} FAILED'}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
