#!/usr/bin/env bash
# Proof of the early overlap warning (docs/design/0.1.0-no-idle-agents.md, part 1) on the real fleetd and fleet
# binaries built from this tree. Zero-token scripted agents reach fleetd through real `fleet mcp` stdio servers, as
# Claude Code does (scripts/proof/overlap_warning.py), and the hook through the real `fleet hook pre-tool-use`
# command, so what is asserted is the text an agent reads. No containers: a small Python repo whose verifier is a
# local command running the repo's own unittest suite on the exact commit under verification. Asserts, on real output:
#   1. two agents whose uncommitted edits collide (both append at the end of calc.py) are each told, once, on an
#      ordinary fleet call: the file, the other agent, its goal (agent_written), its colliding lines, its state, the
#      advice; more calls with nothing new carry no repeat; one overlap_warned event per agent told;
#   2. the warned agent moves its function clear of those lines; both land with no conflict round;
#   3. the control: the same pair of edits by two agents that do not act on the warning: the second is rejected
#      rebase_conflict and needs one round (sync, resolve, land);
#   4. two agents editing the same file on different lines are told nothing;
#   5. (a fresh pair: a repeat inside two minutes is held back, step 8c) the other side landing changes the message:
#      told again, state landed, the job named, advice workspace_sync;
#   6. the hook path: the real hook command passes a pending overlap to the model as hookSpecificOutput
#      .additionalContext with no permissionDecision, exit 0; the next MCP call still carries it once (fleetd cannot
#      see whether Claude Code showed the hook's context), then neither route repeats it; one event per route;
#   7. a restart replays what was told: no repeat after it, the told events unchanged;
#   8. the snapshot store stays bounded: a 1.5 GB untracked file is not stored, a 1.8 MB file rewritten every half
#      second for 30 s leaves the store under 4 MiB (each pass empties it), 38 MB of changed files backs the workspace
#      off (logged) and leaves nothing; no fleet call meanwhile over the 5 s workspace-check bound;
#   8b. one agent landing twice, in two files the same unsynced agent changed: one overlap, each file naming its
#      landing, and no repeat over six more passes;
#   8c. a flood: the other side changes its colliding line every 3 s; nothing told for 45 s, then after the 2-minute
#      interval the newest version once, with held_back counting the versions not told;
#   9. timings: no fleet call other than land_submit (which blocks through verification by design) took longer than
#      the 5 s workspace-check bound.
# Any mismatch exits non-zero. Run through tools/capped.sh. Transcript: docs/proof/overlap-warning/
set -euo pipefail
echo 500 > /proc/self/oom_score_adj 2>/dev/null || true  # under memory pressure the kernel kills this proof, not a session

ROOT=$(cd "$(dirname "$0")/../.." && pwd)
OUT=$ROOT/docs/proof/overlap-warning
if [ -z "${FLEET_PROOF_INNER:-}" ]; then
	mkdir -p "$OUT"
	FLEET_PROOF_INNER=1 "$0" "$@" 2>&1 | tee "$OUT/transcript.txt"
	exit "${PIPESTATUS[0]}"
fi
cd "$ROOT"
W=$ROOT/.work/proof-overlap-warning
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

step "0. build the binaries from this tree; a small repo; fleet init"
rm -rf "$W"
mkdir -p "$BIN" "$REPO/tests"
go build -o "$BIN/" ./cmd/...
ok "fleet and fleetd in $BIN"
cat >"$REPO/calc.py" <<'EOF'
"""A small module several agents change at once."""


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
"$BIN/fleet" init --repo "$REPO" >/dev/null
[ "$(jq -r .lease_mode "$D/config.json")" = shared ] || fail "fleet init must write lease_mode shared"
ok "fleet init writes lease_mode shared"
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
SOCK=/tmp/fleet-overlap-warning-$(id -u).sock
jq --arg s "$W/verify.sh" --arg v "$ROOT/verifier" --arg k "$SOCK" \
	'.verifier_command=[$s] | .verifier_dir=$v | .verify_timeout="60s" | .socket_path=$k | .lease_wait="3s" | .ticket_wait="20s" | .test_paths=["tests"]' \
	"$D/config.json" >"$W/cfg.json"
cp "$W/cfg.json" "$D/config.json"
export FLEET_DIR=$D
"$BIN/fleetd" --dir "$D" >>"$W/fleetd.log" 2>&1 &
SETUP_PID=$!
for _ in $(seq 100); do "$BIN/fleet" status --json >/dev/null 2>&1 && break; sleep 0.1; done
"$BIN/fleet" status --json >/dev/null || fail "fleetd did not start"
for n in a b c d e f g h i j k l m n slow; do
	"$BIN/fleet" workspace create "$n" --json >"$W/ws-$n.json"
	"$BIN/fleet" agent setup "$n" --print-token --json >"$W/setup-$n.json"
	chmod 600 "$W/setup-$n.json"
	[ "$(jq -r '.token | length' "$W/setup-$n.json")" -ge 32 ] || fail "no token for $n"
done
ok "agents a, b (warned pair), c, d (control pair), e, f (other lines), g, h (landing), i, j (hook, restart), k, l (two landings), m, n (flood) and slow registered, each with its own workspace"
kill -TERM "$SETUP_PID"
wait "$SETUP_PID" || true
SETUP_PID=""

export FLEET=$BIN/fleet FLEETD=$BIN/fleetd PROOF_OUT=$OUT PROOF_WORK=$W
python3 -I "$ROOT/scripts/proof/overlap_warning.py" || fail "the driver failed (above)"
printf '\nall assertions passed: %d in this script, the driver'"'"'s count above\n' "$N"
