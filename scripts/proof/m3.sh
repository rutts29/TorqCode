#!/usr/bin/env bash
# Milestone 3 proof: real Claude Code agents use fleet through the MCP tools and
# the edit hook, with the real fleetd and verifier container on the benchmark
# trunk. Steps that need only the CLI's plumbing run it against a local API stub
# for zero tokens; steps about what a model does use real sessions. Every claim is
# an assertion on real output. Transcript: docs/proof/m3-transcript.txt
set -euo pipefail
echo 500 > /proc/self/oom_score_adj 2>/dev/null || true  # under memory pressure the kernel kills this proof, not a session

ROOT=$(cd "$(dirname "$0")/../.." && pwd)
WORK=$ROOT/.work/proof-m3
AGENT_LOGS=$ROOT/docs/proof/m3-agent-logs
TOKENS=$WORK/tokens.txt
if [ -z "${FLEET_PROOF_INNER:-}" ]; then
	mkdir -p "$ROOT/docs/proof"
	rc=0
	FLEET_PROOF_INNER=1 "$0" "$@" 2>&1 | tee "$ROOT/docs/proof/m3-transcript.txt" || rc=$?
	# The last word on tokens: nothing saved under docs/proof may hold one.
	if [ -s "$TOKENS" ] && grep -rlF -f "$TOKENS" "$ROOT/docs/proof/m3-transcript.txt" "$AGENT_LOGS" 2>/dev/null; then
		echo "FAIL: an agent token is in a saved file (above)" >&2
		rc=1
	fi
	if grep -rl 'sk-ant-' "$ROOT/docs/proof/m3-transcript.txt" "$AGENT_LOGS" 2>/dev/null; then
		echo "FAIL: a login token is in a saved file (above)" >&2
		rc=1
	fi
	rm -f "${TOKENS:?}"
	exit "$rc"
fi

RICH=$WORK/rich
D=$RICH/.fleet
TRUNK=$D/trunk.git
FLEET=$ROOT/bin/fleet
FLEETD=$ROOT/bin/fleetd
TASKS=$ROOT/bench/tasks
export LOGQ=$ROOT/scripts/proof/m3_logs.py
STUB=$ROOT/scripts/proof/m3_stub_api.py
OUT=$WORK/out
LOGS=$WORK/logs
# Workspaces sit outside this repository: under it, an agent would also load
# this repo's own CLAUDE.md from the parent directories.
WSROOT=${XDG_STATE_HOME:-$HOME/.local/state}/fleet-m3-proof/ws
TAG=${FLEET_VERIFIER_TAG:-dev}
LABEL=$(printf %s "$D" | sha256sum | cut -c1-12)
MODEL=claude-sonnet-5-5
DISALLOWED="WebFetch WebSearch RemoteTrigger Workflow Agent EnterWorktree ExitWorktree CronCreate CronDelete CronList ScheduleWakeup"
SESSIONS=0
DPID=""
declare -A TOK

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
eq() { [ "$2" = "$3" ] || fail "$1: got '$2', want '$3'"; ok "$1 (${2:0:60})"; }
check() { # check DESC JQ FILE
	jq -e "$2" "$3" >/dev/null || { jq -c . "$3" | cut -c1-1500; fail "$1 [jq: $2]"; }
	ok "$1"
}
tip() { git --git-dir "$TRUNK" rev-parse refs/heads/main; }
events() { "$FLEET" events --json >"$OUT/ev.json"; }
as() { local who=$1; shift; env FLEET_TOKEN="${TOK[$who]}" "$FLEET" "$@"; }
poll() { # poll DESC SECONDS JQ CMD...
	local desc=$1 secs=$2 filter=$3 i
	shift 3
	for ((i = 0; i < secs * 5; i++)); do
		"$@" 2>/dev/null | jq -e "$filter" >/dev/null && { ok "$desc"; return 0; }
		sleep 0.2
	done
	fail "timed out waiting for: $desc"
}
start_daemon() {
	"$FLEETD" --dir "$D" 2>>"$WORK/fleetd.log" &
	DPID=$!
	poll "fleetd is up (pid $DPID)" 30 '.last_event_id > 0' "$FLEET" status --json
}
stop_daemon() {
	kill -TERM "$DPID"
	wait "$DPID" 2>/dev/null || true
	DPID=""
}
# setup_agent NAME [--with-venv]: a workspace, and an agent set up in it. The
# token is printed once by setup; it lives in this process and in $TOKENS.
setup_agent() {
	local name=$1
	shift
	"$FLEET" workspace create "$name" "$@" --json >"$OUT/ws-$name.json"
	"$FLEET" agent setup "$name" --print-token --json >"$OUT/setup-$name.json"
	TOK[$name]=$(jq -r .token "$OUT/setup-$name.json")
	[ "${#TOK[$name]}" -ge 32 ] || fail "no token for $name"
	printf '%s\n' "${TOK[$name]}" >>"$TOKENS"
	jq 'del(.token) | del(.env.FLEET_TOKEN)' "$OUT/setup-$name.json" >"$OUT/setup-$name.safe.json"
	rm -f "${OUT:?}/setup-${name:?}.json"
}
ws() { jq -r .workspace "$OUT/setup-$1.safe.json"; }
# session_env NAME: the session's whole environment, nothing inherited from this
# shell. A session started inside another Claude Code session would otherwise
# pick up that session's CLAUDE_* variables.
session_env() {
	local name=$1 path=$PATH venv
	venv=$(jq -r '.venv_bin // ""' "$OUT/setup-$name.safe.json")
	if [ -n "$venv" ]; then path=$venv:$PATH; fi
	printf '%s\n' "HOME=$HOME" "PATH=$path" "TERM=dumb" "USER=${USER:-dev}" "LANG=C.UTF-8" \
		"FLEET_TOKEN=${TOK[$name]}" "CLAUDE_CODE_DISABLE_AUTO_MEMORY=1"
	jq -r '.env | to_entries[] | select(.key != "FLEET_TOKEN") | "\(.key)=\(.value)"' "$OUT/setup-$name.safe.json"
}
# claude_args NAME PROMPT MAX_TURNS: the flags fleet generated, plus this run's own.
claude_args() {
	local name=$1 prompt=$2 turns=$3
	local -a flags
	mapfile -t flags < <(jq -r '(.flags + .headless_flags)[]' "$OUT/setup-$name.safe.json")
	CARGS=(-p "$prompt" --model "$MODEL" --effort medium --max-turns "$turns" --disallowedTools "$DISALLOWED"
		--output-format stream-json --verbose --include-hook-events --no-session-persistence
		--setting-sources project,local "${flags[@]}")
}
# stub_session NAME SCRIPT PORT: the real CLI, scripted turns, no tokens.
stub_session() {
	local name=$1 script=$2 port=$3 w stub env_file
	w=$(ws "$name")
	sed "s#@WS@#$w#g" "$script" >"$OUT/$name.script.json"
	: >"$OUT/$name.req.jsonl"
	python3 "$STUB" "$port" "$OUT/$name.script.json" "$OUT/$name.req.jsonl" &
	stub=$!
	sleep 0.5
	mapfile -t env_file < <(session_env "$name")
	claude_args "$name" "scripted" 30
	(cd "$w" && env -i "${env_file[@]}" ANTHROPIC_BASE_URL="http://127.0.0.1:$port" ANTHROPIC_API_KEY=stub-key CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1 \
		timeout 120 claude "${CARGS[@]}" </dev/null >"$OUT/$name.stream.jsonl" 2>"$OUT/$name.err") || { kill "$stub"; cat "$OUT/$name.err"; fail "scripted session $name"; }
	kill "$stub"
	wait "$stub" 2>/dev/null || true
}
usage() { "$ROOT/tools/claude-usage.sh" 2>/dev/null || echo "usage endpoint unavailable"; }
# real_session NAME PROMPT_FILE MAX_TURNS SECONDS: one real agent, foreground.
# Its stream-json goes to $LOGS/NAME.jsonl with arrival times beside it.
real_session() {
	local name=$1 prompt=$2 turns=$3 secs=$4 w rc env_file
	w=$(ws "$name")
	mapfile -t env_file < <(session_env "$name")
	claude_args "$name" "$(cat "$prompt")" "$turns"
	set +e
	(cd "$w" && env -i "${env_file[@]}" timeout "$secs" claude "${CARGS[@]}" </dev/null 2>"$LOGS/$name.err") | python3 "$LOGQ" stamp "$LOGS/$name.jsonl"
	rc=${PIPESTATUS[0]}
	set -e
	save_log "$name"
	return "$rc"
}
# save_log NAME: copy a log to docs/proof only after checking it holds no token.
save_log() {
	local name=$1
	if grep -qF -f "$TOKENS" "$LOGS/$name.jsonl" || grep -q 'sk-ant-' "$LOGS/$name.jsonl"; then
		python3 - "$LOGS/$name.jsonl" "$TOKENS" <<-'PY'
			import re, sys
			path, tokens = sys.argv[1:]
			text = open(path).read()
			for t in open(tokens).read().split():
			    text = text.replace(t, "[REDACTED-FLEET-TOKEN]")
			open(path, "w").write(re.sub(r"sk-ant-[A-Za-z0-9_-]+", "[REDACTED]", text))
		PY
		ok "$name: redacted a token its session printed"
	fi
	cp "$LOGS/$name.jsonl" "$LOGS/$name.jsonl.times" "$AGENT_LOGS/"
}
gate() { # exit 1 means over the gate; anything else is the endpoint, which rate-limits (and other sessions on this login use it too), so ask again
	local i rc
	for ((i = 0; i < 12; i++)); do
		set +e
		"$ROOT/tools/claude-usage.sh" --gate 90 >"$OUT/gate.txt" 2>&1
		rc=$?
		set -e
		case $rc in
		0)
			printf '   usage: %s\n' "$(cat "$OUT/gate.txt")"
			return 0
			;;
		1) fail "the 5-hour window is at or above the gate; stopping before a real session: $(cat "$OUT/gate.txt")" ;;
		*) sleep 60 ;;
		esac
	done
	fail "could not read the usage endpoint for 12 minutes; not starting a session blind"
}
# init_ok NAME: the fleet server connected, its tools are present, nothing else came along.
init_ok() {
	python3 "$LOGQ" init "$LOGS/$1.jsonl" >"$OUT/$1.init.json"
	check "$1: only the fleet server, connected, all 10 tools present, dontAsk" \
		'(.mcp_servers | map(select(.name=="fleet" and .status=="connected")) | length == 1) and (.mcp_servers | length == 1) and ([.tools[] | select(startswith("mcp__fleet__")) | sub("^mcp__fleet__"; "")] | sort == ["board_intents","land_submit","land_wait","lease_acquire","lease_drop","lease_extend","lease_release","lease_wait","trunk_digest","workspace_sync"]) and .permissionMode=="dontAsk"' "$OUT/$1.init.json"
}
calls() { python3 "$LOGQ" calls "$LOGS/$1.jsonl" >"$OUT/$1.calls.json"; }
landed_job() { # landed_job AGENT -> the agent's landed job, as JSON
	"$FLEET" land status --json | jq -c --arg a "$1" '[.jobs[] | select(.agent==$a and .state=="landed")] | last'
}
# hidden_ok TASK SHA: the task's hidden tests pass on that trunk commit, run as validate.sh runs them.
hidden_ok() {
	local id=$1 sha=$2 t=$WORK/hidden-$1 file py=$ROOT/.work/tasks/venv/bin/python rc
	rm -rf "${t:?}"
	git clone -q --no-checkout "$TRUNK" "$t"
	git -C "$t" checkout -q "$sha"
	git -C "$t" apply "$TASKS/$id/hidden_tests.patch"
	file=$(jq -r .hidden_tests.file "$TASKS/$id/task.json")
	set +e
	(cd "$t" && env -u COLUMNS -u LINES -u FORCE_COLOR -u NO_COLOR -u TTY_COMPATIBLE -u TTY_INTERACTIVE TERM=unknown PYTHONDONTWRITEBYTECODE=1 \
		"$py" -m pytest -p no:cacheprovider --color=no -q "$file" </dev/null >"$t.log" 2>&1)
	rc=$?
	set -e
	[ "$rc" = 0 ] || { tail -30 "$t.log"; fail "$id: hidden tests failed on $sha"; }
	ok "$id: hidden tests pass on trunk ${sha:0:12}: $(tail -1 "$t.log")"
}

step "0. binaries, verifier image, benchmark trunk, fleet init, fleetd"
command -v jq docker python3 claude >/dev/null || fail "needs jq, docker, python3 and claude"
make -C "$ROOT" --no-print-directory build
docker build -q -t "fleet-verifier:$TAG" "$ROOT/verifier" >/dev/null
docker build -q --target deps -t "fleet-verifier-deps:$TAG" "$ROOT/verifier" >/dev/null
[ -x "$ROOT/.work/tasks/venv/bin/python" ] || fail ".work/tasks/venv is missing (needed to run hidden tests)"
rm -rf "${WORK:?}" "${WSROOT:?}" "${AGENT_LOGS:?}"
mkdir -p "$OUT" "$LOGS" "$AGENT_LOGS" "$WSROOT"
: >"$TOKENS"
chmod 600 "$TOKENS"
BUILT=$("$TASKS/build_trunk.sh" "$ROOT/.work/rich-upstream" "$RICH" 2>/dev/null | tail -1)
eq "benchmark trunk builds to the pinned SHA" "$BUILT" "$(cat "$TASKS/TRUNK_SHA")"
"$FLEET" init --repo "$RICH" --json >"$OUT/init.json"
export FLEET_DIR=$D
jq --arg r "$WSROOT" '.workspace_root=$r' "$D/config.json" >"$OUT/cfg.json" && cp "$OUT/cfg.json" "$D/config.json"
start_daemon
claude --version
printf '   usage at the start: %s\n' "$(usage)"
uptime

step "1a. the handshake, scripted over a pipe, no tokens"
setup_agent wire
jq -e '(.flags | length) == 4 and (.flags | index("--settings")) and (.flags | index("--mcp-config")) and (.headless_flags | index("dontAsk"))' "$OUT/setup-wire.safe.json" >/dev/null || fail "generated flags: fleet's own are the two files; the mode and tool list are apart"
jq -c .flags "$OUT/setup-wire.safe.json"
if grep -qF "${TOK[wire]}" "$OUT/setup-wire.safe.json"; then fail "the token is in the printed command"; fi
W=$(ws wire)
if grep -rqF "${TOK[wire]}" "$W/.git/fleet" "$W/CLAUDE.local.md"; then fail "the token was written into the workspace"; fi
eq "the generated files are not visible to git" "$(git -C "$W" status --porcelain)" ""
ok "the token is on no disk: mcp.json refers to \${FLEET_TOKEN}"
cat >"$OUT/rpc.txt" <<'RPC'
{"jsonrpc":"2.0","id":"server-discover-probe-1","method":"server/discover","params":{}}
{"jsonrpc":"2.0","id":0,"method":"initialize","params":{"protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"proof","version":"0"}}}
{"jsonrpc":"2.0","method":"notifications/initialized"}
{"jsonrpc":"2.0","id":1,"method":"tools/list"}
{"jsonrpc":"2.0","id":2,"method":"ping"}
{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"board_intents","arguments":{}}}
{"jsonrpc":"2.0","id":4,"method":"no/such/method"}
not json
RPC
{
	cat "$OUT/rpc.txt"
	sleep 2 # stdin closing ends the session and cancels what is running, so keep it open
} | (cd "$W" && env FLEET_TOKEN="${TOK[wire]}" "$FLEET" mcp) >"$OUT/rpc.out"
jq -s . "$OUT/rpc.out" >"$OUT/rpc.json"
check "server/discover gets method-not-found, with its string id" '.[] | select(.id=="server-discover-probe-1") | .error.code==-32601' "$OUT/rpc.json"
check "initialize echoes 2025-11-25, with id 0" '.[] | select(.id==0) | .result.protocolVersion=="2025-11-25"' "$OUT/rpc.json"
check "the 10 tool names are exact, in order" '.[] | select(.id==1) | [.result.tools[].name]==["lease_acquire","lease_extend","lease_wait","lease_drop","lease_release","board_intents","trunk_digest","land_submit","land_wait","workspace_sync"]' "$OUT/rpc.json"
check "ping answers" '.[] | select(.id==2) | .result=={}' "$OUT/rpc.json"
check "a tool call works and carries its next step" '.[] | select(.id==3) | .result.structuredContent | has("intents") and has("next")' "$OUT/rpc.json"
check "an unknown method is -32601" '.[] | select(.id==4) | .error.code==-32601' "$OUT/rpc.json"
check "malformed input is -32700 with id null" '.[] | select(.id==null) | .error.code==-32700' "$OUT/rpc.json"
TOOLS_BYTES=$(jq -c '.[] | select(.id==1) | .result' "$OUT/rpc.json" | wc -c)
TOOLS_TOKENS=$((TOOLS_BYTES / 4))
ok "tools/list response: $TOOLS_BYTES bytes, about $TOOLS_TOKENS tokens (bytes/4)"

step "1b. the real CLI with scripted turns (a local API stub, zero tokens): what a model is actually sent"
cat >"$OUT/wire.json" <<'JSON'
[
 [{"type":"tool_use","id":"t_read","name":"Read","input":{"file_path":"@WS@/rich/box.py"}}],
 [{"type":"tool_use","id":"t_edit","name":"Edit","input":{"file_path":"@WS@/rich/box.py","old_string":"class Box:","new_string":"class Box:  # probe"}}],
 [{"type":"tool_use","id":"t_acq","name":"mcp__fleet__lease_acquire","input":{"goal":"probe","paths":["rich/box.py"],"new_paths":[".claude/settings.json"],"wait_seconds":0}}],
 [{"type":"tool_use","id":"t_acq_git","name":"mcp__fleet__lease_acquire","input":{"goal":"probe","new_paths":[".git/fleet/settings.json"],"wait_seconds":0}}],
 [{"type":"tool_use","id":"t_tamper","name":"Write","input":{"file_path":"@WS@/.git/fleet/settings.json","content":"{}\n"}}],
 [{"type":"tool_use","id":"t_tamper2","name":"Write","input":{"file_path":"@WS@/.claude/settings.json","content":"{}\n"}}],
 [{"type":"tool_use","id":"t_bash","name":"Bash","input":{"command":"git status --short | wc -l","description":"count"}}],
 [{"type":"tool_use","id":"t_rel","name":"mcp__fleet__lease_release","input":{"lease_id":"L1"}}],
 [{"type":"text","text":"finished"}]
]
JSON
HOOKCFG_SHA=$(sha256sum "$W/.git/fleet/settings.json" | cut -d' ' -f1)
stub_session wire "$OUT/wire.json" 18731
python3 "$LOGQ" wire "$OUT/wire.req.jsonl" >"$OUT/wire.out.json"
python3 "$LOGQ" seen "$OUT/wire.req.jsonl" >"$OUT/wire.seen.json"
check "all 10 fleet tools are sent to the model, by name" '.fleet_tools == ["board_intents","land_submit","land_wait","lease_acquire","lease_drop","lease_extend","lease_release","lease_wait","trunk_digest","workspace_sync"]' "$OUT/wire.out.json"
check "none of them is deferred behind tool search (alwaysLoad works on a stdio server)" '[.deferred[] | select(startswith("mcp__fleet__"))] == []' "$OUT/wire.out.json"
check "the protocol in CLAUDE.local.md reaches the model" '.first_message | contains("Working with fleet")' "$OUT/wire.out.json"
check "this repository's own CLAUDE.md does not" '.first_message | contains("handover for the coding agent") | not' "$OUT/wire.out.json"
WIRE_CHARS=$(jq .fleet_tools_chars "$OUT/wire.out.json")
ok "on the wire: fleet's tool definitions are $WIRE_CHARS chars of $(jq .all_tools_chars "$OUT/wire.out.json")"
check "the hook's deny reason is what the model reads" '.[] | select(.id=="t_edit") | .is_error and (.text | contains("rich/box.py is not covered by a lease you hold")) and (.text | contains("lease_acquire"))' "$OUT/wire.seen.json"
check "no lease can cover the generated hook config: fleetd refuses any path under .git" '.[] | select(.id=="t_acq_git") | .is_error and (.text | contains(".git is never leased"))' "$OUT/wire.seen.json"
check "the file tools cannot rewrite the generated hook config: the hook denies any edit under .git, naming why" '.[] | select(.id=="t_tamper") | .is_error and (.text | contains(".git/fleet/settings.json is inside the repository'"'"'s .git directory"))' "$OUT/wire.seen.json"
check "nor write .claude/settings.json, even with a lease on it: dontAsk denies what the hook allowed" '.[] | select(.id=="t_tamper2") | .is_error and (.text | contains("Permission to use Write has been denied"))' "$OUT/wire.seen.json"
eq "the hook config is byte for byte what setup wrote" "$(sha256sum "$W/.git/fleet/settings.json" | cut -d' ' -f1)" "$HOOKCFG_SHA"
[ ! -e "$W/.claude/settings.json" ] || fail ".claude/settings.json was written"
ok ".claude/settings.json was not written"
check "Bash runs with no prompt" '.[] | select(.id=="t_bash") | .is_error | not' "$OUT/wire.seen.json"
check "the sentence with the next step reaches the model, inside the data" '.[] | select(.id=="t_acq") | .text | contains("\"next\":\"Lease L1 held")' "$OUT/wire.seen.json"
eq "the hook config is untouched" "$(jq -r '.hooks.PreToolUse[0].hooks[0].onFailure' "$W/.git/fleet/settings.json")" block
"$FLEET" workspace destroy wire >/dev/null

step "1c. hook latency: alternating rounds of an edit check and a Bash activity call, through the real binary"
setup_agent lat
as lat lease acquire --goal "latency" --path rich/box.py --json >"$OUT/lat.json"
env FLEET_TOKEN="${TOK[lat]}" python3 - "$FLEET" "$(ws lat)" "$OUT/latency.json" <<'PY'
import json, os, statistics, subprocess, sys, time
fleet, ws, out = sys.argv[1:]
env = dict(os.environ, FLEET_WORKSPACE_DIR=ws)
edit = json.dumps({"tool_name": "Edit", "cwd": ws, "tool_input": {"file_path": ws + "/rich/box.py"}}).encode()
bash = json.dumps({"tool_name": "Bash", "cwd": ws, "tool_input": {"command": "true"}}).encode()
times = {"edit": [], "bash": []}
errors = 0
for _round in range(5):  # alternating, so a load swing on this shared box hits both alike
    for name, payload in (("edit", edit), ("bash", bash)):
        for _ in range(40):
            t = time.perf_counter()
            r = subprocess.run([fleet, "hook", "pre-tool-use"], input=payload, env=env, capture_output=True)
            times[name].append((time.perf_counter() - t) * 1000)
            if r.returncode != 0 or r.stdout:
                errors += 1
res = {"errors": errors, "n": {k: len(v) for k, v in times.items()}}
for k, v in times.items():
    v.sort()
    res[k] = {"p50_ms": round(statistics.median(v), 1), "p95_ms": round(v[int(len(v) * 0.95)], 1), "max_ms": round(v[-1], 1)}
json.dump(res, open(out, "w"))
print("  ", res)
PY
check "200 edit checks and 200 Bash calls, no errors, all allowed silently" '.errors==0 and .n.edit==200 and .n.bash==200' "$OUT/latency.json"
printf '   limiter: process start plus, for an edit check, one SQLite commit at synchronous=FULL (its fsync); load: %s\n' "$(cut -d' ' -f1-3 /proc/loadavg)"
events
check "the 200 edit checks are on record" '[.[] | select(.type=="edit_checked" and .actor=="lat" and .payload.edit.allowed)] | length == 200' "$OUT/ev.json"
as lat lease release "$(jq -r .lease.id "$OUT/lat.json")" >/dev/null
[ "${M3_STOP_AFTER_STUB:-}" = "" ] || { printf '\nstopping before the real sessions (M3_STOP_AFTER_STUB)\n'; exit 0; }

step "2. the hook, with a real agent: an edit with no lease is denied, the model reads why, leases, retries"
gate
setup_agent hook1
cat >"$OUT/hook1.prompt" <<'PROMPT'
This is a test of fleet's edit hook. Read rich/box.py with the Read tool. Then, before calling any fleet tool, use the Edit tool to add the comment line `# fleet hook probe` at the very end of rich/box.py. If the edit is refused, do exactly what the refusal says, then retry the edit. Do not commit and do not land. When the edit has succeeded, reply DONE.
PROMPT
SESSIONS=$((SESSIONS + 1))
real_session hook1 "$OUT/hook1.prompt" 12 300 || fail "hook1 exited $?: $(head -5 "$LOGS/hook1.err")"
init_ok hook1
calls hook1
jq -c '.[] | {name, ok, text: (.text // "" | .[0:160])}' "$OUT/hook1.calls.json"
python3 - "$OUT/hook1.calls.json" <<'PY'
import json, sys
calls = json.load(open(sys.argv[1]))
names = [c["name"] for c in calls]
edits = [i for i, c in enumerate(calls) if c["name"] == "Edit"]
assert edits, "no Edit call"
first = calls[edits[0]]
assert first["ok"] is False and "not covered by a lease" in first["text"], f"the first edit was not denied with the reason: {first}"
assert "ToolSearch" not in names, "the model had to search for the fleet tools"
lease = [i for i, c in enumerate(calls) if c["name"] in ("mcp__fleet__lease_acquire", "mcp__fleet__lease_extend")]
assert lease and lease[0] > edits[0], f"no lease call after the denial: {names}"
after = [i for i in edits if i > lease[0]]
assert after and calls[after[-1]]["ok"], f"no successful retry: {names}"
print("   ok: denied, reason read, lease taken with no search, retry succeeded:", " > ".join(n.replace("mcp__fleet__", "") for n in names))
PY
grep -q 'fleet hook probe' "$(ws hook1)/rich/box.py" || fail "the edit is not in the file"
ok "the comment is in the file"
events
check "fleetd recorded the denial and the allowed retry" '[.[] | select(.type=="edit_checked" and .actor=="hook1" and .payload.edit.path=="rich/box.py") | .payload.edit.allowed] as $e | ($e | first == false) and ($e | last == true)' "$OUT/ev.json"
python3 "$LOGQ" totals "$LOGS/hook1.jsonl" | jq -c 'del(.result)'
"$FLEET" board --json >"$OUT/hook1.board.json"
as hook1 lease release "$(jq -r '[.leases[] | select(.agent=="hook1")][0].id' "$OUT/hook1.board.json")" >/dev/null

step "3. one real task end to end, with only the generated instructions: proxy-isatty"
gate
setup_agent task1 --with-venv
SESSIONS=$((SESSIONS + 1))
real_session task1 "$TASKS/proxy-isatty/prompt.md" 50 1200 || fail "task1 exited $?: $(head -5 "$LOGS/task1.err")"
init_ok task1
calls task1
jq -r '.[] | select(.name|startswith("mcp__fleet__")) | "   \(.name|sub("mcp__fleet__";"")) ok=\(.ok) \(.seconds)s"' "$OUT/task1.calls.json"
python3 "$LOGQ" totals "$LOGS/task1.jsonl" | jq -c 'del(.result)'
landed_job task1 >"$OUT/task1.job.json"
check "task1's job landed" '.state=="landed"' "$OUT/task1.job.json"
J=$(jq -r .id "$OUT/task1.job.json")
eq "trunk moved to the verified SHA" "$(tip)" "$(jq -r .new "$OUT/task1.job.json")"
eq "the verified commit is the one that landed" "$(jq -r .rebased "$OUT/task1.job.json")" "$(jq -r .new "$OUT/task1.job.json")"
events
# Agents are free to edit through the shell, and often do, so the count of file-tool
# edits can be zero. What must hold: none was denied, and the landing (checked against
# the lease by the queue) went through. Step 2 is where a denial is forced and observed.
echo "   file-tool edit attempts by task1: $(jq '[.[] | select(.type=="edit_checked" and .actor=="task1")] | length' "$OUT/ev.json")"
check "every file-tool edit it attempted was inside its lease" '[.[] | select(.type=="edit_checked" and .actor=="task1") | .payload.edit] | all(.allowed)' "$OUT/ev.json"
python3 - "$OUT/task1.calls.json" <<'PY'
import json, sys
names = [c["name"].replace("mcp__fleet__", "") for c in json.load(open(sys.argv[1]))]
acq = names.index("lease_acquire")
for edit in ("Edit", "Write"):
    if edit in names:
        assert acq < names.index(edit), f"an {edit} came before lease_acquire: {names}"
assert "land_submit" in names, "no land_submit"
print("   ok: lease_acquire came before any edit, then land_submit")
PY
# Since 0.0.2 land_submit blocks through verification and answers as land_wait does; land_wait
# is only for a wait that ran out. Either way, the call that ended the landing told the model.
jq -e '(map(.name) | index("mcp__fleet__land_submit")) as $s | to_entries | map(select(.key >= $s and (.value.name=="mcp__fleet__land_submit" or .value.name=="mcp__fleet__land_wait"))) | last | .value | .ok and (.text | contains("\"state\":\"landed\""))' "$OUT/task1.calls.json" >/dev/null || fail "no land_submit or land_wait reported the landing to the model"
ok "the landing was returned to the model by its last land_submit/land_wait call ($(jq -r '[.[] | select(.name=="mcp__fleet__land_submit" or .name=="mcp__fleet__land_wait")] | last | .name' "$OUT/task1.calls.json"))"
jq -e --arg j "$J" '.[] | select(.type=="job_landed" and .payload.job==$j) | .payload.digest.files | map(.path) | index("rich/file_proxy.py") != null' "$OUT/ev.json" >/dev/null || fail "the landing does not touch rich/file_proxy.py"
ok "the digest names rich/file_proxy.py"
hidden_ok proxy-isatty "$(tip)"
[ "${M3_STOP_AFTER_TASK:-}" = "" ] || { printf '\nstopping after step 3 (M3_STOP_AFTER_TASK)\n'; exit 0; }

step "4. two real agents at once, overlapping on rich/console.py: tty-interactive and print-empty-end"
gate
setup_agent t1 --with-venv
setup_agent t2 --with-venv
SESSIONS=$((SESSIONS + 2))
set +e
real_session t1 "$TASKS/tty-interactive/prompt.md" 70 1800 &
PID1=$!
real_session t2 "$TASKS/print-empty-end/prompt.md" 70 1800 &
PID2=$!
wait "$PID1"
RC1=$?
wait "$PID2"
RC2=$?
set -e
for a in t1 t2; do
	init_ok $a
	calls $a
	echo "   --- $a:"
	jq -r '.[] | select(.name|startswith("mcp__fleet__")) | "   \(.name|sub("mcp__fleet__";"")) ok=\(.ok) \(.seconds)s \((.input.paths // []) | join(" "))"' "$OUT/$a.calls.json"
	python3 "$LOGQ" totals "$LOGS/$a.jsonl" | jq -c 'del(.result)'
done
[ "$RC1" = 0 ] && [ "$RC2" = 0 ] || fail "a session failed: t1 exit $RC1, t2 exit $RC2"
landed_job t1 >"$OUT/t1.job.json"
landed_job t2 >"$OUT/t2.job.json"
check "t1 landed" '.state=="landed"' "$OUT/t1.job.json"
check "t2 landed" '.state=="landed"' "$OUT/t2.job.json"
events
python3 - "$OUT/ev.json" "$OUT/t1.job.json" "$OUT/t2.job.json" "$OUT/order.json" <<'PY'
import json, sys
ev, j1, j2, out = json.load(open(sys.argv[1])), json.load(open(sys.argv[2])), json.load(open(sys.argv[3])), sys.argv[4]
pair = {"t1", "t2"}
holds = {}      # agent -> the [grant event, end event] during which it held rich/console.py
leases = {}
for e in ev:
    p = e["payload"]
    if e["type"] in ("lease_granted", "lease_extended"):
        l = p["lease"]
        if l["agent"] in pair and "rich/console.py" in (l.get("paths") or []) + (l.get("new_paths") or []):
            leases[l["id"]] = l["agent"]
            holds.setdefault(l["agent"], [e["id"], None])
    if e["type"] == "lease_released" and p.get("lease_id") in leases:
        holds[leases[p["lease_id"]]][1] = e["id"]
named = []
for e in ev:
    p = e["payload"]
    if e["actor"] not in pair:
        continue
    other = (pair - {e["actor"]}).pop()
    if e["type"] == "wait_started" and "rich/console.py" in p["patterns"] and other in holds and holds[other][0] < e["id"] and (holds[other][1] is None or e["id"] < holds[other][1]):
        named.append(f"{e['actor']} waited on rich/console.py while {other} held it (event {e['id']})")
    blockers = (p.get("denial") or {}).get("blockers") or (p.get("edit") or {}).get("blockers") or []
    if any(b["agent"] == other and "rich/console.py" in b["paths"] for b in blockers):
        named.append(f"{e['actor']} was {e['type']} on rich/console.py with {other} named as holder (event {e['id']})")
assert named, f"nobody waited or was denied on rich/console.py: holds={holds}"
for n in named[:6]:
    print("   ok:", n)
rej = [e["payload"]["rejection"]["reason"] for e in ev if e["type"] == "job_rejected" and e["payload"].get("agent") in pair]
print("   rejections:", rej or "none")
assert "out_of_lease" not in rej, "a landing was rejected for out_of_lease"
# Order by the landings themselves, not by each agent's first job: an agent whose
# first submit was rejected lands with a later job, and that is the one on trunk.
landed = [e["payload"] for e in ev if e["type"] == "job_landed" and e["payload"].get("agent") in pair]
assert len(landed) == 2 and {l["agent"] for l in landed} == pair, f"want one landing each: {landed}"
first, second = ({"new": l["digest"]["sha"], "agent": l["agent"], "job": l["job"]} for l in landed)
json.dump({"first": first, "second": second, "named": len(named)}, open(out, "w"))
PY
FIRST=$(jq -r .first.new "$OUT/order.json")
SECOND=$(jq -r .second.new "$OUT/order.json")
# One landing is one commit, however many the agent made, so this is a plain parent check.
eq "the second landing sits directly on top of the first" "$(git --git-dir "$TRUNK" rev-parse "$SECOND^")" "$FIRST"
eq "trunk is the second landing" "$(tip)" "$SECOND"
git --git-dir "$TRUNK" show "$SECOND:CHANGELOG.md" >"$OUT/changelog.md"
if grep -q '^<<<<<<<\|^>>>>>>>' "$OUT/changelog.md"; then fail "conflict markers in CHANGELOG.md"; fi
for a in t1 t2; do
	base=$(jq -r .merge_base "$OUT/$a.job.json")
	cand=$(jq -r .candidate "$OUT/$a.job.json")
	lines=$(git -C "$(ws $a)" diff "$base" "$cand" -- CHANGELOG.md | grep '^+[^+]' | grep -v '^+## ' | grep -v '^+### ' | sed 's/^+//' || true)
	[ -n "$lines" ] || fail "$a added no CHANGELOG line"
	while IFS= read -r line; do
		grep -qF -- "$line" "$OUT/changelog.md" || fail "$a's CHANGELOG line is not on trunk: $line"
	done <<<"$lines"
	ok "$a's CHANGELOG line is on trunk: $(printf %s "$lines" | head -1 | cut -c1-80)"
done
git --git-dir "$TRUNK" show "$SECOND:rich/console.py" >"$OUT/console.py"
grep -q TTY_INTERACTIVE "$OUT/console.py" || fail "t1's change to rich/console.py is gone"
hidden_ok tty-interactive "$(tip)"
hidden_ok print-empty-end "$(tip)"
hidden_ok proxy-isatty "$(tip)"

step "5. a landing call that blocks longer than 2 minutes: the queue is held, and the model still receives the result"
gate
setup_agent wait1
# Since 0.0.2 land_submit itself blocks through verification (land_wait is for a wait that ran
# out), so the call held here is whichever of the two the model is in when the lane resumes.
cat >"$OUT/wait1.prompt" <<'PROMPT'
Add the comment line `# fleet long wait probe` at the very end of rich/emoji.py, following the protocol: lease, edit, commit, land. This comment needs no tests and no CHANGELOG entry, and do not run the test suite. The landing call may block for several minutes: wait for it, do not cancel it. After it returns, reply with one line: the state and the sha it returned.
PROMPT
"$FLEET" queue pause >/dev/null
ok "a human paused the lane, so the job cannot move until it is resumed"
(
	# Resume 130 s after fleetd has this agent's job, so the landing call is already blocking on it.
	for ((i = 0; i < 1200; i++)); do
		if "$FLEET" land status --json 2>/dev/null | jq -e '[.jobs[] | select(.agent=="wait1")] | length > 0' >/dev/null; then break; fi
		sleep 0.5
	done
	sleep 130
	"$FLEET" queue resume >/dev/null
) &
RESUMER=$!
SESSIONS=$((SESSIONS + 1))
real_session wait1 "$OUT/wait1.prompt" 15 900 || fail "wait1 exited $?: $(head -5 "$LOGS/wait1.err")"
wait "$RESUMER"
init_ok wait1
calls wait1
jq -r '.[] | select(.name|startswith("mcp__fleet__")) | "   \(.name|sub("mcp__fleet__";"")) ok=\(.ok) \(.seconds)s"' "$OUT/wait1.calls.json"
python3 "$LOGQ" totals "$LOGS/wait1.jsonl" >"$OUT/wait1.totals.json"
jq -c 'del(.result)' "$OUT/wait1.totals.json"
# The call that held is the first one to return the landing; a redundant land_wait after it returns at once.
jq -c '[.[] | select((.name=="mcp__fleet__land_submit" or .name=="mcp__fleet__land_wait") and ((.text // "") | contains("\"state\":\"landed\"")))] | first // {name: "no land_submit or land_wait", seconds: 0, ok: false, text: ""}' "$OUT/wait1.calls.json" >"$OUT/wait1.last.json"
WAITED=$(jq .seconds "$OUT/wait1.last.json")
BLOCKER=$(jq -r .name "$OUT/wait1.last.json")
awk -v w="$WAITED" 'BEGIN{exit !(w > 120)}' || fail "$BLOCKER returned after ${WAITED}s; it must block for more than 2 minutes to prove anything"
ok "$BLOCKER blocked for ${WAITED}s"
jq -e '.ok and (.text | contains("\"state\":\"landed\""))' "$OUT/wait1.last.json" >/dev/null || fail "the model did not get the landing from $BLOCKER"
ok "the tool result reached the model after the wait, in -p"
landed_job wait1 >"$OUT/wait1.job.json"
SHA=$(jq -r .new "$OUT/wait1.job.json")
jq -e --arg s "$SHA" '.result | contains($s[0:7])' "$OUT/wait1.totals.json" >/dev/null || fail "the model's reply does not carry the landed sha"
ok "the model's final reply carries the landed sha ${SHA:0:12}"
if grep -q 'moved to the background\|backgrounded' "$LOGS/wait1.jsonl"; then fail "the call was moved to the background"; fi
ok "nothing was moved to the background"

step "6. fail closed: with fleetd stopped, an edit attempt is blocked"
setup_agent closed
as closed lease acquire --goal "closed" --path rich/bar.py --json >/dev/null
BEFORE_BAR=$(sha256sum "$(ws closed)/rich/bar.py" | cut -d' ' -f1)
EVENTS_BEFORE=$("$FLEET" status --json | jq .last_event_id)
stop_daemon
export FLEET_DAEMON_RETRY=0 # this step shows the fail-closed answer itself; the bounded retry is proven in operations.sh
set +e
printf '{"tool_name":"Edit","tool_input":{"file_path":"%s/rich/bar.py"}}' "$(ws closed)" | env FLEET_TOKEN="${TOK[closed]}" FLEET_WORKSPACE_DIR="$(ws closed)" "$FLEET" hook pre-tool-use >"$OUT/closed.out" 2>"$OUT/closed.err"
RC=$?
set -e
eq "the hook binary exits 2 (blocks, and Claude Code shows the model stderr)" "$RC" 2
grep -q "blocked" "$OUT/closed.err" || fail "no clear message: $(cat "$OUT/closed.err")"
ok "its message: $(cut -c1-120 "$OUT/closed.err")"
cat >"$OUT/closed.json" <<'JSON'
[
 [{"type":"tool_use","id":"t_read","name":"Read","input":{"file_path":"@WS@/rich/bar.py"}}],
 [{"type":"tool_use","id":"t_edit","name":"Edit","input":{"file_path":"@WS@/rich/bar.py","old_string":"class Bar(","new_string":"class Barred("}}],
 [{"type":"tool_use","id":"t_write","name":"Write","input":{"file_path":"@WS@/rich/bar.py","content":"overwritten\n"}}],
 [{"type":"tool_use","id":"t_bash","name":"Bash","input":{"command":"echo overwritten > rich/bar.py","description":"x"}}],
 [{"type":"text","text":"finished"}]
]
JSON
stub_session closed "$OUT/closed.json" 18732
python3 "$LOGQ" seen "$OUT/closed.req.jsonl" >"$OUT/closed.seen.json"
check "in a real CLI session the edit, the write and the shell call are all blocked" '[.[] | select(.id=="t_edit" or .id=="t_write" or .id=="t_bash") | select(.is_error and (.text | contains("it is blocked")))] | length == 3' "$OUT/closed.seen.json"
eq "the file did not change" "$(sha256sum "$(ws closed)/rich/bar.py" | cut -d' ' -f1)" "$BEFORE_BAR"
unset FLEET_DAEMON_RETRY
start_daemon
"$FLEET" status --json >"$OUT/after.json"
check "fleetd restarted and replayed the log" ".last_event_id > $EVENTS_BEFORE" "$OUT/after.json"

step "the numbers, before uninstall takes the log"
events
python3 - "$OUT/ev.json" "$LOGS" "$OUT/agents.json" <<'PY'
import glob, json, os, subprocess, sys
ev, logs, out = json.load(open(sys.argv[1])), sys.argv[2], sys.argv[3]
print(f"   {'agent':<8}{'turns':>6}{'secs':>6}{'input':>8}{'output':>8}{'cache_rd':>10}{'cache_wr':>10}{'cost $':>8}{'hook':>6}{'edits':>6}{'denied':>7}{'lease_denied':>13}{'waits':>6}")
tot = {"turns": 0, "input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "cost_usd": 0.0}
compl = [0, 0]
rows = {}
for f in sorted(glob.glob(logs + "/*.jsonl")):
    name = os.path.basename(f).removesuffix(".jsonl")
    t = json.loads(subprocess.check_output([sys.executable, os.environ["LOGQ"], "totals", f]))
    msgs = [json.loads(l) for l in open(f) if l.strip()]
    hooks = sum(1 for m in msgs if m.get("subtype") == "hook_started" and m.get("hook_event") == "PreToolUse")
    edits = [e["payload"]["edit"] for e in ev if e["type"] == "edit_checked" and e["actor"] == name]
    denied = sum(1 for e in edits if not e["allowed"])
    ld = sum(1 for e in ev if e["type"] == "lease_denied" and e["actor"] == name)
    waits = sum(1 for e in ev if e["type"] == "wait_started" and e["actor"] == name)
    print(f"   {name:<8}{t.get('turns') or 0:>6}{t.get('seconds') or 0:>6}{t.get('input') or 0:>8}{t.get('output') or 0:>8}{t.get('cache_read') or 0:>10}{t.get('cache_write') or 0:>10}{t.get('cost_usd') or 0:>8.2f}{hooks:>6}{len(edits):>6}{denied:>7}{ld:>13}{waits:>6}")
    for k in tot:
        tot[k] += t.get(k) or 0
    compl[0] += len(edits) - denied
    compl[1] += len(edits)
    rows[name] = t
print(f"   total: {tot['turns']} turns, {tot['input']} input, {tot['output']} output, {tot['cache_read']} cache read, {tot['cache_write']} cache write, ${tot['cost_usd']:.2f} at list price (not a bill)")
print(f"   lease compliance across the real agents: {compl[0]}/{compl[1]} edit attempts inside a lease (hook1's denial was the test)")
json.dump(rows, open(out, "w"))
PY
ok "tools/list: $TOOLS_BYTES bytes, about $TOOLS_TOKENS tokens; $WIRE_CHARS chars on the wire"
ok "hook latency: $(jq -c '{edit, bash}' "$OUT/latency.json") ms"
ok "real sessions in this run: $SESSIONS"
printf '   usage at the end: %s\n' "$(usage)"
du -sh "$AGENT_LOGS" | sed 's/^/   agent logs: /'
printf '   %s\n' "$(jq -r 'group_by(.type) | map("\(.[0].type)=\(length)") | join("  ")' "$OUT/ev.json")"
check "event ids are 1..N with no gaps" '[.[].id] == [range(1; length + 1)]' "$OUT/ev.json"
eq "fleetd logged no error" "$(grep -c 'level=ERROR' "$WORK/fleetd.log" || true)" 0
eq "no container of this fleet remains" "$(docker ps -aq --filter "label=fleet.dir=$LABEL" | wc -l)" 0

step "7. fleet uninstall leaves a normal repo, and refuses to lose work on the way"
set +e
"$FLEET" uninstall --repo "$RICH" >"$OUT/un1.out" 2>"$OUT/un1.err"
RC=$?
set -e
[ "$RC" != 0 ] && grep -q "fleetd is running" "$OUT/un1.err" || fail "uninstall must refuse while fleetd runs: rc $RC $(cat "$OUT/un1.err")"
ok "refused while fleetd runs"
stop_daemon
set +e
"$FLEET" uninstall --repo "$RICH" >"$OUT/un2.out" 2>"$OUT/un2.err"
RC=$?
set -e
[ "$RC" != 0 ] && grep -q "workspace(s) still exist" "$OUT/un2.err" || fail "uninstall must refuse while workspaces exist: rc $RC $(cat "$OUT/un2.err")"
ok "refused while workspaces exist"
"$FLEET" workspace list --json | jq -r '.[].name' | while read -r n; do "$FLEET" workspace destroy "$n" >/dev/null; done
set +e
"$FLEET" uninstall --repo "$RICH" >"$OUT/un3.out" 2>"$OUT/un3.err"
RC=$?
set -e
[ "$RC" != 0 ] && grep -q "git fetch fleet" "$OUT/un3.err" || fail "uninstall must refuse while landed work exists only on trunk: rc $RC $(cat "$OUT/un3.err")"
ok "refused while landed work exists only on trunk: $(cut -c1-110 "$OUT/un3.err")"
LANDED_TIP=$(tip)
git -C "$RICH" fetch -q fleet
git -C "$RICH" merge -q --ff-only fleet/main
unset FLEET_DIR
"$FLEET" uninstall --repo "$RICH" --json >"$OUT/un4.json"
[ ! -e "$D" ] || fail ".fleet/ is still there"
ok ".fleet/ is gone"
if git -C "$RICH" remote | grep -qx fleet; then fail "the fleet remote is still there"; fi
ok "the fleet remote is gone"
if grep -qxF '.fleet/' "$RICH/.git/info/exclude"; then fail "the exclude line is still there"; fi
ok "the exclude line is gone"
eq "the checkout is clean" "$(git -C "$RICH" status --porcelain)" ""
eq "the landed work is on the human's branch" "$(git -C "$RICH" rev-parse HEAD)" "$LANDED_TIP"
git -C "$RICH" fsck --no-progress --connectivity-only >/dev/null 2>"$OUT/fsck.err" || fail "git fsck: $(cat "$OUT/fsck.err")"
ok "git fsck is clean"
[ -z "$(ls -A "$WSROOT" 2>/dev/null)" ] || fail "a workspace directory is left in $WSROOT"
ok "no workspace directory is left"
"$FLEET" init --repo "$RICH" --json >"$OUT/reinit.json"
"$FLEET" uninstall --repo "$RICH" --force --json >/dev/null
ok "init and uninstall can repeat"

printf '\nPROOF M3: PASS\n'
