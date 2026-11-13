#!/usr/bin/env bash
# Proof that a change whose full run holds a failure trunk did not have is rejected, by name (failure_not_on_trunk),
# where the checker at HEAD let it land; and that a passing check is unchanged.
#
# Inputs (read-only):
#   pyd   cs-pyd J4 (/mnt/bench/fleet-bench/cs-pyd, a two-agent run of 2026-11-12 on pydantic-ai-long):
#         the candidate adds pydantic_ai_harness/approval_reviewer; the unchanged trunk test
#         test_capability_readme_links_source, parametrised over the capability directories, grows a case for it that
#         fails. The measured checker passed it, its next baseline recorded the case failed, and trunk went red.
#   pass  agno/S3-r2 J3 of the measured run (bench-freeze-0.1.0-b), single-run plan, lands (as fast-reject.sh pass)
#
#   build              the checker at e5c3280 (before: the parent of 6cccbd3, which added the rule; pinned, since HEAD has it
#                      now) and this tree's (after) as fleetd's repo image (verifier/repo/Dockerfile),
#                      tags fleet-verifier:unknown-before/-after, checker files checked against their source
#   pyd before|after   one check container of cs-pyd J4 with that image (fleetd's docker line, the run's limits, trunk's
#                      baseline from the run's cache)
#   pyd compare        before: pass, as the run recorded, the case failed in its next baseline; after: fail, the only
#                      reason failure_not_on_trunk naming exactly that case, so fleetd keeps no next baseline
#   pass before|after N   agno J3 with that image, pair N (alternate: before 1, after 1, before 2, after 2)
#   scan               every landed verification of the 7 fleet runs of bench-freeze-0.1.0-b (m010b/*/S3-r*) and the smokes
#                      cs-ag, cs-pyd, cs-fms: a failed or errored id, or a collection error, in its next baseline that its trunk
#                      baseline (rebuilt from the chain: inline, cached, landed next baselines) did not have; exactly one, cs-pyd J4
#   pass compare       every after: the same verdict, reasons, flags and evidence as every before, the same next baseline
#                      outcomes, no failure_not_on_trunk; mean total within 10 s of the befores'
#
# Run each part under the heavy-job cap, one at a time:  tools/capped.sh -m 3G scripts/proof/unknown-failure.sh PART [ARG] [N]
# Transcript: docs/proof/unknown-failure/
set -euo pipefail
echo 500 > /proc/self/oom_score_adj 2>/dev/null || true  # under memory pressure the kernel kills this proof, not a session
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
PROOF="$ROOT/docs/proof/unknown-failure"
PART=${1:?usage: unknown-failure.sh build | scan | pyd before|after|compare | pass before|after N | pass compare}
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

case "$PART" in
pyd) JOB=J4 RUN=/mnt/bench/fleet-bench/cs-pyd TESTS=tests LIMIT=930 DEPKEY=751bba81cb77b938 ;;
pass) JOB=J3 RUN=/mnt/bench/fleet-bench/m010b/agno/S3-r2 TESTS=libs/agno/tests/unit LIMIT=950 DEPKEY=e3b0c44298fc1c14 ;;
build|scan) ;;
*) fail "unknown part $PART" ;;
esac
CASE_ID="tests/harness/test_docs_parity.py::test_capability_readme_links_source[pydantic_ai_harness/approval_reviewer]"
W="$ROOT/.work/unknown-failure"
echo "  $(date -u +%FT%TZ); tree $(git -C "$ROOT" rev-parse --short HEAD) + uncommitted ($(git -C "$ROOT" status --porcelain | wc -l) paths); $(nproc) cores;" \
     "$(free -m | awk '/Mem/{print $7}') MB available; load $(cut -d' ' -f1-3 /proc/loadavg)"

run_check() { # run_check IMAGE NAME TRUNK CAND DEPS SPEC: one check container; full result in $W/NAME.out, kept as $PROOF/NAME.json
  local img=$1 name=$2 trunk=$3 cand=$4 deps=$5 spec=$6
  avail=$(free -m | awk '/^Mem:/ {print $7}')
  [ "$avail" -ge 3500 ] || fail "only ${avail} MB available: the container may take 3 GB"
  export FLEET_VERDICT_NONCE=$(head -c 16 /dev/urandom | od -An -tx1 | tr -d ' \n') FLEET_JOB=$JOB FLEET_ATTEMPT=1
  step "one check ($name) with $img ($(docker image inspect "$img" --format '{{.Id}}' | cut -c8-19))"
  local t0 rc=0
  t0=$(date +%s.%N)
  # internal/verify containerArgs with the run's config (verify_cpus 2, verify_memory 3g, verify_pids 1024, 1g /work)
  timeout 1100 docker run --rm --pull never --oom-score-adj=500 --name "fleet-unknown-failure-$name" \
    --init --user 0:0 --cap-drop ALL --cap-add SETUID --cap-add SETGID --cap-add KILL --security-opt no-new-privileges \
    --network none --read-only --tmpfs /tmp:rw,exec --tmpfs /work:rw,exec,size=1g --cpus 2 --memory 3g --pids-limit 1024 \
    -e FLEET_VERDICT_NONCE -e FLEET_JOB -e FLEET_ATTEMPT \
    -v "$trunk:/trunk:ro" -v "$cand:/cand:ro" -v "$deps:/deps:ro" -v "$spec:/spec.json:ro" \
    "$img" check > "$W/$name.out" 2> "$W/$name.err" || rc=$?
  echo "  container exit $rc after $(python3 -c "import time; print(round(time.time() - $t0, 1))") s (docker run to exit)"
  [ "$rc" = 0 ] || { tail -20 "$W/$name.err"; fail "the checker exited $rc"; }
  python3 - "$W/$name.out" "$PROOF/$name.json" "$FLEET_VERDICT_NONCE" <<'EOF' || fail "result of $name"
import hashlib, json, sys
d = json.load(open(sys.argv[1]))
assert d["nonce"] == sys.argv[3] and d["mode"] == "check", "not this attempt's result"
nb = d.get("next_baseline")
if nb is not None:  # reduced to what the comparison reads: its size, a hash of its outcomes, and every id not passing
    d["next_baseline"] = {"finished": nb.get("finished"), "outcomes": len(nb["outcomes"]),
                          "outcomes_sha256": hashlib.sha256(json.dumps(nb["outcomes"], sort_keys=True).encode()).hexdigest(),
                          "not_ok": {k: v for k, v in sorted(nb["outcomes"].items()) if v in ("failed", "error", "incomplete")},
                          "collect_errors": sorted(nb.get("collect_errors") or {})}
json.dump(d, open(sys.argv[2], "w"), indent=1)
t = d["timings"]
print(f"  verdict {d['verdict']}; reasons {[(r['code'], r.get('tests', [])[:3]) for r in d['reasons']]}")
print(f"  runs {[(r['run'], r['seconds']) for r in d['evidence'].get('runs', [])]}; total {t['total_seconds']} s")
print(f"  next baseline: {json.dumps(d['next_baseline'])[:400]}")
EOF
  ok "result kept as docs/proof/unknown-failure/$name.json (next_baseline reduced)"
}

real_check() { # real_check TAG NAME: the job's trunk, candidate, deps and trunk's baseline, from the run directory
  local tag=$1 name=$2 F="$RUN/fleet-repo/.fleet"
  read -r TRUNK CAND < <(python3 -c "import json,sys; j={x['id']: x for x in json.load(open(sys.argv[1]))}[sys.argv[2]]; print(j['base'], j['rebased'])" "$RUN/fleet-jobs.json" "$JOB")
  for p in "$F/trunk.git" "$F/cache/deps/$DEPKEY" "$F/cache/baseline/$TRUNK.json"; do
    [ -e "$p" ] || fail "missing input $p (read-only here)"
  done
  git -C "$F/trunk.git" cat-file -e "$CAND^{commit}" || fail "$JOB's candidate $CAND is not in trunk.git"
  echo "  ${RUN#/mnt/bench/fleet-bench/} $JOB: trunk $TRUNK, candidate $CAND (fleet-jobs.json base and rebased)"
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
  chmod -R a+rX "$W/trunk" "$W/cand" "$W/spec.json"
  run_check "fleet-verifier:$tag" "$name" "$W/trunk" "$W/cand" "$F/cache/deps/$DEPKEY" "$W/spec.json"
}

case "$PART" in
build)
  command -v docker >/dev/null || fail "needs docker"
  docker image inspect fleet-bench-base:dev >/dev/null 2>&1 || fail "needs fleet-bench-base:dev (bench/workloads/tools/Dockerfile.base)"
  ctx=$(mktemp -d "${TMPDIR:-/tmp}/unknown-failure-ctx.XXXXXX")
  trap 'rm -rf "$ctx"' EXIT
  step "build the checker at e5c3280 (the parent of 6cccbd3, which added failure_not_on_trunk) as fleet-verifier:unknown-before"
  git -C "$ROOT" archive e5c3280 verifier | tar -x -C "$ctx"
  docker build -q -f "$ctx/verifier/repo/Dockerfile" -t fleet-verifier:unknown-before "$ctx/verifier" >/dev/null
  step "build this tree's checker as fleet-verifier:unknown-after"
  docker build -q -f "$ROOT/verifier/repo/Dockerfile" -t fleet-verifier:unknown-after "$ROOT/verifier" >/dev/null
  for x in before:"$ctx/verifier" after:"$ROOT/verifier"; do
    tag=${x%%:*} src=${x#*:}
    for f in __main__.py runner.py verdict.py testdiff.py; do
      [ "$(docker run --rm --entrypoint sha256sum "fleet-verifier:unknown-$tag" /fleet/fleet_verifier/$f | cut -d' ' -f1)" = \
        "$(sha256sum "$src/fleet_verifier/$f" | cut -d' ' -f1)" ] || fail "unknown-$tag's $f is not the one it was built from"
    done
    ok "fleet-verifier:unknown-$tag $(docker image inspect "fleet-verifier:unknown-$tag" --format '{{.Id}}' | cut -c8-19): checker files match their source"
  done
  grep -q failure_not_on_trunk "$ctx/verifier/fleet_verifier/verdict.py" && fail "the before checker already has the rule"
  grep -q failure_not_on_trunk "$ROOT/verifier/fleet_verifier/verdict.py" || fail "the after checker has no rule"
  ok "before has no failure_not_on_trunk, after has it"
  ;;
scan)
  step "every landed verification of the measured run's fleet runs and the three smokes: a failure its trunk did not have?"
  python3 - <<'EOF' || fail "scan"
"""For every landed job: ids failed/error in the passing attempt's next_baseline (or its candidate run) that its trunk
baseline did not record as failed/error. Baselines rebuilt from the chain: inline 'baseline' docs, cached baselines,
and landed jobs' next_baseline keyed by their rebased commit."""
import glob, json, os, re, sys
BAD = ("failed", "error")
runs = sorted(glob.glob("/mnt/bench/fleet-bench/m010b/*/S3-r*")) + \
       [f"/mnt/bench/fleet-bench/{x}" for x in ("cs-ag", "cs-pyd", "cs-fms")]
tot = dict(runs=0, landed=0, scanned=0, no_next=0, no_base=0, incomplete_in_baselines=0)
hits, nonext = [], []
for run in runs:
    F = os.path.join(run, "fleet-repo/.fleet")
    if not os.path.isdir(F):
        continue  # the run's .log file
    tot["runs"] += 1
    jobs = {j["id"]: j for j in json.load(open(os.path.join(run, "fleet-jobs.json")))}
    docs = {}  # sha -> outcomes
    for p in glob.glob(os.path.join(F, "cache/baseline/*.json")):
        docs[os.path.basename(p)[:-5]] = json.load(open(p))
    vers = {}
    for p in sorted(glob.glob(os.path.join(F, "verify/J*-*.json"))):
        m = re.match(r"(J\d+)-(\d+)\.json", os.path.basename(p))
        if not m: continue
        d = json.load(open(p))
        vers.setdefault(m.group(1), []).append((int(m.group(2)), d))
        j = jobs.get(m.group(1))
        if d.get("baseline") and j and j.get("base"):
            docs.setdefault(j["base"], d["baseline"])
    for jid, j in jobs.items():
        if j.get("state") != "landed": continue
        att = [d for _, d in sorted(vers.get(jid, [])) if d.get("verdict") in ("pass", "needs_human")]
        if att and att[-1].get("next_baseline") and j.get("rebased"):
            docs.setdefault(j["rebased"], att[-1]["next_baseline"])
    for d in docs.values():
        if d.get("finished", True):
            tot["incomplete_in_baselines"] += sum(o == "incomplete" for o in d["outcomes"].values())
    for jid, j in sorted(jobs.items(), key=lambda kv: int(kv[0][1:])):
        if j.get("state") != "landed": continue
        tot["landed"] += 1
        att = [d for _, d in sorted(vers.get(jid, [])) if d.get("verdict") in ("pass", "needs_human")]
        if not att:
            print("  no passing attempt on file", run, jid); continue
        d = att[-1]
        nb = d.get("next_baseline")
        base = docs.get(j["base"])
        if base is None:
            tot["no_base"] += 1; print("  no baseline for", run, jid, j["base"]); continue
        if not nb:
            tot["no_next"] += 1
            c = d["evidence"]["pass_to_pass"]["counts"]
            nonext.append((run, jid, c, d.get("next_baseline_skipped")))
            continue
        tot["scanned"] += 1
        trunk_bad = {k for k, v in base["outcomes"].items() if v in BAD}
        for k, v in nb["outcomes"].items():
            if v in BAD and k not in trunk_bad:
                hits.append((run.split("fleet-bench/")[1], jid, k, v, base["outcomes"].get(k, "absent")))
        newce = set(nb.get("collect_errors") or {}) - set(base.get("collect_errors") or {})
        for k in newce:
            hits.append((run.split("fleet-bench/")[1], jid, "collect_error:" + k, "collect_error", "absent"))
print(tot)
print("hits:"); [print(" ", *h) for h in hits]
print("landed without next_baseline:"); [print(" ", *x) for x in nonext]

expect = [("cs-pyd", "J4", "tests/harness/test_docs_parity.py::test_capability_readme_links_source[pydantic_ai_harness/approval_reviewer]", "failed", "absent")]
assert tot["runs"] == 10 and tot["no_base"] == 0 and tot["landed"] == tot["scanned"] + tot["no_next"], tot
assert hits == expect, hits
print(f"  {tot['runs'] - 3} fleet (S3) runs of the 14 measured (the 7 plain-queue runs have no fleet verification) and the 3 smokes: "
      f"{tot['landed']} landed verifications, {tot['scanned']} with a next baseline; one held a failure its trunk baseline did not have: cs-pyd J4")
EOF
  ok "the only landed verification with a failure trunk did not have is cs-pyd J4"
  ;;
pyd)
  case "$CASE" in
  before|after) real_check "unknown-$CASE" "pyd-$CASE" ;;
  compare)
    step "cs-pyd J4: what landed with a failing test before, rejected by name after"
    [ -f "$PROOF/pyd-before.json" ] && [ -f "$PROOF/pyd-after.json" ] || fail "run pyd before and pyd after first"
    python3 - "$PROOF/pyd-before.json" "$PROOF/pyd-after.json" "$RUN/fleet-repo/.fleet/verify/J4-1.json" "$CASE_ID" <<'EOF' || fail "pyd compare"
import json, sys
b, a, m = (json.load(open(p)) for p in sys.argv[1:4])
case = sys.argv[4]
assert m["verdict"] == "pass" and m["next_baseline"]["outcomes"][case] == "failed", "the run's own record changed"
print(f"  the run's record (fleet-repo/.fleet/verify/J4-1.json): verdict pass, p2p counts {m['evidence']['pass_to_pass']['counts']}, "
      f"next baseline has {case} failed")
assert b["verdict"] == "pass" and b["reasons"] == [], (b["verdict"], b["reasons"])
assert b["next_baseline"]["not_ok"] == {case: "failed"}, b["next_baseline"]["not_ok"]
assert b["evidence"]["run_plan"] == m["evidence"]["run_plan"], (b["evidence"]["run_plan"], m["evidence"]["run_plan"])
print(f"  before (e5c3280's checker): verdict pass, no reason, next baseline not passing: {b['next_baseline']['not_ok']} (reproduces the run)")
assert a["verdict"] == "fail", a["verdict"]
assert [r["code"] for r in a["reasons"]] == ["failure_not_on_trunk"], a["reasons"]
r = a["reasons"][0]
assert r["tests"] == [case], r["tests"]
rows = a["evidence"]["failure_not_on_trunk"]
assert [(x["id"], x["baseline"], x["candidate"]) for x in rows] == [(case, "absent", "failed")], rows
assert rows[0]["message"], "no failure text for the agent"
print(f"  after: verdict fail; one reason failure_not_on_trunk naming exactly {r['tests']}")
print(f"  the agent reads: {r['message']}")
print(f"  with the failure: {rows[0]['message'][:300]!r}")
# fleetd keeps a next baseline only from a pass or needs_human (internal/verify/verify.go offerNext): none from this
print(f"  fleetd keeps no next baseline: verdict {a['verdict']} (offerNext stores one only for pass or needs_human; TestNothingIsKeptThatCouldNotLandOrDoesNotTransfer, run below)")
assert a["evidence"]["run_plan"] == b["evidence"]["run_plan"]
print(f"  same run plan {a['evidence']['run_plan']}; total before {b['timings']['total_seconds']} s, after {a['timings']['total_seconds']} s")
rr = a.get("rerun") or {}
assert rr.get("final") and rr["tests"][case]["rerun"] == "failed", rr  # the second look (check-cost): failed again on its own
print(f"  the checker ran {case} again on its own: {rr['tests'][case]['rerun']}; the rejection is final (rerun.final), no lane retry"
      + (f"; tree A stopped {a['evidence']['stopped_early']['after_seconds']} s in on it" if "stopped_early" in a["evidence"] else ""))
EOF
    (cd "$ROOT" && go test -count=1 -run 'TestFailureNotOnTrunkNamesTheTestAndIsRetried|TestNothingIsKeptThatCouldNotLandOrDoesNotTransfer|TestCheckerRerunReachesTheVerdict' ./internal/verify/) || fail "the lane's half"
    ok "cs-pyd J4: pass with a failing test before; rejected naming exactly that test after, final once it failed again on its own"
    ;;
  *) fail "pyd before|after|compare" ;;
  esac
  ;;
pass)
  if [ "$CASE" != compare ]; then
    [ "$CASE" = before ] || [ "$CASE" = after ] || fail "pass before|after N, or pass compare"
    [ -n "$N" ] || fail "which pair? pass $CASE N"
    real_check "unknown-$CASE" "pass-$CASE-$N"
    exit 0
  fi
  step "a passing check (agno S3-r2 J3): the same verdict, evidence and next baseline; the same time (pairs alternating)"
  python3 - "$PROOF" "$RUN/fleet-repo/.fleet/verify/$JOB-1.json" <<'EOF' || fail "pass compare"
import glob, json, os, sys
load = lambda kind: [json.load(open(p)) for p in sorted(glob.glob(os.path.join(sys.argv[1], f"pass-{kind}-*.json")))]  # noqa: E731
before, after = load("before"), load("after")
m = json.load(open(sys.argv[2]))
assert before and len(before) == len(after), (len(before), len(after))
ev = lambda d: {"verdict": d["verdict"], "reasons": d["reasons"], "flags": d["flags"],  # noqa: E731
                "run_plan": d["evidence"]["run_plan"], "not_tests": d["evidence"]["not_tests"],
                "fail_to_pass": sorted(r["test"] for r in d["evidence"]["fail_to_pass"]),
                "anti_vacuity": d["evidence"]["anti_vacuity"], "pass_to_pass_failed": d["evidence"]["pass_to_pass"]["failed"],
                "pass_to_pass_counts": d["evidence"]["pass_to_pass"]["counts"],
                "baseline_lost": d["evidence"]["baseline_lost"], "baseline_removed": d["evidence"]["baseline_removed"],
                "runs": [(r["run"], r["tree"], r["targets"]) for r in d["evidence"]["runs"]]}
nb = lambda d: {k: d["next_baseline"][k] for k in ("finished", "outcomes", "outcomes_sha256", "not_ok", "collect_errors")}  # noqa: E731
for a in after:
    for ref in before:
        for k in ev(ref):
            assert ev(ref)[k] == ev(a)[k], f"{k} differs: {ev(ref)[k]!r} != {ev(a)[k]!r}"
        assert nb(ref) == nb(a), (nb(ref), nb(a))
    assert a["verdict"] == "pass" and a["evidence"]["failure_not_on_trunk"] == [], a["evidence"]["failure_not_on_trunk"]
for k in ev(before[0]):
    print(f"  same {k} in every run: {json.dumps(ev(before[0])[k])[:120]}")
print(f"  same next baseline in every run: {json.dumps(nb(before[0]))[:200]}")
assert m["verdict"] == before[0]["verdict"] and m["evidence"]["pass_to_pass"]["counts"] == ev(before[0])["pass_to_pass_counts"]
print(f"  and the measured run's own record agrees: verdict {m['verdict']}, counts {m['evidence']['pass_to_pass']['counts']}")
print(f"  failure_not_on_trunk after: [] in every run")
for n, (b, a) in enumerate(zip(before, after), 1):
    tb, ta = b["timings"]["total_seconds"], a["timings"]["total_seconds"]
    print(f"  pair {n}: total before {tb} s, after {ta} s ({ta - tb:+.1f} s); compare {b['timings']['compare_seconds']} -> {a['timings']['compare_seconds']} s")
mb = sum(b["timings"]["total_seconds"] for b in before) / len(before)
ma = sum(a["timings"]["total_seconds"] for a in after) / len(after)
print(f"  mean total: before {mb:.1f} s, after {ma:.1f} s ({ma - mb:+.1f} s)")
assert abs(ma - mb) <= 10, "a passing check's time moved by more than 10 s"
EOF
  ok "same verdict, evidence and next baseline; within 10 s"
  ;;
esac
