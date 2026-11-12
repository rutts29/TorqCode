#!/usr/bin/env bash
# Proof of the 0.0.2 scale fixes (docs/proof/scale/README.md, "Findings" 1-6) on the REAL fleetd built
# from this tree. One run of the scale driver (bench/scale/) at N=1,000 with the pilot's hub share, a
# kill -9 of fleetd half way and a supervisor that restarts it, exactly as scripts/proof/scale.sh runs
# its measured rows, but 600 s long (not 900): long enough that a holder killed early returns as a zombie
# after 2.5 x TTL = 450 s, so check.py's zombie_submit_refused has something to check (a 300 s run has none).
# The scale run waits for the 1-minute load average to fall under 2.5, so other jobs on the box do not
# set the latency figures. Then explicit assertions:
#   (a) every invariant in bench/scale/check.py PASSes (check.py exits non-zero otherwise)
#   (b) GET /v1/board p99 < 500 ms and fleetd CPU < 60% (before: p99 68-80 s, CPU 108-109%, same N)
#   (c) zero 409 "still waiting" answers to a blocked acquire retried under its key after the kill -9
#   (d) zero false out_of_lease refusals at submit
#   (e) the cost of a command does not grow with history: BenchmarkCommandsAtHistory at 10k and 50k
#       events, five alternating repeats, median 50k / median 10k under 1.3 (v0.0.1: 516 -> 89 events/s)
# The before figures are recomputed here from docs/proof/scale/runs/n${N}-r{1,2,3} with the same code.
# Run: scripts/proof/scale-fixes.sh      Transcript: docs/proof/scale-fixes/transcript.txt (N=100: transcript-n100.txt)
# Env: N=1000 DURATION=600 MAX_LOAD=2.5 COMPRESSION=10 VERIFY_COMPRESSION=1000 KILL_AT=0.5
set -euo pipefail
echo 500 > /proc/self/oom_score_adj 2>/dev/null || true  # under memory pressure the kernel kills this proof, not a session
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
OUT=${OUT:-$ROOT/docs/proof/scale-fixes}
if [ -z "${FLEET_PROOF_INNER:-}" ]; then
	mkdir -p "$OUT"
	FLEET_PROOF_INNER=1 "$0" "$@" 2>&1 | tee "$OUT/transcript$([ "${N:-1000}" = 1000 ] || echo "-n${N}").txt"
	exit "${PIPESTATUS[0]}"
fi
cd "$ROOT"
DURATION=${DURATION:-600}
MAX_LOAD=${MAX_LOAD:-2.5}
COMPRESSION=${COMPRESSION:-10}
VERIFY_COMPRESSION=${VERIFY_COMPRESSION:-1000}
KILL_AT=${KILL_AT:-0.5}
N=${N:-1000}
W=$ROOT/.work/scale-fixes/n$N
O=$OUT/run-n$N
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1

step() { printf '\n== %s\n' "$*"; }
fail() { printf '\n   FAIL: %s\n' "$*" >&2; exit 1; }

step "machine"
date -u +%FT%TZ
uname -r; nproc; free -m; cat /proc/loadavg
git rev-parse HEAD; git status --short | head -30
go version; python3 --version; git --version
avail=$(free -m | awk '/^Mem:/{print $7}')
[ "$avail" -gt 3500 ] || fail "only ${avail} MB available; this needs about 3 GB"

step "build fleetd and fleet from this tree; the fixes' own tests under -race"
go build ./... && go vet ./internal/api ./internal/engine ./internal/lease ./internal/queue
go build -o bin/ ./cmd/...
go test -race -count=1 ./internal/lease ./internal/queue ./internal/engine ./internal/lander
go test -race -count=1 -run 'TestSubmitCheck|TestWarning|TestEveryCall|TestTicketRoutes' ./internal/api

step "(e) command cost against history: 10k and 50k events, five alternating repeats, on tmpfs as review E measured"
go test -run '^$' -bench BenchmarkCommandsAtHistory -benchtime 1000x -count 5 ./internal/engine | tee "$OUT/bench-history.txt"
python3 - "$OUT/bench-history.txt" <<'EOF'
import re, statistics, sys
ns = {}
for line in open(sys.argv[1]):
    m = re.match(r"BenchmarkCommandsAtHistory/events=(\d+)-\d+\s+\d+\s+(\d+) ns/op", line)
    if m:
        ns.setdefault(int(m[1]), []).append(int(m[2]))
assert set(ns) == {10000, 50000} and all(len(v) == 5 for v in ns.values()), f"want 5 runs of each size, got {ns}"
a, b = statistics.median(ns[10000]), statistics.median(ns[50000])
print(f"median ns per agent cycle (5 commands): 10k events {a:.0f}, 50k events {b:.0f}, ratio {b / a:.2f}")
if b / a >= 1.3:
    print(f"FAIL  command cost grows with history: ratio {b / a:.2f}")
    sys.exit(1)
print("PASS  command_cost_flat_in_history")
EOF

step "wait for a quiet box (1-minute load under $MAX_LOAD)"
until awk -v m="$MAX_LOAD" '{exit !($1 < m)}' /proc/loadavg; do sleep 15; done
cat /proc/loadavg
step "run n$N: $N agents, ${DURATION}s, pilot hub share, agent compression $COMPRESSION, verifier compression $VERIFY_COMPRESSION, kill -9 at $KILL_AT"
rm -rf "$W" "$O"
mkdir -p "$(dirname "$W")" "$O"
python3 bench/scale/driver.py prepare --work "$W" --compression "$COMPRESSION" --verify-compression "$VERIFY_COMPRESSION" >/dev/null
fdir="$W/seed/.fleet"
# The scale run replays the pilot's exclusive-lease contention and bench/scale/check.py asserts grants disjoint from
# live leases: exclusive leases (fleet init writes lease_mode shared since 0.1.0).
jq '.lease_mode="exclusive"' "$fdir/config.json" >"$W/cfg.json" && cp "$W/cfg.json" "$fdir/config.json"
# A supervisor that restarts fleetd when it dies, as systemd's Restart=always would.
(
	while [ ! -f "$W/stop" ]; do
		"$ROOT/bin/fleetd" --dir "$fdir" >>"$W/fleetd.log" 2>&1 &
		echo $! >"$W/fleetd.pid"
		wait $! || true
	done
) &
sup=$!
kill_s=$(python3 -c "print(${DURATION} * ${KILL_AT})")
set +e
# The load generator runs in its own one-core CPU quota, so it cannot starve fleetd.
systemd-run --user --scope --quiet -p CPUQuota=100% -- \
	python3 bench/scale/driver.py run --work "$W" --out "$O" --pidfile "$W/fleetd.pid" \
	--agents "$N" --duration "$DURATION" --kill-at "$kill_s"
drc=$?
set -e
touch "$W/stop"
kill -TERM "$(cat "$W/fleetd.pid")" 2>/dev/null || true
wait "$sup" || true
[ "$drc" = 0 ] || fail "driver exited $drc"
grep -c 'fleetd stopped cleanly' "$W/fleetd.log" >/dev/null || fail "fleetd did not stop cleanly at the end"

step "(a) every invariant in bench/scale/check.py"
python3 bench/scale/check.py --work "$W" --out "$O" || fail "invariants failed"
gzip -c "$W/fleetd.log" >"$O/fleetd.log.gz"
gzip -f "$O/calls.tsv"
grep -v 'msg=request' "$W/fleetd.log" | tail -n 40 >"$O/fleetd-nonrequest-tail.txt"
cp "$fdir/config.json" "$O/fleet-config.json"
du -sh "$fdir/events.db" "$fdir/trunk.git" | sed 's/^/   size /'
rm -rf "$W"  # the disk is small; everything below reads $O

step "(b)-(d) the fixed findings, after against before"
python3 - "$O" "$ROOT/docs/proof/scale/runs" <<'EOF'
import json, sys
from pathlib import Path
sys.path.insert(0, "bench/scale")
import report

after, before_dir = Path(sys.argv[1]), Path(sys.argv[2])

def figures(run):
    r = report.load(run)
    faults = r["faults"]["faults"]
    still = [f for f in faults if "still waiting" in str(f.get("body", ""))]
    cut = [f for f in faults if f["kind"] == "cut_wait_same_key"]
    m = r["check"]["metrics"]
    return {
        "board_n": len(r["lat"]["board_intents"]),
        "board_p50_ms": report.pct(r["lat"]["board_intents"], 50),
        "board_p99_ms": report.pct(r["lat"]["board_intents"], 99),
        "digest_p99_ms": report.pct(r["lat"]["trunk_digest"], 99),
        "acquire_p99_ms": report.pct(r["lat"]["lease_acquire"], 99),
        "fleetd_cpu_pct": report.mon_stats(r["mon"], 0)["cpu_pct"],
        "cut_waits_retried": len(cut),
        "cut_wait_answers": dict(__import__("collections").Counter(f["status"] for f in cut)),
        "still_waiting_409": len(still),
        "replay_empty_200": sum(1 for f in faults if f["kind"] == "replay_empty_200"),
        "false_out_of_lease": m.get("false_out_of_lease", sum(1 for f in faults if f["kind"] == "false_out_of_lease")),
        "landed_in_run": m["landed_in_run"], "grants": m["grants"], "grants_hub": m["grants_hub"],
        "lander_overhead_p99_s": m["lander_overhead_s"]["p99"], "fleetd_down_s": m["fleetd_down_s"],
        "duration_s": round(m["duration_s"]),
    }

n = after.name.split("-n")[-1]
rows = {p.name: figures(p) for p in sorted(before_dir.glob(f"n{n}-r*"))}
rows["AFTER " + after.name] = a = figures(after)
keys = list(a)
print("run".ljust(16) + "".join(k.rjust(20) for k in keys[:8]))
for name, f in rows.items():
    cell = lambda v: (f"{v:.1f}" if isinstance(v, float) else str(v))[:19].rjust(20)
    print(name[:16].ljust(16) + "".join(cell(f[k]) for k in keys[:8]))
print()
for name, f in rows.items():
    print(name.ljust(16), {k: f[k] for k in keys[8:]})
json.dump(rows, open(after / "before-after.json", "w"), indent=1)

bad = []
def check(name, ok, detail):
    print(f"{'PASS' if ok else 'FAIL'}  {name}: {detail}")
    if not ok:
        bad.append(name)
check("work_happened", a["board_n"] > int(n) and a["landed_in_run"] > 0 and a["cut_waits_retried"] > 0,
      f"{a['board_n']} board calls, {a['landed_in_run']} landings, {a['cut_waits_retried']} cut waits retried under their key")
check("board_p99_under_500ms", a["board_p99_ms"] is not None and a["board_p99_ms"] < 500, f"p99 {a['board_p99_ms']:.1f} ms")
check("fleetd_cpu_under_60pct", a["fleetd_cpu_pct"] < 60, f"{a['fleetd_cpu_pct']:.1f}%")
check("no_still_waiting_after_kill", a["still_waiting_409"] == 0, f"{a['still_waiting_409']} answers saying 'still waiting'; cut-wait retries answered {a['cut_wait_answers']}")
check("no_empty_replay", a["replay_empty_200"] == 0, f"{a['replay_empty_200']} empty replayed 200s")
check("no_false_out_of_lease", a["false_out_of_lease"] == 0, f"{a['false_out_of_lease']} false out_of_lease refusals")
if bad:
    print("FAILED:", ", ".join(bad))
    sys.exit(1)
EOF
step "all scale fixes hold at N=$N"
