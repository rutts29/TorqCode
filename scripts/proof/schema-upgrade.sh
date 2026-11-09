#!/usr/bin/env bash
# Proof of the event log's versioned upgrade path (review E4), on real binaries:
#   a fleetd from before batched verification (commit OLD, schema version 1) writes a log; this tree's fleetd
#   (version 2) replays it, shows the same board, and appends at version 2; the old fleetd then refuses the
#   log at start, naming the version, instead of replaying events it does not know.
# No container and no Rich: a three-file git repo is enough for the log. Transcript: docs/proof/schema-upgrade/transcript.txt
set -euo pipefail
echo 500 > /proc/self/oom_score_adj 2>/dev/null || true  # under memory pressure the kernel kills this proof, not a session
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
if [ -z "${FLEET_PROOF_INNER:-}" ]; then
	mkdir -p "$ROOT/docs/proof/schema-upgrade"
	FLEET_PROOF_INNER=1 "$0" "$@" 2>&1 | tee "$ROOT/docs/proof/schema-upgrade/transcript.txt"
	exit "${PIPESTATUS[0]}"
fi
OLD=${OLD:-f3f5321}  # the last commit whose engine writes and reads version 1 only
WORK=$ROOT/.work/proof-schema; REPO=$WORK/repo; D=$REPO/.fleet; DPID=""
step() { printf '\n== %s\n' "$*"; }
ok() { printf '   ok: %s\n' "$*"; }
fail() { printf '\n   FAIL: %s\n' "$*" >&2; tail -5 "$WORK"/fleetd-*.log >&2 2>/dev/null || true; exit 1; }
eq() { [ "$2" = "$3" ] || fail "$1: got '$2', want '$3'"; ok "$1 ($2)"; }
stop() { [ -n "$DPID" ] && kill "$DPID" 2>/dev/null && wait "$DPID" 2>/dev/null || true; DPID=""; }
trap stop EXIT
start() { # start BIN_DIR NAME
	"$1/fleetd" --dir "$D" 2>>"$WORK/fleetd-$2.log" & DPID=$!
	for _ in $(seq 50); do "$1/fleet" status --json 2>/dev/null | jq -e '.last_event_id > 0' >/dev/null && return 0; sleep 0.2; done
	fail "$2 fleetd did not come up"
}

step "0. build both binaries: old = $OLD, new = this tree"
rm -rf "$WORK"; mkdir -p "$WORK/old-src" "$WORK/old" "$WORK/new"
git -C "$ROOT" archive "$OLD" | tar -x -C "$WORK/old-src"
(cd "$WORK/old-src" && go build -o "$WORK/old/" ./cmd/fleet ./cmd/fleetd)
(cd "$ROOT" && go build -o "$WORK/new/" ./cmd/fleet ./cmd/fleetd)
grep -q 'const schemaVersion = 1' "$WORK/old-src/internal/engine/engine.go" || fail "$OLD is not a version 1 engine"
ok "old engine: $(grep -m1 'const schemaVersion' "$WORK/old-src/internal/engine/engine.go"); new engine: $(grep -m1 -A1 'schemaVersion  *=' "$ROOT/internal/engine/engine.go" | tr -s ' \t\n' ' ')"

step "1. the old fleetd writes a log: init, two agents, one lease"
mkdir -p "$REPO" && git -C "$REPO" init -q -b main
for f in a b c; do echo "$f" > "$REPO/$f.py"; done
git -C "$REPO" add . && git -C "$REPO" -c user.email=p@fleet.invalid -c user.name=proof commit -q -m base
export FLEET_DIR=$D
"$WORK/old/fleet" init --repo "$REPO" --json >/dev/null
start "$WORK/old" old
A1=$("$WORK/old/fleet" agent register a1 --json | jq -r .token)
A2=$("$WORK/old/fleet" agent register a2 --json | jq -r .token)
FLEET_TOKEN=$A1 "$WORK/old/fleet" lease acquire --goal "old lease" --path a.py --json >/dev/null
"$WORK/old/fleet" events --json > "$WORK/ev-old.json"
"$WORK/old/fleet" board --json | jq -S '[.leases[]? | {agent, paths, state}]' > "$WORK/board-old.json"
N_OLD=$(jq length "$WORK/ev-old.json")
eq "every event the old fleetd wrote is version 1" "$(jq -c '[.[].schema_version] | unique' "$WORK/ev-old.json")" "[1]"
stop

step "2. this tree's fleetd replays the version 1 log and appends at version 2"
start "$WORK/new" new
"$WORK/new/fleet" board --json | jq -S '[.leases[]? | {agent, paths, state}]' > "$WORK/board-new.json"
cmp -s "$WORK/board-old.json" "$WORK/board-new.json" || { diff "$WORK/board-old.json" "$WORK/board-new.json"; fail "the board differs after the upgrade"; }
[ "$(jq length "$WORK/board-new.json")" -ge 1 ] || fail "the board is empty: nothing was compared"
ok "same board after the replay: $(jq -c . "$WORK/board-new.json")"
FLEET_TOKEN=$A2 "$WORK/new/fleet" lease acquire --goal "new lease" --path b.py --json >/dev/null
"$WORK/new/fleet" events --json > "$WORK/ev-new.json"
eq "the first $N_OLD events are untouched" "$(jq -c ".[:$N_OLD]" "$WORK/ev-new.json" | sha256sum | cut -c1-16)" "$(jq -c . "$WORK/ev-old.json" | sha256sum | cut -c1-16)"
eq "events appended by the new fleetd are version 2" "$(jq -c "[.[$N_OLD:][].schema_version] | unique" "$WORK/ev-new.json")" "[2]"
[ "$(jq length "$WORK/ev-new.json")" -gt "$N_OLD" ] || fail "the new fleetd appended nothing"
stop

step "3. the old fleetd refuses the upgraded log at start, naming the version"
set +e; timeout 20 "$WORK/old/fleetd" --dir "$D" > "$WORK/old-refusal.txt" 2>&1; rc=$?; set -e
[ "$rc" != 0 ] && [ "$rc" != 124 ] || { cat "$WORK/old-refusal.txt"; fail "the old fleetd ran on a version 2 log (exit $rc)"; }
grep -q "unknown schema version 2" "$WORK/old-refusal.txt" || { cat "$WORK/old-refusal.txt"; fail "the refusal does not name the version"; }
ok "exit $rc: $(grep -o 'event [0-9]*: unknown schema version 2' "$WORK/old-refusal.txt" | head -1)"
start "$WORK/new" new
N_NEW=$(jq length "$WORK/ev-new.json")  # a start appends its own event, so compare what was there before
eq "the refused start wrote nothing: the first $N_NEW events are untouched" "$("$WORK/new/fleet" events --json | jq -c ".[:$N_NEW]" | sha256sum | cut -c1-16)" "$(jq -c . "$WORK/ev-new.json" | sha256sum | cut -c1-16)"
eq "and the only event after them is this start's" "$("$WORK/new/fleet" events --json | jq -c "[.[$N_NEW:][].type]")" "$(jq -c "[.[$N_OLD].type]" "$WORK/ev-new.json")"
stop

printf '\n=== ALL ASSERTIONS PASSED\n'
