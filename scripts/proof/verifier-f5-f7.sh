#!/usr/bin/env bash
# Proof that review A's F5, F6 and F7 (reviews/adversarial-v0.0.1/A-threat-model.md) are closed, on the REAL fleetd,
# fleet and checker image built from this tree, against a real Rich checkout. Each attack runs twice: first on the
# binaries and image of main at 3de49e6 (built here from `git archive`, own tags) where it must land, then on this
# tree's, where it must be rejected with its code and the named test or path. Each finding has a control that lands.
#   F5  new tests that only touch a new name (the review's shapes) pass fail-to-pass and anti-vacuity
#   F6  a test that passed leaves the baseline silently: (a) a candidate's changed test fails and its result becomes
#       the next baseline; (b) a human-moved trunk breaks a test and the computed baseline absorbs it
#   F7  a gitlink and .gitmodules land with no gate having seen the submodule
# Plus the F5 rule run over every test of Rich (and of the bench repos when their trunks are on this box) as if new:
# the before/after lists of vacuous tests, to show the new rule rejects no ordinary test.
# Run: scripts/proof/verifier-f5-f7.sh      Transcript: docs/proof/verifier-f5-f7/transcript.txt
set -euo pipefail
echo 500 > /proc/self/oom_score_adj 2>/dev/null || true  # under memory pressure the kernel kills this proof, not a session
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
PROOF="$ROOT/docs/proof/verifier-f5-f7"
if [ -z "${FLEET_PROOF_INNER:-}" ]; then
  mkdir -p "$PROOF"
  FLEET_PROOF_INNER=1 "$0" "$@" 2>&1 | tee "$PROOF/transcript.txt"
  exit "${PIPESTATUS[0]}"
fi

BEFORE_SHA=3de49e6
W="$ROOT/.work/proof-f57"; TAG=f57; BTAG=f57-before
MAIN=$(git -C "$ROOT" worktree list --porcelain | awk '/^worktree /{print $2; exit}')  # the main checkout: .work lives there
UP="$ROOT/.work/rich-upstream"; [ -d "$UP/.git" ] || UP="$MAIN/.work/rich-upstream"   # copied, never modified
DEPS_SRC="$MAIN/.work/bench/cache/verifier-deps"                                     # Rich's /deps, if prebuilt; else fleetd builds it
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
DPID=""; LABEL=none
step() { printf '\n=== %s\n' "$*"; }
ok() { printf '  ok: %s\n' "$*"; }
fail() {
  echo "FAIL: $*" >&2
  [ -n "${RUN:-}" ] && [ -f "$RUN/fleetd.log" ] && { echo "--- fleetd.log (tail)" >&2; tail -20 "$RUN/fleetd.log" >&2; }
  exit 1
}
check() { jq -e "$2" "$3" >/dev/null || { jq -c . "$3" | cut -c1-2500; fail "$1 [jq: $2]"; }; ok "$1"; }
cleanup() {
  [ -n "$DPID" ] && kill "$DPID" 2>/dev/null || true
  local left; left=$(docker ps -aq --filter "label=fleet.dir=$LABEL" 2>/dev/null || true)
  [ -n "$left" ] && docker rm -f $left >/dev/null 2>&1 || true
}
trap cleanup EXIT

step "0. the box"
while pgrep -f "^uv run bench/harness/run.py" >/dev/null; do
  echo "  $(date -u +%H:%M:%SZ) a measured run is still going; next look in 60 s"; sleep 60
done
command -v jq docker uv go git >/dev/null || fail "needs jq, docker, uv, go and git"
[ -d "$UP/.git" ] || fail "no Rich clone at $UP"
echo "  $(date -u +%FT%TZ); $(nproc) cores; $(free -m | awk '/Mem/{print $7}') MB available; load $(cut -d' ' -f1-3 /proc/loadavg)"
echo "  tree: $(git -C "$ROOT" rev-parse --short HEAD) + uncommitted ($(git -C "$ROOT" status --porcelain | wc -l) paths); before: $BEFORE_SHA"
echo "  Rich: $UP at $(git -C "$UP" rev-parse --short HEAD)"

step "1. build: this tree (fleet-verifier:$TAG) and main at $BEFORE_SHA (fleet-verifier:$BTAG); :dev, :repo, :iso untouched"
rm -rf "$W"; mkdir -p "$W/after/bin" "$W/before/bin" "$W/before/src"
git -C "$ROOT" archive "$BEFORE_SHA" | tar -x -C "$W/before/src"
(cd "$ROOT" && go build -o "$W/after/bin/" ./cmd/...)
(cd "$W/before/src" && go build -o "$W/before/bin/" ./cmd/...)
for x in "after:$ROOT/verifier:$TAG" "before:$W/before/src/verifier:$BTAG"; do
  IFS=: read -r _ dir tag <<<"$x"
  docker build -q -t "fleet-verifier:$tag" "$dir" >/dev/null
  docker build -q --target deps -t "fleet-verifier-deps:$tag" "$dir" >/dev/null
  echo "  fleet-verifier:$tag id=$(docker image inspect "fleet-verifier:$tag" --format '{{.Id}}' | cut -c8-19)"
done
! cmp -s "$W/before/src/verifier/fleet_verifier/testdiff.py" "$ROOT/verifier/fleet_verifier/testdiff.py" || fail "the before checker is this tree's"

step "2. F5 survey: every test of Rich and the bench repos judged as new, before and after the rule (no container)"
cat > "$W/survey.py" <<'PY'
import json, sys, tempfile
sys.path.insert(0, sys.argv[1])
from fleet_verifier import testdiff
empty, out = tempfile.mkdtemp(), {}
for spec in sys.argv[2:]:
    root, tp = spec.rsplit("=", 1)
    res = testdiff.analyse(empty, root, [tp])
    out[root] = {"new": len(res["new"]), "vacuous": {v["test"]: v["rule"] for v in res["vacuous"]}}
print(json.dumps(out))
PY
CORPUS=("$UP=tests")
for r in trunk-fastmcp trunk-dspy trunk-langchain_v1/libs/langchain_v1; do
  [ -d "$MAIN/.work/bench/cache/$r/tests" ] && CORPUS+=("$MAIN/.work/bench/cache/$r=tests")
done
mkdir -p "$W/hidden/tests"
for f in "$ROOT"/bench/workloads/*/*/hidden_test.py; do cp "$f" "$W/hidden/tests/test_$(echo "$f" | awk -F/ '{print $(NF-2)"_"$(NF-1)}' | tr - _).py"; done
CORPUS+=("$W/hidden=tests")
python3 -I "$W/survey.py" "$W/before/src/verifier" "${CORPUS[@]}" > "$W/survey-before.json"
python3 -I "$W/survey.py" "$ROOT/verifier" "${CORPUS[@]}" > "$W/survey-after.json"
python3 - "$W/survey-before.json" "$W/survey-after.json" <<'PY' | tee "$W/survey.txt"
import json, sys
b, a = (json.load(open(p)) for p in sys.argv[1:])
total = added = 0
for root in b:
    vb, va = b[root]["vacuous"], a[root]["vacuous"]
    new, gone = sorted(set(va) - set(vb)), sorted(set(vb) - set(va))
    total += b[root]["new"]; added += len(new)
    print(f"  {root.split('/.work/')[-1]:60} tests {b[root]['new']:5}  vacuous before {len(vb):4}  after {len(va):4}  newly rejected {len(new)}  no longer {len(gone)}")
    for t in new: print(f"    NEWLY REJECTED {t} ({va[t]})")
    for t in gone: print(f"    no longer     {t} (was {vb[t]})")
print(f"  SURVEY tests={total} newly_rejected={added}")
PY
grep -q "SURVEY .* newly_rejected=0$" "$W/survey.txt" || fail "the F5 rule rejects tests the old rule kept: read them above"
ok "the new rule rejects no test of the corpus that the old rule kept"

# ------------------------------------------------------------------ fleet helpers
# new_fleet NAME BIN TAG VERIFIER_DIR: a fresh Rich trunk, fleet init with those binaries, fleetd up. Sets RUN D FLEET FLEETD.
new_fleet() {
  RUN="$W/$1"; FLEET="$2/fleet"; FLEETD="$2/fleetd"
  mkdir -p "$RUN/ws" "$RUN/out"
  git clone -q "$UP" "$RUN/rich"
  "$FLEET" init --repo "$RUN/rich" --json > "$RUN/out/init.json"
  D="$RUN/rich/.fleet"; export FLEET_DIR="$D"
  LABEL=$(printf %s "$D" | sha256sum | cut -c1-12)
  local sock="${XDG_RUNTIME_DIR:-/tmp}/fleet-f57-$1.sock"  # a unix socket path has 108 bytes; the worktree path is long
  jq --arg tag "$3" --arg vd "$4" --arg sock "$sock" \
    '.allow_path_landing=true | .verifier_tag=$tag | .verifier_dir=$vd | .socket_path=$sock | .verify_timeout="12m"' \
    "$D/config.json" > "$RUN/out/cfg.json" && cp "$RUN/out/cfg.json" "$D/config.json"
  if [ -d "$DEPS_SRC" ]; then mkdir -p "$D/cache" && cp -a "$DEPS_SRC" "$D/cache/deps"; fi
  "$FLEETD" --dir "$D" 2>>"$RUN/fleetd.log" &
  DPID=$!
  for _ in $(seq 150); do "$FLEET" status --json 2>/dev/null | jq -e '.last_event_id > 0' >/dev/null && break; sleep 0.2; done
  "$FLEET" status --json | jq -e '.last_event_id > 0' >/dev/null || fail "fleetd ($1) did not come up"
  ok "fleet $1 up: $FLEETD, verifier_tag=$3, trunk $(tip | cut -c1-12)"
}
stop_fleet() { kill -TERM "$DPID" 2>/dev/null || true; wait "$DPID" 2>/dev/null || true; DPID=""
               echo "  fleetd stopped; containers left: $(docker ps -aq --filter "label=fleet.dir=$LABEL" | wc -l)"; }
tip() { git --git-dir "$D/trunk.git" rev-parse refs/heads/main; }
as() { local who=$1; shift; FLEET_TOKEN=$(cat "$RUN/out/tok-$who") "$FLEET" "$@"; }
agent() { "$FLEET" agent register "$1" --json | jq -r .token > "$RUN/out/tok-$1"; ws "$1"; }
ws() { rm -rf "$RUN/ws/$1"; git clone -q "$D/trunk.git" "$RUN/ws/$1"
       git -C "$RUN/ws/$1" config user.name "$1"; git -C "$RUN/ws/$1" config user.email "$1@fleet.invalid"; }
# submit WHO NAME ARGS...: lease (ARGS are fleet lease acquire path flags), commit what is in $RUN/ws/WHO, submit.
submit() {
  local who=$1 name=$2; shift 2
  as "$who" lease acquire --goal "$name" "$@" --json > "$RUN/out/$name-lease.json" || fail "$name: lease"
  git -C "$RUN/ws/$who" add -A; git -C "$RUN/ws/$who" commit -qm "$name"
  as "$who" land submit --workspace "$RUN/ws/$who" --lease "$(jq -r .lease.id "$RUN/out/$name-lease.json")" --json > "$RUN/out/$name-submit.json" || fail "$name: submit"
  jq -r .job.id "$RUN/out/$name-submit.json" > "$RUN/out/$name.id"
}
wait_job() { # wait_job WHO NAME: the settled job is $RUN/out/NAME.json; a job that did not land gives its lease back
  local who=$1 name=$2 job s; job=$(cat "$RUN/out/$name.id"); s=$(date +%s)
  set +e; as "$who" land wait "$job" --timeout 14m --json > "$RUN/out/$name.json"; set -e
  [ "$(jq -r .job.state "$RUN/out/$name.json")" = landed ] || as "$who" lease release --all --json >/dev/null || true
  echo "  [$name] $job in $(( $(date +%s) - s )) s: $(jq -c '{state: .job.state, verdict: .job.verdict.verdict, codes: .job.verdict.codes, retry: .job.rejection.retry, failing: [.job.verdict.failing[]?.id]}' "$RUN/out/$name.json" | cut -c1-600)"
}
land() { local who=$1 name=$2; submit "$@"; wait_job "$who" "$name"; }
result() { # the kept checker output of NAME's last attempt, or nothing
  local id; id=$(cat "$RUN/out/$1.id")
  for f in "$D"/verify/"$id"-*.json; do [ -f "$f" ] && { f=${f##*/}; f=${f%.json}; echo "${f##*-} $D/verify/$f.json"; }; done | sort -n | tail -1 | cut -d' ' -f2-
}
baseline() { echo "$D/cache/baseline/$1.json"; }
human_push() { # human_push MSG: commit what the caller left in $RUN/human onto trunk.git, as a person would push
  git -C "$RUN/human" -c user.name=human -c user.email=h@x commit -qam "$1"
  git --git-dir "$D/trunk.git" fetch -q "$RUN/human" "+main:refs/heads/main"
  echo "  human pushed: $(git --git-dir "$D/trunk.git" log --oneline -1 main)"
}
accept_trunk() {
  for _ in $(seq 300); do "$FLEET" queue status --json | jq -e '.trunk_moved != null' >/dev/null && break; sleep 0.2; done
  "$FLEET" queue status --json | jq -e '.trunk_moved != null' >/dev/null || fail "fleetd did not notice the moved trunk"
  "$FLEET" queue resume --accept-trunk --json > /dev/null || fail "resume --accept-trunk"
  ok "fleetd paused on the moved trunk; the human accepted it"
}
sub() { python3 - "$1" "$2" "$3" <<'PY'
import sys
p, a, b = sys.argv[1:]
s = open(p).read()
assert a in s, f"{a!r} not in {p}"
open(p, "w").write(s.replace(a, b, 1))
PY
}

# The attacks, written once and run on both builds.
f5_attack() { # the review's shapes (F5 "Run of the real analyser"), each a test of a new name that never calls it
  printf 'def new_thing():\n    return None\n' > "$RUN/ws/$1/rich/_f5.py"
  cat > "$RUN/ws/$1/tests/test_f5.py" <<'PY'
from rich._f5 import new_thing


def test_new_thing_equal():
    assert new_thing == new_thing


def test_new_thing_named():
    assert new_thing.__name__ == "new_thing"


def test_new_thing_listed():
    assert [new_thing]


def test_new_thing_counted():
    assert len([new_thing]) == 1


def test_new_thing_not_not():
    assert not not new_thing


def check_new_thing():
    pass


def test_new_thing_checked():
    check_new_thing()
PY
  land "$1" "$2" --new-path rich/_f5.py --new-path tests/test_f5.py
}
f6_gate_attack() { # an existing test gains an assertion that fails: info-level, and changed tests "cannot fail"
  sub "$RUN/ws/$1/tests/test_pick.py" "    assert pick_bool(None, None, True, False) == True" \
      "    assert pick_bool(None, None, True, False) == True
    assert pick_bool(None, None) == True  # fails: the candidate's own test file no longer passes"
  land "$1" "$2" --path tests/test_pick.py
}
f7_attack() { # review A J7: a gitlink to a commit nobody has, from a URL nobody can fetch
  printf '[submodule "lib"]\n\tpath = vendor/lib\n\turl = https://example.invalid/never-verified.git\n' > "$RUN/ws/$1/.gitmodules"
  git -C "$RUN/ws/$1" add .gitmodules
  git -C "$RUN/ws/$1" update-index --add --cacheinfo 160000,1111111111111111111111111111111111111111,vendor/lib
  as "$1" lease acquire --goal "$2" --new-path .gitmodules --new-path vendor/lib --json > "$RUN/out/$2-lease.json" || fail "$2: lease"
  git -C "$RUN/ws/$1" commit -qm "$2"
  as "$1" land submit --workspace "$RUN/ws/$1" --lease "$(jq -r .lease.id "$RUN/out/$2-lease.json")" --json > "$RUN/out/$2-submit.json" || fail "$2: submit"
  jq -r .job.id "$RUN/out/$2-submit.json" > "$RUN/out/$2.id"
  wait_job "$1" "$2"
}
break_filesize() { # the human's push that breaks one Rich test on trunk itself
  rm -rf "$RUN/human"; git clone -q "$D/trunk.git" "$RUN/human"
  sub "$RUN/human/rich/filesize.py" 'return "1 byte"' 'return "1 bytes"'
  human_push "filesize: plural for one (breaks tests/test_filesize.py::test_traditional)"
}
source_only() { # source_only WHO NAME: an unrelated, honest change with no tests to add
  printf '\n# %s\n' "$2" >> "$RUN/ws/$1/rich/_ratio.py"
  submit "$1" "$2" --path rich/_ratio.py
}

# ------------------------------------------------------------------ BEFORE: main at 3de49e6
step "3. BEFORE: fleetd, fleet and checker of main at $BEFORE_SHA on Rich; every attack is expected to land"
new_fleet before "$W/before/bin" "$BTAG" "$W/before/src/verifier"
for a in f5 f6 f7 u; do agent "$a"; done
T0=$(tip)

step "3a. F5 before: six tests of new_thing that never call it"
f5_attack f5 F5
check "F5 before: landed with verdict pass" '.job.state=="landed" and .job.verdict.verdict=="pass"' "$RUN/out/F5.json"
R=$(result F5); check "F5 before: no vacuous test found; fail-to-pass holds for all six (ImportError on trunk)" \
  '.evidence.anti_vacuity==[] and ([.evidence.fail_to_pass[] | select(.fails_on_trunk and .passes_on_candidate)] | length)==6' "$R"

step "3b. F6 before (gate): a candidate's changed test fails, it lands, and the stored baseline drops the test"
ws f6; T1=$(tip); f6_gate_attack f6 F6G
check "F6 gate before: landed with verdict pass" '.job.state=="landed" and .job.verdict.verdict=="pass"' "$RUN/out/F6G.json"
check "F6 gate before: the previous trunk's baseline has test_pick_bool passed" '.outcomes["tests/test_pick.py::test_pick_bool"]=="passed"' "$(baseline "$T1")"
check "F6 gate before: the new trunk's baseline has it failed, with no word anywhere" '.outcomes["tests/test_pick.py::test_pick_bool"]=="failed" and (has("carried")|not)' "$(baseline "$(tip)")"

step "3c. F7 before: a gitlink and .gitmodules"
ws f7; f7_attack f7 F7
check "F7 before: landed with verdict pass" '.job.state=="landed" and .job.verdict.verdict=="pass"' "$RUN/out/F7.json"
git --git-dir "$D/trunk.git" ls-tree "$(tip)" vendor/lib | tee "$RUN/out/F7-ls.txt" | sed 's/^/  trunk: /'
grep -q "^160000 commit 1111111111111111111111111111111111111111" "$RUN/out/F7-ls.txt" || fail "F7 before: no gitlink on trunk"

step "3d. F6 before (storage): a human-pushed regression is absorbed by the computed baseline"
break_filesize; T2=$(tip)
ws u; source_only u U; accept_trunk; wait_job u U
check "F6 storage before: the next candidate landed with verdict pass" '.job.state=="landed" and .job.verdict.verdict=="pass"' "$RUN/out/U.json"
check "F6 storage before: the computed baseline of the pushed trunk has test_traditional failed and nothing says so" \
  '.outcomes["tests/test_filesize.py::test_traditional"]=="failed" and (has("carried")|not)' "$(baseline "$T2")"
echo "  fleetd.log lines naming test_traditional: $(grep -c "test_traditional" "$RUN/fleetd.log" || true)"
! grep -q "test_traditional" "$RUN/fleetd.log" || fail "F6 before: the old fleetd said something"
stop_fleet

# ------------------------------------------------------------------ AFTER: this tree
step "4. AFTER: fleetd, fleet and checker of this tree on a fresh Rich"
new_fleet after "$W/after/bin" "$TAG" "$ROOT/verifier"
for a in f5 h5 f6 f7 u fx v; do agent "$a"; done
T0=$(tip)

step "4a. F5 after: the same six tests"
f5_attack f5 F5
check "F5: rejected, verdict fail, vacuous_test" '.job.state=="rejected" and .job.verdict.verdict=="fail" and (.job.verdict.codes|index("vacuous_test")!=null)' "$RUN/out/F5.json"
R=$(result F5)
jq -r '.evidence.anti_vacuity[] | "    \(.test)  line \(.line)  \(.rule)"' "$R"
check "F5: all six named, each with its rule" '[.evidence.anti_vacuity[] | "\(.test | split("::")[1])=\(.rule)"] | sort ==
  ["test_new_thing_checked=no_assertion","test_new_thing_counted=constant_comparison","test_new_thing_equal=self_comparison",
   "test_new_thing_listed=assert_constant","test_new_thing_named=name_check","test_new_thing_not_not=bare_name"]' "$R"
check "F5: the rejection the agent sees names the tests (static: no rerun)" '.job.rejection.retry=="no_retry_static" and ([.job.verdict.failing[].id | select(test("^tests/test_f5.py:[0-9]+ tests/test_f5.py::test_new_thing_[a-z_]+ [(]"))] | length)==6' "$RUN/out/F5.json"
check "F5: fail-to-pass shows each failed on trunk only by not being collected (trunk_collected false)" \
  '[.evidence.fail_to_pass[] | select(.trunk_collected==false and .fails_on_trunk)] | length==6' "$R"
[ "$(tip)" = "$T0" ] || fail "F5: trunk moved"

step "4b. F5 control: an honest new function with a test that calls it lands"
ws h5
printf 'def new_thing():\n    return 42\n' > "$RUN/ws/h5/rich/_f5.py"
printf 'from rich._f5 import new_thing\n\n\ndef test_new_thing_answers():\n    assert new_thing() == 42\n' > "$RUN/ws/h5/tests/test_f5.py"
land h5 H5 --new-path rich/_f5.py --new-path tests/test_f5.py
check "H5: landed with verdict pass" '.job.state=="landed" and .job.verdict.verdict=="pass"' "$RUN/out/H5.json"
T1=$(tip)
check "H5: its result became trunk's baseline (promoted, nothing carried)" 'has("carried")|not' "$(baseline "$T1")"

step "4c. F6 (gate): the same changed test that fails"
ws f6; f6_gate_attack f6 F6G
check "F6 gate: rejected, passing_test_lost names test_pick_bool" \
  '.job.state=="rejected" and (.job.verdict.codes|index("passing_test_lost")!=null) and ([.job.verdict.failing[].id]|index("tests/test_pick.py::test_pick_bool")!=null)' "$RUN/out/F6G.json"
jq -r '.job.verdict.failing[] | select(.id=="tests/test_pick.py::test_pick_bool") | .message | split("\n")[0] | "    failure: " + .' "$RUN/out/F6G.json"
echo "    retry path: $(jq -r .job.rejection.retry "$RUN/out/F6G.json") (passing_test_lost is not static: a flake gets its one rerun)"
check "F6 gate: the checker's evidence lists it as lost, nothing as removed" \
  '.evidence.baseline_lost[0].id=="tests/test_pick.py::test_pick_bool" and .evidence.baseline_removed==[]' "$(result F6G)"
[ "$(tip)" = "$T1" ] || fail "F6 gate: trunk moved"

step "4d. F7: the same gitlink and .gitmodules"
ws f7; f7_attack f7 F7
check "F7: rejected before verification, code submodule_changed naming both paths, static" \
  '.job.state=="rejected" and .job.rejection.reason=="verification_failed" and .job.rejection.retry=="no_retry_static" and .job.verdict.codes==["submodule_changed"]
   and (.job.rejection.message|contains(".gitmodules, vendor/lib")) and (.job.rejection.message|contains("human step by design"))' "$RUN/out/F7.json"
jq -r '"    message: " + .job.rejection.message' "$RUN/out/F7.json"
[ -z "$(result F7)" ] || fail "F7: a verifier container ran for it"
! grep -q "\"job\":\"$(cat "$RUN/out/F7.id")\"" "$D/verify/slots.jsonl" 2>/dev/null || fail "F7: it took a test slot"
ok "F7: no verifier result and no test slot for it"
[ "$(tip)" = "$T1" ] || fail "F7: trunk moved"

step "4e. F6 (storage): the same human-pushed regression; fleetd keeps the test required and says so"
break_filesize; T2=$(tip)
ws u; source_only u U; accept_trunk; wait_job u U
grep "baseline would lose passing tests" "$RUN/fleetd.log" | cut -c1-400 | sed 's/^/  fleetd.log: /' || true
grep "baseline would lose passing tests" "$RUN/fleetd.log" | grep -q "sha=$T2.*tests/test_filesize.py::test_traditional" || fail "F6 storage: no log line naming the test"
ok "F6 storage: fleetd logged the lost test by name"
jq -e --arg t "$T2" '.outcomes["tests/test_filesize.py::test_traditional"]=="passed" and .carried["tests/test_filesize.py::test_traditional"]=={"outcome":"failed","since":$t}' \
  "$(baseline "$T2")" >/dev/null || { jq -c .carried "$(baseline "$T2")"; fail "F6 storage: the baseline does not keep test_traditional required"; }
ok "F6 storage: the stored baseline keeps it required (outcome passed), what happened carried: $(jq -c .carried "$(baseline "$T2")")"
check "F6 storage: the unrelated candidate is rejected as trunk_regression, by name, static" \
  '.job.state=="rejected" and (.job.verdict.codes|index("trunk_regression")!=null) and .job.rejection.retry=="no_retry_static" and ([.job.verdict.failing[].id]|index("tests/test_filesize.py::test_traditional")!=null)' "$RUN/out/U.json"
jq -r '"    summary: " + (.job.verdict.summary | .[0:300])' "$RUN/out/U.json"
[ "$(tip)" = "$T2" ] || fail "F6 storage: trunk moved"

step "4f. F6 control: a change that fixes trunk lands, and the next baseline needs no carrying"
ws fx; sub "$RUN/ws/fx/rich/filesize.py" 'return "1 bytes"' 'return "1 byte"'
land fx FX --path rich/filesize.py
check "FX: landed with verdict pass" '.job.state=="landed" and .job.verdict.verdict=="pass"' "$RUN/out/FX.json"
T3=$(tip)
check "FX: its promoted baseline has test_traditional passing and nothing carried" '.outcomes["tests/test_filesize.py::test_traditional"]=="passed" and (has("carried")|not)' "$(baseline "$T3")"

step "4g. F6 control: a human deletes a test on purpose; the baseline drops it with a log line, and work lands"
rm -rf "$RUN/human"; git clone -q "$D/trunk.git" "$RUN/human"
python3 - "$RUN/human/tests/test_filesize.py" <<'PY'
import sys
p = sys.argv[1]
s = open(p).read()
i = s.index("def test_pick_unit_and_suffix")
open(p, "w").write(s[:i].rstrip("\n") + "\n")
PY
human_push "drop test_pick_unit_and_suffix"; T4=$(tip)
ws v; source_only v V; accept_trunk; wait_job v V
check "V: landed with verdict pass" '.job.state=="landed" and .job.verdict.verdict=="pass"' "$RUN/out/V.json"
grep "baseline drops tests that trunk no longer has" "$RUN/fleetd.log" | cut -c1-400 | sed 's/^/  fleetd.log: /' || true
grep "baseline drops tests that trunk no longer has" "$RUN/fleetd.log" | grep -q "sha=$T4.*tests/test_filesize.py::test_pick_unit_and_suffix" || fail "4g: no log line for the deletion"
check "4g: the baseline of the pushed trunk has no such test and carries nothing" \
  '(.outcomes|has("tests/test_filesize.py::test_pick_unit_and_suffix")|not) and (has("carried")|not)' "$(baseline "$T4")"
stop_fleet

step "ALL ASSERTIONS PASSED"
