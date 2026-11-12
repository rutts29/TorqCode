#!/usr/bin/env bash
# Proof of shared leases (docs/design/0.1.0-no-idle-agents.md, part 1) on the real fleetd and fleet binaries built
# from this tree. Zero-token agents a, b, c, d reach fleetd through real `fleet mcp` stdio servers, as Claude Code
# does (scripts/proof/shared_leases.py), so what is asserted is the text an agent reads. No containers: a small
# Python repo whose verifier is a local command that runs the repo's own unittest suite on the exact commit under
# verification, so a landing still needs a passing suite. Asserts, on real output:
#   1. fleet init writes lease_mode shared; a and b get calc.py at once, each grant naming the other (agent, goal,
#      marked agent_written), each with its own fencing epoch;
#   2. two edits to calc.py that do not overlap both land, the second rebased onto the first;
#   3. two overlapping edits: the second is rejected rebase_conflict naming calc.py and the landing that touched it
#      (job, agent, goal); workspace_sync leaves conflict markers and names that landing; the author resolves,
#      git add, workspace_sync finishes the rebase (no editor), land_submit lands; trunk's suite passes on the tip;
#   4. a change outside its lease is refused (out_of_lease), shared or not;
#   5. an exclusive request waits for both sharers, and a later shared request waits behind its ticket (not
#      ahead of it); when the sharers leave the exclusive one is granted, then the shared one after it;
#   3b. the review of 2026-11-12, finding 1: two conflicting hunks in a shared Markdown file, one fixed, git add -A,
#      workspace_sync: refused, naming the block left, the rebase still in progress; resolved, it lands with no marker;
#   3c. markers committed by hand in a Markdown file inside the lease: rejected conflict_markers naming file and
#      lines, trunk unchanged; the same lease then lands a file whose only ======= is a heading underline;
#   6. lease_mode exclusive (fleet reload) reproduces today's denial on overlap; a shared lease held across the
#      reload, extended with one free file, is granted and stays shared (finding 3); a new acquire is exclusive;
#   7. a log written by the fleetd of the commit before this change (OLD, 1bec9bb by default) is served by this fleetd:
#      its lease replays exclusive and still blocks a shared request.
# Any mismatch exits non-zero. Run through tools/capped.sh. Transcript: docs/proof/shared-leases/
set -euo pipefail
echo 500 > /proc/self/oom_score_adj 2>/dev/null || true  # under memory pressure the kernel kills this proof, not a session

ROOT=$(cd "$(dirname "$0")/../.." && pwd)
OUT=$ROOT/docs/proof/shared-leases
if [ -z "${FLEET_PROOF_INNER:-}" ]; then
	mkdir -p "$OUT"
	FLEET_PROOF_INNER=1 "$0" "$@" 2>&1 | tee "$OUT/transcript.txt"
	exit "${PIPESTATUS[0]}"
fi
cd "$ROOT"
W=$ROOT/.work/proof-shared-leases
BIN=$W/bin
REPO=$W/repo
D=$REPO/.fleet
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
export XDG_STATE_HOME=$W/state  # workspaces are made here, not in the home directory
N=0
step() { printf '\n== %s\n' "$*"; }
ok() { N=$((N + 1)); printf '   ok: %s\n' "$*"; }
fail() {
	printf '\n   FAIL: %s\n' "$*" >&2
	[ -f "$W/fleetd.log" ] && { echo "   --- fleetd.log (tail)" >&2; tail -15 "$W/fleetd.log" | sed 's/^/   | /' >&2; }
	exit 1
}
SETUP_PID=""
trap '[ -n "$SETUP_PID" ] && kill -TERM "$SETUP_PID" 2>/dev/null || true' EXIT

OLD=${OLD:-1bec9bb} # the last commit before shared leases: its leases have no mode
step "0. build both binaries from this tree, and fleetd from $OLD (before this change); a small repo; fleet init"
rm -rf "$W"
mkdir -p "$BIN" "$W/old" "$REPO/tests"
go build -o "$BIN/" ./cmd/...
if git show "$OLD:internal/lease/lease.go" | grep -q 'json:"shared'; then fail "$OLD already has shared leases: it cannot stand for a log written before them"; fi
git archive "$OLD" | tar -x -C "$W/old"
(cd "$W/old" && go build -o "$W/old/fleetd" ./cmd/fleetd)
ok "this tree's fleet and fleetd in $BIN; fleetd of $OLD, whose leases have no shared field, in $W/old"
cat >"$REPO/calc.py" <<'EOF'
"""A small module two agents change at once."""


def add(a, b):
    return a + b


def sub(a, b):
    return a - b


def mul(a, b):
    return a * b


def div(a, b):
    return a / b
EOF
cat >"$REPO/tests/test_calc.py" <<'EOF'
import unittest

import calc


class TestCalc(unittest.TestCase):
    def test_add(self):
        self.assertEqual(calc.add(2, 3), 5)

    def test_div(self):
        self.assertEqual(calc.div(6, 3), 2)
EOF
touch "$REPO/tests/__init__.py"
(cd "$REPO" && git init -q -b main . && git add -A && git -c user.name=t -c user.email=t@fleet.invalid commit -qm seed)
(cd "$REPO" && python3 -m unittest discover -s tests -t . -q) 2>&1 | tail -1
"$BIN/fleet" init --repo "$REPO" >/dev/null
[ "$(jq -r .lease_mode "$D/config.json")" = shared ] || fail "fleet init must write lease_mode shared, got $(jq -r .lease_mode "$D/config.json")"
ok "fleet init writes lease_mode shared"
# The verifier: the repo's own suite on the exact commit under verification, from trunk.git.
cat >"$W/verify.sh" <<EOF
#!/bin/sh
T=\$(mktemp -d)
git --git-dir="$D/trunk.git" archive "\$FLEET_CANDIDATE" | tar -x -C "\$T"
if (cd "\$T" && python3 -m unittest discover -s tests -t . -q) >"\$T.log" 2>&1; then
	echo '{"verdict":"pass","reasons":[]}'
else
	echo '{"verdict":"fail","reasons":[{"code":"pass_to_pass_failed","message":"unittest failed on the candidate"}]}'
fi
echo "\$FLEET_JOB \$FLEET_CANDIDATE \$(tail -1 \$T.log)" >>"$W/verifier.log"
rm -rf "\$T" "\$T.log"
EOF
chmod +x "$W/verify.sh"
SOCK=/tmp/fleet-shared-leases-$(id -u).sock
jq --arg s "$W/verify.sh" --arg v "$ROOT/verifier" --arg k "$SOCK" \
	'.verifier_command=[$s] | .verifier_dir=$v | .verify_timeout="60s" | .socket_path=$k | .lease_wait="3s" | .ticket_wait="20s" | .test_paths=["tests"]' \
	"$D/config.json" >"$W/cfg.json"
cp "$W/cfg.json" "$D/config.json"
export FLEET_DIR=$D
"$BIN/fleetd" --dir "$D" >>"$W/fleetd.log" 2>&1 &
SETUP_PID=$!
for _ in $(seq 100); do "$BIN/fleet" status --json >/dev/null 2>&1 && break; sleep 0.1; done
"$BIN/fleet" status --json >/dev/null || fail "fleetd did not start"
for n in a b c d; do
	"$BIN/fleet" workspace create "$n" --json >"$W/ws-$n.json"
	"$BIN/fleet" agent setup "$n" --print-token --json >"$W/setup-$n.json"
	chmod 600 "$W/setup-$n.json"
	[ "$(jq -r '.token | length' "$W/setup-$n.json")" -ge 32 ] || fail "no token for $n"
done
ok "agents a, b, c, d registered, each with its own workspace"
kill -TERM "$SETUP_PID"
wait "$SETUP_PID" || true
SETUP_PID=""

export FLEET=$BIN/fleet FLEETD=$BIN/fleetd OLD_FLEETD=$W/old/fleetd PROOF_OUT=$OUT PROOF_WORK=$W
python3 -I "$ROOT/scripts/proof/shared_leases.py" || fail "the driver failed (above)"
printf '\nall assertions passed: %d in this script, the driver'"'"'s count above\n' "$N"
