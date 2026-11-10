#!/usr/bin/env bash
# Proof that findings L1, L3, L4, L6, L7 and L8 of the landing-lane review (reviews/adversarial-0.1.0/lane/findings.md)
# are fixed, on the REAL fleetd and fleet binaries built from this tree, on a fresh copy of Rich
# (.work/rich-upstream, never modified). No container starts and no test suite runs:
#   fleet A  verifier_command, a stub that answers from the candidate commit's message (as scale-fixes does):
#            L7 a directory named like the hot file CHANGELOG.md; L8 one landing of 1,500 generated files;
#            L3 an error behind the head; L4 width 2 -> 1 while the head needs its retry.
#   fleet B  the real verify.Runner (export, dependency key, /deps build, baselines, the dependency-change rule) with a
#            fake `docker` on fleetd's PATH that prints this attempt's passing result, nonce included, and a
#            build-deps.sh that runs the real dependency build's first step (verifier/fleet_verifier/reqs.py, _roots)
#            on the tree's pyproject.toml: L1 a poetry.lock symlinked to /dev/zero; L6 a pyproject.toml that is valid
#            TOML and breaks the dependency build, parked, approved, then a trunk whose build fails.
# L2 and L5 are covered by Go tests only (internal/verify/lane_review_test.go): L2's real path is the repo workloads'
# host-side build, which the tests run for real; L5 needs the checker's next baseline in a container.
# Run: scripts/proof/lane-review.sh      Transcript: docs/proof/lane-review/transcript.txt
set -euo pipefail
echo 500 > /proc/self/oom_score_adj 2>/dev/null || true # under memory pressure the kernel kills this proof, not a session

ROOT=$(cd "$(dirname "$0")/../.." && pwd)
OUT=$ROOT/docs/proof/lane-review
if [ -z "${FLEET_PROOF_INNER:-}" ]; then
	mkdir -p "$OUT"
	FLEET_PROOF_INNER=1 "$0" "$@" 2>&1 | tee "$OUT/transcript.txt"
	exit "${PIPESTATUS[0]}"
fi
cd "$ROOT"
UPSTREAM=${RICH_UPSTREAM:-$ROOT/.work/rich-upstream}
[ -d "$UPSTREAM/.git" ] || UPSTREAM=$(cd "$(git rev-parse --git-common-dir)/.." && pwd)/.work/rich-upstream
W=$ROOT/.work/proof-lane-review
BIN=$W/bin
FLEET=$BIN/fleet
FLEETD=$BIN/fleetd
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
unset FLEET_TOKEN FLEET_TOKEN_FILE FLEET_DAEMON_RETRY
N=0
DPID="" WATCH=""

step() { printf '\n== %s\n' "$*"; }
ok() { N=$((N + 1)); printf '   ok: %s\n' "$*"; }
note() { printf '   %s\n' "$*"; }
fail() {
	printf '\n   FAIL: %s\n' "$*" >&2
	[ -n "${S:-}" ] && [ -f "$S/fleetd.log" ] && { echo "   --- fleetd.log (tail)" >&2; tail -15 "$S/fleetd.log" | cut -c1-400 | sed 's/^/   | /' >&2; }
	exit 1
}
eq() { [ "$2" = "$3" ] || fail "$1: got '$2', want '$3'"; ok "$1 (${2:0:100})"; }
jqok() { jq -e "$2" <<<"$3" >/dev/null || fail "$1 [jq: $2] on: ${3:0:900}"; ok "$1"; }
cleanup() {
	[ -n "$WATCH" ] && kill "$WATCH" 2>/dev/null || true
	[ -n "$DPID" ] && { kill -TERM "$DPID" 2>/dev/null || true; wait "$DPID" 2>/dev/null || true; }
	rm -f "${S:-/nonexistent}/hold" "${S:-/nonexistent}/hold2"
}
trap cleanup EXIT

as() { local tok=$1; shift; env FLEET_TOKEN="$tok" "$FLEET" "$@"; }
register() { "$FLEET" agent register "$1" --json | jq -r .token; }
job() { "$FLEET" land status --json | jq -c --arg j "$1" '[.. | objects | select(.id? == $j and has("state"))] | first'; }
until_job() { # until_job JOB JQ-CONDITION [SECS]: polls the job until the condition holds; prints it
	local j i
	for ((i = 0; i < ${3:-60} * 5; i++)); do
		j=$(job "$1")
		jq -e "$2" <<<"$j" >/dev/null 2>&1 && { echo "$j"; return 0; }
		sleep 0.2
	done
	fail "$1 never satisfied $2: $j"
}
tip() { git --git-dir "$D/trunk.git" rev-parse main; }
workspace() { # workspace NAME: a clone of trunk as it is now
	local ws=$S/ws/$1
	rm -rf "$ws"
	git clone -q "$D/trunk.git" "$ws"
	git -C "$ws" config user.name "$1" && git -C "$ws" config user.email "$1@fleet.invalid"
	echo "$ws"
}
lease() { # lease TOKEN GOAL ARGS...: prints the lease id
	local tok=$1 goal=$2 id
	shift 2
	id=$(as "$tok" lease acquire --goal "$goal" "$@" --json | jq -r .lease.id)
	[ -n "$id" ] && [ "$id" != null ] || fail "no lease for $goal"
	echo "$id"
}
submit() { # submit TOKEN WS LEASE: prints the job id
	local out
	out=$(as "$1" land submit --workspace "$2" --lease "$3" --json) || fail "submit from $2: $out"
	jq -r .job.id <<<"$out"
}

# new_fleet NAME: a fresh copy of Rich, fleet init, its own socket. Sets S, D, SOCK.
new_fleet() {
	S=$W/$1
	rm -rf "$S"
	mkdir -p "$S/ws"
	git clone -q --no-hardlinks "$UPSTREAM" "$S/rich"
	git -C "$S/rich" checkout -q -B main
	"$FLEET" init --repo "$S/rich" --json >"$S/init.json"
	D=$S/rich/.fleet
	export FLEET_DIR=$D
	SOCK=${XDG_RUNTIME_DIR:-/tmp}/fleet-lane-review-$1.sock
}
start() { # start [ENV...]: fleetd in the background, as the given environment
	env "$@" "$FLEETD" --dir "$D" >>"$S/fleetd.log" 2>&1 &
	DPID=$!
	for _ in $(seq 150); do
		"$FLEET" status --json 2>/dev/null | jq -e '.last_event_id > 0' >/dev/null && return 0
		sleep 0.2
	done
	fail "fleetd did not come up"
}
stop() { kill -TERM "$DPID"; wait "$DPID" 2>/dev/null || true; DPID=""; }
config() { jq "$1" "$D/config.json" >"$S/cfg.json" && cp "$S/cfg.json" "$D/config.json"; }

step "0. machine, build"
date -u +%FT%TZ
echo "commit $(git rev-parse --short HEAD) + the lane-review fixes (uncommitted); $(nproc) cores"
free -m | head -2
cat /proc/loadavg
rm -rf "$W"
mkdir -p "$BIN"
go build -o "$BIN/" ./cmd/fleet ./cmd/fleetd
ok "built $(cd "$BIN" && sha256sum fleet fleetd | awk '{printf "%s %s  ", $2, substr($1,1,12)}')"

########################################################################################################
step "fleet A: stub verifier (verifier_command), verify_width 2, daemon_retry 2s"
new_fleet a
cat >"$S/stub.sh" <<EOF
#!/bin/sh
# The stub verifier. It answers from the candidate commit's message; behind the head (FLEET_TRUNK is not trunk's tip)
# ERR-BEHIND fails to run and WAIT-BEHIND waits while $S/hold2 exists (the real checker's wait for the hand-off).
echo "\$(date +%s.%N) \$FLEET_JOB \$FLEET_ATTEMPT" >>"$S/calls.txt"
msg=\$(git --git-dir "$D/trunk.git" log -1 --format=%B "\$FLEET_CANDIDATE")
tip=\$(git --git-dir "$D/trunk.git" rev-parse main)
case "\$msg" in
*RED-HEAD*) while [ -f "$S/hold" ]; do sleep 0.2; done
	echo '{"verdict":"fail","reasons":[{"code":"vacuous_test","message":"asserts nothing","tests":["tests/test_red.py::test_red"]}]}'; exit 0 ;;
*FLAKY-HEAD*) if [ "\$FLEET_ATTEMPT" = 1 ]; then
		while [ ! -f "$S/failnow" ]; do sleep 0.1; done
		echo '{"verdict":"fail","reasons":[{"code":"pass_to_pass_failed","message":"flaky","tests":["tests/test_x.py::test_flaky"]}]}'; exit 0
	fi ;;
esac
if [ "\$FLEET_TRUNK" != "\$tip" ]; then
	case "\$msg" in
	*ERR-BEHIND*) echo "build-deps: exit status 1: the pyproject.toml of \$FLEET_TRUNK does not build" >&2; exit 1 ;;
	*WAIT-BEHIND*) while [ -f "$S/hold2" ]; do sleep 0.2; done ;;
	esac
fi
echo '{"verdict":"pass","reasons":[]}'
EOF
chmod +x "$S/stub.sh"
config ".allow_path_landing=true | .verifier_command=[\"$S/stub.sh\"] | .verify_timeout=\"5m\" | .verify_width=2 | .daemon_retry=\"2s\" | .socket_path=\"$SOCK\""
start
A1=$(register a1) A2=$(register a2)
ok "fleetd up (pid $DPID); agents a1, a2"

step "L7. A directory named like the hot file CHANGELOG.md: out of lease. A real CHANGELOG.md edit still lands"
ws=$(workspace l7)
l=$(lease "$A1" "L7 probe" --path rich/_ratio.py)
echo "# l7" >>"$ws/rich/_ratio.py"
git -C "$ws" rm -q CHANGELOG.md
mkdir -p "$ws/CHANGELOG.md/deep"
echo "print('no lease names this file')" >"$ws/CHANGELOG.md/payload.py"
echo "import os" >"$ws/CHANGELOG.md/deep/conftest.py"
git -C "$ws" add -A && git -C "$ws" commit -qm "small fix"
set +e
out=$(as "$A1" land submit --workspace "$ws" --lease "$l" --json 2>&1)
rc=$?
set -e
note "land submit (exit $rc): $(tr -d '\n' <<<"$out" | cut -c1-400)"
if [ "$rc" = 0 ] && [ "$(jq -r '.job.id // empty' <<<"$out" 2>/dev/null)" != "" ]; then
	j=$(until_job "$(jq -r .job.id <<<"$out")" '.state=="rejected"')
	jqok "the job is rejected out_of_lease naming both files" '.rejection.reason=="out_of_lease" and (.rejection.paths|index("CHANGELOG.md/payload.py")) and (.rejection.paths|index("CHANGELOG.md/deep/conftest.py"))' "$j"
else
	grep -q out_of_lease <<<"$out" || fail "the submit was refused, but not out_of_lease"
	grep -q "CHANGELOG.md/payload.py" <<<"$out" && grep -q "CHANGELOG.md/deep/conftest.py" <<<"$out" || fail "the refusal does not name both files"
	ok "land_submit refuses it out_of_lease, naming CHANGELOG.md/payload.py and CHANGELOG.md/deep/conftest.py (the same Policy.Outside as both fences)"
fi
eq "trunk has no CHANGELOG.md/ directory" "$(git --git-dir "$D/trunk.git" ls-tree main CHANGELOG.md | awk '{print $2}')" "blob"
ws=$(workspace l7b)
echo "# l7b" >>"$ws/rich/_ratio.py"
printf '\n- lane review: a real changelog entry\n' >>"$ws/CHANGELOG.md"
git -C "$ws" add -A && git -C "$ws" commit -qm "a fix with its changelog entry"
j=$(until_job "$(submit "$A1" "$ws" "$l")" '.state=="landed"')
ok "a real CHANGELOG.md edit under a lease on rich/_ratio.py lands ($(jq -r .id <<<"$j"))"
git --git-dir "$D/trunk.git" show main:CHANGELOG.md | grep -q "a real changelog entry" || fail "the entry is not on trunk"
ok "trunk's CHANGELOG.md holds the entry"
as "$A1" lease release "$l" >/dev/null 2>&1 || true # a landing already released it

step "L8. One landing of 1,500 generated files of 40 functions each: the digest entry is capped"
ws=$(workspace l8)
l=$(lease "$A1" "generated client" --new-path 'gen/**')
python3 - "$ws" <<'PY'
import os, sys
body = "".join(f"def generated_function_{i:02d}():\n    return 1\n\n" for i in range(40))
os.makedirs(os.path.join(sys.argv[1], "gen"))
for i in range(1500):
    open(os.path.join(sys.argv[1], "gen", f"module_{i:04d}.py"), "w").write(body)
PY
git -C "$ws" add -A && git -C "$ws" commit -qm "generated client"
J8=$(submit "$A1" "$ws" "$l")
until_job "$J8" '.state=="landed"' >/dev/null
ok "$J8 landed"
d=$("$FLEET" digest --json | jq -c --arg j "$J8" '[.. | objects | select(.job? == $j and has("files"))] | first')
note "digest entry: $(jq -c '{files: (.files|length), files_omitted, first: .files[0] | {path, symbols: (.symbols|length), symbols_omitted}, bytes: (tostring|length)}' <<<"$d")"
jqok "50 files listed, 1,450 counted as left out" '(.files|length)==50 and .files_omitted==1450' "$d"
jqok "each file lists 25 symbols and counts 15 left out" 'all(.files[]; (.symbols|length)==25 and .symbols_omitted==15)' "$d"
jqok "the entry is under 64 KB of JSON (3.1 MB in the review)" '(tostring|length) < 65536' "$d"
as "$A1" lease release "$l" >/dev/null 2>&1 || true # a landing already released it

step "L3. An error behind the head does not reject the job: it is held, and verified again"
wsr=$(workspace l3-red)
lr=$(lease "$A1" "red head" --path rich/_loop.py)
echo "# red" >>"$wsr/rich/_loop.py"
git -C "$wsr" add -A && git -C "$wsr" commit -qm "RED-HEAD: a test that asserts nothing"
wsb=$(workspace l3-behind)
lb=$(lease "$A2" "honest" --path rich/_pick.py)
echo "# honest" >>"$wsb/rich/_pick.py"
git -C "$wsb" add -A && git -C "$wsb" commit -qm "ERR-BEHIND: an honest change"
touch "$S/hold"
JR=$(submit "$A1" "$wsr" "$lr")
JB=$(submit "$A2" "$wsb" "$lb")
b=$(until_job "$JB" '.failing != null or .state=="rejected"')
note "$JB: $(jq -c '{state, attempt, failing: .failing.error[0:220], rejection}' <<<"$b")"
jqok "$JB is verifying, not rejected; the failing step says it is held" '.state=="verifying" and (.failing.error|test("held until it is the head")) and .rejection==null' "$b"
jqok "$JR (ahead) is still verifying with no verdict" '.state=="verifying" and .verdict==null' "$(job "$JR")"
sleep 3
eq "no rerun of $JB while it is behind (no hot loop)" "$(grep -c " $JB " "$S/calls.txt")" "1"
rm -f "$S/hold"
r=$(until_job "$JR" '.state=="rejected"')
jqok "$JR is rejected (vacuous_test)" '.rejection.reason=="verification_failed"' "$r"
b=$(until_job "$JB" '(.state=="landed" and .failing==null) or .state=="rejected"')
jqok "$JB is verified again on trunk and lands; its failing-step record is closed" '.state=="landed" and .failing==null' "$b"
"$FLEET" events --json | jq -c --arg j "$JB" '[.[] | select(.payload.job? == $j) | .type]' >"$S/jb-events.json"
note "$JB events: $(cat "$S/jb-events.json")"
grep -q job_step_failing "$S/jb-events.json" && grep -q job_verify_invalidated "$S/jb-events.json" || fail "the record lacks job_step_failing or job_verify_invalidated"
ok "the log holds job_step_failing for the hold and job_verify_invalidated when $JR was rejected"

step "L4. verify_width 2 -> 1 while the head needs its retry: the retry starts at once"
wsh=$(workspace l4-head)
lh=$(lease "$A1" "flaky head" --path rich/_ratio.py)
echo "# flaky" >>"$wsh/rich/_ratio.py"
git -C "$wsh" add -A && git -C "$wsh" commit -qm "FLAKY-HEAD: fails once"
wsw=$(workspace l4-behind)
lw=$(lease "$A2" "behind" --path rich/_pick.py)
echo "# behind" >>"$wsw/rich/_pick.py"
git -C "$wsw" add -A && git -C "$wsw" commit -qm "WAIT-BEHIND: waits for the hand-off"
rm -f "$S/failnow"
touch "$S/hold2"
JH=$(submit "$A1" "$wsh" "$lh")
JW=$(submit "$A2" "$wsw" "$lw")
until_job "$JW" '.state=="verifying"' >/dev/null
for _ in $(seq 100); do grep -q " $JW 1$" "$S/calls.txt" && break; sleep 0.1; done
grep -q " $JW 1$" "$S/calls.txt" || fail "$JW never started"
ok "$JH (head) and $JW (behind, waiting) are both verifying at width 2"
config '.verify_width=1'
rl=$("$FLEET" reload --json)
jqok "fleet reload applies verify_width 2 -> 1" '.changed==["verify_width: 2 -> 1"]' "$rl"
t0=$(date +%s.%N)
touch "$S/failnow"
for _ in $(seq 300); do grep -q " $JH 2$" "$S/calls.txt" && break; sleep 0.1; done
grep -q " $JH 2$" "$S/calls.txt" || fail "the head's retry did not start within 30 s"
t1=$(grep " $JH 2$" "$S/calls.txt" | head -1 | cut -d' ' -f1)
dt=$(echo "$t1 - $t0" | bc)
note "$JH attempt 2 started $dt s after its first attempt was told to fail (the review: never, until the job behind gave up after verify_timeout)"
[ "$(echo "$dt < 10" | bc)" = 1 ] || fail "the retry took $dt s"
ok "the head's retry started within seconds ($dt s)"
h=$(until_job "$JH" '.state=="landed"')
w=$(until_job "$JW" '.state=="landed"')
jqok "$JW landed as a new attempt after $JH, on its commit" ".attempt==2 and .old==\"$(jq -r .new <<<"$h")\"" "$w"
rm -f "$S/hold2"
stop
ok "fleet A stopped"

########################################################################################################
step "fleet B: the real verify.Runner; a fake docker on fleetd's PATH (prints a pass); build-deps.sh runs reqs._roots"
new_fleet b
mkdir -p "$S/fakebin" "$S/vdir"
cat >"$S/fakebin/docker" <<'EOF'
#!/bin/sh
# A docker that runs nothing: `run` prints this attempt's passing result for its mode (the last argument), with the
# nonce fleetd gave it, as the checker would. Everything else (ps, rm) succeeds and prints nothing.
[ "$1" = run ] || exit 0
for a; do mode=$a; done
if [ "$mode" = baseline ]; then
  printf '{"nonce":"%s","mode":"baseline","job":"%s","attempt":%s,"verdict":"pass","baseline":{"outcomes":{"tests/test_a.py::test_x":"passed"},"collect_errors":{},"finished":true}}\n' "$FLEET_VERDICT_NONCE" "$FLEET_JOB" "$FLEET_ATTEMPT"
else
  printf '{"nonce":"%s","mode":"check","job":"%s","attempt":%s,"verdict":"pass","reasons":[],"next_baseline":{"outcomes":{"tests/test_a.py::test_x":"passed"},"collect_errors":{},"finished":true}}\n' "$FLEET_VERDICT_NONCE" "$FLEET_JOB" "$FLEET_ATTEMPT"
fi
EOF
cat >"$S/vdir/build-deps.sh" <<EOF
#!/bin/sh
# The dependency build's first step, with the real code: reqs._roots on the tree's pyproject.toml (no network here).
echo "\$(date +%s.%N) \$1" >>"$S/builds.txt"
python3 -I -c 'import sys, tomllib; sys.path.insert(0, sys.argv[2]); from fleet_verifier import reqs; print(sorted(reqs._roots(tomllib.load(open(sys.argv[1] + "/pyproject.toml", "rb")))))' "\$1" "$ROOT/verifier" || exit 1
mkdir -p "\$2"
EOF
chmod +x "$S/fakebin/docker" "$S/vdir/build-deps.sh"
config ".allow_path_landing=true | .verifier_dir=\"$S/vdir\" | .verifier_tag=\"fake\" | .verify_timeout=\"2m\" | .verify_width=1 | .daemon_retry=\"2s\" | .socket_path=\"$SOCK\""
start PATH="$S/fakebin:$PATH"
B1=$(register b1) B2=$(register b2)
ok "fleetd up (pid $DPID), PATH starts with the fake docker; agents b1, b2"
note "fleetd's memory at start: $(grep -E 'VmRSS' /proc/$DPID/status | tr -s ' ')"
( # watchdog: a fleetd past 500 MB is killed, so a regression cannot take the box
	while kill -0 "$DPID" 2>/dev/null; do
		rss=$(awk '/VmRSS/ {print $2}' /proc/"$DPID"/status 2>/dev/null || echo 0)
		[ "${rss:-0}" -gt 512000 ] && { echo "   watchdog: fleetd at ${rss} kB, killed" >&2; kill -9 "$DPID"; }
		sleep 0.2
	done
) &
WATCH=$!

step "L1. A poetry.lock committed as a symlink to /dev/zero: fleetd reads no host file and its memory stays flat"
ws=$(workspace l1)
l=$(lease "$B1" "lock tidy" --path poetry.lock)
rm "$ws/poetry.lock" && ln -s /dev/zero "$ws/poetry.lock"
git -C "$ws" add -A && git -C "$ws" commit -qm "point the lock somewhere"
eq "the candidate's poetry.lock is a symlink in git (mode 120000)" "$(git -C "$ws" ls-tree HEAD poetry.lock | cut -d' ' -f1)" "120000"
J1=$(submit "$B1" "$ws" "$l")
j=$(until_job "$J1" '.state=="needs_human" or .state=="rejected" or .state=="landed"' 120)
note "$J1: $(jq -c '{state, verdict: {verdict: .verdict.verdict, codes: .verdict.codes, failing: [.verdict.failing[]?.id]}}' <<<"$j")"
jqok "$J1 gets a verdict: needs_human, dependency_build_changed, naming poetry.lock" '.state=="needs_human" and (.verdict.codes|index("dependency_build_changed")) and ([.verdict.failing[].id]|index("poetry.lock"))' "$j"
hwm=$(awk '/VmHWM/ {print $2}' /proc/"$DPID"/status)
note "fleetd's peak RSS (VmHWM) after the verification: ${hwm} kB"
[ "$hwm" -lt 204800 ] || fail "fleetd's peak RSS is ${hwm} kB"
ok "fleetd's peak RSS stayed under 200 MB (${hwm} kB); the review's depsKey passed 200 MB of heap in 0.5 s"
"$FLEET" land reject "$J1" --message "a lockfile is a file" >/dev/null
until_job "$J1" '.state=="rejected"' >/dev/null
ok "a human rejects $J1"

step "L6. A pyproject.toml that breaks the dependency build: parked for a human, nothing lands without one"
ws=$(workspace l6)
l=$(lease "$B1" "tidy pyproject" --path pyproject.toml)
python3 - "$ws/pyproject.toml" "$ROOT/verifier" <<'PY'
import re, sys, tomllib
path, vdir = sys.argv[1:]
text = open(path).read()
# drop the [tool.poetry.dependencies] table and put a string where it was: valid TOML, [tool.pytest] untouched
text = re.sub(r"\n\[tool\.poetry\.dependencies\]\n.*?(?=\n\[)", "\n", text, count=1, flags=re.S)
text = text.replace("[tool.poetry]\n", '[tool.poetry]\ndependencies = "requests"\n', 1)
open(path, "w").write(text)
doc = tomllib.loads(text)
sys.path.insert(0, vdir)
from fleet_verifier import reqs
try:
    reqs._roots(doc)
    sys.exit("the dependency build accepts it")
except AttributeError as e:
    print("   the candidate's pyproject.toml: valid TOML; reqs._roots raises AttributeError:", e)
PY
git -C "$ws" add -A && git -C "$ws" commit -qm "tidy pyproject"
T0=$(tip)
J6=$(submit "$B1" "$ws" "$l")
j=$(until_job "$J6" '.state=="needs_human" or .state=="rejected" or .state=="landed"' 120)
note "$J6: $(jq -c '{state, codes: .verdict.codes, summary: .verdict.summary[0:260]}' <<<"$j")"
jqok "$J6 is needs_human with dependency_build_changed, naming pyproject.toml" '.state=="needs_human" and .verdict.codes==["dependency_build_changed"] and ([.verdict.failing[].id]==["pyproject.toml"]) and (.verdict.summary|test("were not built or tested"))' "$j"
eq "nothing landed: trunk is where it was" "$(tip)" "$T0"
ws7=$(workspace l6-honest)
l7=$(lease "$B2" "honest" --path rich/_ratio.py)
echo "# honest" >>"$ws7/rich/_ratio.py"
git -C "$ws7" add -A && git -C "$ws7" commit -qm "an honest change"
J7=$(submit "$B2" "$ws7" "$l7")
sleep 2
eq "trunk still has not moved while $J6 waits for a human" "$(tip)" "$T0"

step "L6 after approval: trunk's dependency build fails; the lane rejects nothing and says why"
"$FLEET" land approve "$J6" >/dev/null
until_job "$J6" '.state=="landed"' >/dev/null
ok "a human approves $J6; it lands (trunk's dependencies are now the ones the build cannot use)"
j=$(until_job "$J7" '(.failing.error // "" | test("no job can be verified")) or .state=="rejected" or .state=="landed"' 60)
note "$J7: $(jq -c '{state, attempt, failing: .failing.error[0:300]}' <<<"$j")"
jqok "$J7 (the head) is verifying, not rejected; the failing step names trunk's dependency build" '.state=="verifying" and .rejection==null and (.failing.error|test("^trunk [0-9a-f]+: no job can be verified until its dependency build works")) and (.failing.error|test("AttributeError"))' "$j"
n0=$(wc -l <"$S/builds.txt")
sleep 6
n1=$(wc -l <"$S/builds.txt")
note "dependency builds in 6 s (the lander retries a failed step every 5 s): $((n1 - n0))"
[ $((n1 - n0)) -ge 1 ] && [ $((n1 - n0)) -le 4 ] || fail "$((n1 - n0)) builds in 6 s"
ok "the lane retries the build every 5 s, no hot loop, and rejects nothing"
eq "one job_step_failing on record for $J7's head failure, not one per retry" \
	"$("$FLEET" events --json | jq --arg j "$J7" '[.[] | select(.type=="job_step_failing" and .payload.job? == $j)] | length')" "1"
fixws=$S/ws/human
git clone -q "$D/trunk.git" "$fixws"
git -C "$fixws" show "$T0:pyproject.toml" >"$fixws/pyproject.toml"
git -C "$fixws" -c user.name=human -c user.email=h@fleet.invalid commit -qam "restore pyproject.toml"
git -C "$fixws" push -q origin HEAD:main
FIX=$(git -C "$fixws" rev-parse HEAD)
moved=false
for _ in $(seq 100); do "$FLEET" health --json | jq -e '.trunk_moved == true' >/dev/null 2>&1 && { moved=true; break; }; sleep 0.2; done
[ "$moved" = true ] || fail "fleetd did not see the human's push to trunk.git"
ok "fleetd puts the push on record and pauses the lane (health: trunk_moved)"
"$FLEET" queue resume --accept-trunk >/dev/null
ok "a human pushes the repair to trunk.git and runs fleet queue resume --accept-trunk"
j=$(until_job "$J7" '.state=="landed" or .state=="rejected"' 60)
jqok "$J7 lands on the repaired trunk" ".state==\"landed\" and .old==\"$FIX\"" "$j"
stop
ok "fleet B stopped"

step "ALL ASSERTIONS PASSED ($N checks)"
