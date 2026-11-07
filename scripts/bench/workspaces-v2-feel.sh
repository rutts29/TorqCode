#!/usr/bin/env bash
# Agent feel on the Linux tree, 5 alternating runs per side (plus one warm-up run, not reported), all with
# the host's git: clone (existing provider), overlay over fuse-overlayfs, overlay over the kernel's overlayfs.
# The kernel side runs under bubblewrap, whose own --overlay this user may use (see the mechanism notes): a
# new namespace and mount per run. Its layers are prepared by the provider in the holder container.
# "cold" means a fresh mount (new helper or new overlay superblock) with the page cache as it is: the
# page and dentry cache of the underlying ext4 cannot be dropped without root, so no side here is disk-cold.
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
V=${BENCH_VOL:-/mnt/bench/fleet-bench/m4}
B=$V/bench
S=$B/feel
OUT=$B/feel.tsv
FLEET=$V/bin/fleet
CTL=$V/bin/overlayctl
HOLDER=fleet-m4-holder
OPS=$ROOT/scripts/bench/feel-ops.sh
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
REPO=$B/linux
TRUNK=$REPO/.fleet/trunk.git
log() { printf '[%s] %s\n' "$(date +%H:%M:%S)" "$*" >&2; }

cleanup() {
	(cd "$REPO" && "$FLEET" workspace destroy feel-c >/dev/null 2>&1) || true
	for m in $(awk -v r="$S/" 'index($5,r)==1{print $5}' /proc/self/mountinfo); do fusermount3 -uz "$m" || true; done
	docker exec "$HOLDER" sh -c "for m in \$(awk -v r='$S/' 'index(\$5,r)==1{print \$5}' /proc/self/mountinfo | sort -r); do umount \$m; done" || true
	if [ -e "${S:?}" ]; then
		chmod -R u+rwx "${S:?}" 2>/dev/null || true
		rm -rf "${S:?}"
	fi
}
cleanup
trap cleanup EXIT
mkdir -p "$S/f/.fleet-fuse" "$S/k/.fleet-kernel"
ln -s "$TRUNK" "$S/f/.fleet-fuse/trunk.git"
ln -s "$TRUNK" "$S/k/.fleet-kernel/trunk.git"
: >"$OUT"

log "provisioning: clone"
(cd "$REPO" && "$FLEET" workspace create feel-c --root "$S/c" >/dev/null)
CLONE=$S/c/feel-c
log "provisioning: overlay, fuse-overlayfs"
F=("$CTL" --dir "$S/f/.fleet-fuse" --root "$S/f/root" --mech fuse)
"${F[@]}" create feel-f >/dev/null
FUSE=$S/f/root/mnt/feel-f
log "provisioning: overlay, kernel (layers made in the holder, then unmounted there)"
docker exec "$HOLDER" "$CTL" --dir "$S/k/.fleet-kernel" --root "$S/k/root" --mech kernel create feel-k >/dev/null
KBASE=$(find "$S/k/root/base" -mindepth 1 -maxdepth 1 -type d)
docker exec "$HOLDER" umount "$S/k/root/mnt/feel-k"
docker exec "$HOLDER" umount "$KBASE"
KM=$S/k/root/mnt/feel-k
KL=$S/k/root/layer/feel-k

git -C "$CLONE" ls-files | LC_ALL=C sort | awk 'NR%97==1' | head -n 1000 >"$S/list"
while read -r f; do if [ -f "$CLONE/$f" ] && [ ! -L "$CLONE/$f" ]; then echo "$f"; fi; done <"$S/list" >"$S/list.f"
mv "$S/list.f" "$S/list"
log "file list: $(wc -l <"$S/list") regular files, every 97th of the sorted tree"

WANT_BYTES=0 WANT_GREP=0
run_side() { # side rep
	local side=$1 rep=$2 err=$S/err out
	case $side in
	clone)
		out=$(cd "$CLONE" && bash "$OPS" "$S/list" "$WANT_BYTES" "$WANT_GREP" 2>"$err")
		;;
	fuse)
		fusermount3 -u "$FUSE"
		"${F[@]}" exec feel-f true # attach remounts: a new helper
		out=$(cd "$FUSE" && bash "$OPS" "$S/list" "$WANT_BYTES" "$WANT_GREP" 2>"$err")
		log "fuse helper after run: $(pgrep -f "^fuse-overlayfs .*$FUSE\$" | xargs -I{} awk '/^Rss:/{r=$2} /^Pss:/{p=$2} END{printf "RSS %d MB, PSS %d MB", r/1024, p/1024}' /proc/{}/smaps_rollup)"
		;;
	kernel)
		out=$(bwrap --unshare-user --dev-bind / / --overlay-src "$KBASE" --overlay "$KL/upper" "$KL/work" "$KM" --chdir "$KM" bash "$OPS" "$S/list" "$WANT_BYTES" "$WANT_GREP" 2>"$err")
		;;
	esac
	if [ "$WANT_BYTES" = 0 ]; then
		WANT_BYTES=$(awk '/^bytes/{print $2}' "$err")
		WANT_GREP=$(awk '/^grep/{print $2}' "$err")
		log "work check: $WANT_BYTES bytes in the file list; 'Linus Torvalds' in $WANT_GREP files"
	fi
	[ "$rep" = 0 ] || printf '%s\n' "$out" | awk -v s="$side" -v r="$rep" -v l="$(cut -d' ' -f1 /proc/loadavg)" '{print s"\t"r"\t"$1"\t"$2"\t"l}' >>"$OUT"
	log "$side rep=$rep: $(printf '%s' "$out" | tr '\n' ' ')"
}
for rep in 0 1 2 3 4 5; do
	for side in clone fuse kernel; do run_side "$side" "$rep"; done
done
python3 - "$OUT" <<'PY' | tee "$B/feel-summary.md"
import statistics, sys
d = {}
for l in open(sys.argv[1]):
    s, r, op, sec, load = l.split()
    d.setdefault(op, {}).setdefault(s, {}).setdefault(int(r), []).append(float(sec))
print("| op | clone | overlay, fuse-overlayfs | overlay, kernel | fuse / clone | kernel / clone |")
print("|---|---|---|---|---|---|")
for op in ["status_cold", "status_warm", "read1000_first", "read1000_again", "grep_first", "grep_again", "edit_commit"]:
    cells, meds = [], {}
    for s in ["clone", "fuse", "kernel"]:
        per = [statistics.median(v) for v in d[op][s].values()]
        meds[s] = statistics.median(per)
        cells.append(f"{meds[s]:.2f} ({min(per):.2f}–{max(per):.2f})")
    print(f"| {op} | {cells[0]} | {cells[1]} | {cells[2]} | {meds['fuse']/meds['clone']:.1f}x | {meds['kernel']/meds['clone']:.1f}x |")
PY
