#!/usr/bin/env bash
# LLM-free scale evidence (protocol §5.6, plan.md "scale evidence"). Synthetic agents resampled from the
# pilot's S3 event logs (bench/scale/distributions.json) drive the REAL fleetd built from this tree: real
# SQLite event log, real lease FSM, real lane, real `git update-ref` into a real bare trunk with one real
# commit per landing. Only the verifier is stubbed (verifier_command -> bench/scale/stub_verifier.py: a
# sampled sleep and the pilot's verdict rates). N=100 and N=1,000, alternating, three runs each, every run
# with faults: agents dying holding a lease and returning as zombies, duplicate idempotency keys, and a
# kill -9 of fleetd mid-run. After each run the invariants are asserted from the log and trunk
# (bench/scale/check.py exits non-zero on any failure, and so does this script).
# Run: scripts/proof/scale.sh          Transcript and tables: docs/proof/scale/
# Env: PLAN="100:a 1000:a ..." (N:label[:driver,args,comma-separated]), DURATION=600, DURATION_1000=900,
#      COMPRESSION=10 (agent side), VERIFY_COMPRESSION=1000, KILL_AT=0.5, STRESS=1000:overload:100:1000:180
set -euo pipefail
echo 500 > /proc/self/oom_score_adj 2>/dev/null || true  # under memory pressure the kernel kills this proof, not a session
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
OUT=${OUT:-$ROOT/docs/proof/scale}
if [ -z "${FLEET_PROOF_INNER:-}" ]; then
	mkdir -p "$OUT"
	FLEET_PROOF_INNER=1 "$0" "$@" 2>&1 | tee "$OUT/transcript.txt"
	exit "${PIPESTATUS[0]}"
fi
cd "$ROOT"
DURATION=${DURATION:-600}           # seconds per run; DURATION_<N> overrides it for one N
DURATION_1000=${DURATION_1000:-900}  # N=1,000: long enough that agents cycle more than once
COMPRESSION=${COMPRESSION:-10}             # agent side: think and work times, lease TTL and wait
VERIFY_COMPRESSION=${VERIFY_COMPRESSION:-1000}  # the stubbed verifier
STRESS=${STRESS-1000:overload:100:1000:180}  # N:label:agent C:verifier C:seconds; empty to skip
KILL_AT=${KILL_AT:-0.5}
PLAN=${PLAN:-"100:r1 1000:r1 100:r2 1000:r2 100:r3 1000:r3 1000:nohub:--hub-share=0"}
WORKROOT=$ROOT/.work/scale
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1

step() { printf '\n== %s\n' "$*"; }
fail() { printf '\n   FAIL: %s\n' "$*" >&2; exit 1; }

step "machine"
date -u +%FT%TZ
uname -r; nproc; free -m; cat /proc/loadavg
git rev-parse HEAD; git status --short | head -20
go version; python3 --version; git --version
avail=$(free -m | awk '/^Mem:/{print $7}')
[ "$avail" -gt 3500 ] || fail "only ${avail} MB available; this needs about 3 GB"
step "build fleetd and fleet from this tree"
go build -o bin/ ./cmd/...
go test -count=1 -run TestCommandVerdicts ./internal/verify
step "distributions from the pilot's event logs"
python3 bench/scale/distributions.py >/dev/null
python3 - <<'EOF'
import json
d = json.load(open("bench/scale/distributions.json"))
print(json.dumps(d["rates"], indent=None))
for k, v in d["summaries"].items():
    print(f"  {k:28s} {v}")
EOF
step "fsync ceiling: one writer, WAL, synchronous=FULL, one row per transaction, same disk"
python3 - "$WORKROOT" <<'EOF'
import os, sqlite3, sys, time
d = sys.argv[1]; os.makedirs(d, exist_ok=True); p = os.path.join(d, "fsync-probe.db")
for s in ("", "-wal", "-shm"):
    try: os.remove(p + s)
    except FileNotFoundError: pass
c = sqlite3.connect(p, isolation_level=None); c.execute("PRAGMA journal_mode=WAL"); c.execute("PRAGMA synchronous=FULL")
c.execute("CREATE TABLE e (id INTEGER PRIMARY KEY AUTOINCREMENT, payload TEXT)")
n, t = 0, time.monotonic()
while time.monotonic() - t < 5:
    c.execute("BEGIN IMMEDIATE"); c.execute("INSERT INTO e (payload) VALUES (?)", ("x" * 400,)); c.execute("COMMIT"); n += 1
print(f"fsync_ceiling_commits_per_s {n / (time.monotonic() - t):.0f}")
c.close(); [os.remove(p + s) for s in ("", "-wal", "-shm") if os.path.exists(p + s)]
EOF

# run_one N LABEL "DRIVER ARGS" AGENT_C VERIFY_C DURATION MODE   (MODE: measured | stress)
run_one() {
	local n=$1 label=$2 extra=$3 comp=$4 vcomp=$5 dur=$6 mode=$7
	local name="n${n}-${label}" w="$WORKROOT/n${n}-${label}" o="$OUT/runs/n${n}-${label}"
	[ "$mode" = measured ] || o="$OUT/stress/n${n}-${label}"
	step "run $name ($mode): $n agents, ${dur}s, agent compression ${comp}, verifier compression ${vcomp}, kill -9 at ${KILL_AT} ${extra}"
	rm -rf "$w" "$o"
	mkdir -p "$WORKROOT" "$o"
	python3 bench/scale/driver.py prepare --work "$w" --compression "$comp" --verify-compression "$vcomp" >/dev/null
	local fdir="$w/seed/.fleet"
	# The scale run replays the pilot's exclusive-lease contention and bench/scale/check.py asserts grants disjoint from
	# live leases: exclusive leases (fleet init writes lease_mode shared since 0.1.0).
	jq '.lease_mode="exclusive"' "$fdir/config.json" >"$w/cfg.json" && cp "$w/cfg.json" "$fdir/config.json"
	# A supervisor that restarts fleetd when it dies, as systemd's Restart=always would.
	(
		while [ ! -f "$w/stop" ]; do
			"${FLEETD_BIN:-$ROOT/bin/fleetd}" --dir "$fdir" >>"$w/fleetd.log" 2>&1 &
			echo $! >"$w/fleetd.pid"
			wait $! || true
		done
	) &
	local sup=$!
	# The load generator runs in its own CPU-quota cgroup (one core), so it cannot starve fleetd.
	local kill_s
	kill_s=$(python3 -c "print(${dur} * ${KILL_AT})")
	set +e
	systemd-run --user --scope --quiet -p CPUQuota=100% -- \
		python3 bench/scale/driver.py run --work "$w" --out "$o" --pidfile "$w/fleetd.pid" \
		--agents "$n" --duration "$dur" --kill-at "$kill_s" $extra
	local drc=$?
	set -e
	touch "$w/stop"
	kill -TERM "$(cat "$w/fleetd.pid")" 2>/dev/null || true
	wait "$sup" || true
	[ "$drc" = 0 ] || fail "driver exited $drc"
	grep -c 'fleetd stopped cleanly' "$w/fleetd.log" >/dev/null || fail "fleetd did not stop cleanly at the end"
	local only=""
	[ "$mode" = measured ] || only=--safety-only
	python3 bench/scale/check.py --work "$w" --out "$o" $only || fail "invariants failed in $name"
	gzip -c "$w/fleetd.log" >"$o/fleetd.log.gz"
	gzip -f "$o/calls.tsv"
	grep -v 'msg=request' "$w/fleetd.log" | tail -n 40 >"$o/fleetd-nonrequest-tail.txt"
	cp "$w/seed/.fleet/config.json" "$o/fleet-config.json"
	du -sh "$w/seed/.fleet/events.db" "$w/seed/.fleet/trunk.git" | sed 's/^/   size /'
	rm -rf "$w"  # the disk is small; everything the report needs is in $o
	cat /proc/loadavg
}

for item in $PLAN; do
	IFS=: read -r n label extra <<<"$item"
	extra=${extra//,/ }  # driver args are comma-separated inside one PLAN item
	dvar="DURATION_$n"
	run_one "$n" "$label" "${extra:-}" "$COMPRESSION" "$VERIFY_COMPRESSION" "${!dvar:-$DURATION}" measured
done
if [ -n "$STRESS" ]; then
	# Overload, labelled as such and never a measured row: agents 100x as chatty as the pilot's,
	# which saturates fleetd at N=1,000 (see README). Only the safety invariants must hold.
	IFS=: read -r n label sc svc sd <<<"$STRESS"
	run_one "$n" "$label" "" "$sc" "$svc" "$sd" stress
fi

step "report"
python3 bench/scale/report.py --runs "$OUT/runs" --stress "$OUT/stress" --out "$OUT/tables.md"
cat "$OUT/tables.md"
step "all scale runs passed every invariant"
