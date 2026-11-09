#!/usr/bin/env bash
# Proof: the verifier's own per-test wall limit and a timeout verdict that names the running test.
# Real container (no network, read-only mounts, as internal/verify runs it) on the real candidate of the 2026-11-08
# pilot: dspy `stream-cancel`, S3 rerun, commit 6c3e0fa3 on its parent 592ca1b (both kept in that run's trunk.git).
# Run against trunk source, the candidate's own tests/streaming/test_cancel.py waits for a cancel trunk cannot deliver.
#   BEFORE: the previous image (fleet-verifier:repo) -> `timeout: check exceeded timeout_seconds`, no test named
#   AFTER : per-test limit off, whole limit 240 s     -> the timeout names the test(s) running at that moment
#   AFTER : the new image, default limits             -> the hanging tests fail by name; the check ends in minutes, not at 900 s
# Needs the images fleet-verifier:repo (old code, for BEFORE) and fleet-bench-base:dev, and the dspy /deps and trunk
# under .work/bench/cache. Transcript: docs/proof/verifier-timeout/transcript.txt
set -euo pipefail
echo 500 > /proc/self/oom_score_adj 2>/dev/null || true
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
OUTD="$ROOT/docs/proof/verifier-timeout"
if [ -z "${FLEET_PROOF_INNER:-}" ]; then
  mkdir -p "$OUTD"
  FLEET_PROOF_INNER=1 "$0" "$@" 2>&1 | tee "$OUTD/transcript.txt"
  exit "${PIPESTATUS[0]}"
fi
W="$ROOT/.work/verifier-timeout"; TG="$ROOT/.work/bench/pilot/dspy/S3-rerun/fleet-repo/.fleet/trunk.git"; NEW=fleet-verifier:repo-timeout; OLD="${FLEET_OLD_IMAGE:-fleet-verifier:repo}"
DEPS="$(ls -d "$ROOT"/.work/bench/cache/verifier-deps-dspy-*/*/ | head -1)"
step() { printf '\n=== %s\n' "$*"; }
fail() { echo "FAIL: $*" >&2; exit 1; }
assert() { jq -e "$2" "$3" >/dev/null || { echo "ASSERTION FAILED: $1"; jq -c 'del(.baseline,.evidence)' "$3" | cut -c1-1500; exit 1; }; echo "  ok: $1"; }
command -v jq docker >/dev/null || fail "needs jq and docker"

step "build the new checker image (old image $OLD left alone)"
docker build -q -f "$ROOT/verifier/repo/Dockerfile" -t "$NEW" "$ROOT/verifier" >/dev/null
echo "new: $(docker image inspect "$NEW" --format '{{.Id}}')  old: $(docker image inspect "$OLD" --format '{{.Id}}')"
[ "$(docker image inspect "$NEW" --format '{{.Id}}')" != "$(docker image inspect "$OLD" --format '{{.Id}}')" ] || fail "old and new image are the same: BEFORE would prove nothing"
[ "$(docker run --rm --entrypoint grep "$OLD" -c PerTestTimeout /fleet/fleet_verifier/plugin.py || true)" = 0 ] || fail "the old image already has the per-test limit"
echo "  ok: the old image has no per-test limit, the new one does: $(docker run --rm --entrypoint grep "$NEW" -c PerTestTimeout /fleet/fleet_verifier/plugin.py || true) mentions"

step "dspy stream-cancel: trunk 592ca1b, candidate 6c3e0fa3 (from the pilot run's trunk.git)"
rm -rf "$W/trunk" "$W/cand"; mkdir -p "$W/trunk" "$W/cand" "$W/work"; chmod 777 "$W/work"
git --git-dir="$TG" archive 592ca1b | tar -x -C "$W/trunk"
git --git-dir="$TG" archive 6c3e0fa39f77573e3a6ade1ff103f42dc0c6a74b | tar -x -C "$W/cand"
chmod -R a+rX "$W/trunk" "$W/cand"
git --git-dir="$TG" diff --stat 592ca1b 6c3e0fa | tail -4
run() { # run <name> <image> <timeout_seconds> <per_test_timeout_seconds|-> ; writes $OUTD/<name>.json, prints elapsed
  local name="$1" img="$2" total="$3" per="$4" t0 t1
  python3 - "$W/spec.json" "$total" "$per" <<'PY'
import json, sys
spec = {"test_paths": ["tests/streaming"], "timeout_seconds": int(sys.argv[2]), "baseline": None}
if sys.argv[3] != "-":
    spec["per_test_timeout_seconds"] = int(sys.argv[3])
json.dump(spec, open(sys.argv[1], "w"))
PY
  chmod a+r "$W/spec.json"
  t0=$(date +%s)
  docker run --rm --pull never --oom-score-adj=500 --network none --read-only --tmpfs /tmp:rw,exec --tmpfs /work:rw,exec,size=2g \
    --cpus 2 --memory 3g --pids-limit 1024 --init --user 0:0 --cap-drop ALL --cap-add SETUID --cap-add SETGID --cap-add KILL --security-opt no-new-privileges \
    -v "$W/trunk:/trunk:ro" -v "$W/cand:/cand:ro" -v "$DEPS:/deps:ro" -v "$W/spec.json:/spec.json:ro" \
    "$img" check >"$OUTD/$name.json" 2>"$W/$name.stderr" || fail "$name: the checker exited non-zero (stderr: $W/$name.stderr)"
  t1=$(date +%s); ELAPSED=$((t1 - t0))
  echo "$name: ${ELAPSED}s wall (image $img, timeout_seconds=$total, per_test_timeout_seconds=$per)"
  jq -c '{verdict, reasons: [.reasons[] | {code, message, tests}], timings}' "$OUTD/$name.json" | cut -c1-900
}

step "BEFORE: old image, whole limit 240 s (the pilot used 900 s and hit it eight times)"
run before "$OLD" 240 -
assert "verdict is the nameless timeout" '.verdict=="error" and .reasons[0].code=="timeout" and .reasons[0].message=="check exceeded timeout_seconds" and (.reasons[0].tests // [] | length)==0' "$OUTD/before.json"

step "AFTER, whole limit only: per-test limit off, whole limit 240 s: the timeout names what was running"
run after-named-timeout "$NEW" 240 0
assert "timeout verdict names at least one running test" '.verdict=="error" and .reasons[0].code=="timeout" and (.reasons[0].tests | length) >= 1 and (.reasons[0].message | test("still running at (23|24)[0-9] s"))' "$OUTD/after-named-timeout.json"
assert "the named tests are the candidate's new tests" '[.reasons[0].tests[] | startswith("tests/streaming/test_cancel.py::")] | all' "$OUTD/after-named-timeout.json"

step "AFTER, default limits (120 s per test, 900 s whole): the hanging tests fail by name and the check finishes"
run after "$NEW" 900 -
assert "the check ended, with a verdict, before the whole limit" '.verdict != "error" and .timings.total_seconds < 800' "$OUTD/after.json"
assert "new tests failed on trunk" '[.evidence.fail_to_pass[] | select(.fails_on_trunk)] | length > 0' "$OUTD/after.json"
cp "$W/after.stderr" "$OUTD/after.stderr.txt"
hung=$(grep -c "fleet_verifier: test exceeded 120s" "$OUTD/after.stderr.txt" || true)
echo "  tests stopped by the per-test limit in the runs (stderr count, incl. tracebacks): $hung"
[ "$hung" -ge 1 ] || fail "no test hit the per-test limit: this candidate did not reproduce the hang"
echo "  ok: the per-test limit fired"
jq -c '{verdict, reasons: [.reasons[].code], fail_to_pass_tests: (.evidence.fail_to_pass | length), timings}' "$OUTD/after.json"
echo "== done"
