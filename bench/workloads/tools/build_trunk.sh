#!/usr/bin/env bash
# The trunk of a workload: the pin, plus bench/workloads/<repo>/patches/*.patch if there are any.
# Novel-feature workloads have no patches, so their trunk is the pin itself.
#
# usage: build_trunk.sh <repo> <out-dir>      prints the SHA on the last line; builds twice and compares
set -euo pipefail
shopt -s inherit_errexit

here=$(cd "$(dirname "$0")" && pwd)
wl=$here/../$1
out=$2
DATA=${FLEET_BENCH_DIR:-/mnt/bench/fleet-bench}
clone=$DATA/clones/$(jq -r .clone "$wl/repo.json")
PIN=$(jq -r .pin "$wl/repo.json")

export GIT_AUTHOR_NAME="fleet-bench" GIT_AUTHOR_EMAIL="bench@fleet.invalid"
export GIT_COMMITTER_NAME="fleet-bench" GIT_COMMITTER_EMAIL="bench@fleet.invalid"
export GIT_AUTHOR_DATE="2026-11-06T00:00:00+0000" GIT_COMMITTER_DATE="2026-11-06T00:00:00+0000"
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1

build() { # <dest>; prints the trunk SHA
	local dest=$1 p
	git clone -q --no-checkout --filter=blob:none "$clone" "$dest"
	git -C "$dest" checkout -q -b trunk "$PIN"
	local applied=0
	for p in "$wl"/patches/*.patch; do
		[[ -e $p ]] || continue
		git -C "$dest" apply --index --whitespace=nowarn "$p"
		applied=1
	done
	if [[ $applied == 1 ]]; then
		git -C "$dest" commit -q --no-verify -m "Benchmark trunk at ${PIN:0:8}"
	fi
	git -C "$dest" rev-parse HEAD
}

[[ -e $out ]] && { echo "build_trunk.sh: $out already exists" >&2; exit 2; }
sha1=$(build "$out")
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
sha2=$(build "$tmp/again")
if [[ $sha1 != "$sha2" ]]; then
	echo "build_trunk.sh: NOT REPRODUCIBLE: $sha1 vs $sha2" >&2
	exit 1
fi
echo "reproducible: built twice, same SHA" >&2
echo "$sha1"
