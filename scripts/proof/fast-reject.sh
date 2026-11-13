#!/usr/bin/env bash
# Proof that a check whose verdict can only be fail stops early (verifier/fleet_verifier runner.FailFast), with the same
# verdict and reasons, while a passing check costs what it did.
#
# Inputs: real jobs of the measured run (bench-freeze-0.1.0-b, read-only), as scripts/proof/verify-overhead.sh uses them:
#   p2p      pydantic-ai-long/S3-r2 J1: an existing test broken (pass_to_pass_failed), rejected after two attempts, 900 s
#   vacuous  pydantic-ai-long/S3-r1 J6: a new test that asserts nothing (vacuous_test), 351 s
#   both     pydantic-ai-long/S3-r2 J6: both reasons; the vacuous test runs at ~5% of the suite, the broken one at ~53%
#   pass     agno/S3-r2 J3: lands; checked by the before and the after image in alternating pairs on the same box
#            (the other builders' load moves a single total by ~10 s), evidence also compared with verify-overhead/after.json
#
#   build            the checker at 6c39ffc (before, no early stop: the parent of 6732e73, which added it; pinned, since HEAD
#                    has it now) and this tree's (after) as fleetd's repo image, tags
#                    fleet-verifier:fastreject-before/-after; this tree's default image as fleet-verifier:fastreject-default
#   before CASE      one check container of CASE with the before image (fleetd's docker line, the run's limits)
#   after CASE       the same with the after image
#   compare CASE     rejected cases: same verdict; the reasons a non-empty subset of before's with the named tests a subset
#                    of before's; the stop recorded; no next baseline; time to the rejection before and after
#   pass before|after N   agno J3 with that image, pair N (run them alternating: before 1, after 1, before 2, after 2)
#   pass compare     every after: same verdict and evidence as every before and as verify-overhead/after.json, no stop,
#                    a complete next baseline; mean total of the afters within 10 s of the mean of the befores
#   flaky            a toy project whose source fails once (a marker in a mounted directory, the only proof-only mount):
#                    the check stops early on it, runs it again on its own (passes), then the suite in full (passes): one
#                    check lands it, named flaky, the full second run its next baseline (the second look, verifier/README.md;
#                    before it, attempt 1 stopped and the lane's retry ran attempt 2)
#
# Run each part under the heavy-job cap, one at a time:  tools/capped.sh -m 3G scripts/proof/fast-reject.sh PART [CASE]
# Transcript: docs/proof/fast-reject/
set -euo pipefail
echo 500 > /proc/self/oom_score_adj 2>/dev/null || true  # under memory pressure the kernel kills this proof, not a session
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
PROOF="$ROOT/docs/proof/fast-reject"
PART=${1:?usage: fast-reject.sh build|before CASE|after CASE|compare CASE|pass before|after N|pass compare|flaky}
CASE=${2:-}
N=${3:-}
if [ -z "${FLEET_PROOF_INNER:-}" ]; then
  mkdir -p "$PROOF"
  FLEET_PROOF_INNER=1 "$0" "$@" 2>&1 | tee "$PROOF/transcript-$PART${CASE:+-$CASE}${N:+-$N}.txt"
  exit "${PIPESTATUS[0]}"
fi
step() { printf '\n=== %s\n' "$*"; }
ok() { printf '  ok: %s\n' "$*"; }
fail() { echo "FAIL: $*" >&2; exit 1; }

BENCH=/mnt/bench/fleet-bench/m010b
TESTS=tests LIMIT=930 DEPKEY=751bba81cb77b938
[ "$PART" = pass ] || case "$CASE" in
p2p) JOB=J1 RUN=$BENCH/pydantic-ai-long/S3-r2 ;;
vacuous) JOB=J6 RUN=$BENCH/pydantic-ai-long/S3-r1 ;;
both) JOB=J6 RUN=$BENCH/pydantic-ai-long/S3-r2 ;;
"") ;;
*) fail "unknown case $CASE (p2p, vacuous, both)" ;;
esac
if [ "$PART" = pass ]; then
  JOB=J3 RUN=$BENCH/agno/S3-r2 TESTS=libs/agno/tests/unit LIMIT=950 DEPKEY=e3b0c44298fc1c14
fi
W="$ROOT/.work/fast-reject"
echo "  $(date -u +%FT%TZ); tree $(git -C "$ROOT" rev-parse --short HEAD) + uncommitted ($(git -C "$ROOT" status --porcelain | wc -l) paths); $(nproc) cores;" \
     "$(free -m | awk '/Mem/{print $7}') MB available; load $(cut -d' ' -f1-3 /proc/loadavg)"

run_check() { # run_check IMAGE NAME TRUNK CAND DEPS SPEC [extra docker args...]: one check container; result $PROOF/NAME.json
  local img=$1 name=$2 trunk=$3 cand=$4 deps=$5 spec=$6
  shift 6
  avail=$(free -m | awk '/^Mem:/ {print $7}')
  [ "$avail" -ge 3500 ] || fail "only ${avail} MB available: the container may take 3 GB"
  export FLEET_VERDICT_NONCE=$(head -c 16 /dev/urandom | od -An -tx1 | tr -d ' \n') FLEET_JOB=${JOB:-T} FLEET_ATTEMPT=1
  step "one check ($name) with $img ($(docker image inspect "$img" --format '{{.Id}}' | cut -c8-19))"
  local t0 rc=0
  t0=$(date +%s.%N)
  # internal/verify containerArgs with the run's config (verify_cpus 2, verify_memory 3g, verify_pids 1024, 1g /work)
  timeout 1100 docker run --rm --pull never --oom-score-adj=500 --name "fleet-fast-reject-$name" \
    --init --user 0:0 --cap-drop ALL --cap-add SETUID --cap-add SETGID --cap-add KILL --security-opt no-new-privileges \
    --network none --read-only --tmpfs /tmp:rw,exec --tmpfs /work:rw,exec,size=1g --cpus 2 --memory 3g --pids-limit 1024 \
    -e FLEET_VERDICT_NONCE -e FLEET_JOB -e FLEET_ATTEMPT \
    -v "$trunk:/trunk:ro" -v "$cand:/cand:ro" -v "$deps:/deps:ro" -v "$spec:/spec.json:ro" "$@" \
    "$img" check > "$W/$name.out" 2> "$W/$name.err" || rc=$?
  echo "  container exit $rc after $(python3 -c "import time; print(round(time.time() - $t0, 1))") s (docker run to exit)"
  [ "$rc" = 0 ] || { tail -20 "$W/$name.err"; fail "the checker exited $rc"; }
  grep -E '^fleet-verifier: tree A stopped early' "$W/$name.err" | sed 's/^/  checker: /' || true
  python3 - "$W/$name.out" "$PROOF/$name.json" "$FLEET_VERDICT_NONCE" <<'EOF' || fail "result of $name"
import json, sys
d = json.load(open(sys.argv[1]))
assert d["nonce"] == sys.argv[3] and d["mode"] == "check", "not this attempt's result"
nb = d.get("next_baseline")
d["next_baseline"] = None if nb is None else {"finished": nb.get("finished"), "outcomes": len(nb.get("outcomes") or {}), "dropped": "outcomes count only"}
d["evidence"].get("pass_to_pass", {}).pop("failed_outcomes", None)
json.dump(d, open(sys.argv[2], "w"), indent=1)
t = d["timings"]
print(f"  verdict {d['verdict']}; reasons {[r['code'] for r in d['reasons']]}; runs {[(r['run'], r['seconds'], r.get('stopped_early', False)) for r in d['evidence'].get('runs', [])]}")
print(f"  total {t['total_seconds']} s; stopped early: {json.dumps(d['evidence'].get('stopped_early'))[:300]}")
EOF
  ok "result kept as docs/proof/fast-reject/$name.json (next_baseline reduced to its size)"
}

real_check() { # real_check TAG NAME: the case's job, trunk and candidate from the measured run
  local tag=$1 name=$2 F="$RUN/fleet-repo/.fleet"
  read -r TRUNK CAND < <(python3 -c "import json,sys; j={x['id']: x for x in json.load(open(sys.argv[1]))}[sys.argv[2]]; print(j['base'], j['rebased'])" "$RUN/fleet-jobs.json" "$JOB")
  for p in "$F/trunk.git" "$F/cache/deps/$DEPKEY" "$F/cache/baseline/$TRUNK.json"; do
    [ -e "$p" ] || fail "missing input $p (the measured run of 2026-11-11, read-only here)"
  done
  git -C "$F/trunk.git" cat-file -e "$CAND^{commit}" || fail "$JOB's candidate $CAND is not in trunk.git"
  echo "  ${RUN#$BENCH/} $JOB: trunk $TRUNK, candidate $CAND (fleet-jobs.json base and rebased)"
  docker image inspect "fleet-verifier:$tag" >/dev/null 2>&1 || fail "no image fleet-verifier:$tag: run the build part first"
  mkdir -p "$W"
  for x in trunk:$TRUNK cand:$CAND; do
    local n=${x%%:*} sha=${x#*:}
    [ -d "$W/$n" ] && chmod -R u+rwX "$W/$n" && rm -rf "${W:?}/${n:?}"
    mkdir -p "$W/$n"
    git -C "$F/trunk.git" archive "$sha" | tar -x -C "$W/$n"  # what fleetd's export does (internal/verify export)
  done
  python3 - "$F/cache/baseline/$TRUNK.json" "$W/spec.json" "$TESTS" "$LIMIT" <<'EOF'
import json, sys
# fleetd's writeSpec: the run's test path, no declared checks, the run's limit (config.json), trunk's cached baseline
json.dump({"test_paths": [sys.argv[3]], "declared_checks": [], "timeout_seconds": int(sys.argv[4]),
           "baseline": json.load(open(sys.argv[1]))}, open(sys.argv[2], "w"))
EOF
  chmod -R a+rX "$W/trunk" "$W/cand" "$W/spec.json"  # not $W: the flaky part leaves a file of the runner uid there
  run_check "fleet-verifier:$tag" "$name" "$W/trunk" "$W/cand" "$F/cache/deps/$DEPKEY" "$W/spec.json"
}

case "$PART" in
build)
  command -v docker >/dev/null || fail "needs docker"
  docker image inspect fleet-bench-base:dev >/dev/null 2>&1 || fail "needs fleet-bench-base:dev (bench/workloads/tools/Dockerfile.base)"
  ctx=$(mktemp -d "${TMPDIR:-/tmp}/fast-reject-ctx.XXXXXX")
  trap 'rm -rf "$ctx"' EXIT
  base=6c39ffc  # the parent of 6732e73, the commit that added the early stop
  step "build the checker at $base (no early stop) as fleet-verifier:fastreject-before"
  git -C "$ROOT" archive "$base" verifier | tar -x -C "$ctx"
  docker build -q -f "$ctx/verifier/repo/Dockerfile" -t fleet-verifier:fastreject-before "$ctx/verifier" >/dev/null
  step "build this tree's checker as fleet-verifier:fastreject-after (repo image) and :fastreject-default (default image)"
  docker build -q -f "$ROOT/verifier/repo/Dockerfile" -t fleet-verifier:fastreject-after "$ROOT/verifier" >/dev/null
  docker build -q -t fleet-verifier:fastreject-default "$ROOT/verifier" >/dev/null
  for x in before:"$ctx/verifier" after:"$ROOT/verifier" default:"$ROOT/verifier"; do
    tag=${x%%:*} src=${x#*:}
    for f in __main__.py runner.py verdict.py testdiff.py; do
      [ "$(docker run --rm --entrypoint sha256sum "fleet-verifier:fastreject-$tag" /fleet/fleet_verifier/$f | cut -d' ' -f1)" = \
        "$(sha256sum "$src/fleet_verifier/$f" | cut -d' ' -f1)" ] || fail "fastreject-$tag's $f is not the one it was built from"
    done
    ok "fleet-verifier:fastreject-$tag $(docker image inspect "fleet-verifier:fastreject-$tag" --format '{{.Id}}' | cut -c8-19): checker files match their source"
  done
  grep -q "class FailFast" "$ctx/verifier/fleet_verifier/runner.py" && fail "the before checker already has the early stop"
  grep -q "class FailFast" "$ROOT/verifier/fleet_verifier/runner.py" || fail "the after checker has no early stop"
  ok "before has no early stop, after has it"
  ;;
before|after)
  [ -n "$CASE" ] || fail "which case? p2p, vacuous or both"
  real_check "fastreject-$PART" "$CASE-$PART"
  ;;
compare)
  [ -n "$CASE" ] || fail "which case? p2p, vacuous or both"
  step "$CASE (${RUN#$BENCH/} $JOB): the same rejection, sooner"
  [ -f "$PROOF/$CASE-before.json" ] && [ -f "$PROOF/$CASE-after.json" ] || fail "run the before and after parts of $CASE first"
  python3 - "$PROOF/$CASE-before.json" "$PROOF/$CASE-after.json" "$RUN/fleet-repo/.fleet/verify/$JOB-1.json" "$RUN/run.json" "$JOB" <<'EOF' || fail "compare $CASE"
import json, sys
b, a, m = (json.load(open(p)) for p in sys.argv[1:4])
fail_codes = {"pass_to_pass_failed", "trunk_regression", "vacuous_test"}
named = lambda d: {r["code"]: set(r.get("tests") or []) for r in d["reasons"]}  # noqa: E731
assert b["verdict"] == a["verdict"] == m["verdict"] == "fail", (b["verdict"], a["verdict"], m["verdict"])
print(f"  same verdict: fail (measured run, before, after)")
cb, ca = [r["code"] for r in b["reasons"]], [r["code"] for r in a["reasons"]]
assert sorted(cb) == sorted(r["code"] for r in m["reasons"]), ("before is not the measured run's checker answer", cb)
# failure_not_on_trunk is 6cccbd3's rule, which the pinned before checker (6c39ffc) predates; anything else must be before's
assert ca and set(ca) <= set(cb) | {"failure_not_on_trunk"}, (ca, cb)
print(f"  reasons: measured run and before {cb}; after {ca} (before's, and failure_not_on_trunk where the full check names it)")
for row in a["evidence"].get("failure_not_on_trunk", []):
    assert row["baseline"] in ("absent", "skipped", "xfailed") and row["candidate"] in ("failed", "error"), row
    print(f"  failure_not_on_trunk: {row['id']} ({row['baseline']} on trunk, {row['candidate']} here)")
rr = a.get("rerun")
if rr:  # the second look (check-cost.sh): the stop's failures run again on their own; one failing again makes it final
    assert rr["final"] and any(t.get("rerun") in ("failed", "error") for t in rr["tests"].values()), rr
    print(f"  the second look: {sum(t.get('rerun') in ('failed', 'error') for t in rr['tests'].values())} of {len(rr['tests'])} failed again on their own: final")
for code, tests in named(a).items():
    if code in fail_codes - {"failure_not_on_trunk"}:
        assert tests and tests <= named(b)[code], (code, tests, named(b)[code])
        print(f"  {code}: after names {sorted(tests)}, all named before")
st = a["evidence"]["stopped_early"]
assert st and a["next_baseline"] is None and "stopped early" in a["next_baseline_skipped"], "no stop on record, or a baseline"
assert "stopped_early" not in b["evidence"]
msg = [r["message"] for r in a["reasons"] if r["code"] in fail_codes][0]
assert "others may too" in msg, msg
print(f"  the agent reads: {msg[:400]}")
lst = {x["job"]: x for x in json.load(open(sys.argv[4]))["extras"]["fleet"]["landings"]}[sys.argv[5]]
tb, ta = b["timings"]["total_seconds"], a["timings"]["total_seconds"]
print(f"  time to the rejection, one attempt: measured run {m['timings']['total_seconds']} s ({lst['verify_attempts']} attempt(s), "
      f"{lst['verify_s']} s in the lane); before {tb} s; after {ta} s (stopped {st['after_seconds']} s into tree A; "
      f"{st['tests_ran']} tests ran, {st['baseline_passed_not_run']} of trunk's {st['baseline_passed']} passing did not)")
assert ta < tb, "not sooner"
print(f"  saved {tb - ta:.1f} s per attempt ({100 * (1 - ta / tb):.0f}%)")
EOF
  ok "$CASE: same verdict, before's reasons with the same tests (and failure_not_on_trunk where 6cccbd3 names it), no baseline, sooner"
  ;;
pass)
  if [ "$CASE" != compare ]; then
    [ "$CASE" = before ] || [ "$CASE" = after ] || fail "pass before|after N, or pass compare"
    [ -n "$N" ] || fail "which pair? pass $CASE N"
    real_check "fastreject-$CASE" "pass-$CASE-$N"
    exit 0
  fi
  step "a passing check: the same verdict and evidence, no stop, the same time (pairs run alternating)"
  python3 - "$ROOT/docs/proof/verify-overhead/after.json" "$PROOF" <<'EOF' || fail "pass"
import glob, json, os, sys
o = json.load(open(sys.argv[1]))
load = lambda kind: [json.load(open(p)) for p in sorted(glob.glob(os.path.join(sys.argv[2], f"pass-{kind}-*.json")))]  # noqa: E731
before, after = load("before"), load("after")
assert before and len(before) == len(after), (len(before), len(after))
ev = lambda d: {"verdict": d["verdict"], "reasons": d["reasons"], "flags": d["flags"],  # noqa: E731
                "run_plan": d["evidence"]["run_plan"], "not_tests": d["evidence"]["not_tests"],
                "fail_to_pass": sorted(r["test"] for r in d["evidence"]["fail_to_pass"]),
                "anti_vacuity": d["evidence"]["anti_vacuity"], "pass_to_pass_failed": d["evidence"]["pass_to_pass"]["failed"],
                "runs": [(r["run"], r["tree"], r["targets"]) for r in d["evidence"]["runs"]]}
for a in after:
    for ref in [o, *before]:
        for k in ev(ref):
            assert ev(ref)[k] == ev(a)[k], f"{k} differs: {ev(ref)[k]!r} != {ev(a)[k]!r}"
    assert a["verdict"] == "pass" and "stopped_early" not in a["evidence"]
    assert not any(r.get("stopped_early") for r in a["evidence"]["runs"])
    assert a["next_baseline"] and a["next_baseline"]["finished"] and a["next_baseline"]["outcomes"] > 0, a["next_baseline"]
for k in ev(o):
    print(f"  same {k} in every run and in verify-overhead/after.json: {json.dumps(ev(o)[k])[:120]}")
for n, (b, a) in enumerate(zip(before, after), 1):
    tb, ta = b["timings"], a["timings"]
    print(f"  pair {n}: total before {tb['total_seconds']} s, after {ta['total_seconds']} s ({ta['total_seconds'] - tb['total_seconds']:+.1f} s); "
          f"tree A {tb['tree_a_seconds']} -> {ta['tree_a_seconds']} s")
mb = sum(b["timings"]["total_seconds"] for b in before) / len(before)
ma = sum(a["timings"]["total_seconds"] for a in after) / len(after)
print(f"  mean total: before {mb:.1f} s, after {ma:.1f} s ({ma - mb:+.1f} s); verify-overhead/after.json {o['timings']['total_seconds']} s, another day's load")
assert ma - mb <= 10, "a passing check costs more than 10 s over the checker without the early stop"
EOF
  ok "same verdict and evidence, a complete next baseline, no stop, within 10 s of the checker without it"
  ;;
flaky)
  docker image inspect fleet-verifier:fastreject-default >/dev/null 2>&1 || fail "no image fleet-verifier:fastreject-default: run the build part"
  JOB=FLAKY
  step "a toy project whose candidate source fails once: the check stops, reruns the test on its own, then the suite in full"
  mkdir -p "$W"
  T="$W/toy-$$"  # fresh each time: the marker the runner uid writes is not ours to remove
  mkdir -p "$T/trunk/pkg" "$T/trunk/tests" "$T/deps" "$T/marker"
  printf 'def add(a, b):\n    return a + b\n' > "$T/trunk/pkg/__init__.py"
  : > "$T/trunk/tests/__init__.py"
  printf 'from pkg import add\n\ndef test_add():\n    assert add(1, 2) == 3\n\ndef test_zero():\n    assert add(0, 0) == 0\n' > "$T/trunk/tests/test_a.py"
  python3 -c "print('import time\n\n' + ''.join(f'def test_slow_{i}():\n    time.sleep(0.5)\n\n' for i in range(30)))" > "$T/trunk/tests/test_z.py"
  cp -r "$T/trunk" "$T/cand"
  printf 'import os\n\ndef add(a, b):\n    m = "/flaky/ran-once"\n    if not os.path.exists(m):\n        open(m, "w").close()\n        return 0\n    return a + b\n' > "$T/cand/pkg/__init__.py"
  python3 - "$T/spec.json" <<'EOF'
import json, sys
ids = ["tests/test_a.py::test_add", "tests/test_a.py::test_zero", *(f"tests/test_z.py::test_slow_{i}" for i in range(30))]
json.dump({"test_paths": ["tests"], "declared_checks": [], "timeout_seconds": 300,
           "baseline": {"outcomes": {i: "passed" for i in ids}, "finished": True, "seconds": 16}}, open(sys.argv[1], "w"))
EOF
  chmod -R a+rX "$T" && chmod 1777 "$T/marker"
  run_check fleet-verifier:fastreject-default flaky "$T/trunk" "$T/cand" "$T/deps" "$T/spec.json" -v "$T/marker:/flaky:rw"
  python3 - "$PROOF/flaky.json" <<'EOF' || fail "flaky"
import json, sys
d = json.load(open(sys.argv[1]))
runs = [(r["run"], bool(r.get("stopped_early"))) for r in d["evidence"]["runs"]]
assert runs == [("A", True), ("A:rerun", False), ("A:again", False)], runs
t = d["rerun"]["tests"]["tests/test_a.py::test_add"]
assert (t["first"], t["rerun"], t["again"]) == ("failed", "passed", "passed"), t
print(f"  tree A stopped on test_add ({t['message'].splitlines()[0]}); alone it passed; the suite again passed")
assert d["verdict"] == "pass" and d["rerun"]["final"] and d["rerun"]["flaky"] == ["tests/test_a.py::test_add"], (d["verdict"], d["rerun"])
assert "stopped_early" not in d["evidence"] and d["next_baseline"]["finished"] and d["next_baseline"]["outcomes"] == 32, d["next_baseline"]
print(f"  one check: pass, flaky {d['rerun']['flaky']}, the next baseline the full second run's (32 outcomes); total {d['timings']['total_seconds']} s")
print("  fleetd lands it at once with the test on record as flaky (internal/queue TestCheckerRerunPassRecordsFlaky; a real fleetd: check-cost.sh toy)")
EOF
  (cd "$ROOT" && go test -count=1 -run 'TestCheckerRerunReachesTheVerdict|TestSummaryOfAStoppedCheckNamesTheTestAndIsRetried' ./internal/verify/ \
    && go test -count=1 -run 'TestCheckerRerunPassRecordsFlaky|TestFlakyRetryThenPass|TestReviewRetryDoesNotRerunAStaticFailure' ./internal/queue/ \
    && go test -count=1 -run 'TestFlakyPassRecordsTheTest' ./internal/lander/) || fail "the lane's half"
  ok "a flaky failure that stopped tree A lands in the same check, on its full second run, named flaky"
  ;;
*) fail "unknown part $PART" ;;
esac
