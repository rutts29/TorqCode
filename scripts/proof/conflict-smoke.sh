#!/usr/bin/env bash
# A forced-conflict smoke of shared leases: two real agents, two tasks of one set, one conflict they must resolve themselves.
#
#   scripts/proof/conflict-smoke.sh SET [OUT]        SET: agno | pydantic-ai-long | fastmcp-sec
#   FAKE=1 scripts/proof/conflict-smoke.sh agno      the dry run: fake agents, zero tokens (see below)
#
# Real agents spend account tokens: the coordinator starts that run, not a builder. Run it through tools/capped.sh -m 3G.
#
# The pair. No two reference solutions in any of the three sets conflict when merged (bench/harness/conflict_pairs.py: git
# merge-tree of every pair's solution.patch on the set's trunk; 0 of 28, 0 of 10, 0 of 28; docs/proof/harness-shared/pairs.txt),
# so each set's pair is the closest one, and the collision is forced: run.py --forced-conflict FILE adds one requirement to both
# prompts, "make `# conflict-smoke: <task>` the very first line of FILE". Whoever lands second meets a real conflict at line 1 of
# FILE, at landing (rebase_conflict) or at its own workspace_sync before submitting, and has to resolve it so both lines stay.
#   agno              output-parse-error x refresh-tools: hunks 0 lines apart in agent/_run.py; in the measured run refresh-tools
#                     hit a real conflict on _run.py in S2 (m010b/agno/S2-r1). FILE = libs/agno/agno/agent/_run.py
#   pydantic-ai-long  approval-reviewer x artifact-scanner: hunks 0 lines apart in the harness README; real S2 conflicts on the
#                     harness package's __init__.py in all three measured S2 runs. FILE = that __init__.py
#   fastmcp-sec       injected-tool-auth x transform-auth-recheck: hunks 0 lines apart in server/server.py; no conflict seen
#                     with real agents (one measured S2 run). FILE = fastmcp_slim/fastmcp/server/server.py
#
# Asserted from the run's artifacts (run.json and its conflicts block, conflicts.py): lease mode shared; both tasks landed; at
# least one conflict round (a rebase_conflict rejection, or a workspace_sync that stopped on markers) that the agent resolved
# and then landed; no landed diff adds conflict-marker lines; no task left on an unresolved conflict; the final trunk passes the
# suite (zero regressions, zero broken-trunk events); the secret scan found nothing. Which kind of round it was is printed: with
# REQUIRE_REJECTION=1 a round found only at workspace_sync fails the smoke.
#
# FAKE=1: fake agents (bench/harness/fake_agent.py, kind `conflict` on both tasks) put their line 1 in FILE and, on the
# conflict, keep both sides of it, which is the right resolution only because both sides are lone comment lines; any other
# conflict block makes the fake end its turn and this smoke fail (task unresolved). So the dry run exercises fleet's whole
# conflict path and every assertion here; it shows nothing about whether a model resolves conflicts.
set -euo pipefail
echo 500 > /proc/self/oom_score_adj 2>/dev/null || true

SET=${1:?usage: conflict-smoke.sh SET [OUT]}
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
case "$SET" in
  agno)             A=output-parse-error; B=refresh-tools;          FILE=libs/agno/agno/agent/_run.py; SHORT=ag ;;
  pydantic-ai-long) A=approval-reviewer;  B=artifact-scanner;       FILE=src/pydantic_ai_harness/pydantic_ai_harness/__init__.py; SHORT=pyd ;;
  fastmcp-sec)      A=injected-tool-auth; B=transform-auth-recheck; FILE=fastmcp_slim/fastmcp/server/server.py; SHORT=fms ;;
  *) echo "conflict-smoke: unknown set $SET (agno, pydantic-ai-long, fastmcp-sec)" >&2; exit 2 ;;
esac
# The socket path is <checkout>/.work/bench/sock/<run id>/fleetd.sock and must fit in 104 bytes: a short --out name.
OUT=${2:-/mnt/bench/fleet-bench/cs$([ "${FAKE:-0}" = 1 ] && echo f || true)-$SHORT}
[ ! -e "$OUT" ] || { echo "conflict-smoke: $OUT exists; give another OUT" >&2; exit 2; }

ARGS=(--workload "bench/workloads/$SET" --setup S3 --tasks "$A,$B" --agents 2 --test-slots 1 --order fixed
      --lease-mode shared --forced-conflict "$FILE" --out "$OUT")
[ -z "${TOKEN_SOURCE:-}" ] || ARGS+=(--token-source "$TOKEN_SOURCE")  # host (default), env-file, api-key: bench/harness/auth.py
if [ "${FAKE:-0}" = 1 ]; then
  ARGS+=(--fake-agent --fake-plan "{\"$A\": \"conflict\", \"$B\": \"conflict\"}")
  echo "== conflict smoke on $SET, FAKE agents (zero tokens): $A x $B on $FILE"
else
  echo "== conflict smoke on $SET, real agents: $A x $B on $FILE"
fi
cd "$ROOT"
set +e
uv run bench/harness/run.py "${ARGS[@]}"
rc=$?
set -e
echo "run.py exit $rc"
[ -f "$OUT/run.json" ] || { echo "FAIL: no run.json in $OUT" >&2; exit 1; }

REQUIRE_REJECTION=${REQUIRE_REJECTION:-0} uv run python3 - "$OUT" "$A" "$B" "$rc" <<'PY'
import json, os, sys
from pathlib import Path
sys.path.insert(0, "bench/harness")
import conflicts

out, a, b, rc = Path(sys.argv[1]), sys.argv[2], sys.argv[3], int(sys.argv[4])
run = json.loads((out / "run.json").read_text())
c = conflicts.of(run, out)
tasks = {t["id"]: t for t in run["tasks"]}
fails = []

def check(ok, what, detail):
    print(f"  {'PASS' if ok else 'FAIL'} {what}: {detail}")
    if not ok:
        fails.append(what)

print(conflicts.summary_line(c))
for r in c["rounds"]:
    print(f"  round: {r['task']} {r['kind']} ({r['seen']}) job={r['job']} resubmitted={r['resubmitted']} landed={r['resolved_and_landed']} "
          f"calls={r['calls_by_tool']} tokens={r['tokens_total']:,} ${r['cost_usd']:.4f} {r['wall_s']:.0f}s [{r['token_basis']}]")
check(rc == 0, "the run completed", f"run.py exit {rc}, complete={run.get('complete')}, aborted={run.get('aborted')}")
check(c["lease_mode"] == "shared", "lease mode shared", c["lease_mode"])
check(all(tasks[t]["landed"] for t in (a, b)), "both tasks landed", {t: tasks[t]["status"] for t in (a, b)})
resolved = [r for r in c["rounds"] if r["resolved_and_landed"]]
check(len(resolved) >= 1, "at least one conflict round resolved by its agent and landed",
      f"{len(resolved)} of {c['rounds_total']} ({c['rejection_rounds']} from a rebase_conflict rejection, {c['sync_rounds']} found at workspace_sync)")
if os.environ.get("REQUIRE_REJECTION") == "1":
    check(any(r["kind"] == "rejection" for r in resolved), "the resolved round came from a rebase_conflict rejection", c["rejection_rounds"])
m = c["markers"]
check(not m["missing"] and m["marker_lines"] == 0, "no conflict markers on trunk", f"{m['marker_lines']} marker lines in {m['diffs']} of {m['landed']} landed diffs {m['where'] or ''}")
check(not c["unresolved_at_end"], "no task left on an unresolved conflict", c["unresolved_at_end"] or 0)
check(run["regressions_count"] == 0 and run["broken_trunk_events"] == 0, "final trunk passes the suite",
      f"regressions {run['regressions_count']}, broken-trunk events {run['broken_trunk_events']}")
ss = run.get("secret_scan") or {}
check(not ss.get("hits") and not ss.get("docker_inspect_hits"), "secret scan clean", ss)
print(f"  hidden tests (reported, not asserted): " + ", ".join(f"{t} {'pass' if tasks[t]['hidden_pass'] else 'FAIL'}" for t in (a, b)))
if fails:
    print(f"CONFLICT SMOKE FAILED: {fails}")
    sys.exit(1)
print("CONFLICT SMOKE PASSED")
PY
