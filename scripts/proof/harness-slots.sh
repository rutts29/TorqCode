#!/usr/bin/env bash
# Proof of the harness's test slots as a run parameter (run.py --test-slots N, S3's --verify-width W), LLM-free, on the
# Rich smoke workload (bench/tasks) with the harness's fake agents, the real fleetd and the real verifier image built from
# this tree (s3.build_verifier_image, as every S3 run does). Every step asserts on the real run.json and fleet's own logs.
#
#   unit       the harness's unit tests (python3 -m unittest discover -s bench/harness)
#   image      the Rich agent image rebuilt from this tree, its test-slot plugin N-aware; an image carrying the pristine
#              (one-slot) plugin is refused by the sandbox's real preflight at --test-slots 2 and accepted at 1
#   books      the audit refuses three runs at once on two slots (a synthetic books file), passes two; run.py refuses
#              --verify-width above --test-slots
#   s3w1       S3, one slot, width 1: today's S3 assertions unchanged, peak 1; run.json against a run from the
#              pristine tree (BEFORE_S3) differs only by the added keys
#   s2s1       S2, one slot: today's S2 assertions unchanged; run.json against BEFORE_S2 likewise
#   s3w2       S3, two slots, width 2: two verifications held slots at once (fleetd's slots.jsonl), at least one landing
#              verified behind the head, never more than two full suites at once, the landing chain intact
#   s2s2       S2, two slots: a landing suite beside an agent's own full suite, never more than two at once; the lane serial
#   killed     S0, one task killed mid-turn by the active-time budget: its tokens come from the transcript in the container
#   all        every part in this order (the default)
#
# Env: BEFORE_S3, BEFORE_S3_2, BEFORE_S2: run dirs of fake runs made from the pristine tree (6a0c567, tree clean, same
# seed); BEFORE_S3_2 is a second S3 run that validates the normaliser (two runs of one tree must not differ). Defaults:
# .work/hs/{s3b1,s3b2,s2b1} where they were made, else the copies kept in docs/proof/harness-slots/before-*. To make them
# again, from a clean checkout of 6a0c567 with the Rich caches in .work/bench/cache and the agent image built from it:
#   uv run bench/harness/run.py --setup S3 --fake-agent --out .work/hs/s3b1   (and again --out .work/hs/s3b2)
#   uv run bench/harness/run.py --setup S2 --fake-agent --out .work/hs/s2b1
# (an --out basename of at most 7 characters: S3's socket path must fit 104 bytes).
set -euo pipefail
echo 500 > /proc/self/oom_score_adj 2>/dev/null || true # under memory pressure the kernel kills this proof, not a session
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
cd "$ROOT"
OUT=docs/proof/harness-slots
PART=${1:-all}
if [ -z "${FLEET_PROOF_INNER:-}" ]; then
	mkdir -p "$OUT"
	FLEET_PROOF_INNER=1 "$0" "$@" 2>&1 | tee "$OUT/${PART/all/transcript}.txt"
	exit "${PIPESTATUS[0]}"
fi
export DOCKER_CONTEXT=rootless
WORK=$ROOT/.work/hs # short: S3's socket path is ROOT/.work/bench/sock/<out name>-<6 hex>/fleetd.sock and must fit 104 bytes
before_dir() { if [ -f "$WORK/$1/run.json" ]; then echo "$WORK/$1"; else echo "$ROOT/$OUT/$2"; fi; }
BEFORE_S3=${BEFORE_S3:-$(before_dir s3b1 before-S3)}
BEFORE_S3_2=${BEFORE_S3_2:-$(before_dir s3b2 before-S3-2)}
BEFORE_S2=${BEFORE_S2:-$(before_dir s2b1 before-S2)}
RUNS=()

step() { printf '\n== %s\n' "$*"; }
ok() { printf '   ok: %s\n' "$*"; }
fail() { printf '\n   FAIL: %s\n' "$*" >&2; exit 1; }
assert() { python3 bench/harness/proof_assert.py "$@" || fail "proof_assert $1 on $2"; }
fresh() { rm -rf "${WORK:?}/$1"; echo "$WORK/$1"; }
run() { # name args...: one fake run, which must exit 0
	local name=$1 dir
	shift
	dir=$(fresh "$name")
	echo "   run.py $* --out $dir"
	local t0=$SECONDS rc=0
	# exclusive leases: its S3 runs end in expect_S3, which asserts turns taken on rich/console.py (init writes shared since 0.1.0)
	uv run bench/harness/run.py --lease-mode exclusive "$@" --fake-agent --out "$dir" >"$WORK/$name.log" 2>&1 || rc=$?
	echo "   exit $rc after $((SECONDS - t0)) s; load $(cut -d' ' -f1-3 /proc/loadavg); $(free -m | awk '/^Mem/ {print $7 " MB available"}')"
	[ "$rc" = 0 ] || { tail -20 "$WORK/$name.log"; fail "$name exited $rc"; }
	[ -f "$dir/run.json" ] || fail "$name wrote no run.json"
	grep -E '^- (Test slot|Fleet lane|Wall-clock)' "$dir/summary.md" | sed 's/^/   /'
	RUNS+=("$name")
}
keep() { # name: the run's books into docs/proof (fake runs carry no token; the run's own secret scan is asserted by proof_assert)
	local d=$OUT/$1 src=$WORK/$1
	mkdir -p "$d"
	cp "$src/run.json" "$src/summary.md" "$d/"
	for f in fleet-events.json fleet-jobs.json; do [ ! -f "$src/$f" ] || cp "$src/$f" "$d/"; done
	[ ! -f "$src/fleet-repo/.fleet/verify/slots.jsonl" ] || cp "$src/fleet-repo/.fleet/verify/slots.jsonl" "$d/verifier-slots.jsonl"
	[ ! -f "$src/fleet-repo/.fleet/config.json" ] || cp "$src/fleet-repo/.fleet/config.json" "$d/fleetd-config.json"
}
save_before() { # dir name: keep a before-run's books under docs/proof, unless that is where it was read from
	[ "$(cd "$1" && pwd)" = "$ROOT/$OUT/$2" ] && return 0
	mkdir -p "$OUT/$2" && cp "$1/run.json" "$1/summary.md" "$OUT/$2/"
}
before_ok() { # dir: a "before" run really came from the pristine tree
	python3 - "$1/run.json" <<'PY' || fail "$1 is not a run of the pristine tree"
import json, sys
e = json.load(open(sys.argv[1]))["environment"]
assert e["git_commit_of_harness"].startswith("6a0c567") and e["tree_dirty"] is False, (e["git_commit_of_harness"], e["tree_dirty"])
print(f"   {sys.argv[1]}: harness {e['git_commit_of_harness'][:10]}, tree clean")
PY
}
# What a one-slot run may add to run.json (new keys, and the dirty tree's path list, empty before), and what may differ in value because this tree is not that one:
# the agent image (rebuilt with the N-aware plugin), the dirty-tree flag and its paths, and the fleet binaries' hashes
# (go build stamps vcs.modified when the tree is dirty; the Go code is untouched).
ADDED=(.config.test_slots .config.verify_width .slot.slots .slot.peak .slot.held .slot.over_limit_s .slot.time_at_concurrency_s
	.slot.intervals .extras.fleet.batched .environment.tree_dirty_paths)
CHANGED=(.environment.agent_image .environment.tree_dirty .environment.tree_dirty_paths .environment.fleetd_sha256 .environment.fleet_sha256)
same_as_before() { # before after
	echo "   $1 -> $2"
	python3 bench/harness/runjson_diff.py "$1/run.json" "$2/run.json" --allow-added "${ADDED[@]}" --allow-changed "${CHANGED[@]}" |
		sed 's/^/   /' || fail "the run measured something different from the pristine tree's"
}

machine() {
	step "machine"
	date -u +%FT%TZ
	echo "commit $(git rev-parse --short HEAD) + this change, uncommitted: $(git status --porcelain | wc -l) paths; $(nproc) cores"
	free -m | head -2
	cat /proc/loadavg
	if pgrep -f "^uv run bench/harness/run.py" >/dev/null; then fail "a harness run is active; four fake agents and two verifiers beside it would disturb both"; fi
	if pgrep -f "^bash scripts/proof/batched-lane.sh|^/usr/bin/env bash scripts/proof/batched-lane.sh" >/dev/null; then fail "the batched-lane proof is running"; fi
	[ "$(free -m | awk '/^Mem/ {print $7}')" -ge 2500 ] || fail "under 2.5 GB available"
	mkdir -p "$WORK"
}

unit() {
	step "unit tests of the harness"
	python3 -m unittest discover -s bench/harness -p 'test_*.py' 2>&1 | grep -v "^[0-9:]* agent-1 t: invocation failed" | tail -4 | tee "$WORK/unit.txt"
	grep -q '^OK' "$WORK/unit.txt" || fail "unit tests"
}

image() {
	step "the Rich agent image from this tree: its test-slot plugin knows several slots"
	local before after
	before=$(docker image inspect -f '{{.Id}}' fleet-bench-agent:dev)
	docker build -q -f bench/agent-image/Dockerfile -t fleet-bench-agent:dev bench/ >/dev/null
	after=$(docker image inspect -f '{{.Id}}' fleet-bench-agent:dev)
	echo "   fleet-bench-agent:dev ${before:7:12} -> ${after:7:12}"
	docker run --rm --network none --entrypoint sh fleet-bench-agent:dev -c \
		'grep -q "^SLOT_FILES_AWARE = True" /usr/local/lib/python3.13/site-packages/bench_slot.py' || fail "the plugin in the image is not N-aware"
	cmp <(docker run --rm --network none --entrypoint cat fleet-bench-agent:dev /usr/local/lib/python3.13/site-packages/bench_slot.py) \
		bench/agent-image/bench_slot.py || fail "the image's plugin is not this tree's"
	ok "the image's plugin is bench/agent-image/bench_slot.py byte for byte (an image id is not a content fingerprint: each rebuild gets a new one)"
	step "an image with the pristine one-slot plugin: the real preflight refuses it at two slots, accepts it at one"
	local ctx stale=fleet-bench-agent:stale-slot-proof
	ctx=$(mktemp -d)
	git show 6a0c567:bench/agent-image/bench_slot.py >"$ctx/bench_slot.py"
	printf 'FROM fleet-bench-agent:dev\nCOPY bench_slot.py /usr/local/lib/python3.13/site-packages/bench_slot.py\n' >"$ctx/Dockerfile"
	docker build -q -t "$stale" "$ctx" >/dev/null
	rm -rf "$ctx"
	local rc=0
	python3 - "$stale" <<'PY' || rc=$?
import sys
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0, "bench/harness")
import sandbox
for image, slots, want in ((sys.argv[1], 1, "accepted"), ("fleet-bench-agent:dev", 2, "accepted"), (sys.argv[1], 2, "refused")):
    sb = sandbox.Sandbox("p", Path("/nonexistent"), True, 60, workload=SimpleNamespace(image=image), test_slots=slots)
    try:
        sb.preflight()
        got = "accepted"
    except SystemExit as e:
        got = f"refused: {e}"
    print(f"   {image} at {slots} slot(s): {got}")
    assert got.startswith(want), (image, slots, got)
PY
	docker image rm -f "$stale" >/dev/null
	[ "$rc" = 0 ] || fail "the preflight did not tell a one-slot plugin from an N-aware one"
	ok "refused at two slots, accepted at one; the N-aware image accepted at two"
}

books() {
	step "the audit: three runs at once on two slots is refused; two is not"
	mkdir -p "$WORK"
	echo '{"slots": 2, "intervals": [[0, 10, "land-a"], [1, 9, "agent-1:pytest"], [2, 8, "agent-2:pytest"], [12, 14, "score-final"]]}' >"$WORK/books-bad.json"
	echo '{"slots": 2, "intervals": [[0, 10, "land-a"], [1, 9, "agent-1:pytest"], [9, 12, "agent-2:pytest"], [12, 14, "score-final"]]}' >"$WORK/books-good.json"
	local rc=0
	python3 bench/harness/proof_assert.py slot-books "$WORK/books-bad.json" | sed 's/^/   /' || rc=$? # pipefail: python's exit
	[ "$rc" = 1 ] || fail "three overlapping runs on two slots passed the audit (exit $rc)"
	ok "refused (exit 1)"
	python3 bench/harness/proof_assert.py slot-books "$WORK/books-good.json" | sed 's/^/   /' || fail "two at once on two slots was refused"
	ok "two at once on two slots passes"
	step "run.py refuses a verify width above the test slots"
	local msg
	rc=0
	msg=$(uv run bench/harness/run.py --setup S3 --fake-agent --test-slots 1 --verify-width 2 --out "$WORK/never" 2>&1) || rc=$?
	echo "   $msg" | tail -1
	[ "$rc" = 2 ] && grep -q "want 1 to --test-slots (1)" <<<"$msg" && [ ! -e "$WORK/never" ] || fail "--verify-width 2 with one slot was not refused (exit $rc)"
	ok "refused before anything started (exit 2)"
}

s3w1() {
	step "S3, one test slot, verify_width 1: the 0.0.2-style arm"
	run s3w1 --setup S3
	assert S3-w1 "$WORK/s3w1"
	keep s3w1
	step "normaliser: two runs of the pristine tree do not differ"
	before_ok "$BEFORE_S3"
	before_ok "$BEFORE_S3_2"
	python3 bench/harness/runjson_diff.py "$BEFORE_S3/run.json" "$BEFORE_S3_2/run.json" | sed 's/^/   /' ||
		fail "the normaliser finds differences between two runs of one tree"
	step "S3 at one slot measures what the pristine tree's S3 measured"
	same_as_before "$BEFORE_S3" "$WORK/s3w1"
	save_before "$BEFORE_S3" before-S3
	save_before "$BEFORE_S3_2" before-S3-2
}

s2s1() {
	step "S2, one test slot"
	run s2s1 --setup S2
	assert S2 "$WORK/s2s1"
	keep s2s1
	step "S2 at one slot measures what the pristine tree's S2 measured"
	before_ok "$BEFORE_S2"
	same_as_before "$BEFORE_S2" "$WORK/s2s1"
	save_before "$BEFORE_S2" before-S2
}

s3w2() {
	step "S3, two test slots, verify_width 2: the batched lane under the harness"
	run s3w2 --setup S3 --test-slots 2
	assert S3-w2 "$WORK/s3w2"
	keep s3w2
}

s2s2() {
	step "S2, two test slots"
	run s2s2 --setup S2 --test-slots 2
	assert S2-slots2 "$WORK/s2s2"
	keep s2s2
}

killed() {
	step "a session the active-time budget kills mid-turn: tokens from the transcript in the container (protocol A7 item 8)"
	run killed --setup S0 --tasks live-empty --task-timeout 15 --fake-plan '{"live-empty": "killed"}' --fake-own-suite ""
	assert killed "$WORK/killed"
	keep killed
}

machine
case $PART in
all) unit; image; books; s3w1; s2s1; s3w2; s2s2; killed ;;
unit | image | books | s3w1 | s2s1 | s3w2 | s2s2 | killed) "$PART" ;;
*) fail "unknown part $PART" ;;
esac
step "done: ${RUNS[*]:-no runs}"
echo "HARNESS-SLOTS PROOF ($PART): ALL ASSERTIONS PASSED"
