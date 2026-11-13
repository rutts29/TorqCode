#!/usr/bin/env bash
# Proof: trunk's baseline is ready before the first change arrives (config warm_baseline, lander.warmLoop,
# verify.Runner.WarmBaseline). Real fleetd and fleet built from this tree, the real verifier container
# (image fleet-verifier:warm, built from this tree's verifier/), the Rich smoke trunk (bench/tasks, TRUNK_SHA)
# and one real task (print-empty-end: its solution and its hidden tests as the agent's own), test slot set.
#
# Parts, each with its transcript under docs/proof/warm-baseline/:
#   on-after, off-after     the first submission arrives after the background baseline finished (same delay off)
#   on-during, off-during   it arrives while the background baseline's container runs (same delay off)
#   on-before, off-before   an agent's full-suite run holds the test slot at fleetd's start (8 s, flock as
#                           bench_slot.py takes it), so neither the baseline nor the check has started when the
#                           submission arrives
#   agent                   an agent wants the slot while the background baseline holds it: how long it waits
#   reload                  fleetd starts with warm_baseline false: no background run; `fleet reload` with it true
#                           reports the change and starts one at once; the first check then finds it stored
#   kill                    kill -9 fleetd while the background baseline runs: the restart removes the orphan
#                           container and computes it again, once, to the end
#   reps FIRST LAST         the six cases again, alternating on and off, as repetitions FIRST..LAST (rows *-rN)
#   reset                   empty results.tsv, delays.tsv, agent.tsv and runs/ before a full set
#   summary                 every row of results.tsv, then per case the median and range over its runs
#   all                     reset, every part above but reps, summary
# Per part it asserts: the job lands; trunk's suite ran exactly once for the init commit (Docker's own event log
# of this fleet's containers, beside fleetd's slots.jsonl) and never for the landed commit (its baseline is the
# landing's own result); on: when the lane had time (after, during), the first check ran one container and no
# baseline; off: today's lane (the first check ran the baseline in its own container, no background run).
# Every step asserts on real output; any mismatch exits non-zero.
set -euo pipefail
echo 500 > /proc/self/oom_score_adj 2>/dev/null || true  # under memory pressure the kernel kills this proof, not a session
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
OUT=$ROOT/docs/proof/warm-baseline
PART=${1:-all}
if [ -z "${FLEET_PROOF_INNER:-}" ] && [ "$PART" != all ]; then
	mkdir -p "$OUT"
	FLEET_PROOF_INNER=1 "$0" "$@" 2>&1 | tee "$OUT/$PART${2:+-$2}${3:+-$3}.txt"
	exit "${PIPESTATUS[0]}"
fi
cd "$ROOT"
export DOCKER_CONTEXT=rootless GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
TAG=warm
TASK=print-empty-end
TASKS=$ROOT/bench/tasks
MAIN_CHECKOUT=/home/dev/fleet
TRUNK_SRC=${TRUNK_SRC:-$MAIN_CHECKOUT/.work/bench/cache/trunk}
DEPS_SRC=${DEPS_SRC:-$MAIN_CHECKOUT/.work/bench/cache/verifier-deps}
WORKROOT=$ROOT/.work/proof-warm
FLEET=$ROOT/bin/fleet
FLEETD=$ROOT/bin/fleetd
DPID=""
HOLDER=""

step() { printf '\n== %s\n' "$*"; }
ok() { printf '   ok: %s\n' "$*"; }
fail() {
	printf '\n   FAIL: %s\n' "$*" >&2
	[ -n "${RUN:-}" ] && [ -f "$RUN/fleetd.log" ] && { echo "--- fleetd.log (tail)" >&2; tail -20 "$RUN/fleetd.log" >&2; }
	exit 1
}
eq() { [ "$2" = "$3" ] || fail "$1: got '$2', want '$3'"; ok "$1 ($2)"; }
cleanup() {
	for p in $HOLDER $DPID; do kill "$p" 2>/dev/null || true; done
	if [ -n "${LABEL:-}" ]; then
		local left
		left=$(docker ps -aq --filter "label=fleet.dir=$LABEL" 2>/dev/null || true)
		[ -z "$left" ] || docker rm -f $left >/dev/null 2>&1 || true
	fi
}
trap cleanup EXIT
now() { date +%s.%N; }
since() { python3 -c "import sys; print(f'{float(sys.argv[2]) - float(sys.argv[1]):.1f}')" "$1" "${2:-$(now)}"; }

machine() {
	step "machine"
	date -u +%FT%TZ
	echo "commit $(git rev-parse --short HEAD) + uncommitted warm-baseline change; $(nproc) cores"
	free -m | head -2
	cat /proc/loadavg
	df -h "$ROOT" | tail -1
}

build() {
	step "build fleetd, fleet and the checker image fleet-verifier:$TAG from this tree"
	make -C "$ROOT" --no-print-directory build >/dev/null
	docker build -q -t "fleet-verifier:$TAG" "$ROOT/verifier" >/dev/null
	docker build -q --target deps -t "fleet-verifier-deps:$TAG" "$ROOT/verifier" >/dev/null
	[ -d "$TRUNK_SRC/.git" ] || fail "no smoke trunk at $TRUNK_SRC"
	[ "$(git -C "$TRUNK_SRC" rev-parse HEAD)" = "$(cat "$TASKS/TRUNK_SHA")" ] || fail "$TRUNK_SRC is not TRUNK_SHA"
	[ -d "$DEPS_SRC" ] || fail "no verifier deps at $DEPS_SRC"
	ok "fleetd $(sha256sum "$FLEETD" | cut -c1-12), image $(docker image inspect "fleet-verifier:$TAG" --format '{{.Id}}' | cut -c8-19)"
}

# new_fleet NAME WARM: a fresh Rich trunk and fleet init, timed from the init; fleetd is not started yet.
new_fleet() {
	RUN=$WORKROOT/$1
	rm -rf "$RUN"
	mkdir -p "$RUN/out"
	git clone -q "$TRUNK_SRC" "$RUN/rich"
	T_INIT=$(now)
	"$FLEET" init --repo "$RUN/rich" --json >"$RUN/out/init.json"
	D=$RUN/rich/.fleet
	TRUNK=$D/trunk.git
	export FLEET_DIR=$D
	LABEL=$(printf %s "$D" | sha256sum | cut -c1-12)
	LOCK=$RUN/slot.lock
	: >"$LOCK"
	local sock=${XDG_RUNTIME_DIR:-/tmp}/fleet-warm-$1.sock
	jq --arg tag "$TAG" --arg vd "$ROOT/verifier" --arg lock "$LOCK" --arg sock "$sock" --argjson warm "$2" \
		'.allow_path_landing=true | .verifier_tag=$tag | .verifier_dir=$vd | .test_slot_lock=$lock | .socket_path=$sock | .warm_baseline=$warm' \
		"$D/config.json" >"$RUN/out/cfg.json"
	cp "$RUN/out/cfg.json" "$D/config.json"
	mkdir -p "$D/cache"
	cp -a "$DEPS_SRC" "$D/cache/deps" # the dependency build is not what is measured: both arms start with it built
	T0=$(git --git-dir "$TRUNK" rev-parse main)
	echo "   fleet $1: warm_baseline $2, trunk $T0"
}
start_daemon() {
	"$FLEETD" --dir "$D" 2>>"$RUN/fleetd.log" &
	DPID=$!
	for _ in $(seq 150); do
		"$FLEET" status --json 2>/dev/null | jq -e '.last_event_id > 0' >/dev/null && { T_UP=$(now); return 0; }
		sleep 0.2
	done
	fail "fleetd did not come up"
}
stop_daemon() { kill -TERM "$DPID"; wait "$DPID" 2>/dev/null || true; DPID=""; }
as() { local tok=$1; shift; env FLEET_TOKEN="$tok" "$FLEET" "$@"; }

# prepare: an agent with the task solved in its own clone, its lease held; nothing submitted yet.
prepare() {
	TOK=$("$FLEET" agent register a1 --json | jq -r .token)
	WS=$RUN/ws
	git clone -q "$TRUNK" "$WS"
	git -C "$WS" config user.name a1
	git -C "$WS" config user.email a1@fleet.invalid
	local args
	mapfile -t args < <(jq -r '(.solution_files[] | "--path\n\(.)"), "--new-path\n\(.hidden_tests.file)", (.hidden_tests.fail_to_pass[] | "--check\n\(.node)=establish")' "$TASKS/$TASK/task.json")
	as "$TOK" lease acquire --goal "$(jq -r .title "$TASKS/$TASK/task.json")" "${args[@]}" --json >"$RUN/out/lease.json"
	LEASE=$(jq -r .lease.id "$RUN/out/lease.json")
	[ "$LEASE" != null ] || fail "no lease: $(cat "$RUN/out/lease.json")"
	git -C "$WS" apply --whitespace=nowarn "$TASKS/$TASK/solution.patch"
	git -C "$WS" apply --whitespace=nowarn "$TASKS/$TASK/hidden_tests.patch"
	git -C "$WS" add -A
	git -C "$WS" commit -qm "$TASK"
}
submit_and_land() {
	T_SUBMIT=$(now)
	as "$TOK" land submit --workspace "$WS" --lease "$LEASE" --json >"$RUN/out/submit.json"
	JOB=$(jq -r .job.id "$RUN/out/submit.json")
	as "$TOK" land wait "$JOB" --timeout 5m --json >"$RUN/out/wait.json" || fail "land wait: $(cat "$RUN/out/wait.json")"
	T_LANDED=$(now)
	jq -e '.job.state=="landed"' "$RUN/out/wait.json" >/dev/null || fail "$JOB did not land: $(jq -c .job "$RUN/out/wait.json")"
	T1=$(jq -r .job.new "$RUN/out/wait.json")
	eq "$JOB landed on the init commit, verified with a pass" "$(jq -r '"\(.job.old) \(.job.verdict.verdict)"' "$RUN/out/wait.json")" "$T0 pass"
}
warm_container() { docker ps --filter "label=fleet.dir=$LABEL" --filter "name=fleet-baseline-" --format '{{.Names}}' | grep -c -- "-warm-" || true; }
wait_warm_container() {
	for _ in $(seq 300); do [ "$(warm_container)" -ge 1 ] && return 0; sleep 0.1; done
	fail "no background baseline container started"
}
wait_log() { # wait_log PATTERN SECONDS
	for _ in $(seq $(($2 * 10))); do grep -q "$1" "$RUN/fleetd.log" && return 0; sleep 0.1; done
	fail "fleetd never logged: $1"
}
# hold_slot SECONDS: an agent's full-suite run, as bench_slot.py takes the one slot (blocking flock); prints
# how long it waited for the slot to $RUN/out/agent-wait.txt when it gets it.
hold_slot() {
	python3 - "$LOCK" "$1" "$RUN/out/agent-wait.txt" <<'PY' &
import fcntl, os, sys, time
lock, hold, out = sys.argv[1], float(sys.argv[2]), sys.argv[3]
fd = os.open(lock, os.O_RDONLY)
t = time.monotonic()
fcntl.flock(fd, fcntl.LOCK_EX)
open(out, "w").write(f"{time.monotonic() - t:.2f}\n")
time.sleep(hold)
PY
	HOLDER=$!
}

# audit NAME WARM: after the landing. Counts every baseline container of this fleet from Docker's event log,
# checks fleetd's slot records against it, and appends one row to results.tsv.
audit() {
	local name=$1 warm=$2 t_end
	sleep 4 # the lane is idle again: a background baseline of the landed commit would have started by now
	t_end=$(now)
	stop_daemon
	docker events --since "${T_INIT%.*}" --until "$(date +%s)" --filter "label=fleet.dir=$LABEL" --filter event=start \
		--format '{{.Actor.Attributes.name}}' >"$RUN/out/containers.txt"
	cp "$D/verify/slots.jsonl" "$RUN/out/slots.jsonl"
	cp "$D/verify/$JOB-1.json" "$RUN/out/result.json"
	grep -E 'computing trunk|baseline is ready|background baseline|baseline is being computed|baseline needs no' "$RUN/fleetd.log" | sed 's/^time=[^ ]* //' || true
	echo "   containers started (docker events): $(tr '\n' ' ' <"$RUN/out/containers.txt")"
	python3 - "$RUN/out" "$name" "$warm" "$T0" "$T1" "$JOB" <<'PY' || fail "suite counts"
import json, sys
from pathlib import Path
out, name, warm, t0, t1, job = Path(sys.argv[1]), sys.argv[2], sys.argv[3] == "true", *sys.argv[4:]
started = out.joinpath("containers.txt").read_text().split()
baselines = [c for c in started if c.startswith("fleet-baseline-")]
checks = [c for c in started if c.startswith("fleet-verify-")]
slots = [json.loads(l) for l in out.joinpath("slots.jsonl").read_text().splitlines()]
warm_rows = [s for s in slots if s["job"].startswith("warm-")]
first = next(s for s in slots if s["job"] == job and s["attempt"] == 1)
res = json.loads(out.joinpath("result.json").read_text())
assert len(checks) == 1, f"check containers: {checks}"
assert len(baselines) == 1, f"trunk's suite ran {len(baselines)} times for the init commit: {baselines}"
assert all(s.get("trunk") == t0 for s in slots), f"a run on another commit (the landed {t1}?): {slots}"
counted = sum(s["containers"] for s in slots)
assert counted == len(started), f"slots.jsonl counts {counted} containers, docker started {len(started)}"
if warm:
    assert len(warm_rows) <= 1 and all(w["verdict"] == "pass" and w["baseline"] == "computed: warm" for w in warm_rows), warm_rows
    if warm_rows:  # the background run computed it: the first check ran one container and no baseline
        assert "-warm-" in baselines[0], baselines
        assert first["baseline"] == "cached" and first["containers"] == 1, first
        assert "baseline_seconds" not in res["timings"], res["timings"]
    else:          # the check got the slot first and computed it; the background run found it stored
        assert first["baseline"] == "computed" and first["containers"] == 2, first
else:
    assert not warm_rows and "-warm-" not in baselines[0], (warm_rows, baselines)
    assert first["baseline"] == "computed" and first["containers"] == 2, first
print(f"   ok: trunk's suite ran once for the init commit ({baselines[0].split('-')[3] if '-warm-' in baselines[0] else 'in the first check'}), "
      f"never for the landed commit; first check: {first['containers']} container(s), baseline {first['baseline']}, "
      f"slot held {first['ended_at'] - first['started_at']:.1f} s after waiting {first['started_at'] - first['requested_at']:.1f} s")
w = warm_rows[0] if warm_rows else None
open(out / "row.txt", "w").write("\t".join([name, "on" if warm else "off",
    f"{w['ended_at'] - w['started_at']:.1f}" if w else "-", first["baseline"], str(first["containers"]),
    f"{first['ended_at'] - first['started_at']:.1f}", f"{first['started_at'] - first['requested_at']:.1f}", str(len(baselines))]) + "\n")
PY
	[ -f "$D/cache/baseline/$T1.json" ] || fail "the landed commit has no baseline"
	ok "the landed commit's baseline is the landing's own result (stored, no run): $(ls "$D/cache/baseline" | cut -c1-12 | tr '\n' ' ')"
	local row
	row=$(cat "$RUN/out/row.txt")
	printf '%s\t%s\t%s\t%s\n' "${row}" "$(since "$T_INIT" "$T_SUBMIT")" "$(since "$T_SUBMIT" "$T_LANDED")" "$(since "$T_INIT" "$T_LANDED")" >>"$OUT/results.tsv"
	echo "   init -> submit $(since "$T_INIT" "$T_SUBMIT") s, submit -> landed $(since "$T_SUBMIT" "$T_LANDED") s, init -> first landing $(since "$T_INIT" "$T_LANDED") s"
	[ -z "$(docker ps -aq --filter "label=fleet.dir=$LABEL")" ] || fail "containers of this fleet remain"
	mkdir -p "$OUT/runs/$name"
	cp "$RUN/out/slots.jsonl" "$RUN/out/containers.txt" "$OUT/runs/$name/"
	jq '{verdict, timings}' "$RUN/out/result.json" >"$OUT/runs/$name/result-timings.json"
	rm -rf "$RUN" # the disk is shared and nearly full: keep only what is copied above
}

# arrival delays, measured in the on parts and reused by the off parts so both see the same arrival time
delay_get() { awk -v k="$1" '$1 == k {print $2}' "$OUT/delays.tsv" 2>/dev/null | tail -1; }
delay_set() { printf '%s\t%s\n' "$1" "$2" >>"$OUT/delays.tsv"; }

part_after() { # on: submit once the background baseline is stored; off: after the same delay from fleetd's start
	local warm=$1 name=$2 d
	step "$name: the first submission arrives after the background baseline finished"
	new_fleet "$name" "$warm"
	start_daemon
	prepare
	if [ "$warm" = true ]; then
		wait_log "trunk's baseline is ready" 120
		d=$(since "$T_UP")
		delay_set after "$d"
	else
		d=$(delay_get after)
		[ -n "$d" ] || fail "run on-after first: it sets the arrival delay"
		sleep "$(python3 -c "import sys; print(max(0.0, float(sys.argv[1]) - float(sys.argv[2])))" "$d" "$(since "$T_UP")")"
	fi
	echo "   submitting $(since "$T_UP") s after fleetd answered"
	submit_and_land
	audit "$name" "$warm"
}

part_during() { # on: submit while the background baseline's container runs
	local warm=$1 name=$2 d
	step "$name: the first submission arrives while the background baseline runs"
	new_fleet "$name" "$warm"
	start_daemon
	prepare
	if [ "$warm" = true ]; then
		wait_warm_container
		sleep 2
		[ "$(warm_container)" = 1 ] || fail "the background baseline ended before the submission: not the during case"
		d=$(since "$T_UP")
		delay_set during "$d"
	else
		d=$(delay_get during)
		[ -n "$d" ] || fail "run on-during first: it sets the arrival delay"
		sleep "$(python3 -c "import sys; print(max(0.0, float(sys.argv[1]) - float(sys.argv[2])))" "$d" "$(since "$T_UP")")"
	fi
	echo "   submitting $(since "$T_UP") s after fleetd answered, background baseline running: $(warm_container)"
	submit_and_land
	if [ "$warm" = true ]; then
		python3 - "$D/verify/slots.jsonl" "$JOB" <<'PY' || fail "the check did not join the background run"
import json, sys
rows = [json.loads(l) for l in open(sys.argv[1])]
w = next(r for r in rows if r["job"].startswith("warm-"))
j = next(r for r in rows if r["job"] == sys.argv[2])
assert j["requested_at"] < w["ended_at"] <= j["started_at"], (w, j)
print(f"   ok: the check asked for the slot {w['ended_at'] - j['requested_at']:.1f} s before the background baseline ended, waited for it and found it stored")
PY
	fi
	audit "$name" "$warm"
}

part_before() { # an agent's full-suite run holds the slot at fleetd's start: nothing has started when the job arrives
	local warm=$1 name=$2
	step "$name: an agent's suite holds the test slot at start; the first submission arrives before any baseline started"
	new_fleet "$name" "$warm"
	hold_slot 8
	sleep 0.5
	start_daemon
	prepare
	echo "   submitting $(since "$T_UP") s after fleetd answered, slot held by the agent, background baseline running: $(warm_container)"
	[ "$(warm_container)" = 0 ] || fail "a background baseline is running: not the before case"
	submit_and_land
	wait "$HOLDER" || true
	HOLDER=""
	if [ "$warm" = true ]; then
		python3 - "$D/verify/slots.jsonl" <<'PY' || fail "the background run took the slot from the agent"
import json, sys
rows = [json.loads(l) for l in open(sys.argv[1])]
w = [r for r in rows if r["job"].startswith("warm-")]
print(f"   ok: the background baseline {'waited ' + format(w[0]['started_at'] - w[0]['requested_at'], '.1f') + ' s for the agent' if w else 'lost the slot race to the check and ran nothing'}; slot rows {[(r['job'], r['baseline']) for r in rows]}")
PY
	fi
	audit "$name" "$warm"
}

part_agent() { # how long an agent's own full-suite run waits when it wants the slot during the background baseline
	local name=agent
	step "agent: an agent's full-suite run wants the slot while the background baseline holds it"
	new_fleet "$name" true
	start_daemon
	wait_warm_container
	local t_ask
	t_ask=$(now)
	hold_slot 1
	wait_log "trunk's baseline is ready" 120
	wait "$HOLDER"
	HOLDER=""
	local waited
	waited=$(cat "$RUN/out/agent-wait.txt")
	python3 - "$D/verify/slots.jsonl" "$t_ask" "$waited" <<'PY' | tee -a "$OUT/agent.tsv" || fail "agent wait"
import json, sys
w = next(json.loads(l) for l in open(sys.argv[1]) if json.loads(l)["job"].startswith("warm-"))
asked, waited = float(sys.argv[2]), float(sys.argv[3])
held = w["ended_at"] - w["started_at"]
left = w["ended_at"] - asked
assert abs(waited - left) < 1.5, f"the agent waited {waited:.1f} s, the background run had {left:.1f} s left"
print(f"agent asked {asked - w['started_at']:.1f} s into a {held:.1f} s background baseline and waited {waited:.1f} s (what was left of it)")
PY
	stop_daemon
	rm -rf "$RUN"
}

part_reload() { # off at start, on by a live reload
	local name=reload out
	step "reload: warm_baseline false at start, then true by fleet reload"
	new_fleet "$name" false
	start_daemon
	sleep 3
	eq "warm_baseline false: no background baseline after 3 s" "$(warm_container)$(grep -c "computing trunk's baseline" "$RUN/fleetd.log" || true)" 00
	jq '.warm_baseline=true' "$D/config.json" >"$RUN/out/cfg-on.json"
	cp "$RUN/out/cfg-on.json" "$D/config.json"
	out=$("$FLEET" reload)
	echo "   fleet reload: $(tr '\n' ' ' <<<"$out")"
	grep -q "warm_baseline: false -> true" <<<"$out" || fail "the reload did not report warm_baseline"
	wait_log "trunk's baseline is ready" 120
	ok "the reload started the background baseline at once"
	prepare
	submit_and_land
	audit "$name" true
}

part_kill() { # kill -9 mid-run: the next start removes the orphan and computes the baseline again, once, to the end
	local name=kill
	step "kill: kill -9 fleetd while the background baseline runs"
	new_fleet "$name" true
	start_daemon
	wait_warm_container
	kill -9 "$DPID"
	wait "$DPID" 2>/dev/null || true
	DPID=""
	eq "the orphan container outlives fleetd" "$(warm_container)" 1
	[ ! -f "$D/cache/baseline/$T0.json" ] || fail "a baseline was stored before the kill"
	start_daemon
	wait_log "trunk's baseline is ready" 120
	[ -f "$D/cache/baseline/$T0.json" ] || fail "no baseline after the restart"
	prepare
	submit_and_land
	python3 - "$D/verify/slots.jsonl" "$JOB" <<'PY' || fail "after the restart"
import json, sys
rows = [json.loads(l) for l in open(sys.argv[1])]
w = [r for r in rows if r["job"].startswith("warm-")]
assert len(w) == 1 and w[0]["verdict"] == "pass" and w[0]["attempt"] == 1, w  # the killed run left no record; the restart's is a first attempt
j = next(r for r in rows if r["job"] == sys.argv[2])
assert j["baseline"] == "cached" and j["containers"] == 1, j
print(f"   ok: one completed background baseline after the restart ({w[0]['ended_at'] - w[0]['started_at']:.1f} s); the first check ran one container")
PY
	grep -q "removing orphan verifier containers" "$RUN/fleetd.log" || fail "the restart did not remove the orphan"
	ok "the restart removed the orphan container (fleetd.log: removing orphan verifier containers)"
	stop_daemon
	docker events --since "${T_INIT%.*}" --until "$(date +%s)" --filter "label=fleet.dir=$LABEL" --filter event=start \
		--format '{{.Actor.Attributes.name}}' >"$RUN/out/containers.txt"
	n=$(grep -c -- "-warm-" "$RUN/out/containers.txt" || true)
	eq "background baseline containers started: the killed one and the restart's" "$n" 2
	eq "baseline containers in all" "$(grep -c '^fleet-baseline-' "$RUN/out/containers.txt")" 2
	[ -z "$(docker ps -aq --filter "label=fleet.dir=$LABEL")" ] || fail "containers of this fleet remain"
	rm -rf "$RUN"
}

summary() {
	step "summary (seconds; the slot column is the first check's hold of the test slot, wait its wait for it)"
	printf 'case\twarm\tbg_baseline_s\tfirst_check_baseline\tcontainers\tslot_s\tslot_wait_s\tbaseline_runs\tinit_to_submit_s\tsubmit_to_landed_s\tinit_to_first_landing_s\n'
	cat "$OUT/results.tsv"
	[ ! -f "$OUT/agent.tsv" ] || { echo; cat "$OUT/agent.tsv"; }
	echo
	python3 - "$OUT/results.tsv" <<'PY'
import re, statistics, sys
rows = [l.rstrip("\n").split("\t") for l in open(sys.argv[1]) if l.strip()]
by = {}
for r in rows:
    by.setdefault(re.sub(r"-r\d+$", "", r[0]), []).append(r)
def stat(xs):
    xs = [float(x) for x in xs]
    return f"{statistics.median(xs):5.1f} [{min(xs):5.1f}-{max(xs):5.1f}]"
print("case        runs  first-check baseline     first check slot_s     submit->landed s       init->first landing s")
for case in ["on-after", "off-after", "on-during", "off-during", "on-before", "off-before"]:
    rs = by.get(case, [])
    if rs:
        kinds = ",".join(sorted({f"{r[3]}x{sum(1 for q in rs if q[3] == r[3])}" for r in rs}))
        print(f"{case:11} {len(rs):4}  {kinds:24} {stat([r[5] for r in rs])}   {stat([r[9] for r in rs])}   {stat([r[10] for r in rs])}")
for case in ["after", "during", "before"]:
    on, off = by.get("on-" + case, []), by.get("off-" + case, [])
    if on and off:
        d = statistics.median(float(r[10]) for r in off) - statistics.median(float(r[10]) for r in on)
        print(f"{case}: init -> first landing, median off - median on = {d:+.1f} s ({len(on)} on, {len(off)} off, alternating)")
PY
}

case "$PART" in
all)
	"$0" reset
	for p in on-after off-after on-during off-during on-before off-before agent reload kill summary; do
		"$0" "$p"
	done
	;;
reset)
	rm -f "$OUT/results.tsv" "$OUT/delays.tsv" "$OUT/agent.tsv"
	rm -rf "$OUT/runs"
	ok "results emptied"
	;;
reps)
	machine
	build
	for ((i = ${2:?first rep}; i <= ${3:?last rep}; i++)); do
		for p in on-after off-after on-during off-during on-before off-before; do
			w=false
			[ "${p%%-*}" = on ] && w=true
			"part_${p#*-}" "$w" "$p-r$i"
		done
	done
	;;
on-after | off-after | on-during | off-during | on-before | off-before)
	machine
	build
	w=false
	[ "${PART%%-*}" = on ] && w=true
	"part_${PART#*-}" "$w" "$PART"
	;;
agent | reload | kill)
	machine
	build
	"part_$PART"
	;;
summary) summary ;;
*) fail "unknown part $PART" ;;
esac
echo
echo "PART $PART PASSED"
