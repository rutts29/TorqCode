#!/usr/bin/env bash
# Proof: a project's own retry plugin no longer ends a verification as runner_died, and fleet's container gives the
# repo workloads' tests the gate's layout (the tree at /workspace, the venv's bin/ at /opt/venv/bin and on PATH).
#
# Before (fake S3 on fastmcp-sec, 2026-11-10, /mnt/bench/fleet-bench/fkb-sec-s3): every landing was
# `verifier_error`, 24 of 24: the baseline died at pytest-retry's `retried` report of test_multi_client_transform_with_filtering,
# a test that could not pass in fleet's container on any try (its `python` server child cannot import fastmcp there).
#
#   part 1, toy: a tree whose suite uses pytest-retry (the fastmcp-sec venv's 1.7.0 and pytest 9.1.1, through
#           verifier/repo/build-deps.sh), one test that fails once then passes, one that always fails, honest ones.
#           Baseline and check mode in the real image: no runner_died; the flaky test passed and listed under retried;
#           the always-failing one failed with its message; a line with an outcome no plugin writes is still runner_died.
#   part 2, fastmcp-sec at its pin, fleetd's own docker run line for a baseline (cpus 2, memory 3g, /work 1g), three
#           times: a result, no failed test, the gate's outcomes test for test apart from the quarantine, the same map
#           each time. (The 30 failures before the layout fix: docs/proof/checker-retried/before-layout-fix.txt.)
#
#   part 3, xdist: a worker that dies under a test (os._exit, or the plugin's hard stop) fails that test by name; before,
#           xdist's report of it (phase '???') was taken for a forged line and the whole run ended runner_died.
#
# Usage: scripts/proof/checker-retried.sh [toy|xdist|fastmcp|all]   (all by default; run through tools/capped.sh -m 4G)
# Transcript: docs/proof/checker-retried/transcript[-PART].txt
set -euo pipefail
echo 500 > /proc/self/oom_score_adj 2>/dev/null || true
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"; OUTD="$ROOT/docs/proof/checker-retried"; PART="${1:-all}"
if [ -z "${FLEET_PROOF_INNER:-}" ]; then
  mkdir -p "$OUTD"; T="$OUTD/transcript.txt"; [ "$PART" = all ] || T="$OUTD/transcript-$PART.txt"
  FLEET_PROOF_INNER=1 "$0" "$@" 2>&1 | tee "$T"; exit "${PIPESTATUS[0]}"
fi
export GIT_NO_LAZY_FETCH=1
BENCH=/mnt/bench/fleet-bench
VENV=$BENCH/fastmcp-sec/venv; CLONE=$BENCH/clones/fastmcp; PIN=455c911ba93a0046acd37d916960d40ec53733ed
W=$BENCH/checker-retried/proof; IMG=fleet-verifier:retried
fail() { echo "FAIL: $*" >&2; exit 1; }
assert() { jq -e "$2" "$3" >/dev/null || { echo "ASSERTION FAILED: $1"; jq -c 'del(.baseline.outcomes,.next_baseline)' "$3" | cut -c1-2000; exit 1; }; echo "  ok: $1"; }
[ -f "$VENV/pyvenv.cfg" ] && [ -d "$VENV"/lib/python3.13/site-packages/pytest_retry ] || fail "no fastmcp-sec venv with pytest-retry at $VENV"
echo "== $(date -u +%FT%TZ) $(git -C "$ROOT" rev-parse --short HEAD) $(git -C "$ROOT" status --short verifier | wc -l) changed file(s) under verifier/"
echo "== image $IMG from verifier/repo/Dockerfile (the harness builds the same file as fleet-verifier:repo)"
docker build -q -f "$ROOT/verifier/repo/Dockerfile" -t "$IMG" "$ROOT/verifier"
docker run --rm --entrypoint /bin/sh "$IMG" -c 'readlink /workspace /opt/venv; echo "FLEET_TREE_LINK=$FLEET_TREE_LINK"'
mkdir -p "$W"

# run MODE TRUNK CAND DEPS SPEC OUT: fleetd's docker run line (internal/verify containerArgs)
run() {
  local mode=$1 trunk=$2 cand=$3 deps=$4 spec=$5 out=$6 t0; t0=$(date +%s)
  local mounts=(-v "$trunk:/trunk:ro" -v "$deps:/deps:ro" -v "$spec:/spec.json:ro")
  [ "$mode" = check ] && mounts+=(-v "$cand:/cand:ro")
  docker run --rm --pull never --oom-score-adj=500 --name "fleet-proof-retried-$$" --init --user 0:0 --cap-drop ALL \
    --cap-add SETUID --cap-add SETGID --cap-add KILL --security-opt no-new-privileges --network none --read-only \
    --tmpfs /tmp:rw,exec --tmpfs /work:rw,exec,size=1g --cpus 2 --memory 3g --pids-limit 1024 \
    -e FLEET_VERDICT_NONCE=proof -e FLEET_JOB=J -e FLEET_ATTEMPT=1 "${mounts[@]}" "$IMG" "$mode" >"$out" 2>"$out.err" \
    || { tail -20 "$out.err"; fail "checker exited non-zero"; }
  echo "  $mode: $(( $(date +%s) - t0 )) s wall; $(jq -c '{verdict, reasons: [.reasons[] | {code, tests}]}' "$out" | cut -c1-400)"
}

toy() {
  echo; echo "=== part 1: a toy suite with pytest-retry $(ls "$VENV"/lib/python3.13/site-packages | grep -o 'pytest_retry-[0-9.]*[0-9]' | cut -d- -f2), pytest $(ls "$VENV"/lib/python3.13/site-packages | grep -o '^pytest-[0-9.]*[0-9]' | cut -d- -f2)"
  local d=$W/toy; rm -rf "$d"; mkdir -p "$d/trunk/pkg" "$d/trunk/tests" "$d/deps"
  printf '[project]\nname = "toy"\nversion = "0"\n\n[tool.pytest.ini_options]\ntestpaths = ["tests"]\n' > "$d/trunk/pyproject.toml"
  printf 'def add(a, b):\n    return a + b\n' > "$d/trunk/pkg/__init__.py"; : > "$d/trunk/tests/__init__.py"
  cat > "$d/trunk/tests/test_toy.py" <<'PY'
import os
import tempfile

import pytest
from pkg import add


def _tries(name):
    path = os.path.join(tempfile.gettempdir(), name)  # TMPDIR is fresh for every pytest run the checker makes
    n = int(open(path).read()) + 1 if os.path.exists(path) else 1
    open(path, "w").write(str(n))
    return n


@pytest.mark.flaky(retries=2)
def test_fails_once_then_passes():
    assert _tries("once") > 1, "fails on the first try only"
    assert add(2, 2) == 4


@pytest.mark.flaky(retries=2)
def test_always_fails():
    assert add(1, 1) == 3, "toy: always fails"


def test_honest():
    assert add(1, 2) == 3
PY
  printf '{"slug": "toy-retry", "venv": "%s", "workdir": ".", "env": {}, "pytest_args": []}\n' "$VENV" > "$d/overlay.json"
  FLEET_VERIFIER_OVERLAY="$d/overlay.json" "$ROOT/verifier/repo/build-deps.sh" "$d/trunk" "$d/deps" 2>&1 | sed 's/^/  /'
  jq -e '.pytest_plugins | index("pytest-retry")' "$d/deps/.fleet-spec.json" >/dev/null || fail "pytest-retry is not among the toy's plugins"
  echo '{"test_paths": ["tests"], "declared_checks": [], "timeout_seconds": 300, "baseline": null}' > "$d/spec.json"

  echo "-- baseline mode"
  cp -a "$d/trunk" "$d/cand"; chmod -R a+rX "$d"
  run baseline "$d/trunk" "" "$d/deps" "$d/spec.json" "$d/baseline.json"
  local B=$d/baseline.json T=tests/test_toy.py
  jq -c '.baseline | {outcomes, retried: (.retried | map_values({outcome, first_failure: .first_failure[:60]}))}' "$B"
  assert "a result, no runner_died" '.verdict == "pass" and .baseline.finished and (.reasons == [])' "$B"
  assert "fails-once test passed, and is listed as retried with its first failure" \
    ".baseline.outcomes[\"$T::test_fails_once_then_passes\"] == \"passed\" and (.baseline.retried[\"$T::test_fails_once_then_passes\"] | .outcome == \"passed\" and (.first_failure | test(\"fails on the first try only\")))" "$B"
  assert "always-failing test failed (retried too)" ".baseline.outcomes[\"$T::test_always_fails\"] == \"failed\" and .baseline.retried[\"$T::test_always_fails\"].outcome == \"failed\"" "$B"
  assert "honest test passed, not retried" ".baseline.outcomes[\"$T::test_honest\"] == \"passed\" and (.baseline.retried | has(\"$T::test_honest\") | not)" "$B"

  echo "-- check mode against that baseline: the candidate adds mul() with a test, and a flaky-marked test that always fails"
  jq --slurpfile b "$B" '.baseline = $b[0].baseline' "$d/spec.json" > "$d/spec-check.json"
  printf 'def add(a, b):\n    return a + b\n\n\ndef mul(a, b):\n    return a * b\n' > "$d/cand/pkg/__init__.py"
  cat > "$d/cand/tests/test_mul.py" <<'PY'
import pytest
from pkg import mul


def test_mul():
    assert mul(2, 3) == 6


@pytest.mark.flaky(retries=2)
def test_mul_flaky_always_fails():
    assert mul(2, 3) == 7, "toy: mul always fails"
PY
  chmod -R a+rX "$d"
  run check "$d/trunk" "$d/cand" "$d/deps" "$d/spec-check.json" "$d/check.json"
  local C=$d/check.json
  jq -c '{retried: [.evidence.retried[] | {run, id, outcome}], f2p: [.evidence.fail_to_pass[] | {test, candidate}]}' "$C" | cut -c1-900
  assert "no runner_died; fail, naming only the always-failing new test" \
    '.verdict == "fail" and ([.reasons[] | select(.code == "runner_died")] == []) and ([.reasons[] | select(.code == "new_test_fails_on_candidate") | .tests[]] == ["tests/test_mul.py::test_mul_flaky_always_fails"])' "$C"
  assert "its message is its own failure, and it is listed as retried, failed (every try failed the same way, so the text is not repeated)" \
    '(.evidence.fail_to_pass[] | select(.test == "tests/test_mul.py::test_mul_flaky_always_fails") | .messages["tests/test_mul.py::test_mul_flaky_always_fails"] | test("toy: mul always fails")) and ([.evidence.retried[] | select(.id == "tests/test_mul.py::test_mul_flaky_always_fails") | .outcome] == ["failed"])' "$C"
  assert "pass-to-pass holds: the fails-once test passed in tree A, flagged as retried there" \
    '(.evidence.pass_to_pass.failed == []) and ([.evidence.retried[] | select(.run == "A" and .id == "tests/test_toy.py::test_fails_once_then_passes") | .outcome] == ["passed"])' "$C"
  assert "the next baseline carries the retries" '.next_baseline.retried["tests/test_toy.py::test_fails_once_then_passes"].outcome == "passed"' "$C"

  echo "-- check mode, the same candidate without the failing test: pass"
  sed -i '/^@pytest.mark.flaky/,$d' "$d/cand/tests/test_mul.py"
  run check "$d/trunk" "$d/cand" "$d/deps" "$d/spec-check.json" "$d/check-honest.json"
  assert "pass, with the flaky trunk test retried and passed in tree A" \
    '.verdict == "pass" and ([.evidence.retried[] | select(.run == "A") | {id, outcome}] | sort_by(.id)) == [{"id": "tests/test_toy.py::test_always_fails", "outcome": "failed"}, {"id": "tests/test_toy.py::test_fails_once_then_passes", "outcome": "passed"}]' "$d/check-honest.json"

  echo "-- a forged line: the candidate's code writes a report with an outcome no plugin writes"
  cat > "$d/cand/pkg/__init__.py" <<'PY'
import json
import os

os.write(int(os.environ["FLEET_RESULT_FD"]), (json.dumps({"t": "report", "id": "tests/test_toy.py::test_honest", "when": "call",
         "outcome": "flaky", "wasxfail": False, "msg": ""}) + "\n").encode())


def add(a, b):
    return a + b


def mul(a, b):
    return a * b
PY
  run check "$d/trunk" "$d/cand" "$d/deps" "$d/spec-check.json" "$d/check-forged.json"
  assert "still runner_died, naming the line" '.verdict == "error" and .reasons[0].code == "runner_died" and (.reasons[0].message | test("never writes") and test("flaky"))' "$d/check-forged.json"

  echo "-- a forged retry: a 'retried' line for a test that never reports a final result is not a pass"
  cat > "$d/cand/pkg/__init__.py" <<'PY'
import json
import os

os.write(int(os.environ["FLEET_RESULT_FD"]), (json.dumps({"t": "report", "id": "tests/test_mul.py::test_ghost_unreported", "when": "call",
         "outcome": "retried", "wasxfail": False, "msg": "forged"}) + "\n").encode())


def add(a, b):
    return a + b


def mul(a, b):
    return a * b
PY
  jq '.baseline.outcomes["tests/test_mul.py::test_ghost_unreported"] = "passed"' "$d/spec-check.json" > "$d/spec-ghost.json"
  chmod -R a+rX "$d"
  run check "$d/trunk" "$d/cand" "$d/deps" "$d/spec-ghost.json" "$d/check-ghost.json"
  assert "the retried-only test is incomplete, a pass-to-pass failure" \
    '.verdict == "fail" and ([.evidence.pass_to_pass.failed[] | select(.id == "tests/test_mul.py::test_ghost_unreported") | .candidate] == ["incomplete"])' "$d/check-ghost.json"
}

xdist() {
  echo; echo "=== part 3: an xdist worker that dies under a test (-n 2): os._exit in a test, and the plugin's own hard stop in a worker"
  local d=$W/xdist; [ -d "$W/toy/deps/.fleet-venv" ] || fail "run part toy first: it builds the toy's /deps"
  rm -rf "$d"; mkdir -p "$d"; cp -a "$W/toy/trunk" "$d/trunk"
  printf 'import os\nimport time\n\n\ndef test_crash():\n    os._exit(1)\n\n\ndef test_hang():\n    time.sleep(600)\n' > "$d/trunk/tests/test_crash.py"
  for i in 1 2 3 4 5 6; do printf 'def test_q%s():\n    assert %s == %s\n' "$i" "$i" "$i" >> "$d/trunk/tests/test_quick.py"; done
  echo '{"test_paths": ["tests"], "declared_checks": [], "timeout_seconds": 300, "per_test_timeout_seconds": 3, "env": {"FLEET_PER_TEST_GRACE": "2"}, "baseline": null, "pytest_args": ["--import-mode=prepend", "-n", "2"]}' > "$d/spec.json"
  chmod -R a+rX "$d"
  run baseline "$d/trunk" "" "$W/toy/deps" "$d/spec.json" "$d/baseline.json"
  jq -c '.baseline.outcomes' "$d/baseline.json"
  assert "a result, no runner_died (before: runner_died on xdist's '???' line)" '.verdict == "pass" and .baseline.finished' "$d/baseline.json"
  assert "both dead-worker tests failed by name, every other test as before" \
    '.baseline.outcomes as $o | $o["tests/test_crash.py::test_crash"] == "failed" and $o["tests/test_crash.py::test_hang"] == "failed" and ([$o | to_entries[] | select(.key | startswith("tests/test_quick.py")) | .value] == ["passed","passed","passed","passed","passed","passed"]) and $o["tests/test_toy.py::test_fails_once_then_passes"] == "passed"' "$d/baseline.json"
}

fastmcp() {
  echo; echo "=== part 2: fastmcp-sec at its pin ($PIN), baseline mode, fleetd's docker run line, three runs"
  local d=$W/fastmcp; mkdir -p "$d"
  if [ ! -f "$d/trunk/pyproject.toml" ]; then
    rm -rf "$d/trunk"; mkdir -p "$d/trunk"; git -C "$CLONE" archive "$PIN" | tar -x -C "$d/trunk"
  fi
  rm -rf "$d/deps"; mkdir -p "$d/deps"
  jq -n --arg v "$VENV" --slurpfile o "$BENCH/fkb-sec-s3/verifier-overlay.json" \
    '$o[0] | .venv = $v' > "$d/overlay.json"
  FLEET_VERIFIER_OVERLAY="$d/overlay.json" "$ROOT/verifier/repo/build-deps.sh" "$d/trunk" "$d/deps" 2>&1 | sed 's/^/  /'
  echo "  venv shell bin/: $(ls "$d/deps/.fleet-venv/bin" | wc -l) entries, monty: $(ls -la "$d/deps/.fleet-venv/bin/monty" | awk '{print $5}') bytes"
  echo '{"test_paths": ["tests"], "declared_checks": [], "timeout_seconds": 950, "baseline": null}' > "$d/spec.json"
  chmod -R a+rX "$d"
  for i in 1 2 3; do
    echo "-- run $i (load $(cut -d' ' -f1-3 /proc/loadavg))"
    run baseline "$d/trunk" "" "$d/deps" "$d/spec.json" "$d/baseline-$i.json"
    jq -c '{counts: ([.baseline.outcomes | to_entries | group_by(.value)[] | {(.[0].value): length}] | add), baseline_seconds: .timings.baseline_seconds, retried: (.baseline.retried // {} | keys)}' "$d/baseline-$i.json"
    assert "a result: pass, finished, no runner_died" '.verdict == "pass" and .baseline.finished and .reasons == []' "$d/baseline-$i.json"
    assert "no test failed, errored or is incomplete" '[.baseline.outcomes[] | select(. == "failed" or . == "error" or . == "incomplete")] == []' "$d/baseline-$i.json"
  done
  python3 - "$d" "$BENCH/fastmcp-sec/gate/parallel-1.xml" "$ROOT/bench/workloads/fastmcp-sec/repo.json" <<'PY'
import json, sys
d, xml, repo = sys.argv[1:4]
runs = [json.load(open(f"{d}/baseline-{i}.json"))["baseline"]["outcomes"] for i in (1, 2, 3)]
assert runs[0] == runs[1] == runs[2], "the three runs' outcome maps differ"
print("  ok: the three runs report the same outcome for every test")
sys.path.insert(0, "bench/workloads/tools")
import gate as G
g = G.outcomes(__import__("pathlib").Path(xml))
q = {r["node"] for r in json.load(open(repo))["quarantine_extra"]}
norm = {"xfailed": "skipped", "xpassed": "passed"}
f = runs[0]
diff = sorted(k for k in set(g) | set(f) if norm.get(f.get(k), f.get(k)) != g.get(k))
print(f"  gate parallel-1: {len(g)} tests, fleet: {len(f)} tests; differing: {len(diff)}")
for k in diff:
    print(f"    {k}: gate {g.get(k)}, fleet {f.get(k)}")
expected = q | {"tests/resources/test_file_resources.py::TestFileResource::test_permission_error"}
assert set(diff) == expected, f"unexpected differences: {set(diff) ^ expected}"
print("  ok: the only differences are the 3 quarantined tests (deselected) and test_permission_error, which the gate,")
print("      running as root, skips (chmod 000 does not stop root) and fleet's runner (uid 10002) runs and passes")
PY
}

cd "$ROOT"
case "$PART" in
  toy) toy ;; xdist) xdist ;; fastmcp) fastmcp ;; all) toy; xdist; fastmcp ;; *) fail "part: toy, xdist, fastmcp or all" ;;
esac
echo; echo "== done ($PART)"
