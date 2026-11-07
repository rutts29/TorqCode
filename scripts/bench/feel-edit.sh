#!/usr/bin/env bash
# Follow-up to workspaces-v2-feel.sh, whose edit_commit runs right after a full-tree grep has churned the
# caches. Here: edit, git add -A, commit with warm caches (status run just before), and one small-file read
# loop, 5 alternating runs on clone and overlay over fuse-overlayfs. Then the limiter of the full-tree grep:
# user and system CPU against wall time, once per side (unreported as a timing). Writes a TSV on stdout.
set -euo pipefail
V=${BENCH_VOL:-/mnt/bench/fleet-bench/m4}
B=$V/bench
S=$B/feel2
FLEET=$V/bin/fleet
CTL=$V/bin/overlayctl
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
export GIT_AUTHOR_NAME=bench GIT_AUTHOR_EMAIL=bench@example.invalid GIT_COMMITTER_NAME=bench GIT_COMMITTER_EMAIL=bench@example.invalid
REPO=$B/linux
sec() { awk -v a="$1" -v b="$EPOCHREALTIME" 'BEGIN{printf "%.3f", b-a}'; }
cleanup() {
	(cd "$REPO" && "$FLEET" workspace destroy feel2-c >/dev/null 2>&1) || true
	for m in $(awk -v r="$S/" 'index($5,r)==1{print $5}' /proc/self/mountinfo); do fusermount3 -uz "$m" || true; done
	if [ -e "${S:?}" ]; then chmod -R u+rwx "${S:?}" 2>/dev/null || true; rm -rf "${S:?}"; fi
}
cleanup
trap cleanup EXIT
mkdir -p "$S/f/.fleet-fuse"
ln -s "$REPO/.fleet/trunk.git" "$S/f/.fleet-fuse/trunk.git"
(cd "$REPO" && "$FLEET" workspace create feel2-c --root "$S/c" >/dev/null)
"$CTL" --dir "$S/f/.fleet-fuse" --root "$S/f/root" --mech fuse create feel2-f >/dev/null
C=$S/c/feel2-c
F=$S/f/root/mnt/feel2-f
git -C "$C" status --porcelain >/dev/null
git -C "$F" status --porcelain >/dev/null
one() { # side dir rep
	local d=$3 s h
	git -C "$d" status --porcelain >/dev/null
	h=$(git -C "$d" rev-parse HEAD)
	s=$EPOCHREALTIME
	printf '# bench edit\n' >>"$d/README"
	git -C "$d" add -A
	git -C "$d" commit -q -m "bench edit"
	echo "$1	$2	edit_commit_warm	$(sec "$s")	$(cut -d' ' -f1 /proc/loadavg)"
	[ "$(git -C "$d" rev-parse HEAD~1)" = "$h" ] || { echo "commit did not happen" >&2; exit 1; }
	git -C "$d" reset -q --hard "$h"
}
for r in 1 2 3 4 5; do
	one clone "$r" "$C"
	one fuse "$r" "$F"
done
for side in clone fuse; do
	d=$C; [ "$side" = fuse ] && d=$F
	echo "# grep limiter, $side, load $(cut -d' ' -f1 /proc/loadavg)"
	( cd "$d"; TIMEFORMAT="wall %R user %U sys %S"; time grep -rl --exclude-dir=.git 'Linus Torvalds' . | wc -l ) 2>&1 | sed 's/^/# /'
done
