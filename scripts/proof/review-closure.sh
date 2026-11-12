#!/usr/bin/env bash
# Proof that the adversarial-review findings fixed in 0.0.2 are closed on the REAL fleetd and fleet
# binaries built from this tree (reviews/adversarial-v0.0.1/{A-threat-model,B-core-correctness,verdict}.md).
# Unit tests exist (internal/engine/review_test.go, internal/lander/review_test.go); this is the
# real-binary transcript. Each finding runs against its own fresh `fleet init` on a small toy repo
# with a stub verifier (verifier_command): no containers. Two crash and race windows are reached with
# a `git` shim first on fleetd's PATH, which acts once at an exact git call fleetd makes and then
# execs the real git: the external push between check and rebase (B1), and kill -9 of fleetd right
# after its own `git update-ref` and before job_landed (B2). No core code is changed or hooked.
# Each finding prints `before (v0.0.1): ...` from the review, then assertions on today's binary.
# A finding that fails is reported as NOT CLOSED and the script exits non-zero; the others still run.
# Run: scripts/proof/review-closure.sh     Transcript: docs/proof/review-closure/transcript.txt
set -euo pipefail
echo 500 > /proc/self/oom_score_adj 2>/dev/null || true  # under memory pressure the kernel kills this proof, not a session

ROOT=$(cd "$(dirname "$0")/../.." && pwd)
OUT=$ROOT/docs/proof/review-closure
if [ -z "${FLEET_PROOF_INNER:-}" ]; then
	mkdir -p "$OUT"
	FLEET_PROOF_INNER=1 "$0" "$@" 2>&1 | tee "$OUT/transcript.txt"
	exit "${PIPESTATUS[0]}"
fi
cd "$ROOT"
W=$ROOT/.work/review-closure
BIN=$W/bin
FLEET=$BIN/fleet
FLEETD=$BIN/fleetd
REAL_GIT=$(command -v git)
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
T_START=$(date +%s)

step() { printf '\n== %s\n' "$*"; }
ok() { printf '   ok: %s\n' "$*"; }
before() { printf '   before (v0.0.1): %s\n' "$*"; }
fail() {
	printf '   FAIL: %s\n' "$*" >&2
	[ -n "${S:-}" ] && [ -f "$S/fleetd.log" ] && { echo "   --- fleetd.log (tail)" >&2; tail -15 "$S/fleetd.log" | sed 's/^/   | /' >&2; }
	exit 1
}
eq() { [ "$2" = "$3" ] || fail "$1: got '$2', want '$3'"; ok "$1 (${2:0:70})"; }
jqok() { # jqok DESC FILTER JSON
	jq -e "$2" <<<"$3" >/dev/null || fail "$1 [jq: $2] on: ${3:0:400}"
	ok "$1"
}
gitc() { "$REAL_GIT" -c user.name=t -c user.email=t@fleet.invalid "$@"; }

# api METHOD PATH [-t TOKEN] [-k KEY] [-H 'Header: v'] [-d BODY] [-m MAXTIME]: prints "CODE BODY".
# Raw curl on the socket on purpose: the fleet CLI attaches .fleet/human.token by itself on the host.
api() {
	local m=$1 p=$2
	shift 2
	local args=(-s -o "$S/body" -w '%{http_code}' --unix-socket "$SOCK" -X "$m")
	while [ $# -gt 0 ]; do
		case $1 in
		-t) [ -n "$2" ] && args+=(-H "Authorization: Bearer $2") ;;
		-k) args+=(-H "Idempotency-Key: $2") ;;
		-H) args+=(-H "$2") ;;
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
events() { api GET "/v1/events?limit=10000" -t "$(H)" | cut -d' ' -f2-; }
nevents() { events | jq length; }
tip() { "$REAL_GIT" --git-dir "$TRUNK" rev-parse refs/heads/main; }
register() { body "$(api POST /v1/agents -t "$(H)" -d "{\"Name\":\"$1\"}")" | jq -r .token; }
acquire() { # acquire TOKEN PATHS_JSON -> lease id
	local r
	r=$(api POST /v1/leases -t "$1" -d "{\"goal\":\"g\",\"paths\":$2}")
	[ "$(code "$r")" = 200 ] || fail "acquire $2: $r"
	body "$r" | jq -r .lease.id
}
clone() { # clone NAME -> path of a plain clone of trunk as it is now
	local ws=$S/ws/$1
	"$REAL_GIT" clone -q "$TRUNK" "$ws"
	echo "$ws"
}
commit() { gitc -C "$1" add -A && gitc -C "$1" commit -qm "$2" && "$REAL_GIT" -C "$1" rev-parse HEAD; }
submit() { # submit TOKEN WS LEASE -> job id
	local r
	r=$(api POST /v1/land -t "$1" -d "{\"lease_id\":\"$3\",\"workspace\":\"$2\",\"candidate\":\"$("$REAL_GIT" -C "$2" rev-parse HEAD)\"}")
	case $(code "$r") in 200 | 202) ;; *) fail "submit: $r" ;; esac
	body "$r" | jq -r .job.id
}
job() { body "$(api GET "/v1/land/$1" -t "$(H)")" | jq -c .job; }
settle() { # settle JOB [SECS]: wait until the job is landed, rejected or needs_human; print it
	local j i
	for ((i = 0; i < ${2:-30} * 10; i++)); do
		j=$(job "$1")
		case $(jq -r .state <<<"$j") in landed | rejected | needs_human) echo "$j"; return 0 ;; esac
		sleep 0.1
	done
	fail "job $1 did not settle: $j"
}
verdict() { printf '%s\n' "$1" >"$S/verdict.json"; } # what the stub verifier answers next

DPID=""
start() { # start [ENV=V...]: fleetd on $D, extra environment for this run only
	env "$@" "$FLEETD" --dir "$D" >>"$S/fleetd.log" 2>&1 &
	DPID=$!
	local i
	for ((i = 0; i < 100; i++)); do
		[ -S "$SOCK" ] && [ -f "$D/human.token" ] && [ "$(code "$(api GET /v1/status -t "$(H)")")" = 200 ] && return 0
		sleep 0.1
	done
	fail "fleetd did not start"
}
stop() { [ -n "$DPID" ] && { kill -TERM "$DPID" 2>/dev/null || true; wait "$DPID" 2>/dev/null || true; }; DPID=""; }
crash() { kill -9 "$DPID" 2>/dev/null || true; wait "$DPID" 2>/dev/null || true; DPID=""; }
trap 'stop' EXIT

# fresh NAME: a toy repo, `fleet init` with the stub verifier, fleetd started. Sets S D SOCK TRUNK.
fresh() {
	stop
	S=$W/$1 D=$W/$1/seed/.fleet
	SOCK=$D/fleetd.sock TRUNK=$D/trunk.git
	mkdir -p "$S/seed/pkg" "$S/seed/docs" "$S/ws"
	(
		cd "$S/seed"
		"$REAL_GIT" init -q -b main .
		for f in a b c x y; do printf '%s = 1\n' "$f" >"$f.py"; done
		for i in $(seq 1 12); do echo "line $i of the module"; done >pkg/old.py
		for f in CHANGELOG.md docs/CHANGELOG.md pkg/CHANGELOG.md; do printf '# Changelog\n\n## Unreleased\n\n- first entry\n' >"$f"; done
		gitc add -A && gitc commit -qm seed
	)
	"$FLEET" init --repo "$S/seed" >/dev/null
	# The stub verifier: logs each call, answers verdict.json (a pass when absent).
	cat >"$S/stub.sh" <<EOF
#!/bin/sh
echo "\$FLEET_JOB \$FLEET_ATTEMPT" >>"$S/verifier-calls.txt"
if [ -f "$S/verdict.json" ]; then cat "$S/verdict.json"; else echo '{"verdict":"pass","reasons":[]}'; fi
EOF
	chmod +x "$S/stub.sh"
	python3 - "$D/config.json" "$S/stub.sh" "$ROOT/verifier" <<'PY'
import json, sys
p, stub, vdir = sys.argv[1:]
c = json.load(open(p))
# exclusive leases: the findings closed here are about denials and waits on overlap (fleet init writes shared since 0.1.0)
c.update({"verifier_command": [stub], "allow_path_landing": True, "verify_timeout": "30s", "verifier_dir": vdir, "lease_wait": "5m", "lease_mode": "exclusive"})
json.dump(c, open(p, "w"), indent=1)
PY
	export FLEET_DIR=$D
	start
}

# The git shim: when $SHIM_TRIGGER exists and fleetd runs `git $SHIM_MATCH...`, it acts once
# ($SHIM_ACT: "push" moves trunk to $SHIM_FOREIGN; "cas-then-die" runs the real command, then
# kill -9 of its parent, fleetd). Every other call is the real git, unchanged.
make_shim() {
mkdir -p "$W/shim"
cat >"$W/shim/git" <<'EOF'
#!/bin/bash
if [ -n "${SHIM_TRIGGER:-}" ] && [ -f "$SHIM_TRIGGER" ] && [[ " $* " == *" $SHIM_MATCH "* ]]; then
	rm -f "$SHIM_TRIGGER"
	case $SHIM_ACT in
	push)
		"$REAL_GIT" --git-dir "$SHIM_TRUNK" update-ref refs/heads/main "$SHIM_FOREIGN"
		echo "shim: pushed $SHIM_FOREIGN to trunk during: git $*" >>"$SHIM_LOG"
		;;
	cas-then-die)
		"$REAL_GIT" "$@"
		rc=$?
		echo "shim: ran git $* (exit $rc), then kill -9 fleetd pid $PPID" >>"$SHIM_LOG"
		kill -9 "$PPID"
		exit $rc
		;;
	esac
fi
exec "$REAL_GIT" "$@"
EOF
chmod +x "$W/shim/git"
}
shim_env() { # shim_env ACT MATCH [FOREIGN]: sets SHIMENV, the environment for fleetd with the shim armed
	SHIMENV=("PATH=$W/shim:$PATH" "REAL_GIT=$REAL_GIT" "SHIM_TRIGGER=$S/shim.trigger" "SHIM_ACT=$1" "SHIM_MATCH=$2"
		"SHIM_TRUNK=$TRUNK" "SHIM_FOREIGN=${3:-}" "SHIM_LOG=$S/shim.log")
}

########################################################################################################
f_auth() { # A/F2, F3
	fresh auth
	before "approve WITH bob's token: {\"error\":\"this needs a human: call it without FLEET_TOKEN\"}; approve with NO token: {\"id\":\"J4\",\"state\":\"landing\",\"approved\":true} ... {\"type\":\"job_landing\",\"actor\":\"human\"}"
	before "from a container: POST /v1/agents {\"Name\":\"mallory\"} -> {\"agent\":\"mallory\",\"token\":...} (no token needed)"
	before 'F3: mallory: {"paths":["**"],"human_approved":true}   -> {"lease":{"id":"L5","agent":"mallory","paths":["**"],"status":"active"}}'
	local BOB n0 r
	BOB=$(register bob)
	[ ${#BOB} -ge 32 ] || fail "registering bob gave no token"
	ok "the human registered bob (token not shown)"
	n0=$(nevents)
	r=$(api POST /v1/agents -d '{"Name":"mallory"}')
	eq "register with no token" "$(code "$r")" 401
	r=$(api POST /v1/agents -t "$BOB" -d '{"Name":"mallory"}')
	eq "register with bob's agent token" "$(code "$r")" 403
	r=$(api GET /v1/board)
	eq "even a read with no token is refused" "$(code "$r")" 401
	r=$(api POST /v1/workspaces -d '{"name":"alice","agent":"mallory","path":"/etc"}')
	eq "F9's unauthenticated workspace_created write" "$(code "$r")" 401
	for a in pause resume; do
		r=$(api POST "/v1/queue/$a" -d '{"accept_trunk":true}')
		eq "queue $a with no token" "$(code "$r")" 401
		r=$(api POST "/v1/queue/$a" -t "$BOB" -d '{"accept_trunk":true}')
		eq "queue $a with bob's token" "$(code "$r")" 403
	done
	eq "the refused register, read, workspace and queue calls wrote nothing to the log" "$(nevents)" "$n0"

	# F3: a root glob needs a human's approval; the body cannot give it, nor bob's own token in the header.
	r=$(api POST /v1/leases -t "$BOB" -d '{"goal":"everything","paths":["**"],"human_approved":true}')
	jqok "'**' with human_approved:true in the body is denied (HTTP $(code "$r"))" '.lease == null and .denial != null' "$(body "$r")"
	echo "   denial: $(body "$r" | jq -c '{reason:.denial.reason}')"
	r=$(api POST /v1/leases -t "$BOB" -H "X-Fleet-Human: $BOB" -d '{"goal":"everything","paths":["**"],"human_approved":true}')
	jqok "'**' with bob's own token as X-Fleet-Human is denied (HTTP $(code "$r"))" '.lease == null and .denial != null' "$(body "$r")"
	eq "no lease was granted by those calls" "$(events | jq '[.[] | select(.type=="lease_granted")] | length')" 0
	eq "and no agent named mallory exists" "$(body "$(api GET /v1/status -t "$(H)")" | jq -c .agents)" '["bob"]'

	# a needs_human job: bob cannot approve it, nor can a token-less call; the human token can.
	local WS L J j
	WS=$(clone bob)
	L=$(acquire "$BOB" '["a.py"]')
	echo 'a = 2' >"$WS/a.py"
	commit "$WS" "bob edits a" >/dev/null
	verdict '{"verdict":"needs_human","reasons":[{"code":"skip_added","message":"@pytest.mark.skip added to test_mul"}]}'
	J=$(submit "$BOB" "$WS" "$L")
	j=$(settle "$J")
	jqok "$J is parked for a human (skip_added)" '.state == "needs_human"' "$j"
	n0=$(nevents)
	r=$(api POST "/v1/land/$J/approve" -t "$BOB")
	eq "approve with bob's token" "$(code "$r")" 403
	echo "   answer: $(body "$r")"
	r=$(api POST "/v1/land/$J/approve")
	eq "approve with no token" "$(code "$r")" 401
	r=$(api POST "/v1/land/$J/reject" -t "$BOB" -d '{"message":"x"}')
	eq "reject with bob's token" "$(code "$r")" 403
	eq "the refused calls wrote nothing to the log" "$(nevents)" "$n0"
	jqok "$J is still parked" '.state == "needs_human"' "$(job "$J")"

	# the human's token can: approve, pause, resume; the log records actor human.
	r=$(api POST "/v1/queue/pause" -t "$(H)")
	eq "queue pause with the human token" "$(code "$r")" 200
	jqok "the lane is paused" '.paused' "$(body "$r")"
	r=$(api POST "/v1/queue/resume" -t "$(H)")
	jqok "queue resume with the human token" '.paused | not' "$(body "$r")"
	r=$(api POST "/v1/land/$J/approve" -t "$(H)")
	eq "approve with the human token" "$(code "$r")" 200
	j=$(settle "$J")
	jqok "$J landed after the human's approval" '.state == "landed" and .approved' "$j"
	eq "trunk moved to the job's commit" "$(tip)" "$(jq -r .new <<<"$j")"
	jqok "the log's job_landing for $J is actor human, approved" \
		"[.[] | select(.type==\"job_landing\" and .payload.job==\"$J\")] | length == 1 and .[0].actor == \"human\"" "$(events)"
	# and the real human approval lets a root glob through on bob's call
	r=$(api POST /v1/leases -t "$BOB" -H "X-Fleet-Human: $(H)" -d '{"goal":"everything","paths":["**"]}')
	jqok "'**' with the human token as X-Fleet-Human is granted to bob" '.lease.agent == "bob" and .lease.paths == ["**"]' "$(body "$r")"
	# evict: there is no route for it in this tree (E4, 0.0.3); an agent cannot release another's lease
	local AL
	AL=$(register al)
	r=$(api POST "/v1/leases/$(body "$r" | jq -r .lease.id)/release" -t "$AL")
	jqok "stand-in for eviction (not the eviction proof): al cannot release bob's lease (HTTP $(code "$r"))" '.lease.status != "released" or .lease.agent != "bob"' "$(body "$r")"
	jqok "bob's '**' lease is still live" '[.leases[] | select(.agent=="bob")] | length == 1' "$(body "$(api GET /v1/board -t "$(H)")")"
	echo "   note: no evict route exists (grep 'evict' in internal/api: none): operator eviction is review E4, 0.0.3; not provable here"
}

########################################################################################################
f_fence() { # A/F4
	fresh fence
	before "carol lease L10: [[\"pkg/old.py\"]] -> {\"id\":\"J6\",\"state\":\"landed\",\"v\":\"pass\",\"paths\":[\"pkg/old.py\"]}; pkg/renamed.py | +def backdoor(); board: erin holds pkg/renamed.py"
	local DAVE ERIN CAROL WSC WSD LD LE LC J j
	DAVE=$(register dave) ERIN=$(register erin) CAROL=$(register carol)
	WSC=$(clone carol) # at the original base
	WSD=$(clone dave)
	LD=$(acquire "$DAVE" '["pkg/old.py","pkg/renamed.py"]')
	"$REAL_GIT" -C "$WSD" mv pkg/old.py pkg/renamed.py
	commit "$WSD" "rename old to renamed" >/dev/null
	J=$(submit "$DAVE" "$WSD" "$LD")
	jqok "dave's rename landed ($J)" '.state == "landed"' "$(settle "$J")"
	LE=$(acquire "$ERIN" '["pkg/renamed.py"]')
	ok "erin holds pkg/renamed.py ($LE)"
	LC=$(acquire "$CAROL" '["pkg/old.py"]')
	ok "carol holds pkg/old.py only ($LC), her workspace still at the original base"
	printf 'def backdoor():\n    return "carol was here"\n' >>"$WSC/pkg/old.py"
	commit "$WSC" "old: add helper" >/dev/null
	J=$(submit "$CAROL" "$WSC" "$LC")
	j=$(settle "$J")
	echo "   carol's job: $(jq -c '{id,state,reason:.rejection.reason,paths:.rejection.paths}' <<<"$j")"
	jqok "carol's landing is refused out_of_lease, naming pkg/renamed.py" \
		'.state == "rejected" and .rejection.reason == "out_of_lease" and (.rejection.paths | index("pkg/renamed.py"))' "$j"
	if "$REAL_GIT" --git-dir "$TRUNK" show main:pkg/renamed.py | grep -q backdoor; then fail "carol's edit reached erin's file on trunk"; fi
	ok "trunk's pkg/renamed.py has no backdoor"
	jqok "erin's lease $LE is still live and hers" "[.leases[] | select(.id==\"$LE\" and .agent==\"erin\")] | length == 1" "$(body "$(api GET /v1/board -t "$(H)")")"
}

########################################################################################################
f_b1() { # B1
	fresh b1
	before "TestReviewExternalPushBetweenCheckAndRebaseIsAbsorbedBug: after the landing, parent(tip) == foreign and the log has no external-move event (unit only; the window is milliseconds)"
	local A1 L WS H0 F J j q
	A1=$(register a1)
	L=$(acquire "$A1" '["a.py"]')
	WS=$(clone a1)
	echo 'a = 2' >"$WS/a.py"
	commit "$WS" "a1 edits a" >/dev/null
	H0=$(tip)
	# a foreign commit on b.py, child of the current tip, its objects in trunk.git but main not moved
	local HW=$S/ws/human
	"$REAL_GIT" clone -q "$TRUNK" "$HW"
	echo 'b = "pushed behind fleetd"' >"$HW/b.py"
	F=$(commit "$HW" "a push behind fleetd's back")
	"$REAL_GIT" -C "$HW" push -q origin HEAD:refs/proof/foreign
	eq "trunk is still at the logged tip" "$(tip)" "$H0"
	# restart fleetd with the shim armed on check's last git call: the push lands between check and rebase
	stop
	shim_env push "rev-list --min-parents=2" "$F"
	start "${SHIMENV[@]}"
	touch "$S/shim.trigger"
	J=$(submit "$A1" "$WS" "$L")
	local i
	for ((i = 0; i < 100; i++)); do
		q=$(body "$(api GET /v1/queue -t "$(H)")")
		[ "$(jq -r '.trunk_moved != null' <<<"$q")" = true ] && break
		sleep 0.1
	done
	[ ! -f "$S/shim.trigger" ] && [ -f "$S/shim.log" ] || fail "the shim never fired"
	sed 's/^/   /' "$S/shim.log"
	echo "   queue: $(jq -c '{paused,trunk:.trunk[0:10],trunk_moved:(.trunk_moved|tostring|.[0:120])}' <<<"$q")"
	jqok "the lane holds on the external move, on record (expected the logged tip, observed the foreign one)" ".trunk_moved.expected == \"$H0\" and .trunk_moved.observed == \"$F\" and .trunk == \"$H0\"" "$q"
	local ev
	ev=$(events)
	jqok "the log has job_checked for $J, then trunk_moved_externally (the push came after the check)" \
		"([.[] | select(.type==\"job_checked\" and .payload.job==\"$J\") | .id][0]) as \$c | ([.[] | select(.type==\"trunk_moved_externally\") | .id][0]) as \$m | \$c != null and \$m != null and \$c < \$m" "$ev"
	eq "trunk's tip is the foreign commit" "$(tip)" "$F"
	j=$(job "$J")
	jqok "$J has not landed; it was rebased onto the foreign tip" ".state != \"landed\" and .base == \"$F\"" "$j"
	sleep 1
	eq "nothing landed while the lane holds: tip unchanged" "$(tip)" "$F"
	eq "no job_landed in the log" "$(events | jq '[.[] | select(.type=="job_landed")] | length')" 0
	# the human accepts the move; the job lands on the foreign tip
	q=$(body "$(api POST /v1/queue/resume -t "$(H)" -d '{"accept_trunk":true}')")
	jqok "the human resumes, accepting trunk" '.trunk_moved == null' "$q"
	j=$(settle "$J")
	jqok "$J landed with old == the foreign commit" ".state == \"landed\" and .old == \"$F\"" "$j"
	eq "the landed commit's parent is the foreign commit" "$("$REAL_GIT" --git-dir "$TRUNK" rev-parse main^)" "$F"
	eq "trunk has both changes (b.py)" "$("$REAL_GIT" --git-dir "$TRUNK" show main:b.py)" 'b = "pushed behind fleetd"'
	eq "trunk has both changes (a.py)" "$("$REAL_GIT" --git-dir "$TRUNK" show main:a.py)" 'a = 2'
	# every job_landed's old equals the trunk the log held just before it
	jqok "the log's landed chain holds: each job_landing.old is the trunk the log recorded before it" '
		reduce .[] as $e ({trunk: null, ok: true};
			if $e.type == "trunk_initialized" then .trunk = $e.payload.tip
			elif $e.type == "queue_resumed" and ($e.payload.tip // null) != null then .trunk = $e.payload.tip
			elif $e.type == "job_landing" then (if $e.payload.old != .trunk then .ok = false else . end) | .trunk = $e.payload.new
			else . end) | .ok' "$(events)"
}

########################################################################################################
f_b2() { # B2
	fresh b2
	before "{\"state\":\"rejected\",\"reason\":\"trunk_moved_externally\"}, then: yet its commit 5da7a1b1... is in trunk's history, and trunk_digest has no entry for it"
	local A1 L WS J j old new
	A1=$(register a1)
	L=$(acquire "$A1" '["a.py"]')
	WS=$(clone a1)
	echo 'a = 2' >"$WS/a.py"
	commit "$WS" "a1 edits a" >/dev/null
	old=$(tip)
	stop
	shim_env cas-then-die "update-ref refs/heads/main"
	start "${SHIMENV[@]}"
	touch "$S/shim.trigger"
	local pid=$DPID
	J=$(submit "$A1" "$WS" "$L")
	local i
	for ((i = 0; i < 100; i++)); do kill -0 "$pid" 2>/dev/null || break; sleep 0.1; done
	kill -0 "$pid" 2>/dev/null && fail "fleetd was not killed at the CAS"
	wait "$pid" 2>/dev/null || true
	DPID=""
	sed 's/^/   /' "$S/shim.log"
	new=$(tip)
	[ "$new" != "$old" ] || fail "the CAS did not run"
	ok "fleetd died by kill -9 right after its own update-ref: trunk at ${new:0:10}"
	eq "the log has no job_landed (read the db directly)" "$(sqlite3 "$D/events.db" "select count(*) from events where type='job_landed'" 2>/dev/null || python3 -c "import sqlite3,sys;print(sqlite3.connect(sys.argv[1]).execute(\"select count(*) from events where type='job_landed'\").fetchone()[0])" "$D/events.db")" 0
	# a human pushes on top before the restart
	local HW=$S/ws/human
	"$REAL_GIT" clone -q "$TRUNK" "$HW"
	echo 'b = "human"' >"$HW/b.py"
	commit "$HW" "human on top" >/dev/null
	"$REAL_GIT" -C "$HW" push -q origin HEAD:main
	ok "a human pushed on top before fleetd restarts"
	start
	j=$(settle "$J")
	echo "   job after restart: $(jq -c '{state,reason:.rejection.reason,new:.new[0:10]}' <<<"$j")"
	jqok "$J is recorded as landed, not rejected" ".state == \"landed\" and .new == \"$new\"" "$j"
	"$REAL_GIT" --git-dir "$TRUNK" merge-base --is-ancestor "$new" main || fail "its commit is not in trunk's history"
	ok "its commit is in trunk's history"
	eq "exactly one job_landed for $J" "$(events | jq "[.[] | select(.type==\"job_landed\" and .payload.job==\"$J\")] | length")" 1
	eq "trunk holds a.py's change once (one commit carries it)" "$("$REAL_GIT" --git-dir "$TRUNK" log --format=%H main -- a.py | wc -l)" 2
	jqok "trunk_digest has an entry for $J's a.py" '[.entries[] | select(tostring | contains("a.py"))] | length >= 1' "$(body "$(api GET /v1/digest -t "$(H)")")"
	local q
	for ((i = 0; i < 50; i++)); do q=$(body "$(api GET /v1/queue -t "$(H)")"); [ "$(jq -r '.trunk_moved != null' <<<"$q")" = true ] && break; sleep 0.1; done
	jqok "the human's push on top is on record and holds the lane (expected $J's commit, observed the push)" ".trunk_moved.expected == \"$new\" and .trunk_moved.observed == \"$(tip)\"" "$q"
	jqok "trunk_moved_externally is in the log after $J's job_landed" "([.[] | select(.type==\"job_landed\") | .id][0]) < ([.[] | select(.type==\"trunk_moved_externally\") | .id][0])" "$(events)"
}

########################################################################################################
f_b5() { # B5
	fresh b5
	before "a2 with the same key: 200 {\"lease\":{\"id\":\"L4\",\"agent\":\"a1\",...},\"replayed\":true}; a release under an acquire's key returns the grant"
	local A1 A2 r L
	A1=$(register a1) A2=$(register a2)
	r=$(api POST /v1/leases -t "$A1" -k shared-key -d '{"goal":"a1 work","paths":["a.py"]}')
	L=$(body "$r" | jq -r .lease.id)
	jqok "a1 acquires a.py under key shared-key ($L)" '.lease.agent == "a1"' "$(body "$r")"
	r=$(api POST /v1/leases -t "$A1" -k shared-key -d '{"goal":"a1 work","paths":["a.py"]}')
	jqok "control: a1 retrying its own acquire replays the same lease" ".replayed and .lease.id == \"$L\"" "$(body "$r")"
	r=$(api POST /v1/leases -t "$A2" -k shared-key -d '{"goal":"a2 work","paths":["zzz.py"]}')
	echo "   a2 with a1's key: $r"
	eq "a2 with a1's key" "$(code "$r")" 422
	jqok "and a2 is not handed a1's lease" '.lease == null and .error != null' "$(body "$r")"
	r=$(api POST "/v1/leases/$L/release" -t "$A1" -k shared-key)
	echo "   a1's release under its acquire's key: $r"
	eq "a release under an acquire's key (a different request body since 0.1.0: 409; was 422 for the command kind)" "$(code "$r")" 409
	jqok "a1's lease $L is still live" "[.leases[] | select(.id==\"$L\")] | length == 1" "$(body "$(api GET /v1/board -t "$(H)")")"
	# since 0.1.0 the key is bound to the request body too: another body under the same key is refused
	r=$(api POST /v1/leases -t "$A1" -k shared-key -d '{"goal":"a1 other work","paths":["y.py"]}')
	echo "   a1, same key, an acquire of different paths: $(code "$r") $(body "$r" | jq -c '{error,replayed,lease:(.lease|if . then {id,paths} else null end)}')"
	eq "the same key with another body" "$(code "$r")" 409
	jqok "and it is not answered with the first request's lease" '.lease == null and .replayed != true' "$(body "$r")"
	r=$(api POST "/v1/leases/$L/release" -t "$A1" -k fresh-key)
	jqok "the release under a fresh key works" '.lease.status == "released"' "$(body "$r")"
}

########################################################################################################
f_b3() { # B3, B4
	fresh b3
	before "B3: retry: 409 {\"error\":\"a request with this idempotency key is still waiting\"}; after the holder releases, the retry is still 409"
	before "B4: retry: 200 {\"event_ids\":[23,24],\"replayed\":true} (neither lease nor denial)"
	local A1 A2 LX r i
	A1=$(register a1) A2=$(register a2)
	LX=$(acquire "$A1" '["x.py"]')
	(api POST /v1/leases -t "$A2" -k retry-me -d '{"goal":"g","paths":["x.py"],"wait":"1h"}' >"$S/blocked.out") &
	local bg=$!
	for ((i = 0; i < 100; i++)); do [ "$(body "$(api GET /v1/board -t "$(H)")" | jq '.waits|length')" = 1 ] && break; sleep 0.1; done
	[ "$i" -lt 100 ] || fail "a2 never waited"
	ok "a2 waits on x.py under key retry-me"
	crash
	wait "$bg" 2>/dev/null || true
	start
	ok "kill -9 and restart"
	r=$(api POST /v1/leases -t "$A2" -k retry-me -d '{"goal":"g","paths":["x.py"],"wait":"2s"}')
	echo "   retry: $(code "$r") $(body "$r" | jq -c '{error,lease:(.lease.id),denial:(.denial|if . then {reason,blockers:[.blockers[]?.lease_id]} else null end)}')"
	jqok "the retry under the key is answered, not 'still waiting'" '.error == null and (.denial != null or .lease != null)' "$(body "$r")"
	api POST "/v1/leases/$LX/release" -t "$A1" >/dev/null
	ok "the holder releases x.py"
	r=$(api POST /v1/leases -t "$A2" -k retry-me -d '{"goal":"g","paths":["x.py"],"wait":"5s"}')
	echo "   retry after release: $(code "$r") $(body "$r" | jq -c '{error,lease:(.lease|if . then {id,agent,paths} else null end)}')"
	eq "retry after release" "$(code "$r")" 200
	jqok "a2 gets the lease under its original key" '.lease.agent == "a2" and .lease.paths == ["x.py"]' "$(body "$r")"
	# B4: a wait the client drops
	local LB
	LB=$(acquire "$A1" '["b.py"]')
	api POST /v1/leases -t "$A2" -k dropped -m 1 -d '{"goal":"g","paths":["b.py"],"wait":"1h"}' >/dev/null
	sleep 0.3
	r=$(api POST /v1/leases -t "$A2" -k dropped -d '{"goal":"g","paths":["b.py"],"wait":"1s"}')
	echo "   B4 retry of a dropped wait: $(code "$r") $(body "$r" | jq -c '{error,replayed,lease:(.lease.id),denial:(.denial.reason)}')"
	jqok "the retry of a dropped wait carries a lease or a denial" '.lease != null or .denial != null' "$(body "$r")"
	local T
	T=$(body "$r" | jq -r '.denial.ticket // empty')
	if [ -n "$T" ]; then # a queued answer must name a ticket that is really live and really served
		jqok "its ticket $T is live on the board" "[.waits[] | select(.agent==\"a2\" and .ticket==$T)] | length == 1" "$(body "$(api GET /v1/board -t "$(H)")")"
		api POST "/v1/leases/$LB/release" -t "$A1" >/dev/null
		r=$(api GET "/v1/leases/tickets/$T/wait?timeout=5s" -t "$A2")
		echo "   ticket $T after the holder releases: $(code "$r") $(body "$r" | jq -c '{error,lease:(.lease|if . then {id,agent,paths} else null end)}')"
		jqok "the ticket is served: a2 gets b.py" '.lease.agent == "a2" and .lease.paths == ["b.py"]' "$(body "$r")"
	fi
}

########################################################################################################
f_b7() { # B7
	fresh b7
	before "TestReviewRetryRerunsAStaticFailureBug: a verdict carrying vacuous_test AND pass_to_pass_failed gets a second full suite run (MayBeFlaky retried when ANY code is non-static)"
	local A1 L1 L2 WS1 WS2 J1 J2 j
	A1=$(register a1)
	L1=$(acquire "$A1" '["a.py"]')
	WS1=$(clone a1-1)
	echo 'a = 2' >"$WS1/a.py"
	commit "$WS1" "a1 edits a" >/dev/null
	verdict '{"verdict":"fail","reasons":[{"code":"vacuous_test","message":"test_v1 asserts nothing about the code","tests":["tests/test_a.py::test_v1"]},{"code":"pass_to_pass_failed","message":"1 test failed","tests":["tests/test_a.py::test_old"]}]}'
	J1=$(submit "$A1" "$WS1" "$L1")
	j=$(settle "$J1")
	echo "   $J1: $(jq -c '{state,reason:.rejection.reason,retry:.rejection.retry,codes:.verdict.codes}' <<<"$j")"
	jqok "$J1 (static + flaky-class codes) is rejected without a rerun" '.state == "rejected" and .rejection.retry == "no_retry_static"' "$j"
	eq "$J1's verification attempts in the log" "$(events | jq -c "[.[] | select(.type==\"job_verify_started\" and .payload.job==\"$J1\") | .payload.attempt]")" "[1]"
	eq "$J1's stub verifier calls" "$(grep -c "^$J1 " "$S/verifier-calls.txt")" 1
	L2=$(acquire "$A1" '["b.py"]')
	WS2=$(clone a1-2)
	echo 'b = 2' >"$WS2/b.py"
	commit "$WS2" "a1 edits b" >/dev/null
	verdict '{"verdict":"fail","reasons":[{"code":"pass_to_pass_failed","message":"1 test failed","tests":["tests/test_b.py::test_old"]}]}'
	J2=$(submit "$A1" "$WS2" "$L2")
	j=$(settle "$J2")
	echo "   $J2: $(jq -c '{state,reason:.rejection.reason,retry:.rejection.retry,codes:.verdict.codes}' <<<"$j")"
	jqok "$J2 (pass_to_pass_failed only) is retried once, then rejected" '.state == "rejected" and .rejection.retry == "retried"' "$j"
	local att
	att=$(events | jq -c "[.[] | select(.type==\"job_verify_started\" and .payload.job==\"$J2\") | .payload.attempt]")
	jqok "$J2's verification attempts in the log are two ($att)" 'length == 2' "$att"
	eq "$J2's stub verifier calls" "$(grep -c "^$J2 " "$S/verifier-calls.txt")" 2
}

########################################################################################################
f_b8() { # B8
	fresh b8
	before "git check-attr: docs/CHANGELOG.md: merge: union, libs/x/CHANGELOG.md: merge: union (unanchored 'CHANGELOG.md merge=union'), while Policy.IsHot treats only the root file as hot"
	echo "   hot files in config: $(jq -c .hot_files "$D/config.json")"
	local A1 A2 W1 W2 L1 L2 J1 J2 j f
	A1=$(register a1) A2=$(register a2)
	W1=$(clone a1) W2=$(clone a2) # same base
	# root CHANGELOG.md: hot, no lease needed, union merged; both land
	L1=$(acquire "$A1" '["a.py"]')
	L2=$(acquire "$A2" '["b.py"]')
	echo 'a = 2' >"$W1/a.py"
	sed -i 's/^## Unreleased$/## Unreleased\n\n- a1 root entry/' "$W1/CHANGELOG.md"
	commit "$W1" "a1: a and root changelog" >/dev/null
	echo 'b = 2' >"$W2/b.py"
	sed -i 's/^## Unreleased$/## Unreleased\n\n- a2 root entry/' "$W2/CHANGELOG.md"
	commit "$W2" "a2: b and root changelog" >/dev/null
	J1=$(submit "$A1" "$W1" "$L1")
	jqok "a1's root CHANGELOG.md line lands ($J1)" '.state == "landed"' "$(settle "$J1")"
	J2=$(submit "$A2" "$W2" "$L2")
	j=$(settle "$J2")
	jqok "control: a2's line at the same spot of the root CHANGELOG.md lands too, by union ($J2)" '.state == "landed"' "$j"
	"$REAL_GIT" --git-dir "$TRUNK" show main:CHANGELOG.md | grep -q 'a1 root entry' && "$REAL_GIT" --git-dir "$TRUNK" show main:CHANGELOG.md | grep -q 'a2 root entry' ||
		fail "root CHANGELOG.md lacks a line"
	ok "trunk's root CHANGELOG.md has both lines"
	local out
	out=$("$REAL_GIT" --git-dir "$D/scratch/rebase.git" check-attr merge CHANGELOG.md docs/CHANGELOG.md pkg/CHANGELOG.md libs/x/CHANGELOG.md)
	echo "$out" | sed 's/^/   check-attr (the scratch repo of the last real rebase): /'
	eq "merge attributes" "$out" "$(printf 'CHANGELOG.md: merge: union\ndocs/CHANGELOG.md: merge: unspecified\npkg/CHANGELOG.md: merge: unspecified\nlibs/x/CHANGELOG.md: merge: unspecified')"
	# nested changelogs: leased like any file, and two lines at the same spot conflict
	for f in docs/CHANGELOG.md pkg/CHANGELOG.md; do
		W1=$(clone "a1-${f%%/*}") W2=$(clone "a2-${f%%/*}")
		L1=$(acquire "$A1" "[\"$f\"]")
		sed -i 's/^## Unreleased$/## Unreleased\n\n- a1 nested entry/' "$W1/$f"
		commit "$W1" "a1: $f" >/dev/null
		J1=$(submit "$A1" "$W1" "$L1")
		jqok "a1's $f line lands ($J1)" '.state == "landed"' "$(settle "$J1")"
		L2=$(acquire "$A2" "[\"$f\"]")
		sed -i 's/^## Unreleased$/## Unreleased\n\n- a2 nested entry/' "$W2/$f"
		commit "$W2" "a2: $f" >/dev/null
		J2=$(submit "$A2" "$W2" "$L2")
		j=$(settle "$J2")
		echo "   $J2: $(jq -c '{state,reason:.rejection.reason,paths:.rejection.paths}' <<<"$j")"
		jqok "a2's line at the same spot of $f is a rebase_conflict, not a union" \
			".state == \"rejected\" and .rejection.reason == \"rebase_conflict\" and (.rejection.paths | index(\"$f\"))" "$j"
		if "$REAL_GIT" --git-dir "$TRUNK" show "main:$f" | grep -q 'a2 nested entry'; then fail "$f was union-merged"; fi
		ok "trunk's $f has only a1's line"
	done
	# and an unleased edit to a nested changelog is out of lease (it is not hot)
	W1=$(clone a1-unleased)
	L1=$(acquire "$A1" '["c.py"]')
	echo 'c = 2' >"$W1/c.py"
	echo '- sneaked in' >>"$W1/docs/CHANGELOG.md"
	commit "$W1" "a1: c and docs changelog without a lease" >/dev/null
	local r
	r=$(api POST /v1/land -t "$A1" -d "{\"lease_id\":\"$L1\",\"workspace\":\"$W1\",\"candidate\":\"$("$REAL_GIT" -C "$W1" rev-parse HEAD)\"}")
	echo "   submit with an unleased docs/CHANGELOG.md: $(code "$r") $(body "$r" | jq -c '{error,denial,state:.job.state}')"
	if [ "$(body "$r" | jq -r '.job.id // empty')" != "" ]; then
		j=$(settle "$(body "$r" | jq -r .job.id)")
		jqok "it is refused out_of_lease at landing" '.state == "rejected" and .rejection.reason == "out_of_lease"' "$j"
	else
		jqok "it is refused at submit: out_of_lease naming docs/CHANGELOG.md" '.denial.reason == "out_of_lease" and .denial.paths == ["docs/CHANGELOG.md"]' "$(body "$r")"
	fi
}

########################################################################################################
f_ids() { # lease ids, review B S3
	fresh ids
	before "sortedIDs sorts lexicographically, so L10 < L9: LiveOf's 'oldest first' and warnNext's 'newest' are wrong past L9"
	local A1 A2 r id ids=() i
	A1=$(register a1) A2=$(register a2)
	for ((i = 1; i <= 12; i++)); do
		id=$(acquire "$A1" "[\"p/f$i.py\"]")
		ids+=("$id")
		[ "$id" = L10 ] && break
	done
	echo "   a1's leases: ${ids[*]}"
	eq "a1's last two leases" "${ids[-2]} ${ids[-1]}" "L9 L10"
	# a2 asks for the files of a1's L9 and L10: the denial names its blockers oldest first
	local p9 p10
	p9=$(body "$(api GET /v1/board -t "$(H)")" | jq -r '.leases[] | select(.id=="L9") | .paths[0]')
	p10=$(body "$(api GET /v1/board -t "$(H)")" | jq -r '.leases[] | select(.id=="L10") | .paths[0]')
	r=$(api POST /v1/leases -t "$A2" -d "{\"goal\":\"g\",\"paths\":[\"$p10\",\"$p9\"]}")
	echo "   a2's denial: $(code "$r") blockers $(body "$r" | jq -c '[.denial.blockers[].lease_id]')"
	eq "the denial names the blockers in number order" "$(body "$r" | jq -c '[.denial.blockers[].lease_id]')" '["L9","L10"]'
	r=$(api POST /v1/leases -t "$A2" -d '{"goal":"g","paths":["p/**"]}')
	echo "   a2 asks p/**: blockers $(body "$r" | jq -c '[.denial.blockers[].lease_id]')"
	eq "every blocker of p/** in number order, L10 last" "$(body "$r" | jq -c '[.denial.blockers[].lease_id]')" "$(printf '%s\n' "${ids[@]}" | jq -R . | jq -sc .)"
}

########################################################################################################
step "machine and tree"
date -u +%FT%TZ
uname -r; nproc; free -m; cat /proc/loadavg
echo "HEAD $(git rev-parse HEAD)"
git status --short | sed 's/^/   /'
go version; git --version; command -v jq curl python3 >/dev/null || fail "needs jq, curl, python3"
step "build fleetd and fleet from this tree into the sandbox"
rm -rf "$W"
mkdir -p "$BIN"
go build -o "$BIN/" ./cmd/...
make_shim
sha256sum "$FLEETD" "$FLEET" | sed "s|$W/||"

declare -A RESULT
ORDER=(auth fence b1 b2 b5 b3 b7 b8 ids)
declare -A TITLE=([auth]="A/F2,F3 token-less calls, human-only actions, human_approved (evict: no route, E4/0.0.3, not provable)" [fence]="A/F4 fence on the merged tree (rename on trunk)"
	[b1]="B1 push between check and rebase" [b2]="B2 kill -9 between update-ref and job_landed" [b5]="B5 idempotency key bound to agent and command"
	[b3]="B3/B4 cut and dropped waits retryable under their key" [b7]="B7 no flaky rerun of a static verdict" [b8]="B8 hot-file rule only for the root CHANGELOG.md"
	[ids]="lease ids compare numerically")
FAILED=0
for f in "${ORDER[@]}"; do
	step "${TITLE[$f]}"
	set +e
	(
		set -e
		trap stop EXIT # a failed finding must not leave its fleetd running
		"f_$f"
	)
	rc=$?
	set -e
	stop
	if [ "$rc" = 0 ]; then RESULT[$f]=closed; else RESULT[$f]="NOT CLOSED"; FAILED=$((FAILED + 1)); fi
	echo "   => ${RESULT[$f]}"
done

step "summary"
for f in "${ORDER[@]}"; do printf '   %-11s %s\n' "${RESULT[$f]}" "${TITLE[$f]}"; done
echo "   runtime: $(($(date +%s) - T_START)) s"
if [ "$FAILED" -gt 0 ]; then
	echo "   $FAILED finding(s) NOT CLOSED; sandbox kept at $W"
	exit 1
fi
rm -rf "$W"
echo "ALL ASSERTIONS PASSED"
