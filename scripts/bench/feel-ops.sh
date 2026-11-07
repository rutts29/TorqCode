#!/usr/bin/env bash
# What an agent would feel in one workspace. Run with the workspace as the working directory; prints
# "op seconds" lines. Every op checks that it did its work. Args: FILE-LIST EXPECT-BYTES EXPECT-GREP (0 = record)
set -euo pipefail
list=$1 want_bytes=$2 want_grep=$3
export GIT_AUTHOR_NAME=bench GIT_AUTHOR_EMAIL=bench@example.invalid GIT_COMMITTER_NAME=bench GIT_COMMITTER_EMAIL=bench@example.invalid
sec() { awk -v a="$1" -v b="$EPOCHREALTIME" 'BEGIN{printf "%.3f", b-a}'; }
die() { echo "feel-ops: $*" >&2; exit 1; }
s=$EPOCHREALTIME; out=$(git status --porcelain); echo "status_cold $(sec "$s")"; [ -z "$out" ] || die "dirty: $out"
for i in 1 2 3; do s=$EPOCHREALTIME; out=$(git status --porcelain); echo "status_warm $(sec "$s")"; [ -z "$out" ] || die "dirty"; done
s=$EPOCHREALTIME; n=$(xargs -d '\n' -a "$list" cat | wc -c); echo "read1000_first $(sec "$s")"
[ "$want_bytes" = 0 ] || [ "$n" = "$want_bytes" ] || die "read $n bytes, want $want_bytes"
echo "bytes $n" >&2
s=$EPOCHREALTIME; n=$(xargs -d '\n' -a "$list" cat | wc -c); echo "read1000_again $(sec "$s")"
s=$EPOCHREALTIME; g=$(grep -rl --exclude-dir=.git 'Linus Torvalds' . | wc -l); echo "grep_first $(sec "$s")"
[ "$want_grep" = 0 ] || [ "$g" = "$want_grep" ] || die "grep found $g files, want $want_grep"
echo "grep $g" >&2
s=$EPOCHREALTIME; g=$(grep -rl --exclude-dir=.git 'Linus Torvalds' . | wc -l); echo "grep_again $(sec "$s")"
head0=$(git rev-parse HEAD)
s=$EPOCHREALTIME; printf '# bench edit\n' >>README; git add -A; git commit -q -m "bench edit"; echo "edit_commit $(sec "$s")"
[ "$(git rev-parse HEAD~1)" = "$head0" ] || die "commit did not happen"
git reset -q --hard "$head0"
