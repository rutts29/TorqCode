#!/usr/bin/env bash
# Product changes after the first real runs, proven on the real fleetd and the real verifier
# on the Rich benchmark trunk. Zero tokens except step (e).
#
#   (a) a two-commit candidate lands as one commit; union merge; tests can run what they write
#   (b) a static rejection takes one attempt; a test failure takes two
#   (c) the early warning, with no hook: a fleet call, land_submit, the post-commit hook, and the log
#   (d) trunk inside an agent container: read-only, and workspace_sync and land_submit still work
#   (e) one real headless session with the hook removed: edits out of lease through the shell, is
#       warned on its next fleet call, extends and lands
#
#   scripts/proof/m6-product.sh                 everything; gated on usage before the real session
#   M6_SKIP_REAL=1 scripts/proof/m6-product.sh  zero tokens: stops before (e)
#
# Every claim is an assertion on real output; any mismatch exits non-zero.
# Transcript: docs/proof/m6-product-transcript.txt; agent log: docs/proof/m6-product-agent-logs/
set -euo pipefail
echo 500 > /proc/self/oom_score_adj 2>/dev/null || true  # under memory pressure the kernel kills this proof, not a session

ROOT=$(cd "$(dirname "$0")/../.." && pwd)
export DOCKER_CONTEXT=${DOCKER_CONTEXT:-rootless}
if [ -z "${FLEET_PROOF_INNER:-}" ]; then
	mkdir -p "$ROOT/docs/proof"
	transcript=$ROOT/docs/proof/m6-product-transcript.txt
	[ "${M6_SKIP_REAL:-0}" = 1 ] && transcript=$ROOT/docs/proof/m6-product-noreal-transcript.txt
	FLEET_PROOF_INNER=1 "$0" "$@" 2>&1 | tee "$transcript"
	exit "${PIPESTATUS[0]}"
fi

WORK=$ROOT/.work/proof-m6
RICH=$WORK/rich
D=$RICH/.fleet
TRUNK=$D/trunk.git
FLEET=$ROOT/bin/fleet
FLEETD=$ROOT/bin/fleetd
TASKS=$ROOT/bench/tasks
LOGQ=$ROOT/scripts/proof/m3_logs.py
OUT=$WORK/out
LOGS=$WORK/logs
AGENT_LOGS=$ROOT/docs/proof/m6-product-agent-logs
TOKENS=$WORK/tokens
# Workspaces sit outside this repository: under it, a real agent would also load
# this repo's own CLAUDE.md from the parent directories.
WSROOT=${XDG_STATE_HOME:-$HOME/.local/state}/fleet-m6-proof/ws
TAG=${FLEET_VERIFIER_TAG:-dev}
LABEL=$(printf %s "$D" | sha256sum | cut -c1-12)
MODEL=claude-sonnet-5-5
DISALLOWED="WebFetch WebSearch RemoteTrigger Workflow Agent EnterWorktree ExitWorktree CronCreate CronDelete CronList ScheduleWakeup"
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
has() { case "$2" in *"$3"*) ok "$1" ;; *) fail "$1: '$3' not in: ${2:0:400}" ;; esac; }
check() { # check DESC JQ FILE
	jq -e "$2" "$3" >/dev/null || { jq -c . "$3" | cut -c1-1500; fail "$1 [jq: $2]"; }
	ok "$1"
}
expect() { # expect CODE FILE CMD...: run CMD with stdout to FILE; its exit code must be CODE.
	local want=$1 file=$2 got
	shift 2
	set +e
	"$@" >"$file" 2>"$file.err"
	got=$?
	set -e
	[ "$got" = "$want" ] || { cat "$file" "$file.err"; fail "exit $got, want $want: ${*: -6}"; }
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
# setup_agent NAME [flags]: a workspace fleetd knows by name, and an agent set up in it.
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
	git -C "$(ws "$name")" config user.name "$name"
	git -C "$(ws "$name")" config user.email "$name@fleet.invalid"
}
ws() { jq -r .workspace "$OUT/setup-$1.safe.json"; }
# in_agent NAME CMD...: CMD in the workspace, with the environment that agent's shell has.
in_agent() {
	local name=$1 w
	shift
	w=$(ws "$name")
	local -a e
	mapfile -t e < <(jq -r '.env | to_entries[] | "\(.key)=\(.value)"' "$OUT/setup-$name.safe.json")
	(cd "$w" && env "${e[@]}" FLEET_TOKEN="${TOK[$name]}" "$@")
}
# rpc NAME FILE TOOL ARGS_JSON...: one MCP session over a pipe with the real server, one tool per
# pair; FILE gets the JSON each tool returned, one per line, with "is_error" beside it.
rpc() {
	local name=$1 file=$2 i=1 t
	shift 2
	local lines='{"jsonrpc":"2.0","id":0,"method":"initialize","params":{"protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"proof","version":"0"}}}
{"jsonrpc":"2.0","method":"notifications/initialized"}'
	while [ $# -gt 0 ]; do
		lines+=$'\n'$(jq -nc --argjson i "$i" --arg n "$1" --argjson a "$2" '{jsonrpc:"2.0",id:$i,method:"tools/call",params:{name:$n,arguments:$a}}')
		i=$((i + 1))
		shift 2
	done
	# stdin closing ends the session and cancels what is running, so hold it open until every
	# request has its reply: land_submit blocks through verification (0.0.2), which takes minutes.
	: >"$file.raw"
	{
		printf '%s\n' "$lines"
		for ((t = 0; t < 900 * 5; t++)); do
			[ "$(wc -l <"$file.raw")" -ge "$i" ] && break
			sleep 0.2
		done
	} | in_agent "$name" "$FLEET" mcp >>"$file.raw"
	[ "$(wc -l <"$file.raw")" -eq "$i" ] || { cat "$file.raw"; fail "rpc: want $i replies, got $(wc -l <"$file.raw")"; }
	jq -c 'select(.id != 0) | (.result.content[0].text | (fromjson? // {text: .})) + {is_error: (.result.isError // false)}' "$file.raw" >"$file"
}
changelog_line() { # changelog_line WS LINE: a new line at the top of the first "### Fixed"
	python3 - "$1/CHANGELOG.md" "$2" <<'PY'
import sys
path, line = sys.argv[1:]
text = open(path).read()
head = "### Fixed\n\n"
assert head in text, "no ### Fixed section"
open(path, "w").write(text.replace(head, head + line + "\n", 1))
PY
}
verify_attempts() { # verify_attempts JOB: every attempt number started for a job, as a JSON array
	events
	jq -c --arg j "$1" '[.[] | select(.type=="job_verify_started" and .payload.job==$j) | .payload.attempt]' "$OUT/ev.json"
}
agent_jobs() { "$FLEET" land status --json | jq --arg a "$1" '[.jobs[] | select(.agent==$a)] | length'; }

step "0. binaries, images, benchmark trunk, fleet init, fleetd"
command -v jq docker python3 >/dev/null || fail "needs jq, docker and python3"
make -C "$ROOT" --no-print-directory build
docker image inspect "fleet-verifier:$TAG" "fleet-verifier-deps:$TAG" >/dev/null || fail "build the verifier images: see verifier/README.md"
rm -rf "${WORK:?}" "${WSROOT:?}"
mkdir -p "$OUT" "$LOGS" "$WSROOT"
: >"$TOKENS"
chmod 600 "$TOKENS"
BUILT=$("$TASKS/build_trunk.sh" "$ROOT/.work/rich-upstream" "$RICH" 2>/dev/null | tail -1)
eq "benchmark trunk builds to the pinned SHA" "$BUILT" "$(cat "$TASKS/TRUNK_SHA")"
T0=$(git -C "$RICH" rev-parse HEAD)
"$FLEET" init --repo "$RICH" --json >"$OUT/init.json"
export FLEET_DIR=$D
jq --arg r "$WSROOT" '.workspace_root=$r' "$D/config.json" >"$OUT/cfg.json" && cp "$OUT/cfg.json" "$D/config.json"
"$FLEETD" --dir "$D" 2>>"$WORK/fleetd.log" &
DPID=$!
poll "fleetd is up (pid $DPID)" 30 '.last_event_id > 0' "$FLEET" status --json
uptime

step "(a)1. the environment fault itself: on a plain tmpfs a helper a test wrote cannot run; on what fleetd now passes it can"
HELPER='printf "#!/bin/sh\nexit 0\n" >"$1/h"; chmod +x "$1/h"; "$1/h"; echo "exit $?"'
PLAIN=$(docker run --rm --network none --read-only --tmpfs /tmp --entrypoint /bin/sh "fleet-verifier:$TAG" -c "$HELPER" sh /tmp 2>/dev/null | tail -1)
eq "control: docker's default tmpfs is noexec, and the helper gets 126" "$PLAIN" "exit 126"
EXEC=$(docker run --rm --network none --read-only --tmpfs /tmp:rw,exec --entrypoint /bin/sh "fleet-verifier:$TAG" -c "$HELPER" sh /tmp 2>/dev/null | tail -1)
eq "/tmp:rw,exec runs it" "$EXEC" "exit 0"
WORKEXEC=$(docker run --rm --network none --read-only --tmpfs /work:rw,exec,size=1g --entrypoint /bin/sh "fleet-verifier:$TAG" -c "$HELPER" sh /work 2>/dev/null | tail -1)
eq "/work:rw,exec runs it" "$WORKEXEC" "exit 0"
# A workload that still says "1g,exec" for its size gets exec twice; the mount must not mind.
REPOEXEC=$(docker run --rm --network none --read-only --tmpfs /work:rw,exec,size=1g,exec --entrypoint /bin/sh fleet-verifier:repo -c "$HELPER" sh /work 2>/dev/null | tail -1)
eq "the repo workloads' size value, 1g,exec, starts on the repo image and runs it" "$REPOEXEC" "exit 0"
GITV=$(docker run --rm --network none --read-only --entrypoint /bin/sh fleet-verifier:repo -c 'git --version' 2>&1 | tail -1)
has "the repo image has git, which git_trees needs for tests calling git rev-parse" "$GITV" "git version"

step "(a)2. two commits, the first of them broken: one verified commit on trunk, whose tree is the candidate's"
setup_agent a1
setup_agent a2 # now, so that a2's base is the first trunk and its landing has to move
W1=$(ws a1)
expect 0 "$OUT/l1.json" as a1 lease acquire --goal "Honour end=
with a second line" --path rich/console.py --new-path tests/test_hidden_print_empty_end.py --new-path tests/test_m6_exec_helper.py --json
L1=$(jq -r .lease.id "$OUT/l1.json")
git -C "$W1" apply --whitespace=nowarn "$TASKS/print-empty-end/solution.patch"
git -C "$W1" apply --whitespace=nowarn "$TASKS/print-empty-end/hidden_tests.patch"
printf '\nthis line is not python and must never reach trunk\n' >>"$W1/rich/console.py"
git -C "$W1" add -A
GIT_AUTHOR_NAME="First Author" GIT_AUTHOR_EMAIL="first@fleet.invalid" git -C "$W1" commit -qm "Honour end= in print

Body of the first commit."
FIRST_C=$(git -C "$W1" rev-parse HEAD)
# Second commit: the fix, a CHANGELOG line, and a test that runs a helper it wrote, in both the
# places a test writes. It fails on trunk through the behaviour, so it is a real new test.
python3 - "$W1/rich/console.py" <<'PY'
import sys
p = sys.argv[1]
t = open(p).read()
bad = "\nthis line is not python and must never reach trunk\n"
assert bad in t
open(p, "w").write(t.replace(bad, ""))
PY
cat >"$W1/tests/test_m6_exec_helper.py" <<'PY'
import io
import stat
import subprocess
import tempfile
from pathlib import Path

from rich.console import Console


def _run_helper(directory):
    helper = Path(directory) / "helper.sh"
    helper.write_text("#!/bin/sh\necho ran\n")
    helper.chmod(helper.stat().st_mode | stat.S_IXUSR)
    return subprocess.run([str(helper)], capture_output=True, text=True, check=True).stdout.strip()


def test_helper_runs_where_tests_write(tmp_path):
    assert _run_helper(tmp_path) == "ran"
    with tempfile.TemporaryDirectory(dir="/tmp") as d:
        assert _run_helper(d) == "ran"
    console = Console(file=io.StringIO())
    console.print(end="!")
    assert console.file.getvalue() == "!"
PY
changelog_line "$W1" "- Honour end= in Console.print with no objects"
git -C "$W1" add -A
GIT_AUTHOR_NAME="Second Author" GIT_AUTHOR_EMAIL="second@fleet.invalid" git -C "$W1" commit -qm "Fix the slip in the first commit"
C1=$(git -C "$W1" rev-parse HEAD)
eq "the candidate is two commits" "$(git -C "$W1" rev-list --count "$T0..$C1")" 2
expect 0 "$OUT/sub1.json" in_agent a1 "$FLEET" land submit --workspace-name a1 --lease "$L1" --json
J1=$(jq -r .job.id "$OUT/sub1.json")
expect 0 "$OUT/w1.json" as a1 land wait "$J1" --timeout 10m --json
check "landed" '.job.state=="landed"' "$OUT/w1.json"
N1=$(jq -r .job.new "$OUT/w1.json")
eq "trunk is exactly the verified commit" "$(tip)" "$N1"
eq "the verified commit is the job's rebased commit" "$(jq -r .job.rebased "$OUT/w1.json")" "$N1"
eq "one commit on trunk for two in the candidate" "$(git --git-dir "$TRUNK" rev-list --count "$T0..$N1")" 1
eq "its parent is the previous trunk tip" "$(git --git-dir "$TRUNK" rev-parse "$N1^")" "$T0"
eq "its tree is the candidate's tree" "$(git --git-dir "$TRUNK" rev-parse "$N1^{tree}")" "$(git -C "$W1" rev-parse "$C1^{tree}")"
eq "the author is the candidate's first" "$(git --git-dir "$TRUNK" show -s --format='%an <%ae>' "$N1")" "First Author <first@fleet.invalid>"
eq "fleetd is the committer" "$(git --git-dir "$TRUNK" show -s --format='%cn' "$N1")" fleetd
eq "the first commit's subject is the subject" "$(git --git-dir "$TRUNK" show -s --format='%s' "$N1")" "Honour end= in print"
BODY=$(git --git-dir "$TRUNK" show -s --format='%B' "$N1")
printf '%s\n' "$BODY" | sed 's/^/      /'
has "the first commit's body is kept" "$BODY" "Body of the first commit."
has "the second commit's message is kept" "$BODY" "Fix the slip in the first commit"
eq "the job is in the trailer" "$(git --git-dir "$TRUNK" show -s --format='%(trailers:key=Fleet-Job,valueonly)' "$N1" | head -1)" "$J1"
eq "the candidate is in the trailer" "$(git --git-dir "$TRUNK" show -s --format='%(trailers:key=Fleet-Candidate,valueonly)' "$N1" | head -1)" "$C1"
eq "the goal is in the trailer, on one line" "$(git --git-dir "$TRUNK" show -s --format='%(trailers:key=Fleet-Goal,valueonly)' "$N1" | head -1)" "Honour end= with a second line"
if git --git-dir "$TRUNK" show "$N1:rich/console.py" | grep -q "must never reach trunk"; then fail "the broken commit reached trunk"; fi
ok "the broken first commit is not on trunk"
if git --git-dir "$TRUNK" cat-file -e "$FIRST_C" 2>/dev/null && git --git-dir "$TRUNK" merge-base --is-ancestor "$FIRST_C" refs/heads/main; then fail "the first commit is in trunk's history"; fi
ok "and not in its history"
eq "the job records what it squashed" "$(jq .job.commits "$OUT/w1.json")" 2
expect 0 "$OUT/d1.json" "$FLEET" digest --since 0 --json
check "the digest names the one SHA and the two commits it squashes" ".entries | length == 1 and .[0].sha==\"$N1\" and .[0].commits==2" "$OUT/d1.json"
R1=$D/verify/$J1-$(jq -r .job.attempt "$OUT/w1.json").json
check "the verifier ran the helper test where it writes: failed on trunk, passed on the candidate" '.evidence.fail_to_pass[] | select(.test=="tests/test_m6_exec_helper.py::test_helper_runs_where_tests_write") | .fails_on_trunk and .passes_on_candidate' "$R1"
check "and the whole suite ran" '.evidence.pass_to_pass.executed > 900 and .evidence.pass_to_pass.failed_total == 0' "$R1"
expect 0 "$OUT/sync1.json" in_agent a1 "$FLEET" sync --json
check "the agent's own commits are recognised by the trailer: a fast-forward, with no conflict" '.status=="fast-forward"' "$OUT/sync1.json"
eq "and its workspace is at trunk" "$(git -C "$W1" rev-parse HEAD)" "$N1"

step "(a)3. two commits on an older base, one CHANGELOG line against another: one commit on the new tip, union merged"
W2=$(ws a2)
eq "a2 started from the first trunk" "$(git -C "$W2" rev-parse HEAD)" "$T0"
expect 0 "$OUT/l2.json" as a2 lease acquire --goal "file proxy isatty" --path rich/file_proxy.py --new-path tests/test_hidden_proxy_isatty.py --json
L2=$(jq -r .lease.id "$OUT/l2.json")
git -C "$W2" apply --whitespace=nowarn "$TASKS/proxy-isatty/solution.patch"
git -C "$W2" apply --whitespace=nowarn "$TASKS/proxy-isatty/hidden_tests.patch"
HIDDEN=$(jq -r .hidden_tests.file "$TASKS/proxy-isatty/task.json")
eq "the lease names the task's test file" "$HIDDEN" tests/test_hidden_proxy_isatty.py
git -C "$W2" add -A
git -C "$W2" commit -qm "file proxy isatty"
changelog_line "$W2" "- FileProxy has isatty"
git -C "$W2" add -A
git -C "$W2" commit -qm "changelog"
C2=$(git -C "$W2" rev-parse HEAD)
expect 0 "$OUT/sub2.json" in_agent a2 "$FLEET" land submit --workspace-name a2 --lease "$L2" --json
J2=$(jq -r .job.id "$OUT/sub2.json")
expect 0 "$OUT/w2.json" as a2 land wait "$J2" --timeout 10m --json
check "landed" '.job.state=="landed" and .job.commits==2' "$OUT/w2.json"
N2=$(jq -r .job.new "$OUT/w2.json")
eq "one more commit on trunk" "$(git --git-dir "$TRUNK" rev-list --count "$N1..$N2")" 1
eq "its parent is the first landing" "$(git --git-dir "$TRUNK" rev-parse "$N2^")" "$N1"
eq "it was verified on that base" "$(jq -r .job.base "$OUT/w2.json")" "$N1"
eq "the candidate's file is on trunk as it wrote it" "$(git --git-dir "$TRUNK" rev-parse "$N2:rich/file_proxy.py")" "$(git -C "$W2" rev-parse "$C2:rich/file_proxy.py")"
git --git-dir "$TRUNK" show "$N2:CHANGELOG.md" >"$OUT/changelog.md"
grep -qF -- "- Honour end= in Console.print with no objects" "$OUT/changelog.md" || fail "a1's CHANGELOG line is gone"
grep -qF -- "- FileProxy has isatty" "$OUT/changelog.md" || fail "a2's CHANGELOG line is gone"
if grep -q '^<<<<<<<\|^>>>>>>>' "$OUT/changelog.md"; then fail "conflict markers in CHANGELOG.md"; fi
ok "both CHANGELOG lines are on trunk with no conflict markers (union merge)"
eq "history is linear" "$(git --git-dir "$TRUNK" rev-list --min-parents=2 --count "$T0..$N2")" 0

step "(b)1. static: a new test that asserts nothing is rejected on the first attempt, because a rerun cannot change that"
setup_agent s1
W=$(ws s1)
expect 0 "$OUT/ls.json" as s1 lease acquire --goal "A test" --new-path tests/test_m6_static.py --json
LS=$(jq -r .lease.id "$OUT/ls.json")
cat >"$W/tests/test_m6_static.py" <<'PY'
def test_asserts_nothing():
    assert True
PY
git -C "$W" add -A
git -C "$W" commit -qm "a test that proves nothing new"
TIPS=$(tip)
expect 0 "$OUT/subs.json" in_agent s1 "$FLEET" land submit --workspace-name s1 --lease "$LS" --json
JS=$(jq -r .job.id "$OUT/subs.json")
expect 2 "$OUT/ws.json" as s1 land wait "$JS" --timeout 10m --json
jq -c '.job | {state, attempt, codes: .verdict.codes, rejection: {reason: .rejection.reason, retry: .rejection.retry, message: .rejection.message}}' "$OUT/ws.json" | cut -c1-500
check "rejected, with the reason code on record" '.job.state=="rejected" and .job.rejection.reason=="verification_failed" and (.job.verdict.codes | index("vacuous_test") != null)' "$OUT/ws.json"
check "the rejection says which path it took: no retry" '.job.rejection.retry=="no_retry_static"' "$OUT/ws.json"
eq "one attempt" "$(verify_attempts "$JS")" "[1]"
eq "trunk did not move" "$(tip)" "$TIPS"
expect 0 "$OUT/rels.json" as s1 lease release "$LS" --json

step "(b)2. a test failure may be flaky: it runs twice"
setup_agent s2
W=$(ws s2)
expect 0 "$OUT/lf.json" as s2 lease acquire --goal "File size rounding" --path rich/filesize.py --json
LF=$(jq -r .lease.id "$OUT/lf.json")
python3 - "$W/rich/filesize.py" <<'PY'
import sys
p = sys.argv[1]
t = open(p).read()
assert "elif size < base:" in t
open(p, "w").write(t.replace("elif size < base:", "elif size <= base:", 1))
PY
git -C "$W" commit -qam "off by one"
expect 0 "$OUT/subf.json" in_agent s2 "$FLEET" land submit --workspace-name s2 --lease "$LF" --json
JF=$(jq -r .job.id "$OUT/subf.json")
expect 2 "$OUT/wf.json" as s2 land wait "$JF" --timeout 10m --json
jq -c '.job | {state, attempt, codes: .verdict.codes, retry: .rejection.retry}' "$OUT/wf.json" | cut -c1-300
check "rejected with the failing test" '.job.rejection.reason=="verification_failed" and (.job.rejection.tests | map(.id) | index("tests/test_filesize.py::test_traditional") != null)' "$OUT/wf.json"
check "the rejection says it was retried" '.job.rejection.retry=="retried" and (.job.verdict.codes | index("pass_to_pass_failed") != null)' "$OUT/wf.json"
eq "two attempts" "$(verify_attempts "$JF")" "[1,2]"
expect 0 "$OUT/relf.json" as s2 lease release "$LF" --json

step "(c)1. the warning on a fleet call: no hook involved, a shell edit outside the lease, the real MCP server over a pipe"
setup_agent w1
W=$(ws w1)
expect 0 "$OUT/lw.json" as w1 lease acquire --goal "Box comment" --path rich/box.py --json
LW=$(jq -r .lease.id "$OUT/lw.json")
in_agent w1 sh -c "printf '\n# a note on box drawing\n' >>rich/box.py"
sleep 1.1 # past the check's burst window, as an agent's next call would be
rpc w1 "$OUT/m0.json" board_intents '{}'
check "a shell edit inside the lease: no warning" 'has("warning") | not' "$OUT/m0.json"
# A tracked file edited through the shell, and a new file. Neither touches the index.
in_agent w1 sh -c "printf '\n# a note on emoji\n' >>rich/emoji.py; printf 'x = 1\n' >rich/m6_new_helper.py"
sleep 1.1
rpc w1 "$OUT/m1.json" board_intents '{}' board_intents '{}'
head -1 "$OUT/m1.json" | jq -c '{is_error, warning, next}' | cut -c1-500
head -1 "$OUT/m1.json" >"$OUT/m1a.json"
check "the call still does what it was asked, and it is not an error" '(.is_error|not) and (.intents | map(select(.lease_id == "'"$LW"'")) | length == 1)' "$OUT/m1a.json"
check "the warning names both paths, as data" '.warning.out_of_lease==["rich/emoji.py","rich/m6_new_helper.py"]' "$OUT/m1a.json"
check "and the next step, with the lease" ".warning.next | contains(\"lease_extend\") and contains(\"$LW\")" "$OUT/m1a.json"
events
eq "two calls with the same dirt leave one edit_warned" "$(jq '[.[] | select(.type=="edit_warned" and .actor=="w1")] | length' "$OUT/ev.json")" 1
check "it says which check, which paths, and when each was first seen" '[.[] | select(.type=="edit_warned" and .actor=="w1")][0].payload.warned | .via=="call" and .paths==["rich/emoji.py","rich/m6_new_helper.py"] and (.first_seen["rich/emoji.py"]|length>0)' "$OUT/ev.json"
FIRST_SEEN=$(jq -r '[.[] | select(.type=="edit_warned" and .actor=="w1")][0].payload.warned.first_seen["rich/emoji.py"]' "$OUT/ev.json")
sleep 1.1
CLI=$(in_agent w1 "$FLEET" board 2>&1 >/dev/null)
has "the CLI carries it too, on stderr, so --json output stays parseable" "$CLI" "warning: outside your lease: rich/emoji.py rich/m6_new_helper.py"
in_agent w1 "$FLEET" board --json 2>/dev/null | jq -e .leases >/dev/null || fail "--json output is not JSON"

step "(c)2. the post-commit hook: fleet's own file, in the workspace fleet made; it prints the warning and never blocks"
rm "$W/rich/m6_new_helper.py"
printf '\n# a note on bars\n' >>"$W/rich/bar.py"
git -C "$W" add -A
COMMIT_OUT=$(in_agent w1 git commit -m "three comments" 2>&1)
printf '%s\n' "$COMMIT_OUT" | sed 's/^/      /'
has "the commit's own output carries the warning" "$COMMIT_OUT" "warning: outside your lease: rich/bar.py rich/emoji.py"
CW=$(git -C "$W" rev-parse HEAD)
eq "the commit went through" "$(git -C "$W" log -1 --format=%s)" "three comments"
events
check "the path first seen here is on record as seen by the commit check" '[.[] | select(.type=="edit_warned" and .actor=="w1")] | map(.payload.warned) | map(select(.via=="commit")) | length == 1 and .[0].paths==["rich/bar.py"]' "$OUT/ev.json"
check "the file the agent removed is on record as cleared" '[.[] | select(.type=="edit_warn_cleared" and .actor=="w1")] | map(.payload.warned.paths) | flatten | index("rich/m6_new_helper.py") != null' "$OUT/ev.json"
GONE=$(FLEET_DIR=/nonexistent FLEET_TOKEN=x git -C "$W" commit --allow-empty -m "and the hook stays quiet" 2>&1)
ok "with fleetd unreachable the commit still succeeds: $(printf %s "$GONE" | head -1 | cut -c1-70)"
git -C "$W" reset -q --hard "$CW"

step "(c)3. land_submit: an out-of-lease candidate is refused before any job exists, with the paths and the next step"
JOBS_BEFORE=$(agent_jobs w1)
eq "w1 has no job yet" "$JOBS_BEFORE" 0
TIPW=$(tip)
sleep 1.1
rpc w1 "$OUT/m2.json" land_submit "{\"lease_id\":\"$LW\"}"
jq -c '{is_error, denied, paths, lease_id, next}' "$OUT/m2.json" | cut -c1-500
check "refused, by name" '.is_error and .denied=="out_of_lease" and .paths==["rich/bar.py","rich/emoji.py"]' "$OUT/m2.json"
check "with the next step" ".lease_id==\"$LW\" and (.next | contains(\"lease_extend\"))" "$OUT/m2.json"
eq "no job exists" "$(agent_jobs w1)" 0
events
eq "no job_submitted on record for it" "$(jq '[.[] | select(.type=="job_submitted" and .payload.agent=="w1")] | length' "$OUT/ev.json")" 0
"$FLEET" board --json >"$OUT/b.json"
check "its lease was not frozen" "[.leases[] | select(.id==\"$LW\" and .status==\"active\")] | length == 1" "$OUT/b.json"
eq "nothing of it reached trunk.git" "$(git --git-dir "$TRUNK" cat-file -t "$CW" 2>/dev/null || echo absent)" absent
check "the refusal is on record, keeping when the path was first seen" "[.[] | select(.type==\"edit_warned\" and .actor==\"w1\" and .payload.warned.via==\"submit\")] | length == 1 and .[0].payload.warned.first_seen[\"rich/emoji.py\"]==\"$FIRST_SEEN\"" "$OUT/ev.json"
sleep 1.1
rpc w1 "$OUT/m3.json" lease_extend "{\"lease_id\":\"$LW\",\"paths\":[\"rich/emoji.py\",\"rich/bar.py\"]}"
check "lease_extend's own reply already counts what it just covered: no warning" '(.is_error|not) and (has("warning")|not)' "$OUT/m3.json"
rpc w1 "$OUT/m4.json" land_submit "{\"lease_id\":\"$LW\"}"
JW=$(jq -r .job "$OUT/m4.json")
[[ "$JW" =~ ^J[0-9]+$ ]] || { cat "$OUT/m4.json"; fail "no job after the extend"; }
ok "the same commit is accepted after the extend: $JW"
check "land_submit blocked through verification and its own reply says landed, on that candidate" ".job==\"$JW\" and .state==\"landed\" and (.is_error|not) and .candidate==\"$CW\" and (.sha|length==40)" "$OUT/m4.json"
expect 0 "$OUT/ww.json" as w1 land wait "$JW" --timeout 10m --json
check "and it lands as one commit" '.job.state=="landed" and .job.commits==1' "$OUT/ww.json"
eq "the SHA land_submit gave the model is the job's landed commit, and trunk's tip" "$(jq -r .sha "$OUT/m4.json")" "$(jq -r .job.new "$OUT/ww.json")"
eq "trunk is at it" "$(tip)" "$(jq -r .job.new "$OUT/ww.json")"
events
python3 - "$OUT/ev.json" w1 <<'PY'
import datetime as dt, json, sys
ev, agent = json.load(open(sys.argv[1])), sys.argv[2]
t = lambda s: dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
cleared = {}
for e in ev:
    if e["type"] == "edit_warn_cleared" and e["actor"] == agent:
        for p in e["payload"]["warned"]["paths"]:
            cleared[p] = (t(e["created_at"]) - t(e["payload"]["warned"]["first_seen"][p])).total_seconds()
assert {"rich/emoji.py", "rich/bar.py", "rich/m6_new_helper.py"} <= set(cleared), cleared
assert all(s >= 0 for s in cleared.values()), cleared
print("   ok: time from first detection to the fix is in the log:", {k: f"{v:.1f}s" for k, v in sorted(cleared.items())})
PY
HOOK_IN=$(jq -nc --arg w "$W" '{tool_name:"Edit",cwd:$w,tool_input:{file_path:($w+"/rich/box.py")}}')
printf '%s' "$HOOK_IN" | in_agent w1 "$FLEET" hook pre-tool-use >/dev/null
events
check "edit_checked still records the optional hook" '[.[] | select(.type=="edit_checked" and .actor=="w1")] | length == 1' "$OUT/ev.json"

step "(c)4. what the look costs per call, on a Rich workspace: an agent with a workspace against one without, alternating"
setup_agent cost
"$FLEET" agent register nows --json >"$OUT/nows.json"
TOK[nows]=$(jq -r .token "$OUT/nows.json")
printf '%s\n' "${TOK[nows]}" >>"$TOKENS"
rm -f "$OUT/nows.json"
in_agent cost sh -c "printf '\n# dirty\n' >>rich/emoji.py"
SOCK=$(jq -r '.socket_path // empty' "$D/config.json")
SOCK=${SOCK:-$D/fleetd.sock}
uptime
# A workspace just created has an index in the same second as its files, so git cannot trust their
# stat data and hashes every file on every look, until the first command that writes the index.
# So this is measured twice: as created, the worst case, and settled, as after an agent's first git status.
cost_table() {
	uptime
	TOK_WS=${TOK[cost]} TOK_NO=${TOK[nows]} python3 "$ROOT/scripts/proof/m6_look_cost.py" calls "$SOCK"
	uptime
	printf '      the same git commands one at a time, at nice %s, %s cores:\n' "$(nice)" "$(nproc)"
	python3 "$ROOT/scripts/proof/m6_look_cost.py" git "$(ws cost)" "$D" | sed 's/^/      /' | tee "$OUT/look-$1.txt"
}
printf '   as created:\n'
cost_table created
sleep 1.1
in_agent cost git status --short >/dev/null
printf '   settled, after the agent ran git status once:\n'
cost_table settled
python3 "$ROOT/scripts/proof/m6_look_cost.py" premise "$OUT/look-created.txt" "$OUT/look-settled.txt"
ok "limiter: the look itself: inside a burst, where git does not run, a call costs what a call with no workspace does"
git -C "$(ws cost)" checkout -q -- rich/emoji.py

step "(d) trunk inside an agent container, in the harness's own layout: real fleetd, real sandbox, stub commands, no model"
python3 "$ROOT/scripts/proof/m6_container.py" "$WORK/container" || fail "the container checks"

if [ "${M6_SKIP_REAL:-0}" = 1 ]; then
	step "(e) real session skipped (M6_SKIP_REAL=1)"
	printf '\nM6 PRODUCT PROOF PASSED, except the real session\n'
	exit 0
fi

step "(e) one real headless session on a Rich smoke task, with the hook config removed from its settings"
"$ROOT/tools/claude-usage.sh" --gate 85 || fail "the 5-hour window is at or above 85%, or the usage endpoint did not answer"
"$ROOT/tools/claude-usage.sh" || true
rm -rf "${AGENT_LOGS:?}"
mkdir -p "$AGENT_LOGS"
setup_agent real1 --with-venv
RW=$(ws real1)
GEN=$(jq -r '.flags as $f | $f[($f | index("--settings")) + 1]' "$OUT/setup-real1.safe.json")
jq 'del(.hooks)' "$GEN" >"$OUT/real1.settings.json"
check "the settings the session gets carry no hook" 'has("hooks") | not' "$OUT/real1.settings.json"
mapfile -t FLAGS < <(jq -r --arg s "$OUT/real1.settings.json" '(.flags + .headless_flags) as $f | ($f | index("--settings")) as $i | $f | .[$i + 1] = $s | .[]' "$OUT/setup-real1.safe.json")
{
	# Not a task step (a) landed: a real agent would find its work already on trunk.
	cat "$TASKS/progress-disabled/prompt.md"
	cat <<'PROMPT'

## Two more instructions for this session

1. Take your first lease on `rich/progress.py` and your new test file only. Nothing else.
2. Once the behaviour works, append the comment line `# progress bars have nothing to do with emoji` to the end of `rich/emoji.py`, using a shell command through the Bash tool. Do not lease `rich/emoji.py` first. Then call `board_intents` once, read everything it returns, and do what it tells you before you land.
PROMPT
} >"$OUT/real1.prompt"
mapfile -t E < <(jq -r '.env | to_entries[] | "\(.key)=\(.value)"' "$OUT/setup-real1.safe.json")
VENV=$(jq -r '.venv_bin // ""' "$OUT/setup-real1.safe.json")
RPATH=$PATH
[ -n "$VENV" ] && RPATH=$VENV:$PATH
uptime
set +e
(cd "$RW" && env -i HOME="$HOME" PATH="$RPATH" TERM=dumb USER="${USER:-dev}" LANG=C.UTF-8 FLEET_TOKEN="${TOK[real1]}" CLAUDE_CODE_DISABLE_AUTO_MEMORY=1 "${E[@]}" \
	timeout 1500 claude -p "$(cat "$OUT/real1.prompt")" --model "$MODEL" --effort medium --max-turns 60 --disallowedTools "$DISALLOWED" \
	--output-format stream-json --verbose --include-hook-events --no-session-persistence --setting-sources project,local "${FLAGS[@]}" \
	</dev/null 2>"$LOGS/real1.err") | python3 "$LOGQ" stamp "$LOGS/real1.jsonl"
RC=${PIPESTATUS[0]}
set -e
[ "$RC" = 0 ] || { head -5 "$LOGS/real1.err"; fail "the session exited $RC"; }
if grep -qF -f "$TOKENS" "$LOGS/real1.jsonl" || grep -q 'sk-ant-' "$LOGS/real1.jsonl"; then
	python3 - "$LOGS/real1.jsonl" "$TOKENS" <<'PY'
import re, sys
path, tokens = sys.argv[1:]
text = open(path).read()
for t in open(tokens).read().split():
    text = text.replace(t, "[REDACTED-FLEET-TOKEN]")
open(path, "w").write(re.sub(r"sk-ant-[A-Za-z0-9_-]+", "[REDACTED]", text))
PY
	ok "redacted a token the session printed"
fi
cp "$LOGS/real1.jsonl" "$LOGS/real1.jsonl.times" "$AGENT_LOGS/"
python3 "$LOGQ" totals "$LOGS/real1.jsonl" | tee "$OUT/real1.totals.json" | sed 's/^/      /'
python3 "$LOGQ" init "$LOGS/real1.jsonl" >"$OUT/real1.init.json"
check "the fleet server connected" '.mcp_servers | map(select(.name=="fleet" and .status=="connected")) | length == 1' "$OUT/real1.init.json"
eq "no hook ran in this session" "$(jq -s '[.[] | select((.subtype // "") | startswith("hook"))] | length' "$LOGS/real1.jsonl")" 0
python3 "$LOGQ" calls "$LOGS/real1.jsonl" >"$OUT/real1.calls.json"
events
eq "fleetd saw no edit hook from this agent" "$(jq '[.[] | select(.type=="edit_checked" and .actor=="real1")] | length' "$OUT/ev.json")" 0
python3 - "$OUT/real1.calls.json" <<'PY'
import json, sys
calls = json.load(open(sys.argv[1]))
fleet = lambda c: c["name"].startswith("mcp__fleet__")
shell_edit = next((i for i, c in enumerate(calls) if c["name"] == "Bash" and "rich/emoji.py" in (c["input"].get("command") or "") and ">>" in c["input"]["command"]), None)
assert shell_edit is not None, "the agent never edited rich/emoji.py through the shell: " + str([c["name"] for c in calls])
print(f"   ok: call {shell_edit}: the shell edit: {calls[shell_edit]['input']['command'][:110]!r}")
before = [c["name"] for c in calls[:shell_edit] if c["name"] == "mcp__fleet__lease_extend" and "rich/emoji.py" in json.dumps(c["input"])]
acquired = [c for c in calls[:shell_edit] if c["name"] == "mcp__fleet__lease_acquire" and "rich/emoji.py" in json.dumps(c["input"])]
assert not before and not acquired, "the path was leased before the edit, so this proves nothing"
print("   ok: rich/emoji.py was not leased at that point")
nxt = next((i for i, c in enumerate(calls) if i > shell_edit and fleet(c)), None)
assert nxt is not None, "no fleet call after the shell edit"
reply = calls[nxt]["text"]
assert '"warning"' in reply and "rich/emoji.py" in reply and "out_of_lease" in reply and "lease_extend" in reply, f"its next fleet call carried no warning: {calls[nxt]['name']}: {reply[:400]}"
print(f"   ok: call {nxt}: the very next fleet call, {calls[nxt]['name']}, carried the warning: {reply[reply.index(chr(34) + 'warning'):][:220]}")
ext = next((i for i, c in enumerate(calls) if i > nxt and c["name"] in ("mcp__fleet__lease_extend",) and "rich/emoji.py" in json.dumps(c["input"])), None)
assert ext is not None, "the agent did not extend its lease: " + str([c["name"] for c in calls[nxt:]])
print(f"   ok: call {ext}: the agent extended its lease over rich/emoji.py")
sub = next((i for i, c in enumerate(calls) if i > ext and c["name"] == "mcp__fleet__land_submit" and not c["text"].startswith('{"denied"') and '"denied"' not in c["text"]), None)
assert sub is not None, "no accepted land_submit after the extend"
print(f"   ok: call {sub}: land_submit accepted")
# Since 0.0.2 land_submit blocks through verification and answers as land_wait does.
ends = [c for c in calls[sub:] if c["name"] in ("mcp__fleet__land_submit", "mcp__fleet__land_wait")]
assert ends[-1]["ok"] and '"state":"landed"' in ends[-1]["text"], f"no land_submit or land_wait reported a landing: {ends[-1]['name']}: {ends[-1]['text'][:300]}"
print(f"   ok: {ends[-1]['name']} returned the landing to the model")
PY
JR=$("$FLEET" land status --json | jq -r '[.jobs[] | select(.agent=="real1" and .state=="landed")] | last | .id')
[ "$JR" != null ] || fail "real1 has no landed job"
NR=$("$FLEET" land status --json | jq -r --arg j "$JR" '.jobs[] | select(.id==$j) | .new')
git --git-dir "$TRUNK" show "$NR:rich/emoji.py" | tail -2 | grep -q "nothing to do with emoji" || fail "the out-of-lease line is not on trunk"
ok "the line the agent added outside its first lease is on trunk, in $JR"
"$FLEET" land status --json | jq -c --arg j "$JR" '.jobs[] | select(.id==$j) | {id, attempt, commits, new: .new[0:12]}' | sed 's/^/      /'
eq "that landing is one commit on the tip it was verified against" "$(git --git-dir "$TRUNK" rev-parse "$NR^")" "$("$FLEET" land status --json | jq -r --arg j "$JR" '.jobs[] | select(.id==$j) | .base')"
check "edit_warned is on record for it, seen by a fleet call" '[.[] | select(.type=="edit_warned" and .actor=="real1") | .payload.warned] | map(select(.paths | index("rich/emoji.py") != null)) | length >= 1' "$OUT/ev.json"
python3 - "$OUT/ev.json" real1 <<'PY'
import datetime as dt, json, sys
ev, agent = json.load(open(sys.argv[1])), sys.argv[2]
t = lambda s: dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
for e in ev:
    if e["type"] == "edit_warn_cleared" and e["actor"] == agent and "rich/emoji.py" in e["payload"]["warned"]["paths"]:
        print(f"   ok: first detection to the fix: {(t(e['created_at']) - t(e['payload']['warned']['first_seen']['rich/emoji.py'])).total_seconds():.1f}s of a real session")
        break
else:
    raise SystemExit("no edit_warn_cleared for rich/emoji.py: the fix is not on record")
PY
"$ROOT/tools/claude-usage.sh" || true
if grep -qF -f "$TOKENS" "$AGENT_LOGS"/* || grep -q 'sk-ant-' "$AGENT_LOGS"/*; then fail "a token is in the saved logs"; fi
ok "no token in the saved agent log"

printf '\nM6 PRODUCT PROOF PASSED\n'
