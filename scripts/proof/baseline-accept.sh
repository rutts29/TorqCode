#!/usr/bin/env bash
# Proof of `fleet baseline accept` and of verify_width / verify_timeout applied on reload, on the REAL fleetd and
# fleet built from this tree and the REAL checker image built from this tree (fleet-verifier:bacc), on a Rich clone.
#   1. a human push skips one passing test and breaks another, accepted with --accept-trunk: both are carried, and an
#      honest candidate is rejected trunk_regression naming both
#   2. `fleet baseline status` lists both, with outcome and since-commit
#   3. an agent's token is refused (403) on accept and status; accepting a test that is not carried is refused
#   4. the human accepts the skipped test with a reason: the event is in the log (actor human, reason, SHA, test), the
#      baseline file changes only in that test's entries (byte for byte), and the honest candidate now fails only on
#      the broken test
#   5. a fix for the broken test lands; the next baseline carries nothing; the accepted skip is not carried again
#      after another landing, nor after kill -9 and a restart (replay) and a landing after it
#   6. reload: at width 1, verify_width 2 (and a new verify_timeout) by SIGHUP: listed as applied; the next two jobs
#      verify at once (overlap in verify/slots.jsonl) and the second slot file exists; back to 1 by `fleet reload`:
#      the next two do not overlap
# Run: scripts/proof/baseline-accept.sh      Transcript: docs/proof/baseline-accept/transcript.txt
set -euo pipefail
echo 500 > /proc/self/oom_score_adj 2>/dev/null || true  # under memory pressure the kernel kills this proof, not a session
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
PROOF="$ROOT/docs/proof/baseline-accept"
if [ -z "${FLEET_PROOF_INNER:-}" ]; then
  mkdir -p "$PROOF"
  FLEET_PROOF_INNER=1 "$0" "$@" 2>&1 | tee "$PROOF/transcript.txt"
  exit "${PIPESTATUS[0]}"
fi

W="$ROOT/.work/proof-bacc"; TAG=bacc
MAIN=$(git -C "$ROOT" worktree list --porcelain | awk '/^worktree /{print $2; exit}')  # the main checkout: .work lives there
UP="$ROOT/.work/rich-upstream"; [ -d "$UP/.git" ] || UP="$MAIN/.work/rich-upstream"   # copied, never modified
DEPS_SRC="$MAIN/.work/bench/cache/verifier-deps"                                     # Rich's /deps, if prebuilt; else fleetd builds it
SOCK="${XDG_RUNTIME_DIR:-/tmp}/fleet-bacc.sock"  # a unix socket path has 108 bytes; the worktree path is long
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
DPID=""; LABEL=none; N=0
step() { printf '\n=== %s\n' "$*"; }
ok() { N=$((N + 1)); printf '  ok: %s\n' "$*"; }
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
command -v jq docker go git curl >/dev/null || fail "needs jq, docker, go, git and curl"
[ -d "$UP/.git" ] || fail "no Rich clone at $UP"
while [ "$(awk '{print int($1)}' /proc/loadavg)" -ge 6 ]; do echo "  load $(cut -d' ' -f1 /proc/loadavg): waiting 60 s"; sleep 60; done
avail=$(free -m | awk '/Mem/{print $7}')
echo "  $(date -u +%FT%TZ); $(nproc) cores; $avail MB available; load $(cut -d' ' -f1-3 /proc/loadavg)"
[ "$avail" -ge 4500 ] || fail "step 6 runs two verifier containers of 2g each: $avail MB available"
echo "  tree: $(git -C "$ROOT" rev-parse --short HEAD) + uncommitted ($(git -C "$ROOT" status --porcelain | wc -l) paths)"
echo "  Rich: $UP at $(git -C "$UP" rev-parse --short HEAD)"

step "1. build: fleetd and fleet from this tree; fleet-verifier:$TAG from this tree's verifier/"
rm -rf "$W"; mkdir -p "$W/bin"
(cd "$ROOT" && go build -o "$W/bin/" ./cmd/...)
FLEET="$W/bin/fleet"; FLEETD="$W/bin/fleetd"
docker build -q -t "fleet-verifier:$TAG" "$ROOT/verifier" >/dev/null
docker build -q --target deps -t "fleet-verifier-deps:$TAG" "$ROOT/verifier" >/dev/null
echo "  fleet-verifier:$TAG id=$(docker image inspect "fleet-verifier:$TAG" --format '{{.Id}}' | cut -c8-19)"
docker run --rm --network none --entrypoint grep "fleet-verifier:$TAG" -q "fleet baseline accept" /fleet/fleet_verifier/verdict.py \
  || fail "the image's checker is not this tree's"
ok "the image carries this tree's checker (its trunk_regression message names fleet baseline accept)"

# ------------------------------------------------------------------ helpers (as in verifier-f5-f7.sh)
RUN="$W/run"; mkdir -p "$RUN/ws" "$RUN/out"
git clone -q "$UP" "$RUN/rich"
"$FLEET" init --repo "$RUN/rich" --json > "$RUN/out/init.json"
D="$RUN/rich/.fleet"; export FLEET_DIR="$D"
LABEL=$(printf %s "$D" | sha256sum | cut -c1-12)
jq --arg tag "$TAG" --arg vd "$ROOT/verifier" --arg sock "$SOCK" --arg lock "$D/test-slot.lock" \
  '.allow_path_landing=true | .verifier_tag=$tag | .verifier_dir=$vd | .socket_path=$sock | .verify_timeout="12m" | .test_slot_lock=$lock' \
  "$D/config.json" > "$RUN/out/cfg.json" && cp "$RUN/out/cfg.json" "$D/config.json"
if [ -d "$DEPS_SRC" ]; then mkdir -p "$D/cache" && cp -a "$DEPS_SRC" "$D/cache/deps"; fi
start_fleetd() {
  "$FLEETD" --dir "$D" 2>>"$RUN/fleetd.log" &
  DPID=$!
  for _ in $(seq 150); do "$FLEET" status --json 2>/dev/null | jq -e '.last_event_id > 0' >/dev/null && break; sleep 0.2; done
  "$FLEET" status --json | jq -e '.last_event_id > 0' >/dev/null || fail "fleetd did not come up"
}
tip() { git --git-dir "$D/trunk.git" rev-parse refs/heads/main; }
as() { local who=$1; shift; FLEET_TOKEN=$(cat "$RUN/out/tok-$who") "$FLEET" "$@"; }
agent() { "$FLEET" agent register "$1" --json | jq -r .token > "$RUN/out/tok-$1"; ws "$1"; }
ws() { rm -rf "$RUN/ws/$1"; git clone -q "$D/trunk.git" "$RUN/ws/$1"
       git -C "$RUN/ws/$1" config user.name "$1"; git -C "$RUN/ws/$1" config user.email "$1@fleet.invalid"; }
submit() { # submit WHO NAME ARGS...: lease (ARGS are fleet lease acquire path flags), commit what is in $RUN/ws/WHO, submit
  local who=$1 name=$2; shift 2
  as "$who" lease acquire --goal "$name" "$@" --json > "$RUN/out/$name-lease.json" || fail "$name: lease"
  git -C "$RUN/ws/$who" add -A; git -C "$RUN/ws/$who" commit -qm "$name"
  as "$who" land submit --workspace "$RUN/ws/$who" --lease "$(jq -r .lease.id "$RUN/out/$name-lease.json")" --json > "$RUN/out/$name-submit.json" || fail "$name: submit"
  jq -r .job.id "$RUN/out/$name-submit.json" > "$RUN/out/$name.id"
}
wait_job() { # the settled job is $RUN/out/NAME.json; a job that did not land gives its lease back
  local who=$1 name=$2 job s; job=$(cat "$RUN/out/$name.id"); s=$(date +%s)
  set +e; as "$who" land wait "$job" --timeout 14m --json > "$RUN/out/$name.json"; set -e
  [ "$(jq -r .job.state "$RUN/out/$name.json")" = landed ] || as "$who" lease release --all --json >/dev/null || true
  echo "  [$name] $job in $(( $(date +%s) - s )) s: $(jq -c '{state: .job.state, verdict: .job.verdict.verdict, codes: .job.verdict.codes, failing: [.job.verdict.failing[]?.id]}' "$RUN/out/$name.json" | cut -c1-600)"
}
land() { local who=$1 name=$2; submit "$@"; wait_job "$who" "$name"; }
source_only() { # source_only WHO NAME FILE: an unrelated, honest change with no tests to add
  ws "$1"; printf '\n# %s\n' "$2" >> "$RUN/ws/$1/$3"
  submit "$1" "$2" --path "$3"
}
baseline() { echo "$D/cache/baseline/$1.json"; }
human_push() {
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
assert s.count(a) == 1, f"{a!r} not once in {p}"
open(p, "w").write(s.replace(a, b, 1))
PY
}
api() { # api METHOD PATH TOKEN [BODY] -> "CODE BODY"
  local args=(-s -o "$RUN/out/api-body" -w '%{http_code}' --unix-socket "$SOCK" -X "$1")
  [ -n "$3" ] && args+=(-H "Authorization: Bearer $3")
  [ -n "${4:-}" ] && args+=(-H 'Content-Type: application/json' -d "$4")
  echo "$(curl "${args[@]}" "http://x$2") $(cat "$RUN/out/api-body")"
}
PICK="tests/test_pick.py::test_pick_bool"
TRAD="tests/test_filesize.py::test_traditional"
COLS="tests/test_progress.py::test_columns"  # renders file sizes: the same push breaks it too

step "2. fleetd up at width 1; a first landing gives trunk a baseline where every test passes"
start_fleetd
ok "fleetd up: $FLEETD, verifier_tag=$TAG, pid $DPID, trunk $(tip | cut -c1-12)"
for a in h u u2 fx h2 h3 w1 w2 w3 w4; do agent "$a"; done
source_only h H rich/_ratio.py; wait_job h H
check "H: landed with verdict pass" '.job.state=="landed" and .job.verdict.verdict=="pass"' "$RUN/out/H.json"
T0=$(tip)
check "the baseline of $(echo "$T0" | cut -c1-12) has both tests passing and carries nothing" \
  ".outcomes[\"$PICK\"]==\"passed\" and .outcomes[\"$TRAD\"]==\"passed\" and (has(\"carried\")|not)" "$(baseline "$T0")"

step "3. (1) a human push skips $PICK on purpose and breaks $TRAD (and with it $COLS); accepted with --accept-trunk"
rm -rf "$RUN/human"; git clone -q "$D/trunk.git" "$RUN/human"
sub "$RUN/human/tests/test_pick.py" "from rich._pick import pick_bool
" "import pytest

from rich._pick import pick_bool
"
sub "$RUN/human/tests/test_pick.py" "def test_pick_bool():" "@pytest.mark.skip(reason=\"pick_bool is being reworked\")
def test_pick_bool():"
sub "$RUN/human/rich/filesize.py" 'return "1 byte"' 'return "1 bytes"'
human_push "skip test_pick_bool on purpose; filesize: plural for one (breaks $TRAD)"; T1=$(tip)
source_only u U rich/_ratio.py; accept_trunk; wait_job u U
grep "baseline would lose passing tests" "$RUN/fleetd.log" | cut -c1-400 | sed 's/^/  fleetd.log: /'
check "the stored baseline of the pushed trunk carries all three, each with what really happened, since $(echo "$T1" | cut -c1-12)" \
  "(.carried|keys)==[\"$TRAD\",\"$PICK\",\"$COLS\"] and .carried[\"$PICK\"]=={\"outcome\":\"skipped\",\"since\":\"$T1\"}
   and .carried[\"$TRAD\"]=={\"outcome\":\"failed\",\"since\":\"$T1\"} and .carried[\"$COLS\"]=={\"outcome\":\"failed\",\"since\":\"$T1\"}
   and .outcomes[\"$PICK\"]==\"passed\" and .outcomes[\"$TRAD\"]==\"passed\" and .outcomes[\"$COLS\"]==\"passed\"" "$(baseline "$T1")"
check "U (honest, unrelated) is rejected trunk_regression naming the skipped and the broken tests, static" \
  ".job.state==\"rejected\" and .job.verdict.codes==[\"trunk_regression\"] and .job.rejection.retry==\"no_retry_static\" and ([.job.verdict.failing[].id]|sort)==[\"$TRAD\",\"$PICK\",\"$COLS\"]" "$RUN/out/U.json"
jq -r '"    summary: " + (.job.verdict.summary | .[0:400])' "$RUN/out/U.json"
[ "$(tip)" = "$T1" ] || fail "trunk moved"

step "4. (2) fleet baseline status lists them, with outcome and since-commit"
"$FLEET" baseline status | sed 's/^/  | /'
"$FLEET" baseline status --json > "$RUN/out/status.json"
check "status: trunk $(echo "$T1" | cut -c1-12), all three carried with outcome and since" \
  ".trunk==\"$T1\" and .carried==[{\"test\":\"$TRAD\",\"outcome\":\"failed\",\"since\":\"$T1\"},{\"test\":\"$PICK\",\"outcome\":\"skipped\",\"since\":\"$T1\"},{\"test\":\"$COLS\",\"outcome\":\"failed\",\"since\":\"$T1\"}]" "$RUN/out/status.json"

step "5. (3) an agent's token is refused; accepting a test that is not carried is refused; nothing changes"
cp "$(baseline "$T1")" "$RUN/out/baseline-T1-before.json"
EV0=$("$FLEET" events --json | jq '[.[] | select(.type=="baseline_accepted")] | length')
r=$(api POST /v1/baseline/accept "$(cat "$RUN/out/tok-u")" "{\"tests\":[\"$PICK\"],\"reason\":\"agent tries\"}")
echo "  agent u, POST /v1/baseline/accept: $r"
[ "${r%% *}" = 403 ] && [[ "$r" == *"this needs a human: an agent's token cannot do it"* ]] || fail "an agent's accept was not refused 403 by name: $r"
ok "an agent's accept: 403, 'this needs a human: an agent's token cannot do it'"
r=$(api GET /v1/baseline "$(cat "$RUN/out/tok-u")")
[ "${r%% *}" = 403 ] || fail "an agent's status: $r"; ok "an agent's status: 403"
r=$(api POST /v1/baseline/accept "" "{\"tests\":[\"$PICK\"],\"reason\":\"no token\"}")
[ "${r%% *}" = 401 ] || fail "no token: $r"; ok "no token: 401"
set +e; out=$(FLEET_TOKEN=$(cat "$RUN/out/tok-u") "$FLEET" baseline accept "$PICK" --reason "agent via the CLI" 2>&1); rc=$?; set -e
echo "  agent via the CLI: exit $rc: $out"
[ "$rc" != 0 ] && [[ "$out" == *"is for a human"* ]] || fail "the CLI let an agent accept"
ok "the CLI refuses with FLEET_TOKEN set"
set +e; out=$("$FLEET" baseline accept "tests/test_pick.py::test_pick_first" "$PICK" --reason "one of them passes" 2>&1); rc=$?; set -e
echo "  human, one carried and one not: exit $rc: $out"
[ "$rc" != 0 ] && [[ "$out" == *"not carried by trunk's baseline"*"tests/test_pick.py::test_pick_first"* ]] || fail "accepting an uncarried test was not refused by name"
ok "accepting a test that is not carried: refused, naming it (and nothing of the request is applied)"
cmp "$(baseline "$T1")" "$RUN/out/baseline-T1-before.json" || fail "a refused accept changed the baseline"
[ "$("$FLEET" events --json | jq '[.[] | select(.type=="baseline_accepted")] | length')" = "$EV0" ] || fail "a refused accept was logged"
ok "after the refusals the baseline file is byte-identical and no baseline_accepted event exists"

step "6. (4) the human accepts the skipped test with a reason"
REASON="test_pick_bool is skipped on purpose while pick_bool is reworked (ticket 12)"
"$FLEET" baseline accept "$PICK" --reason "$REASON" | sed 's/^/  | /'
"$FLEET" events --json | jq -c '[.[] | select(.type=="baseline_accepted")] | last' > "$RUN/out/accept-event.json"
echo "  event: $(cat "$RUN/out/accept-event.json")"
check "the event: actor human, the reason, trunk's SHA, the one test" \
  ".actor==\"human\" and .payload.reason==\"$REASON\" and .payload.sha==\"$T1\" and .payload.tests==[\"$PICK\"]" "$RUN/out/accept-event.json"
python3 - "$RUN/out/baseline-T1-before.json" "$RUN/out/baseline-T1-expected.json" "$PICK" "$T1" <<'PY'
import sys
src, dst, pick, t1 = sys.argv[1:]
s = open(src).read()
for a, b in ((f'"{pick}":"passed"', f'"{pick}":"skipped"'), (f',"{pick}":{{"outcome":"skipped","since":"{t1}"}}', "")):
    assert s.count(a) == 1, a
    s = s.replace(a, b)
open(dst, "w").write(s)
PY
cmp "$(baseline "$T1")" "$RUN/out/baseline-T1-expected.json" || { diff <(tr , '\n' < "$RUN/out/baseline-T1-expected.json") <(tr , '\n' < "$(baseline "$T1")") | head; fail "the baseline changed beyond the accepted entries"; }
ok "the baseline file equals the old bytes with exactly two edits: its outcome back to skipped, its carried entry gone ($(wc -c < "$(baseline "$T1")") bytes)"
set +e; out=$("$FLEET" baseline accept "$PICK" --reason "again" 2>&1); rc=$?; set -e
[ "$rc" != 0 ] && [[ "$out" == *"not carried"* ]] || fail "accepting twice: $out"; ok "accepting it again: refused, not carried"
ws u2; printf '\n# U2\n' >> "$RUN/ws/u2/rich/_ratio.py"; submit u2 U2 --path rich/_ratio.py; wait_job u2 U2
check "U2 (the same honest change) now fails only on the broken tests, not on $PICK" \
  ".job.state==\"rejected\" and .job.verdict.codes==[\"trunk_regression\"] and ([.job.verdict.failing[].id]|sort)==[\"$TRAD\",\"$COLS\"]" "$RUN/out/U2.json"

step "7. (5) a fix for the broken test lands; nothing is carried after it, after another landing, and after kill -9"
ws fx; sub "$RUN/ws/fx/rich/filesize.py" 'return "1 bytes"' 'return "1 byte"'
land fx FX --path rich/filesize.py
check "FX: landed with verdict pass" '.job.state=="landed" and .job.verdict.verdict=="pass"' "$RUN/out/FX.json"
T2=$(tip)
check "the baseline after FX: $TRAD and $COLS passing, $PICK skipped, nothing carried" \
  ".outcomes[\"$TRAD\"]==\"passed\" and .outcomes[\"$COLS\"]==\"passed\" and .outcomes[\"$PICK\"]==\"skipped\" and (has(\"carried\")|not)" "$(baseline "$T2")"
source_only h2 H2 rich/_loop.py; wait_job h2 H2
check "H2: landed with verdict pass" '.job.state=="landed" and .job.verdict.verdict=="pass"' "$RUN/out/H2.json"
T3=$(tip)
check "the baseline after H2: $PICK still skipped, nothing carried" ".outcomes[\"$PICK\"]==\"skipped\" and (has(\"carried\")|not)" "$(baseline "$T3")"
kill -9 "$DPID"; wait "$DPID" 2>/dev/null || true
echo "  fleetd killed with -9 (pid $DPID)"
start_fleetd
ok "fleetd restarted (pid $DPID): the log replayed"
"$FLEET" events --json | jq -c '[.[] | select(.type=="baseline_accepted")]' > "$RUN/out/accept-after-restart.json"
check "after the replay the log still holds the one acceptance" "length==1 and .[0].payload.sha==\"$T1\" and .[0].actor==\"human\"" "$RUN/out/accept-after-restart.json"
"$FLEET" baseline status --json > "$RUN/out/status-restart.json"
check "status after the restart: trunk $(echo "$T3" | cut -c1-12), nothing carried" ".trunk==\"$T3\" and .carried==[]" "$RUN/out/status-restart.json"
source_only h3 H3 rich/_loop.py; wait_job h3 H3
check "H3: landed with verdict pass" '.job.state=="landed" and .job.verdict.verdict=="pass"' "$RUN/out/H3.json"
T4=$(tip)
check "the baseline after the restart and H3: $PICK still skipped, nothing carried" ".outcomes[\"$PICK\"]==\"skipped\" and (has(\"carried\")|not)" "$(baseline "$T4")"
! grep "baseline would lose passing tests" "$RUN/fleetd.log" | grep -v "sha=$T1" | grep -q . || fail "a later baseline logged a lost test"
ok "no baseline after the pushed trunk's logged a lost test"

step "8. (6) reload: verify_width 1 -> 2 and verify_timeout 12m -> 11m by SIGHUP"
[ ! -e "$D/test-slot.lock.1" ] || fail "a second slot file exists at width 1"
ok "at width 1 only the first slot file exists: $(ls "$D" | grep test-slot | tr '\n' ' ')"
jq '.verify_width=2 | .verify_timeout="11m"' "$D/config.json" > "$RUN/out/cfg.json" && cp "$RUN/out/cfg.json" "$D/config.json"
kill -HUP "$DPID"
for _ in $(seq 50); do grep -q 'msg="config reloaded"' "$RUN/fleetd.log" && break; sleep 0.1; done
line=$(grep 'msg="config reloaded"' "$RUN/fleetd.log" | tail -1); echo "  fleetd.log: $line"
[[ "$line" == *'changed="[verify_width: 0 -> 2 verify_timeout: 12m -> 11m]"'* ]] && [[ "$line" == *'needs_restart=[]'* ]] \
  || fail "the reload did not list verify_width and verify_timeout as applied"
ok "the reload lists verify_width and verify_timeout as changed, nothing as needing a restart"
kill -0 "$DPID" || fail "SIGHUP stopped fleetd"
source_only w1 W1 rich/_ratio.py; source_only w2 W2 rich/_loop.py
wait_job w1 W1; wait_job w2 W2
check "W1 landed" '.job.state=="landed"' "$RUN/out/W1.json"; check "W2 landed" '.job.state=="landed"' "$RUN/out/W2.json"
overlap() { # overlap JOB_A JOB_B: seconds the two verifications' slot intervals overlap (negative: a gap)
  jq -s --arg a "$1" --arg b "$2" '[.[] | select(.job==$a)] as $x | [.[] | select(.job==$b)] as $y
    | ([$x[-1].ended_at, $y[-1].ended_at] | min) - ([$x[-1].started_at, $y[-1].started_at] | max)' "$D/verify/slots.jsonl"
}
J1=$(cat "$RUN/out/W1.id"); J2=$(cat "$RUN/out/W2.id")
grep -E "\"job\":\"($J1|$J2)\"" "$D/verify/slots.jsonl" | jq -c '{job, attempt, started_at, ended_at, baseline, verdict}' | sed 's/^/  slots.jsonl: /'
o=$(overlap "$J1" "$J2"); echo "  W1 ($J1) and W2 ($J2) held their slots at the same time for $o s"
[ "$(echo "$o > 1" | bc)" = 1 ] || fail "width 2: the two verifications did not overlap ($o s)"
ok "width 2: W1's and W2's verifications overlapped by $o s"
[ -e "$D/test-slot.lock.1" ] || fail "no second slot file after widening"
ok "the second slot file was created: $(ls "$D" | grep test-slot | tr '\n' ' ')"
check "W2 was verified behind W1 (speculative) and landed on W1's commit" ".job.old==\"$(jq -r .job.new "$RUN/out/W1.json")\"" "$RUN/out/W2.json"

step "9. (6) back to width 1 by fleet reload: the next two do not overlap"
jq '.verify_width=1' "$D/config.json" > "$RUN/out/cfg.json" && cp "$RUN/out/cfg.json" "$D/config.json"
"$FLEET" reload --json > "$RUN/out/reload.json"; echo "  fleet reload: $(jq -c . "$RUN/out/reload.json")"
check "the reload reports verify_width 2 -> 1 as changed" '.changed==["verify_width: 2 -> 1"] and .needs_restart==[]' "$RUN/out/reload.json"
source_only w3 W3 rich/_ratio.py; source_only w4 W4 rich/_loop.py
wait_job w3 W3; wait_job w4 W4
check "W3 landed" '.job.state=="landed"' "$RUN/out/W3.json"; check "W4 landed" '.job.state=="landed"' "$RUN/out/W4.json"
J3=$(cat "$RUN/out/W3.id"); J4=$(cat "$RUN/out/W4.id")
grep -E "\"job\":\"($J3|$J4)\"" "$D/verify/slots.jsonl" | jq -c '{job, attempt, started_at, ended_at, baseline, verdict}' | sed 's/^/  slots.jsonl: /'
o=$(overlap "$J3" "$J4"); echo "  W3 ($J3) and W4 ($J4): overlap $o s (negative is the gap between them)"
[ "$(echo "$o < 0" | bc)" = 1 ] || fail "width 1: the two verifications overlapped ($o s)"
ok "width 1: W4's verification started $(echo "0 - $o" | bc) s after W3's ended"
kill -TERM "$DPID"; wait "$DPID" 2>/dev/null || true; DPID=""
echo "  fleetd stopped; containers left: $(docker ps -aq --filter "label=fleet.dir=$LABEL" | wc -l)"

step "ALL ASSERTIONS PASSED ($N checks)"
