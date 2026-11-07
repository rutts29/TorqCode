#!/usr/bin/env bash
# Proof: the harness runs any workload, not just Rich, with the same sandbox, accounting and scoring.
#
#   scripts/proof/m5-multi.sh                     everything, including real sessions, gated on usage
#   M5M_SKIP_REAL=1 scripts/proof/m5-multi.sh     zero tokens: stops before any real session
#   M5M_ONLY_REAL=1 scripts/proof/m5-multi.sh     only the real sessions and the calibration run
#
# Every step asserts; any mismatch exits non-zero. Run outputs stay on the data volume. The transcript is
# docs/proof/m5-multi-transcript.txt (m5-multi-real-transcript.txt for the real part).
set -euo pipefail
echo 500 > /proc/self/oom_score_adj 2>/dev/null || true  # under memory pressure the kernel kills this proof, not a session
cd "$(git rev-parse --show-toplevel)"
export DOCKER_CONTEXT=rootless
GATE=85
SECRET='sk-ant-[a-z]+[0-9]+-[A-Za-z0-9_-]{20,}'  # report.SECRET_PATTERN: a repo's docs and test fixtures hold placeholders
DATA=${FLEET_BENCH_DIR:-/mnt/bench/fleet-bench}
stamp=$(date -u +%Y%m%dT%H%M%SZ)
work=$DATA/harness-work/proof-multi-$stamp
mkdir -p "$work" docs/proof
transcript=docs/proof/m5-multi-transcript.txt
[[ ${M5M_ONLY_REAL:-0} == 1 ]] && transcript=docs/proof/m5-multi-real-transcript.txt
exec > >(tee "$transcript") 2>&1

run() { uv run bench/harness/run.py "$@"; }
assert() { python3 bench/harness/proof_assert.py "$@"; }
section() { printf '\n===== %s =====\n' "$*"; }
die() { echo "PROOF FAILED: $*"; exit 1; }
shown() { sed 's/^/  /'; }

section "m5 multi-workload proof $stamp"
echo "harness commit base: $(git rev-parse HEAD); load: $(uptime); cores: $(nproc)"
echo "Load is from other builders' work on this box, so every timing below is an upper bound."
ps -eo args | grep -E 'workloads/tools/(gate|validate)\.py' | grep -v grep | cut -c1-120 | shown || true

if [[ ${M5M_ONLY_REAL:-0} != 1 ]]; then
  section "0. unit tests and images"
  python3 -m unittest discover -s bench/harness -p 'test_*.py' 2>&1 | tail -3
  docker build -q -f bench/agent-image/Dockerfile -t fleet-bench-agent:dev bench/ >/dev/null
  docker build -q -f bench/agent-image/Dockerfile.uv -t fleet-bench-agent-uv:dev bench/ >/dev/null
  docker build -q -f verifier/repo/Dockerfile -t fleet-verifier:repo verifier/ >/dev/null
  docker run --rm fleet-bench-agent-uv:dev sh -c 'python --version; uv --version; git --version; if command -v pip; then exit 1; fi; echo "pip: gone"' \
    || die "base image contents"

  section "1. the leak scan on the base image, per repo target, with the venv mounted"
  for pair in fastmcp:fastmcp dspy:dspy langchain_v1:langchain; do
    repo=${pair%%:*}; target=${pair##*:}
    pyc=$(find "$DATA/$repo/venv/lib" -name '*.pyc' | wc -l)
    [[ $pyc -gt 1000 ]] || die "$repo's venv has no bytecode ($pyc .pyc files): sync it with UV_COMPILE_BYTECODE=1"
    echo "$repo: $pyc bytecode files in the venv"
    docker run --rm -v "$DATA/$repo/venv:/opt/venv:ro" fleet-bench-agent-uv:dev python /opt/bench/scan_rich.py / --package "$target" \
      || die "$repo: a copy of $target is readable"
  done
  echo "--- negative control: fastmcp is a real install in langchain_v1's venv, so scanning for it must fail"
  rc=0; docker run --rm -v "$DATA/langchain_v1/venv:/opt/venv:ro" fleet-bench-agent-uv:dev python /opt/bench/scan_rich.py / --package fastmcp >"$work/neg-scan.txt" || rc=$?
  tail -2 "$work/neg-scan.txt" | shown
  [[ $rc == 1 ]] || die "the scanner missed fastmcp in langchain_v1's venv"
  echo "--- negative control: a planted copy of the target, and one inside a wheel"
  rc=0; docker run --rm -v "$DATA/dspy/venv:/opt/venv:ro" fleet-bench-agent-uv:dev sh -c \
    'mkdir -p /tmp/x/dspy && : >/tmp/x/dspy/__init__.py && python /opt/bench/scan_rich.py /tmp/x --package dspy' >"$work/neg-plant.txt" || rc=$?
  tail -2 "$work/neg-plant.txt" | shown
  [[ $rc == 1 ]] || die "the scanner missed a planted dspy"
  echo "--- trunk caches: self-contained, and the agents' base has the pin's tree with no history"
  python3 - <<'PY' || die "trunk cache"
import subprocess, sys
sys.path.insert(0, "bench/harness")
import workload
for d in ("bench/tasks", "bench/tasks-heavy", "bench/workloads/fastmcp", "bench/workloads/dspy", "bench/workloads/langchain_v1"):
    w = workload.load(d)
    cache, base = w.base_commit()
    sh = lambda *a: subprocess.run(["git", "-C", str(cache), *a], capture_output=True, text=True, check=True).stdout.strip()
    assert sh("rev-parse", f"{base}^{{tree}}") == sh("rev-parse", f"{w.trunk_sha()}^{{tree}}"), d
    assert sh("rev-list", "--count", base) == "1", d
    # The tools' build_trunk.sh makes a partial clone of the local clone, so the cache may be missing old blobs.
    # What matters is that the base commit, the only thing agents get, is complete without any promisor.
    missing = [l for l in sh("rev-list", "--objects", "--missing=print", base).splitlines() if l.startswith("?")]
    assert not missing, f"{d}: {len(missing)} objects of the base commit are missing"
    print(f"  ok {w.name}: base {base[:12]} = tree of {w.trunk_sha()[:12]}, one commit, no missing objects; suite timeout {w.suite_timeout_s}s; quarantine {len(w.quarantine())}")
PY

  python3 bench/harness/check_sandbox.py "$work/sandbox-repo" bench/workloads/langchain_v1 > "$work/sandbox-repo.txt" 2>&1 || die "repo-image sandbox check (see $work/sandbox-repo.txt)"
  tail -1 "$work/sandbox-repo.txt"
  section "2. fake agent on bench/tasks-heavy, through the new workload path: S0 and S2"
  run --workload bench/tasks-heavy --setup S0 --fake-agent --fake-own-suite "" --out "$work/heavy-S0"
  assert heavy "$work/heavy-S0" || die "tasks-heavy S0"
  run --workload bench/tasks-heavy --setup S2 --fake-agent --agents 4 --fake-own-suite "" --union-changelog --out "$work/heavy-S2"
  assert heavy "$work/heavy-S2" || die "tasks-heavy S2"

  section "3. report: labels, tool counts and similarity on the two runs"
  run report "$work/heavy-S0" "$work/heavy-S2" | tee "$work/heavy-table.txt"
  grep -q '^Workload tasks-heavy: 2 run(s)' "$work/heavy-table.txt" || die "no workload label"
  grep -Eq 'load at start .*(similar|DIFFERS)' "$work/heavy-table.txt" || die "no load label"
  grep -Eq 'S0 vs S2: mean 1\.00 over 8 tasks' "$work/heavy-table.txt" || die "the fake's identical solutions should have similarity 1.00"
  grep -q 'Tool calls per run' "$work/heavy-table.txt" || die "no tool counts"

  section "4. scoring: an injected intermittent failure, retried; a hard one still counts"
  run --setup S0 --fake-agent --tasks proxy-isatty,prompt-case --fake-plan '{"proxy-isatty":"flaky","prompt-case":"flakyhard"}' \
    --fake-own-suite "" --out "$work/flaky"
  assert flaky-path "$work/flaky" || die "flaky retry"

  section "4b. landing: a test that fails once costs the lane a rerun, not the agent a rejection"
  run --setup S0 --fake-agent --tasks progress-disabled --fake-plan '{"progress-disabled":"flakyland"}' --fake-own-suite "" --out "$work/landing-flaky"
  assert landing-flaky "$work/landing-flaky" || die "landing rerun"

  section "5. --order and --setup-order on a two-setup run"
  run --setup S0,S2 --setup-order random:7 --order reverse --tasks proxy-isatty,prompt-case --fake-own-suite "" --agents 2 --fake-agent --out "$work/order"
  python3 - "$work/order" <<'PY' || die "order"
import json, sys
s0, s2 = (json.load(open(f"{sys.argv[1]}/{s}/run.json")) for s in ("S0", "S2"))
for r in (s0, s2):
    assert r["config"]["order"] == "reverse" and r["config"]["order_resolved"] == ["prompt-case", "proxy-isatty"], r["config"]
    assert r["config"]["setup_position"].endswith(("S0,S2", "S2,S0")), r["config"]["setup_position"]
assert s0["config"]["setup_position"].split(":")[1] == s2["config"]["setup_position"].split(":")[1]
assert {s0["config"]["setup_position"][0], s2["config"]["setup_position"][0]} == {"1", "2"}
print("  ok: order", s0["config"]["order_resolved"], "| setups", s0["config"]["setup_position"].split(": ")[1])
PY
  run report "$work/order/S0" "$work/order/S2" | grep -E '^Workload|Task order' | shown

  section "6. fake agent on langchain_v1: workdir below the root, hidden tests outside the suite's path, own suite under -n 2"
  run --workload bench/workloads/langchain_v1 --setup S0 --fake-agent --tasks limit-exit-marker,hitl-decision-ids \
    --fake-own-suite limit-exit-marker --out "$work/langchain-S0"
  assert repo-one "$work/langchain-S0" || die "langchain_v1 S0"

  section "7. S3 on a repo workload: fake agents through the real fleetd and the per-repo verifier (langchain_v1, its suite is the short one)"
  run --workload bench/workloads/langchain_v1 --setup S3 --fake-agent --agents 2 --tasks limit-exit-marker,hitl-decision-ids \
    --fake-own-suite "" --out "$work/langchain-S3"
  assert S3-repo "$work/langchain-S3" || die "langchain_v1 S3"

  section "8. fake agent on dspy, one task: loopback under --network none and the agents' proxy variables"
  run --workload bench/workloads/dspy --setup S0 --fake-agent --tasks evaluate-latency --fake-own-suite evaluate-latency --out "$work/dspy-S0"
  assert repo-one "$work/dspy-S0" || die "dspy S0"

  section "9. fake agent on fastmcp, 3 of its tasks (quick-validated at the time of this run; the full validation is the workload builder's)"
  run --workload bench/workloads/fastmcp --setup S0 --fake-agent --tasks trim-capabilities,omit-output-schema,tool-cache-ttl \
    --fake-own-suite trim-capabilities --out "$work/fastmcp-S0"
  assert fastmcp "$work/fastmcp-S0" || die "fastmcp S0"

  if grep -rlE "$SECRET" --exclude-dir=ws --exclude-dir=trunk.git --exclude-dir=landing --exclude-dir=score --exclude-dir=cache --exclude-dir=fleet-repo "$work"; then
    die "a token appears in the outputs above"
  fi
  echo "no token in: $work"
fi

if [[ ${M5M_SKIP_REAL:-0} == 1 ]]; then
  section "real sessions skipped (M5M_SKIP_REAL=1)"
  rm -rf "$work"
  echo "M5 MULTI FAKE-AGENT PROOF PASSED; transcript at $transcript"
  exit 0
fi

section "10. one throwaway real session per repo, gated at ${GATE}%: no refusal, tests near the change, instructions loaded"
tools/claude-usage.sh --gate "$GATE" || die "usage gate"
python3 bench/harness/check_repo_session.py --workload bench/workloads/fastmcp --setup S2 --out "$work/session-fastmcp" --save docs/proof/m5-multi-sessions/fastmcp || die "fastmcp session"
tools/claude-usage.sh --gate "$GATE" || die "usage gate"
python3 bench/harness/check_repo_session.py --workload bench/workloads/dspy --setup S0 --out "$work/session-dspy" --save docs/proof/m5-multi-sessions/dspy || die "dspy session"
tools/claude-usage.sh --gate "$GATE" || die "usage gate"
python3 bench/harness/check_repo_session.py --workload bench/workloads/langchain_v1 --setup S3 --out "$work/session-langchain" --save docs/proof/m5-multi-sessions/langchain_v1 || die "langchain_v1 session"

section "11. calibration: S0 on bench/tasks-heavy, one agent, Sonnet 5.5, default flags. Labelled calibration. Run once."
tools/claude-usage.sh --gate "$GATE" || die "usage gate"
uptime
out=docs/proof/calibration-tasks-heavy
if [[ -e $out/run.json ]]; then
  echo "$out already has a run, and a calibration run is not repeated. Its table:"
  cat "$out/table.md"
  rm -rf "$work"
  echo "M5 MULTI PROOF PASSED; transcript at $transcript"
  exit 0
fi
run --workload bench/tasks-heavy --setup S0 --model claude-sonnet-5-5 --usage-gate "$GATE" --fake-own-suite "" --out "$work/calibration"
mkdir -p "$out/logs"
cp "$work/calibration/run.json" "$work/calibration/summary.md" "$work/calibration/CLAUDE.md.used" "$out/"
cp "$work/calibration"/agents/agent-1/*.jsonl "$out/logs/"
if grep -rlE "$SECRET" "$out"; then die "a token in the calibration logs"; fi
echo "no token in $out"
python3 bench/harness/calibration_table.py "$out/run.json" | tee "$out/table.md"
rm -rf "$work"
echo "M5 MULTI PROOF PASSED; transcript at $transcript"
