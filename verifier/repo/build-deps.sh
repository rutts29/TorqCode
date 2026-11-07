#!/usr/bin/env bash
# build-deps.sh <trunk tree> <out dir>: the /deps of a repo workload, in the place of ../build-deps.sh.
# fleetd runs this once per trunk. It needs no network and no container: the repo's lock is already
# installed in a venv on the data volume, by bench/workloads/tools/gate.py sync. Which repo comes from
# FLEET_VERIFIER_OVERLAY, a JSON file the benchmark harness writes and gives fleetd in its environment.
set -euo pipefail
[ $# -eq 2 ] || { echo "usage: $0 <trunk tree> <out dir>" >&2; exit 2; }
exec python3 -I "$(cd "$(dirname "$0")" && pwd)/build_deps.py" "$1" "$2" "${FLEET_VERIFIER_OVERLAY:?FLEET_VERIFIER_OVERLAY is not set}"
