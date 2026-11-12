#!/usr/bin/env bash
# Proof of batched (speculative) verification, docs/design/0.1.0-batched-verification.md, on the real fleetd,
# the real verifier container (image fleet-verifier:batched, built from this tree's verifier/), and the Rich smoke
# trunk (bench/tasks, TRUNK_SHA). Parts, each with its own transcript under docs/proof/batched-lane/:
#
#   throughput W REP   four fake agents, eight disjoint tasks (six Rich tasks + two probes), verify_width W: every
#                      job lands, the landed chain is trunk's, the baseline each landing was verified against has
#                      the pass-to-pass count of the trunk it landed on; W=2 overlaps verifications and hands the
#                      baseline off; wall, landings per hour and the box's load are recorded in throughput.tsv
#   red                W=2: a red head (a vacuous test: a static fail) with a dependant verifying behind it: the
#                      dependant gets job_verify_invalidated, is verified again on trunk and lands on trunk's baseline
#   kill               W=2: kill -9 fleetd while the head and the job behind it both verify: on restart each lands
#                      exactly once, in order, on a new attempt; the orphan containers are gone
#   scale              the LLM-free scale driver (bench/scale) at N=100, 600 s, kill -9 half way, verify_width 2,
#                      against docs/proof/scale-fixes/run-n100. bench/scale/check.py assumes a serial lane: its
#                      lane_serial and landing_chain_cas (which reads job_landing, now also written behind the head)
#                      fail by design; this script checks the batched lane's own chain, order and in-flight bound
#   summary            the W=1 against W=2 table from throughput.tsv
#   all                throughput 1/2 alternating x REPS (default 5), red, kill, scale, summary
#
# Every part asserts on real output and exits non-zero on any mismatch.
# Env: TRUNK_SRC (a clone of the built smoke trunk), DEPS_SRC (a built /deps for it), REPS.
set -euo pipefail
echo 500 > /proc/self/oom_score_adj 2>/dev/null || true  # under memory pressure the kernel kills this proof, not a session
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
OUT=$ROOT/docs/proof/batched-lane
PART=${1:-all}
if [ -z "${FLEET_PROOF_INNER:-}" ] && [ "$PART" != all ]; then
	mkdir -p "$OUT"
	name=$PART${2:+-w$2}${3:+-r$3}
	FLEET_PROOF_INNER=1 "$0" "$@" 2>&1 | tee "$OUT/$name.txt"
	exit "${PIPESTATUS[0]}"
fi
cd "$ROOT"
export DOCKER_CONTEXT=rootless GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
TAG=batched
TASKS=$ROOT/bench/tasks
MAIN_CHECKOUT=/home/dev/fleet
TRUNK_SRC=${TRUNK_SRC:-$MAIN_CHECKOUT/.work/bench/cache/trunk}
DEPS_SRC=${DEPS_SRC:-$MAIN_CHECKOUT/.work/bench/cache/verifier-deps}
WORKROOT=$ROOT/.work/proof-batched
FLEET=$ROOT/bin/fleet
FLEETD=$ROOT/bin/fleetd
DPID=""
BG=()

step() { printf '\n== %s\n' "$*"; }
ok() { printf '   ok: %s\n' "$*"; }
fail() {
	printf '\n   FAIL: %s\n' "$*" >&2
	[ -n "${RUN:-}" ] && [ -f "$RUN/fleetd.log" ] && { echo "--- fleetd.log (tail)" >&2; tail -20 "$RUN/fleetd.log" >&2; }
	exit 1
}
cleanup() {
	for p in "${BG[@]}" $DPID; do kill "$p" 2>/dev/null || true; done
	if [ -n "${LABEL:-}" ]; then
		local left
		left=$(docker ps -aq --filter "label=fleet.dir=$LABEL" 2>/dev/null || true)
		[ -z "$left" ] || docker rm -f $left >/dev/null 2>&1 || true
	fi
}
trap cleanup EXIT

machine() {
	step "machine"
	date -u +%FT%TZ
	echo "commit $(git rev-parse --short HEAD) + uncommitted batched-lane change; $(nproc) cores"
	free -m | head -2
	cat /proc/loadavg
	df -h / | tail -1
	if pgrep -f "^uv run bench/harness/run.py" >/dev/null; then fail "a harness run is active; this proof would disturb it"; fi
}

build() {
	step "build fleetd, fleet and the checker image fleet-verifier:$TAG from this tree"
	make -C "$ROOT" --no-print-directory build >/dev/null
	docker build -q -t "fleet-verifier:$TAG" "$ROOT/verifier" >/dev/null
	docker run --rm --entrypoint python "fleet-verifier:$TAG" -c \
		'import fleet_verifier.__main__ as m; assert hasattr(m, "await_handoff"); print("image has the deferred hand-off")'
	[ -d "$TRUNK_SRC/.git" ] || fail "no smoke trunk at $TRUNK_SRC"
	[ "$(git -C "$TRUNK_SRC" rev-parse HEAD)" = "$(cat "$TASKS/TRUNK_SHA")" ] || fail "$TRUNK_SRC is not TRUNK_SHA"
	[ -d "$DEPS_SRC" ] || fail "no verifier deps at $DEPS_SRC"
}

# new_fleet NAME W: a fresh Rich trunk, fleet init, verify_width W, fleetd up. Sets RUN, D, TRUNK, LABEL.
new_fleet() {
	RUN=$WORKROOT/$1
	rm -rf "$RUN"
	mkdir -p "$RUN/ws" "$RUN/out"
	git clone -q "$TRUNK_SRC" "$RUN/rich"
	"$FLEET" init --repo "$RUN/rich" --json >"$RUN/out/init.json"
	D=$RUN/rich/.fleet
	TRUNK=$D/trunk.git
	export FLEET_DIR=$D
	LABEL=$(printf %s "$D" | sha256sum | cut -c1-12)
	local sock=${XDG_RUNTIME_DIR:-/tmp}/fleet-batched-$1.sock # a unix socket path has 108 bytes; the worktree path is long
	# Exclusive leases: its agents apply Rich solutions on fresh clones and wait (--wait 5m) for a held file rather
	# than resolve a conflict (fleet init writes lease_mode shared since 0.1.0).
	jq --arg tag "$TAG" --arg vd "$ROOT/verifier" --arg lock "$RUN/slot.lock" --argjson w "$2" --arg sock "$sock" \
		'.allow_path_landing=true | .verifier_tag=$tag | .verifier_dir=$vd | .test_slot_lock=$lock | .verify_width=$w | .socket_path=$sock | .lease_mode="exclusive"' \
		"$D/config.json" >"$RUN/out/cfg.json"
	cp "$RUN/out/cfg.json" "$D/config.json"
	mkdir -p "$D/cache"
	cp -a "$DEPS_SRC" "$D/cache/deps"
	T0=$(git --git-dir "$TRUNK" rev-parse main)
	start_daemon
	echo "   fleet $1: verify_width $2, trunk $T0, deps $(ls "$D/cache/deps")"
}
start_daemon() {
	"$FLEETD" --dir "$D" 2>>"$RUN/fleetd.log" &
	DPID=$!
	for _ in $(seq 150); do
		"$FLEET" status --json 2>/dev/null | jq -e '.last_event_id > 0' >/dev/null && return 0
		sleep 0.2
	done
	fail "fleetd did not come up"
}
stop_daemon() { kill -TERM "$DPID"; wait "$DPID" 2>/dev/null || true; DPID=""; }
register() { "$FLEET" agent register "$1" --json | jq -r .token; }
as() { local tok=$1; shift; env FLEET_TOKEN="$tok" "$FLEET" "$@"; }

changelog_line() {
	python3 - "$1/CHANGELOG.md" "$2" <<'PY'
import sys
path, line = sys.argv[1:]
text = open(path).read()
head = "### Fixed\n\n"
assert head in text, "no ### Fixed section"
open(path, "w").write(text.replace(head, head + line + "\n", 1))
PY
}
# A probe task: a new function in rich/<module>.py and a new test of it. red=1 makes the test assert nothing.
probe_files() { # probe_files WS MODULE RED
	printf '\n\ndef fleet_probe_%s():\n    return 7\n' "$2" >>"$1/rich/$2.py"
	if [ "$3" = 1 ]; then
		printf 'from rich.%s import fleet_probe_%s\n\n\ndef test_probe():\n    fleet_probe_%s()\n' "$2" "$2" "$2" >"$1/tests/test_fleet_probe_$2.py"
	else
		printf 'from rich.%s import fleet_probe_%s\n\n\ndef test_probe():\n    assert fleet_probe_%s() == 7\n' "$2" "$2" "$2" >"$1/tests/test_fleet_probe_$2.py"
	fi
}
lease_args() { # lease_args TASK: one argument per line
	case $1 in
	probe-* | red-*)
		local m=${1#*-}
		printf -- '--path\nrich/%s.py\n--new-path\ntests/test_fleet_probe_%s.py\n--check\ntests/test_fleet_probe_%s.py::test_probe=establish\n' "$m" "$m" "$m" ;;
	*) jq -r '(.solution_files[] | "--path\n\(.)"), "--new-path\n\(.hidden_tests.file)", (.hidden_tests.fail_to_pass[] | "--check\n\(.node)=establish")' "$TASKS/$1/task.json" ;;
	esac
}
# start_task TOKEN AGENT TASK: lease, a fresh clone of trunk, the change, one commit, submit. Prints the job id.
start_task() {
	local tok=$1 agent=$2 task=$3 ws=$RUN/ws/$2-$3 args lease
	git clone -q "$TRUNK" "$ws"
	git -C "$ws" config user.name "$agent"
	git -C "$ws" config user.email "$agent@fleet.invalid"
	mapfile -t args < <(lease_args "$task")
	lease=$(as "$tok" lease acquire --goal "$task" "${args[@]}" --wait 5m --json | jq -r .lease.id)
	[ -n "$lease" ] && [ "$lease" != null ] || fail "$agent: no lease for $task"
	case $task in
	probe-*) probe_files "$ws" "${task#probe-}" 0 ;;
	red-*) probe_files "$ws" "${task#red-}" 1 ;;
	*)
		git -C "$ws" apply --whitespace=nowarn "$TASKS/$task/solution.patch"
		git -C "$ws" apply --whitespace=nowarn "$TASKS/$task/hidden_tests.patch"
		;;
	esac
	changelog_line "$ws" "- $task"
	git -C "$ws" add -A
	git -C "$ws" commit -qm "$task"
	as "$tok" land submit --workspace "$ws" --lease "$lease" --json | jq -r .job.id
}
# agent NAME TOKEN TASK...: each task in turn, waiting for its landing before the next. Exits non-zero unless all land.
agent() {
	local name=$1 tok=$2 task job
	shift 2
	for task in "$@"; do
		job=$(start_task "$tok" "$name" "$task")
		echo "   $name submitted $task as $job"
		as "$tok" land wait "$job" --timeout 15m --json >"$RUN/out/wait-$job.json" || true
		jq -e '.job.state=="landed"' "$RUN/out/wait-$job.json" >/dev/null || { echo "   $name: $task ($job) did not land: $(jq -c .job.rejection "$RUN/out/wait-$job.json")"; return 1; }
		echo "   $name: $task landed as $job"
		rm -rf "$RUN/ws/$name-$task"
	done
}
sample_load() { while :; do printf '%s %s\n' "$(date +%s.%N)" "$(cut -d' ' -f1-3 /proc/loadavg)"; sleep 2; done >"$RUN/out/load.tsv"; }
snapshot() { # the run's record, kept small: jobs, events, slots, the checker results; then the run dir goes
	local dest=$1
	mkdir -p "$dest"
	"$FLEET" land status --json >"$dest/jobs.json"
	"$FLEET" events --json >"$dest/events.json"
	cp "$D/verify/slots.jsonl" "$dest/" 2>/dev/null || true
	mkdir -p "$dest/verify" "$dest/baseline"
	cp "$D"/verify/J*-*.json "$dest/verify/" 2>/dev/null || true
	for f in "$D"/cache/baseline/*.json; do # outcome counts only: the documents are 1k tests each
		python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(json.dumps({"passed": sum(o in ("passed","xpassed") for o in d["outcomes"].values()), "tests": len(d["outcomes"]), "source": d.get("source")}))' "$f" >"$dest/baseline/$(basename "$f")"
	done
	[ ! -f "$RUN/out/load.tsv" ] || cp "$RUN/out/load.tsv" "$dest/"
}
finish_run() { stop_daemon; rm -rf "$RUN"; }

part_throughput() {
	local w=$1 rep=$2
	local dest=$OUT/runs/w$w-r$rep
	step "throughput: verify_width $w, repeat $rep; four agents, eight disjoint tasks"
	until awk '{exit !($1 < 2.0)}' /proc/loadavg; do sleep 10; done # a quiet box, so the runs compare
	echo "   load at start: $(cat /proc/loadavg)"
	new_fleet "w$w-r$rep" "$w"
	local t1 t2 t3 t4
	t1=$(register a1) t2=$(register a2) t3=$(register a3) t4=$(register a4)
	sample_load &
	local sampler=$!
	BG+=("$sampler")
	agent a1 "$t1" live-empty panel-title-bg & local p1=$!
	agent a2 "$t2" print-empty-end progress-disabled & local p2=$!
	agent a3 "$t3" prompt-case proxy-isatty & local p3=$!
	agent a4 "$t4" probe-rule probe-padding & local p4=$!
	BG+=("$p1" "$p2" "$p3" "$p4")
	local bad=0
	for p in $p1 $p2 $p3 $p4; do wait "$p" || bad=1; done
	kill "$sampler" 2>/dev/null || true
	[ $bad = 0 ] || fail "an agent's task did not land"
	rm -rf "$dest"
	snapshot "$dest"
	python3 - "$dest" "$w" "$rep" "$T0" "$OUT/throughput.tsv" "$TRUNK" <<'PY' || fail "throughput assertions"
import json, subprocess, sys
from datetime import datetime
from pathlib import Path
dest, w, rep, t0, tsv, trunk = Path(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3]), sys.argv[4], Path(sys.argv[5]), sys.argv[6]
ts = lambda s: datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
jobs = json.loads((dest / "jobs.json").read_text())["jobs"]
landed = sorted((j for j in jobs if j["state"] == "landed"), key=lambda j: ts(j["times"]["done"]))
assert len(landed) == 8 and len(jobs) == 8, [(j["id"], j["state"]) for j in jobs]
# 1. the landed chain is trunk's, in queue (job id) order
prev = t0
for j in landed:
    assert j["old"] == prev and j["new"] == j["rebased"], (j["id"], j["old"], prev)
    prev = j["new"]
ids = [int(j["id"][1:]) for j in landed]
assert ids == sorted(ids), f"landings out of queue order: {ids}"
hist = subprocess.run(["git", "--git-dir", trunk, "rev-list", "--first-parent", "--reverse", f"{t0}..main"], capture_output=True, text=True, check=True).stdout.split()
assert hist == [j["new"] for j in landed], "trunk's history is not the landed chain"
# 2. the baseline each landing was verified against is the trunk it landed on: its pass-to-pass count equals the
# promoted baseline of that trunk (kept by fleetd, computed for the first, promoted from each landing for the rest)
slots = {(s["job"], s["attempt"]): s for s in map(json.loads, (dest / "slots.jsonl").read_text().splitlines())}
rows = []
for j in landed:
    res = json.loads((dest / "verify" / f"{j['id']}-{j['attempt']}.json").read_text())
    base = json.loads((dest / "baseline" / f"{j['old']}.json").read_text())
    p2p = res["evidence"]["pass_to_pass"]["baseline_passed"]
    assert p2p == base["passed"], f"{j['id']}: verified against {p2p} passing tests, trunk {j['old'][:8]} has {base['passed']}"
    s = slots[(j["id"], j["attempt"])]
    rows.append((j["id"], j.get("speculative_on") or [], s.get("baseline"), s["containers"], round(s["ended_at"] - s["started_at"], 1),
                 res["timings"].get("baseline_wait_seconds"), p2p))
print(f"   {'job':4} {'spec_on':8} {'baseline':32} ctr verify_s wait_s p2p_baseline")
for r in rows:
    print(f"   {r[0]:4} {','.join(r[1]) or '-':8} {str(r[2]):32} {r[3]:3} {r[4]:8} {str(r[5]):6} {r[6]}")
# 3. concurrency: how many verifications held a test slot at once
iv = sorted((s["started_at"], s["ended_at"]) for s in slots.values())
peak = max(sum(1 for a, b in iv if a <= t < b) for t, _ in iv)
spec = sum(1 for r in rows if r[1])
handoff = sum(1 for s in slots.values() if s.get("baseline") == "handoff")
computed = sum(1 for s in slots.values() if s.get("baseline", "").startswith("computed") or "computed" in s.get("baseline", ""))
assert peak <= w, f"{peak} verifications at once with width {w}"
if w == 1:
    assert spec == 0 and handoff == 0, "width 1 speculated"
else:
    assert peak == 2 and spec > 0 and handoff > 0, f"width 2 never overlapped: peak {peak}, speculative landings {spec}, hand-offs {handoff}"
suites = sum(s["containers"] for s in slots.values())
first = min(ts(j["times"]["submitted"]) for j in jobs)
last = max(ts(j["times"]["done"]) for j in jobs)
wall = last - first
load = [list(map(float, l.split()[1:])) for l in (dest / "load.tsv").read_text().splitlines() if l.strip()]
load1 = [l[0] for l in load]
lph = 8 * 3600 / wall
print(f"   width {w} rep {rep}: 8 landings in {wall:.1f} s = {lph:.1f} landings/h; verifications {len(slots)}, containers {suites}, "
      f"peak at once {peak}, speculative landings {spec}, hand-offs {handoff}, baselines computed {computed}; "
      f"load1 mean {sum(load1)/len(load1):.2f} max {max(load1):.2f}")
new = not tsv.exists()
with tsv.open("a") as f:
    if new:
        f.write("width\trep\twall_s\tlandings_per_h\tverifications\tcontainers\tpeak\tspeculative_landings\thandoffs\tload1_mean\tload1_max\n")
    f.write(f"{w}\t{rep}\t{wall:.1f}\t{lph:.1f}\t{len(slots)}\t{suites}\t{peak}\t{spec}\t{handoff}\t{sum(load1)/len(load1):.2f}\t{max(load1):.2f}\n")
PY
	ok "width $w repeat $rep: chain, order, baselines and concurrency hold"
	finish_run
}

part_red() {
	step "red head: J1 has a test that asserts nothing (vacuous_test, a static fail); J2 verifies behind it (width 2)"
	new_fleet red 2
	local t1 t2 j1 j2
	t1=$(register a1) t2=$(register a2)
	j1=$(start_task "$t1" a1 red-padding)
	j2=$(start_task "$t2" a2 panel-title-bg)
	echo "   red head $j1, dependant $j2"
	as "$t1" land wait "$j1" --timeout 10m --json >"$RUN/out/w1.json" || true
	as "$t2" land wait "$j2" --timeout 10m --json >"$RUN/out/w2.json" || true
	snapshot "$OUT/red"
	python3 - "$OUT/red" "$j1" "$j2" "$T0" <<'PY' || fail "red head assertions"
import json, sys
from pathlib import Path
d, j1, j2, t0 = Path(sys.argv[1]), sys.argv[2], sys.argv[3], sys.argv[4]
jobs = {j["id"]: j for j in json.loads((d / "jobs.json").read_text())["jobs"]}
evs = json.loads((d / "events.json").read_text())
evs = evs.get("events", evs) if isinstance(evs, dict) else evs
mine = [e for e in evs if e["type"].startswith("job_") and e["payload"].get("job") in (j1, j2)]
for e in mine:
    p = e["payload"]
    extra = {k: p[k] for k in ("base", "speculative_on", "attempt", "built_on", "reason", "seconds") if k in p}
    if "verdict" in p:
        extra["verdict"] = p["verdict"]["verdict"]
    if "rejection" in p:
        extra["rejection"] = p["rejection"]["reason"]
    print(f"   {e['id']:4} {e['type']:24} {p['job']} {json.dumps(extra)[:150]}")
a, b = jobs[j1], jobs[j2]
assert a["state"] == "rejected" and a["rejection"]["reason"] == "verification_failed", a
inv = [e["payload"] for e in mine if e["type"] == "job_verify_invalidated"]
assert len(inv) == 1 and inv[0]["job"] == j2 and inv[0]["built_on"] == j1, inv
rebases = [e["payload"] for e in mine if e["type"] == "job_rebased" and e["payload"]["job"] == j2]
assert len(rebases) == 2 and rebases[0]["speculative_on"] == [j1] and not rebases[1].get("speculative_on") and rebases[1]["base"] == t0, rebases
assert b["state"] == "landed" and b["old"] == t0 and b["base"] == t0 and b["attempt"] == 2, b
slots = {(s["job"], s["attempt"]): s for s in map(json.loads, (d / "slots.jsonl").read_text().splitlines())}
spec = slots.get((j2, 1))
assert spec and spec.get("baseline") == "handoff" and not spec.get("verdict"), f"J2's speculative attempt: {spec}"
again = slots[(j2, 2)]
res = json.loads((d / "verify" / f"{j2}-2.json").read_text())
base = json.loads((d / "baseline" / f"{t0}.json").read_text())
assert again["baseline"] == "cached" and again["containers"] == 1, again
assert res["evidence"]["pass_to_pass"]["baseline_passed"] == base["passed"], (res["evidence"]["pass_to_pass"]["baseline_passed"], base)
print(f"   J2's speculative attempt held a slot {spec['ended_at'] - spec['started_at']:.1f} s and was cut with no verdict "
      f"(invalidation logged {inv[0]['seconds']:.1f} s spent); attempt 2 ran on trunk {t0[:8]} with its cached baseline "
      f"({base['passed']} passing tests) and landed")
PY
	ok "the red head's dependant was invalidated, verified again on trunk with trunk's baseline, and landed"
	finish_run
}

part_kill() {
	step "kill -9 mid-speculation (width 2)"
	new_fleet kill 2
	local t1 t2 j1 j2 before
	t1=$(register a1) t2=$(register a2)
	j1=$(start_task "$t1" a1 progress-disabled)
	j2=$(start_task "$t2" a2 proxy-isatty)
	echo "   head $j1, behind it $j2"
	for _ in $(seq 300); do
		if "$FLEET" land status --json | jq -e --arg a "$j1" --arg b "$j2" \
			'[.jobs[] | select((.id==$a or .id==$b) and .state=="verifying")] | length == 2' >/dev/null &&
			[ -n "$(docker ps -q --filter "label=fleet.dir=$LABEL" --filter "label=fleet.job=$j2")" ]; then
			break
		fi
		sleep 0.2
	done
	"$FLEET" land status --json | jq -c '.jobs[] | {id, state, attempt, speculative_on}'
	[ -n "$(docker ps -q --filter "label=fleet.dir=$LABEL" --filter "label=fleet.job=$j2")" ] || fail "J2's speculative container never ran"
	before=$(docker ps -q --filter "label=fleet.dir=$LABEL" | wc -l)
	kill -9 "$DPID"
	wait "$DPID" 2>/dev/null || true
	DPID=""
	echo "   kill -9 with $before verifier container(s) running: $(docker ps --filter "label=fleet.dir=$LABEL" --format '{{.Names}}' | tr '\n' ' ')"
	start_daemon
	as "$t1" land wait "$j1" --timeout 10m --json >"$RUN/out/w1.json" || true
	as "$t2" land wait "$j2" --timeout 10m --json >"$RUN/out/w2.json" || true
	local left
	left=$(docker ps -aq --filter "label=fleet.dir=$LABEL" | wc -l)
	snapshot "$OUT/kill"
	python3 - "$OUT/kill" "$j1" "$j2" "$T0" "$TRUNK" "$left" <<'PY' || fail "kill -9 assertions"
import json, subprocess, sys
from collections import Counter
from pathlib import Path
d, j1, j2, t0, trunk, left = Path(sys.argv[1]), sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5], int(sys.argv[6])
jobs = {j["id"]: j for j in json.loads((d / "jobs.json").read_text())["jobs"]}
evs = json.loads((d / "events.json").read_text())
evs = evs.get("events", evs) if isinstance(evs, dict) else evs
landed = Counter(e["payload"]["job"] for e in evs if e["type"] == "job_landed")
starts = {j: [e["payload"]["attempt"] for e in evs if e["type"] == "job_verify_started" and e["payload"]["job"] == j] for j in (j1, j2)}
starts_daemon = sum(1 for e in evs if e["type"] == "daemon_started")
a, b = jobs[j1], jobs[j2]
print(f"   landings per job {dict(landed)}; attempts started {starts}; daemon starts {starts_daemon}; containers left {left}")
assert landed == Counter({j1: 1, j2: 1}), landed
assert a["state"] == b["state"] == "landed" and a["old"] == t0 and b["old"] == a["new"] and a["attempt"] == 2 and b["attempt"] == 2, (a, b)
assert starts == {j1: [1, 2], j2: [1, 2]}, starts
hist = subprocess.run(["git", "--git-dir", trunk, "rev-list", "--first-parent", "--reverse", f"{t0}..main"], capture_output=True, text=True, check=True).stdout.split()
assert hist == [a["new"], b["new"]], hist
slots = {(s["job"], s["attempt"]): s for s in map(json.loads, (d / "slots.jsonl").read_text().splitlines())}
res = json.loads((d / "verify" / f"{j2}-2.json").read_text())
base = json.loads((d / "baseline" / f"{a['new']}.json").read_text())
assert res["evidence"]["pass_to_pass"]["baseline_passed"] == base["passed"], "J2's baseline is not J1's landed tree's"
print(f"   after the restart: {j1} attempt 2 landed on {t0[:8]}, {j2} attempt 2 (slot baseline {slots[(j2, 2)].get('baseline')}) "
      f"landed on {j1}'s commit with its baseline ({base['passed']} passing); nothing landed twice")
assert left == 0, f"{left} verifier containers left"
PY
	ok "kill -9 mid-speculation: each job landed once, in order, after a fresh verification"
	finish_run
}

part_scale() {
	local N=100 DURATION=600 KILL_AT=0.5
	# bench/scale/driver.py dials <work>/seed/.fleet/fleetd.sock, and a unix socket path has 108 bytes: a short work dir
	local W=${XDG_RUNTIME_DIR:-/tmp}/fleet-batched-scale O=$OUT/scale-n100
	step "scale driver: N=$N, ${DURATION}s, kill -9 at $KILL_AT, verify_width 2 (stub verifier, compression 10 / 1000, as scale-fixes)"
	until awk '{exit !($1 < 2.5)}' /proc/loadavg; do sleep 15; done
	cat /proc/loadavg
	rm -rf "$W" "$O"
	mkdir -p "$WORKROOT" "$O"
	python3 bench/scale/driver.py prepare --work "$W" --compression 10 --verify-compression 1000 >/dev/null
	local fdir=$W/seed/.fleet
	# The scale run replays the pilot's exclusive-lease contention and bench/scale/check.py asserts grants disjoint from
	# live leases: exclusive leases (fleet init writes lease_mode shared since 0.1.0).
	jq '.verify_width=2 | .lease_mode="exclusive"' "$fdir/config.json" >"$W/cfg.json" && cp "$W/cfg.json" "$fdir/config.json"
	(
		while [ ! -f "$W/stop" ]; do
			"$FLEETD" --dir "$fdir" >>"$W/fleetd.log" 2>&1 &
			echo $! >"$W/fleetd.pid"
			wait $! || true
		done
	) &
	local sup=$! drc
	set +e
	systemd-run --user --scope --quiet -p CPUQuota=100% -- \
		python3 bench/scale/driver.py run --work "$W" --out "$O" --pidfile "$W/fleetd.pid" \
		--agents "$N" --duration "$DURATION" --kill-at "$(python3 -c "print($DURATION * $KILL_AT)")"
	drc=$?
	set -e
	touch "$W/stop"
	kill -TERM "$(cat "$W/fleetd.pid")" 2>/dev/null || true
	wait "$sup" || true
	[ "$drc" = 0 ] || fail "driver exited $drc"
	grep -q 'fleetd stopped cleanly' "$W/fleetd.log" || fail "fleetd did not stop cleanly at the end"
	cp "$fdir/config.json" "$O/fleet-config.json"

	step "bench/scale/check.py (written for the serial lane)"
	set +e
	python3 bench/scale/check.py --work "$W" --out "$O"
	set -e
	python3 - "$O/check.json" <<'PY' || fail "check.py failed on more than its serial-lane assumptions"
import json, sys
r = json.load(open(sys.argv[1]))
bad = sorted(k for k, v in r["invariants"].items() if not v["ok"])
serial = {"lane_serial", "landing_chain_cas"}
print(f"   failing: {bad}; expected by design at width 2: lane_serial (jobs interleave), landing_chain_cas (it reads job_landing,")
print("   which a job behind the head now writes before the head lands; its old is the head's commit, not trunk yet)")
assert set(bad) <= serial, f"unexpected failures: {set(bad) - serial}"
PY

	step "the batched lane's own invariants, from the event log"
	python3 - "$fdir" "$O" <<'PY' || fail "batched lane invariants"
import json, sqlite3, subprocess, sys
from pathlib import Path
fdir, out = Path(sys.argv[1]), Path(sys.argv[2])
db = sqlite3.connect(f"file:{fdir / 'events.db'}?mode=ro", uri=True)
evs = [(i, t, json.loads(p)) for i, t, p in db.execute("SELECT id, type, payload FROM events ORDER BY id")]
trunk, landing, chain, bad_chain, order = None, {}, [], [], []
opened, peak, fresh_bad = {}, 0, []
last_start, last_break = {}, {}
inval = spec_landed = 0
spec_on = {}
for i, t, p in evs:
    j = p.get("job")
    if t == "trunk_initialized":
        trunk = init = p["tip"]
    elif t == "queue_resumed" and p.get("tip"):
        trunk = p["tip"]
    elif t == "job_landing":
        landing[j] = (p["old"], p["new"])
    elif t == "job_rebased":
        spec_on[j] = p.get("speculative_on") or []
        last_break[j] = i
        opened.pop(j, None)
    elif t == "job_verify_started":
        opened[j] = True
        last_start[j] = i
        peak = max(peak, len(opened))
    elif t in ("job_verify_result", "job_rejected", "job_restarted"):
        opened.pop(j, None)
    elif t == "job_verify_invalidated":
        inval += 1
        last_break[j] = i
        opened.pop(j, None)
    elif t == "job_landed":
        old, new = landing[j]
        if old != trunk:
            bad_chain.append((j, old, trunk))
        trunk = new
        chain.append(new)
        order.append(int(j[1:]))
        if last_start.get(j, -1) < last_break.get(j, 0):
            fresh_bad.append(j)
        spec_landed += bool(spec_on.get(j))
hist = subprocess.run(["git", "--git-dir", fdir / "trunk.git", "rev-list", "--first-parent", "--reverse", f"{init}..main"],
                      capture_output=True, text=True, check=True).stdout.split()
res = {
    "landed_chain_is_the_logs (old == trunk at job_landed)": not bad_chain,
    "trunk_first_parent_is_the_landed_chain": hist == chain,
    "landings_in_queue_order": order == sorted(order),
    "verifications_in_flight_at_most_2": peak <= 2,
    "no_landing_on_a_verification_older_than_its_invalidation_or_rebase": not fresh_bad,
    "work_happened": len(chain) > 0 and spec_landed > 0,
}
for k, v in res.items():
    print(f"{'PASS' if v else 'FAIL'}  {k}")
print(f"   {len(chain)} landings, {spec_landed} of them verified behind the head; {inval} invalidations; peak in flight {peak}; bad chain {bad_chain[:3]}; stale {fresh_bad[:3]}")
json.dump({"invariants": res, "landings": len(chain), "speculative_landings": spec_landed, "invalidations": inval, "peak_in_flight": peak},
          open(out / "batched-check.json", "w"), indent=1)
sys.exit(0 if all(res.values()) else 1)
PY

	[ ! -f "$O/calls.tsv" ] || gzip -f "$O/calls.tsv" # report.py reads calls.tsv.gz
	step "figures against docs/proof/scale-fixes/run-n100 (serial lane, same driver and seed)"
	python3 - "$O" "$ROOT/docs/proof/scale-fixes/run-n100" <<'PY' || fail "figures"
import json, sys
from pathlib import Path
sys.path.insert(0, "bench/scale")
import report
def figures(run):
    r = report.load(run)
    m = r["check"]["metrics"]
    return {"board_p99_ms": report.pct(r["lat"]["board_intents"], 99), "acquire_p99_ms": report.pct(r["lat"]["lease_acquire"], 99),
            "fleetd_cpu_pct": report.mon_stats(r["mon"], 0)["cpu_pct"], "landed_in_run": m["landed_in_run"], "grants": m["grants"],
            "lander_overhead_p99_s": m["lander_overhead_s"]["p99"], "fleetd_down_s": m["fleetd_down_s"]}
rows = {"scale-fixes n100 (W=1)": figures(Path(sys.argv[2])), "batched n100 (W=2)": figures(Path(sys.argv[1]))}
for k, v in rows.items():
    print(f"   {k:24} " + "  ".join(f"{a}={(round(b, 2) if isinstance(b, float) else b)}" for a, b in v.items()))
json.dump(rows, open(Path(sys.argv[1]) / "against-scale-fixes.json", "w"), indent=1)
PY
	gzip -c "$W/fleetd.log" >"$O/fleetd.log.gz"
	rm -rf "$W"
	ok "scale at width 2: safety holds through kill -9"
}

part_summary() {
	step "W=1 against W=2 (throughput.tsv)"
	python3 - "$OUT/throughput.tsv" <<'PY'
import csv, statistics, sys
rows = list(csv.DictReader(open(sys.argv[1]), delimiter="\t"))
by = {}
for r in rows:
    by.setdefault(r["width"], []).append(r)
for w, rs in sorted(by.items()):
    walls = [float(r["wall_s"]) for r in rs]; lph = [float(r["landings_per_h"]) for r in rs]
    print(f"   width {w}: {len(rs)} runs; wall median {statistics.median(walls):.1f} s (range {min(walls):.1f}-{max(walls):.1f}); "
          f"landings/h median {statistics.median(lph):.1f} (range {min(lph):.1f}-{max(lph):.1f}); "
          f"containers {[int(r['containers']) for r in rs]}; load1 mean {[r['load1_mean'] for r in rs]}")
if {"1", "2"} <= set(by):
    m1 = statistics.median(float(r["landings_per_h"]) for r in by["1"]); m2 = statistics.median(float(r["landings_per_h"]) for r in by["2"])
    print(f"   W=2 / W=1 landings per hour (medians): {m2 / m1:.2f}x")
PY
}

case $PART in
throughput) machine; build; part_throughput "${2:?width}" "${3:?repeat}" ;;
red) machine; build; part_red ;;
kill) machine; build; part_kill ;;
scale) machine; build; part_scale ;;
summary) part_summary ;;
all)
	for rep in $(seq "${REPS:-5}"); do
		"$0" throughput 1 "$rep"
		"$0" throughput 2 "$rep"
	done
	"$0" red
	"$0" kill
	"$0" scale
	"$0" summary
	;;
*) fail "unknown part $PART" ;;
esac
