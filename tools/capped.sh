#!/usr/bin/env bash
# Run a heavy job (a test suite, a validation, a gate, a proof) inside a memory cap, in the foreground.
#
#   tools/capped.sh [-m 3G] COMMAND [ARG...]
#
# The job and everything it starts live in one cgroup with a hard memory limit, so a
# runaway (on 2026-11-10 a validation spawned about 160 git processes of 100 MB each
# and the kernel killed the coordinator's and two builders' sessions with it) is
# killed alone, by its own limit, long before the box runs out. An OOM score is not
# enough for that: the kernel picks one process at a time and a fork storm refills.
# It stays in the foreground and returns the job's exit status (137 when the cap killed it).
set -euo pipefail
max=3G
if [ "${1:-}" = "-m" ]; then max=$2; shift 2; fi
[ $# -gt 0 ] || { echo "usage: tools/capped.sh [-m 3G] COMMAND [ARG...]" >&2; exit 2; }
exec systemd-run --user --scope --quiet --collect \
  -p MemoryMax="$max" -p MemorySwapMax=512M -p TasksMax=600 -- "$@"
