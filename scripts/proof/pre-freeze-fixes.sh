#!/usr/bin/env bash
# Proof of the three pre-freeze fixes recorded open in reviews/adversarial-v0.0.1/decisions.md row 25,
# on the real fleetd and fleet built from this tree. No containers, no Rich: a one-file git repo.
#   1. A retried acquire after its lease died: a1 acquires under Idempotency-Key K1 (TTL 2s in the
#      config); the retry while the lease lives is 200 with the same lease, replayed; after the TTL
#      the retry under K1 is a 409 whose denial says not_active and names the lease, with no lease
#      in the body (as a ticket wait on a dead grant is, review 0.1.0 F5). Then the same after a
#      release, and nothing was appended by either retry.
#   2. fleet export with an option-shaped --remote (--upload-pack=..., -oProxyCommand=...), a
#      command transport (ext::, fd::), an option-shaped branch, and an option-shaped origin URL in
#      the repo's config: each is refused with a message naming why, and a git wrapper first on PATH
#      shows no git process ran with the value; a canary file the payloads would create is absent.
#      Control: an ordinary export to a file:// remote pushes.
#   3. uv.lock and dependency_build_changed: shown by the Go test TestUVLockChangeNeedsAHuman
#      (internal/verify), which runs Verify with a stub build-deps.sh and a fake docker on PATH. A
#      real-binary run needs the verifier container, which this proof does not start.
# Transcript: docs/proof/pre-freeze-fixes/transcript.txt
set -euo pipefail
echo 500 > /proc/self/oom_score_adj 2>/dev/null || true  # under memory pressure the kernel kills this proof, not a session
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
if [ -z "${FLEET_PROOF_INNER:-}" ]; then
	mkdir -p "$ROOT/docs/proof/pre-freeze-fixes"
	FLEET_PROOF_INNER=1 "$0" "$@" 2>&1 | tee "$ROOT/docs/proof/pre-freeze-fixes/transcript.txt"
	exit "${PIPESTATUS[0]}"
fi
W=$ROOT/.work/pff; D=$W/seed/.fleet; SOCK=$D/fleetd.sock; DPID=""; A=0
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
step() { printf '\n== %s\n' "$*"; }
ok() { A=$((A + 1)); printf '   ok: %s\n' "$*"; }
fail() { printf '\n   FAIL: %s\n' "$*" >&2; tail -5 "$W/fleetd.log" >&2 2>/dev/null || true; exit 1; }
eq() { [ "$2" = "$3" ] || fail "$1: got '$2', want '$3'"; ok "$1 ($2)"; }
has() { case "$2" in *"$3"*) ok "$1";; *) fail "$1: '$2' does not contain '$3'";; esac; }
stop() { if [ -n "$DPID" ]; then kill -TERM "$DPID" 2>/dev/null || true; wait "$DPID" 2>/dev/null || true; fi; DPID=""; }
trap stop EXIT
call() { curl -s --unix-socket "$SOCK" -H "Authorization: Bearer $2" "${@:4}" -X "$1" "http://x$3"; }
callc() { curl -s -w '\n%{http_code}' --unix-socket "$SOCK" -H "Authorization: Bearer $2" "${@:4}" -X "$1" "http://x$3"; } # body, then the code
code_of() { tail -1 <<<"$1"; }
body_of() { head -1 <<<"$1"; }
last_id() { curl -s --unix-socket "$SOCK" http://x/v1/health | jq -r .last_event_id; }

step "0. build this tree; a one-file repo; fleetd up with lease_ttl 2s"
rm -rf "$W"; mkdir -p "$W/bin" "$W/seed" "$W/gitwrap"
(cd "$ROOT" && go build -o "$W/bin/" ./cmd/fleet ./cmd/fleetd)
ok "built .work/pff/bin from $(git -C "$ROOT" rev-parse --short HEAD) plus the working tree"
(cd "$W/seed" && git init -q -b main . && echo 'a = 1' >a.py && git add -A && git -c user.name=t -c user.email=t@fleet.invalid commit -qm seed)
"$W/bin/fleet" init --repo "$W/seed" >/dev/null
jq '.lease_ttl = "2s"' "$D/config.json" >"$D/config.json.new" && mv "$D/config.json.new" "$D/config.json"
"$W/bin/fleetd" --dir "$D" >>"$W/fleetd.log" 2>&1 & DPID=$!
for _ in $(seq 100); do [ -S "$SOCK" ] && curl -sf -o /dev/null --unix-socket "$SOCK" http://x/v1/health && break; sleep 0.1; done
curl -sf -o /dev/null --unix-socket "$SOCK" http://x/v1/health || fail "fleetd did not come up"
H=$(cat "$D/human.token")
T1=$(call POST "$H" /v1/agents -H 'Content-Type: application/json' -d '{"Name":"a1"}' | jq -r .token)
[ ${#T1} -gt 20 ] || fail "register a1"
ok "fleetd up, agent a1 registered"

step "1. a retried acquire after its lease died answers not_active (decisions row 25)"
body='{"goal":"g","paths":["a.py"]}'
r=$(callc POST "$T1" /v1/leases -H 'Idempotency-Key: K1' -H 'Content-Type: application/json' -d "$body")
eq "acquire a.py under K1" "$(code_of "$r")" 200
L1=$(body_of "$r" | jq -r .lease.id)
r=$(callc POST "$T1" /v1/leases -H 'Idempotency-Key: K1' -H 'Content-Type: application/json' -d "$body")
eq "control: the retry while $L1 lives replays the grant" "$(code_of "$r") $(body_of "$r" | jq -r '[.replayed, .lease.id, .lease.status] | join(" ")')" "200 true $L1 active"
before=$(last_id)
sleep 3
r=$(callc POST "$T1" /v1/leases -H 'Idempotency-Key: K1' -H 'Content-Type: application/json' -d "$body")
printf '   the retry after the TTL: %s\n' "$r" | head -1
eq "the retry after the 2s TTL is a 409" "$(code_of "$r")" 409
eq "its denial says not_active and names $L1, replayed, no lease in the body" \
	"$(body_of "$r" | jq -r '[.denial.reason, .denial.lease_id, .replayed, (.lease == null)] | join(" ")')" "not_active $L1 true true"
eq "the board agrees: $L1 is not live" "$(call GET "$H" /v1/board | jq --arg id "$L1" '[.leases[] | select(.id==$id and .status=="active")] | length')" 0
r=$(callc POST "$T1" /v1/leases -H 'Idempotency-Key: K2' -H 'Content-Type: application/json' -d '{"goal":"g","paths":["b.py"]}')
L2=$(body_of "$r" | jq -r .lease.id)
eq "acquire b.py under K2" "$(code_of "$r")" 200
eq "release $L2" "$(code_of "$(callc POST "$T1" "/v1/leases/$L2/release")")" 200
mid=$(last_id)
r=$(callc POST "$T1" /v1/leases -H 'Idempotency-Key: K2' -H 'Content-Type: application/json' -d '{"goal":"g","paths":["b.py"]}')
eq "the retry under K2 after the release: 409 not_active naming $L2" \
	"$(code_of "$r") $(body_of "$r" | jq -r '[.denial.reason, .denial.lease_id, (.lease == null)] | join(" ")')" "409 not_active $L2 true"
eq "the retry appended nothing (last event id)" "$(last_id)" "$mid"
[ "$before" -le "$mid" ] || fail "event ids went back"
stop

step "2. fleet export refuses option-shaped values before git runs them (decisions row 25)"
REMOTE=$W/remote.git; git init -q --bare -b main "$REMOTE"
REAL_GIT=$(command -v git); CANARY=$W/canary; ARGV=$W/git-argv
printf '#!/bin/sh\nprintf "%%s\\n" "$*" >> %s\nexec %s "$@"\n' "$ARGV" "$REAL_GIT" >"$W/gitwrap/git"; chmod +x "$W/gitwrap/git"
fx() { (cd "$W/seed" && env -u FLEET_TOKEN -u FLEET_TOKEN_FILE -u FLEET_WORKSPACE -u FLEET_WORKSPACE_DIR PATH="$W/gitwrap:$PATH" "$W/bin/fleet" export --dir "$D" "$@"); }
refused() { # refused LABEL WANT-IN-MESSAGE VALUE ARGS...
	local label=$1 want=$2 value=$3; shift 3
	: >"$ARGV"
	local out rc=0
	out=$(fx "$@" 2>&1) || rc=$?
	[ "$rc" -ne 0 ] || fail "$label: exit 0: $out"
	has "$label: refused, exit $rc: $(head -1 <<<"$out")" "$out" "$want"
	if grep -qF -- "$value" "$ARGV"; then fail "$label: git ran with it: $(grep -F -- "$value" "$ARGV")"; fi
	ok "$label: no git process ran with it ($(wc -l <"$ARGV") git call(s), none carrying it)"
	[ ! -e "$CANARY" ] || fail "$label: the canary exists"
}
refused "--remote=--upload-pack=..." "would read as an option" "--upload-pack=touch $CANARY" "--remote=--upload-pack=touch $CANARY" review/x
refused "--remote=-oProxyCommand=..." "would read as an option" "-oProxyCommand=touch $CANARY" "--remote=-oProxyCommand=touch $CANARY" review/x
refused "--remote=ext::sh -c ..." "runs a command" "ext::sh -c touch% $CANARY" "--remote=ext::sh -c touch% $CANARY" review/x
refused "--remote=fd::3" "file descriptor" "fd::3" "--remote=fd::3" review/x
refused "branch -oProxyCommand=..." "is not a branch name" "-oProxyCommand=touch $CANARY" "--remote=file://$REMOTE" -- "-oProxyCommand=touch $CANARY"
git -C "$W/seed" config remote.origin.url "--upload-pack=touch $CANARY"
: >"$ARGV"; rc=0; out=$(fx review/x 2>&1) || rc=$?
[ "$rc" -ne 0 ] || fail "an option-shaped origin URL was accepted: $out"
has "origin URL --upload-pack=... in the repo's config: refused, exit $rc: $(head -1 <<<"$out")" "$out" "would read as an option"
if grep -v '^remote get-url' "$ARGV" | grep -qF -- "--upload-pack"; then fail "git ran with the origin URL: $(cat "$ARGV")"; fi
ok "only 'git remote get-url -- origin' ran; no git call carried the URL as an option"
[ ! -e "$CANARY" ] || fail "the canary exists"
ok "no payload ran: $CANARY does not exist"
git -C "$W/seed" config --unset remote.origin.url
: >"$ARGV"
out=$(fx --remote="file://$REMOTE" review/ok 2>&1) || fail "control export: $out"
eq "control: an ordinary export pushes review/ok" "$(git -C "$REMOTE" rev-parse refs/heads/review/ok)" "$(git -C "$D/trunk.git" rev-parse refs/heads/main)"
has "control: git ls-remote and push ran with -- before the remote" "$(cat "$ARGV")" "push --quiet -- file://$REMOTE"

step "3. uv.lock and dependency_build_changed: the Go test is the evidence (no container in this proof)"
out=$(cd "$ROOT" && go test ./internal/verify -run 'TestUVLockChangeNeedsAHuman|TestDepsKeyRefusesWhatIsNotAFileAndKeepsOldKeys|TestDependencyChangeNeedsAHuman' -count=1 -v 2>&1) || fail "go test: $out"
for t in TestUVLockChangeNeedsAHuman TestDepsKeyRefusesWhatIsNotAFileAndKeepsOldKeys TestDependencyChangeNeedsAHuman; do
	has "$t passes" "$out" "--- PASS: $t"
done

printf '\nALL %d ASSERTIONS PASSED\n' "$A"
