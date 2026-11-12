#!/usr/bin/env bash
# Proof for S3: the fleet setup, under the harness's sandbox, accounting, scoring and fairness rules.
#
#   scripts/proof/m5-s3.sh                     everything, including real agents, gated on usage
#   M5S3_SKIP_REAL=1 scripts/proof/m5-s3.sh    zero tokens: stops after the sandbox check
#   M5S3_ONLY_REAL=1 scripts/proof/m5-s3.sh    just the real sessions and the comparison
#
# Every step asserts; any mismatch exits non-zero. Run outputs stay under .work/bench/proof-s3-*; the real
# runs' run.json, summaries and fleet logs are saved to docs/proof/m5-s3-real/, checked for tokens first.
set -euo pipefail
echo 500 > /proc/self/oom_score_adj 2>/dev/null || true  # under memory pressure the kernel kills this proof, not a session
cd "$(git rev-parse --show-toplevel)"
export DOCKER_CONTEXT=rootless
GATE=85

stamp=$(date -u +%Y%m%dT%H%M%SZ)
work=$PWD/.work/bench/proof-s3-$stamp
mkdir -p "$work" docs/proof
transcript=docs/proof/m5-s3-transcript.txt
[[ ${M5S3_SKIP_REAL:-0} == 1 ]] && transcript=docs/proof/m5-s3-fake-transcript.txt
[[ ${M5S3_ONLY_REAL:-0} == 1 ]] && transcript=docs/proof/m5-s3-real-transcript.txt
exec > >(tee "$transcript") 2>&1

# Exclusive leases: its S3 runs assert turns taken on a held file and an agent blocked on a dead holder's lease
# (fleet init writes lease_mode shared since 0.1.0; the flag only changes S3).
run() { uv run bench/harness/run.py --lease-mode exclusive "$@"; }
assert() { python3 bench/harness/proof_assert.py "$@"; }
section() { printf '\n===== %s =====\n' "$*"; }
die() { echo "PROOF FAILED: $*"; exit 1; }
secret_check() { # dirs...: no login token anywhere. Each run has already scanned for its own fleet tokens.
  if grep -rlE 'sk-ant-[A-Za-z0-9]' --exclude-dir=ws --exclude-dir=trunk.git --exclude-dir=landing --exclude-dir=score --exclude-dir=cache --exclude-dir=fleet-repo "$@"; then
    die "a token appears in the outputs above"
  fi
  echo "no token in: $*"
}

section "m5 S3 proof $stamp"
echo "harness commit base: $(git rev-parse HEAD); load: $(uptime); cores: $(nproc)"
python3 -m unittest discover -s bench/harness -p 'test_*.py' 2>&1 | tail -3
docker image inspect fleet-bench-agent:dev fleet-bench-proxy:dev fleet-verifier:dev fleet-verifier-deps:dev >/dev/null \
  || die "build the images first: see bench/README.md and verifier/README.md"

if [[ ${M5S3_ONLY_REAL:-0} != 1 ]]; then
  section "1. fake agent: S3, all 8 tasks, 4 agents"
  run --setup S3 --fake-agent --out "$work/fake-S3"
  assert S3 "$work/fake-S3" || die "S3"

  section "2a. out of lease: the Edit tool is denied, a shell edit is refused at land_submit, the lease is extended, it lands"
  run --setup S3 --fake-agent --agents 2 --tasks proxy-isatty,progress-disabled --fake-plan '{"proxy-isatty":"outlease"}' \
    --fake-own-suite "" --out "$work/fake-outlease"
  assert S3-outlease "$work/fake-outlease" || die "out of lease"

  section "2b. a change that keeps failing: rejected after two attempts each time, counted, stops at its budget"
  run --setup S3 --fake-agent --agents 2 --tasks panel-title-bg,proxy-isatty --fake-plan '{"panel-title-bg":"hopeless"}' \
    --fake-own-suite "" --max-fix-rounds 1 --out "$work/fake-hopeless"
  assert S3-hopeless "$work/fake-hopeless" || die "hopeless"

  section "2c. an agent dies holding a lease: the harness releases it and the other gets the path promptly"
  rc=0
  run --setup S3 --fake-agent --agents 2 --tasks tty-interactive,print-empty-end --fake-plan '{"tty-interactive":"diehold","print-empty-end":"good"}' \
    --fake-own-suite "" --out "$work/fake-diehold" || rc=$?
  [[ $rc == 0 ]] || die "an agent dying must not fail the run (exit $rc)"
  assert S3-diehold "$work/fake-diehold" || die "diehold"

  section "2d. a job parks for a human: no human here, so it is rejected automatically and counted"
  run --setup S3 --fake-agent --agents 1 --tasks live-empty --fake-plan '{"live-empty":"parked"}' --fake-own-suite "" --out "$work/fake-parked"
  assert S3-parked "$work/fake-parked" || die "parked"

  section "2e. a session ends without landing: it is resumed through the same budget"
  run --setup S3 --fake-agent --agents 1 --tasks progress-disabled --fake-plan '{"progress-disabled":"nosubmit"}' --fake-own-suite "" --out "$work/fake-nosubmit"
  assert S3-nosubmit "$work/fake-nosubmit" || die "nosubmit"

  section "2f. a fix made as a new commit: the landing is one commit, and the broken commit is not in history"
  run --setup S3 --fake-agent --agents 1 --tasks panel-title-bg --fake-plan '{"panel-title-bg":"recommit"}' --fake-own-suite "" --out "$work/fake-recommit"
  assert S3-recommit "$work/fake-recommit" || die "recommit"

  section "3. the S3 container: egress allowlist, token, socket, no push to trunk, no Rich"
  python3 bench/harness/check_s3.py "$work/sandbox" || die "S3 sandbox"

  section "the report renders fake runs side by side"
  run report "$work/fake-S3" "$work/fake-S3" | tail -25
  secret_check "$work"
fi

if [[ ${M5S3_SKIP_REAL:-0} == 1 ]]; then
  section "real runs skipped (M5S3_SKIP_REAL=1)"
  echo "M5 S3 FAKE-AGENT PROOF PASSED; transcript at $transcript"
  exit 0
fi

section "4. real agents, gated on usage before each run"
real=docs/proof/m5-s3-real
mkdir -p "$real"
usage_gate() { # usage endpoint errors are not an answer: only exit 1 means over the gate
  local i rc
  for ((i = 0; i < 12; i++)); do
    rc=0; tools/claude-usage.sh --gate "$GATE" || rc=$?
    case $rc in
      0) return 0 ;;
      1) die "the 5-hour window is at or above $GATE%" ;;
      *) sleep 60 ;;
    esac
  done
  die "could not read the usage endpoint"
}
save() {
  mkdir -p "$real/$1"
  cp "$work/$1/run.json" "$work/$1/summary.md" "$work/$1/CLAUDE.md.used" "$work/$1/fleet-events.json" "$work/$1/fleet-jobs.json" "$real/$1/"
}
real_run() { # name, expectation, args...
  local name=$1 expect=$2; shift 2
  section "real: $name"
  usage_gate
  rc=0; run "$@" --usage-gate "$GATE" --out "$work/$name" || rc=$?
  tools/claude-usage.sh || true
  [[ -f $work/$name/run.json ]] || die "$name wrote no run.json (exit $rc)"
  assert "$expect" "$work/$name" || die "$name"
  [[ $rc == 0 ]] || die "$name exited $rc"
  save "$name"
}

section "real: one session: the edit hook under the harness's permission mode"
usage_gate
python3 bench/harness/check_s3.py "$work/hook-probe" --real-hook || die "the real hook probe"
tools/claude-usage.sh || true

real_run real-S3-2x2 real-S3-2 --setup S3 --agents 2 --tasks tty-interactive,print-empty-end
real_run real-S3-4x4 real-S3-4 --setup S3 --agents 4 --tasks tty-interactive,print-empty-end,softwrap-style,proxy-isatty

section "5. the comparison renders, next to the S0 and S2 smoke runs"
echo "THESE NUMBERS ARE NOT A RESULT: different days, loads and run counts. This shows the table and the paired"
echo "differences render on real runs. S3 has two runs here, of different shapes, so its interval means nothing."
smoke=docs/proof/m5-real-smoke
run report "$smoke/real-S0-2tasks" "$smoke/real-S2-2x2" "$work/real-S3-2x2" "$work/real-S3-4x4" | tee "$real/table.txt"

section "6. no token anywhere"
secret_check "$work" "$transcript" "$real"

section "result"
echo "M5 S3 PROOF PASSED; transcript at $transcript, real runs under $real"
