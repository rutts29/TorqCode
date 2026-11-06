#!/usr/bin/env bash
# Proof for the benchmark harness and the baseline setups (S0, S1, S2, S4).
#
#   scripts/proof/m5-baselines.sh                  everything, including three small real runs
#   M5_SKIP_REAL=1 scripts/proof/m5-baselines.sh   zero tokens: stops after the fake-agent runs
#
# Builds the images, asserts no Rich copy and the egress allowlist on real containers, runs every
# setup end to end over all 8 tasks with the fake agent and asserts the scorer's results, exercises
# the failure paths, then (gated on usage) runs real agents. Every step asserts; any mismatch exits
# non-zero. Run outputs stay under .work/bench/proof-*; the real runs' run.json and summaries are saved to
# docs/proof/m5-real-smoke/.
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
export DOCKER_CONTEXT=rootless

stamp=$(date -u +%Y%m%dT%H%M%SZ)
work=$PWD/.work/bench/proof-$stamp
mkdir -p "$work" docs/proof
transcript=docs/proof/m5-transcript.txt
[[ ${M5_SKIP_REAL:-0} == 1 ]] && transcript=$work/transcript.txt
exec > >(tee "$transcript") 2>&1

run() { uv run bench/harness/run.py "$@"; }
assert() { python3 bench/harness/proof_assert.py "$@"; }
section() { printf '\n===== %s =====\n' "$*"; }
die() { echo "PROOF FAILED: $*"; exit 1; }

section "m5 proof $stamp"
echo "harness commit base: $(git rev-parse HEAD); load: $(uptime); cores: $(nproc)"
git status --short -- bench scripts/proof | sed 's/^/  /'
python3 -m unittest discover -s bench/harness -p 'test_*.py' 2>&1 | tail -3

section "1. images, and no copy of Rich inside"
docker build -q -f bench/agent-image/Dockerfile -t fleet-bench-agent:dev bench/
docker build -q -t fleet-bench-proxy:dev bench/agent-image/proxy/
docker run --rm fleet-bench-agent:dev python /opt/bench/scan_rich.py / || die "the agent image contains Rich"
docker run --rm fleet-bench-agent:dev sh -c '
  python --version; git --version; black --version; python -m pytest --version
  if python -c "import rich" 2>/dev/null; then exit 1; fi; echo "import rich: fails, as it must"' || die "image contents"

section "1b. the scanner can fail (negative controls)"
base=$(awk '/^FROM python/ {print $2; exit}' bench/agent-image/Dockerfile)
if docker run --rm -i -v "$PWD/bench/agent-image/scan_rich.py:/scan.py:ro" "$base" python /scan.py / >"$work/base-scan.txt"; then
  die "scanner passed the unmodified base image, which ships pip's vendored Rich"
fi
tail -3 "$work/base-scan.txt"
grep -q 'ensurepip/_bundled/pip-.*whl!pip/_vendor/rich/console.py' "$work/base-scan.txt" || die "scanner missed Rich inside the bundled wheel"
planted=$work/planted; mkdir -p "$planted/rich"; : >"$planted/rich/console.py"
python3 -c 'import sys,zipfile; zipfile.ZipFile(sys.argv[1],"w").writestr("x/rich/prompt.py","")' "$planted/a.zip"
if python3 bench/agent-image/scan_rich.py "$planted" >"$work/planted-scan.txt"; then die "scanner missed planted copies"; fi
cat "$work/planted-scan.txt"

section "2. sandbox: mounts, egress allowlist, pinned binary"
python3 bench/harness/check_sandbox.py "$work/sandbox" || die "sandbox check"

section "3. fake agent: S0, all 8 tasks"
run --setup S0 --fake-agent --out "$work/fake-S0"
assert S0 "$work/fake-S0" || die "S0"

section "4. fake agent: S2, all 8 tasks, 4 agents"
run --setup S2 --fake-agent --out "$work/fake-S2"
assert S2 "$work/fake-S2" || die "S2"

section "5. fake agent: S4, all 8 tasks, 4 agents"
run --setup S4 --fake-agent --out "$work/fake-S4"
assert S4 "$work/fake-S4" || die "S4"

section "6. fake agent: S1, all 8 tasks, 4 agents, one checkout"
run --setup S1 --fake-agent --out "$work/fake-S1"
assert S1 "$work/fake-S1" || die "S1"

section "7. failure paths"
run --setup S2 --fake-agent --agents 2 --tasks proxy-isatty,panel-title-bg --fake-plan '{"panel-title-bg":"hopeless"}' \
  --max-fix-rounds 2 --out "$work/fake-hopeless"
assert hopeless "$work/fake-hopeless" || die "retry budget"
rc=0
run --setup S0 --fake-agent --tasks progress-disabled,proxy-isatty --fake-plan '{"progress-disabled":"hang"}' \
  --fake-own-suite "" --task-timeout 8 --out "$work/fake-hang" || rc=$?
[[ $rc == 0 ]] || die "a timed-out agent must not fail the run (exit $rc)"
assert hang "$work/fake-hang" || die "agent timeout"
run --setup S2 --fake-agent --tasks live-empty,progress-disabled,proxy-isatty,prompt-case --union-changelog --out "$work/fake-union"
assert union "$work/fake-union" || die "union changelog"

echo "--- S3 is a stub that says so"
rc=0; run --setup S3 --fake-agent --out "$work/fake-S3" >"$work/s3.txt" 2>&1 || rc=$?
tail -1 "$work/s3.txt"
[[ $rc == 2 ]] && grep -q 'not wired yet' "$work/s3.txt" || die "S3 stub: exit $rc"

echo "--- a token about to expire is refused, with instructions, before anything starts"
python3 -c 'import json,sys,time; json.dump({"claudeAiOauth":{"accessToken":"not-a-real-token","expiresAt":int((time.time()+60)*1000)}},open(sys.argv[1],"w"))' "$work/short.json"
rc=0; CLAUDE_CREDENTIALS=$work/short.json run --setup S0 --tasks proxy-isatty --out "$work/refused" >"$work/refused.txt" 2>&1 || rc=$?
cat "$work/refused.txt"
[[ $rc == 3 ]] && grep -q 'Containers are not allowed to refresh' "$work/refused.txt" || die "token refusal: exit $rc"
if grep -q not-a-real-token "$work/refused.txt"; then die "the refusal printed the token"; fi

section "8. comparison table, fake agent"
run report "$work"/fake-S0 "$work"/fake-S2 "$work"/fake-S4 "$work"/fake-S1 | tee "$work/fake-table.txt"

secret_check() { # dirs...
  if grep -rlE 'sk-ant-[A-Za-z0-9]' --exclude-dir=ws --exclude-dir=trunk.git --exclude-dir=landing --exclude-dir=score "$@"; then
    die "a token appears in the outputs above"
  fi
  echo "no token in: $*"
}
secret_check "$work"

if [[ ${M5_SKIP_REAL:-0} == 1 ]]; then
  section "real runs skipped (M5_SKIP_REAL=1)"
  echo "M5 FAKE-AGENT PROOF PASSED; transcript at $transcript"
  exit 0
fi

section "9. real agents, gated on usage"
real=docs/proof/m5-real-smoke
mkdir -p "$real"
save() { mkdir -p "$real/$1"; cp "$work/$1/run.json" "$work/$1/summary.md" "$real/$1/"; cp "$work/$1/CLAUDE.md.used" "$real/$1/CLAUDE.md.used"; }
blocked() { python3 -c 'import json,sys; e=json.load(open(sys.argv[1]))["egress"]; print("egress: allowed", e["allowed_tunnels_by_host"], "blocked", e["blocked_total"], sorted({b["target"] for b in e["blocked"]}))' "$work/$1/run.json"; }
real_run() { # name, expectation, args... (the harness itself refuses to start at or above the 90% gate)
  local name=$1 expect=$2; shift 2
  section "real: $name"
  tools/claude-usage.sh || true
  run "$@" --out "$work/$name"
  tools/claude-usage.sh || true
  blocked "$name"
  assert "$expect" "$work/$name" || die "$name"
  save "$name"
}
real_run real-smoke real-smoke --setup S0 --tasks proxy-isatty --probe-resume
real_run real-S0-2tasks real-S0 --setup S0 --tasks tty-interactive,print-empty-end
real_run real-S2-2x2 real-S2 --setup S2 --agents 2 --tasks tty-interactive,print-empty-end

section "10. comparison table, real agents"
run report "$work"/real-smoke "$work"/real-S0-2tasks "$work"/real-S2-2x2 | tee "$real/table.txt"

section "11. no token anywhere"
secret_check "$work" docs/proof/m5-transcript.txt "$real"

section "result"
echo "M5 PROOF PASSED; transcript at $transcript, real runs under $real"
