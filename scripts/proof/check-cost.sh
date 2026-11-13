#!/usr/bin/env bash
# Proof that one fleet check costs less outside its test runs and that a rejection a flaky test could explain is settled
# inside the check instead of by the lane repeating the whole verification, with nothing landing on less evidence.
#
# Inputs: real jobs of the pilot run of 2026-11-12 (p010c/pydantic-ai-long/S3, read-only), as verify-overhead.sh uses
# the measured run's:
#   J5  lands: trunk 7ffe9f85 (J3 landed), candidate e6720a67; measured 188.52 s (static 8.02, plan 12.58, runner setup
#       28.03, trees 3.13, tree A 118.91, run B 17.70)
#   J4  rejected twice for the same failure_not_on_trunk (a parameter case generated from the file it adds): 189.48 s and
#       191.15 s, then rejected (fleet-repo/.fleet/verify/J4-1.json, J4-2.json)
#
#   build              the checker at fd6b349 (before: git archive, never HEAD) and this tree's, as fleetd's repo image:
#                      fleet-verifier:checkcost-before / -after; this tree's default image as fleet-verifier:checkcost
#                      and its deps image (the toy part's fleetd uses them); fleet and fleetd from this tree
#   pass before|after N   one check of J5 with that image, pair N (run them alternating: before 1, after 1, before 2, ...)
#   pass compare       every after against every before: same verdict, reasons, flags, plan, runs, evidence and next
#                      baseline; runner setup under 8 s and the plan under 3 s per check; the seconds of each step
#   j4                 one check of J4 with the after image: rejected with the measured reason naming the measured test,
#                      the failing test rerun once on its own and failing again, the rejection final (rerun.final: fleetd
#                      does not retry it), against the measured 189.48 + 191.15 s
#   equiv              the static pass and the run plan before (fd6b349) and after on every job pair of four real runs, on
#                      the host: the same answer on every pair (scripts/proof/check_cost_equiv.py)
#   toy                a real fleetd with this tree's checker on a toy repo, three agents:
#                        alice  a test that fails in the check's first run only, then passes: lands in one verification,
#                               the test named flaky in the job, the event log and `fleet land status`
#                        bob    a real failure: rejected after the test failed again on its own, one verification
#                               (retry rerun_in_check), not the lane's second one
#                        carol  a new test leaves state behind that breaks a trunk test beside it, which passes on its own:
#                               the whole suite runs again in the same check, fails again, rejected, not flaky
#
# Run each part under the heavy-job cap, one at a time:  tools/capped.sh -m 4G scripts/proof/check-cost.sh PART [ARG...]
# Transcript: docs/proof/check-cost/
set -euo pipefail
echo 500 > /proc/self/oom_score_adj 2>/dev/null || true  # under memory pressure the kernel kills this proof, not a session
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
PROOF="$ROOT/docs/proof/check-cost"
PART=${1:?usage: check-cost.sh build|pass before|after N|pass compare|j4|equiv|toy}
ARG=${2:-}
N=${3:-}
if [ -z "${FLEET_PROOF_INNER:-}" ]; then
  mkdir -p "$PROOF"
  FLEET_PROOF_INNER=1 "$0" "$@" 2>&1 | tee "$PROOF/transcript-$PART${ARG:+-$ARG}${N:+-$N}.txt"
  exit "${PIPESTATUS[0]}"
fi
step() { printf '\n=== %s\n' "$*"; }
ok() { printf '  ok: %s\n' "$*"; }
fail() { echo "FAIL: $*" >&2; exit 1; }

BEFORE=fd6b349
RUN=/mnt/bench/fleet-bench/p010c/pydantic-ai-long/S3
F=$RUN/fleet-repo/.fleet
DEPS=$F/cache/deps/751bba81cb77b938
TESTS=tests LIMIT=930
W="$ROOT/.work/check-cost/proof"
echo "  $(date -u +%FT%TZ); tree $(git -C "$ROOT" rev-parse --short HEAD) + uncommitted ($(git -C "$ROOT" status --porcelain | wc -l) paths); $(nproc) cores;" \
     "$(free -m | awk '/Mem/{print $7}') MB available; load $(cut -d' ' -f1-3 /proc/loadavg)"

job() { # job ID: sets TRUNK and CAND from the run's own record of that job
  read -r TRUNK CAND < <(python3 - "$RUN/fleet-jobs.json" "$1" <<'EOF'
import json, sys
j = {x["id"]: x for x in json.load(open(sys.argv[1]))}[sys.argv[2]]
print(j["base"], j["rebased"])
EOF
)
}

export_tree() { # export_tree NAME SHA: $W/NAME is the commit's tree, as fleetd's export makes it; kept while the sha matches
  local n=$1 sha=$2
  if [ "$(cat "$W/$n.sha" 2>/dev/null)" != "$sha" ]; then
    [ -d "$W/$n" ] && chmod -R u+rwX "$W/$n" && rm -rf "${W:?}/${n:?}"
    mkdir -p "$W/$n"
    git -C "$F/trunk.git" archive "$sha" | tar -x -C "$W/$n"
    echo "$sha" > "$W/$n.sha"
  fi
}

check() { # check TAG NAME JOB: one check container of JOB with fleetd's docker line and the run's limits; $PROOF/NAME.json
  local tag=$1 name=$2 id=$3
  docker image inspect "fleet-verifier:$tag" >/dev/null 2>&1 || fail "no image fleet-verifier:$tag: run the build part first"
  avail=$(free -m | awk '/^Mem:/ {print $7}')
  [ "$avail" -ge 3500 ] || fail "only ${avail} MB available: the container may take 3 GB"
  job "$id"
  for p in "$F/trunk.git" "$DEPS" "$F/cache/baseline/$TRUNK.json"; do [ -e "$p" ] || fail "missing input $p"; done
  mkdir -p "$W"
  export_tree trunk "$TRUNK"
  export_tree "cand-$id" "$CAND"
  python3 - "$F/cache/baseline/$TRUNK.json" "$W/spec.json" "$TESTS" "$LIMIT" <<'EOF'
import json, sys
# fleetd's writeSpec: the run's test path, no declared checks, the run's limit (config.json), trunk's cached baseline
json.dump({"test_paths": [sys.argv[3]], "declared_checks": [], "timeout_seconds": int(sys.argv[4]),
           "baseline": json.load(open(sys.argv[1]))}, open(sys.argv[2], "w"))
EOF
  chmod -R a+rX "$W"
  export FLEET_VERDICT_NONCE=$(head -c 16 /dev/urandom | od -An -tx1 | tr -d ' \n') FLEET_JOB=$id FLEET_ATTEMPT=1
  step "one check of $id (trunk ${TRUNK:0:8}, candidate ${CAND:0:8}) with fleet-verifier:$tag ($(docker image inspect "fleet-verifier:$tag" --format '{{.Id}}' | cut -c8-19))"
  local t0 rc=0
  t0=$(date +%s)
  # internal/verify containerArgs with the run's config (verify_cpus 2, verify_memory 3g, verify_pids 1024, 1g /work)
  timeout 1100 docker run --rm --pull never --oom-score-adj=500 --name "fleet-check-cost-$name" \
    --init --user 0:0 --cap-drop ALL --cap-add SETUID --cap-add SETGID --cap-add KILL --security-opt no-new-privileges \
    --network none --read-only --tmpfs /tmp:rw,exec --tmpfs /work:rw,exec,size=1g --cpus 2 --memory 3g --pids-limit 1024 \
    -e FLEET_VERDICT_NONCE -e FLEET_JOB -e FLEET_ATTEMPT \
    -v "$W/trunk:/trunk:ro" -v "$W/cand-$id:/cand:ro" -v "$DEPS:/deps:ro" -v "$W/spec.json:/spec.json:ro" \
    "fleet-verifier:$tag" check > "$W/$name.out" 2> "$W/$name.err" || rc=$?
  echo "  container exit $rc after $(( $(date +%s) - t0 )) s"
  [ "$rc" = 0 ] || { tail -20 "$W/$name.err"; fail "the checker exited $rc"; }
  python3 - "$W/$name.out" "$PROOF/$name.json" "$FLEET_VERDICT_NONCE" <<'EOF' || fail "result of $name"
import hashlib, json, sys
d = json.load(open(sys.argv[1]))
assert d["nonce"] == sys.argv[3] and d["mode"] == "check", "not this attempt's result"
nb = d.pop("next_baseline", None)  # ~1 MB of outcomes: kept as a digest of what it says
d["next_baseline_digest"] = nb and hashlib.sha256(json.dumps({k: nb[k] for k in ("outcomes", "collect_errors", "finished")}, sort_keys=True).encode()).hexdigest()
d["next_baseline_tests"] = nb and len(nb["outcomes"])
json.dump(d, open(sys.argv[2], "w"), indent=1)
t = d["timings"]
print(f"  verdict {d['verdict']} {[r['code'] for r in d['reasons']]}; runs {[(r['run'], r['seconds']) for r in d['evidence']['runs']]}")
print(f"  timings {t}")
EOF
  ok "result kept as docs/proof/check-cost/$name.json (next baseline as a digest)"
}

case "$PART" in
build)
  command -v docker >/dev/null || fail "needs docker"
  docker image inspect fleet-bench-base:dev >/dev/null 2>&1 || fail "needs fleet-bench-base:dev (bench/workloads/tools/Dockerfile.base)"
  ctx=$(mktemp -d "${TMPDIR:-/tmp}/check-cost-ctx.XXXXXX")
  trap 'rm -rf "$ctx"' EXIT
  step "build the checker at $BEFORE (git archive) as fleet-verifier:checkcost-before"
  git -C "$ROOT" archive "$BEFORE" verifier | tar -x -C "$ctx"
  docker build -q -f "$ctx/verifier/repo/Dockerfile" -t fleet-verifier:checkcost-before "$ctx/verifier" >/dev/null
  step "build this tree's checker as fleet-verifier:checkcost-after (repo image) and :checkcost (default image, with its deps image)"
  docker build -q -f "$ROOT/verifier/repo/Dockerfile" -t fleet-verifier:checkcost-after "$ROOT/verifier" >/dev/null
  docker build -q -t fleet-verifier:checkcost "$ROOT/verifier" >/dev/null
  docker build -q --target deps -t fleet-verifier-deps:checkcost "$ROOT/verifier" >/dev/null
  for x in checkcost-before:"$ctx/verifier" checkcost-after:"$ROOT/verifier" checkcost:"$ROOT/verifier"; do
    tag=${x%%:*} src=${x#*:}
    for f in __main__.py runner.py verdict.py testdiff.py trees.py; do
      [ "$(docker run --rm --entrypoint sha256sum "fleet-verifier:$tag" /fleet/fleet_verifier/$f | cut -d' ' -f1)" = \
        "$(sha256sum "$src/fleet_verifier/$f" | cut -d' ' -f1)" ] || fail "$tag's $f is not the one it was built from"
    done
    ok "fleet-verifier:$tag $(docker image inspect "fleet-verifier:$tag" --format '{{.Id}}' | cut -c8-19): checker files match their source"
  done
  grep -q "class Look" "$ctx/verifier/fleet_verifier/__main__.py" && fail "the before checker already has the second look"
  grep -q "class Look" "$ROOT/verifier/fleet_verifier/__main__.py" || fail "the after checker has no second look"
  ok "before ($BEFORE) has no second look, after has it"
  mkdir -p "$W/bin"
  (cd "$ROOT" && go build -o "$W/bin/" ./cmd/fleet ./cmd/fleetd) || fail "go build"
  ok "fleet and fleetd built from this tree into .work/check-cost/proof/bin"
  ;;
pass)
  case "$ARG" in
  before|after)
    [ -n "$N" ] || fail "which pair? pass $ARG N"
    check "checkcost-$ARG" "pass-$ARG-$N" J5
    ;;
  compare)
    step "J5: the same check, before and after; the seconds of each step"
    python3 - "$PROOF" "$F/verify/J5-1.json" <<'EOF' || fail "pass compare"
import glob, json, os, sys
proof = sys.argv[1]
load = lambda pat: [json.load(open(p)) for p in sorted(glob.glob(os.path.join(proof, pat)))]  # noqa: E731
before, after = load("pass-before-*.json"), load("pass-after-*.json")
assert before and after and len(before) == len(after), (len(before), len(after))
ev = lambda d: {"verdict": d["verdict"], "reasons": d["reasons"], "flags": d["flags"], "run_plan": d["evidence"]["run_plan"],  # noqa: E731
                "not_tests": d["evidence"]["not_tests"], "fail_to_pass": d["evidence"]["fail_to_pass"],
                "pass_to_pass": d["evidence"]["pass_to_pass"], "anti_vacuity": d["evidence"]["anti_vacuity"],
                "failure_not_on_trunk": d["evidence"]["failure_not_on_trunk"], "baseline_lost": d["evidence"]["baseline_lost"],
                "runs": [(r["run"], r["tree"], r["targets"]) for r in d["evidence"]["runs"]],
                "next_baseline": (d["next_baseline_digest"], d["next_baseline_tests"]), "rerun": d.get("rerun")}
ref = ev(before[0])
for d in before + after:
    for k, v in ev(d).items():
        assert v == ref[k], f"{k} differs: {json.dumps(v)[:300]} != {json.dumps(ref[k])[:300]}"
for k in ref:
    print(f"  same {k}: {json.dumps(ref[k])[:140]}")
assert ref["verdict"] == "pass" and ref["rerun"] is None and ref["next_baseline"][1] > 1000
m = json.load(open(sys.argv[2]))
assert m["verdict"] == "pass" and [r["code"] for r in m["reasons"]] == [], "the measured run's J5 did not pass"
keys = ["static_seconds", "plan_seconds", "runner_setup_seconds", "trees_seconds", "tree_a_seconds", "fail_to_pass_trunk_seconds",
        "compare_seconds", "total_seconds"]
outside = lambda d: d["timings"]["total_seconds"] - sum(r["seconds"] for r in d["evidence"]["runs"])  # noqa: E731
mean = lambda ds, f: sum(f(d) for d in ds) / len(ds)  # noqa: E731
print(f"\n  seconds per step, J5 ({len(before)} before and {len(after)} after, alternating on this box; the pilot's own check beside)")
print(f"  {'step':28} {'pilot':>8} {'before':>8} {'after':>8} {'change':>8}   each before / each after")
for k in keys + ["outside the runs"]:
    f = outside if k == "outside the runs" else (lambda d, k=k: d["timings"][k])
    b, a = mean(before, f), mean(after, f)
    print(f"  {k:28} {f(m):8.2f} {b:8.2f} {a:8.2f} {a - b:+8.2f}   {[round(f(d), 2) for d in before]} / {[round(f(d), 2) for d in after]}")
assert all(d["timings"]["runner_setup_seconds"] < 8 for d in after), "runner setup is not under 8 s per check"
assert all(d["timings"]["plan_seconds"] < 3 for d in after), "the plan is not under 3 s per check"
assert mean(after, outside) < mean(before, outside) - 25, "the time outside the test runs did not drop by 25 s"
EOF
    ok "same verdict, evidence and next baseline; runner setup under 8 s and the plan under 3 s in every after"
    ;;
  *) fail "pass before|after N, or pass compare" ;;
  esac
  ;;
j4)
  check checkcost-after j4-after J4
  step "J4: one check, the failing test rerun once on its own, rejected for good"
  python3 - "$PROOF/j4-after.json" "$F/verify/J4-1.json" "$F/verify/J4-2.json" <<'EOF' || fail "j4"
import json, sys
a, m1, m2 = (json.load(open(p)) for p in sys.argv[1:])
codes = lambda d: [r["code"] for r in d["reasons"]]  # noqa: E731
named = lambda d: sorted(t for r in d["reasons"] for t in r.get("tests", []))  # noqa: E731
print(f"  pilot: attempt 1 {m1['verdict']} {codes(m1)} {named(m1)} {m1['timings']['total_seconds']} s; "
      f"attempt 2 (the lane's retry) {m2['verdict']} {codes(m2)} {m2['timings']['total_seconds']} s")
print(f"  after: {a['verdict']} {codes(a)} {named(a)} {a['timings']['total_seconds']} s")
assert a["verdict"] == m1["verdict"] == m2["verdict"] == "fail"
assert codes(a) == codes(m1) == ["failure_not_on_trunk"] and named(a) == named(m1) == named(m2), (codes(a), named(a))
rr = a["rerun"]
assert rr["final"] and not rr["full_rerun"] and rr["flaky"] == [], rr
assert sorted(rr["tests"]) == named(m1) and all(t["first"] == "failed" and t["rerun"] == "failed" for t in rr["tests"].values()), rr["tests"]
reruns = [r for r in a["evidence"]["runs"] if r["run"] == "A:rerun"]
assert len(reruns) == 1 and sorted(reruns[0]["targets"]) == named(m1) and not any(r["run"].endswith(":again") for r in a["evidence"]["runs"])
print(f"  runs: {[(r['run'], r['seconds'], 'stopped' if r.get('stopped_early') else ('suite' if r['full'] else r['targets'])) for r in a['evidence']['runs']]}")
if "stopped_early" in a["evidence"]:
    st = a["evidence"]["stopped_early"]
    print(f"  tree A stopped {st['after_seconds']} s in on {sorted(st['hits'])} ({st['baseline_passed_not_run']} of trunk's passing tests not run)")
t = next(iter(rr["tests"].values()))
print(f"  the rerun: {t['first']} then {t['rerun']}: {t['rerun_message'].splitlines()[0][:160]}")
print(f"  rerun.final: fleetd rejects it at once (queue.MayBeFlaky false: TestCheckerRerunReachesTheVerdict, TestCheckerRerunFailIsFinal)")
was = m1["timings"]["total_seconds"] + m2["timings"]["total_seconds"]
print(f"  lane time for this rejection: {was:.2f} s (two checks) -> {a['timings']['total_seconds']:.2f} s (one), {was - a['timings']['total_seconds']:.0f} s less")
assert a["timings"]["total_seconds"] < m1["timings"]["total_seconds"], "one check is not even shorter than the pilot's first"
EOF
  ok "the same rejection naming the same test, settled in one check"
  ;;
equiv)
  step "the static pass and the run plan before ($BEFORE) and after on every job pair of four real runs, on the host"
  BENCH=/mnt/bench/fleet-bench
  runs=("$RUN" "$BENCH/m010b/pydantic-ai-long/S3-r3" "$BENCH/m010b/agno/S3-r2" "$BENCH/m010b/fastmcp-sec/S3-r1")
  for r in "${runs[@]}"; do [ -d "$r/fleet-repo/.fleet/trunk.git" ] || fail "missing $r"; done
  mkdir -p "$ROOT/.work"
  python3 -I "$ROOT/scripts/proof/check_cost_equiv.py" "$ROOT" "${runs[@]}" || fail "a different answer on a real pair"
  ok "the same analysis, plan and import set on every pair"
  ;;
toy)
  FLEET="$W/bin/fleet" FLEETD="$W/bin/fleetd" DPID="" LABEL=none OUT="$W/toy-out"
  [ -x "$FLEETD" ] || fail "no fleetd in $W/bin: run the build part"
  docker image inspect fleet-verifier:checkcost >/dev/null 2>&1 || fail "no image fleet-verifier:checkcost: run the build part"
  command -v jq >/dev/null || fail "needs jq"
  cleanup() {
    [ -n "$DPID" ] && kill "$DPID" 2>/dev/null || true
    local left; left=$(docker ps -aq --filter "label=fleet.dir=$LABEL" 2>/dev/null || true)
    [ -n "$left" ] && docker rm -f $left >/dev/null 2>&1 || true
  }
  trap cleanup EXIT
  jcheck() { jq -e "$2" "$3" >/dev/null || { jq -c . "$3" | cut -c1-2500; fail "$1 [jq: $2]"; }; ok "$1"; }
  T="$W/toy-$$"
  rm -rf "$OUT" && mkdir -p "$OUT" "$T/pkg" "$T/tests"
  step "a real fleetd (this tree) with this tree's checker (fleet-verifier:checkcost) on a toy repo"
  printf 'def add(a, b):\n    return a + b\n' > "$T/pkg/core.py"
  printf 'def mul(a, b):\n    return a * b\n' > "$T/pkg/other.py"
  printf 'PRECISION = None\n\n\ndef show(x):\n    return str(round(x, PRECISION) if PRECISION is not None else x)\n' > "$T/pkg/fmt.py"
  : > "$T/pkg/__init__.py"
  printf '[project]\nname = "toy"\nversion = "0"\ndependencies = []\n' > "$T/pyproject.toml"
  printf 'from pkg.core import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n' > "$T/tests/test_core.py"
  printf 'from pkg.other import mul\n\n\ndef test_mul():\n    assert mul(2, 3) == 6\n' > "$T/tests/test_other.py"
  printf 'from pkg.fmt import show\n\n\ndef test_show():\n    assert show(1.5) == "1.5"\n' > "$T/tests/test_fmt.py"
  # a slow tail, so the early stop has a suite left to cut
  python3 -c "print('import time\n\n' + ''.join(f'def test_slow_{i}():\n    time.sleep(0.5)\n\n' for i in range(12)))" > "$T/tests/test_zz.py"
  git -C "$T" init -q -b main && git -C "$T" add -A && git -C "$T" -c user.name=human -c user.email=h@x commit -qm toy
  "$FLEET" init --repo "$T" --json > "$OUT/init.json"
  export FLEET_DIR="$T/.fleet"
  D="$FLEET_DIR"; LABEL=$(printf %s "$D" | sha256sum | cut -c1-12)
  jq --arg vd "$ROOT/verifier" '.verifier_tag="checkcost" | .verifier_dir=$vd | .verify_timeout="5m" | .verify_memory="1g" | .verify_work_tmpfs="256m" | .test_paths=["tests"] | .allow_path_landing=true' \
    "$D/config.json" > "$OUT/cfg.json" && cp "$OUT/cfg.json" "$D/config.json"
  "$FLEETD" --dir "$D" 2>>"$OUT/fleetd.log" &
  DPID=$!
  for _ in $(seq 150); do "$FLEET" status --json 2>/dev/null | jq -e '.last_event_id > 0' >/dev/null && break; sleep 0.2; done
  "$FLEET" status --json | jq -e '.last_event_id > 0' >/dev/null || fail "fleetd did not come up"
  ok "fleetd up (pid $DPID), trunk $(git --git-dir "$D/trunk.git" rev-parse --short refs/heads/main)"
  as() { local who=$1; shift; FLEET_TOKEN=$(cat "$OUT/tok-$who") "$FLEET" "$@"; }
  for a in alice bob carol; do
    "$FLEET" agent register "$a" --json | jq -r .token > "$OUT/tok-$a"
    git clone -q "$D/trunk.git" "$W/ws-$$-$a"; git -C "$W/ws-$$-$a" config user.name "$a"; git -C "$W/ws-$$-$a" config user.email "$a@x"
  done
  land() { # land WHO NAME PATH...: lease, commit what WHO wrote, submit, wait; the settled job in $OUT/NAME.json
    local who=$1 name=$2; shift 2
    local args=(); for p in "$@"; do case "$p" in new:*) args+=(--new-path "${p#new:}");; *) args+=(--path "$p");; esac; done
    git -C "$W/ws-$$-$who" fetch -q origin && git -C "$W/ws-$$-$who" rebase -q origin/main 2>/dev/null || true
    as "$who" lease acquire --goal "$name" "${args[@]}" --json > "$OUT/$name-lease.json" || fail "$name: lease"
    git -C "$W/ws-$$-$who" add -A; git -C "$W/ws-$$-$who" commit -qm "$name"
    as "$who" land submit --workspace "$W/ws-$$-$who" --lease "$(jq -r .lease.id "$OUT/$name-lease.json")" --json > "$OUT/$name-submit.json" || fail "$name: submit"
    local id; id=$(jq -r .job.id "$OUT/$name-submit.json")
    set +e; as "$who" land wait "$id" --timeout 8m --json > "$OUT/$name.json"; local rc=$?; set -e
    echo "  [$name] $id exit=$rc $(jq -c '{state: .job.state, attempt: .job.attempt, verdict: .job.verdict.verdict, codes: .job.verdict.codes, rerun: .job.verdict.rerun, flaky: .job.flaky, retry: .job.rejection.retry}' "$OUT/$name.json")"
    as "$who" lease release --all --json >/dev/null || true
    R=$(ls "$D/verify/$id"-*.json | tail -1)
    echo "    checker: runs $(jq -c '[.evidence.runs[] | [.run, .seconds]]' "$R"); rerun $(jq -c '.rerun | {final, full_rerun, flaky, tests}' "$R" | cut -c1-600)"
  }

  step "bob: mul() really broken: the test fails again on its own; rejected in one verification"
  printf 'def mul(a, b):\n    """Multiply."""\n    return a * b + 1\n' > "$W/ws-$$-bob/pkg/other.py"
  land bob broken pkg/other.py
  jcheck "bob is rejected after one verification, retry path rerun_in_check, naming test_mul" \
    '.job.state=="rejected" and .job.attempt==1 and .job.rejection.reason=="verification_failed" and .job.rejection.retry=="rerun_in_check"
     and .job.verdict.rerun==true and ([.job.verdict.failing[].id]==["tests/test_other.py::test_mul"]) and ((.job.flaky // [])==[])' "$OUT/broken.json"
  R=$(ls "$D/verify/$(jq -r .job.id "$OUT/broken.json")"-*.json)
  [ "$(echo "$R" | wc -l)" = 1 ] || fail "bob's job has more than one verification: $R"
  jcheck "the checker: stopped on test_mul, ran it alone, it failed again; no second full run" \
    '([.evidence.runs[].run]==["A","A:rerun"]) and .rerun.final and (.rerun.full_rerun|not) and .rerun.tests["tests/test_other.py::test_mul"].rerun=="failed"' "$R"

  step "carol: her new test leaves PRECISION set, which breaks trunk's test_show beside it; alone it passes"
  printf 'PRECISION = None\n\n\ndef set_precision(n):\n    global PRECISION\n    PRECISION = n\n\n\ndef show(x):\n    return str(round(x, PRECISION) if PRECISION is not None else x)\n' > "$W/ws-$$-carol/pkg/fmt.py"
  printf 'from pkg import fmt\n\n\ndef test_precision():\n    fmt.set_precision(0)  # never restored\n    assert fmt.show(1.4) == "1.0"\n' > "$W/ws-$$-carol/tests/test_a_fmt.py"
  land carol polluting pkg/fmt.py new:tests/test_a_fmt.py
  jcheck "carol is rejected after one verification, naming test_show, which is not called flaky" \
    '.job.state=="rejected" and .job.attempt==1 and .job.rejection.retry=="rerun_in_check" and ([.job.verdict.failing[].id]==["tests/test_fmt.py::test_show"]) and ((.job.flaky // [])==[])' "$OUT/polluting.json"
  R=$(ls "$D/verify/$(jq -r .job.id "$OUT/polluting.json")"-*.json)
  jcheck "the checker: test_show passed alone, so the suite ran again in full, and test_show failed there again" \
    '([.evidence.runs[].run]|index("A:rerun")!=null and index("A:again")!=null) and .rerun.final and .rerun.full_rerun and .rerun.flaky==[]
     and .rerun.tests["tests/test_fmt.py::test_show"].rerun=="passed" and .rerun.tests["tests/test_fmt.py::test_show"].again=="failed"' "$R"
  echo "  (landing on the test passing alone would have put a change on trunk that breaks test_show: the second full run is what stops it)"
  # alice goes last: her stand-in flake lands on trunk and would be in every later check's first run
  step "alice: add() is wrong in the check's first run only (a tree named A; a stand-in for a flaky failure the next run does not see)"
  cat > "$W/ws-$$-alice/pkg/core.py" <<'PY'
import os

# Stand-in for a flaky failure: wrong in the first run of a check (the checker builds that tree at .../A), right in any
# later run. A real flake is random; this one is deterministic so the proof can assert what happens.
_FIRST_RUN = os.path.basename(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))) == "A"


def add(a, b):
    """Add two numbers."""
    return 0 if _FIRST_RUN else a + b
PY
  land alice flaky pkg/core.py
  jcheck "alice lands after one verification, the test named flaky" \
    '.job.state=="landed" and .job.attempt==1 and .job.flaky==["tests/test_core.py::test_add"] and .job.verdict.verdict=="pass" and .job.verdict.rerun==true' "$OUT/flaky.json"
  id=$(jq -r .job.id "$OUT/flaky.json")
  R="$D/verify/$id-1.json"
  jcheck "the checker: stopped on test_add, ran it alone (passed), then the suite again (passed); both outcomes kept" \
    '([.evidence.runs[].run]==["A","A:rerun","A:again"]) and .evidence.runs[0].stopped_early and .rerun.final and .rerun.full_rerun
     and .rerun.tests["tests/test_core.py::test_add"].first=="failed" and .rerun.tests["tests/test_core.py::test_add"].rerun=="passed"
     and .rerun.tests["tests/test_core.py::test_add"].again=="passed" and .next_baseline.finished' "$R"
  "$FLEET" events --json > "$OUT/events.json"
  jq -e --arg j "$id" '[.[] | select(.type=="job_verify_result" and .payload.job==$j)] | length==1 and (.[0].payload.flaky==["tests/test_core.py::test_add"])
                        and (.[0].payload.verdict.flaky==["tests/test_core.py::test_add"])' "$OUT/events.json" >/dev/null \
    || { jq -c --arg j "$id" '[.[] | select(.payload.job==$j)]' "$OUT/events.json" | cut -c1-1500; fail "the event log does not carry the flaky test on the one verify result"; }
  ok "the event log: one job_verify_result for $id, flaky [tests/test_core.py::test_add]"
  "$FLEET" land status "$id" | tee "$OUT/flaky-status.txt"
  grep -q "flaky: tests/test_core.py::test_add" "$OUT/flaky-status.txt" || fail "fleet land status does not show the flaky test"
  ok "fleet land status shows it"

  [ "$(git --git-dir "$D/trunk.git" log --oneline refs/heads/main | wc -l)" = 2 ] || fail "trunk should hold the toy and alice's landing only"
  ok "trunk: the toy and alice's landing; bob and carol never landed"
  ;;
*) fail "unknown part $PART" ;;
esac
