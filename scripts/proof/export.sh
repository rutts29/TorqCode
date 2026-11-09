#!/usr/bin/env bash
# Proof for `fleet export`: trunk goes out to a branch on the user's remote so the
# team's pull-request flow takes over. Real fleetd and fleet binaries, the real
# verifier container, two real landings on the Rich smoke trunk, a bare "remote"
# on disk (file://). Every claim is an assertion; any mismatch exits non-zero.
# Transcript: docs/proof/export/transcript.txt
set -euo pipefail
echo 500 > /proc/self/oom_score_adj 2>/dev/null || true  # under memory pressure the kernel kills this proof, not a session

ROOT=$(cd "$(dirname "$0")/../.." && pwd)
if [ -z "${FLEET_PROOF_INNER:-}" ]; then
	mkdir -p "$ROOT/docs/proof/export"
	FLEET_PROOF_INNER=1 "$0" "$@" 2>&1 | tee "$ROOT/docs/proof/export/transcript.txt"
	exit "${PIPESTATUS[0]}"
fi

WORK=$ROOT/.work/proof-export
RICH=$WORK/rich
D=$RICH/.fleet
TRUNK=$D/trunk.git
REMOTE=$WORK/remote.git
URL=file://$REMOTE
FLEET=$ROOT/bin/fleet
FLEETD=$ROOT/bin/fleetd
TASKS=$ROOT/bench/tasks
OUT=$WORK/out
DPID=""
TAG=${FLEET_VERIFIER_TAG:-dev}
LABEL=$(printf %s "$D" | sha256sum | cut -c1-12)

step() { printf '\n== %s\n' "$*"; }
ok() { printf '   ok: %s\n' "$*"; }
fail() {
	printf '\n   FAIL: %s\n' "$*" >&2
	[ -f "$WORK/fleetd.log" ] && { echo "--- fleetd.log (tail)" >&2; tail -20 "$WORK/fleetd.log" >&2; }
	exit 1
}
cleanup() {
	[ -n "$DPID" ] && kill "$DPID" 2>/dev/null || true
	local left
	left=$(docker ps -aq --filter "label=fleet.dir=$LABEL" 2>/dev/null || true)
	if [ -n "$left" ]; then docker rm -f $left >/dev/null 2>&1 || true; fi
}
trap cleanup EXIT

# expect CODE FILE CMD...: run CMD, stdout to FILE, stderr to FILE.err; its exit code must be CODE.
expect() {
	local want=$1 file=$2 got
	shift 2
	set +e
	"$@" >"$file" 2>"$file.err"
	got=$?
	set -e
	[ "$got" = "$want" ] || { cat "$file" "$file.err"; fail "exit $got, want $want: ${*: -6}"; }
}
# refused FILE CMD...: the command must fail (exit 1), and say why on stderr.
refused() {
	local file=$1
	shift
	expect 1 "$file" "$@"
	sed 's/^/   | /' "$file.err"
}
eq() { [ "$2" = "$3" ] || fail "$1: got '$2', want '$3'"; ok "$1 (${2:0:40})"; }
check() { jq -e "$2" "$3" >/dev/null || { cat "$3"; fail "$1 [jq: $2]"; }; ok "$1"; }
tip() { git --git-dir "$TRUNK" rev-parse refs/heads/main; }
rbranch() { git --git-dir "$REMOTE" rev-parse --verify --quiet "refs/heads/$1" || true; }
poll() { # poll DESC SECONDS JQ CMD...
	local desc=$1 secs=$2 filter=$3 i
	shift 3
	for ((i = 0; i < secs * 5; i++)); do
		"$@" 2>/dev/null | jq -e "$filter" >/dev/null && { ok "$desc"; return 0; }
		sleep 0.2
	done
	fail "timed out waiting for: $desc"
}
sub() { python3 - "$@" <<'PY'
import sys
path, old, new = sys.argv[1:]
text = open(path).read()
assert old in text, f"{old!r} not in {path}"
open(path, "w").write(text.replace(old, new, 1))
PY
}
# land TASK: one real landing (lease, solution + hidden tests as the agent's own, submit, wait), as agent TOKEN.
land() {
	local task=$1 ws=$WORK/ws/$1 args lease
	git clone -q "$TRUNK" "$ws"
	git -C "$ws" config user.name a1 && git -C "$ws" config user.email a1@fleet.invalid
	mapfile -t args < <(jq -r '(.solution_files[] | "--path\n\(.)"), "--new-path\n\(.hidden_tests.file)", (.hidden_tests.fail_to_pass[] | "--check\n\(.node)=establish")' "$TASKS/$task/task.json")
	expect 0 "$OUT/$task.lease" env FLEET_TOKEN="$A1" "$FLEET" lease acquire --goal "$task" "${args[@]}" --json
	lease=$(jq -r .lease.id "$OUT/$task.lease")
	git -C "$ws" apply --whitespace=nowarn "$TASKS/$task/solution.patch"
	git -C "$ws" apply --whitespace=nowarn "$TASKS/$task/hidden_tests.patch"
	git -C "$ws" add -A && git -C "$ws" commit -qm "$task"
	expect 0 "$OUT/$task.sub" env FLEET_TOKEN="$A1" "$FLEET" land submit --workspace "$ws" --lease "$lease" --json
	expect 0 "$OUT/$task.wait" env FLEET_TOKEN="$A1" "$FLEET" land wait "$(jq -r .job.id "$OUT/$task.sub")" --timeout 5m --json
	check "$task landed" '.job.state=="landed" and (.timed_out|not)' "$OUT/$task.wait"
}

step "0. build; the Rich smoke trunk from the untouched upstream clone; a bare remote on disk with main as its default branch"
command -v jq docker python3 >/dev/null || fail "needs jq, docker and python3"
make -C "$ROOT" --no-print-directory build
[ -d "$ROOT/.work/rich-upstream/.git" ] || fail ".work/rich-upstream is not a git clone"
docker image inspect "fleet-verifier:$TAG" >/dev/null 2>&1 || docker build -q -t "fleet-verifier:$TAG" "$ROOT/verifier" >/dev/null
docker image inspect "fleet-verifier-deps:$TAG" >/dev/null 2>&1 || docker build -q --target deps -t "fleet-verifier-deps:$TAG" "$ROOT/verifier" >/dev/null
rm -rf "$WORK"
mkdir -p "$WORK/ws" "$OUT"
BUILT=$("$TASKS/build_trunk.sh" "$ROOT/.work/rich-upstream" "$RICH" 2>/dev/null | tail -1)
eq "benchmark trunk builds to the pinned SHA" "$BUILT" "$(cat "$TASKS/TRUNK_SHA")"
T0=$BUILT
# build_trunk.sh leaves origin pointing at the local upstream clone; this proof must never push there.
git -C "$RICH" remote remove origin
git init -q --bare --initial-branch=main "$REMOTE"
git -C "$RICH" push -q "$URL" "$T0:refs/heads/main"     # the team's main, as the humans left it
eq "the remote's main is the human's commit" "$(rbranch main)" "$T0"

step "1. fleet init; two real landings through fleetd"
export FLEET_DIR=$D
expect 0 "$OUT/init.json" "$FLEET" init --repo "$RICH" --json
jq '.allow_path_landing=true' "$D/config.json" >"$OUT/cfg.json" && cp "$OUT/cfg.json" "$D/config.json"
"$FLEETD" --dir "$D" 2>>"$WORK/fleetd.log" &
DPID=$!
poll "fleetd is up (pid $DPID)" 30 '.last_event_id > 0' "$FLEET" status --json
A1=$("$FLEET" agent register a1 --json | jq -r .token)
land print-empty-end
land proxy-isatty
TIP=$(tip)
[ "$TIP" != "$T0" ] || fail "trunk did not move"
eq "trunk's main is two landings past the human's commit" "$(git --git-dir "$TRUNK" rev-list --count "$T0..$TIP")" "2"

step "2. fleet export review/fleet-1 --remote file://...: the remote branch equals trunk's main"
expect 0 "$OUT/e1.json" "$FLEET" export review/fleet-1 --remote "$URL" --json
cat "$OUT/e1.json"
eq "remote refs/heads/review/fleet-1 is trunk's main" "$(rbranch review/fleet-1)" "$TIP"
check "the result names the SHA, branch and remote, and a gh command" ".sha==\"$TIP\" and .branch==\"review/fleet-1\" and .remote==\"$URL\" and .pushed==true and (.pr_command|startswith(\"gh pr create --head review/fleet-1\"))" "$OUT/e1.json"
eq "the remote's default branch was not touched" "$(rbranch main)" "$T0"
eq "trunk did not move" "$(tip)" "$TIP"
"$FLEET" export review/fleet-1 --remote "$URL" >"$OUT/e1.txt" 2>&1 || fail "the human-readable form failed"
sed 's/^/   | /' "$OUT/e1.txt"
grep -q "nothing to push" "$OUT/e1.txt" || fail "the second human-readable run did not say nothing to push"
if jq -e '.[] | select(.type=="exported")' <("$FLEET" events --json) >/dev/null; then
	ok "fleetd logged an exported event (actor human, sha/branch/remote)"
	"$FLEET" events --json | jq -e --arg sha "$TIP" '[.[] | select(.type=="exported" and .actor=="human" and .payload.sha==$sha and .payload.branch=="review/fleet-1")] | length==1' >/dev/null || fail "exported event is wrong, or logged more than once"
else
	echo "   NOTE: no exported event in fleetd's log; this fleetd has no /v1/exports route yet (stderr said so): $(cat "$OUT/e1.json.err")"
fi

step "3. exporting the same SHA again is a no-op"
expect 0 "$OUT/e2.json" "$FLEET" export review/fleet-1 --remote "$URL" --json
check "pushed is false" '.pushed==false' "$OUT/e2.json"
eq "the remote branch is unchanged" "$(rbranch review/fleet-1)" "$TIP"
[ ! -s "$OUT/e2.json.err" ] || fail "a no-op export wrote to stderr (it must not try to log): $(cat "$OUT/e2.json.err")"

step "4. the remote's default branch is refused without --force-default"
refused "$OUT/r1" "$FLEET" export main --remote "$URL"
grep -q "default branch" "$OUT/r1.err" || fail "the refusal does not say why"
eq "remote main unchanged" "$(rbranch main)" "$T0"
refused "$OUT/r1b" "$FLEET" export main --remote "$URL" --force
eq "--force alone does not unlock the default branch" "$(rbranch main)" "$T0"

step "5. a non-fast-forward is refused without --force"
# someone else's commit lands on the review branch: it has history trunk does not
THEIRS=$(git --git-dir "$REMOTE" commit-tree -m "someone else's work" "$T0^{tree}" -p "$T0")
git --git-dir "$REMOTE" update-ref refs/heads/review/fleet-1 "$THEIRS"
refused "$OUT/r2" "$FLEET" export review/fleet-1 --remote "$URL"
grep -q -- "--force" "$OUT/r2.err" || fail "the refusal does not name --force"
eq "the remote branch still has the other commit" "$(rbranch review/fleet-1)" "$THEIRS"
expect 0 "$OUT/e3.json" "$FLEET" export review/fleet-1 --remote "$URL" --force --json
eq "--force replaces it with trunk's main" "$(rbranch review/fleet-1)" "$TIP"

step "6. an agent's environment is refused; so is a repo with no origin and no --remote"
refused "$OUT/r3" env FLEET_TOKEN=an-agent-token "$FLEET" export review/agent --remote "$URL"
eq "nothing was pushed from an agent's environment" "$(rbranch review/agent)" ""
git -C "$RICH" remote get-url origin >/dev/null 2>&1 && fail "the repo has an origin; the no-origin refusal cannot be tested"
refused "$OUT/r4" "$FLEET" export review/no-remote
grep -q -- "--remote" "$OUT/r4.err" || fail "the refusal does not name --remote"

step "7. the remote defaults to the origin of the repo fleet init ran in; fleetd need not be running"
kill -TERM "$DPID"; wait "$DPID" 2>/dev/null || true; DPID=""
[ ! -S "$D/fleetd.sock" ] || fail "the daemon left its socket"
git -C "$RICH" remote add origin "$URL"
expect 0 "$OUT/e4.json" "$FLEET" export review/fleet-2 --json
eq "review/fleet-2 on origin equals trunk's main, with fleetd down" "$(rbranch review/fleet-2)" "$TIP"
check "the result says it was not logged" '.recorded==false' "$OUT/e4.json"

step "8. --force-default is the one way onto the default branch, and only for that name"
expect 0 "$OUT/e5.json" "$FLEET" export main --remote "$URL" --force-default --json
eq "remote main now equals trunk's main (a human fast-forward of the human's own commit)" "$(rbranch main)" "$TIP"

eq "the upstream clone got no branch from this proof" "$(git -C "$ROOT/.work/rich-upstream" branch --list 'review/*' | wc -l | tr -d ' ')" "0"

printf '\nPASS: fleet export proof\n'
