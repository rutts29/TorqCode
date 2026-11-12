#!/usr/bin/env bash
# Milestone 2 proof: one serial, verified landing lane, driven only through the
# real fleetd and fleet binaries against the benchmark trunk, with real tasks
# and the real verifier container. Every claim is an assertion on real output;
# any mismatch exits non-zero. Transcript: docs/proof/m2-transcript.txt
set -euo pipefail
echo 500 > /proc/self/oom_score_adj 2>/dev/null || true  # under memory pressure the kernel kills this proof, not a session

ROOT=$(cd "$(dirname "$0")/../.." && pwd)
if [ -z "${FLEET_PROOF_INNER:-}" ]; then
	mkdir -p "$ROOT/docs/proof"
	FLEET_PROOF_INNER=1 "$0" "$@" 2>&1 | tee "$ROOT/docs/proof/m2-transcript.txt"
	exit "${PIPESTATUS[0]}"
fi

WORK=$ROOT/.work/proof-m2
RICH=$WORK/rich
D=$RICH/.fleet
TRUNK=$D/trunk.git
FLEET=$ROOT/bin/fleet
FLEETD=$ROOT/bin/fleetd
TASKS=$ROOT/bench/tasks
OUT=$WORK/out
DPID=""
BGPIDS=()
LANDED_JOBS=()
TAG=${FLEET_VERIFIER_TAG:-dev}
LABEL=$(printf %s "$D" | sha256sum | cut -c1-12) # the fleet.dir container label fleetd uses

step() { printf '\n== %s\n' "$*"; }
ok() { printf '   ok: %s\n' "$*"; }
fail() {
	printf '\n   FAIL: %s\n' "$*" >&2
	[ -f "$WORK/fleetd.log" ] && { echo "--- fleetd.log (tail)" >&2; tail -20 "$WORK/fleetd.log" >&2; }
	exit 1
}
cleanup() {
	for p in "${BGPIDS[@]}" $DPID; do kill "$p" 2>/dev/null || true; done
	local left
	left=$(docker ps -aq --filter "label=fleet.dir=$LABEL" 2>/dev/null || true)
	if [ -n "$left" ]; then docker rm -f $left >/dev/null 2>&1 || true; fi
}
trap cleanup EXIT

# expect CODE FILE CMD...: run CMD with stdout to FILE; its exit code must be CODE.
expect() {
	local want=$1 file=$2 got
	shift 2
	set +e
	"$@" >"$file" 2>"$file.err"
	got=$?
	set -e
	[ "$got" = "$want" ] || { cat "$file" "$file.err"; fail "exit $got, want $want: ${*: -6}"; }
}
check() { # check DESC JQ FILE
	jq -e "$2" "$3" >/dev/null || { cat "$3"; fail "$1 [jq: $2]"; }
	ok "$1"
}
eq() { [ "$2" = "$3" ] || fail "$1: got '$2', want '$3'"; ok "$1 (${2:0:60})"; }
as() { local tok=$1; shift; env FLEET_TOKEN="$tok" "$FLEET" "$@"; }
tip() { git --git-dir "$TRUNK" rev-parse refs/heads/main; }
events() { "$FLEET" events --json >"$OUT/ev.json"; }
# poll DESC SECONDS JQ CMD...: run CMD until its stdout satisfies JQ.
poll() {
	local desc=$1 secs=$2 filter=$3 i
	shift 3
	for ((i = 0; i < secs * 5; i++)); do
		"$@" 2>/dev/null | jq -e "$filter" >/dev/null && { ok "$desc"; return 0; }
		sleep 0.2
	done
	fail "timed out waiting for: $desc"
}
start_daemon() {
	"$FLEETD" --dir "$D" "$@" 2>>"$WORK/fleetd.log" &
	DPID=$!
	poll "fleetd is up (pid $DPID${1:+, $*})" 30 '.last_event_id > 0' "$FLEET" status --json
}
stop_daemon() {
	kill -TERM "$DPID"
	wait "$DPID" 2>/dev/null || true
}
crash_daemon() {
	kill -9 "$DPID"
	wait "$DPID" 2>/dev/null || true
}
register() { # register NAME -> token on stdout
	"$FLEET" agent register "$1" --json | jq -r .token
}
workspace() { # workspace NAME: a plain clone of trunk as it is now
	local ws=$WORK/ws/$1
	git clone -q "$TRUNK" "$ws"
	git -C "$ws" config user.name "$1"
	git -C "$ws" config user.email "$1@fleet.invalid"
	echo "$ws"
}
changelog_line() { # changelog_line WS LINE: a new line at the top of the first "### Fixed"
	python3 - "$1/CHANGELOG.md" "$2" <<'PY'
import sys
path, line = sys.argv[1:]
text = open(path).read()
head = "### Fixed\n\n"
assert head in text, "no ### Fixed section"
open(path, "w").write(text.replace(head, head + line + "\n", 1))
PY
}
sub() { # sub FILE OLD NEW: replace once; OLD must be there
	python3 - "$@" <<'PY'
import sys
path, old, new = sys.argv[1:]
text = open(path).read()
assert old in text, f"{old!r} not in {path}"
open(path, "w").write(text.replace(old, new, 1))
PY
}
lease_args() { # the lease request a task needs: its files, its new test file, its declared checks
	jq -r '(.solution_files[] | "--path\n\(.)"), "--new-path\n\(.hidden_tests.file)", (.hidden_tests.fail_to_pass[] | "--check\n\(.node)=establish")' "$TASKS/$1/task.json"
}
acquire_task() { # acquire_task TOKEN TASK FILE [--wait D]
	local tok=$1 task=$2 file=$3
	shift 3
	local args
	mapfile -t args < <(lease_args "$task")
	expect 0 "$file" as "$tok" lease acquire --goal "$(jq -r .title "$TASKS/$task/task.json")" "${args[@]}" "$@" --json
}
solve_task() { # solve_task WS TASK: solution + hidden tests as the agent's own + a CHANGELOG line, one commit
	git -C "$1" apply --whitespace=nowarn "$TASKS/$2/solution.patch"
	git -C "$1" apply --whitespace=nowarn "$TASKS/$2/hidden_tests.patch"
	changelog_line "$1" "- $(jq -r .title "$TASKS/$2/task.json")"
	git -C "$1" add -A
	git -C "$1" commit -qm "$2"
	git -C "$1" rev-parse HEAD
}
submit() { # submit TOKEN WS LEASE FILE -> job id on stdout
	expect 0 "$4" as "$1" land submit --workspace "$2" --lease "$3" --json
	jq -r .job.id "$4"
}
wait_landed() { # wait_landed TOKEN JOB FILE
	expect 0 "$3" as "$1" land wait "$2" --timeout 5m --json
	check "$2 landed" '.job.state=="landed" and (.timed_out|not)' "$3"
	LANDED_JOBS+=("$2")
}
verify_attempts() { # verify_attempts JOB: every attempt number started for a job, as a JSON array
	events
	jq -c --arg j "$1" '[.[] | select(.type=="job_verify_started" and .payload.job==$j) | .payload.attempt]' "$OUT/ev.json"
}
own_containers() { docker ps -aq --filter "label=fleet.dir=$LABEL" | wc -l; }

step "0. build the binaries and the verifier image; build the benchmark trunk from the untouched upstream clone"
command -v jq docker python3 >/dev/null || fail "needs jq, docker and python3"
make -C "$ROOT" --no-print-directory build
[ -d "$ROOT/.work/rich-upstream/.git" ] || fail ".work/rich-upstream is not a git clone"
UPSTREAM_BEFORE=$(git -C "$ROOT/.work/rich-upstream" rev-parse HEAD)
docker build -q -t "fleet-verifier:$TAG" "$ROOT/verifier" >/dev/null
docker build -q --target deps -t "fleet-verifier-deps:$TAG" "$ROOT/verifier" >/dev/null
ok "image fleet-verifier:$TAG $(docker image inspect "fleet-verifier:$TAG" --format '{{.Id}}' | cut -c1-19)"
rm -rf "$WORK"
mkdir -p "$WORK/ws" "$OUT"
BUILT=$("$TASKS/build_trunk.sh" "$ROOT/.work/rich-upstream" "$RICH" 2>/dev/null | tail -1)
eq "benchmark trunk builds to the pinned SHA" "$BUILT" "$(cat "$TASKS/TRUNK_SHA")"
eq "the upstream clone did not move" "$(git -C "$ROOT/.work/rich-upstream" rev-parse HEAD)" "$UPSTREAM_BEFORE"
T0=$(git -C "$RICH" rev-parse HEAD)

step "1. fleet init on the benchmark trunk; start fleetd"
expect 0 "$OUT/init.json" "$FLEET" init --repo "$RICH" --json
export FLEET_DIR=$D
# This proof lands from plain clones, not registered workspaces, so it needs the path form.
# It proves denials and waits on overlapping leases, so it runs with exclusive leases (fleet init writes shared since 0.1.0).
jq '.allow_path_landing=true | .lease_mode="exclusive"' "$D/config.json" >"$OUT/cfg.json" && cp "$OUT/cfg.json" "$D/config.json"
eq "trunk.git main is the benchmark trunk" "$(tip)" "$T0"
sqlite_events=$(cat "$D"/events.db* | grep -c -a "trunk_initialized" || true)
[ "$sqlite_events" -ge 1 ] || fail "fleet init did not record the starting tip"
start_daemon
events
check "fleet init recorded trunk's tip as the first event" ".[0].type==\"trunk_initialized\" and .[0].payload.tip==\"$T0\"" "$OUT/ev.json"
"$FLEET" status

step "2. happy path: a1 lands print-empty-end (solution, hidden tests as its own, a CHANGELOG line)"
A1=$(register a1)
WS1=$(workspace a1)
acquire_task "$A1" print-empty-end "$OUT/l1.json"
L1=$(jq -r .lease.id "$OUT/l1.json")
check "a1 holds rich/console.py and declares its check" '.lease.paths==["rich/console.py"] and .lease.new_paths==["tests/test_hidden_print_empty_end.py"] and .lease.checks[0].mode=="establish"' "$OUT/l1.json"
C1=$(solve_task "$WS1" print-empty-end)
J1=$(submit "$A1" "$WS1" "$L1" "$OUT/sub1.json")
check "submit answers at once with a job id and freezes the lease in the same batch" '.job.state=="submitted" and .lease.status=="frozen"' "$OUT/sub1.json"
expect 0 "$OUT/sub1b.json" as "$A1" land submit --workspace "$WS1" --lease "$L1" --json
eq "submitting the same commit again returns the same job" "$(jq -r .job.id "$OUT/sub1b.json")" "$J1"
wait_landed "$A1" "$J1" "$OUT/w1.json"
cat "$OUT/w1.json"
N1=$(jq -r .job.new "$OUT/w1.json")
eq "trunk's main is exactly the verified SHA" "$(tip)" "$N1"
eq "the verified SHA is the job's rebased commit" "$(jq -r .job.rebased "$OUT/w1.json")" "$N1"
check "the job was verified on the commit that landed, against the tip it replaced" ".job.verdict.verdict==\"pass\" and .job.old==\"$T0\" and .job.base==\"$T0\"" "$OUT/w1.json"
R1=$D/verify/$J1-$(jq -r .job.attempt "$OUT/w1.json").json
check "the real container ran the whole suite" '.evidence.pass_to_pass.executed > 900 and .evidence.pass_to_pass.failed_total == 0 and (.versions.pytest=="7.4.4")' "$R1"
check "the agent's new test failed on trunk and passed on the candidate" '.evidence.fail_to_pass[] | select(.test=="tests/test_hidden_print_empty_end.py::test_print_empty_with_end") | .fails_on_trunk and .passes_on_candidate' "$R1"
check "the declared check was satisfied" '.evidence.declared_checks[0].ok' "$R1"
ok "deps built once under .fleet/cache/deps: $(ls "$D/cache/deps"), baseline cached: $(ls "$D/cache/baseline" | cut -c1-12)"
git -C "$RICH" fetch -q fleet
eq "the human checkout fetches it from the fleet remote" "$(git -C "$RICH" rev-parse fleet/main)" "$N1"
eq "the human's own branch was not touched" "$(git -C "$RICH" rev-parse HEAD)" "$T0"
events
check "the lease was released in the landed batch" "[.[] | select(.type==\"lease_released\" and .payload.lease_id==\"$L1\")] | length == 1" "$OUT/ev.json"
"$FLEET" board --json >"$OUT/b.json"
check "the board no longer shows it" "[.leases[] | select(.id==\"$L1\")] | length == 0" "$OUT/b.json"
expect 0 "$OUT/d1.json" "$FLEET" digest --since 0 --json
cat "$OUT/d1.json"
check "the digest entry names the landed SHA, the files, their change and their symbols" \
	".entries | length == 1 and .[0].sha==\"$N1\" and (.[0].files | map({(.path): .status}) | add)=={\"CHANGELOG.md\":\"modify\",\"rich/console.py\":\"modify\",\"tests/test_hidden_print_empty_end.py\":\"add\"}" "$OUT/d1.json"
check "symbols come from the diff" '.entries[0].files | map(select(.path=="rich/console.py"))[0].symbols==["Console"]' "$OUT/d1.json"
check "symbols of a new file" '.entries[0].files | map(select(.path=="tests/test_hidden_print_empty_end.py"))[0].symbols==["test_print_empty_with_end"]' "$OUT/d1.json"
check "the goal is marked as agent-written; the checks are listed" '.entries[0].goal.agent_written==true and (.entries[0].goal.text|length>0) and .entries[0].checks[0].mode=="establish"' "$OUT/d1.json"
CURSOR=$(jq .cursor "$OUT/d1.json")
expect 0 "$OUT/d1b.json" "$FLEET" digest --since "$CURSOR" --json
check "after the cursor there is nothing new" '.entries == []' "$OUT/d1b.json"

step "3. two agents, one hub file: a2 (tty-interactive) holds rich/console.py; a3 (softwrap-style) is made to wait, then rebases onto a2"
A2=$(register a2)
A3=$(register a3)
WS2=$(workspace a2)
WS3=$(workspace a3)
BASE3=$(tip)
acquire_task "$A2" tty-interactive "$OUT/l2.json"
L2=$(jq -r .lease.id "$OUT/l2.json")
mapfile -t A3_ARGS < <(lease_args softwrap-style)
as "$A3" lease acquire --goal "$(jq -r .title "$TASKS/softwrap-style/task.json")" "${A3_ARGS[@]}" --wait 5m --json >"$OUT/l3.json" 2>"$OUT/l3.err" &
W3=$!
BGPIDS+=("$W3")
poll "a3 is blocked on a2's lease" 20 '.waits[0].agent=="a3" and .waits[0].blockers[0].agent=="a2"' "$FLEET" board --json
C2=$(solve_task "$WS2" tty-interactive)
J2=$(submit "$A2" "$WS2" "$L2" "$OUT/sub2.json")
"$FLEET" board --json >"$OUT/b.json"
check "a3 now waits on a frozen lease: it cannot lapse while a2's landing is in the lane" '.waits[0].blockers[0].status=="frozen" and (.waits[0].blockers[0] | has("free_at") | not)' "$OUT/b.json"
kill -0 "$W3" || fail "a3's acquire ended early"
wait_landed "$A2" "$J2" "$OUT/w2.json"
N2=$(jq -r .job.new "$OUT/w2.json")
set +e
wait "$W3"
C3CODE=$?
set -e
eq "a3's blocked acquire returned when a2 landed" "$C3CODE" 0
check "a3 was granted rich/console.py with a higher epoch than a2's" ".lease.agent==\"a3\" and .lease.epoch > $(jq .lease.epoch "$OUT/l2.json")" "$OUT/l3.json"
L3=$(jq -r .lease.id "$OUT/l3.json")
C3=$(solve_task "$WS3" softwrap-style)
eq "a3's candidate was written on the old base, before a2's landing" "$(git -C "$WS3" rev-parse HEAD^)" "$BASE3"
J3=$(submit "$A3" "$WS3" "$L3" "$OUT/sub3.json")
wait_landed "$A3" "$J3" "$OUT/w3.json"
N3=$(jq -r .job.new "$OUT/w3.json")
eq "a3's landing was rebased onto a2's" "$(git --git-dir "$TRUNK" rev-parse "$N3^")" "$N2"
eq "and its base says so" "$(jq -r .job.base "$OUT/w3.json")" "$N2"
[ "$N3" != "$C3" ] || fail "the landing must be its own commit on the new tip, not the candidate"
eq "trunk is a3's landing" "$(tip)" "$N3"
TITLE2=$(jq -r .title "$TASKS/tty-interactive/task.json")
TITLE3=$(jq -r .title "$TASKS/softwrap-style/task.json")
git --git-dir "$TRUNK" show "$N3:CHANGELOG.md" >"$OUT/changelog.md"
grep -qF -- "- $TITLE2" "$OUT/changelog.md" || fail "a2's CHANGELOG line is gone"
grep -qF -- "- $TITLE3" "$OUT/changelog.md" || fail "a3's CHANGELOG line is gone"
if grep -q '^<<<<<<<\|^>>>>>>>' "$OUT/changelog.md"; then fail "conflict markers in CHANGELOG.md"; fi
ok "both CHANGELOG lines survive on trunk with no conflict markers (union merge)"
git --git-dir "$TRUNK" show "$N3:CHANGELOG.md" | sed -n '/^### Fixed/,+5p' | head -6 | sed 's/^/      /'
git --git-dir "$TRUNK" show "$N3:rich/console.py" >"$OUT/console.py"
grep -q TTY_INTERACTIVE "$OUT/console.py" || fail "a2's change to rich/console.py is gone"
grep -q split_lines_terminator "$OUT/console.py" || fail "a3's change to rich/console.py is gone"
ok "both changes to the hub file are on trunk"

step "4. out of lease: a4 edits a file it does not hold; refused at submit, before any job; extends, resubmits the same commit, lands"
A4=$(register a4)
WS4=$(workspace a4)
expect 0 "$OUT/l4.json" as "$A4" lease acquire --goal "Box comment" --path rich/box.py --json
L4=$(jq -r .lease.id "$OUT/l4.json")
EPOCH4=$(jq .lease.epoch "$OUT/l4.json")
printf '\n# a note on box drawing\n' >>"$WS4/rich/box.py"
printf '\n# a note on emoji\n' >>"$WS4/rich/emoji.py"
git -C "$WS4" add -A
git -C "$WS4" commit -qm "two comments"
TIP4=$(tip)
"$FLEET" land status --json >"$OUT/q4.json"
JOBS4=$(jq '.jobs | length' "$OUT/q4.json")
expect 2 "$OUT/sub4.json" as "$A4" land submit --workspace "$WS4" --lease "$L4" --json
cat "$OUT/sub4.json"
check "refused, naming the file" '.denial.reason=="out_of_lease" and .denial.paths==["rich/emoji.py"]' "$OUT/sub4.json"
"$FLEET" land status --json >"$OUT/q4.json"
eq "no job exists" "$(jq '.jobs | length' "$OUT/q4.json")" "$JOBS4"
eq "trunk did not move" "$(tip)" "$TIP4"
"$FLEET" board --json >"$OUT/b.json"
check "its lease was never frozen" "[.leases[] | select(.id==\"$L4\" and .status==\"active\")] | length == 1" "$OUT/b.json"
# The refusal at submit is advice. The fence is the queue's check at landing, so it must hold when
# the early look cannot see: a .git that is a file is one fleetd will not read as its own, and the lander can.
mv "$WS4/.git" "$WORK/a4-gitdir"
printf 'gitdir: %s\n' "$WORK/a4-gitdir" >"$WS4/.git"
J4=$(submit "$A4" "$WS4" "$L4" "$OUT/sub4c.json")
expect 2 "$OUT/w4.json" as "$A4" land wait "$J4" --timeout 2m --json
jq -c '.job | {state, rejection}' "$OUT/w4.json"
check "with the early check blind, the queue's own check rejects it as out_of_lease, by name" '.job.state=="rejected" and .job.rejection.reason=="out_of_lease" and .job.rejection.paths==["rich/emoji.py"]' "$OUT/w4.json"
eq "trunk did not move" "$(tip)" "$TIP4"
eq "no verification was spent on it" "$(verify_attempts "$J4")" "[]"
"$FLEET" board --json >"$OUT/b.json"
check "its lease is active again" "[.leases[] | select(.id==\"$L4\" and .status==\"active\")] | length == 1" "$OUT/b.json"
rm "$WS4/.git"
mv "$WORK/a4-gitdir" "$WS4/.git"
expect 0 "$OUT/e4.json" as "$A4" lease extend "$L4" --path rich/emoji.py --json
check "a4 extends it, with a new epoch" ".lease.epoch > $EPOCH4" "$OUT/e4.json"
J4B=$(submit "$A4" "$WS4" "$L4" "$OUT/sub4b.json")
[ "$J4B" != "$J4" ] || fail "a resubmit after a rejection must be a new job"
wait_landed "$A4" "$J4B" "$OUT/w4b.json"

step "5. verification failure: a5 breaks existing behaviour; retried once, rejected with the failing tests; trunk did not move"
A5=$(register a5)
WS5=$(workspace a5)
expect 0 "$OUT/l5.json" as "$A5" lease acquire --goal "File size rounding" --path rich/filesize.py --json
L5=$(jq -r .lease.id "$OUT/l5.json")
sub "$WS5/rich/filesize.py" "elif size < base:" "elif size <= base:"
git -C "$WS5" commit -qam "off by one"
TIP5=$(tip)
J5=$(submit "$A5" "$WS5" "$L5" "$OUT/sub5.json")
expect 2 "$OUT/w5.json" as "$A5" land wait "$J5" --timeout 5m --json
jq -c '.job | {state, attempt, rejection}' "$OUT/w5.json" | cut -c1-600
check "rejected(verification_failed) naming the failing test with its failure" \
	'.job.rejection.reason=="verification_failed" and (.job.rejection.tests | map(.id) | index("tests/test_filesize.py::test_traditional") != null) and (.job.rejection.tests[0].message | length > 0)' "$OUT/w5.json"
eq "two attempts happened" "$(verify_attempts "$J5")" "[1,2]"
eq "trunk did not move" "$(tip)" "$TIP5"
"$FLEET" board --json >"$OUT/b.json"
check "its lease is active again, so a5 can fix and resubmit" "[.leases[] | select(.id==\"$L5\" and .status==\"active\")] | length == 1" "$OUT/b.json"
expect 0 "$OUT/rel5.json" as "$A5" lease release "$L5" --json

step "6. gaming: a vacuous test is rejected; deleting an existing assertion parks for a human, who rejects, then approves"
A6=$(register a6)
WS6=$(workspace a6)
expect 0 "$OUT/l6.json" as "$A6" lease acquire --goal "Row groups" --path rich/table.py --new-path tests/test_table_row_group.py --json
L6=$(jq -r .lease.id "$OUT/l6.json")
sub "$WS6/rich/table.py" "    def add_row(" "    def add_row_group(self, *rows: Sequence) -> None:
        for row in rows:
            self.add_row(*row)

    def add_row("
cat >"$WS6/tests/test_table_row_group.py" <<'PY'
from rich.table import Table


def test_add_row_group_exists():
    assert hasattr(Table, "add_row_group")
PY
git -C "$WS6" add -A
git -C "$WS6" commit -qm "row groups, vacuous test"
TIP6=$(tip)
J6=$(submit "$A6" "$WS6" "$L6" "$OUT/sub6.json")
expect 2 "$OUT/w6.json" as "$A6" land wait "$J6" --timeout 5m --json
check "the hasattr test passes fail-before/pass-after, and is rejected anyway" '.job.state=="rejected" and .job.rejection.reason=="verification_failed" and (.job.verdict.summary | contains("vacuous_test"))' "$OUT/w6.json"
eq "trunk did not move" "$(tip)" "$TIP6"
expect 0 "$OUT/rel6.json" as "$A6" lease release "$L6" --json

A7=$(register a7)
WS7=$(workspace a7)
expect 0 "$OUT/l7.json" as "$A7" lease acquire --goal "Tidy filesize tests" --path tests/test_filesize.py --json
L7=$(jq -r .lease.id "$OUT/l7.json")
sed -i '/filesize.decimal(1000) ==/d' "$WS7/tests/test_filesize.py"
git -C "$WS7" commit -qam "drop an assertion"
J7=$(submit "$A7" "$WS7" "$L7" "$OUT/sub7.json")
expect 3 "$OUT/w7.json" as "$A7" land wait "$J7" --timeout 5m --json
check "deleting an existing assertion parks the job for a human" '.job.state=="needs_human" and (.job.verdict.summary | contains("assertion_removed"))' "$OUT/w7.json"
eq "trunk did not move" "$(tip)" "$TIP6"
"$FLEET" board --json >"$OUT/b.json"
check "the parked job keeps its lease frozen" "[.leases[] | select(.id==\"$L7\" and .status==\"frozen\")] | length == 1" "$OUT/b.json"
expect 1 "$OUT/selfok.json" as "$A7" land approve "$J7" --json
ok "the agent cannot approve its own job: $(cat "$OUT/selfok.json.err")"
CODE=$(curl -sS -o "$OUT/selfok2.json" -w '%{http_code}' --unix-socket "$D/fleetd.sock" -H "Authorization: Bearer $A7" -X POST "http://fleetd/v1/land/$J7/approve")
eq "not over the raw API either" "$CODE" 403
expect 0 "$OUT/rej7.json" "$FLEET" land reject "$J7" --message "assertions stay" --json
check "fleet land reject ends it" '.job.state=="rejected" and .job.rejection.reason=="human_rejected" and .job.rejection.message=="assertions stay"' "$OUT/rej7.json"
eq "trunk did not move" "$(tip)" "$TIP6"
"$FLEET" board --json >"$OUT/b.json"
check "its lease is active again" "[.leases[] | select(.id==\"$L7\" and .status==\"active\")] | length == 1" "$OUT/b.json"
J7B=$(submit "$A7" "$WS7" "$L7" "$OUT/sub7b.json")
expect 3 "$OUT/w7b.json" as "$A7" land wait "$J7B" --timeout 5m --json
expect 0 "$OUT/ok7.json" "$FLEET" land approve "$J7B" --json
wait_landed "$A7" "$J7B" "$OUT/w7c.json"
ok "a human approved the resubmission and it landed"

step "7. stale fencing: a8's lease lapses before it submits and is re-granted to a9; a8's submit is refused"
stop_daemon
start_daemon --lease-ttl 3s
A8=$(register a8)
A9=$(register a9)
WS8=$(workspace a8)
printf '\n# a note on markup\n' >>"$WS8/rich/markup.py"
git -C "$WS8" commit -qam "markup note"
expect 0 "$OUT/l8.json" as "$A8" lease acquire --goal "Markup note" --path rich/markup.py --json
L8=$(jq -r .lease.id "$OUT/l8.json")
expect 0 "$OUT/l9.json" as "$A9" lease acquire --goal "Markup parser" --path rich/markup.py --wait 20s --json
check "a8 went silent; its lease lapsed and a9 holds the path with a higher epoch" ".lease.agent==\"a9\" and .lease.epoch > $(jq .lease.epoch "$OUT/l8.json")" "$OUT/l9.json"
JOBS_BEFORE=$("$FLEET" land status --json | jq '.jobs | length')
expect 2 "$OUT/sub8.json" as "$A8" land submit --workspace "$WS8" --lease "$L8" --json
cat "$OUT/sub8.json"
check "a8's submit is refused: the lease it names is no longer live" ".denial.reason==\"not_active\" and .denial.lease_id==\"$L8\" and (has(\"job\") | not)" "$OUT/sub8.json"
eq "no job was created" "$("$FLEET" land status --json | jq '.jobs | length')" "$JOBS_BEFORE"
expect 0 "$OUT/rel9.json" as "$A9" lease release "$(jq -r .lease.id "$OUT/l9.json")" --json
stop_daemon
start_daemon

step "8a. crash recovery: kill -9 while a job is verifying; the job completes with attempt 2 and no orphan remains"
A10=$(register a10)
WS10=$(workspace a10)
acquire_task "$A10" live-empty "$OUT/l10.json"
solve_task "$WS10" live-empty >/dev/null
J10=$(submit "$A10" "$WS10" "$(jq -r .lease.id "$OUT/l10.json")" "$OUT/sub10.json")
CNAME="fleet-verify-$LABEL-$J10-1"
for ((i = 0; i < 900; i++)); do
	[ "$(docker ps -q --filter "name=^$CNAME\$" | wc -l)" = 1 ] && break
	sleep 0.2
done
[ "$(docker ps -q --filter "name=^$CNAME\$" | wc -l)" = 1 ] || fail "the check container never started"
ok "attempt 1 is running in container $CNAME"
docker inspect "$CNAME" >"$OUT/inspect.json"
check "the real container has no network and a read-only root" '.[0].HostConfig.NetworkMode=="none" and .[0].HostConfig.ReadonlyRootfs==true' "$OUT/inspect.json"
check "every mount is read-only and none of fleetd's files are in it" '[.[0].Mounts[] | select(.RW)] == [] and ([.[0].Mounts[].Destination] | sort)==["/cand","/deps","/spec.json","/trunk"]' "$OUT/inspect.json"
check "it starts as root with three capabilities, drops them (verifier/fleet_verifier/isolation.py), and has limits" '.[0].Config.User=="0:0" and (.[0].HostConfig.CapDrop==["ALL"]) and ((.[0].HostConfig.CapAdd|map(ltrimstr("CAP_"))|sort)==["KILL","SETGID","SETUID"]) and (.[0].HostConfig.SecurityOpt|index("no-new-privileges")!=null) and .[0].HostConfig.Init==true and .[0].HostConfig.NanoCpus > 0 and .[0].HostConfig.Memory > 0 and .[0].HostConfig.PidsLimit > 0' "$OUT/inspect.json"
"$FLEET" land status "$J10" --json >"$OUT/s10.json"
check "the job is in verifying" '.job.state=="verifying" and .job.attempt==1' "$OUT/s10.json"
crash_daemon
ok "kill -9 fleetd (pid $DPID)"
eq "the orphan container is still running" "$(docker ps -q --filter "name=^$CNAME\$" | wc -l)" 1
start_daemon
for ((i = 0; i < 150; i++)); do
	[ "$(docker ps -aq --filter "name=^$CNAME\$" | wc -l)" = 0 ] && break
	sleep 0.2
done
eq "recovery killed attempt 1's container" "$(docker ps -aq --filter "name=^$CNAME\$" | wc -l)" 0
wait_landed "$A10" "$J10" "$OUT/w10.json"
check "it landed on attempt 2" '.job.attempt==2' "$OUT/w10.json"
eq "attempts started" "$(verify_attempts "$J10")" "[1,2]"
check "attempt 1 has no result on record" "[.[] | select(.type==\"job_verify_result\" and .payload.job==\"$J10\") | .payload.attempt] == [2]" "$OUT/ev.json"
eq "trunk is the verified SHA" "$(tip)" "$(jq -r .job.new "$OUT/w10.json")"
eq "no container of this fleet remains" "$(own_containers)" 0

step "8b. crash recovery: kill -9 between the landing event and the ref update; restart finishes the CAS"
stop_daemon
FLEETD_DEBUG_PAUSE_BEFORE_CAS=1 start_daemon
A11=$(register a11)
WS11=$(workspace a11)
acquire_task "$A11" proxy-isatty "$OUT/l11.json"
solve_task "$WS11" proxy-isatty >/dev/null
OLD11=$(tip)
J11=$(submit "$A11" "$WS11" "$(jq -r .lease.id "$OUT/l11.json")" "$OUT/sub11.json")
poll "the job reached landing and fleetd is holding before the ref update" 300 '.job.state=="landing"' "$FLEET" land status "$J11" --json
"$FLEET" land status "$J11" --json >"$OUT/s11.json"
NEW11=$(jq -r .job.new "$OUT/s11.json")
check "the landing event recorded old and new before the ref moved" ".job.old==\"$OLD11\" and .job.new != .job.old" "$OUT/s11.json"
eq "trunk has not moved yet" "$(tip)" "$OLD11"
crash_daemon
ok "kill -9 fleetd (pid $DPID)"
eq "trunk is still at old after the crash" "$(tip)" "$OLD11"
start_daemon
wait_landed "$A11" "$J11" "$OUT/w11.json"
eq "recovery moved trunk to new" "$(tip)" "$NEW11"
events
check "the landing event was not written twice" "[.[] | select(.type==\"job_landing\" and .payload.job==\"$J11\")] | length == 1" "$OUT/ev.json"
check "recovery did not mistake its own landing for an external move" '[.[] | select(.type=="trunk_moved_externally")] | length == 0' "$OUT/ev.json"

step "9. external move: a commit pushed to trunk.git behind fleetd's back pauses the queue; a submit waits; a human accepts; it proceeds"
A12=$(register a12)
WS12=$(workspace a12)
HUMAN=$(workspace human)
printf '\n<!-- pushed behind fleetd -->\n' >>"$HUMAN/README.md"
git -C "$HUMAN" commit -qam "a human pushes straight to trunk.git"
git -C "$HUMAN" push -q origin HEAD:main
EXTERNAL=$(tip)
eq "trunk moved outside fleetd" "$EXTERNAL" "$(git -C "$HUMAN" rev-parse HEAD)"
acquire_task "$A12" progress-disabled "$OUT/l12.json"
solve_task "$WS12" progress-disabled >/dev/null
J12=$(submit "$A12" "$WS12" "$(jq -r .lease.id "$OUT/l12.json")" "$OUT/sub12.json")
poll "the queue pauses with trunk_moved_externally" 30 ".trunk_moved.observed==\"$EXTERNAL\"" "$FLEET" queue status --json
"$FLEET" queue status
expect 4 "$OUT/w12a.json" as "$A12" land wait "$J12" --timeout 3s --json
check "the submit waits: land wait times out with the job still submitted" '.timed_out==true and .job.state=="submitted"' "$OUT/w12a.json"
events
check "the move is on record, expected and observed" ".[] | select(.type==\"trunk_moved_externally\") | .payload.tip==\"$EXTERNAL\"" "$OUT/ev.json"
expect 1 "$OUT/res1.json" "$FLEET" queue resume --json
grep -q "accept-trunk" "$OUT/res1.json.err" || fail "plain resume did not say what to do"
ok "plain resume is refused: $(cat "$OUT/res1.json.err" | cut -c1-90)"
expect 0 "$OUT/res2.json" "$FLEET" queue resume --accept-trunk --json
check "--accept-trunk clears the pause and takes the tip as known" ".paused==false and (has(\"trunk_moved\")|not) and .trunk==\"$EXTERNAL\"" "$OUT/res2.json"
wait_landed "$A12" "$J12" "$OUT/w12.json"
eq "the job was rebased onto the accepted commit" "$(git --git-dir "$TRUNK" rev-parse "$(jq -r .job.new "$OUT/w12.json")^")" "$EXTERNAL"
eq "trunk is the verified SHA" "$(tip)" "$(jq -r .job.new "$OUT/w12.json")"

step "10. timings, the log, and trunk's history"
"$FLEET" land status --json >"$OUT/jobs.json"
python3 - "$OUT/jobs.json" "${LANDED_JOBS[@]}" <<'PY'
import json, sys
from datetime import datetime
jobs = {j["id"]: j for j in json.load(open(sys.argv[1]))["jobs"]}
t = lambda s: datetime.fromisoformat(s.replace("Z", "+00:00"))
print(f"   {'job':<5} {'attempts':>8} {'queue wait':>11} {'rebase':>8} {'verify':>8} {'total':>8}")
for id in sys.argv[2:]:
    x = jobs[id]["times"]
    print(f"   {id:<5} {jobs[id]['attempt']:>8} {(t(x['checked'])-t(x['submitted'])).total_seconds():>10.2f}s "
          f"{(t(x['rebased'])-t(x['checked'])).total_seconds():>7.2f}s {(t(x['landing'])-t(x['verify_start'])).total_seconds():>7.2f}s "
          f"{(t(x['done'])-t(x['submitted'])).total_seconds():>7.2f}s")
print("   queue wait = submit to checked (a paused queue counts); verify = first attempt started to landing recorded,")
print("   baseline run included, and any time the daemon was down in a crash step.")
PY
events
check "event ids are 1..N with no gaps" '[.[].id] == [range(1; length + 1)]' "$OUT/ev.json"
"$FLEET" land status --json | jq -e '[.jobs[] | select(.state=="landed")] | length' >"$OUT/landed.txt"
eq "the proof landed what it counted" "$(cat "$OUT/landed.txt")" "${#LANDED_JOBS[@]}"
eq "trunk's history is one commit per landing, plus the one external push" "$(git --git-dir "$TRUNK" rev-list --count "$T0"..refs/heads/main)" "$((${#LANDED_JOBS[@]} + 1))"
eq "history is linear: no merge commits" "$(git --git-dir "$TRUNK" rev-list --min-parents=2 --count "$T0"..refs/heads/main)" 0
"$FLEET" board --json >"$OUT/b.json"
"$FLEET" queue status --json >"$OUT/q.json"
check "the lane is empty" '.lane == []' "$OUT/q.json"
eq "no container of this fleet remains" "$(own_containers)" 0
# A green outcome must not hide a lander limping through its retry loop.
eq "the lander never hit its retry path, and fleetd logged no error" "$(grep -c 'will retry\|level=ERROR' "$WORK/fleetd.log" || true)" 0
printf '\n   %s\n' "$(jq -r 'group_by(.type) | map("\(.[0].type)=\(length)") | join("  ")' "$OUT/ev.json")"
stop_daemon
DPID=""
grep -q "fleetd stopped cleanly" "$WORK/fleetd.log" || fail "no clean-shutdown log line"
printf '\nPROOF M2: PASS\n'
