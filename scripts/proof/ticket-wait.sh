#!/usr/bin/env bash
# Proof of the long ticket wait: lease_acquire keeps its short wait (lease_wait), and an agent that chose to wait on its
# ticket waits in ONE lease_wait call of up to ticket_wait, which returns the moment the ticket is granted.
#
# Real fleetd and fleet binaries built from this tree, two real `fleet mcp` stdio servers (zero-token agents a and b,
# scripts/proof/ticket_wait.py), a stub verifier, no containers, on a copy of the real Rich checkout. The config has
# lease_ttl 20s, lease_wait 5s and ticket_wait 40s, so it runs in a few minutes. Asserts, on real output:
#   a. b's lease_acquire on a path a holds answers queued with a ticket after about 5 s, not more;
#   b. b's lease_wait then blocks, and when a releases 12 s later it returns the grant within a second, in ONE call;
#   c. with a holding, lease_wait returns "still queued" at about 40 s, not 5 s, and says how long the next call blocks;
#   e. that wait is two lease TTLs: the ticket did not lapse; fleetd's log shows it renewed during the call;
#   f. `fleet reload` changes ticket_wait live (40s -> 15s); a ticket_wait below lease_wait is refused, the running one stays;
#   d. lease_wait asking for 900 s is capped at the reloaded 15 s and the reply says so;
#   g. fleetd stopped (SIGTERM) and started while b waits: b's call ends at once with a clear, retryable answer naming
#      the ticket; the ticket is still on the board after the restart; a second lease_wait on it returns the grant.
# Any mismatch exits non-zero. Run through tools/capped.sh. Transcript: docs/proof/ticket-wait/
set -euo pipefail
echo 500 > /proc/self/oom_score_adj 2>/dev/null || true  # under memory pressure the kernel kills this proof, not a session

ROOT=$(cd "$(dirname "$0")/../.." && pwd)
OUT=$ROOT/docs/proof/ticket-wait
if [ -z "${FLEET_PROOF_INNER:-}" ]; then
	mkdir -p "$OUT"
	FLEET_PROOF_INNER=1 "$0" "$@" 2>&1 | tee "$OUT/transcript.txt"
	exit "${PIPESTATUS[0]}"
fi
cd "$ROOT"
W=$ROOT/.work/proof-ticket-wait/run
BIN=$W/bin
RICH=$W/rich
D=$RICH/.fleet
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
export XDG_STATE_HOME=$W/state  # workspaces are made here, not in the home directory
UPSTREAM=$ROOT/.work/rich-upstream
[ -d "$UPSTREAM/.git" ] || UPSTREAM=$(cd "$(git rev-parse --git-common-dir)/.." && pwd)/.work/rich-upstream
N=0
step() { printf '\n== %s\n' "$*"; }
ok() { N=$((N + 1)); printf '   ok: %s\n' "$*"; }
fail() {
	printf '\n   FAIL: %s\n' "$*" >&2
	[ -f "$W/fleetd.log" ] && { echo "   --- fleetd.log (tail)" >&2; tail -15 "$W/fleetd.log" | sed 's/^/   | /' >&2; }
	exit 1
}
SETUP_PID=""
trap '[ -n "$SETUP_PID" ] && kill -TERM "$SETUP_PID" 2>/dev/null || true' EXIT  # the driver stops the fleetd it starts

step "0. build both binaries from this tree; copy the real Rich checkout; fleet init with a stub verifier; agents a and b"
rm -rf "$W"
mkdir -p "$BIN"
go build -o "$BIN/" ./cmd/...
[ -d "$UPSTREAM/.git" ] || fail "no upstream Rich clone at $UPSTREAM"
cp -a "$UPSTREAM" "$RICH"
ok "Rich at $(git -C "$RICH" rev-parse --short=12 HEAD), binaries in $BIN"
"$BIN/fleet" init --repo "$RICH" >/dev/null
[ "$(jq -r .lease_wait "$D/config.json")" = "1m0s" ] || fail "fleet init must write lease_wait 1m0s"
[ "$(jq -r .ticket_wait "$D/config.json")" = "10m0s" ] || fail "fleet init must write ticket_wait 10m0s, got $(jq -r .ticket_wait "$D/config.json")"
ok "fleet init writes lease_wait 1m0s and ticket_wait 10m0s (this proof sets 5s and 40s)"
printf '#!/bin/sh\necho %s\n' "'{\"verdict\":\"pass\",\"reasons\":[]}'" >"$W/stub.sh"
chmod +x "$W/stub.sh"
# a short socket path: a worktree's .fleet can be past the 107 bytes a unix socket path may have
SOCK=/tmp/fleet-ticket-wait-$(id -u).sock
# It proves denials and waits on overlapping leases, so it runs with exclusive leases (fleet init writes shared since 0.1.0).
jq --arg s "$W/stub.sh" --arg v "$ROOT/verifier" --arg k "$SOCK" '.verifier_command=[$s] | .verifier_dir=$v | .verify_timeout="30s" | .socket_path=$k | .lease_mode="exclusive"' "$D/config.json" >"$W/cfg.json"
cp "$W/cfg.json" "$D/config.json"
export FLEET_DIR=$D
# Workspaces and agents need fleetd: start it for setup, the driver starts its own with the proof's waits.
"$BIN/fleetd" --dir "$D" >>"$W/fleetd.log" 2>&1 &
SETUP_PID=$!
for _ in $(seq 100); do "$BIN/fleet" status --json >/dev/null 2>&1 && break; sleep 0.1; done
"$BIN/fleet" status --json >/dev/null || fail "fleetd did not start"
for n in a b; do
	"$BIN/fleet" workspace create "$n" --json >"$W/ws-$n.json"
	"$BIN/fleet" agent setup "$n" --print-token --json >"$W/setup-$n.json"
	chmod 600 "$W/setup-$n.json"
	[ "$(jq -r '.token | length' "$W/setup-$n.json")" -ge 32 ] || fail "no token for $n"
done
ok "agents a and b registered, each with its own workspace"
# Claude Code's per-server "timeout" is a hard wall-clock limit per tool call (code.claude.com/docs/en/mcp, "Time limits
# on MCP tool calls"); the generated entry must outlast the longest ticket_wait fleetd takes (15m) plus the MCP slack.
T=$(jq -r '.mcpServers.fleet.timeout' "$(jq -r .path "$W/ws-a.json")/.git/fleet/mcp.json")
[ "$T" = 1200000 ] || fail "the generated MCP entry's timeout is $T, want 1200000 (20 min)"
ok "the MCP entry fleet agent setup wrote has timeout 1200000 ms (20 min): above the 15 min ticket_wait limit"
kill -TERM "$SETUP_PID"
wait "$SETUP_PID" || true
SETUP_PID=""

export FLEET=$BIN/fleet FLEETD=$BIN/fleetd PROOF_OUT=$OUT PROOF_WORK=$W
python3 -I "$ROOT/scripts/proof/ticket_wait.py" || fail "the driver failed (above)"
printf '\nall assertions passed: %d in this script, the driver'"'"'s count above\n' "$N"
