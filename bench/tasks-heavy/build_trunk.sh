#!/usr/bin/env bash
# Build the benchmark trunk commit from Rich at the pin.
#
# usage: build_trunk.sh <rich-clone-containing-pin> <out-dir>
#
# Clones the given Rich repo into <out-dir> (must not exist), checks out the
# pin, applies bench/tasks-heavy/patches/*.patch in name order (one removal per task,
# then the CHANGELOG edit), and commits once with a fixed author, committer and
# date, so the resulting SHA depends only on the pin and the patch files.
# Prints the trunk SHA on the last line and leaves branch `trunk` checked out.
# Builds twice (the second time in a scratch clone) and fails if the SHAs differ.
set -euo pipefail
# build() runs in $(...), and bash clears -e in a command substitution unless told otherwise.
# Without this a patch that fails to apply is skipped silently and the build carries on.
shopt -s inherit_errexit

PIN=9d8f9a372cc5916fd4781fec207ced7ddac2f08f
here=$(cd "$(dirname "$0")" && pwd)
src=$(realpath "$1")
out=$2

export GIT_AUTHOR_NAME="fleet-bench" GIT_AUTHOR_EMAIL="bench@fleet.invalid"
export GIT_COMMITTER_NAME="fleet-bench" GIT_COMMITTER_EMAIL="bench@fleet.invalid"
export GIT_AUTHOR_DATE="2026-06-23T00:00:00+0000" GIT_COMMITTER_DATE="2026-06-23T00:00:00+0000"
# Ignore user/system config that could change the commit (signing, hooks, autocrlf).
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1

build() { # <dest>; prints trunk SHA
	local dest=$1
	git clone -q --no-checkout "$src" "$dest"
	git -C "$dest" checkout -q -b trunk "$PIN"
	for p in "$here"/patches/*.patch; do
		git -C "$dest" apply --index --whitespace=nowarn "$p"
	done
	git -C "$dest" commit -q --no-verify -m "Benchmark trunk: Rich ${PIN:0:8} with 8 features removed

Built by bench/tasks-heavy/build_trunk.sh from bench/tasks-heavy/patches/*.patch."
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
