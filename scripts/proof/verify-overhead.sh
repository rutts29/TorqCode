#!/usr/bin/env bash
# Proof that one steady-state fleet verification spends less time outside its test runs, with the same checks.
#
# The case: job J3 of the measured run agno/S3-r2 (bench-freeze-0.1.0-b), single-run plan, trunk's baseline cached.
# There the checker took 299.77 s of which pytest ran 174.49 s (fleet-repo/.fleet/verify/J3-1.json); the rest was the
# static pass analysing every test file, also the ~1,000 the candidate left byte-identical.
#
#   build    the checker before (commit 96ee0db, via git archive) and after (this tree), as fleetd's agno image
#            (verifier/repo/Dockerfile): tags fleet-verifier:overhead-before and :overhead-after, nothing else touched
#   before   one check container on J3 with fleetd's `docker run` line and agno's limits (2 CPUs, 3 GB, 1 GB /work)
#   after    the same with the new checker
#   pydantic the new checker on pydantic-ai-long/S3-r3 J2 (the set where the unexplained share was largest, ~210 s),
#            against that job's own result in the measured run: same verdict, the time outside the test runs at least halved
#   compare  same verdict, reasons, flags, run plan, non-tests and fail-to-pass keys; time outside the test runs
#            (total_seconds - sum(evidence.runs[].seconds), a number both checkers report) at least halved
#   equiv    the static pass before and after on every job pair of three measured runs (agno, pydantic-ai-long,
#            fastmcp-sec), on the host: the same answer on every pair (scripts/proof/verify_overhead_equiv.py)
#
# Run each part under the heavy-job cap, one at a time:  tools/capped.sh -m 3G scripts/proof/verify-overhead.sh PART
# (never inside another flock on /tmp/fleet-heavy.lock: capped.sh takes it). Transcript: docs/proof/verify-overhead/
set -euo pipefail
echo 500 > /proc/self/oom_score_adj 2>/dev/null || true  # under memory pressure the kernel kills this proof, not a session
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
PROOF="$ROOT/docs/proof/verify-overhead"
PART=${1:?usage: verify-overhead.sh build|before|after|compare|pydantic|equiv}
if [ -z "${FLEET_PROOF_INNER:-}" ]; then
  mkdir -p "$PROOF"
  FLEET_PROOF_INNER=1 "$0" "$PART" 2>&1 | tee "$PROOF/transcript-$PART.txt"
  exit "${PIPESTATUS[0]}"
fi
step() { printf '\n=== %s\n' "$*"; }
ok() { printf '  ok: %s\n' "$*"; }
fail() { echo "FAIL: $*" >&2; exit 1; }

BENCH=/mnt/bench/fleet-bench/m010b
JOB=J3 RUN=$BENCH/agno/S3-r2 TESTS=libs/agno/tests/unit LIMIT=950 DEPKEY=e3b0c44298fc1c14
TRUNK=fa582e98be41ab4d3bc735332b1b736de08f105e  # J3's trunk: J2 landed (fleet-jobs.json, J3 base)
CAND=c9e0861756dec3d25b6ed3fe7a9ec5f904a08a40   # J3's candidate rebased on it (J3 rebased)
if [ "$PART" = pydantic ]; then  # the other set with a large unexplained share: pydantic-ai-long/S3-r3 J2, its own config
  JOB=J2 RUN=$BENCH/pydantic-ai-long/S3-r3 TESTS=tests LIMIT=930 DEPKEY=751bba81cb77b938
  TRUNK=ebe82e43a05f66a577b7a9d98db56b210163068a CAND=b7948cc8bca48901fb3200c2a2214efce8e63cfa
fi
FLEET=$RUN/fleet-repo/.fleet
DEPS=$FLEET/cache/deps/$DEPKEY
W="$ROOT/.work/verify-overhead"
OUT="$PROOF"
echo "  $(date -u +%FT%TZ); tree $(git -C "$ROOT" rev-parse --short HEAD) + uncommitted ($(git -C "$ROOT" status --porcelain | wc -l) paths); $(nproc) cores;" \
     "$(free -m | awk '/Mem/{print $7}') MB available; load $(cut -d' ' -f1-3 /proc/loadavg)"

inputs() {
  for p in "$FLEET/trunk.git" "$DEPS" "$FLEET/cache/baseline/$TRUNK.json" "$RUN/fleet-jobs.json"; do
    [ -e "$p" ] || fail "missing input $p (the measured run of 2026-11-11, read-only here)"
  done
  python3 - "$RUN/fleet-jobs.json" "$TRUNK" "$CAND" "$JOB" <<'EOF' || fail "$JOB's trunk and candidate are not the ones on record"
import json, sys
j = {x["id"]: x for x in json.load(open(sys.argv[1]))}[sys.argv[4]]
assert (j["base"], j["rebased"]) == (sys.argv[2], sys.argv[3]), (j["base"], j["rebased"])
EOF
}

check() { # check TAG NAME: one check container on $JOB, fleetd's docker line; result $OUT/NAME.json
  local tag=$1 name=$2
  inputs
  docker image inspect "fleet-verifier:$tag" >/dev/null 2>&1 || fail "no image fleet-verifier:$tag: run the build part first"
  avail=$(free -m | awk '/^Mem:/ {print $7}')
  [ "$avail" -ge 3500 ] || fail "only ${avail} MB available: the container may take 3 GB"
  mkdir -p "$W"
  for x in trunk:$TRUNK cand:$CAND; do
    local n=${x%%:*} sha=${x#*:}
    [ -d "$W/$n" ] && chmod -R u+rwX "$W/$n" && rm -rf "${W:?}/${n:?}"
    mkdir -p "$W/$n"
    git -C "$FLEET/trunk.git" archive "$sha" | tar -x -C "$W/$n"  # what fleetd's export does (internal/verify export)
  done
  python3 - "$FLEET/cache/baseline/$TRUNK.json" "$W/spec.json" "$TESTS" "$LIMIT" <<'EOF'
import json, sys
# fleetd's writeSpec: the run's test path, no declared checks, the run's limit (config.json), trunk's cached baseline
json.dump({"test_paths": [sys.argv[3]], "declared_checks": [], "timeout_seconds": int(sys.argv[4]),
           "baseline": json.load(open(sys.argv[1]))}, open(sys.argv[2], "w"))
EOF
  chmod -R a+rX "$W"
  export FLEET_VERDICT_NONCE=$(head -c 16 /dev/urandom | od -An -tx1 | tr -d ' \n') FLEET_JOB=$JOB FLEET_ATTEMPT=1
  step "one check of $JOB (${RUN#$BENCH/}) with fleet-verifier:$tag ($(docker image inspect "fleet-verifier:$tag" --format '{{.Id}}' | cut -c8-19))"
  local t0 rc=0
  t0=$(date +%s)
  # internal/verify containerArgs with the run's config (both sets: verify_cpus 2, verify_memory 3g, verify_pids 1024, 1g /work)
  timeout 1100 docker run --rm --pull never --oom-score-adj=500 --name "fleet-verify-overhead-$name" \
    --init --user 0:0 --cap-drop ALL --cap-add SETUID --cap-add SETGID --cap-add KILL --security-opt no-new-privileges \
    --network none --read-only --tmpfs /tmp:rw,exec --tmpfs /work:rw,exec,size=1g --cpus 2 --memory 3g --pids-limit 1024 \
    -e FLEET_VERDICT_NONCE -e FLEET_JOB -e FLEET_ATTEMPT \
    -v "$W/trunk:/trunk:ro" -v "$W/cand:/cand:ro" -v "$DEPS:/deps:ro" -v "$W/spec.json:/spec.json:ro" \
    "fleet-verifier:$tag" check > "$W/$name.out" 2> "$W/$name.err" || rc=$?
  echo "  container exit $rc after $(( $(date +%s) - t0 )) s"
  [ "$rc" = 0 ] || { tail -20 "$W/$name.err"; fail "the checker exited $rc"; }
  python3 - "$W/$name.out" "$OUT/$name.json" "$FLEET_VERDICT_NONCE" <<'EOF' || fail "result of $name"
import json, sys
d = json.load(open(sys.argv[1]))
assert d["nonce"] == sys.argv[3] and d["mode"] == "check", "not this attempt's result"
d.pop("next_baseline", None)  # ~1 MB of outcomes; the comparison below uses the evidence
d["evidence"]["pass_to_pass"].pop("failed_outcomes", None)
json.dump(d, open(sys.argv[2], "w"), indent=1)
runs = sum(r["seconds"] for r in d["evidence"]["runs"])
t = d["timings"]
print(f"  verdict {d['verdict']}; plan {d['evidence']['run_plan']}; runs {[(r['run'], r['seconds']) for r in d['evidence']['runs']]}")
print(f"  timings {t}")
print(f"  total {t['total_seconds']} s = test runs {runs:.2f} s + outside them {t['total_seconds'] - runs:.2f} s")
EOF
  ok "result kept as docs/proof/verify-overhead/$name.json (next_baseline dropped)"
}

case "$PART" in
build)
  command -v docker >/dev/null || fail "needs docker"
  docker image inspect fleet-bench-base:dev >/dev/null 2>&1 || fail "needs fleet-bench-base:dev (bench/workloads/tools/Dockerfile.base)"
  step "build the checker at 96ee0db as fleet-verifier:overhead-before"
  ctx=$(mktemp -d "${TMPDIR:-/tmp}/verify-overhead-ctx.XXXXXX")
  trap 'rm -rf "$ctx"' EXIT
  git -C "$ROOT" archive 96ee0db verifier | tar -x -C "$ctx"
  docker build -q -f "$ctx/verifier/repo/Dockerfile" -t fleet-verifier:overhead-before "$ctx/verifier" >/dev/null
  step "build this tree's checker as fleet-verifier:overhead-after"
  docker build -q -f "$ROOT/verifier/repo/Dockerfile" -t fleet-verifier:overhead-after "$ROOT/verifier" >/dev/null
  for tag in before after; do
    src=$([ $tag = before ] && echo "$ctx/verifier" || echo "$ROOT/verifier")
    for f in __main__.py testdiff.py runner.py; do
      [ "$(docker run --rm --entrypoint sha256sum "fleet-verifier:overhead-$tag" /fleet/fleet_verifier/$f | cut -d' ' -f1)" = \
        "$(sha256sum "$src/fleet_verifier/$f" | cut -d' ' -f1)" ] || fail "overhead-$tag's $f is not the one it was built from"
    done
    ok "fleet-verifier:overhead-$tag $(docker image inspect "fleet-verifier:overhead-$tag" --format '{{.Id}}' | cut -c8-19): checker files match their source"
  done
  cmp -s "$ctx/verifier/fleet_verifier/testdiff.py" "$ROOT/verifier/fleet_verifier/testdiff.py" && fail "before and after have the same testdiff.py"
  ok "the two images differ in the checker"
  ;;
before) check overhead-before before ;;
after) check overhead-after after ;;
pydantic)
  check overhead-after pydantic-after
  python3 - "$OUT/pydantic-after.json" "$FLEET/verify/$JOB-1.json" <<'EOF' || fail "pydantic"
import json, sys
a, m = (json.load(open(p)) for p in sys.argv[1:])
outside = lambda d: d["timings"]["total_seconds"] - sum(r["seconds"] for r in d["evidence"]["runs"])  # noqa: E731
print(f"  measured run ({sys.argv[2].split('/m010b/')[1]}): verdict {m['verdict']}, total {m['timings']['total_seconds']} s, outside the test runs {outside(m):.2f} s")
print(f"  this tree's checker: verdict {a['verdict']}, total {a['timings']['total_seconds']} s, outside the test runs {outside(a):.2f} s")
assert a["verdict"] == m["verdict"], "not the verdict the measured run got"
assert outside(a) <= outside(m) / 2, "the time outside the test runs did not at least halve"
EOF
  ok "same verdict as the measured run; the time outside the test runs at least halved"
  ;;
compare)
  step "same checks, less time outside the test runs"
  [ -f "$OUT/before.json" ] && [ -f "$OUT/after.json" ] || fail "run the before and after parts first"
  python3 - "$OUT/before.json" "$OUT/after.json" "$RUN/fleet-repo/.fleet/verify/J3-1.json" <<'EOF' || fail "compare"
import json, sys
b, a = (json.load(open(p)) for p in sys.argv[1:3])
ev = lambda d: {"verdict": d["verdict"], "reasons": d["reasons"], "flags": d["flags"],
                "run_plan": d["evidence"]["run_plan"], "not_tests": d["evidence"]["not_tests"],
                "fail_to_pass": sorted(r["test"] for r in d["evidence"]["fail_to_pass"]),
                "anti_vacuity": d["evidence"]["anti_vacuity"], "shadowed": d["evidence"]["test_module_shadowed"],
                "runs": [(r["run"], r["tree"], r["targets"]) for r in d["evidence"]["runs"]]}
for k in ev(b):
    assert ev(b)[k] == ev(a)[k], f"{k} differs: {ev(b)[k]!r} != {ev(a)[k]!r}"
    print(f"  same {k}: {json.dumps(ev(a)[k])[:150]}")
assert a["verdict"] == "pass", a["verdict"]
with open(sys.argv[3]) as f:  # the measured run's own result of J3, for the record
    m = json.load(f)
def outside(d):
    return d["timings"]["total_seconds"] - sum(r["seconds"] for r in d["evidence"]["runs"])
print(f"  measured run (J3-1.json): total {m['timings']['total_seconds']} s, outside the test runs {outside(m):.2f} s")
print(f"  before: total {b['timings']['total_seconds']} s, outside the test runs {outside(b):.2f} s")
print(f"  after:  total {a['timings']['total_seconds']} s, outside the test runs {outside(a):.2f} s")
print(f"  after's breakdown: {json.dumps({k: v for k, v in a['timings'].items()})}")
assert outside(a) <= outside(b) / 2, "the time outside the test runs did not at least halve"
assert a["timings"]["static_seconds"] < 30, "the static pass still takes over 30 s"
print(f"  time outside the test runs: {outside(b):.1f} s -> {outside(a):.1f} s ({100 * (1 - outside(a) / outside(b)):.0f}% less)")
EOF
  ok "same verdict and evidence; the time outside the test runs at least halved"
  ;;
equiv)
  step "the static pass before (96ee0db) and after on every job pair of three measured runs, on the host"
  for r in agno/S3-r2 pydantic-ai-long/S3-r3 fastmcp-sec/S3-r1; do [ -d "$BENCH/$r/fleet-repo/.fleet/trunk.git" ] || fail "missing $BENCH/$r"; done
  mkdir -p "$ROOT/.work"
  python3 -I "$ROOT/scripts/proof/verify_overhead_equiv.py" "$ROOT" "$BENCH/agno/S3-r2" "$BENCH/pydantic-ai-long/S3-r3" "$BENCH/fastmcp-sec/S3-r1" \
    || fail "the static pass gave a different answer on a real pair"
  ok "the same answer on every pair"
  ;;
*) fail "unknown part $PART" ;;
esac
