#!/usr/bin/env bash
# Milestone 1 proof: the event log, projections and lease manager, driven
# only through the real fleetd and fleet binaries against a real Rich
# checkout. Every claim is an assertion on real output; any mismatch exits
# non-zero. Run from anywhere: scripts/proof/m1.sh
set -euo pipefail
echo 500 > /proc/self/oom_score_adj 2>/dev/null || true  # under memory pressure the kernel kills this proof, not a session

ROOT=$(cd "$(dirname "$0")/../.." && pwd)
WORK=$ROOT/.work/proof-m1
RICH=$WORK/rich
D=$RICH/.fleet
FLEET=$ROOT/bin/fleet
FLEETD=$ROOT/bin/fleetd
OUT=$WORK/out
DPID=""
BGPIDS=()

step() { printf '\n== %s\n' "$*"; }
ok() { printf '   ok: %s\n' "$*"; }
fail() {
	printf '\n   FAIL: %s\n' "$*" >&2
	[ -f "$WORK/fleetd.log" ] && { echo "--- fleetd.log (tail)" >&2; tail -20 "$WORK/fleetd.log" >&2; }
	exit 1
}
cleanup() {
	for p in "${BGPIDS[@]}" $DPID; do kill "$p" 2>/dev/null || true; done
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
# check DESC JQ FILE: jq -e must hold on FILE.
check() {
	jq -e "$2" "$3" >/dev/null || { cat "$3"; fail "$1 [jq: $2]"; }
	ok "$1"
}
# eq DESC GOT WANT
eq() { [ "$2" = "$3" ] || fail "$1: got '$2', want '$3'"; ok "$1 ($2)"; }
as() { local tok=$1; shift; env FLEET_TOKEN="$tok" "$FLEET" "$@"; }
status_field() { "$FLEET" status --json | jq -r "$1"; }
# wait_for DESC SECONDS JQ: poll the tokenless status until JQ holds.
wait_for() {
	local i
	for ((i = 0; i < $2 * 10; i++)); do
		"$FLEET" status --json 2>/dev/null | jq -e "$3" >/dev/null && { ok "$1"; return 0; }
		sleep 0.1
	done
	fail "timed out waiting for: $1"
}
start_daemon() {
	"$FLEETD" --dir "$D" "$@" 2>>"$WORK/fleetd.log" &
	DPID=$!
	wait_for "fleetd is up (pid $DPID${1:+, $*})" 10 '.last_event_id > 0'
}
now_ms() { awk '{ printf "%d", $1 * 1000 }' /proc/uptime; } # monotonic: this host's wall clock steps back

step "0. build the real binaries; copy the upstream Rich clone (never modified)"
make -C "$ROOT" --no-print-directory build
[ -d "$ROOT/.work/rich-upstream/.git" ] || fail ".work/rich-upstream is not a git clone"
rm -rf "$WORK"
mkdir -p "$WORK" "$OUT"
cp -a "$ROOT/.work/rich-upstream" "$RICH"
HEAD=$(git -C "$RICH" rev-parse HEAD)
REMOTES_BEFORE=$(git -C "$RICH" remote -v)
ok "Rich at $HEAD ($(git -C "$RICH" log -1 --format=%s | cut -c1-60))"

step "1. fleet init: bare trunk.git seeded from HEAD, fleet remote, .fleet/ excluded"
expect 0 "$OUT/init.json" "$FLEET" init --repo "$RICH" --json
cat "$OUT/init.json"
# This proof lands from plain clones, not registered workspaces, so it needs the path form.
# It proves denials and waits on overlapping leases, so it runs with exclusive leases (fleet init writes shared since 0.1.0).
jq '.allow_path_landing=true | .lease_mode="exclusive"' "$D/config.json" >"$OUT/cfg.json" && cp "$OUT/cfg.json" "$D/config.json"
eq "trunk.git is bare" "$(git --git-dir "$D/trunk.git" rev-parse --is-bare-repository)" true
eq "trunk main == checkout HEAD" "$(git --git-dir "$D/trunk.git" rev-parse refs/heads/main)" "$HEAD"
eq "remote fleet points at trunk.git" "$(git -C "$RICH" remote get-url fleet)" "$D/trunk.git"
git -C "$RICH" fetch --quiet fleet
eq "git fetch fleet works; fleet/main == HEAD" "$(git -C "$RICH" rev-parse fleet/main)" "$HEAD"
eq "checkout stays clean (.fleet/ excluded)" "$(git -C "$RICH" status --porcelain | wc -l)" 0
eq "other remotes untouched" "$(git -C "$RICH" remote -v | grep -v '^fleet' || true)" "$REMOTES_BEFORE"
expect 0 "$OUT/init2.json" "$FLEET" init --repo "$RICH" --json
check "init is idempotent: second run seeds nothing, main unchanged" ".seeded == false and .main == \"$HEAD\"" "$OUT/init2.json"
eq ".fleet/ listed once in info/exclude" "$(grep -c '^\.fleet/$' "$RICH/.git/info/exclude")" 1

step "2. start fleetd; a second daemon is refused; register agents a1 and a2"
export FLEET_DIR=$D
start_daemon
expect 1 "$OUT/second.txt" "$FLEETD" --dir "$D"
grep -q "another fleetd is running" "$OUT/second.txt.err" || fail "second daemon did not say why"
ok "second fleetd refused: $(grep -o 'another fleetd is running[^:]*' "$OUT/second.txt.err")"
eq "socket mode is 0600" "$(stat -c %a "$D/fleetd.sock")" 600
expect 0 "$OUT/a1.json" "$FLEET" agent register a1 --json
expect 0 "$OUT/a2.json" "$FLEET" agent register a2 --json
A1=$(jq -r .token "$OUT/a1.json")
A2=$(jq -r .token "$OUT/a2.json")
[ ${#A1} -eq 52 ] || fail "token is not 256 bits of base32"
"$FLEET" events --json >"$OUT/ev.json"
check "the log stores sha256(token), not the token" \
	"[.[] | select(.type==\"agent_registered\" and .payload.agent==\"a1\")][0].payload.token_sha256 == \"$(printf %s "$A1" | sha256sum | cut -d' ' -f1)\"" "$OUT/ev.json"
eq "the raw token appears nowhere in the database files" "$(cat "$D"/events.db* | grep -c -a "$A1" || true)" 0
expect 1 "$OUT/dup.json" "$FLEET" agent register a1 --json
ok "registering a1 again is refused: $(cat "$OUT/dup.json.err")"
expect 1 "$OUT/badtok.json" env FLEET_TOKEN=not-a-token "$FLEET" lease acquire --goal g --path rich/box.py --json
ok "an unknown token is refused"

step "3. grants, a conflict denial naming the holder, a non-holder release, a root glob, a hot file"
expect 0 "$OUT/l1.json" as "$A1" lease acquire --goal "Add table captions" --path rich/table.py --path tests/test_table.py \
	--check 'tests/test_table.py::test_caption=establish' --json
cat "$OUT/l1.json"
L1=$(jq -r .lease.id "$OUT/l1.json")
L1_EXP=$(jq -r .lease.expires_at "$OUT/l1.json")
check "a1 granted rich/table.py + tests/test_table.py with its declared check" \
	'.lease.agent=="a1" and .lease.paths==["rich/table.py","tests/test_table.py"] and .lease.checks[0].mode=="establish" and .lease.status=="active"' "$OUT/l1.json"
expect 0 "$OUT/l2.json" as "$A2" lease acquire --goal "Progress ETA column" --path rich/progress.py --json
L2=$(jq -r .lease.id "$OUT/l2.json")
check "a2 granted the disjoint rich/progress.py with a higher epoch" ".lease.epoch > $(jq .lease.epoch "$OUT/l1.json")" "$OUT/l2.json"
expect 2 "$OUT/deny.json" as "$A2" lease acquire --goal "Zebra rows" --path rich/table.py --json
cat "$OUT/deny.json"
check "a2 denied rich/table.py: holder a1, goal and expiry in the reply" \
	".denial.reason==\"conflict\" and .denial.blockers[0].agent==\"a1\" and .denial.blockers[0].goal==\"Add table captions\" and .denial.blockers[0].free_at==\"$L1_EXP\"" "$OUT/deny.json"
as "$A2" lease acquire --goal "Zebra rows" --path rich/table.py >"$OUT/deny.txt" || true
grep -q 'held by a1 in L1 for goal "Add table captions" until' "$OUT/deny.txt" || fail "human output lacks the holder"
ok "human output: $(sed -n 2p "$OUT/deny.txt" | cut -c1-100)"
expect 2 "$OUT/steal.json" as "$A2" lease release "$L1" --json
check "a2 cannot release a1's lease (not_holder)" '.denial.reason=="not_holder"' "$OUT/steal.json"
expect 2 "$OUT/steal2.json" as "$A2" lease extend "$L1" --path rich/box.py --json
check "a2 cannot extend a1's lease (not_holder)" '.denial.reason=="not_holder"' "$OUT/steal2.json"
"$FLEET" board --json >"$OUT/board.json"
check "L1 is still a1's and active" "[.leases[] | select(.id==\"$L1\" and .agent==\"a1\" and .status==\"active\")] | length == 1" "$OUT/board.json"
expect 2 "$OUT/root.json" as "$A2" lease acquire --goal "everything" --path '**/*.py' --json
check "root glob **/*.py refused" '.denial.reason=="root_glob_needs_human"' "$OUT/root.json"
expect 1 "$OUT/human.json" setsid -w env FLEET_TOKEN="$A2" "$FLEET" lease acquire --goal "everything" --path '**' --human-approved --json
ok "--human-approved with no terminal to confirm on is refused: $(cat "$OUT/human.json.err")"
expect 0 "$OUT/hot.json" as "$A2" lease acquire --goal "Text wrap fix" --path rich/text.py --path CHANGELOG.md --json
check "CHANGELOG.md dropped as a hot file, rich/text.py granted" '.lease.paths==["rich/text.py"] and .dropped==["CHANGELOG.md"]' "$OUT/hot.json"
expect 0 "$OUT/rel.json" as "$A2" lease release "$(jq -r .lease.id "$OUT/hot.json")" --json
check "a2 releases its own lease" '.lease.status=="released"' "$OUT/rel.json"

step "4. add/add: a1 declares new files rich/exp*.py; a2 asking for new file rich/export_html.py is denied"
expect 0 "$OUT/ext.json" as "$A1" lease extend "$L1" --new-path 'rich/exp*.py' --json
check "a1's lease extended with a new-file pattern and a new epoch" \
	".lease.new_paths==[\"rich/exp*.py\"] and .lease.epoch > $(jq .lease.epoch "$OUT/l2.json")" "$OUT/ext.json"
L1_EPOCH=$(jq .lease.epoch "$OUT/ext.json")
expect 2 "$OUT/addadd.json" as "$A2" lease acquire --goal "HTML export" --new-path rich/export_html.py --json
check "a2's new file rich/export_html.py collides with a1's rich/exp*.py" \
	".denial.reason==\"conflict\" and .denial.blockers[0].lease_id==\"$L1\"" "$OUT/addadd.json"

step "5. blocking acquire: a2 waits on rich/table.py, a1 releases, a2 is granted with a higher epoch"
T0=$(now_ms)
as "$A2" lease acquire --goal "Zebra rows" --path rich/table.py --wait 20s --json >"$OUT/wait.json" 2>"$OUT/wait.err" &
WPID=$!
BGPIDS+=("$WPID")
wait_for "a2 is recorded as waiting" 10 '.waiting == 1'
"$FLEET" board --json >"$OUT/board.json"
check "the board shows a2 waiting on a1" '.waits[0].agent=="a2" and .waits[0].blockers[0].agent=="a1"' "$OUT/board.json"
expect 0 "$OUT/rel1.json" as "$A1" lease release "$L1" --json
set +e
wait "$WPID"
WCODE=$?
set -e
eq "a2's blocking call exits 0" "$WCODE" 0
check "a2 granted rich/table.py with epoch > a1's ($L1_EPOCH)" ".lease.agent==\"a2\" and .lease.epoch > $L1_EPOCH" "$OUT/wait.json"
ok "a2 waited $(($(now_ms) - T0)) ms of its 20 s budget"
L5=$(jq -r .lease.id "$OUT/wait.json")

step "6. deadlock: a1 holds X and waits for Y; a2 holds Y and asks for X; the youngest holder is refused at once"
expect 0 "$OUT/x.json" as "$A1" lease acquire --goal "Console soft wrap" --path rich/console.py --json
LX=$(jq -r .lease.id "$OUT/x.json")
as "$A1" lease acquire --goal "Console soft wrap" --path rich/progress.py --wait 60s --json >"$OUT/dl1.json" 2>"$OUT/dl1.err" &
P1=$!
BGPIDS+=("$P1")
wait_for "a1 waits for rich/progress.py (held by a2)" 10 '.waiting == 1'
"$FLEET" board --json >"$OUT/board.json"
# Victim rule (review A5): the agent in the cycle holding the youngest lease.
VICTIM=$(jq -r '[.leases[] | select(.agent=="a1" or .agent=="a2")] | max_by(.epoch) | .agent' "$OUT/board.json")
ok "youngest holder in the cycle is $VICTIM (epochs: $(jq -c '[.leases[] | {(.agent): .epoch}]' "$OUT/board.json"))"
T0=$(now_ms)
as "$A2" lease acquire --goal "Progress ETA column" --path rich/console.py --wait 60s --json >"$OUT/dl2.json" 2>"$OUT/dl2.err" &
P2=$!
BGPIDS+=("$P2")
eq "the victim is a1 (its rich/console.py lease is youngest)" "$VICTIM" a1
set +e
wait "$P1"
C1=$?
set -e
DT=$(($(now_ms) - T0))
eq "a1's blocked call exits 2 (denied)" "$C1" 2
check "a1 refused with reason deadlock" '.denial.reason=="deadlock"' "$OUT/dl1.json"
[ "$DT" -lt 5000 ] || fail "deadlock was not detected immediately (${DT} ms)"
ok "a1 was refused ${DT} ms after a2 closed the cycle (its own wait budget was 60 s)"
"$FLEET" status --json >"$OUT/st.json"
check "a2 is still waiting; a1 is not" '.waiting == 1' "$OUT/st.json"
expect 0 "$OUT/relx.json" as "$A1" lease release "$LX" --json
ok "a1 releases rich/console.py, as the denial told it to"
set +e
wait "$P2"
C2=$?
set -e
eq "a2's call exits 0" "$C2" 0
check "a2 granted rich/console.py" '.lease.agent=="a2" and .lease.paths==["rich/console.py"]' "$OUT/dl2.json"

step "7. crash recovery: kill -9 the daemon, restart, the board is identical"
"$FLEET" board --json >"$OUT/before.json"
"$FLEET" status --json >"$OUT/st_before.json"
LAST=$(jq .last_event_id "$OUT/st_before.json")
EPOCH=$(jq .epoch "$OUT/st_before.json")
ok "before the crash: $(jq '.leases|length' "$OUT/before.json") live leases, last event $LAST, epoch $EPOCH"
kill -9 "$DPID"
wait "$DPID" 2>/dev/null || true
[ -S "$D/fleetd.sock" ] && ok "kill -9 left a stale socket behind"
start_daemon
"$FLEET" board --json >"$OUT/after.json"
"$FLEET" status --json >"$OUT/st_after.json"
eq "board after restart is byte-identical" "$(jq -S . "$OUT/after.json" | sha256sum)" "$(jq -S . "$OUT/before.json" | sha256sum)"
eq "only daemon_started was appended" "$(jq .last_event_id "$OUT/st_after.json")" "$((LAST + 1))"
eq "epoch survives the crash" "$(jq .epoch "$OUT/st_after.json")" "$EPOCH"
expect 0 "$OUT/post.json" as "$A1" lease acquire --goal "Style parse cache" --path rich/style.py --json
check "a new grant gets an epoch above every pre-crash epoch ($EPOCH)" ".lease.epoch > $EPOCH" "$OUT/post.json"
expect 2 "$OUT/post2.json" as "$A1" lease acquire --goal "Zebra rows" --path rich/table.py --json
check "pre-crash leases still enforce: rich/table.py is still a2's" ".denial.blockers[0].lease_id==\"$L5\"" "$OUT/post2.json"

step "8. expiry without waiting 30 minutes: restart with a 3 s TTL"
kill -TERM "$DPID"
set +e
wait "$DPID"
DCODE=$?
set -e
eq "SIGTERM: fleetd exits 0" "$DCODE" 0
grep -q "fleetd stopped cleanly" "$WORK/fleetd.log" || fail "no clean-shutdown log line"
start_daemon --lease-ttl 3s
eq "TTL is 3s" "$(status_field .lease_ttl)" 3s
# Freezing now belongs to the landing queue, so a real submit does it: a commit
# in a plain clone of trunk, prepared up front since the grant only lasts 3 s.
git clone -q "$D/trunk.git" "$WORK/ws"
echo "# out of the lease" >>"$WORK/ws/rich/box.py"
git -C "$WORK/ws" -c user.name=a2 -c user.email=a2@fleet.invalid commit -qam "box comment"
# fleetd now refuses this at submit, before a job exists. This step is about what a job does to a
# lease, so it blinds that early look (a .git that is a file) and lets the queue's own check decide.
mv "$WORK/ws/.git" "$WORK/ws-gitdir"
printf 'gitdir: %s\n' "$WORK/ws-gitdir" >"$WORK/ws/.git"
expect 0 "$OUT/m1.json" as "$A1" lease acquire --goal "Markdown tables" --path rich/markdown.py --json
LM=$(jq -r .lease.id "$OUT/m1.json")
EM=$(jq .lease.epoch "$OUT/m1.json")
expect 2 "$OUT/m2.json" as "$A2" lease acquire --goal "Markdown links" --path rich/markdown.py --json
check "a2 denied while a1's lease is live; free_at is a1's expiry" ".denial.blockers[0].free_at == $(jq .lease.expires_at "$OUT/m1.json")" "$OUT/m2.json"
T0=$(now_ms)
expect 0 "$OUT/m3.json" as "$A2" lease acquire --goal "Markdown links" --path rich/markdown.py --wait 15s --json
DT=$(($(now_ms) - T0))
check "a1 went silent; its lease lapsed and a2 was granted with a higher epoch" ".lease.agent==\"a2\" and .lease.epoch > $EM" "$OUT/m3.json"
[ "$DT" -lt 10000 ] || fail "re-grant took ${DT} ms"
ok "a2 got it ${DT} ms later, without anyone releasing it"
"$FLEET" events --json >"$OUT/ev.json"
check "the log records lease_expired for a1's $LM" "[.[] | select(.type==\"lease_expired\" and .payload.lease_id==\"$LM\")] | length == 1" "$OUT/ev.json"
LF=$(jq -r .lease.id "$OUT/m3.json")
expect 0 "$OUT/qp.json" "$FLEET" queue pause --json
check "the lane is paused, so the job will sit in submitted" '.paused==true' "$OUT/qp.json"
expect 0 "$OUT/fz.json" as "$A2" land submit --workspace "$WORK/ws" --lease "$LF" --json
check "submitting freezes a2's lease in the same batch" '.lease.status=="frozen" and .job.state=="submitted"' "$OUT/fz.json"
JOB=$(jq -r .job.id "$OUT/fz.json")
sleep 4
expect 2 "$OUT/fz2.json" as "$A1" lease acquire --goal "Markdown tables" --path rich/markdown.py --json
check "4 s later (past the TTL) the frozen lease still blocks, with no expiry" \
	'.denial.blockers[0].status=="frozen" and (.denial.blockers[0] | has("free_at") | not)' "$OUT/fz2.json"
expect 2 "$OUT/fz4.json" as "$A2" lease release "$LF" --json
check "a2 cannot release a lease its landing owns" '.denial.reason=="not_active"' "$OUT/fz4.json"
expect 0 "$OUT/qr.json" "$FLEET" queue resume --json
expect 2 "$OUT/uf.json" as "$A2" land wait "$JOB" --timeout 30s --json
check "the job is rejected: it edits rich/box.py outside the lease" \
	'.job.state=="rejected" and .job.rejection.reason=="out_of_lease" and .job.rejection.paths==["rich/box.py"]' "$OUT/uf.json"
"$FLEET" board --json >"$OUT/board.json"
check "rejection unfroze the lease with a fresh TTL" "[.leases[] | select(.id==\"$LF\" and .status==\"active\")] | length == 1" "$OUT/board.json"
expect 0 "$OUT/fz3.json" as "$A1" lease acquire --goal "Markdown tables" --path rich/markdown.py --wait 15s --json
check "unfrozen and silent, it lapses and a1 is granted" ".lease.agent==\"a1\" and .lease.epoch > $(jq .lease.epoch "$OUT/m3.json")" "$OUT/fz3.json"

step "9. idempotency over the wire: the same Idempotency-Key twice yields one event"
expect 0 "$OUT/a3.json" "$FLEET" agent register a3 --json
A3=$(jq -r .token "$OUT/a3.json")
BEFORE=$(status_field .last_event_id)
post() {
	curl -sS --unix-socket "$D/fleetd.sock" -H "Authorization: Bearer $A3" -H "Idempotency-Key: proof-m1-idem" \
		-H 'Content-Type: application/json' -d '{"goal":"Emoji aliases","paths":["rich/emoji.py"]}' http://fleetd/v1/leases
}
post >"$OUT/i1.json"
post >"$OUT/i2.json"
cat "$OUT/i1.json" "$OUT/i2.json"
eq "exactly one event appended for two identical requests" "$(status_field .last_event_id)" "$((BEFORE + 1))"
check "the retry is answered from the log" '.replayed == true' "$OUT/i2.json"
eq "both replies carry the same lease" "$(jq -c .lease "$OUT/i2.json")" "$(jq -c .lease "$OUT/i1.json")"
"$FLEET" events --json >"$OUT/ev.json"
check "one row carries the key" '[.[] | select(.idempotency_key | startswith("proof-m1-idem~"))] | length == 1' "$OUT/ev.json"

step "10. the event log"
"$FLEET" events
"$FLEET" events --json >"$OUT/ev.json"
check "event ids are 1..N with no gaps" '[.[].id] == [range(1; length + 1)]' "$OUT/ev.json"
check "every granted or extended lease has a strictly higher epoch" \
	'[.[] | select(.type=="lease_granted" or .type=="lease_extended") | .payload.lease.epoch] as $e | [range(1; $e|length) | $e[.] > $e[. - 1]] | all' "$OUT/ev.json"
printf '\n   %s\n' "$(jq -r 'group_by(.type) | map("\(.[0].type)=\(length)") | join("  ")' "$OUT/ev.json")"
printf '\nPROOF M1: PASS\n'
