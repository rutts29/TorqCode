#!/usr/bin/env bash
# Proof of the lease merge rule on the real fleetd built from this tree. No containers: a two-file git repo.
# The case is the real four-agent smoke of 2026-11-11 on agno (refresh-tools): an agent took two leases, a
# second agent queued for both, the first agent's land_submit was refused for files outside the one lease it
# named, and the lease_extend the refusal told it to make answered "deadlock": the extend queued behind the
# second agent's ticket, which was waiting on the first agent. It released everything and went to the back.
#   1. a1 holds L1 (models/base.py, a new test file) and L2 (agent/agent.py); a2 takes a ticket on both.
#   2. a1 extends L2 over L1's paths with a wait: 200, the lease in the answer is L2, active, holding all of
#      them; L1 is released; a2's ticket is still queued at position 1. The same call again under the same
#      key replays the same answer and appends nothing.
#   3. What is not a merge stays as it was: an extend that adds a path only a2's ticket wants is a 409 conflict;
#      an acquire (no lease named to survive) of a path a1 holds and a2 wants is a 409 conflict.
#   4. a1 releases L2: a2's ticket is granted both paths (it waited on one lease, not on a leftover second one).
# Landing across the merged lease is not run here (it needs the verifier container): the fence reads the
# lease's patterns, which step 2 shows. Transcript: docs/proof/lease-merge/transcript.txt
set -euo pipefail
echo 500 > /proc/self/oom_score_adj 2>/dev/null || true  # under memory pressure the kernel kills this proof, not a session
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
if [ -z "${FLEET_PROOF_INNER:-}" ]; then
	mkdir -p "$ROOT/docs/proof/lease-merge"
	FLEET_PROOF_INNER=1 "$0" "$@" 2>&1 | tee "$ROOT/docs/proof/lease-merge/transcript.txt"
	exit "${PIPESTATUS[0]}"
fi
W=$ROOT/.work/lease-merge; D=$W/seed/.fleet; SOCK=$D/fleetd.sock; DPID=""; A=0
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
step() { printf '\n== %s\n' "$*"; }
ok() { A=$((A + 1)); printf '   ok: %s\n' "$*"; }
fail() { printf '\n   FAIL: %s\n' "$*" >&2; tail -5 "$W/fleetd.log" >&2 2>/dev/null || true; exit 1; }
eq() { [ "$2" = "$3" ] || fail "$1: got '$2', want '$3'"; ok "$1 ($2)"; }
stop() { if [ -n "$DPID" ]; then kill -TERM "$DPID" 2>/dev/null || true; wait "$DPID" 2>/dev/null || true; fi; DPID=""; }
trap stop EXIT
call() { curl -s --unix-socket "$SOCK" -H "Authorization: Bearer $2" "${@:4}" -X "$1" "http://x$3"; }
callc() { curl -s -w '\n%{http_code}' --unix-socket "$SOCK" -H "Authorization: Bearer $2" "${@:4}" -X "$1" "http://x$3"; } # body, then the code
code_of() { tail -1 <<<"$1"; }
body_of() { head -1 <<<"$1"; }
last_id() { curl -s --unix-socket "$SOCK" http://x/v1/health | jq -r .last_event_id; }
J=(-H 'Content-Type: application/json')

step "0. build this tree; a two-file repo; fleetd up; agents a1 and a2"
rm -rf "$W"; mkdir -p "$W/bin" "$W/seed/models" "$W/seed/agent"
(cd "$ROOT" && go build -o "$W/bin/" ./cmd/fleet ./cmd/fleetd)
ok "built .work/lease-merge/bin from $(git -C "$ROOT" rev-parse --short HEAD) plus the working tree"
(cd "$W/seed" && git init -q -b main . && echo 'a = 1' >models/base.py && echo 'b = 1' >agent/agent.py && git add -A && git -c user.name=t -c user.email=t@fleet.invalid commit -qm seed)
"$W/bin/fleet" init --repo "$W/seed" >/dev/null
# It proves denials and waits on overlapping leases, so it runs with exclusive leases (fleet init writes shared since 0.1.0).
jq '.lease_mode = "exclusive"' "$D/config.json" >"$D/config.json.new" && mv "$D/config.json.new" "$D/config.json"
"$W/bin/fleetd" --dir "$D" >>"$W/fleetd.log" 2>&1 & DPID=$!
for _ in $(seq 100); do [ -S "$SOCK" ] && curl -sf -o /dev/null --unix-socket "$SOCK" http://x/v1/health && break; sleep 0.1; done
curl -sf -o /dev/null --unix-socket "$SOCK" http://x/v1/health || fail "fleetd did not come up"
H=$(cat "$D/human.token")
T1=$(call POST "$H" /v1/agents "${J[@]}" -d '{"Name":"a1"}' | jq -r .token)
T2=$(call POST "$H" /v1/agents "${J[@]}" -d '{"Name":"a2"}' | jq -r .token)
[ ${#T1} -gt 20 ] && [ ${#T2} -gt 20 ] || fail "register"
ok "fleetd up, a1 and a2 registered"

step "1. a1 holds two leases; a2 queues for both"
r=$(callc POST "$T1" /v1/leases "${J[@]}" -d '{"goal":"models part","paths":["models/base.py"],"new_paths":["tests/test_new.py"]}')
eq "a1 acquires models/base.py and a new test file" "$(code_of "$r")" 200; L1=$(body_of "$r" | jq -r .lease.id)
r=$(callc POST "$T1" /v1/leases "${J[@]}" -d '{"goal":"agent wiring","paths":["agent/agent.py"]}')
eq "a1 acquires agent/agent.py" "$(code_of "$r")" 200; L2=$(body_of "$r" | jq -r .lease.id)
r=$(callc POST "$T2" /v1/leases "${J[@]}" -d '{"goal":"other work","paths":["models/base.py","agent/agent.py"],"wait":"1s"}')
printf '   a2: %s\n' "$(body_of "$r" | jq -c '{reason: .denial.reason, ticket: .denial.ticket, position: .denial.position}')"
eq "a2's acquire of both with a wait is queued with a ticket at position 1" "$(code_of "$r") $(body_of "$r" | jq -r '[.denial.reason, .denial.position] | join(" ")')" "409 queued 1"
TK=$(body_of "$r" | jq -r .denial.ticket)

step "2. a1 extends $L2 over $L1's paths: a merge, granted at once, $L1 absorbed, a2 keeps its place"
ext='{"paths":["models/base.py"],"new_paths":["tests/test_new.py"],"wait":"1s"}'
r=$(callc POST "$T1" "/v1/leases/$L2/extend" -H 'Idempotency-Key: MERGE' "${J[@]}" -d "$ext")
printf '   the extend: %s\n' "$(body_of "$r" | jq -c '{lease: (.lease | {id, status, paths, new_paths}), denial}')"
eq "the extend is a 200" "$(code_of "$r")" 200
eq "its answer is $L2, active, holding all three paths" \
	"$(body_of "$r" | jq -r '[.lease.id, .lease.status, ((.lease.paths + (.lease.new_paths // [])) | sort | join(","))] | join(" ")')" "$L2 active agent/agent.py,models/base.py,tests/test_new.py"
board=$(call GET "$H" /v1/board)
eq "the board: $L1 is no longer live, $L2 is the only live lease of a1" "$(jq -r '[.leases[] | select(.agent=="a1" and (.status=="active" or .status=="frozen")) | .id] | join(",")' <<<"$board")" "$L2"
r2=$(callc GET "$T2" "/v1/leases/tickets/$TK/wait?timeout=0s")
eq "a2's ticket is still queued at position 1, now behind $L2 alone" "$(body_of "$r2" | jq -r '[.denial.reason, .denial.position, ([.denial.blockers[].lease_id] | join(","))] | join(" ")')" "queued 1 $L2"
before=$(last_id)
r=$(callc POST "$T1" "/v1/leases/$L2/extend" -H 'Idempotency-Key: MERGE' "${J[@]}" -d "$ext")
eq "the same call again under its key replays the same lease" "$(code_of "$r") $(body_of "$r" | jq -r '[.replayed, .lease.id, .lease.status] | join(" ")')" "200 true $L2 active"
eq "and appended nothing (last event id)" "$(last_id)" "$before"

step "3. what is not a merge stays as it was"
r=$(callc POST "$T1" /v1/leases "${J[@]}" -d '{"goal":"more","paths":["kept.py"]}')
eq "a1 acquires kept.py (free, no ticket wants it)" "$(code_of "$r")" 200; L3=$(body_of "$r" | jq -r .lease.id)
eq "a2 drops its ticket" "$(code_of "$(callc POST "$T2" "/v1/leases/tickets/$TK/drop")")" 200
r=$(callc POST "$T2" /v1/leases "${J[@]}" -d '{"goal":"other work","paths":["kept.py","wanted.py","models/base.py","agent/agent.py"],"wait":"1s"}')
eq "a2 queues again, for kept.py, wanted.py and a1's two files" "$(code_of "$r") $(body_of "$r" | jq -r .denial.reason)" "409 queued"; TK=$(body_of "$r" | jq -r .denial.ticket)
r=$(callc POST "$T1" "/v1/leases/$L2/extend" "${J[@]}" -d '{"paths":["kept.py","wanted.py"]}')
eq "an extend over kept.py (a1's) and wanted.py (free, but a2's ticket wants it) is not a merge: 409 conflict" "$(code_of "$r") $(body_of "$r" | jq -r .denial.reason)" "409 conflict"
r=$(callc POST "$T1" /v1/leases "${J[@]}" -d '{"goal":"again","paths":["kept.py"]}')
eq "an acquire of kept.py, which a1 holds and a2's ticket wants, names no lease to survive: 409 conflict" "$(code_of "$r") $(body_of "$r" | jq -r .denial.reason)" "409 conflict"
eq "a1 still holds $L2 and $L3" "$(call GET "$H" /v1/board | jq -r '[.leases[] | select(.agent=="a1" and .status=="active") | .id] | join(",")')" "$L2,$L3"

step "4. a1 releases what it holds: a2's ticket is granted everything it asked for"
eq "release $L3" "$(code_of "$(callc POST "$T1" "/v1/leases/$L3/release")")" 200
eq "release $L2" "$(code_of "$(callc POST "$T1" "/v1/leases/$L2/release")")" 200
r=$(callc GET "$T2" "/v1/leases/tickets/$TK/wait?timeout=5s")
eq "a2's ticket wait: 200, an active lease over all four paths" \
	"$(code_of "$r") $(body_of "$r" | jq -r '[.lease.status, (.lease.paths | sort | join(","))] | join(" ")')" "200 active agent/agent.py,kept.py,models/base.py,wanted.py"
stop

printf '\nALL %d ASSERTIONS PASSED\n' "$A"
