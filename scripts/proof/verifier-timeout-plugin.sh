#!/usr/bin/env bash
# Proof: a repo that ships pytest-timeout (fastmcp: --timeout=30, xdist -n 2) keeps its own limit, and the verifier's
# per-test limit works beside it. Same real container as scripts/proof/verifier-timeout.sh. Needs that script's image.
# A candidate adds one test that sleeps 600 s; it fails on trunk and on the candidate, so the checker reports it by name.
#   verifier limit 10 s (< repo's 30 s) -> "fleet_verifier: test exceeded 10s"
#   verifier limit 120 s (> repo's 30)  -> pytest-timeout's own "Timeout >30.0s"; the verifier's never fires
# Transcript: docs/proof/verifier-timeout/transcript-with-pytest-timeout.txt
set -euo pipefail
echo 500 > /proc/self/oom_score_adj 2>/dev/null || true
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"; OUTD="$ROOT/docs/proof/verifier-timeout"
if [ -z "${FLEET_PROOF_INNER:-}" ]; then
  mkdir -p "$OUTD"; FLEET_PROOF_INNER=1 "$0" "$@" 2>&1 | tee "$OUTD/transcript-with-pytest-timeout.txt"; exit "${PIPESTATUS[0]}"
fi
W="$ROOT/.work/verifier-timeout-fastmcp"; IMG=fleet-verifier:repo-timeout
DEPS="$(ls -d "$ROOT"/.work/bench/cache/verifier-deps-fastmcp-[0-9a-f]*/*/ | head -1)"
fail() { echo "FAIL: $*" >&2; exit 1; }
assert() { jq -e "$2" "$3" >/dev/null || { echo "ASSERTION FAILED: $1"; jq -c 'del(.baseline,.evidence)' "$3" | cut -c1-1200; exit 1; }; echo "  ok: $1"; }
[ -f "$DEPS/pytest_timeout.py" ] || fail "fastmcp /deps has no pytest_timeout"
rm -rf "$W"; mkdir -p "$W/trunk" "$W/work"; cp -a "$ROOT/.work/bench/cache/trunk-fastmcp/." "$W/trunk/"; rm -rf "$W/trunk/.git"
cp -a "$W/trunk" "$W/cand"
cat > "$W/cand/tests/utilities/test_fleet_hang_probe.py" <<'PY'
import time


def test_sleeps_forever():
    time.sleep(600)
    assert time.monotonic() > 0


def test_after_it():
    assert sorted([3, 1, 2]) == [1, 2, 3]
PY
chmod -R a+rX "$W/trunk" "$W/cand"; chmod 777 "$W/work"
for per in 10 120; do
  echo "{\"test_paths\": [\"tests/utilities\"], \"timeout_seconds\": 600, \"per_test_timeout_seconds\": $per, \"baseline\": null}" > "$W/spec.json"; chmod a+r "$W/spec.json"
  echo; echo "=== verifier per_test_timeout_seconds=$per beside the repo's --timeout=30 (pytest-timeout $(ls "$DEPS" | grep -o 'pytest_timeout-[0-9.]*'))"
  t0=$(date +%s)
  docker run --rm --pull never --oom-score-adj=500 --network none --read-only --tmpfs /tmp:rw,exec --tmpfs /work:rw,exec,size=2g \
    --cpus 2 --memory 3g --pids-limit 1024 --init --user 0:0 --cap-drop ALL --cap-add SETUID --cap-add SETGID --cap-add KILL --security-opt no-new-privileges -v "$W/trunk:/trunk:ro" -v "$W/cand:/cand:ro" -v "$DEPS:/deps:ro" -v "$W/spec.json:/spec.json:ro" \
    "$IMG" check >"$OUTD/plugin-$per.json" 2>"$W/err-$per" || fail "checker exited non-zero"
  echo "$(( $(date +%s) - t0 ))s wall"; jq -c '{verdict, reasons: [.reasons[] | {code, tests}], timings}' "$OUTD/plugin-$per.json" | cut -c1-600
  assert "ends well under the 600 s whole limit, with a verdict" '.verdict=="fail" and .timings.total_seconds < 300' "$OUTD/plugin-$per.json"
  assert "the sleeping test is named, test_after_it ran on" '(.reasons[] | select(.code=="new_test_fails_on_candidate") | .tests) == ["tests/utilities/test_fleet_hang_probe.py::test_sleeps_forever"]' "$OUTD/plugin-$per.json"
  if [ "$per" = 10 ]; then
    assert "message is the verifier's" '.evidence.fail_to_pass[] | select(.test|endswith("test_sleeps_forever")) | .messages | to_entries[0].value | test("fleet_verifier: test exceeded 10s")' "$OUTD/plugin-$per.json"
  else
    assert "message is pytest-timeout's, not the verifier's" '.evidence.fail_to_pass[] | select(.test|endswith("test_sleeps_forever")) | .messages | to_entries[0].value | (test("Timeout") and (test("fleet_verifier") | not))' "$OUTD/plugin-$per.json"
  fi
done
echo "== done"
