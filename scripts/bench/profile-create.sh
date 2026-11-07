#!/usr/bin/env bash
# Profile (unreported, the tracer slows the work): why was the clone provider 14-18% slower to create than
# `git worktree add` in microbenchmark v1? One create of each on the Linux tree, with each git subprocess
# timed (GIT_TRACE2_PERF) and syscalls counted (strace -c -f), then 5 alternating untraced runs of the
# factors that could explain it. Output: a text log on stdout.
set -euo pipefail
V=${BENCH_VOL:-/mnt/bench/fleet-bench/m4}
B=$V/bench
P=$B/profile
FLEET=$V/bin/fleet
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
REPO=$B/linux
TRUNK=$REPO/.fleet/trunk.git
HOST=$B/linux.host.git
rm -rf "${P:?}"
mkdir -p "$P"
destroy_clone() { (cd "$REPO" && "$FLEET" workspace destroy "$1" >/dev/null); }
destroy_wt() { git -C "$HOST" worktree remove --force "$1"; git -C "$HOST" worktree prune; git -C "$HOST" branch -q -D "$2"; }

echo "== load: $(cut -d' ' -f1-3 /proc/loadavg)"
echo "== 1. subprocess timings, one create each (GIT_TRACE2_PERF)"
GIT_TRACE2_PERF=$P/clone.perf bash -c "cd '$REPO' && '$FLEET' workspace create p1 --root '$P/c' >/dev/null"
destroy_clone p1
GIT_TRACE2_PERF=$P/wt.perf git -C "$HOST" worktree add -q -b pwt "$P/wt1" main
destroy_wt "$P/wt1" pwt
for f in clone wt; do
	echo "--- $f: every process and its exit time, then regions over 0.1 s"
	grep -E '\| (start|exit|child_start|child_exit) ' "$P/$f.perf" | sed -E 's/^[^|]*\| *//' | cut -c1-150 | head -24
	grep -E 'region_leave' "$P/$f.perf" | awk -F'|' '{t=$7+0; if (t>0.1) print $2"|"t"|"$8"|"$9}' | cut -c1-120 | sort -t'|' -k2 -nr | head -12 || true
done

echo "== 2. syscall counts, one create each (strace -c -f)"
strace -f -c -S calls -o "$P/clone.strace" bash -c "cd '$REPO' && '$FLEET' workspace create p2 --root '$P/c' >/dev/null"
destroy_clone p2
strace -f -c -S calls -o "$P/wt.strace" git -C "$HOST" worktree add -q -b pwt "$P/wt2" main
destroy_wt "$P/wt2" pwt
for f in clone wt; do echo "--- $f"; sed -n 1,14p "$P/$f.strace"; tail -n 2 "$P/$f.strace"; done

echo "== 3. what do the path syscalls look for? (one create each; openat, newfstatat, access)"
strace -f -e trace=openat,newfstatat,access,lstat -o "$P/clone.paths" bash -c "cd '$REPO' && '$FLEET' workspace create p3 --root '$P/c' >/dev/null"
destroy_clone p3
strace -f -e trace=openat,newfstatat,access,lstat -o "$P/wt.paths" git -C "$HOST" worktree add -q -b pwt "$P/wt3" main
destroy_wt "$P/wt3" pwt
for f in clone wt; do
	echo "--- $f: failed path syscalls, by last two directories"
	{ grep ENOENT "$P/$f.paths" || true; } | sed -E 's/^[0-9]+ +//; s/^[^"]*"([^"]*)".*/\1/' | awk '{n=split($0,a,"/"); k=(n>=3)?a[n-2]"/"a[n-1]:$0; if (k ~ /\/[0-9a-f][0-9a-f]$/) k="objects/XX"; c[k]++} END{for(k in c) print c[k], k}' | sort -nr | sed -n 1,8p
	echo "total failed: $(grep -c ENOENT "$P/$f.paths" || true); total: $(wc -l <"$P/$f.paths")"
done

echo "== 4. factors, 5 alternating untraced runs (load noted)"
sec() { awk -v a="$1" -v b="$EPOCHREALTIME" 'BEGIN{printf "%.2f", b-a}'; }
run_factor() {
	local name=$1 s
	case $name in
	fleet-clone)
		s=$EPOCHREALTIME; (cd "$REPO" && "$FLEET" workspace create pf --root "$P/c" >/dev/null); echo "$name $(sec "$s")"; destroy_clone pf ;;
	worktree-own-pack)
		s=$EPOCHREALTIME; git -C "$HOST" worktree add -q -b pwt "$P/wt" main; echo "$name $(sec "$s")"; destroy_wt "$P/wt" pwt ;;
	checkout-alternates) # git checkout alone, in a clone-shaped repo: the provider's checkout without its other spawns
		git init -q --template= "$P/ca"; mkdir -p "$P/ca/.git/objects/info"; echo "$TRUNK/objects" >"$P/ca/.git/objects/info/alternates"
		git -C "$P/ca" update-ref refs/remotes/trunk/main "$(git --git-dir "$TRUNK" rev-parse main)"
		s=$EPOCHREALTIME; git -C "$P/ca" checkout -q -b b refs/remotes/trunk/main; echo "$name $(sec "$s")"; rm -rf "${P:?}/ca" ;;
	checkout-own-pack) # the same checkout with a local pack: alternates out of the picture
		git init -q --template= "$P/co"; mkdir -p "$P/co/.git/objects/pack"; ln "$HOST"/objects/pack/* "$P/co/.git/objects/pack/"
		git -C "$P/co" update-ref refs/remotes/trunk/main "$(git --git-dir "$HOST" rev-parse main)"
		s=$EPOCHREALTIME; git -C "$P/co" checkout -q -b b refs/remotes/trunk/main; echo "$name $(sec "$s")"; rm -rf "${P:?}/co" ;;
	worktree-on-alternates) # worktree add from a repo whose objects are through alternates
		git init -q --bare --template= "$P/wa.git"; mkdir -p "$P/wa.git/objects/info"; echo "$TRUNK/objects" >"$P/wa.git/objects/info/alternates"
		git --git-dir "$P/wa.git" update-ref refs/heads/main "$(git --git-dir "$TRUNK" rev-parse main)"
		s=$EPOCHREALTIME; git -C "$P/wa.git" worktree add -q -b pwt "$P/wa" main; echo "$name $(sec "$s")"; rm -rf "${P:?}/wa" "${P:?}/wa.git" ;;
	esac
}
for r in 1 2 3 4 5; do
	echo "# rep $r load $(cut -d' ' -f1 /proc/loadavg)"
	for f in fleet-clone worktree-own-pack checkout-alternates checkout-own-pack worktree-on-alternates; do run_factor "$f"; done
done | tee "$P/factors.txt"
echo "--- medians"
grep -v '^#' "$P/factors.txt" | awk '{a[$1]=a[$1]" "$2} END{for(k in a) print k, a[k]}' | while read -r k vals; do
	echo "$k median $(printf '%s\n' $vals | sort -n | sed -n 3p) range $(printf '%s\n' $vals | sort -n | sed -n 1p)-$(printf '%s\n' $vals | sort -n | sed -n 5p)"
done
rm -rf "${P:?}/c" "${P:?}/wt" "${P:?}/wt1" "${P:?}/wt2" "${P:?}/wt3"
