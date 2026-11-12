#!/usr/bin/env bash
# Proof for the shorter protocol (0.0.2): one fewer call to start a task, one call to land it, and a lease
# that denies with what the agent needs after a minute instead of blocking for ten.
#
# Real fleetd, real `fleet mcp` servers over stdio, the real verifier, on the pinned Rich trunk. Three
# zero-token fake agents (scripts/proof/mcp_turns.py): c on its own file with the first protocol's calls
# (the "before" count), and a and b on the same hub file, rich/console.py, with the new ones.
#
#   scripts/proof/mcp-turns.sh
#
# Asserts: b's first lease_acquire is denied inside the short wait (55-90 s) with a ticket, naming a, a's
# goal, the free time and a next step that offers lease_wait or lease_drop, not "call again"; lease_wait
# with 900 s returns at the configured minute and says it was capped; a look at the ticket while a is
# landing names a's job; a lands with three calls (lease_acquire, workspace_sync, land_submit); b, once a
# landed, with three (lease_wait returns the grant, workspace_sync, land_submit); c needed six. fleetd's own
# log shows the ticket served the instant a's landing released the paths. Trunk holds all three landings.
# Any mismatch exits non-zero.
# Transcript and calls: docs/proof/mcp-turns/
set -euo pipefail
echo 500 > /proc/self/oom_score_adj 2>/dev/null || true  # under memory pressure the kernel kills this proof, not a session

ROOT=$(cd "$(dirname "$0")/../.." && pwd)
export DOCKER_CONTEXT=${DOCKER_CONTEXT:-rootless}
PROOF_OUT=$ROOT/docs/proof/mcp-turns
if [ -z "${FLEET_PROOF_INNER:-}" ]; then
	mkdir -p "$PROOF_OUT"
	FLEET_PROOF_INNER=1 "$0" "$@" 2>&1 | tee "$PROOF_OUT/transcript.txt"
	exit "${PIPESTATUS[0]}"
fi

WORK=$ROOT/.work/proof-mcp-turns
RICH=$WORK/rich
D=$RICH/.fleet
TRUNK=$D/trunk.git
FLEET=$ROOT/bin/fleet
FLEETD=$ROOT/bin/fleetd
TASKS=$ROOT/bench/tasks
OUT=$WORK/out
WSROOT=${XDG_STATE_HOME:-$HOME/.local/state}/fleet-mcp-turns-proof/ws
TAG=${FLEET_VERIFIER_TAG:-dev}
LABEL=$(printf %s "$D" | sha256sum | cut -c1-12)
DPID=""

step() { printf '\n== %s\n' "$*"; }
ok() { printf '   ok: %s\n' "$*"; }
fail() {
	printf '\n   FAIL: %s\n' "$*" >&2
	[ -f "$WORK/fleetd.log" ] && { echo "--- fleetd.log (tail)" >&2; tail -15 "$WORK/fleetd.log" >&2; }
	exit 1
}
cleanup() {
	[ -n "$DPID" ] && kill "$DPID" 2>/dev/null || true
	local left
	left=$(docker ps -aq --filter "label=fleet.dir=$LABEL" 2>/dev/null || true)
	if [ -n "$left" ]; then docker rm -f $left >/dev/null 2>&1 || true; fi
}
trap cleanup EXIT
poll() { # poll DESC SECONDS JQ CMD...
	local desc=$1 secs=$2 filter=$3 i
	shift 3
	for ((i = 0; i < secs * 5; i++)); do
		"$@" 2>/dev/null | jq -e "$filter" >/dev/null && { ok "$desc"; return 0; }
		sleep 0.2
	done
	fail "timed out waiting for: $desc"
}

step "0. binaries, images, benchmark trunk, fleet init, fleetd"
command -v jq docker python3 >/dev/null || fail "needs jq, docker and python3"
make -C "$ROOT" --no-print-directory build
docker image inspect "fleet-verifier:$TAG" "fleet-verifier-deps:$TAG" >/dev/null || fail "build the verifier images: see verifier/README.md"
free -m | sed -n 1,2p
rm -rf "${WORK:?}" "${WSROOT:?}"
mkdir -p "$OUT" "$WSROOT"
BUILT=$("$TASKS/build_trunk.sh" "$ROOT/.work/rich-upstream" "$RICH" 2>/dev/null | tail -1)
[ "$BUILT" = "$(cat "$TASKS/TRUNK_SHA")" ] || fail "the benchmark trunk is not the pinned SHA"
ok "benchmark trunk at the pinned SHA ${BUILT:0:12}"
"$FLEET" init --repo "$RICH" --json >"$OUT/init.json"
export FLEET_DIR=$D
[ "$(jq -r .lease_wait "$D/config.json")" = "1m0s" ] || fail "a fresh config must default lease_wait to 1m0s, got $(jq -r .lease_wait "$D/config.json")"
ok "fleet init writes lease_wait 1m0s: the default wait is one minute"
[ "$(jq -r .ticket_wait "$D/config.json")" = "10m0s" ] || fail "a fresh config must default ticket_wait to 10m0s, got $(jq -r .ticket_wait "$D/config.json")"
ok "fleet init writes ticket_wait 10m0s; this proof pins it to 1m so b's capped ticket wait ends before a lands (scripts/proof/ticket-wait.sh proves the long one)"
# It proves denials and waits on overlapping leases, so it runs with exclusive leases (fleet init writes shared since 0.1.0).
jq --arg r "$WSROOT" '.workspace_root=$r | .ticket_wait="1m" | .lease_mode="exclusive"' "$D/config.json" >"$OUT/cfg.json" && cp "$OUT/cfg.json" "$D/config.json"
"$FLEETD" --dir "$D" 2>>"$WORK/fleetd.log" &
DPID=$!
poll "fleetd is up (pid $DPID)" 30 '.last_event_id > 0' "$FLEET" status --json

step "1. three workspaces and agents, all from the same trunk"
for name in a b c; do
	"$FLEET" workspace create "$name" --json >"$OUT/ws-$name.json"
	"$FLEET" agent setup "$name" --print-token --json >"$OUT/setup-$name.json"
	tok=$(jq -r .token "$OUT/setup-$name.json")
	[ "${#tok}" -ge 32 ] || fail "no token for $name"
	export "TOKEN_$name=$tok"
	jq 'del(.token) | del(.env.FLEET_TOKEN)' "$OUT/setup-$name.json" >"$OUT/setup-$name.safe.json"
	rm -f "${OUT:?}/setup-${name:?}.json"
done
ok "agents a, b, c registered"

step "2. the agents' tool calls, through the real MCP server"
export FLEET FLEETD TRUNK PROOF_OUT PROOF_WORK=$WORK
python3 -I "$ROOT/scripts/proof/mcp_turns.py"

step "3. fleetd's own log agrees"
"$FLEET" events --json >"$OUT/ev.json"
python3 - "$OUT/ev.json" <<'PY' || fail "fleetd's log does not show b's ticket being served"
import json, sys
ev = json.load(open(sys.argv[1]))
mine = [e for e in ev if e["actor"] == "b"]
started = [e for e in mine if e["type"] == "wait_started"]
assert len(started) == 1 and started[0]["payload"]["ticket"] == 1, started
renewed = [e for e in mine if e["type"] == "lease_renewed" and e["payload"].get("ticket") == 1]
assert len(renewed) >= 2, f"the ticket was renewed by b's waits only {len(renewed)} time(s)"
ended = [e for e in ev if e["type"] == "wait_ended" and e["payload"]["reason"] == "granted"]
assert len(ended) == 1, ended
grants = [e for e in ev if e["type"] == "lease_granted" and e["payload"].get("ticket") == 1]
assert len(grants) == 1 and grants[0]["actor"] == "fleetd", grants
released = [e for e in ev if e["type"] == "lease_released" and e["payload"]["lease_id"] == "L2"]
assert len(released) == 1, released
# the holder's landing released L2, and fleetd served b's ticket in that same instant, before b asked again
assert released[0]["created_at"] == ended[0]["created_at"] == grants[0]["created_at"], (released[0]["created_at"], ended[0]["created_at"], grants[0]["created_at"])
print(f"      wait_started ticket 1 {started[0]['created_at']}; renewed by waits {len(renewed)}x;")
print(f"      a's lease released, wait_ended(granted) and lease_granted(ticket 1) all at {grants[0]['created_at']}")
PY
ok "fleetd's log: one ticket, renewed while b waited, served by fleetd the instant a's landing released the paths"
jq -r '[.[] | select(.type=="job_landed")] | length' "$OUT/ev.json" | { read -r n; [ "$n" = 3 ] || fail "job_landed events: $n, want 3"; ok "three job_landed events"; }

step "4. no token in the saved outputs"
if grep -rlE "$(printf '%s|' "${TOKEN_a}" "${TOKEN_b}" "${TOKEN_c}" | sed 's/|$//')" "$PROOF_OUT"; then fail "a token appears in the outputs"; fi
ok "none of the three agent tokens is in $PROOF_OUT"
echo
echo "PASS: mcp-turns"
