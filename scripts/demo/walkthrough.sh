#!/usr/bin/env bash
# The walkthrough (docs/walkthrough.md), run for real: each command is printed with "$ " and then
# run exactly as printed (eval of the same string). scripts/demo/record.sh records
# this under asciinema; run it on its own and it does the same thing, unrecorded.
# The "checks" section is the script's own assertions, not a walkthrough step.
# Bookkeeping lines that print nothing (PIDs, the exit status for record.sh) are
# the only lines not shown.
set -euo pipefail
echo 500 > /proc/self/oom_score_adj 2>/dev/null || true # under memory pressure the kernel kills this job, not a session
cd "$(dirname "$0")/../.."
ROOT=$PWD
STATUS=${DEMO_STATUS:-$ROOT/.work/demo-status}
echo running >"$STATUS"
FLEETD_PID="" A="" B=""
finish() {
	local rc=$?
	for p in $A $B $FLEETD_PID; do kill "$p" 2>/dev/null || true; done
	echo "$rc" >"$STATUS"
}
trap finish EXIT

run() { printf '\n$ %s\n' "$1"; eval "$1"; }
section() { printf '\n\n# --- %s\n' "$1"; }
ok() { printf '   ok: %s\n' "$*"; }
fail() { printf '\n   FAIL: %s\n' "$*"; exit 1; }

section "1. build"
run 'make build'
run 'export PATH=$PWD/bin:$PATH'
run 'DEMO=.work/demo'

section "2. a Rich checkout, and fleet set up on it"
run 'bench/tasks/build_trunk.sh .work/rich-upstream $DEMO/rich'
run 'fleet init --repo $DEMO/rich'
run 'export FLEET_DIR=$PWD/$DEMO/rich/.fleet'
# The recording shows a visible lease wait, so the demo runs with exclusive leases (fleet init writes shared since 0.1.0).
jq '.lease_mode="exclusive"' "$DEMO/rich/.fleet/config.json" >"$DEMO/config.json.new" && mv "$DEMO/config.json.new" "$DEMO/rich/.fleet/config.json"

section "3. start fleetd"
run 'fleetd --dir $FLEET_DIR 2>$DEMO/fleetd.log &'
FLEETD_PID=$!
run 'until fleet status >/dev/null 2>&1; do sleep 0.2; done; fleet status'

section "4. two agents, each in its own workspace"
run 'fleet workspace create alice --with-venv'
run 'fleet agent setup alice --print-token | tee $DEMO/alice.setup | sed -E "s/(FLEET_TOKEN=)[A-Z2-7]+/\1<masked>/"'
run 'fleet workspace create bob --with-venv'
run 'fleet agent setup bob --print-token | tee $DEMO/bob.setup | sed -E "s/(FLEET_TOKEN=)[A-Z2-7]+/\1<masked>/"'

section "5. two tasks that both need rich/console.py"
run 'head -3 bench/tasks/tty-interactive/prompt.md'
run 'head -3 bench/tasks/print-empty-end/prompt.md'

section "6. both agents at once"
run 'run_agent() {  # run_agent NAME TASK: the example line fleet prints for NAME, plus this run'"'"'s permission mode, tools, model and settings
  ( export FLEET_TOKEN=$(grep -oP "FLEET_TOKEN=\K[A-Z2-7]+" $DEMO/$1.setup)
    export PROMPT=$(cat bench/tasks/$2/prompt.md)
    timeout -k 10 1800 bash -c "$(fleet agent command $1 --headless-example) --permission-mode dontAsk --allowedTools \"Read Edit Write NotebookEdit Glob Grep Bash mcp__fleet__*\" --strict-mcp-config --model claude-sonnet-5-5 --effort medium --setting-sources project,local --no-session-persistence"
  ) | scripts/demo/feed.py $1 $DEMO/$1.jsonl
}'
run 'run_agent alice tty-interactive & A=$!'
run 'run_agent bob print-empty-end & B=$!'
run 'watch_fleet() {  # print the board and the lane whenever they change, until both agents are done
  local last= now
  while kill -0 $A 2>/dev/null || kill -0 $B 2>/dev/null; do
    now=$(fleet board --json | jq -c "[.leases[] | [.id, .agent, .status]], [.waits[] | .agent]"; fleet land status --json | jq -c "[.jobs[] | [.id, .state]]")
    if [ "$now" != "$last" ]; then printf "\n[%s] fleet board; fleet land status\n" "$(date +%T)"; fleet board; fleet land status; last=$now; fi
    sleep 2
  done
}'
run 'watch_fleet'
run 'wait $A $B'

section "7. what happened, from fleetd's event log"
run 'fleet land status'
run 'fleet events --json | jq -r '"'"'.[] | select(.type | test("^(lease_granted|wait_started|wait_ended|lease_frozen|job_|lease_released)")) | select(.payload.agent | IN("alice", "bob"))
  | [.id, (.created_at | .[11:19]), .type, .payload.agent, (.payload.lease.id // .payload.lease_id // ""), (.payload.job // ""),
     ((.payload.lease.paths // .payload.patterns // []) | join(" ")), (.payload.verdict.verdict // .payload.digest.sha[0:12] // .payload.reason // "")] | @tsv'"'"' | column -t -s $'"'"'\t'"'"''
run 'fleet digest'

section "8. the landed commits on trunk"
run 'git -C $DEMO/rich fetch -q fleet'
run 'git -C $DEMO/rich log -2 --stat --format="%n%h %s%n%n%(trailers)" fleet/main'

section "checks (this script's assertions, not walkthrough steps)"
fleet events --json >"$DEMO/events.json"
fleet land status --json >"$DEMO/jobs.json"
TRUNK=$FLEET_DIR/trunk.git
tip() { git --git-dir "$TRUNK" rev-parse refs/heads/main; }
for a in alice bob; do
	jq -e --arg a "$a" '[.jobs[] | select(.agent == $a and .state == "landed")] | length == 1' "$DEMO/jobs.json" >/dev/null || fail "$a has no landed job"
	ok "$a: one job, landed"
done
python3 - "$DEMO/events.json" "$DEMO/order.json" <<'PY'
import json, sys
ev = json.load(open(sys.argv[1]))
pair = {"alice", "bob"}
holds, leases = {}, {}
for e in ev:
    p = e["payload"]
    if e["type"] in ("lease_granted", "lease_extended"):
        l = p["lease"]
        if l["agent"] in pair and "rich/console.py" in (l.get("paths") or []) + (l.get("new_paths") or []):
            leases[l["id"]] = l["agent"]
            holds.setdefault(l["agent"], [e["id"], None])
    if e["type"] == "lease_released" and p.get("lease_id") in leases:
        holds[leases[p["lease_id"]]][1] = e["id"]
named = []
for e in ev:
    p = e["payload"]
    if p.get("agent") not in pair:
        continue
    me = p["agent"]
    other = (pair - {me}).pop()
    if e["type"] == "wait_started" and "rich/console.py" in p["patterns"] and other in holds and holds[other][0] < e["id"] and (holds[other][1] is None or e["id"] < holds[other][1]):
        named.append(f"{me} waited on rich/console.py while {other} held it (event {e['id']})")
    blockers = (p.get("denial") or {}).get("blockers") or (p.get("edit") or {}).get("blockers") or []
    if any(b["agent"] == other and "rich/console.py" in b["paths"] for b in blockers):
        named.append(f"{me} was {e['type']} on rich/console.py with {other} named as holder (event {e['id']})")
assert named, f"nobody waited on rich/console.py: holds={holds}"
for n in named:
    print("   ok:", n)
rej = [e["payload"]["rejection"]["reason"] for e in ev if e["type"] == "job_rejected" and e["payload"].get("agent") in pair]
print("   rejections:", rej or "none")
landed = [e["payload"] for e in ev if e["type"] == "job_landed" and e["payload"].get("agent") in pair]
assert len(landed) == 2 and {l["agent"] for l in landed} == pair, f"want one landing each: {landed}"
json.dump({"first": landed[0]["digest"]["sha"], "second": landed[1]["digest"]["sha"],
           "first_agent": landed[0]["agent"], "second_agent": landed[1]["agent"], "waits": named}, open(sys.argv[2], "w"))
PY
FIRST=$(jq -r .first "$DEMO/order.json")
SECOND=$(jq -r .second "$DEMO/order.json")
[ "$(tip)" = "$SECOND" ] || fail "trunk is not the second landing"
[ "$(git --git-dir "$TRUNK" rev-parse "$SECOND^")" = "$FIRST" ] || fail "the second landing does not sit on the first"
[ "$(git --git-dir "$TRUNK" rev-parse "$FIRST^")" = "$(cat bench/tasks/TRUNK_SHA)" ] || fail "the first landing does not sit on the starting trunk"
ok "trunk moved by exactly two commits, one per landing: ${FIRST:0:12} then ${SECOND:0:12}"
for c in "$FIRST" "$SECOND"; do
	for k in Fleet-Job Fleet-Lease Fleet-Candidate; do
		[ -n "$(git --git-dir "$TRUNK" show -s --format="%(trailers:key=$k,valueonly)" "$c")" ] || fail "${c:0:12} has no $k trailer"
	done
done
ok "both commits carry Fleet-Job, Fleet-Lease and Fleet-Candidate trailers"
git --git-dir "$TRUNK" show "$SECOND:CHANGELOG.md" >"$DEMO/changelog.md"
if grep -q '^<<<<<<<\|^>>>>>>>' "$DEMO/changelog.md"; then fail "conflict markers in CHANGELOG.md"; fi
for a in alice bob; do
	job=$(jq -c --arg a "$a" '[.jobs[] | select(.agent == $a and .state == "landed")] | last' "$DEMO/jobs.json")
	ws=$(fleet workspace list --json | jq -r --arg a "$a" '.[] | select(.name == $a) | .path')
	lines=$(git -C "$ws" diff "$(jq -r .merge_base <<<"$job")" "$(jq -r .candidate <<<"$job")" -- CHANGELOG.md | grep '^+[^+]' | grep -v '^+## \|^+### ' | sed 's/^+//' || true)
	[ -n "$lines" ] || fail "$a added no CHANGELOG line"
	while IFS= read -r line; do
		grep -qF -- "$line" "$DEMO/changelog.md" || fail "$a's CHANGELOG line is not on trunk: $line"
	done <<<"$lines"
done
ok "CHANGELOG.md (a hot file, merged at landing) has both agents' lines and no conflict markers"
for id in tty-interactive print-empty-end; do
	t=$ROOT/$DEMO/hidden-$id
	rm -rf "$t"
	git clone -q --no-checkout "$TRUNK" "$t"
	git -C "$t" checkout -q "$SECOND"
	git -C "$t" apply "$ROOT/bench/tasks/$id/hidden_tests.patch"
	file=$(jq -r .hidden_tests.file "bench/tasks/$id/task.json")
	(cd "$t" && env -u COLUMNS -u LINES -u FORCE_COLOR -u NO_COLOR -u TTY_COMPATIBLE -u TTY_INTERACTIVE TERM=unknown PYTHONDONTWRITEBYTECODE=1 \
		"$ROOT/.work/tasks/venv/bin/python" -m pytest -p no:cacheprovider --color=no -q "$file" </dev/null >"$t.log" 2>&1) || { tail -20 "$t.log"; fail "$id: hidden tests failed on trunk"; }
	ok "$id: hidden tests pass on trunk ${SECOND:0:12}: $(tail -1 "$t.log")"
done
[ "$(grep -c 'level=ERROR' "$DEMO/fleetd.log" || true)" = 0 ] || fail "fleetd logged an error"
ok "fleetd logged no error"

section "9. stop, and leave a plain repository"
run 'kill %fleetd; wait %fleetd || true'
FLEETD_PID=""
run 'fleet workspace destroy alice; fleet workspace destroy bob'
run 'fleet uninstall --repo $DEMO/rich || true'
run 'git -C $DEMO/rich merge --ff-only fleet/main'
run 'fleet uninstall --repo $DEMO/rich'
run 'git -C $DEMO/rich status --short --branch; git -C $DEMO/rich remote; git -C $DEMO/rich log --oneline -3'
printf '\nwalkthrough: done\n'
