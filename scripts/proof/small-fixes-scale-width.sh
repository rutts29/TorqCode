#!/usr/bin/env bash
# usage: scripts/proof/small-fixes-scale-width.sh WIDTH  (needs bin/fleet and bin/fleetd: make build)
# a short stub-verifier scale run (N=20, 90 s, kill -9 at 45 s) at the given verify_width, then bench/scale/check.py on it (item 6)
set -euo pipefail
echo 500 > /proc/self/oom_score_adj 2>/dev/null || true
ROOT=$(pwd); WIDTH=$1
W=${XDG_RUNTIME_DIR:-/tmp}/fleet-small-scale-w$WIDTH; O=$ROOT/.work/proof-small/scale-w$WIDTH
rm -rf "$W" "$O"; mkdir -p "$O"
python3 bench/scale/driver.py prepare --work "$W" --compression 10 --verify-compression 1000 >/dev/null
fdir=$W/seed/.fleet
# The scale run replays the pilot's exclusive-lease contention and bench/scale/check.py asserts grants disjoint from
# live leases: exclusive leases (fleet init writes lease_mode shared since 0.1.0).
jq --argjson w "$WIDTH" '.lease_mode="exclusive" | if $w > 1 then .verify_width=$w else . end' "$fdir/config.json" >"$W/cfg.json" && cp "$W/cfg.json" "$fdir/config.json"
(
	while [ ! -f "$W/stop" ]; do
		"$ROOT/bin/fleetd" --dir "$fdir" >>"$W/fleetd.log" 2>&1 &
		echo $! >"$W/fleetd.pid"
		wait $! || true
	done
) &
sup=$!
python3 bench/scale/driver.py run --work "$W" --out "$O" --pidfile "$W/fleetd.pid" --agents 20 --duration 90 --kill-at 45 >/dev/null
touch "$W/stop"; kill -TERM "$(cat "$W/fleetd.pid")" 2>/dev/null || true; wait "$sup" || true
echo "== verify_width in the run's config: $(jq -r '.verify_width // "absent (serial)"' "$fdir/config.json")"
python3 bench/scale/check.py --work "$W" --out "$O" || echo "check.py exit $?"
