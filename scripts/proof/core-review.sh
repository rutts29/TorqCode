#!/usr/bin/env bash
# Proof of the fixes to the 0.1.0 core review (reviews/adversarial-0.1.0/core/findings.md), on the real
# fleetd and fleet built from this tree. No containers, no Rich: a one-file git repo is enough.
#   1. F1/F2: agent a1's lease request is cut mid-call by a raw socket client, CUTS times, at delays
#      spread over 0 to 3 ms. After each cut: fleetd's last event id is the log's max id; the log and
#      the board agree on the file; a2 asking for the file is told the truth and never gets a lease
#      id the log already has; a1's retry under its key answers what the log holds. Every RESTART_EVERY
#      cuts fleetd is stopped and started and must show the same board.
#   2. F4: one Idempotency-Key on two lease ids: the second release (and extend) is a 409; the
#      second lease is untouched.
#   3. F6: a non-ASCII key is a 400; an ASCII key's identical retry replays.
#   4. F3: fleetd dies between a release's COMMIT and its Serve batch's (the release row is written
#      into the stopped daemon's log). The fleetd from before the fix (BEFORE, built from the commit
#      the review read) starts and leaves the ticket queued behind nothing; this tree's fleetd
#      grants it at start.
#   5. fleetd stops and starts cleanly with the same board and the log's last id.
#   6. A copy of every event log under .work (this proof's included) and $CORE_REVIEW_LOGS opens with
#      this tree's engine: replay, then Open's own appends through the gap check.
# Transcript: docs/proof/core-review/transcript.txt
set -euo pipefail
echo 500 > /proc/self/oom_score_adj 2>/dev/null || true  # under memory pressure the kernel kills this proof, not a session
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
if [ -z "${FLEET_PROOF_INNER:-}" ]; then
	mkdir -p "$ROOT/docs/proof/core-review"
	FLEET_PROOF_INNER=1 "$0" "$@" 2>&1 | tee "$ROOT/docs/proof/core-review/transcript.txt"
	exit "${PIPESTATUS[0]}"
fi
CUTS=${CUTS:-240} RESTART_EVERY=${RESTART_EVERY:-60} BEFORE=${BEFORE:-2870bfc}
W=$ROOT/.work/core-review/run; D=$W/seed/.fleet; SOCK=$D/fleetd.sock; DPID=""; A=0
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
step() { printf '\n== %s\n' "$*"; }
ok() { A=$((A + 1)); [ -n "${QUIET:-}" ] || printf '   ok: %s\n' "$*"; }
fail() { printf '\n   FAIL: %s\n' "$*" >&2; tail -5 "$W/fleetd.log" >&2 2>/dev/null || true; exit 1; }
eq() { [ "$2" = "$3" ] || fail "$1: got '$2', want '$3'"; ok "$1 ($2)"; }
stop() { if [ -n "$DPID" ]; then kill -TERM "$DPID" 2>/dev/null || true; wait "$DPID" 2>/dev/null || true; fi; DPID=""; }
trap stop EXIT
start() { # start BIN_DIR
	"$1/fleetd" --dir "$D" >>"$W/fleetd.log" 2>&1 & DPID=$!
	for _ in $(seq 100); do
		[ -S "$SOCK" ] && curl -sf -o /dev/null --unix-socket "$SOCK" http://x/v1/health && return 0
		kill -0 "$DPID" 2>/dev/null || fail "fleetd ($1) exited at start: $(tail -2 "$W/fleetd.log")"
		sleep 0.1
	done
	fail "fleetd ($1) did not come up"
}
call() { curl -s --unix-socket "$SOCK" -H "Authorization: Bearer $2" "${@:4}" -X "$1" "http://x$3"; }
callc() { curl -s -w '\n%{http_code}' --unix-socket "$SOCK" -H "Authorization: Bearer $2" "${@:4}" -X "$1" "http://x$3"; } # body, then the code on its own line
health_id() { curl -s --unix-socket "$SOCK" http://x/v1/health | jq -r .last_event_id; }
# The log, read by SQLite itself (read-only), not through fleetd: its max id, and for a file the
# lease_granted rows that name it as "id agent" lines.
logq() { python3 - "$D/events.db" "$@" <<'PY'
import json, sqlite3, sys
db = sqlite3.connect("file:%s?mode=ro" % sys.argv[1], uri=True)
if sys.argv[2] == "max":
    print(db.execute("SELECT max(id) FROM events").fetchone()[0])
elif sys.argv[2] == "grants":  # every lease_granted naming the file
    for (p,) in db.execute("SELECT payload FROM events WHERE type='lease_granted'"):
        l = json.loads(p)["lease"]
        if sys.argv[3] in l["paths"]:
            print(l["id"], l["agent"])
elif sys.argv[2] == "lease":  # how many lease_granted rows carry this lease id
    print(sum(1 for (p,) in db.execute("SELECT payload FROM events WHERE type='lease_granted'") if json.loads(p)["lease"]["id"] == sys.argv[3]))
PY
}
# settle: fleetd's last id equals the log's max id. A request still in flight can make them differ for
# a moment; a divergence (F1) is permanent, so a bounded retry tells the two apart.
settle() {
	local h m
	for _ in $(seq 100); do
		h=$(health_id); m=$(logq max)
		[ "$h" = "$m" ] && { ok "$1: fleetd's last event id is the log's max id ($m)"; return 0; }
		sleep 0.02
	done
	fail "$1: fleetd says last_event_id $h, the log's max id is $m"
}
board() { call GET "$H" /v1/board | jq -cS '[.leases[] | {id, agent, paths, status}] | sort_by(.id)'; }

step "0. build this tree and the fleetd from before the fixes ($BEFORE); a one-file repo; fleetd up"
rm -rf "$W"; mkdir -p "$W/bin" "$W/before-src" "$W/before" "$W/seed"
(cd "$ROOT" && go build -o "$W/bin/" ./cmd/fleet ./cmd/fleetd)
git -C "$ROOT" archive "$BEFORE" | tar -x -C "$W/before-src"
(cd "$W/before-src" && go build -o "$W/before/" ./cmd/fleet ./cmd/fleetd)
ok "built .work/core-review/run/bin (this tree: $(git -C "$ROOT" rev-parse --short HEAD) plus the working tree) and .work/core-review/run/before ($BEFORE)"
(cd "$W/seed" && git init -q -b main . && echo 'a = 1' >a.py && git add -A && git -c user.name=t -c user.email=t@fleet.invalid commit -qm seed)
"$W/bin/fleet" init --repo "$W/seed" >/dev/null
# This proof takes one lease per cut request for a single agent, far past the default cap of 16 live leases per agent (surface review F1b).
# It proves a denial and a queue on one file, so it runs with exclusive leases (fleet init writes shared since 0.1.0).
jq '.max_leases_per_agent = 100000 | .lease_mode = "exclusive"' "$W/seed/.fleet/config.json" >"$W/seed/.fleet/config.json.new" && mv "$W/seed/.fleet/config.json.new" "$W/seed/.fleet/config.json"
start "$W/bin"
H=$(cat "$D/human.token")
T1=$(call POST "$H" /v1/agents -H 'Content-Type: application/json' -d '{"Name":"a1"}' | jq -r .token)
T2=$(call POST "$H" /v1/agents -H 'Content-Type: application/json' -d '{"Name":"a2"}' | jq -r .token)
[ ${#T1} -gt 20 ] && [ ${#T2} -gt 20 ] || fail "register"
ok "fleetd up, agents a1 and a2 registered"


# The client that goes away: a complete request, then the socket is closed after N microseconds.
cat >"$W/cut.py" <<'PY'
import socket, sys, time
sock, token, key, usec, body = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4]), sys.argv[5]
req = ("POST /v1/leases HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer %s\r\nIdempotency-Key: %s\r\n"
       "Content-Type: application/json\r\nContent-Length: %d\r\n\r\n%s" % (token, key, len(body), body)).encode()
s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
s.connect(sock)
s.sendall(req)
t = time.perf_counter()
while (time.perf_counter() - t) * 1e6 < usec:
    pass
s.close()
PY

step "1a. control: the same cut against the fleetd from before the fix leaves the log ahead of memory"
stop; DMAIN=$D; D=$W/ctl/.fleet; SOCK=$D/fleetd.sock
mkdir -p "$W/ctl" && (cd "$W/ctl" && git init -q -b main . && echo 'a = 1' >a.py && git add -A && git -c user.name=t -c user.email=t@fleet.invalid commit -qm seed)
"$W/bin/fleet" init --repo "$W/ctl" >/dev/null
start "$W/before"
TC=$(call POST "$(cat "$D/human.token")" /v1/agents -H 'Content-Type: application/json' -d '{"Name":"c1"}' | jq -r .token)
hit=""
for i in $(seq 1 300); do
	python3 "$W/cut.py" "$SOCK" "$TC" "c-$i" $(( (i * 37) % 3001 )) "{\"goal\":\"g\",\"paths\":[\"c$i.py\"]}"
	sleep 0.03
	if [ "$(health_id)" != "$(logq max)" ]; then
		sleep 0.3
		h=$(health_id) m=$(logq max)
		[ "$h" != "$m" ] && { hit=$i; break; }
	fi
done
stop; D=$DMAIN; SOCK=$D/fleetd.sock
start "$W/bin"
[ -n "$hit" ] || fail "control: no divergence in 300 cuts on the old fleetd (timing); rerun"
ok "old fleetd, cut $hit: last_event_id $h, the log's max id $m: the check below catches F1"

step "1. F1/F2: $CUTS lease requests cut mid-call (0 to 3000 us after sending); restart every $RESTART_EVERY"
written=0 refused=0
for i in $(seq 1 "$CUTS"); do
	f="src/f$i.py" key="cut-$i" usec=$(( (i * 37) % 3001 ))
	[ $((i % 10)) -eq 0 ] && usec=0
	body="{\"goal\":\"g\",\"paths\":[\"$f\"]}"
	python3 "$W/cut.py" "$SOCK" "$T1" "$key" "$usec" "$body"
	sleep 0.02 # let fleetd finish the request it is in
	now="{\"goal\":\"g\",\"paths\":[\"$f\"],\"wait\":\"0s\"}" # the same request, answered without waiting (the key's tag leaves the wait out)
	r2=$(callc POST "$T2" /v1/leases -H 'Content-Type: application/json' -d "$now")
	r1=$(callc POST "$T1" /v1/leases -H "Idempotency-Key: $key" -H 'Content-Type: application/json' -d "$now")
	c2=${r2##*$'\n'} b2=${r2%$'\n'*} c1=${r1##*$'\n'} b1=${r1%$'\n'*}
	# Judge by what the log says, after all three calls: whichever order fleetd took them in, exactly one
	# agent holds the file, the board says the same, and each agent was told the truth.
	QUIET=1 settle "cut $i"
	grants=$(logq grants "$f")
	inmem=$(call GET "$H" /v1/board | jq -r --arg f "$f" '[.leases[] | select(.paths|index($f)) | .id + " " + .agent] | join(",")')
	[ "$(wc -l <<<"$grants")" = 1 ] && [ -n "$grants" ] || fail "cut $i ($usec us): want exactly one grant on $f in the log, got [$grants]"
	[ "$grants" = "$inmem" ] || fail "cut $i ($usec us): the log has the grant [$grants] on $f, the board has [$inmem]"
	lid=${grants%% *}
	[ "$(logq lease "$lid")" = 1 ] || fail "cut $i: lease id $lid is in the log $(logq lease "$lid") times"
	A=$((A + 3))
	if [ "${grants#* }" = a1 ]; then # the cut request was written: a1 holds the file
		written=$((written + 1))
		[ "$c2" = 409 ] || fail "cut $i: a1 holds $lid on $f in the log, yet a2 got $c2: $b2"
		[ "$c1" = 200 ] && [ "$(jq -r '.lease.id + " " + .lease.agent + " " + (.replayed|tostring)' <<<"$b1")" = "$lid a1 true" ] ||
			fail "cut $i: a1's retry should replay $lid, got $c1: $b1"
		[ $((i % 3)) -eq 0 ] || call POST "$T1" "/v1/leases/$lid/release" >/dev/null # every third stays held, so the board compared across restarts is not empty
	else # refused before the write: nothing of a1's ran, so a2 got the file and a1's retry was denied
		refused=$((refused + 1))
		[ "$c2" = 200 ] && [ "$(jq -r .lease.id <<<"$b2")" = "$lid" ] || fail "cut $i: the log gives $f to a2 as $lid, yet a2 got $c2: $b2"
		[ "$c1" = 409 ] && [ "$(jq -r '.denial.reason' <<<"$b1")" = conflict ] || fail "cut $i: a1's retry should be denied, got $c1: $b1"
		call POST "$T2" "/v1/leases/$lid/release" >/dev/null
	fi
	A=$((A + 2))
	if [ $((i % RESTART_EVERY)) -eq 0 ]; then
		QUIET=1 settle "cut $i, before the restart"; b=$(board)
		stop; start "$W/bin"
		settle "cut $i, restarted"
		eq "cut $i: the board after the restart is the board before it" "$(board)" "$b"
		echo "   after $i cuts: $(board | jq length) leases held on the board; $written written and answered as written, $refused refused before the write"
	fi
done
kill -0 "$DPID" || fail "fleetd died"
eq "cuts that were written plus cuts refused before the write" "$((written + refused))" "$CUTS"
[ "$written" -gt 0 ] && [ "$refused" -gt 0 ] || fail "the cut delays should give both outcomes: $written written, $refused refused"
ok "both outcomes seen: $written written, $refused refused before the write"
eq "fleetd logged no divergence" "$(grep -c 'diverged\|never applied' "$W/fleetd.log" || true)" 0

step "2. F4: one key on two lease ids"
acq() { call POST "$T1" /v1/leases -H 'Content-Type: application/json' -d "{\"goal\":\"g\",\"paths\":[\"$1\"]}" | jq -r .lease.id; }
status_of() { call GET "$H" /v1/board | jq -r --arg id "$1" '[.leases[] | select(.id==$id)] | if length==1 then .[0].status + " " + (.[0].paths|join(",")) else "not on the board" end'; }
LA=$(acq a.py) LB=$(acq b.py) LC=$(acq c.py) LD=$(acq d.py)
r=$(callc POST "$T1" "/v1/leases/$LA/release" -H 'Idempotency-Key: K-release'); eq "release $LA under K-release" "${r##*$'\n'}" 200
r=$(callc POST "$T1" "/v1/leases/$LB/release" -H 'Idempotency-Key: K-release'); eq "release $LB under the same key is refused" "${r##*$'\n'}" 409
echo "   $(head -1 <<<"$r" | cut -c1-200)"
eq "$LB untouched" "$(status_of "$LB")" "active b.py"
r=$(callc POST "$T1" "/v1/leases/$LA/release" -H 'Idempotency-Key: K-release'); eq "the first release's retry still replays" "${r##*$'\n'} $(head -1 <<<"$r" | jq -r .replayed)" "200 true"
r=$(callc POST "$T1" "/v1/leases/$LC/extend" -H 'Idempotency-Key: K-extend' -H 'Content-Type: application/json' -d '{"paths":["e.py"]}'); eq "extend $LC with e.py under K-extend" "${r##*$'\n'}" 200
r=$(callc POST "$T1" "/v1/leases/$LD/extend" -H 'Idempotency-Key: K-extend' -H 'Content-Type: application/json' -d '{"paths":["e.py"]}'); eq "extend $LD under the same key is refused" "${r##*$'\n'}" 409
eq "$LD untouched" "$(status_of "$LD")" "active d.py"

step "3. F6: keys outside printable ASCII"
body='{"goal":"g","paths":["u.py"]}'
r=$(callc POST "$T1" /v1/leases -H 'Idempotency-Key: clé-1' -H 'Content-Type: application/json' -d "$body"); eq "key clé-1 is refused up front" "${r##*$'\n'}" 400
echo "   $(head -1 <<<"$r")"
eq "nothing ran under it: leases on u.py" "$(call GET "$H" /v1/board | jq '[.leases[] | select(.paths|index("u.py"))] | length')" 0
r=$(callc POST "$T1" /v1/leases -H 'Idempotency-Key: cle-1' -H 'Content-Type: application/json' -d "$body"); eq "control: ASCII key cle-1" "${r##*$'\n'}" 200
r=$(callc POST "$T1" /v1/leases -H 'Idempotency-Key: cle-1' -H 'Content-Type: application/json' -d "$body"); eq "control: its identical retry replays" "${r##*$'\n'} $(head -1 <<<"$r" | jq -r .replayed)" "200 true"

step "4. F3: fleetd dies between a release's COMMIT and the Serve batch's"
LH=$(acq hub.py)
r=$(callc POST "$T2" /v1/leases -H 'Content-Type: application/json' -d '{"goal":"g","paths":["hub.py"],"wait":"1ms"}')
TK=$(head -1 <<<"$r" | jq -r .denial.ticket)
eq "a2 queues behind a1's $LH on hub.py" "${r##*$'\n'} $(head -1 <<<"$r" | jq -r .denial.reason)" "409 queued"
stop
python3 - "$D/events.db" "$LH" <<'PY'
import datetime, json, secrets, sqlite3, sys
db = sqlite3.connect(sys.argv[1])
now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
db.execute("INSERT INTO events (type, schema_version, idempotency_key, actor, payload, created_at) VALUES (?, 2, ?, 'a1', ?, ?)",
           ("lease_released", secrets.token_hex(13).upper() + "#lease.Release#0", json.dumps({"agent": "a1", "lease_id": sys.argv[2]}), now))
db.commit()
PY
ok "the release of $LH is in the stopped daemon's log, its Serve batch is not"
wait_ticket() { callc GET "$T2" "/v1/leases/tickets/$TK/wait?timeout=0s"; }
start "$W/before"
r=$(wait_ticket)
eq "fleetd from before the fix: ticket $TK still queued behind nothing" "${r##*$'\n'} $(head -1 <<<"$r" | jq -c '[.denial.reason, (.denial.blockers|length), (.denial.ahead|length)]')" '409 ["queued",0,0]'
stop
start "$W/bin"
r=$(wait_ticket)
eq "this tree's fleetd: ticket $TK granted at start" "${r##*$'\n'} $(head -1 <<<"$r" | jq -r '.lease.agent + " " + (.lease.paths|join(","))')" "200 a2 hub.py"
settle "after the start that served it"

step "5. a clean stop and start keeps the state"
b=$(board) h=$(health_id)
stop; start "$W/bin"
eq "same board" "$(board)" "$b"
settle "after the restart"
[ "$(health_id)" -gt "$h" ] || fail "the start should append daemon_started after $h"
ok "the start appended its own events after $h (now $(health_id))"
stop

step "6. every event log under .work${CORE_REVIEW_LOGS:+ and \$CORE_REVIEW_LOGS} opens with this tree's engine (copies)"
mkdir -p "$ROOT/.work/core-review/openlogs"
cp "$ROOT/docs/proof/core-review/openlogs.go.txt" "$ROOT/.work/core-review/openlogs/main.go"
mapfile -t logs < <(find "$ROOT/.work" ${CORE_REVIEW_LOGS:-} -name events.db -not -path '*/core-review/orig/*' 2>/dev/null | sort)
[ "${#logs[@]}" -gt 0 ] || fail "no logs found"
(cd "$ROOT" && go run ./.work/core-review/openlogs "${logs[@]}") | sed "s|$ROOT/||; s|${CORE_REVIEW_LOGS:-@@}|\$CORE_REVIEW_LOGS|" | tee "$W/openlogs.txt"
grep -q "^ok .*core-review/run/seed/.fleet/events.db" "$W/openlogs.txt" || fail "this proof's own log was not opened"
ok "${#logs[@]} logs: $(tail -1 "$W/openlogs.txt")"

printf '\nPASS: %d assertions\n' "$A"
