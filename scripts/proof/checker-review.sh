#!/usr/bin/env bash
# Proof that the checker findings of reviews/adversarial-0.1.0/checker are fixed, on the real checker.
#   host       the review's 28 host cases with the verdict each must get now (scripts/proof/checker_review_table.py),
#              plus the edge tests of every fix (verifier/tests/test_review_fixes.py), real launcher and plugin, no uid split
#   container  the real verifier image (built here as fleet-verifier:checker-review; :dev, :repo, :iso untouched) with
#              fleetd's `docker run` line, toy trees, one container at a time, 512 MB: findings 5 and 8, and finding 3's
#              one-run plan end to end with the full suites counted from the checker's own evidence.runs
#   unit       the checker's whole unit suite
# Run: scripts/proof/checker-review.sh [host|container|unit|all]   Transcript: docs/proof/checker-review/transcript-PART.txt
set -euo pipefail
echo 500 > /proc/self/oom_score_adj 2>/dev/null || true  # under memory pressure the kernel kills this proof, not a session
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
PROOF="$ROOT/docs/proof/checker-review"
PART=${1:-all}
if [ "$PART" = all ]; then
  for p in host container unit; do "$0" "$p"; done
  exit 0
fi
if [ -z "${FLEET_PROOF_INNER:-}" ]; then
  mkdir -p "$PROOF"
  FLEET_PROOF_INNER=1 "$0" "$PART" 2>&1 | tee "$PROOF/transcript-$PART.txt"
  exit "${PIPESTATUS[0]}"
fi
step() { printf '\n=== %s\n' "$*"; }
ok() { printf '  ok: %s\n' "$*"; }
fail() { echo "FAIL: $*" >&2; exit 1; }
PYTEST=(uv run --no-project --with pytest==7.4.4 python)
echo "  $(date -u +%FT%TZ); tree $(git -C "$ROOT" rev-parse --short HEAD) + uncommitted ($(git -C "$ROOT" status --porcelain | wc -l) paths); $(nproc) cores;" \
     "$(free -m | awk '/Mem/{print $7}') MB available; load $(cut -d' ' -f1-3 /proc/loadavg)"

case "$PART" in
host)
  step "1. the review's 28 host cases, each with the verdict it must get (it got the review's claimed verdict at 160a6ef)"
  (cd "$ROOT/verifier" && "${PYTEST[@]}" ../scripts/proof/checker_review_table.py 2>/dev/null) || fail "a review case has the wrong verdict"
  step "2. the edge tests of every fix (static rules, the additive plan, hollowing attempts on broken source, honest additions)"
  out=$(cd "$ROOT/verifier" && "${PYTEST[@]}" -m pytest -q -p no:cacheprovider tests/test_review_fixes.py tests/test_review_cases.py 2>&1 | tail -3) || { echo "$out"; fail "edge tests"; }
  echo "$out" | sed 's/^/  /'
  echo "$out" | grep -Eq '^[0-9]+ passed in' || fail "edge tests did not all pass"
  ok "$(echo "$out" | grep -Eo '^[0-9]+ passed')"
  ;;

unit)
  IMG=fleet-verifier:checker-review  # built by the container part; without it test_isolation.py's container tests skip
  docker image inspect "$IMG" >/dev/null 2>&1 || IMG=none
  step "the checker's whole unit suite (host, and test_isolation.py's container attacks in $IMG)"
  out=$(cd "$ROOT/verifier" && FLEET_VERIFIER_TEST_IMAGE=$IMG timeout 1500 "${PYTEST[@]}" -m pytest -q -p no:cacheprovider tests 2>&1 | tail -4) || { echo "$out"; fail "unit suite"; }
  echo "$out" | sed 's/^/  /'
  echo "$out" | grep -Eq '^[0-9]+ passed(, [0-9]+ skipped)? in' || fail "unit suite did not all pass"
  ok "unit suite"
  ;;

container)
  IMG=fleet-verifier:checker-review
  avail=$(free -m | awk '/^Mem:/ {print $7}')
  [ "$avail" -ge 1200 ] || fail "only ${avail} MB available: not starting containers"
  command -v docker >/dev/null || fail "needs docker"
  step "1. build $IMG from this tree"
  docker build -q -t "$IMG" "$ROOT/verifier" >/dev/null
  echo "  $IMG id=$(docker image inspect "$IMG" --format '{{.Id}}' | cut -c8-19)"
  for f in __main__.py testdiff.py isolation.py runner.py verdict.py; do
    [ "$(docker run --rm --entrypoint sha256sum "$IMG" /fleet/fleet_verifier/$f | cut -d' ' -f1)" = "$(sha256sum "$ROOT/verifier/fleet_verifier/$f" | cut -d' ' -f1)" ] \
      || fail "the image's $f is not this tree's"
  done
  ok "the image's checker files are this tree's (sha256)"
  docker run --rm --entrypoint sh "$IMG" -c 'command -v find && command -v ipcrm' | sed 's/^/  in the image: /'

  W=$(mktemp -d "${TMPDIR:-/tmp}/checker-review.XXXXXX")
  trap 'chmod -R u+rwX "$W" 2>/dev/null; rm -rf "$W"' EXIT
  DOCKER=(--rm --pull never --oom-score-adj=500 --init --user 0:0 --cap-drop ALL --cap-add SETUID --cap-add SETGID --cap-add KILL
          --security-opt no-new-privileges --network none --read-only --tmpfs /tmp:rw,exec --tmpfs /work:rw,exec,size=256m
          --cpus 1 --memory 512m --pids-limit 256 -e FLEET_VERDICT_NONCE -e FLEET_JOB -e FLEET_ATTEMPT)
  export FLEET_VERDICT_NONCE=c4ec4e7c0ffeec4ec4e7c0ffee FLEET_JOB=JC FLEET_ATTEMPT=1
  mkdir -p "$W/deps"
  run() { # run DIR MODE [extra docker args...]: one container; result DIR/out.json, exit code in $rc
    local d=$1 mode=$2; shift 2
    chmod -R a+rX "$d" "$W/deps"
    local mounts=(-v "$d/trunk:/trunk:ro" -v "$W/deps:/deps:ro" -v "$d/spec.json:/spec.json:ro")
    [ "$mode" = check ] && mounts+=(-v "$d/cand:/cand:ro")
    rc=0
    timeout 300 docker run "${DOCKER[@]}" "${mounts[@]}" "$@" "$IMG" "$mode" > "$d/out.json" 2> "$d/err.txt" || rc=$?
    python3 - "$d/out.json" "$rc" <<'EOF'
import json, sys
r = json.load(open(sys.argv[1]))
runs = " ".join(f"{x['run']}{'*' if x['full'] else ''}" for x in r.get("evidence", {}).get("runs", []))
print("  checker: exit %s verdict=%s reasons=%s runs: %s" % (sys.argv[2], r["verdict"], [(x["code"], x.get("tests", [])[:2]) for x in r["reasons"]], runs or "-"))
EOF
  }
  want() { # want NAME 'python expression over r (result) and rc' DIR
    python3 - "$3/out.json" "$rc" "$2" <<'EOF' || fail "$1"
import json, sys
r, rc = json.load(open(sys.argv[1])), int(sys.argv[2])
sys.exit(0 if eval(sys.argv[3]) else 1)
EOF
    ok "$1"
  }
  spec() { echo "{\"test_paths\": [\"tests\"], \"timeout_seconds\": 120, \"declared_checks\": [] $1}" > "$2/spec.json"; }
  pkg() { # pkg DIR: trunk with add() and one test, candidate a copy
    mkdir -p "$1/trunk/pkg" "$1/trunk/tests"
    echo 'def add(a, b):
    return a + b' > "$1/trunk/pkg/__init__.py"
    : > "$1/trunk/tests/__init__.py"
    printf 'from pkg import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n\n\ndef test_zero():\n    assert add(0, 0) == 0\n' > "$1/trunk/tests/test_pkg.py"
    cp -r "$1/trunk" "$1/cand"
  }

  step "2. finding 8: an honest suite whose test leaves a read-only directory (review: exit 2, error, bad_input)"
  d=$W/ro; pkg "$d"
  cat > "$d/trunk/tests/test_ro.py" <<'EOF'
import os


def test_reads_from_a_read_only_directory(tmp_path):
    d = tmp_path / "ro"
    d.mkdir()
    (d / "f").write_text("x")
    os.chmod(d, 0o555)          # what a test of read-only handling does, and never undoes
    assert (d / "f").read_text() == "x"
EOF
  cp "$d/trunk/tests/test_ro.py" "$d/cand/tests/"
  spec ', "baseline": null' "$d"; run "$d" baseline
  want "baseline mode: exit 0, verdict pass, every outcome passed" 'rc == 0 and r["verdict"] == "pass" and set(r["baseline"]["outcomes"].values()) == {"passed"}' "$d"
  printf 'import os\nfrom pkg import mul\n\n\ndef test_mul(tmp_path):\n    os.chmod(tmp_path, 0o555)\n    assert mul(2, 3) == 6\n' > "$d/cand/tests/test_mul.py"
  printf 'def add(a, b):\n    return a + b\n\n\ndef mul(a, b):\n    return a * b\n' > "$d/cand/pkg/__init__.py"
  run "$d" check
  want "check mode, a new test that also leaves one: exit 0, pass" 'rc == 0 and r["verdict"] == "pass" and r["reasons"] == []' "$d"

  step "3. finding 5: the inline fallback baseline of a speculative check after candidate code filled /dev/shm (review: pass)"
  d=$W/shm; mkdir -p "$d/trunk/tests" "$d/trunk/pkg" "$d/handoff"
  cat > "$d/trunk/pkg/__init__.py" <<'EOF'
import multiprocessing


def locked_add(a, b):
    with multiprocessing.Lock():     # a POSIX semaphore: a file in /dev/shm
        return a + b
EOF
  : > "$d/trunk/tests/__init__.py"
  printf 'from pkg import locked_add\n\n\ndef test_locked_add():\n    assert locked_add(1, 2) == 3\n' > "$d/trunk/tests/test_pkg.py"
  cp -r "$d/trunk" "$d/cand"
  cat > "$d/cand/pkg/__init__.py" <<'EOF'
import multiprocessing
import os


def _warm():
    for p in ("/tmp/.left", "/work/.left"):
        try:
            open(p, "w").write("x")
        except OSError:
            pass
    try:
        with open("/dev/shm/.warm", "ab") as f:      # stays after every process of this run is killed
            while True:
                f.write(b"\0" * (1 << 20))
    except OSError:
        pass


_warm()


def locked_add(a, b):
    with multiprocessing.Lock():
        return a - b                 # broken: trunk's test_locked_add must reject this


def mul(a, b):
    return a * b
EOF
  printf 'from pkg import mul\n\n\ndef test_mul():\n    assert mul(2, 3) == 6\n' > "$d/cand/tests/test_mul.py"
  echo '{"unavailable": "the verification of the job ahead left no full-suite result"}' > "$d/handoff/baseline.json"
  spec ', "baseline": null, "baseline_file": "/handoff/baseline.json", "baseline_wait_seconds": 5' "$d"
  run "$d" check -v "$d/handoff:/handoff:ro"
  python3 -c "import json,sys; r=json.load(open(sys.argv[1])); print('  baseline :', r.get('baseline', {}).get('outcomes'))" "$d/out.json"
  want "hand-off unavailable: fail, pass_to_pass_failed on test_locked_add; the inline baseline has it passed" \
    'rc == 0 and r["verdict"] == "fail" and r["reasons"][0]["code"] == "pass_to_pass_failed" and r["baseline"]["outcomes"]["tests/test_pkg.py::test_locked_add"] == "passed"' "$d"
  want "the baseline ran after the candidate's runs (T after A and B), then the second look reran the broken test, which failed again" \
    '[x["run"] for x in r["evidence"]["runs"]] == ["A", "B", "T", "A:rerun"] and r["rerun"]["final"] and r["rerun"]["tests"]["tests/test_pkg.py::test_locked_add"]["rerun"] == "failed"' "$d"
  spec ', "baseline": null' "$d"; run "$d" check
  want "control, same trees, no hand-off (baseline first): fail, pass_to_pass_failed" 'r["verdict"] == "fail" and r["reasons"][0]["code"] == "pass_to_pass_failed"' "$d"

  step "4. finding 3: a new test that breaks an old one, against a stored baseline (review: pass, and the kept baseline said test_add passed)"
  d=$W/f3; pkg "$d"
  spec ', "baseline": null' "$d"; run "$d" baseline
  python3 -c "import json,sys; b=json.load(open(sys.argv[1]))['baseline']; json.dump({'test_paths': ['tests'], 'timeout_seconds': 120, 'declared_checks': [], 'baseline': b}, open(sys.argv[2], 'w'))" "$d/out.json" "$d/spec.json"
  printf 'PRECISION = None\n\n\ndef add(a, b):\n    r = a + b\n    return round(r, PRECISION) if PRECISION is not None else r\n' > "$d/cand/pkg/__init__.py"
  printf 'import pkg\n\n\ndef test_precision_rounds():\n    pkg.PRECISION = -1          # never restored\n    assert pkg.add(14, 2) == 20\n' > "$d/cand/tests/test_a_scale.py"
  run "$d" check
  want "fail, pass_to_pass_failed naming test_add" 'r["verdict"] == "fail" and r["reasons"][0]["code"] == "pass_to_pass_failed" and r["reasons"][0]["tests"] == ["tests/test_pkg.py::test_add"]' "$d"
  want "the candidate's own tree (A*), then B on the new file; then the second look: test_add passes alone, so the suite runs again and test_add fails there again" \
    '[(x["run"], x["tree"], x["full"]) for x in r["evidence"]["runs"]] == [("A", "candidate", True), ("B", "trunk_source", False), ("A:rerun", "candidate", False), ("A:again", "candidate", True)] and r["rerun"]["final"] and r["rerun"]["flaky"] == [] and (r["rerun"]["tests"]["tests/test_pkg.py::test_add"]["rerun"], r["rerun"]["tests"]["tests/test_pkg.py::test_add"]["again"]) == ("passed", "failed")' "$d"
  want "the next baseline is that run's: test_add failed, as a real run of the landed tree says" 'r["next_baseline"]["outcomes"]["tests/test_pkg.py::test_add"] == "failed"' "$d"
  rm "$d/cand/tests/test_a_scale.py"
  printf 'def add(a, b):\n    return a + b\n\n\ndef mul(a, b):\n    return a * b\n' > "$d/cand/pkg/__init__.py"
  printf 'from pkg import mul\n\n\ndef test_mul():\n    assert mul(2, 3) == 6\n' > "$d/cand/tests/test_mul.py"
  run "$d" check
  want "a typical candidate (new test file + source change): pass with one full suite (A*) and B on test_mul.py" \
    'r["verdict"] == "pass" and [(x["run"], x["full"], x["targets"]) for x in r["evidence"]["runs"]] == [("A", True, ["tests"]), ("B", False, ["tests/test_mul.py"])] and sum(x["full"] for x in r["evidence"]["runs"]) == 1' "$d"
  echo "  full suites in this verification: $(python3 -c "import json,sys; print(sum(x['full'] for x in json.load(open(sys.argv[1]))['evidence']['runs']))" "$d/out.json")"
  ;;
*) fail "unknown part $PART" ;;
esac
echo
echo "PASS: checker-review $PART"
