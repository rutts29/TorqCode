#!/usr/bin/env bash
# build-deps.sh <trunk tree> <out dir>
# Step 2 of the verifier contract: the only step that has network. Installs the project's runtime
# and test dependencies from the lockfile of the tree fleetd calls trunk into <out dir>, which fleetd
# then mounts read-only at /deps. At the head that is trunk; at verify_width above 1, for a job behind
# the head, it is the commit of the job ahead, which no gate has passed yet, so the two files read
# here can be an agent's. Candidate code never runs here (wheels by hash, no build script), and fleetd
# refuses a tree whose poetry.lock or pyproject.toml is a symlink before this runs.
set -euo pipefail
[ $# -eq 2 ] || { echo "usage: $0 <trunk tree> <out dir>" >&2; exit 2; }
here="$(cd "$(dirname "$0")" && pwd)"
tree="$(cd "$1" && pwd)"
mkdir -p "$2" && out="$(cd "$2" && pwd)"
tag="${FLEET_VERIFIER_TAG:-dev}"
docker image inspect "fleet-verifier-deps:$tag" >/dev/null 2>&1 ||
  docker build --target deps -t "fleet-verifier-deps:$tag" "$here" >&2
docker run --rm --cap-drop ALL --security-opt no-new-privileges --user 0:0 \
  --read-only --tmpfs /tmp -e UV_CACHE_DIR=/tmp/uv -e HOME=/tmp \
  -v "$tree":/src:ro -v "$out":/out \
  "fleet-verifier-deps:$tag" /src /out
