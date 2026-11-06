#!/usr/bin/env bash
# Measure Rich's full test suite at a checkout: 3 timed runs in the reference
# environment, then environment-sensitivity variants (TERM, COLUMNS, TTY,
# FORCE_COLOR/NO_COLOR, test order).
#
# usage: measure_suite.sh <rich-checkout> <venv-python>
# Reference environment: TERM=unknown (as Rich's Makefile), no TTY, COLUMNS unset.
set -euo pipefail

repo=$(cd "$1" && pwd)
py=$(realpath -s "$2")
cd "$repo"

echo "# measure_suite.sh  $(date -u +%FT%TZ)"
echo "# commit $(git rev-parse HEAD)"
echo "# python $("$py" -c 'import sys;print(sys.version.split()[0])')  pytest $("$py" -c 'import pytest;print(pytest.__version__)')"
echo "# host nproc=$(nproc)  load-at-start: $(cut -d' ' -f1-3 /proc/loadavg)"

run() { # label, then env assignments; prints one summary line
	local label=$1
	shift
	local out
	out=$(env -u COLUMNS -u LINES -u FORCE_COLOR -u NO_COLOR -u TERM "$@" PYTHONDONTWRITEBYTECODE=1 \
		/usr/bin/time -f 'TIME wall=%e user=%U sys=%S maxrss_kb=%M' \
		"$py" -m pytest -p no:cacheprovider --color=no -q tests 2>&1 </dev/null) || true
	local summary time_line failed
	summary=$(grep -E '^[0-9]+ (passed|failed)|^=+ .*(passed|failed)' <<<"$out" | tail -1 | sed 's/=//g' || true)
	time_line=$(grep '^TIME' <<<"$out" | tail -1 || true)
	failed=$(grep -E '^FAILED ' <<<"$out" | sed 's/ - .*//' | tr '\n' ' ' || true)
	printf '%-34s %-40s %s %s\n' "$label" "$summary" "$time_line" "${failed:+FAILED: $failed}"
}

echo "## reference runs (TERM=unknown, no TTY)"
for i in 1 2 3; do run "ref-$i" TERM=unknown; done

echo "## environment variants"
run "TERM unset" A=1
run "TERM=xterm-256color" TERM=xterm-256color
run "TERM=dumb" TERM=dumb
run "TERM=unknown COLUMNS=40" TERM=unknown COLUMNS=40
run "TERM=unknown COLUMNS=200" TERM=unknown COLUMNS=200
run "TERM=unknown FORCE_COLOR=1" TERM=unknown FORCE_COLOR=1
run "TERM=unknown NO_COLOR=1" TERM=unknown NO_COLOR=1
run "TERM=unknown TTY_COMPATIBLE=1" TERM=unknown TTY_COMPATIBLE=1

echo "## under a pseudo-TTY (script -qec), TERM=xterm-256color"
tty_out=$(TERM=xterm-256color script -qec "env -u COLUMNS PYTHONDONTWRITEBYTECODE=1 $py -m pytest -p no:cacheprovider --color=no -q tests" /dev/null 2>&1 | tr -d '\r' || true)
echo "pty: $(grep -E '[0-9]+ (passed|failed)' <<<"$tty_out" | tail -1 | sed 's/=//g')"
grep -E '^FAILED ' <<<"$tty_out" | sed 's/ - .*//' || true

echo "## reverse test order (a collection hook reverses item order)"
plug=$(mktemp -d)
printf 'def pytest_collection_modifyitems(items):\n    items.reverse()\n' >"$plug/fleet_reverse.py"
rev_out=$(env -u COLUMNS TERM=unknown PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$plug" \
	"$py" -m pytest -p no:cacheprovider --color=no -p fleet_reverse -q tests 2>&1 </dev/null || true)
rm -rf "$plug"
echo "reverse: $(grep -E '[0-9]+ (passed|failed)' <<<"$rev_out" | tail -1 | sed 's/=//g')"
grep -E '^FAILED ' <<<"$rev_out" | sed 's/ - .*//' || true
