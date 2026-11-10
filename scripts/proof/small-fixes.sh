#!/usr/bin/env bash
# Proof of the small fixes (items 2 to 5), on the REAL fleetd and fleet binaries built from this tree, against a
# copy of the real Rich checkout (.work/rich-upstream, never modified):
#   2. a landing step that fails and is retried leaves ONE job_step_failing and ONE job_step_recovered in the log
#      (the ref is locked with a real lock file under trunk.git for ~12 s: three retries, one event);
#   3. an idempotency key is bound to the request body: same body replays, another body under the same key is a 409;
#   4. `fleet agent command` prints the environment, the MCP server entry and the optional hook entry, and forces
#      no permission mode, tool list or strict MCP config; --headless-example prints a labelled `claude -p` line;
#   5. `fleet agent setup` writes the token to a mode-600 file and prints its path (--print-token keeps the old
#      output); `fleet land status` says "no landings yet" on an empty lane.
# Every claim is an assertion on real output; the script exits non-zero at the first that fails and ends with an
# explicit all-assertions-passed line. Items 1, 6 and 7 have their own transcripts in docs/proof/small-fixes/.
# Run: scripts/proof/small-fixes.sh     Transcript: docs/proof/small-fixes/transcript.txt
set -euo pipefail
echo 500 > /proc/self/oom_score_adj 2>/dev/null || true  # under memory pressure the kernel kills this proof, not a session

ROOT=$(cd "$(dirname "$0")/../.." && pwd)
OUT=$ROOT/docs/proof/small-fixes
if [ -z "${FLEET_PROOF_INNER:-}" ]; then
	mkdir -p "$OUT"
	FLEET_PROOF_INNER=1 "$0" "$@" 2>&1 | tee "$OUT/transcript.txt"
	exit "${PIPESTATUS[0]}"
fi
cd "$ROOT"
W=$ROOT/.work/proof-small/run
BIN=$W/bin
FLEET=$BIN/fleet
FLEETD=$BIN/fleetd
RICH=$W/rich
D=$RICH/.fleet
SOCK=$D/fleetd.sock
TRUNK=$D/trunk.git
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
export XDG_STATE_HOME=$W/state  # workspaces are made here, not in the home directory
# the upstream Rich clone: this tree's .work, or the primary checkout's when this is a git worktree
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
eq() { [ "$2" = "$3" ] || fail "$1: got '$2', want '$3'"; ok "$1 (${2:0:80})"; }
has() { grep -qF -- "$2" <<<"$3" || fail "$1: lacks '$2' in: ${3:0:600}"; ok "$1"; }
lacks() { ! grep -qF -- "$2" <<<"$3" || fail "$1: has '$2' in: ${3:0:600}"; ok "$1"; }
jqok() { jq -e "$2" >/dev/null <<<"$3" || fail "$1 [jq: $2] on: ${3:0:500}"; ok "$1"; }
gitc() { git -c user.name=t -c user.email=t@fleet.invalid "$@"; }

# api METHOD PATH [-t TOKEN] [-k KEY] [-d BODY]: prints "CODE BODY" (raw curl on the socket)
api() {
	local m=$1 p=$2
	shift 2
	local args=(-s -o "$W/body" -w '%{http_code}' --unix-socket "$SOCK" -X "$m")
	while [ $# -gt 0 ]; do
		case $1 in
		-t) args+=(-H "Authorization: Bearer $2") ;;
		-k) args+=(-H "Idempotency-Key: $2") ;;
		-d) args+=(-H 'Content-Type: application/json' -d "$2") ;;
		esac
		shift 2
	done
	: >"$W/body"
	local code
	code=$(curl "${args[@]}" "http://x$p" || true)
	echo "$code $(cat "$W/body")"
}
code() { echo "${1%% *}"; }
body() { echo "${1#* }"; }
H() { cat "$D/human.token"; }
events() { body "$(api GET "/v1/events?limit=10000" -t "$(H)")"; }
count_events() { events | jq --arg t "$1" '[.[] | select(.type == $t)] | length'; }

DPID=""
trap '[ -n "$DPID" ] && kill -TERM "$DPID" 2>/dev/null || true' EXIT

step "0. build both binaries from this tree; copy the real Rich checkout; fleet init with a stub verifier"
rm -rf "$W"
mkdir -p "$BIN"
go build -o "$BIN/" ./cmd/...
[ -d "$UPSTREAM/.git" ] || fail "no upstream Rich clone at $UPSTREAM"
cp -a "$UPSTREAM" "$RICH"
HEAD=$(git -C "$RICH" rev-parse HEAD)
ok "Rich at ${HEAD:0:12}, binaries in $BIN"
"$FLEET" init --repo "$RICH" >/dev/null
cat >"$W/stub.sh" <<STUB
#!/bin/sh
echo '{"verdict":"pass","reasons":[]}'
STUB
chmod +x "$W/stub.sh"
python3 - "$D/config.json" "$W/stub.sh" "$ROOT/verifier" <<'PY'
import json, sys
p, stub, vdir = sys.argv[1:]
c = json.load(open(p))
c.update({"verifier_command": [stub], "allow_path_landing": True, "verify_timeout": "30s", "verifier_dir": vdir, "lease_wait": "1m"})
json.dump(c, open(p, "w"), indent=1)
PY
export FLEET_DIR=$D
"$FLEETD" --dir "$D" >>"$W/fleetd.log" 2>&1 &
DPID=$!
for _ in $(seq 100); do
	[ -S "$SOCK" ] && [ -f "$D/human.token" ] && [ "$(code "$(api GET /v1/status -t "$(H)")")" = 200 ] && break
	sleep 0.1
done
[ "$(code "$(api GET /v1/status -t "$(H)")")" = 200 ] || fail "fleetd did not start"
ok "fleetd up (pid $DPID)"

########################################################################################################
step "5b. fleet land status on a lane that never had a job"
printf '   before: only a header (nothing for an empty lane)\n'
out=$("$FLEET" land status)
echo "   | $out"
eq "an empty lane says so" "$out" "no landings yet"
eq "--json still lists no jobs" "$("$FLEET" land status --json | jq -c '.jobs')" "[]"

########################################################################################################
step "5a. fleet agent setup: the token goes to a mode-600 file, the path is printed, the token is not"
"$FLEET" workspace create alice --json >"$W/ws-alice.json"
WSA=$(jq -r .path "$W/ws-alice.json")
out=$("$FLEET" agent setup alice)
echo "$out" | sed 's/^/   | /'
TOKFILE=$WSA/.git/fleet/token
[ -f "$TOKFILE" ] || fail "no token file at $TOKFILE"
eq "the token file is mode 600" "$(stat -c %a "$TOKFILE")" 600
ALICE=$(tr -d '\n' <"$TOKFILE")
[ ${#ALICE} -ge 32 ] || fail "the token file does not hold a token"
ok "the token file holds a ${#ALICE}-character token (not shown)"
has "setup prints the path" "$TOKFILE" "$out"
lacks "setup does not print the token" "$ALICE" "$out"
lacks "setup does not print an export of the token" "export FLEET_TOKEN=" "$out"
eq "the token in the file is alice's: it reads the board" "$(code "$(api GET /v1/board -t "$ALICE")")" 200
mcpjson=$(cat "$WSA/.git/fleet/mcp.json")
has "the generated MCP entry points at the token file" "$TOKFILE" "$mcpjson"
lacks "the token is not in the generated MCP config" "$ALICE" "$mcpjson"
lacks "the token is not in the generated hook settings" "$ALICE" "$(cat "$WSA/.git/fleet/settings.json")"
"$FLEET" workspace create bob --json >"$W/ws-bob.json"
printf '   before (v0.0.x): setup printed `export FLEET_TOKEN=<token>   (shown once; kept nowhere)`; --print-token keeps exactly that\n'
out=$("$FLEET" agent setup bob --print-token)
echo "$out" | sed 's/^/   | /' | sed -E 's/(FLEET_TOKEN=)[A-Z2-7]+/\1<masked>/'
has "--print-token prints the export line" "export FLEET_TOKEN=" "$out"
BOBTOK=$(grep -oP 'FLEET_TOKEN=\K[A-Z2-7]+' <<<"$out" | head -1)
[ ${#BOBTOK} -ge 32 ] || fail "--print-token printed no token"
eq "--print-token writes no token file" "$([ -e "$(jq -r .path "$W/ws-bob.json")/.git/fleet/token" ] && echo exists || echo none)" none
eq "bob's printed token is accepted" "$(code "$(api GET /v1/board -t "$BOBTOK")")" 200
out=$("$FLEET" agent setup carol --workspace bob --print-token --json)
jqok "--print-token --json keeps .token and .env.FLEET_TOKEN (what the proof scripts parse)" '(.token | length) >= 32 and (.env.FLEET_TOKEN | length) >= 32 and .flags[0] == "--settings" and (.flags | index("dontAsk") | not)' "$out"
out=$("$FLEET" agent setup dave --workspace bob --json)
jqok "default --json has .token_file and no .token" '.token_file != null and .token == null and (.env | has("FLEET_TOKEN") | not) and (.env.FLEET_TOKEN_FILE == .token_file)' "$out"

########################################################################################################
step "4. fleet agent command: environment, MCP server entry, optional hook entry; no mode, no tool list"
printf '   before (v0.0.x): one line, `claude -p ... --permission-mode dontAsk --allowedTools "Read Edit ..." --settings ... --mcp-config ... --strict-mcp-config`, no FLEET_WORKSPACE\n'
cmd=$("$FLEET" agent command alice)
echo "$cmd" | sed 's/^/   | /'
for want in "FLEET_DIR=$D" "FLEET_WORKSPACE=alice" "FLEET_WORKSPACE_DIR=$WSA" "FLEET_TOKEN_FILE=$TOKFILE"; do
	has "prints $want" "$want" "$cmd"
done
has "names the socket fleetd listens on" "$SOCK" "$cmd"
has "prints the MCP server entry (path and content)" "\"mcpServers\"" "$cmd"
has "prints the MCP config path to hand to a client" "$WSA/.git/fleet/mcp.json" "$cmd"
has "prints the hook entry as optional" "Hook entry, optional" "$cmd"
has "the hook entry is the PreToolUse hook" "PreToolUse" "$cmd"
for forced in "dontAsk" "--permission-mode" "--allowedTools" "--strict-mcp-config" "claude -p" "--output-format"; do
	lacks "forces no $forced" "$forced" "$cmd"
done
lacks "never prints the token" "$ALICE" "$cmd"
ex=$("$FLEET" agent command alice --headless-example)
echo "$ex" | sed 's/^/   | /'
has "--headless-example prints a labelled example line" "# Example only (headless" "$ex"
eq "...a comment and one line, so a script can run it" "$(wc -l <<<"$ex")" 2
lacks "...and not the session text" "MCP server entry" "$ex"
has "the example is a claude -p line with the workspace env" "claude -p" "$ex"
has "the example carries FLEET_WORKSPACE" "FLEET_WORKSPACE=alice" "$ex"
for forced in "dontAsk" "--permission-mode" "--allowedTools" "--strict-mcp-config"; do
	lacks "even the example forces no $forced" "$forced" "$ex"
done
cj=$("$FLEET" agent command alice --json)
jqok "--json: workspace env, token file and the two generated files" '.env.FLEET_WORKSPACE == "alice" and (.env.FLEET_TOKEN_FILE | endswith("/token")) and (.files.mcp_config | endswith("mcp.json")) and (.files.settings | endswith("settings.json"))' "$cj"
# the printed MCP entry works: run the MCP server exactly as the generated config says, over stdio
envs=$(jq -r '.mcpServers.fleet.env | to_entries[] | "\(.key)=\(.value)"' "$WSA/.git/fleet/mcp.json")
mcpbin=$(jq -r '.mcpServers.fleet.command' "$WSA/.git/fleet/mcp.json")
resp=$( (printf '%s\n' '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"proof","version":"0"}}}' \
	'{"jsonrpc":"2.0","method":"notifications/initialized"}' \
	'{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"board_intents","arguments":{}}}'; sleep 3) |
	(cd "$WSA" && env -i PATH="$PATH" $envs "$mcpbin" mcp) | jq -c 'select(.id == 2)')
jqok "the MCP server started from the printed entry answers board_intents as alice (token read from the file)" '.result.isError != true and (.result.content | length) > 0' "$resp"

########################################################################################################
step "3. an idempotency key is bound to the request body"
printf '   before: same key, another body: replayed the first answer (B5 bound the key to agent and command only)\n'
r=$(api POST /v1/leases -t "$ALICE" -k body-bound -d '{"goal":"g","paths":["rich/emoji.py"]}')
eq "first request under key body-bound" "$(code "$r")" 200
L=$(body "$r" | jq -r .lease.id)
r=$(api POST /v1/leases -t "$ALICE" -k body-bound -d '{ "paths": ["rich/emoji.py"],   "goal": "g" }')
jqok "the same body (spaced and reordered) replays the same lease" ".replayed == true and .lease.id == \"$L\"" "$(body "$r")"
r=$(api POST /v1/leases -t "$ALICE" -k body-bound -d '{"goal":"g","paths":["rich/emoji.py"],"wait":"3s"}')
jqok "a different wait is still the same request (a retried cut wait)" ".replayed == true and .lease.id == \"$L\"" "$(body "$r")"
n0=$(count_events lease_granted)
r=$(api POST /v1/leases -t "$ALICE" -k body-bound -d '{"goal":"g","paths":["rich/color.py"]}')
echo "   another body, same key: $(code "$r") $(body "$r")"
eq "another body under the same key is a 409" "$(code "$r")" 409
has "and the error says why" "different request body" "$(body "$r")"
eq "and nothing ran: no new grant" "$(count_events lease_granted)" "$n0"
eq "the lease on rich/color.py was not granted" "$(body "$(api GET /v1/board -t "$(H)")" | jq '[.leases[] | select(.paths | index("rich/color.py"))] | length')" 0
r=$(api POST /v1/leases -t "$ALICE" -k body-bound-2 -d '{"goal":"g","paths":["rich/color.py"]}')
eq "a new key is a new request" "$(code "$r")" 200
eq "'~' is not allowed in a client key" "$(code "$(api POST /v1/leases -t "$ALICE" -k 'a~b' -d '{"goal":"g","paths":["rich/x.py"]}')")" 400
eq "agent bound still holds (another agent, same key and body: 422)" "$(code "$(api POST /v1/leases -t "$BOBTOK" -k body-bound -d '{"goal":"g","paths":["rich/emoji.py"]}')")" 422
# (the Go client's own retry, one key and one body twice over a real socket, is TestClientRetryReplays in internal/api)
api POST "/v1/leases/$L/release" -t "$ALICE" >/dev/null

########################################################################################################
step "2. a retried landing step is on record once when it first fails and once when it recovers"
printf '   before: the lander logged to stderr and retried every 5 s; nothing reached the event log\n'
# alice's lease, a real commit in a clone of trunk, and a real lock file on trunk main: git update-ref fails the way a
# stuck lock or a full disk does, and works again when the lock goes.
r=$(api POST /v1/leases -t "$ALICE" -d '{"goal":"retry proof","paths":["README.md"]}')
L2=$(body "$r" | jq -r .lease.id)
WSC=$W/ws-land
git clone -q "$TRUNK" "$WSC"
echo "retry proof line" >>"$WSC/README.md"
gitc -C "$WSC" commit -qam "retry proof"
SHA=$(git -C "$WSC" rev-parse HEAD)
touch "$TRUNK/refs/heads/main.lock"
ok "trunk's main is locked ($TRUNK/refs/heads/main.lock)"
r=$(api POST /v1/land -t "$ALICE" -d "{\"lease_id\":\"$L2\",\"workspace\":\"$WSC\",\"candidate\":\"$SHA\"}")
JOB=$(body "$r" | jq -r .job.id)
ok "submitted $JOB"
for _ in $(seq 100); do [ "$(count_events job_step_failing)" = 1 ] && break; sleep 0.1; done
eq "the first failure is one event" "$(count_events job_step_failing)" 1
fev=$(events | jq -c '[.[] | select(.type == "job_step_failing")][0].payload')
echo "   | $fev" | cut -c1-300
jqok "carrying the job, the step and the error text" ".job == \"$JOB\" and .step == \"landing\" and (.error | contains(\"main.lock\"))" "$fev"
st=$(body "$(api GET "/v1/land/$JOB" -t "$(H)")")
jqok "the job in the board shows the failing step" '.job.failing.step == "landing" and .job.state == "landing"' "$st"
has "fleet land status shows it to a person" "failed and is being retried" "$("$FLEET" land status)"
for _ in $(seq 150); do [ "$(grep -c 'landing step failed; will retry' "$W/fleetd.log")" -ge 3 ] && break; sleep 0.1; done
tries=$(grep -c 'landing step failed; will retry' "$W/fleetd.log")
[ "$tries" -ge 3 ] || fail "only $tries retries happened"
ok "the lander has failed and retried $tries times (see fleetd.log)"
eq "...and the log still holds ONE job_step_failing" "$(count_events job_step_failing)" 1
eq "...and no recovery yet" "$(count_events job_step_recovered)" 0
rm -f "$TRUNK/refs/heads/main.lock"
ok "the lock is gone"
for _ in $(seq 200); do
	[ "$(body "$(api GET "/v1/land/$JOB" -t "$(H)")" | jq -r .job.state)" = landed ] && [ "$(count_events job_step_recovered)" = 1 ] && break
	sleep 0.1
done
final=$(body "$(api GET "/v1/land/$JOB" -t "$(H)")")
jqok "the job landed" '.job.state == "landed" and .job.failing == null' "$final"
eq "ONE job_step_recovered" "$(count_events job_step_recovered)" 1
eq "still ONE job_step_failing" "$(count_events job_step_failing)" 1
order=$(events | jq -r '[.[] | select(.type | IN("job_step_failing","job_landing","job_landed","job_step_recovered")) | .type] | join(" ")')
eq "order: failing, landing (already logged), landed, then recovered" "$order" "job_landing job_step_failing job_landed job_step_recovered"
jqok "the recovery names the job and the step" ".job == \"$JOB\" and .step == \"landing\"" "$(events | jq -c '[.[] | select(.type == "job_step_recovered")][0].payload')"
eq "trunk main is the landed commit" "$(git --git-dir "$TRUNK" rev-parse refs/heads/main)" "$(jq -r .job.new <<<"$final")"
# the log replays to the same state after a restart (the new events are in the version 2 line of schemaVersion)
kill -TERM "$DPID"; wait "$DPID" 2>/dev/null || true
"$FLEETD" --dir "$D" >>"$W/fleetd.log" 2>&1 &
DPID=$!
for _ in $(seq 100); do [ "$(code "$(api GET /v1/status -t "$(H)")")" = 200 ] && break; sleep 0.1; done
eq "after a restart the replay agrees: job landed, no failing step" "$(body "$(api GET "/v1/land/$JOB" -t "$(H)")" | jq -c '[.job.state, .job.failing]')" '["landed",null]'
eq "schema version of the new events is 2 (not bumped)" "$(events | jq -r '[.[] | select(.type | startswith("job_step_")) | .schema_version] | unique | join(",")')" 2

printf '\n== all %d assertions passed (items 2, 3, 4, 5)\n' "$N"
