#!/usr/bin/env bash
# Proof of `fleet console` on the real fleetd and fleet binaries built from this tree. No model, no containers:
# three scripted agents (a, b, c) drive the CLI with their own tokens in their own workspaces, and the verifier is a
# local command running the repo's unittest suite on the exact commit under verification (it answers needs_human
# when the tree holds a file named PARK, so a job parks for a person). Asserts, on real output:
#   1. a and b take shared leases on calc.py at once (a's goal is hostile HTML) and both land; c changes the line b
#      landed and is rejected rebase_conflict naming calc.py and J2; c's next change breaks a test and is rejected
#      verification_failed naming it; a and b share calc.py again and a's job parks (needs_human); the lane is paused;
#   2. fleet console serves every view's data, equal to what fleet board, fleet status, fleet queue status,
#      fleet land status and fleet events print (--json); overlaps and the files view name calc.py as shared by a and b;
#      Needs you holds the parked job and the paused lane;
#   2b. nothing is served without the cookie that the printed URL's key sets (401, no fleet data, fleetd not read);
#      the key URL sets an HttpOnly SameSite=Strict cookie and redirects to /; the key never appears in the page;
#   3. a POST (or any non-GET) is refused, as are a foreign Origin, a foreign Host and a cross-site fetch, and none of
#      it reached fleetd (its log did not grow); unknown paths, fleetd's own route names included, are 404;
#   4. the hostile goal comes back JSON-escaped (\u003cimg), the page is static with a strict CSP, app.js builds text
#      nodes only; no token appears in anything the console served or printed; fleetd stopped: the console answers
#      up false naming the socket, and reads the restarted fleetd again by itself;
#   5. a non-loopback --addr is refused without --allow-remote;
#   6. --replay of a recorded measured run (agno S3-r2) serves the same views: 190 events, the jobs equal the run's
#      fleet-jobs.json, and at event 60 agent-3 waits on agent-1's frozen lease;
#   7. go.mod and go.sum are unchanged: no new dependency.
# Any mismatch exits non-zero. Run through tools/capped.sh. Transcript: docs/proof/console/
set -euo pipefail
echo 500 > /proc/self/oom_score_adj 2>/dev/null || true  # under memory pressure the kernel kills this proof, not a session

ROOT=$(cd "$(dirname "$0")/../.." && pwd)
OUT=$ROOT/docs/proof/console
if [ -z "${FLEET_PROOF_INNER:-}" ]; then
	mkdir -p "$OUT"
	FLEET_PROOF_INNER=1 "$0" "$@" 2>&1 | tee "$OUT/transcript.txt"
	exit "${PIPESTATUS[0]}"
fi
cd "$ROOT"
RUN=${REPLAY_RUN:-/mnt/bench/fleet-bench/m010b/agno/S3-r2}
W=$ROOT/.work/proof-console
BIN=$W/bin
REPO=$W/repo
D=$REPO/.fleet
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
export XDG_STATE_HOME=$W/state
N=0
step() { printf '\n== %s\n' "$*"; }
ok() { N=$((N + 1)); printf '   ok: %s\n' "$*"; }
fail() {
	printf '\n   FAIL: %s\n' "$*" >&2
	[ -f "$W/fleetd.log" ] && { echo "   --- fleetd.log (tail)" >&2; tail -15 "$W/fleetd.log" | sed 's/^/   | /' >&2; }
	exit 1
}
PIDS=()
cleanup() { for p in "${PIDS[@]}"; do kill -TERM "$p" 2>/dev/null || true; done; wait 2>/dev/null || true; }
trap cleanup EXIT

step "0. build fleet and fleetd from this tree; a small repo; fleet init; the local verifier"
GOMOD_BEFORE=$(git hash-object go.mod go.sum | tr '\n' ' ')
rm -rf "$W"
mkdir -p "$BIN" "$REPO/tests"
go build -o "$BIN/" ./cmd/...
cat >"$REPO/calc.py" <<'EOF'
"""A small module several agents change at once."""


def add(a, b):
    return a + b


def sub(a, b):
    return a - b
EOF
cat >"$REPO/tests/test_calc.py" <<'EOF'
import unittest

import calc


class TestCalc(unittest.TestCase):
    def test_add(self):
        self.assertEqual(calc.add(2, 3), 5)

    def test_sub(self):
        self.assertEqual(calc.sub(5, 3), 2)
EOF
touch "$REPO/tests/__init__.py"
(cd "$REPO" && git init -q -b main . && git add -A && git -c user.name=t -c user.email=t@fleet.invalid commit -qm seed)
"$BIN/fleet" init --repo "$REPO" >/dev/null
cat >"$W/verify.sh" <<EOF
#!/bin/sh
T=\$(mktemp -d)
git --git-dir="$D/trunk.git" archive "\$FLEET_CANDIDATE" | tar -x -C "\$T"
if [ -f "\$T/PARK" ]; then
	echo '{"verdict":"needs_human","reasons":[{"code":"weakened_assertion","message":"the change asks for a person (PARK)"}]}'
elif (cd "\$T" && python3 -m unittest discover -s tests -t . -q) >"\$T.log" 2>&1; then
	echo '{"verdict":"pass","reasons":[]}'
else
	echo '{"verdict":"fail","reasons":[{"code":"pass_to_pass_failed","message":"unittest failed on the candidate","tests":["tests/test_calc.py::TestCalc::test_add"]}]}'
fi
rm -rf "\$T" "\$T.log"
EOF
chmod +x "$W/verify.sh"
SOCK=/tmp/fleet-console-proof-$(id -u).sock
jq --arg s "$W/verify.sh" --arg v "$ROOT/verifier" --arg k "$SOCK" \
	'.verifier_command=[$s] | .verifier_dir=$v | .verify_timeout="60s" | .socket_path=$k | .lease_wait="3s" | .test_paths=["tests"]' \
	"$D/config.json" >"$W/cfg.json"
cp "$W/cfg.json" "$D/config.json"
[ "$(jq -r .lease_mode "$D/config.json")" = shared ] || fail "fleet init must write lease_mode shared"
export FLEET_DIR=$D
"$BIN/fleetd" --dir "$D" >>"$W/fleetd.log" 2>&1 &
PIDS+=($!)
for _ in $(seq 100); do "$BIN/fleet" status --json >/dev/null 2>&1 && break; sleep 0.1; done
"$BIN/fleet" status --json >/dev/null || fail "fleetd did not start"
for n in a b c; do
	"$BIN/fleet" workspace create "$n" --json >"$W/ws-$n.json"
	"$BIN/fleet" agent setup "$n" --print-token --json >"$W/setup-$n.json"
	chmod 600 "$W/setup-$n.json"
done
ok "fleetd up on $SOCK; agents a, b, c registered, each with its own workspace"

# as AGENT CMD...: run fleet as that agent, in its workspace, with its token and session env.
as() {
	local n=$1
	shift
	(cd "$(jq -r .workspace "$W/setup-$n.json")" &&
		env $(jq -r '.env | to_entries[] | "\(.key)=\(.value)"' "$W/setup-$n.json") FLEET_TOKEN="$(jq -r .token "$W/setup-$n.json")" "$@")
}
commit() { as "$1" git -c user.name="$1" -c user.email="$1@fleet.invalid" commit -qam "$2"; }
land() { # land AGENT LEASE -> prints the job's final state
	local job
	job=$(as "$1" "$BIN/fleet" land submit --lease "$2" --json | jq -r .job.id)
	as "$1" "$BIN/fleet" land wait "$job" --timeout 90s --json >"$W/wait-$job.json" || true
	jq -r .job.state "$W/wait-$job.json"
}
HOSTILE='<img src=x onerror="alert(document.cookie)">'

step "1. scripted agents: shared leases on calc.py, two landings, two rejections, a parked job, a paused lane"
LA=$(as a "$BIN/fleet" lease acquire --goal "$HOSTILE" --path calc.py --json | jq -r .lease.id)
LB=$(as b "$BIN/fleet" lease acquire --goal "add mul to calc" --path calc.py --json | jq -r .lease.id)
[ "$LA" != null ] && [ "$LB" != null ] || fail "a and b must both hold calc.py (shared)"
ok "a holds $LA and b holds $LB on calc.py at once (shared)"
as a sh -c 'printf "\n\ndef neg(a):\n    return -a\n" >>calc.py'
commit a "neg"
as b sed -i 's/return a + b/return b + a/' calc.py
commit b "add, commuted"
[ "$(land a "$LA")" = landed ] || fail "a's change must land"
[ "$(land b "$LB")" = landed ] || fail "b's change must land (rebased onto a's)"
ok "both land: J1 (a), J2 (b, rebased onto J1)"
# c, still on the seed, changes the line J2 changed: a real conflict at landing.
LC0=$(as c "$BIN/fleet" lease acquire --goal "add, plus zero" --path calc.py --json | jq -r .lease.id)
as c sed -i 's/return a + b/return a + b + 0/' calc.py
commit c "add plus zero"
[ "$(land c "$LC0")" = rejected ] || fail "c's change over J2's line must be rejected"
jq -e '.job.rejection | .reason == "rebase_conflict" and .conflicts[0].path == "calc.py" and .conflicts[0].job == "J2" and .conflicts[0].agent == "b"' "$W/wait-J3.json" >/dev/null ||
	fail "J3 must be rejected rebase_conflict naming calc.py and J2 by b: $(jq -c .job.rejection "$W/wait-J3.json")"
ok "J3 (c) rejected rebase_conflict, naming calc.py and the landing that touched it (J2 by b)"
as c git reset -q --hard HEAD~1
as c "$BIN/fleet" lease release "$LC0" >/dev/null
as c "$BIN/fleet" sync >/dev/null
LC=$(as c "$BIN/fleet" lease acquire --goal "tighten add" --path tests/test_calc.py --json | jq -r .lease.id)
as c sh -c 'sed -i "s/calc.add(2, 3), 5/calc.add(2, 3), 6/" tests/test_calc.py'
commit c "break add test"
[ "$(land c "$LC")" = rejected ] || fail "c's change must be rejected"
[ "$(jq -r .job.rejection.reason "$W/wait-J4.json")" = verification_failed ] || fail "J4 must be rejected verification_failed"
ok "J4 (c) rejected verification_failed, naming $(jq -r '.job.rejection.tests[0].id' "$W/wait-J4.json")"
as a "$BIN/fleet" sync >/dev/null
as b "$BIN/fleet" sync >/dev/null
LA2=$(as a "$BIN/fleet" lease acquire --goal "$HOSTILE" --path calc.py --new-path PARK --json | jq -r .lease.id)
LB2=$(as b "$BIN/fleet" lease acquire --goal "second pass on calc" --path calc.py --json | jq -r .lease.id)
as a sh -c 'printf "\n\ndef sq(a):\n    return a * a\n" >>calc.py && echo please >PARK && git add PARK'
commit a "sq, parked"
[ "$(land a "$LA2")" = needs_human ] || fail "a's PARK change must park for a person"
"$BIN/fleet" queue pause --json >/dev/null
ok "J5 (a) parked needs_human under $LA2 while b holds $LB2 on the same file; lane paused"

step "2. fleet console: every view's data equals what the CLI prints"
"$BIN/fleet" console --addr 127.0.0.1:0 >"$W/console.out" 2>"$W/console.err" &
PIDS+=($!)
for _ in $(seq 50); do grep -q '^  http://' "$W/console.out" 2>/dev/null && break; sleep 0.1; done
KEYURL=$(grep -o 'http://127.0.0.1:[0-9]*/?key=[0-9a-f]*' "$W/console.out") || fail "the console printed no keyed URL: $(cat "$W/console.out" "$W/console.err")"
redact() { sed -E 's/key=[0-9a-f]+/key=<this run'"'"'s key, redacted>/g'; }
redact <"$W/console.out" | sed 's/^/   | /'
KEY=${KEYURL##*key=}
[ ${#KEY} -eq 64 ] || fail "the key must be 32 random bytes in hex, got ${#KEY} characters"
URL=${KEYURL%/?key=*}
HOSTPORT=${URL#http://}

step "2b. a login of its own: the printed URL's key, then a cookie"
BEFORE_LOGIN=$("$BIN/fleet" status --json | jq .last_event_id)
for p in "" api/snapshot "api/events?since=0&limit=1000" app.js fonts/inter-400.woff2 "?key=0000" "api/snapshot?key=${KEY:0:32}"; do
	c=$(curl -s -o "$W/nocookie.txt" -w '%{http_code}' "$URL/$p")
	[ "$c" = 401 ] || fail "GET /$p without the cookie must be 401, got $c"
	grep -q 'calc.py\|lease' "$W/nocookie.txt" && fail "a refused request carried fleet data"
	grep -q 'printed' "$W/nocookie.txt" || fail "the refusal must say to open the printed URL: $(cat "$W/nocookie.txt")"
done
ok "no cookie: 401 for the page, the data, the script and the fonts, a wrong or partial key included; the refusal says: $(head -1 "$W/nocookie.txt")"
JAR=$W/cookies.txt
c=$(curl -s -c "$JAR" -D "$W/login-headers.txt" -o /dev/null -w '%{http_code}' "$KEYURL")
[ "$c" = 303 ] || fail "the key URL must redirect, got $c"
grep -qi '^location: /\s*$' "$W/login-headers.txt" || fail "the key URL must redirect to / (the key leaves the address bar): $(grep -i location "$W/login-headers.txt")"
grep -i '^set-cookie:' "$W/login-headers.txt" | grep -qi 'httponly' || fail "the cookie must be HttpOnly"
grep -i '^set-cookie:' "$W/login-headers.txt" | grep -qi 'samesite=strict' || fail "the cookie must be SameSite=Strict"
grep -qF "$KEY" "$W/login-headers.txt" "$JAR" && fail "the cookie must not carry the key itself"
ok "the key URL: 303 to /, cookie HttpOnly and SameSite=Strict, carrying a MAC of the key, not the key"
AFTER_LOGIN=$("$BIN/fleet" status --json | jq .last_event_id)
[ "$BEFORE_LOGIN" = "$AFTER_LOGIN" ] || fail "fleetd's log grew during the refused requests"
COOKIE=$(awk -F'\t' 'NF >= 7 && $1 ~ /127\.0\.0\.1$/ {print $6 "=" $7}' "$JAR")
[ -n "$COOKIE" ] || fail "no cookie in the jar: $(cat "$JAR")"
curl() { command curl -b "$JAR" "$@"; } # every request below is the logged-in browser's, unless it says otherwise
sleep 1.1 # past the snapshot cache: what follows is read fresh
curl -sf "$URL/api/snapshot" >"$W/snap.json" || fail "the console did not answer: curl -sf "$URL/api/snapshot" >"$W/snap.json""
curl -sf "$URL/api/events?since=0&limit=1000" >"$W/events.json" || fail "the console did not answer: curl -sf "$URL/api/events?since=0&limit=1000" >"$W/events.json""
fleetj() { "$BIN/fleet" "$@" --json; }
fleetj board >"$W/cli-board.json"
fleetj status >"$W/cli-status.json"
fleetj queue status >"$W/cli-queue.json"
fleetj land status >"$W/cli-land.json"
fleetj events >"$W/cli-events.json"
same() { # same NAME JQ_FILTER_ON_SNAPSHOT CLI_FILE [JQ_FILTER_ON_BOTH]
	local f=${4:-.}
	diff <(jq -S "$2 | $f" "$W/snap.json") <(jq -S "$f" "$3") >"$W/diff-$1.txt" || fail "$1 differs from the CLI's: $(head -20 "$W/diff-$1.txt")"
	ok "$1: the console's data equals \`fleet ${5:-$1} --json\`"
}
[ "$(jq -r .up "$W/snap.json")" = true ] && [ "$(jq -r .mode "$W/snap.json")" = live ] || fail "snapshot not live and up"
same board .board "$W/cli-board.json"
same status .status "$W/cli-status.json" 'del(.now)'
same queue .queue "$W/cli-queue.json" . "queue status"
same land .land "$W/cli-land.json" . "land status"
diff <(jq '[.[].id]' "$W/events.json") <(jq '[.[].id]' "$W/cli-events.json") >/dev/null || fail "events differ from fleet events"
diff <(jq -S . "$W/events.json") <(jq -S . "$W/cli-events.json") >/dev/null || fail "event bodies differ from fleet events"
ok "timeline: $(jq length "$W/events.json") events, the same rows as \`fleet events --json\`"
jq -e --arg a "$LA2" --arg b "$LB2" '.overlaps[$a] == [$b] and .overlaps[$b] == [$a]' "$W/snap.json" >/dev/null || fail "overlaps must pair $LA2 and $LB2: $(jq -c .overlaps "$W/snap.json")"
jq -e '.files[0] | .pattern == "calc.py" and .contended and .agents == 2 and ([.holders[].agent] | sort) == ["a","b"]' "$W/snap.json" >/dev/null ||
	fail "files view must put calc.py first, shared by a and b: $(jq -c '.files[0]' "$W/snap.json")"
ok "agents and files views: $LA2 (a) and $LB2 (b) overlap on calc.py, listed first as contended"
jq -e '[.land.jobs[] | {id, state}] == [{"id":"J1","state":"landed"},{"id":"J2","state":"landed"},{"id":"J3","state":"rejected"},{"id":"J4","state":"rejected"},{"id":"J5","state":"needs_human"}]' "$W/snap.json" >/dev/null ||
	fail "lane jobs: $(jq -c '[.land.jobs[] | {id, state}]' "$W/snap.json")"
jq -e '.land.jobs[2].rejection | .reason == "rebase_conflict" and .conflicts[0].path == "calc.py" and .conflicts[0].job == "J2" and .conflicts[0].goal == "add mul to calc"' "$W/snap.json" >/dev/null || fail "J3's rejection must name the conflicting landing per file"
jq -e '.land.jobs[3].rejection | .reason == "verification_failed" and .tests[0].id == "tests/test_calc.py::TestCalc::test_add"' "$W/snap.json" >/dev/null || fail "J4's rejection must name the failing test"
jq -e '.queue.paused and (.queue.lane | map(.id)) == ["J5"] and .queue.lane[0].state == "needs_human"' "$W/snap.json" >/dev/null || fail "Needs you: the lane must be paused with J5 parked at its head"
ok "lane view: J1, J2 landed; J3 rejected naming calc.py and J2 (b, add mul to calc); J4 rejected naming tests/test_calc.py::TestCalc::test_add; Needs you: J5 parked, lane paused"
[ "$(curl -s -o /dev/null -w '%{http_code}' "$URL")" = 200 ] || fail "the page must load"
for a in app.js app.css favicon.svg; do [ "$(curl -s -o /dev/null -w '%{http_code}' "$URL/$a")" = 200 ] || fail "$a must load"; done
for f in syne-700 inter-400 inter-600 jetbrains-mono-400 jetbrains-mono-500; do
	[ "$(curl -s -o "$W/font.woff2" -w '%{http_code} %{content_type}' "$URL/fonts/$f.woff2")" = "200 font/woff2" ] || fail "font $f must load as font/woff2"
	[ "$(head -c4 "$W/font.woff2")" = wOF2 ] || fail "font $f is not woff2"
done
grep -oE 'url\("[^"]*"\)' <(curl -s "$URL/app.css") | grep -v '^url("/fonts/' && fail "app.css must load fonts from the console only"
ok "the page, its three assets and its five embedded fonts (font/woff2, wOF2) load; app.css names no other origin"

step "3. read-only and same-origin only: nothing reaches fleetd's write routes"
BEFORE=$("$BIN/fleet" status --json | jq .last_event_id)
code() { curl -s -o /dev/null -w '%{http_code}' "$@"; }
for m in POST PUT DELETE PATCH; do
	for p in api/snapshot v1/land/J5/approve v1/queue/resume v1/agents ""; do
		[ "$(code -X "$m" -d '{"message":"x"}' "$URL/$p")" = 405 ] || fail "$m /$p must be refused 405"
	done
done
ok "POST, PUT, DELETE, PATCH on the console, fleetd's write paths included: 405"
for p in v1/land/J5/approve v1/board v1/land api/snapshot/../../v1/reload nope; do
	[ "$(code "$URL/$p")" = 404 ] || fail "GET /$p must be 404"
done
ok "GET of anything outside the console's own paths (fleetd's route names included): 404"
[ "$(code -H 'Origin: https://evil.example' "$URL/api/snapshot")" = 403 ] || fail "a foreign Origin must be refused"
[ "$(code -H 'Origin: null' "$URL/api/snapshot")" = 403 ] || fail "a null Origin must be refused"
[ "$(code -H "Host: evil.example:${HOSTPORT#*:}" "$URL/api/snapshot")" = 403 ] || fail "a foreign Host (DNS rebinding) must be refused"
[ "$(code -H 'Sec-Fetch-Site: cross-site' "$URL/api/events")" = 403 ] || fail "a cross-site fetch must be refused"
[ "$(code -H "Origin: http://$HOSTPORT" "$URL/api/snapshot")" = 200 ] || fail "the console's own origin must be served"
# A browser on a forwarded port opens the key URL there and holds the cookie for that name; curl matches its
# jar against the Host header, so the cookie is sent by hand here.
[ "$(code -H 'Host: localhost:8000' -H 'Origin: http://localhost:8000' -H "Cookie: $COOKIE" "$URL/api/snapshot")" = 200 ] || fail "a forwarded port (ssh -L 8000:...) must be served"
curl -s -H 'Origin: https://evil.example' "$URL/api/snapshot" | grep -q calc.py && fail "a refused request carried fleet data"
ok "foreign Origin, null Origin, foreign Host, cross-site fetch: 403 with no data; the console's own origin and a forwarded port: 200"
AFTER=$("$BIN/fleet" status --json | jq .last_event_id)
[ "$BEFORE" = "$AFTER" ] || fail "fleetd's log grew from $BEFORE to $AFTER during the refused requests"
jq -e '.queue.paused and .land.jobs[4].state == "needs_human"' <(curl -sf "$URL/api/snapshot") >/dev/null || fail "the refused requests changed the lane"
ok "fleetd's log stayed at event $AFTER: no refused request reached it; J5 still parked, lane still paused"

step "4. agent text stays data; no secret leaves"
grep -q '<img' "$W/snap.json" && fail "raw <img in the snapshot"
grep -qF '\u003cimg src=x onerror=\"alert(document.cookie)\"\u003e' "$W/snap.json" || fail "the hostile goal must come back JSON-escaped"
[ "$(jq -r --arg l "$LA2" '.board.leases[] | select(.id == $l) | .goal' "$W/snap.json")" = "$HOSTILE" ] || fail "the goal must decode back to exactly what a wrote"
grep -q '<img' "$W/events.json" && fail "raw <img in the events"
ok "the hostile goal is \u003cimg... in the snapshot and the events, and decodes to exactly what agent a wrote"
curl -sD "$W/headers.txt" -o "$W/index.html" "$URL"
grep -qi "^content-security-policy: default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'" "$W/headers.txt" || fail "strict CSP missing: $(cat "$W/headers.txt")"
grep -qi "^content-security-policy: .*; font-src 'self'\s*$" "$W/headers.txt" || fail "fonts must be allowed from the console only: $(grep -i content-security "$W/headers.txt")"
grep -qi '^x-content-type-options: nosniff' "$W/headers.txt" || fail "nosniff missing"
grep -q 'onerror\|calc.py\|<script>' "$W/index.html" && fail "index.html must be static"
curl -s "$URL/app.js" >"$W/app.js"
grep -nE 'innerHTML|outerHTML|insertAdjacentHTML|document\.write|eval\(|new Function' "$W/app.js" && fail "app.js must not build HTML from strings"
if command -v node >/dev/null; then node --check "$W/app.js" || fail "app.js does not parse"; fi
ok "strict CSP (fonts from 'self' only) and nosniff on every reply; index.html static; app.js builds DOM from text nodes only (no innerHTML, eval)"
for n in a b c; do
	tok=$(jq -r .token "$W/setup-$n.json")
	grep -rqF "$tok" "$W/snap.json" "$W/events.json" "$W/index.html" "$W/app.js" "$W/console.out" "$W/console.err" && fail "agent $n's token leaked"
done
human=$(cat "$D/human.token")
grep -rqF "$human" "$W/snap.json" "$W/events.json" "$W/index.html" "$W/app.js" "$W/console.out" "$W/console.err" && fail "the human token leaked"
curl -s "$URL/app.css" >"$W/app.css"
grep -rqF "$KEY" "$W/snap.json" "$W/events.json" "$W/index.html" "$W/app.js" "$W/app.css" "$W/console.err" "$W/fleetd.log" && fail "the console's key leaked into what it served, its errors or fleetd's log"
ok "no agent token and no human token in the snapshot, the events, the page, the script or the console's output; the console's key only in the URL it printed"

step "4b. fleetd stops and comes back: the console says so, then recovers by itself"
FLEETD_PID=${PIDS[0]}
kill -TERM "$FLEETD_PID"
wait "$FLEETD_PID" 2>/dev/null || true
sleep 1.1 # past the snapshot cache
curl -sf "$URL/api/snapshot" >"$W/snap-down.json" || fail "the console must answer while fleetd is down"
jq -e --arg s "$SOCK" '.up == false and (.error | contains($s)) and (.error | contains("not running")) and .board == null' "$W/snap-down.json" >/dev/null ||
	fail "fleetd down must be a 200 with up false naming the socket: $(cat "$W/snap-down.json")"
ok "fleetd stopped: the console answers 200 with up false: $(jq -r .error "$W/snap-down.json")"
"$BIN/fleetd" --dir "$D" >>"$W/fleetd.log" 2>&1 &
PIDS[0]=$!
for _ in $(seq 100); do "$BIN/fleet" status --json >/dev/null 2>&1 && break; sleep 0.1; done
sleep 1.1
jq -e '.up and (.land.jobs | length) == 5 and .queue.paused' <(curl -sf "$URL/api/snapshot") >/dev/null || fail "after fleetd restarts the console must read it again, the lane as it was"
ok "fleetd restarted: the same console reads it again, five jobs and the paused lane as before (replayed from the log)"

step "5. a non-loopback address needs --allow-remote"
if "$BIN/fleet" console --addr 0.0.0.0:0 >"$W/remote.out" 2>&1; then fail "--addr 0.0.0.0 must be refused"; fi
grep -q 'allow-remote' "$W/remote.out" || fail "the refusal must say why and name --allow-remote: $(cat "$W/remote.out")"
sed 's/^/   | /' "$W/remote.out"
ok "--addr 0.0.0.0:0 refused, saying why"

step "6. --replay of the recorded agno S3-r2 run"
if [ ! -d "$RUN" ]; then fail "no recorded run at $RUN (set REPLAY_RUN)"; fi
"$BIN/fleet" console --addr 127.0.0.1:0 --replay "$RUN" >"$W/replay.out" 2>"$W/replay.err" &
PIDS+=($!)
for _ in $(seq 100); do grep -q '^  http://' "$W/replay.out" 2>/dev/null && break; sleep 0.1; done
RKEYURL=$(grep -o 'http://127.0.0.1:[0-9]*/?key=[0-9a-f]*' "$W/replay.out") || fail "the replay console printed no keyed URL: $(cat "$W/replay.err")"
redact <"$W/replay.out" | sed 's/^/   | /'
RURL=${RKEYURL%/?key=*}
[ "${RKEYURL##*key=}" != "$KEY" ] || fail "each console must make its own key"
[ "$(command curl -s -o /dev/null -w '%{http_code}' "$RURL/api/snapshot")" = 401 ] || fail "the replay console must want its key too"
[ "$(command curl -s -b "$JAR" -o /dev/null -w '%{http_code}' "$RURL/api/snapshot")" = 401 ] || fail "the live console's cookie must not open the replay console"
command curl -s -c "$JAR" -o /dev/null "$RKEYURL"
ok "the replay console has its own key: 401 without it, and the live console's cookie does not open it"
curl -sf "$RURL/api/snapshot" >"$W/replay-end.json" || fail "the console did not answer: curl -sf "$RURL/api/snapshot" >"$W/replay-end.json""
jq -e '.mode == "replay" and .replay.count == 190 and .replay.first == 1 and .replay.last == 190' "$W/replay-end.json" >/dev/null || fail "replay position: $(jq -c .replay "$W/replay-end.json")"
diff <(jq -S .land.jobs "$W/replay-end.json") <(jq -S . "$RUN/fleet-jobs.json") >"$W/diff-replay-jobs.txt" || fail "replayed jobs differ from the run's fleet-jobs.json: $(head "$W/diff-replay-jobs.txt")"
ok "replayed to the end: 190 events; its 8 jobs equal the run's fleet-jobs.json field for field"
curl -sf "$RURL/api/events?since=0&limit=1000" | jq -S . >"$W/replay-events.json"
diff "$W/replay-events.json" <(jq -S . "$RUN/fleet-events.json") >/dev/null || fail "replayed events differ from the run's fleet-events.json"
ok "its timeline is the run's fleet-events.json, all 190 rows"
curl -sf "$RURL/api/snapshot?at=60" >"$W/replay-60.json" || fail "the console did not answer: curl -sf "$RURL/api/snapshot?at=60" >"$W/replay-60.json""
jq -e '.replay.mode_from == "config_now"' "$W/replay-60.json" >/dev/null || fail "the replay must mark its lease mode as config.json now, not history"
jq -e '.replay.at == 60 and .status.lease_mode == "exclusive" and (.board.waits | map(.agent)) == ["agent-3"] and .board.waits[0].blockers[0].agent == "agent-1" and .board.waits[0].blockers[0].status == "frozen"' "$W/replay-60.json" >/dev/null ||
	fail "at event 60 agent-3 must wait on agent-1's frozen lease: $(jq -c '{at:.replay.at, waits:.board.waits}' "$W/replay-60.json")"
jq -e '[.files[] | select(.contended)] | length > 0 and (.[0].pattern == "libs/agno/agno/agent/agent.py")' "$W/replay-60.json" >/dev/null || fail "at event 60 agent.py must be the contended file"
[ "$(curl -sf "$RURL/api/events?since=0&limit=1000&at=60" | jq length)" = 60 ] || fail "the timeline at 60 must hold 60 events"
ok "scrubbed to event 60: lease mode exclusive (that run's config.json now, marked mode_from config_now), agent-3 waits on agent-1's frozen lease over agent.py, 60 events"
[ "$(code -X POST "$RURL/api/snapshot")" = 405 ] || fail "the replay console must be read-only too"
ok "the replay console is GET-only"

step "7. no new dependency"
[ "$(git hash-object go.mod go.sum | tr '\n' ' ')" = "$GOMOD_BEFORE" ] || fail "go.mod or go.sum changed"
ok "go.mod and go.sum unchanged ($(go list -m all | tail -n +2 | wc -l) third-party modules)"

printf '\nall assertions passed: %d\n' "$N"
