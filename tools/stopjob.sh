#!/usr/bin/env bash
# Stop background jobs whose command line matches a pattern, without ever matching
# the shell that runs this script. `pkill -f PATTERN` from an agent's shell kills
# that shell too, because its own command line contains the pattern (it happened
# twice on 2026-11-07). This excludes its own process tree and reports what it killed.
set -euo pipefail
[ $# -ge 1 ] || { echo "usage: tools/stopjob.sh PATTERN [SIGNAL]" >&2; exit 2; }
pattern=$1; sig=${2:-TERM}
self=$$; parent=$PPID; grand=$(ps -o ppid= -p "$parent" 2>/dev/null | tr -d ' ' || true)
pids=""
for p in $(pgrep -f -- "$pattern" || true); do
  case "$p" in "$self"|"$parent"|"${grand:-0}") continue;; esac
  args=$(ps -o args= -p "$p" 2>/dev/null || true)
  [ -n "$args" ] || continue                      # gone, or a forked copy of this script
  case "$args" in *stopjob.sh*) continue;; esac   # a copy of this script
  pids="$pids $p"
done
if [ -z "$pids" ]; then echo "stopjob: nothing matches $pattern"; exit 0; fi
for p in $pids; do printf 'stopjob: %s %s: %s\n' "$sig" "$p" "$(ps -o args= -p "$p" | cut -c1-100)"; done
kill -s "$sig" $pids 2>/dev/null || true
