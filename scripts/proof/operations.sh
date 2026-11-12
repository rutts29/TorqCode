#!/usr/bin/env bash
# Proof that the operations findings E1 and E4 of the adversarial review are closed on the REAL
# fleetd and fleet binaries built from this tree (reviews/adversarial-v0.0.1/E-operations.md A1, B1-B4;
# verdict.md rows E1, E4). One fleetd on a fresh copy of Rich (.work/rich-upstream, never modified),
# real workspaces and agents made with `fleet workspace create` and `fleet agent setup`, the real hook
# (`fleet hook pre-tool-use`) and MCP server (`fleet mcp`). The verifier is a stub (verifier_command):
# no item here is about verification, and the stub can hold a job in `verifying` (while $S/hold exists)
# so a landing is in flight when the proof needs one. Every landing goes through the real lander:
# check, squash-rebase, the CAS on trunk.git.
#   1 hook and MCP bounded retry   2 drain   3 config reload   4 lease eviction
#   5 token revocation and expiry  6 gc      7 observability   8 kill -9 and replay
# Run: scripts/proof/operations.sh      Transcript: docs/proof/operations/transcript.txt
set -euo pipefail
echo 500 > /proc/self/oom_score_adj 2>/dev/null || true  # under memory pressure the kernel kills this proof, not a session

ROOT=$(cd "$(dirname "$0")/../.." && pwd)
OUT=$ROOT/docs/proof/operations
if [ -z "${FLEET_PROOF_INNER:-}" ]; then
	mkdir -p "$OUT"
	FLEET_PROOF_INNER=1 "$0" "$@" 2>&1 | tee "$OUT/transcript.txt"
	exit "${PIPESTATUS[0]}"
fi
cd "$ROOT"
# A worktree has no .work of its own: use the main checkout's Rich clone.
UPSTREAM=${RICH_UPSTREAM:-$ROOT/.work/rich-upstream}
[ -d "$UPSTREAM/.git" ] || UPSTREAM=$(cd "$(git rev-parse --git-common-dir)/.." && pwd)/.work/rich-upstream
W=$ROOT/.work/proof-ops
BIN=$W/bin
FLEET=$BIN/fleet
FLEETD=$BIN/fleetd
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
unset FLEET_TOKEN FLEET_TOKEN_FILE FLEET_DAEMON_RETRY
T_START=$(date +%s)
RETRY=8 # config daemon_retry for this proof, in seconds

step() { printf '\n== %s\n' "$*"; }
ok() { printf '   ok: %s\n' "$*"; }
note() { printf '   %s\n' "$*"; }
fail() {
	printf '   FAIL: %s\n' "$*" >&2
	[ -f "$S/fleetd.log" ] && { echo "   --- fleetd.log (tail)" >&2; tail -15 "$S/fleetd.log" | sed 's/^/   | /' >&2; }
	exit 1
}
eq() { [ "$2" = "$3" ] || fail "$1: got '$2', want '$3'"; ok "$1 (${2:0:90})"; }
has() { grep -qF -- "$3" <<<"$2" || fail "$1: '$3' not in: ${2:0:600}"; ok "$1"; }
jqok() { jq -e "$2" <<<"$3" >/dev/null || fail "$1 [jq: $2] on: ${3:0:600}"; ok "$1"; }
gitc() { git -c user.name=t -c user.email=t@fleet.invalid "$@"; }

# api METHOD PATH [-t TOKEN] [-d BODY] [-m MAXTIME]: prints "CODE BODY"; headers go to $S/headers.
api() {
	local m=$1 p=$2
	shift 2
	local args=(-s -o "$S/body" -D "$S/headers" -w '%{http_code}' --unix-socket "$SOCK" -X "$m")
	while [ $# -gt 0 ]; do
		case $1 in
		-t) [ -n "$2" ] && args+=(-H "Authorization: Bearer $2") ;;
		-d) args+=(-H 'Content-Type: application/json' -d "$2") ;;
		-m) args+=(--max-time "$2") ;;
		esac
		shift 2
	done
	: >"$S/body"
	local code
	code=$(curl "${args[@]}" "http://x$p" || true)
	echo "$code $(cat "$S/body")"
}
code() { echo "${1%% *}"; }
body() { echo "${1#* }"; }
H() { cat "$D/human.token"; } # the human's token; never printed
hfleet() { env -u FLEET_TOKEN FLEET_DIR="$D" "$FLEET" "$@"; } # the human, on the host
events() { body "$(api GET "/v1/events?limit=10000" -t "$(H)")"; }
lastev() { events | jq -c "[.[] | select(.type == \"$1\")] | last"; }
board() { body "$(api GET /v1/board -t "$(H)")"; }
health() { body "$(api GET /v1/health)"; }
acquire() { # acquire TOKEN PATH -> lease id
	local r
	r=$(api POST /v1/leases -t "$1" -d "{\"goal\":\"ops proof\",\"paths\":[\"$2\"]}")
	[ "$(code "$r")" = 200 ] || fail "acquire $2: $r"
	body "$r" | jq -r .lease.id
}
change() { # change AGENT FILE: from trunk's tip, edit and commit FILE in AGENT's workspace; prints the commit
	local ws=${WS[$1]}
	git -C "$ws" fetch -q trunk main && git -C "$ws" reset -q --hard FETCH_HEAD
	echo "# ops proof $(date +%s%N)" >>"$ws/$2"
	gitc -C "$ws" add "$2" && gitc -C "$ws" commit -qm "ops proof: $2" && git -C "$ws" rev-parse HEAD
}
submit() { # submit AGENT LEASE: prints "CODE BODY"
	api POST /v1/land -t "${TOK[$1]}" -d "{\"lease_id\":\"$2\",\"workspace_name\":\"$1\",\"candidate\":\"$(git -C "${WS[$1]}" rev-parse HEAD)\"}"
}
submitj() { # submitj AGENT LEASE: submit, require 202, print the job id
	local r
	r=$(submit "$1" "$2")
	[ "$(code "$r")" = 202 ] || fail "submit $1 $2: $r"
	body "$r" | jq -r .job.id
}
job() { body "$(api GET "/v1/land/$1" -t "$(H)")" | jq -c .job; }
until_state() { # until_state JOB STATE [SECS]
	local j i
	for ((i = 0; i < ${3:-30} * 10; i++)); do
		j=$(job "$1")
		[ "$(jq -r .state <<<"$j")" = "$2" ] && { ok "$1 is $2"; return 0; }
		sleep 0.1
	done
	fail "$1 did not reach $2: $j"
}
hook() { # hook AGENT TOOL [FILE]: runs the real hook as Claude Code would; sets HOOK_RC, HOOK_OUT, HOOK_ERR, HOOK_S
	local in t0
	if [ -n "${3:-}" ]; then
		in="{\"tool_name\":\"$2\",\"cwd\":\"${WS[$1]}\",\"tool_input\":{\"file_path\":\"${WS[$1]}/$3\"}}"
	else
		in="{\"tool_name\":\"$2\",\"cwd\":\"${WS[$1]}\",\"tool_input\":{}}"
	fi
	t0=$(date +%s.%N)
	set +e
	HOOK_OUT=$(env FLEET_DIR="$D" FLEET_TOKEN="${TOK[$1]}" FLEET_WORKSPACE_DIR="${WS[$1]}" "$FLEET" hook pre-tool-use <<<"$in" 2>"$S/hook.err")
	HOOK_RC=$?
	set -e
	HOOK_ERR=$(cat "$S/hook.err")
	HOOK_S=$(echo "$(date +%s.%N) - $t0" | bc)
}

DPID=""
start() {
	"$FLEETD" --dir "$D" >>"$S/fleetd.log" 2>&1 &
	DPID=$!
	local i
	for ((i = 0; i < 100; i++)); do
		[ -S "$SOCK" ] && [ -f "$D/human.token" ] && [ "$(code "$(api GET /v1/health)")" = 200 ] && return 0
		sleep 0.1
	done
	fail "fleetd did not start"
}
stop() { [ -n "$DPID" ] && { kill -TERM "$DPID" 2>/dev/null || true; wait "$DPID" 2>/dev/null || true; }; DPID=""; }
crash() { kill -9 "$DPID" 2>/dev/null || true; wait "$DPID" 2>/dev/null || true; DPID=""; }
cleanup() {
	stop
	rm -f "${S:-/nonexistent}/hold"
	[ -n "${MCP_PID:-}" ] && kill "$MCP_PID" 2>/dev/null || true
}
trap cleanup EXIT

########################################################################################################
step "0. build both binaries from this tree; a fresh copy of Rich; fleet init; agents and workspaces"
rm -rf "$W"
mkdir -p "$BIN"
go build -o "$BIN/" ./cmd/fleet ./cmd/fleetd
ok "built $(cd "$BIN" && sha256sum fleet fleetd | awk '{printf "%s %s  ", $2, substr($1,1,12)}')"
S=$W/s
RICH=$S/rich
mkdir -p "$S"
git clone -q --no-hardlinks "$UPSTREAM" "$RICH"
gitc -C "$RICH" checkout -q -B main
eq "the upstream clone is untouched (no fleet remote)" "$(git -C "$UPSTREAM" remote | grep -c fleet || true)" "0"
"$FLEET" init --repo "$RICH" >/dev/null
D=$RICH/.fleet SOCK=$RICH/.fleet/fleetd.sock TRUNK=$RICH/.fleet/trunk.git
cat >"$S/stub.sh" <<EOF
#!/bin/sh
# The stub verifier: holds while $S/hold exists, then passes.
echo "\$FLEET_JOB \$FLEET_ATTEMPT" >>"$S/verifier-calls.txt"
while [ -f "$S/hold" ]; do sleep 0.2; done
echo '{"verdict":"pass","reasons":[]}'
EOF
chmod +x "$S/stub.sh"
python3 - "$D/config.json" "$S/stub.sh" "$ROOT/verifier" "$RETRY" "$S/ws" <<'PY'
import json, sys
p, stub, vdir, retry, wsroot = sys.argv[1:]
c = json.load(open(p))
c.update({"verifier_command": [stub], "verify_timeout": "5m", "verifier_dir": vdir, "lease_wait": "5m", "daemon_retry": retry + "s",
          "workspace_root": wsroot, "lease_mode": "exclusive"})  # it proves waits on a held lease: exclusive (init writes shared since 0.1.0)
json.dump(c, open(p, "w"), indent=1)
PY
ok "config: stub verifier, lease_wait 5m, daemon_retry ${RETRY}s"
start
ok "fleetd up on $SOCK (pid $DPID)"
declare -A TOK WS
setup_agent() { # setup_agent NAME [--ttl D]
	local name=$1
	shift
	(cd "$RICH" && hfleet workspace create "$name" --agent "$name" --json >"$S/ws-$name.json")
	WS[$name]=$(jq -r .path "$S/ws-$name.json")
	(cd "$RICH" && hfleet agent setup "$name" --json --print-token "$@" >"$S/setup-$name.json")
	TOK[$name]=$(jq -r .token "$S/setup-$name.json")
	rm -f "$S/setup-$name.json"
	[ "${#TOK[$name]}" -ge 32 ] || fail "no token for $name"
}
for a in alice bob dave erin frank; do setup_agent "$a"; done
ok "agents set up with real workspaces: ${!TOK[*]}"

########################################################################################################
step "1. E1: the hook and the MCP server wait for a fleetd that is down, within a bound, then fail closed"
hook alice Bash
eq "fleetd up: a Bash call passes the hook" "$HOOK_RC" 0
note "(a) clean stop: the socket is removed (ENOENT); fleetd comes back 3 s later, inside the ${RETRY} s bound"
stop
[ ! -e "$SOCK" ] || fail "the socket is still there after a clean stop"
ok "socket gone"
( sleep 3; "$FLEETD" --dir "$D" >>"$S/fleetd.log" 2>&1 & echo $! >"$S/restarted.pid" ) &
hook alice Edit rich/table.py
DPID=$(cat "$S/restarted.pid")
note "hook: exit $HOOK_RC after ${HOOK_S} s; stderr: $(head -c 300 <<<"$HOOK_ERR")"
eq "the hook answered once fleetd was back (exit 0)" "$HOOK_RC" 0
[ "$(echo "$HOOK_S >= 3" | bc)" = 1 ] && [ "$(echo "$HOOK_S < $RETRY" | bc)" = 1 ] || fail "hook took $HOOK_S s, want 3..$RETRY"
ok "it waited ${HOOK_S} s: from the stop until fleetd answered"
has "it said why it was slow, on stderr" "$HOOK_ERR" "fleet: waiting for fleetd"
jqok "and the edit itself got fleetd's real decision (deny: no lease on rich/table.py)" '.hookSpecificOutput.permissionDecision == "deny"' "$HOOK_OUT"
note "(b) kill -9: a stale socket file stays (ECONNREFUSED); fleetd does not come back"
crash
[ -S "$SOCK" ] || fail "no stale socket after kill -9"
ok "stale socket present"
hook alice Bash
note "hook: exit $HOOK_RC after ${HOOK_S} s; stderr: $(tail -c 400 <<<"$HOOK_ERR")"
eq "the hook fails closed (exit 2: Claude Code blocks the call)" "$HOOK_RC" 2
[ "$(echo "$HOOK_S >= $RETRY" | bc)" = 1 ] && [ "$(echo "$HOOK_S < $RETRY + 5" | bc)" = 1 ] || fail "hook gave up after $HOOK_S s, want about $RETRY"
ok "only after the bound (${HOOK_S} s)"
has "the reason names the daemon being down" "$HOOK_ERR" "fleetd is down: nothing answered on $SOCK for ${RETRY}"
has "and the cause" "$HOOK_ERR" "connection refused"
note "(c) the MCP server: a tools/call made while fleetd is down is answered once it is back"
coproc MCP { cd "${WS[alice]}" && exec env FLEET_DIR="$D" FLEET_TOKEN="${TOK[alice]}" FLEET_WORKSPACE=alice "$FLEET" mcp 2>"$S/mcp.err"; }
MCP_PID=$MCP_PID
echo '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"ops-proof","version":"0"}}}' >&"${MCP[1]}"
read -r -t 10 line <&"${MCP[0]}" || fail "no initialize reply"
echo '{"jsonrpc":"2.0","method":"notifications/initialized"}' >&"${MCP[1]}"
echo '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"board_intents","arguments":{}}}' >&"${MCP[1]}"
sleep 3
start
read -r -t 20 line <&"${MCP[0]}" || fail "no tools/call reply"
jqok "board_intents answered after fleetd came back, not an error" '.id == 2 and (.result.isError | not) and (.result.content[0].text | fromjson | has("intents"))' "$line"
has "the MCP server logged its wait on stderr" "$(cat "$S/mcp.err")" "fleet: waiting for fleetd"
kill "$MCP_PID" 2>/dev/null || true
MCP_PID=""

########################################################################################################
step "2. E1: drain. The landing in flight finishes, new submits are refused, leases keep working; a restart ends it"
touch "$S/hold"
LA=$(acquire "${TOK[alice]}" rich/table.py)
change alice rich/table.py >/dev/null
r=$(submit alice "$LA")
eq "alice submits under $LA" "$(code "$r")" 202
J1=$(body "$r" | jq -r .job.id)
until_state "$J1" verifying
out=$(hfleet drain)
note "fleet drain: $out"
has "drain names the job that finishes first" "$out" "draining: 1 job(s) in the lane finish first (head $J1 is verifying)"
jqok "health says draining" '.draining == true and .lane == 1' "$(health)"
LB=$(acquire "${TOK[bob]}" rich/text.py)
change bob rich/text.py >/dev/null
r=$(submit bob "$LB")
eq "a new land_submit while draining is refused" "$(code "$r")" 503
has "with the reason and what to do" "$(body "$r")" "draining for a restart"
has "retry after the restart" "$(body "$r")" "retry land_submit after fleetd restarts"
jqok "bob's lease is still active (the refused submit froze nothing)" ".leases | map(select(.id == \"$LB\" and .status == \"active\")) | length == 1" "$(board)"
eq "bob's calls still renew (activity)" "$(code "$(api POST /v1/activity -t "${TOK[bob]}")")" 200
LB2=$(acquire "${TOK[bob]}" rich/box.py)
eq "and release works while draining" "$(code "$(api POST "/v1/leases/$LB2/release" -t "${TOK[bob]}")")" 200
hfleet drain --wait --timeout 60s >"$S/drain-wait.out" 2>&1 &
DW=$!
sleep 1
kill -0 "$DW" 2>/dev/null || fail "drain --wait returned while $J1 was still verifying: $(cat "$S/drain-wait.out")"
ok "drain --wait is waiting on $J1"
rm -f "$S/hold"
wait "$DW" || fail "drain --wait failed: $(cat "$S/drain-wait.out")"
has "drain --wait returned when the lane emptied" "$(cat "$S/drain-wait.out")" "the lane is empty; restart fleetd now"
eq "the in-flight landing finished" "$(job "$J1" | jq -r .state)" landed
jqok "the drain is an event in the log, by the human" '.actor == "human"' "$(lastev queue_drain_started)"
stop
start
jqok "after the restart: not draining" '.draining == false' "$(health)"
jqok "the start ended it, on record, by fleetd" '.actor == "fleetd"' "$(lastev queue_drain_ended)"
out=$(hfleet drain)
has "a second drain" "$out" "draining: the lane is empty"
out=$(hfleet drain --off)
has "fleet drain --off ends it without a restart" "$out" "not draining: fleetd takes new landings"
jqok "queue_drain_ended by the human" '.actor == "human"' "$(lastev queue_drain_ended)"
r=$(submit bob "$LB")
eq "bob's refused landing is accepted after the drain ended" "$(code "$r")" 202
until_state "$(body "$r" | jq -r .job.id)" landed

########################################################################################################
step "3. E1: config reload. SIGHUP changes the lease wait cap, visible in the next denial; unsafe settings wait for a restart"
eq "lease_wait before" "$(body "$(api GET /v1/status -t "$(H)")" | jq -r .lease_wait)" "5m0s"
python3 - "$D/config.json" <<'PY'
import json, sys
c = json.load(open(sys.argv[1])); c.update({"lease_wait": "3s", "verify_cpus": "3", "log_level": "debug"}); json.dump(c, open(sys.argv[1], "w"), indent=1)
PY
PID_BEFORE=$DPID
kill -HUP "$DPID"
for ((i = 0; i < 50; i++)); do grep -q 'msg="config reloaded"' "$S/fleetd.log" && break; sleep 0.1; done
line=$(grep 'msg="config reloaded"' "$S/fleetd.log" | tail -1)
note "fleetd.log: $line"
has "the reload is logged with what changed" "$line" "lease_wait: 5m -> 3s"
has "the log level changed live" "$line" "log_level:  -> debug"
has "verify_cpus is reported as needing a restart, and left alone" "$line" "needs_restart=\"[verify_cpus: 2 -> 3]\""
kill -0 "$PID_BEFORE" || fail "SIGHUP stopped fleetd"
eq "SIGHUP did not stop fleetd (same pid, answering)" "$(health | jq -r .ok)" true
eq "status serves the new cap" "$(body "$(api GET /v1/status -t "$(H)")" | jq -r .lease_wait)" "3s"
LD=$(acquire "${TOK[dave]}" rich/console.py)
t0=$(date +%s.%N)
r=$(api POST /v1/leases -t "${TOK[erin]}" -d '{"goal":"ops proof","paths":["rich/console.py"],"wait":"60s"}')
dt=$(echo "$(date +%s.%N) - $t0" | bc)
note "erin asked to wait 60 s for rich/console.py (held by dave, $LD): HTTP $(code "$r") after $dt s"
eq "the next denial came at the new cap" "$(code "$r")" 409
[ "$(echo "$dt >= 3 && $dt < 6" | bc)" = 1 ] || fail "erin waited $dt s, want the 3 s cap"
ok "blocked $dt s: the reloaded 3 s cap, not 5 min and not the 60 s asked"
jqok "it names the holder and keeps erin's place" ".denial.reason == \"queued\" and .denial.blockers[0].lease_id == \"$LD\"" "$(body "$r")"
python3 - "$D/config.json" <<'PY'
import json, sys
c = json.load(open(sys.argv[1])); c.update({"lease_wait": "5m", "log_level": "info"}); json.dump(c, open(sys.argv[1], "w"), indent=1)
PY
out=$(hfleet reload)
note "fleet reload: $(tr '\n' ' ' <<<"$out")"
has "fleet reload (human token) applies the same way" "$out" "lease_wait: 3s -> 5m"
eq "agents cannot reload" "$(code "$(api POST /v1/reload -t "${TOK[dave]}")")" 403

########################################################################################################
step "4. E4: lease eviction. Recorded with the reason; the holder is told; the epoch moves; a late landing is refused"
LE=$(acquire "${TOK[alice]}" rich/style.py)
EPOCH_LE=$(board | jq -r ".leases[] | select(.id == \"$LE\") | .epoch")
change alice rich/style.py >/dev/null
out=$(hfleet lease evict "$LE" --reason "alice is looping on rich/style.py")
note "fleet lease evict: $out"
EPOCH_NOW=$(sed -n 's/.*(epoch now \([0-9]*\)).*/\1/p' <<<"$out")
[ -n "$EPOCH_NOW" ] && [ "$EPOCH_NOW" -gt "$EPOCH_LE" ] || fail "the epoch did not move: $EPOCH_LE -> $EPOCH_NOW"
ok "the fencing epoch moved: $EPOCH_LE -> $EPOCH_NOW"
jqok "lease_evicted is in the log, by the human, with the reason" ".actor == \"human\" and .payload.lease_id == \"$LE\" and .payload.evicted.reason == \"alice is looping on rich/style.py\"" "$(lastev lease_evicted)"
jqok "the lease is off the board" ".leases | map(select(.id == \"$LE\")) | length == 0" "$(board)"
hook alice Edit rich/style.py
reason=$(jq -r .hookSpecificOutput.permissionDecisionReason <<<"$HOOK_OUT")
note "hook deny reason: ${reason:0:240}"
has "alice's next call (the edit hook) is told who evicted it and why" "$reason" "your lease $LE on rich/style.py was evicted by the human"
has "with the reason" "$reason" "alice is looping on rich/style.py"
api GET /v1/board -t "${TOK[alice]}" >/dev/null
has "every reply to alice carries the notice (X-Fleet-Warning)" "$(grep -i '^x-fleet-warning' "$S/headers")" "\"id\":\"$LE\""
r=$(submit alice "$LE")
eq "a late landing under the evicted lease is refused" "$(code "$r")" 409
jqok "naming the eviction" '.denial.reason == "evicted" and .denial.evicted.by == "human"' "$(body "$r")"
touch "$S/hold"
LF=$(acquire "${TOK[alice]}" rich/panel.py)
change alice rich/panel.py >/dev/null
J3=$(submitj alice "$LF")
until_state "$J3" verifying
r=$(api POST "/v1/leases/$LF/evict" -t "$(H)" -d '{"reason":"try a frozen one"}')
eq "a frozen lease is not evicted" "$(code "$r")" 409
has "the refusal names its job in the lane" "$(body "$r")" "landing lane as job $J3"
rm -f "$S/hold"
until_state "$J3" landed
eq "agents cannot evict" "$(code "$(api POST "/v1/leases/$LD/evict" -t "${TOK[alice]}" -d '{"reason":"x"}')")" 403

########################################################################################################
step "5. E4: token revocation and expiry. Refused by name; the agent's leases run out by TTL, its queued jobs stay"
touch "$S/hold"
LP=$(acquire "${TOK[bob]}" rich/pretty.py)
change bob rich/pretty.py >/dev/null
JB=$(submitj bob "$LP")
until_state "$JB" verifying
LQ=$(acquire "${TOK[bob]}" rich/emoji.py)
out=$(hfleet agent revoke bob)
note "fleet agent revoke bob: $(tr '\n' ' ' <<<"$out")"
has "revoke reports bob's active lease left to its TTL" "$out" "$LQ (until"
has "and bob's queued job staying in the lane" "$out" "its queued jobs stay in the lane: $JB"
r=$(api GET /v1/board -t "${TOK[bob]}")
eq "bob's token is refused" "$(code "$r")" 401
has "by name: revoked" "$(body "$r")" "the token of agent bob was revoked by the human"
hook bob Bash
eq "the hook fails closed for bob (exit 2)" "$HOOK_RC" 2
has "saying it was revoked" "$HOOK_ERR" "bob was revoked"
jqok "bob's active lease stays live until its TTL (documented choice)" ".leases | map(select(.id == \"$LQ\" and .status == \"active\")) | length == 1" "$(board)"
rm -f "$S/hold"
until_state "$JB" landed
eq "bob's job, queued before the revoke, landed: its commit was fleetd's already" "$(git --git-dir "$TRUNK" rev-parse refs/heads/main)" "$(job "$JB" | jq -r .new)"
jqok "agent_revoked is in the log, by the human" '.actor == "human"' "$(lastev agent_revoked)"
setup_agent carol --ttl 6s
eq "carol, set up with --ttl 6s, works at first" "$(code "$(api GET /v1/board -t "${TOK[carol]}")")" 200
jqok "her registration carries the expiry" '.payload.agent == "carol" and .payload.expires_at != null' "$(lastev agent_registered)"
sleep 6.5
r=$(api GET /v1/board -t "${TOK[carol]}")
eq "after 6 s carol's token is refused" "$(code "$r")" 401
has "by name: expired" "$(body "$r")" "the token of agent carol expired at"
eq "agents cannot revoke" "$(code "$(api POST /v1/agents/dave/revoke -t "${TOK[erin]}")")" 403

########################################################################################################
step "6. E4: fleet gc. Dry run, then apply; nothing a queued or running job references is touched"
touch "$S/hold"
LG=$(acquire "${TOK[dave]}" rich/progress.py)
change dave rich/progress.py >/dev/null
JG=$(submitj dave "$LG")
until_state "$JG" verifying
JGJ=$(job "$JG")
BASE=$(jq -r .base <<<"$JGJ") REB=$(jq -r .rebased <<<"$JGJ")
note "$JG is verifying: base ${BASE:0:12}, rebased ${REB:0:12}, refs $(git --git-dir "$TRUNK" for-each-ref --format='%(refname)' "refs/fleet/*/$JG" | tr '\n' ' ')"
mkdir -p "$D/cache/baseline" "$D/cache/baseline-pending" "$D/cache/deps"
for f in "$BASE" "$REB" 1111111111111111111111111111111111111111; do echo '{}' >"$D/cache/baseline/$f.json"; done
echo '{}' >"$D/cache/baseline/2222222222222222222222222222222222222222.json.tmp"
echo '{}' >"$D/cache/baseline-pending/3333333333333333333333333333333333333333.json"
echo '{}' >"$D/cache/baseline-pending/$REB.json"
for k in oldkey0000000000 newkey0000000000 building-x; do mkdir -p "$D/cache/deps/$k" && head -c 100000 /dev/zero >"$D/cache/deps/$k/lib.so"; done
touch -d '30 days ago' "$D/cache/deps/oldkey0000000000" "$D/cache/deps/building-x"
REFS_BEFORE=$(git --git-dir "$TRUNK" for-each-ref --format='%(refname)' refs/fleet/ | sort)
NTERM=$(grep -cv "/$JG\$" <<<"$REFS_BEFORE" || true)
note "planted: baselines for $JG's base and rebased commits, an orphan, a .tmp, two pending; deps: one 30 days old, one new, one half-built"
dry=$(hfleet gc --json)
note "fleet gc (dry run): $(jq -c '{refs: (.refs|length), refs_kept, baselines, baselines_kept, deps_skipped}' <<<"$dry")"
jqok "the dry run lists the $NTERM refs of landed or rejected jobs, not $JG's" "(.refs | length) == $NTERM and (.refs | map(test(\"/$JG\$\")) | any | not) and (.refs_kept | length) == 2" "$dry"
jqok "it lists the orphan baselines, not those of $JG's commits, and never a .tmp" ".baselines == [\"1111111111111111111111111111111111111111\", \"3333333333333333333333333333333333333333\"]" "$dry"
jqok "dependency caches are skipped while $JG is in the lane" '.deps_skipped | test("1 job\\(s\\) in the lane")' "$dry"
eq "the dry run deleted nothing" "$(git --git-dir "$TRUNK" for-each-ref --format='%(refname)' refs/fleet/ | sort | md5sum)" "$(md5sum <<<"$REFS_BEFORE")"
[ -f "$D/cache/baseline/1111111111111111111111111111111111111111.json" ] || fail "the dry run deleted a baseline"
out=$(hfleet gc --apply)
note "fleet gc --apply: $(tr '\n' ' ' <<<"$out")"
eq "after apply only $JG's refs are left" "$(git --git-dir "$TRUNK" for-each-ref --format='%(refname)' refs/fleet/ | sort | tr '\n' ' ')" "refs/fleet/cand/$JG refs/fleet/rebased/$JG "
for f in "baseline/$BASE.json" "baseline/$REB.json" "baseline-pending/$REB.json" "baseline/2222222222222222222222222222222222222222.json.tmp" deps/oldkey0000000000 deps/newkey0000000000 deps/building-x; do
	[ -e "$D/cache/$f" ] || fail "gc removed $f"
done
ok "kept: $JG's base and rebased baselines (both dirs), the .tmp, every dependency cache"
for f in baseline/1111111111111111111111111111111111111111.json baseline-pending/3333333333333333333333333333333333333333.json; do
	[ ! -e "$D/cache/$f" ] || fail "gc kept the orphan $f"
done
ok "removed: the orphan baselines"
eq "no trash left behind" "$(find "$D/cache" -maxdepth 1 -name 'gc-*' | wc -l)" 0
eq "$JG is still verifying, untouched" "$(job "$JG" | jq -r .state)" verifying
rm -f "$S/hold"
until_state "$JG" landed
out=$(hfleet gc --apply --deps-age 24h --json)
note "fleet gc --apply --deps-age 24h, lane empty: $(jq -c '{refs, deps, deps_kept, deps_bytes}' <<<"$out")"
jqok "with the lane empty, the 30-day-old cache goes; the new one and the half-built one stay" '.deps == ["oldkey0000000000"] and .deps_kept == ["newkey0000000000"] and .deps_bytes == 100000' "$out"
[ ! -e "$D/cache/deps/oldkey0000000000" ] && [ -e "$D/cache/deps/newkey0000000000" ] && [ -e "$D/cache/deps/building-x" ] || fail "deps on disk do not match the report"
ok "on disk too"
jqok "now that $JG landed, its refs go" "(.refs | sort) == [\"refs/fleet/cand/$JG\", \"refs/fleet/rebased/$JG\"]" "$out"
eq "trunk is intact (git fsck)" "$(git --git-dir "$TRUNK" fsck --no-dangling 2>&1 | wc -l)" 0
eq "agents cannot gc" "$(code "$(api POST /v1/gc -t "${TOK[dave]}")")" 403

########################################################################################################
step "7. E4: observability. Health with no token; the agent on every request log line; wait start times on the board"
h=$(health)
note "GET /v1/health (no token): $h"
jqok "health: ok, last event id, lane, draining" '.ok == true and .last_event_id > 0 and (.lane | type) == "number" and .draining == false' "$h"
for a in alice bob dave erin; do grep -qF "$a" <<<"$h" && fail "health leaks agent $a"; done
ok "and no agent names"
api GET /v1/status -t "${TOK[dave]}" >/dev/null
line=$(grep 'msg=request' "$S/fleetd.log" | grep 'path=/v1/status' | grep 'agent=dave' | tail -1)
[ -n "$line" ] || fail "no request line with agent=dave"
note "fleetd.log: $line"
ok "the request line carries the agent"
grep 'msg=request' "$S/fleetd.log" | grep 'path=/v1/board' | grep -q 'agent=human' || fail "no request line with agent=human"
ok "and the human's calls say agent=human"
SINCE=$(board | jq -r '.waits[] | select(.agent == "erin") | .since')
[ -n "$SINCE" ] && [ "$SINCE" != null ] || fail "erin's ticket has no start time"
ok "erin's ticket on the board started at $SINCE"
out=$(hfleet board)
has "fleet board shows how long erin has waited" "$(grep erin <<<"$out")" "since "

########################################################################################################
step "8. kill -9 in the middle: drain on, a landing in flight, an evicted lease, a revoked token, a waiting ticket"
touch "$S/hold"
LK=$(acquire "${TOK[frank]}" rich/columns.py)
change frank rich/columns.py >/dev/null
JK=$(submitj frank "$LK")
until_state "$JK" verifying
LX=$(acquire "${TOK[frank]}" rich/align.py)
hfleet lease evict "$LX" --reason "before the crash" >/dev/null
hfleet drain >/dev/null
jqok "draining, $JK in flight" ".draining == true and .head == \"$JK\"" "$(health)"
BOARD_BEFORE=$(board | jq -S .)
api GET /v1/board -t "${TOK[frank]}" >/dev/null
has "frank is told of the eviction before the crash" "$(grep -i '^x-fleet-warning' "$S/headers")" "before the crash"
crash
ok "kill -9 fleetd"
start
BOARD_AFTER=$(board | jq -S .)
eq "the board replays identical (leases, tickets, wait start times)" "$(md5sum <<<"$BOARD_AFTER")" "$(md5sum <<<"$BOARD_BEFORE")"
jqok "erin's ticket kept its start time" ".waits[] | select(.agent == \"erin\") | .since == \"$SINCE\"" "$BOARD_AFTER"
api GET /v1/board -t "${TOK[frank]}" >/dev/null
has "frank is still told of the eviction after the replay" "$(grep -i '^x-fleet-warning' "$S/headers")" "before the crash"
r=$(api POST /v1/leases -t "${TOK[frank]}" -d '{"goal":"ops proof","paths":["rich/bar.py"]}')
eq "frank's next call is an acquire, granted" "$(code "$r")" 200
has "and that very reply still carries the notice (read before the grant)" "$(grep -i '^x-fleet-warning' "$S/headers")" "before the crash"
api GET /v1/board -t "${TOK[frank]}" >/dev/null
eq "once a granted reply has told frank, later replies do not repeat it" "$(grep -ci '^x-fleet-warning' "$S/headers" || true)" 0
r=$(api GET /v1/board -t "${TOK[bob]}")
eq "bob's revoked token is still refused" "$(code "$r")" 401
has "by name" "$(body "$r")" "bob was revoked"
jqok "the restart ended the drain, on record" '.draining == false' "$(health)"
jqok "queue_drain_ended by fleetd" '.actor == "fleetd"' "$(lastev queue_drain_ended)"
rm -f "$S/hold"
until_state "$JK" landed 60
eq "trunk's tip is $JK's commit" "$(git --git-dir "$TRUNK" rev-parse refs/heads/main)" "$(job "$JK" | jq -r .new)"

step "summary"
note "runtime: $(($(date +%s) - T_START)) s; verifier: stub (verifier_command), $(wc -l <"$S/verifier-calls.txt") verification(s)"
stop
rm -rf "$W"
echo "ALL ASSERTIONS PASSED"
