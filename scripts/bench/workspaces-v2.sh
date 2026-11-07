#!/usr/bin/env bash
# Workspace microbenchmark v2. LLM-free. Real large tree, copy-on-write provider.
#
# CLAIM under test, written before running: "An overlay workspace of the Linux tree costs a mount and a
# few KB of git state, not a checkout: 1,000 workspaces fit where full-copy providers stop at about 40 on
# the same disk, and it costs reads through FUSE and one helper process per mount."
#
# Series: tree x provider x N, where
#   tree      rich  (real, ~550 files) | linux (torvalds/linux --depth 1, ~97k files, ~1.9 GB checked out)
#   provider  clone          fleet workspace create (clone with alternates), as in the working tree when built
#             worktree       git worktree add -b against an independent full bare clone (baseline)
#             overlay        internal/workspace Overlay, mechanism fuse-overlayfs, on the host
#             overlay-kernel internal/workspace Overlay, mechanism kernel overlay, inside one rootless
#                            container with CAP_SYS_ADMIN (the only place this user can make kernel mounts)
# Measured per series (one process per create, as `fleet workspace create` runs): create wall time; `sync`;
# base build (overlay only, timed apart; the base is part of the disk number); `du -xsB1` of the series root
# (-x: never walks a mount, each hard-linked inode once) and the df delta on the volume; helper memory (sum
# of VmRSS and PSS of fuse-overlayfs); status of a sample as first-usable-state; destroy; failures.
# Verification, on all workspaces at N<=20 and an evenly spaced sample of 20 above that: tracked count,
# non-directory files on disk, clean git status, and isolation (a write in each is visible in no other, and
# not in the base). A series stops, and the stop is the result, at <5 GB free on the volume, at <1 GB
# MemAvailable, or at the mechanism's own limit (mount_max).
#
# Usage: workspaces-v2.sh setup | scale PHASE... | summary
#        phases: warmup rich-small rich-large linux-overlay linux-full linux-full-rest probe-mount-max
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
V=${BENCH_VOL:-/mnt/bench/fleet-bench/m4}
B=$V/bench
S=$B/series
OUT=$B/raw.tsv
BIN=$V/bin
FLEET=$BIN/fleet
CTL=$BIN/overlayctl
HOLDER=fleet-m4-holder
IMAGE=${BENCH_IMAGE:-fleet-bench-base:dev}
DISK_FLOOR=$((5 * 1024 * 1024 * 1024))
MEM_FLOOR_KB=$((1024 * 1024))
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
export GIT_AUTHOR_NAME=bench GIT_AUTHOR_EMAIL=bench@example.invalid GIT_COMMITTER_NAME=bench GIT_COMMITTER_EMAIL=bench@example.invalid

now() { echo "$EPOCHREALTIME"; }
elapsed() { awk -v a="$1" -v b="$2" 'BEGIN{printf "%.3f", b-a}'; }
avail() { df --output=avail -B1 "$V" | tail -n1 | tr -d ' '; }
used() { df --output=used -B1 "$V" | tail -n1 | tr -d ' '; }
load1() { cut -d' ' -f1 /proc/loadavg; }
memavail() { awk '/MemAvailable/{print $2}' /proc/meminfo; }
log() { printf '[%s] %s\n' "$(date +%H:%M:%S)" "$*" >&2; }
median() { sort -n | awk '{a[NR]=$1} END{if(NR==0){print "NA"}else if(NR%2){print a[(NR+1)/2]}else{printf "%.3f", (a[NR/2]+a[NR/2+1])/2}}'; }

repo_of() { echo "$B/$1"; }
host_of() { echo "$B/$1.host.git"; }
expected_files() { cat "$B/$1.files"; }

setup() {
	mkdir -p "$BIN" "$S"
	(cd "$ROOT" && go build -o "$FLEET" ./cmd/fleet && CGO_ENABLED=0 go build -o "$CTL" ./scripts/bench/overlayctl)
	{
		echo "fleet built $(date -Is) from $(git -C "$ROOT" rev-parse --short HEAD) + uncommitted tree; dirty files: $(git -C "$ROOT" status --porcelain | wc -l)"
		git -C "$ROOT" diff HEAD -- internal/workspace/local.go | sha256sum | sed 's/^/local.go diff sha256 /'
	} >"$B/build.txt"
	if [ ! -d "$B/rich/.fleet" ]; then
		log "tree rich: copy of .work/rich-upstream"
		rm -rf "$B/rich" "$B/rich.host.git"
		cp -a "$ROOT/.work/rich-upstream" "$B/rich"
		"$FLEET" init --repo "$B/rich" >/dev/null
		git --git-dir "$B/rich/.fleet/trunk.git" gc -q
		git clone -q --bare --no-hardlinks "$B/rich/.fleet/trunk.git" "$B/rich.host.git"
	fi
	if [ ! -d "$B/linux/.fleet" ]; then
		log "tree linux: snapshot of the shallow clone as one root commit (a shallow trunk cannot be walked from a workspace)"
		rm -rf "$B/linux" "$B/linux.host.git"
		git clone -q --no-hardlinks "$V/trees/linux" "$B/linux"
		local c
		c=$(git -C "$B/linux" commit-tree 'HEAD^{tree}' -m "torvalds/linux $(git -C "$V/trees/linux" rev-parse --short=12 HEAD), snapshot")
		git -C "$B/linux" update-ref HEAD "$c"
		git -C "$B/linux" remote remove origin
		rm -f "$B/linux/.git/shallow"
		git -C "$B/linux" reflog expire --expire=all --all
		git -C "$B/linux" gc -q --prune=now
		"$FLEET" init --repo "$B/linux" >/dev/null
		git --git-dir "$B/linux/.fleet/trunk.git" gc -q
		git clone -q --bare --no-hardlinks "$B/linux/.fleet/trunk.git" "$B/linux.host.git"
	fi
	for t in rich linux; do
		git -C "$B/$t" ls-files | wc -l >"$B/$t.files"
		log "tree $t: $(cat "$B/$t.files") tracked; checkout $(du -xsB1 --exclude=.git --exclude=.fleet "$B/$t" | cut -f1) bytes allocated; trunk.git $(du -sB1 "$B/$t/.fleet/trunk.git" | cut -f1) bytes"
	done
	docker rm -f "$HOLDER" >/dev/null 2>&1 || true
	docker run -d --name "$HOLDER" --cap-add SYS_ADMIN -v "$V:$V" -v "$ROOT/scripts:$ROOT/scripts:ro" "$IMAGE" sleep infinity >/dev/null
	log "holder container up, git $(docker exec "$HOLDER" git --version | cut -d' ' -f3), mech: $(docker exec "$HOLDER" "$CTL" --dir "$B/rich/.fleet" --root "$S/probe" mech)"
	rm -rf "$S/probe"
	log "host git $(git --version | cut -d' ' -f3), fuse-overlayfs $(fuse-overlayfs --version 2>&1 | head -1)"
}

ctl() { # series-root args...
	local root=$1 t=$2 mech=$3
	shift 3
	"$CTL" --dir "$(repo_of "$t")/.fleet" --root "$root" --mech "$mech" "$@"
}

create_one() { # tree provider root i
	local t=$1 p=$2 root=$3 i=$4
	case $p in
	clone) (cd "$(repo_of "$t")" && "$FLEET" workspace create "w$i" --root "$root" >/dev/null) ;;
	worktree) git -C "$(host_of "$t")" worktree add -q -b "wt$i" "$root/w$i" main ;;
	overlay) ctl "$root" "$t" fuse create "w$i" >/dev/null ;;
	overlay-kernel) ctl "$root" "$t" kernel create "w$i" >/dev/null ;;
	esac
}
destroy_one() {
	local t=$1 p=$2 root=$3 i=$4
	case $p in
	clone) (cd "$(repo_of "$t")" && "$FLEET" workspace destroy "w$i" >/dev/null) ;;
	worktree) git -C "$(host_of "$t")" worktree remove --force "$root/w$i" ;;
	overlay) ctl "$root" "$t" fuse destroy "w$i" ;;
	overlay-kernel) ctl "$root" "$t" kernel destroy "w$i" ;;
	esac
}
path_of() { # provider root i
	case $1 in
	clone | worktree) echo "$2/w$3" ;;
	overlay | overlay-kernel) echo "$2/mnt/w$3" ;;
	esac
}
base_dir_of() { # root: the only base of a series
	find "$1/base" -mindepth 1 -maxdepth 1 -type d | head -n1
}
# helpers: count rss_kb pss_kb max_rss_kb of fuse-overlayfs processes serving this root
helper_mem() {
	local root=$1 p r
	local n=0 rss=0 pss=0 max=0
	command -v pgrep >/dev/null || { echo "0 0 0 0"; return 0; } # the kernel-side container: no helpers exist
	for p in $(pgrep -u "$(id -u)" -f "^fuse-overlayfs .*upperdir=$root/" || true); do
		r=$(awk '/^Rss:/{r=$2} /^Pss:/{p=$2} END{print r+0, p+0}' "/proc/$p/smaps_rollup" 2>/dev/null) || continue
		n=$((n + 1))
		rss=$((rss + ${r% *}))
		pss=$((pss + ${r#* }))
		[ "${r% *}" -gt "$max" ] && max=${r% *}
	done
	echo "$n $rss $pss $max"
}
pid1_ticks() { awk '{print $14+$15}' /proc/1/stat 2>/dev/null || echo 0; }

# series TREE PROVIDER N REP [report]
series() {
	local t=$1 p=$2 n=$3 rep=$4 report=${5:-yes}
	local root=$S/$t-$p
	wipe_root "$root" "$p"
	mkdir -p "$root"
	local est=$(($(awk -v t="$t" 'BEGIN{print (t=="linux")?2200000000:24000000}')))
	local mech=na
	case $p in overlay) mech=fuse-overlayfs est=1000000 ;; overlay-kernel) mech=kernel-overlay est=1000000 ;; esac
	local df0 l0 l1 fail=0 done_n=0 stopped="" base_s=0 consecutive=0 mem0 tick0
	df0=$(used)
	l0=$(load1)
	mem0=$(memavail)
	tick0=$(pid1_ticks)
	if [ "$mech" != na ]; then
		local m
		[ "$p" = overlay ] && m=fuse || m=kernel
		local b0
		b0=$(now)
		ctl "$root" "$t" "$m" prepare >/dev/null
		base_s=$(elapsed "$b0" "$(now)")
	fi
	local t0 t1 t2 t3 t4
	t0=$(now)
	local i check_every=1
	[ "$est" -lt 100000000 ] && check_every=10
	for ((i = 1; i <= n; i++)); do
		if [ $(((i - 1) % check_every)) = 0 ]; then
			if [ "$(($(avail) - est * check_every))" -lt "$DISK_FLOOR" ]; then
				stopped="stopped at N=$((i - 1)): under 5 GB would remain (free $(($(avail) / 1048576)) MB)"
				break
			fi
			# Only where a workspace holds memory: for a full copy a dip in MemAvailable is other builders' load, not a limit of the provider.
			if [ "$mech" = fuse-overlayfs ] && [ "$(memavail)" -lt "$MEM_FLOOR_KB" ]; then
				stopped="stopped at N=$((i - 1)): MemAvailable under 1 GB ($(($(memavail) / 1024)) MB)"
				break
			fi
		fi
		if create_one "$t" "$p" "$root" "$i" 2>"$root.err"; then
			done_n=$((done_n + 1))
			consecutive=0
		else
			fail=$((fail + 1))
			consecutive=$((consecutive + 1))
			head -3 "$root.err" >&2
			if grep -q "too many FUSE" "$root.err"; then
				fail=$((fail - 1))
				stopped="stopped at N=$((i - 1)): fusermount3 mount_max ($(grep -o 'mount_max=[^ ]*' "$root.err" | head -1) default 1000, root-only /etc/fuse.conf)"
				break
			fi
			if [ "$consecutive" -ge 5 ]; then
				stopped="stopped at N=$((i - 1)): 5 consecutive create failures"
				break
			fi
		fi
	done
	t1=$(now)
	sync
	t2=$(now)
	l1=$(load1)
	local mem1 du1 df1 hm_idle
	mem1=$(memavail)
	du1=$(du -xsB1 "$root" | cut -f1)
	df1=$(used)
	hm_idle=$(helper_mem "$root")

	if [ "$done_n" = 0 ]; then # nothing to verify: the stop or the failures are the result
		log "$t $p N=$n rep=$rep: no workspace created; $stopped fail=$fail"
		wipe_root "$root" "$p"
		rm -f "$root.err"
		[ "$report" = yes ] || return 0
		printf '%s\n' "$t	$p	$mech	$n	0	$rep	$base_s	0	0	0	0	0,0,0,0	0,0,0,0	$mem0	$mem0	0	0	0	$fail	0/0	0/0	$l0	$l0	0	$stopped" >>"$OUT"
		return 0
	fi
	# sample
	local ids=() step=1
	[ "$done_n" -gt 20 ] && step=$((done_n / 20))
	for ((i = 1; i <= done_n && ${#ids[@]} < 20; i += step)); do ids+=("$i"); done
	local bad=0 checked=0 iso_bad=0 st_times=() want tracked files dirty d s0
	want=$(expected_files "$t")
	for i in "${ids[@]}"; do
		d=$(path_of "$p" "$root" "$i")
		checked=$((checked + 1))
		s0=$(now)
		dirty=$(git -C "$d" status --porcelain | wc -l)
		st_times+=("$(elapsed "$s0" "$(now)")")
		tracked=$(git -C "$d" ls-files | wc -l)
		files=$(find "$d" -not -type d -not -path "$d/.git" -not -path "$d/.git/*" | wc -l)
		if [ "$tracked" != "$want" ] || [ "$files" != "$want" ] || [ "$dirty" != 0 ]; then
			bad=$((bad + 1))
			echo "VERIFY FAIL $d: tracked=$tracked files=$files dirty=$dirty want $want" >&2
		fi
	done
	local tf=README.md
	[ "$t" = linux ] && tf=README
	local orig base=""
	orig=$(sha256sum <"$(path_of "$p" "$root" "${ids[0]}")/$tf" | cut -d' ' -f1)
	[ "$mech" != na ] && base=$(base_dir_of "$root")
	for i in "${ids[@]}"; do
		d=$(path_of "$p" "$root" "$i")
		echo "iso $i" >>"$d/$tf"
		echo "iso $i" >"$d/iso-new-$i"
	done
	for i in "${ids[@]}"; do
		d=$(path_of "$p" "$root" "$i")
		if [ "$(tail -n1 "$d/$tf")" != "iso $i" ] || [ "$(find "$d" -maxdepth 1 -name 'iso-new-*' | wc -l)" != 1 ] || [ ! -f "$d/iso-new-$i" ]; then
			iso_bad=$((iso_bad + 1))
			echo "ISOLATION FAIL $d" >&2
		fi
	done
	if [ -n "$base" ]; then
		if [ "$(sha256sum <"$base/$tf" | cut -d' ' -f1)" != "$orig" ] || [ "$(find "$base" -maxdepth 1 -name 'iso-new-*' | wc -l)" != 0 ]; then
			iso_bad=$((iso_bad + 1))
			echo "ISOLATION FAIL: base changed" >&2
		fi
	fi
	local hm_active st_med st_max
	hm_active=$(helper_mem "$root")
	st_med=$(printf '%s\n' "${st_times[@]}" | median)
	st_max=$(printf '%s\n' "${st_times[@]}" | sort -n | tail -n1)

	t3=$(now)
	for ((i = 1; i <= n; i++)); do
		case $p in
		clone | worktree) [ -d "$root/w$i" ] || continue ;;
		*) [ -d "$root/mnt/w$i" ] || continue ;;
		esac
		destroy_one "$t" "$p" "$root" "$i" || fail=$((fail + 1))
	done
	if [ "$p" = worktree ]; then
		git -C "$(host_of "$t")" worktree prune
		git -C "$(host_of "$t")" for-each-ref --format='delete %(refname)' 'refs/heads/wt*' | git -C "$(host_of "$t")" update-ref --stdin
	fi
	sync
	t4=$(now)
	local left mounted=0
	case $p in
	clone | worktree) left=$(find "$root" -mindepth 1 | wc -l) ;;
	*)
		left=$(find "$root/mnt" "$root/layer" -mindepth 1 2>/dev/null | wc -l)
		mounted=$(awk -v r="$root/mnt/" 'index($5,r)==1' /proc/self/mountinfo | wc -l)
		if command -v pgrep >/dev/null && [ "$(pgrep -u "$(id -u)" -f "^fuse-overlayfs .*upperdir=$root/" | wc -l)" != 0 ]; then
			sleep 2 # a helper exits just after its unmount
			[ "$(pgrep -u "$(id -u)" -f "^fuse-overlayfs .*upperdir=$root/" | wc -l)" = 0 ] || mounted=$((mounted + 1000000))
		fi
		;;
	esac
	if [ "$left" != 0 ] || [ "$mounted" != 0 ]; then
		fail=$((fail + 1))
		echo "LEFTOVER after destroy: $left entries, $mounted mounts in $root" >&2
	fi
	local tick1
	tick1=$(pid1_ticks)
	wipe_root "$root" "$p"
	rm -f "$root.err"
	[ "$report" = yes ] || return 0
	printf '%s\n' "$t	$p	$mech	$n	$done_n	$rep	$base_s	$(elapsed "$t0" "$t1")	$(elapsed "$t1" "$t2")	$du1	$((df1 - df0))	${hm_idle// /,}	${hm_active// /,}	$mem0	$mem1	$st_med	$st_max	$(elapsed "$t3" "$t4")	$fail	$((checked - bad))/$checked	$((checked - iso_bad))/$checked	$l0	$l1	$((tick1 - tick0))	$stopped" >>"$OUT"
	log "$t $p N=$n rep=$rep: base ${base_s}s; created $done_n in $(elapsed "$t0" "$t1")s; destroy $(elapsed "$t3" "$t4")s; du $((du1 / 1048576)) MB; helpers idle(n,rss,pss,max) $hm_idle active $hm_active; status med ${st_med}s max ${st_max}s; fail=$fail verified $((checked - bad))/$checked isolated $((checked - iso_bad))/$checked; load $l0->$l1; loadavg $(cut -d' ' -f1-3 /proc/loadavg) $stopped"
}

wipe_root() { # root provider: also releases a kernel-mode base's read-only bind
	local root=$1 p=$2
	[ -e "$root" ] || return 0
	local m
	for m in $(awk -v r="$root/" 'index($5,r)==1{print $5}' /proc/self/mountinfo | sort -r); do
		case $p in
		overlay-kernel) umount "$m" ;;
		*) fusermount3 -uz "$m" ;;
		esac
	done
	chmod -R u+rwx "$root" 2>/dev/null || true
	rm -rf "$root"
}

# one side of a run; kernel-side series run in the holder, everything else here
run_series() { # tree provider n rep [report]
	if [ "$2" = overlay-kernel ]; then
		docker exec -e BENCH_VOL="$V" "$HOLDER" bash "$ROOT/scripts/bench/workspaces-v2.sh" inner "$@"
	else
		series "$@"
	fi
}

phase() {
	local name=$1 r p
	case $name in
	warmup)
		for t in rich linux; do for p in overlay overlay-kernel clone worktree; do
			log "warm-up, not reported: $t $p"
			run_series "$t" "$p" 2 0 no
		done; done
		;;
	rich-small)
		for r in 1 2 3 4 5; do for p in clone worktree overlay overlay-kernel; do run_series rich "$p" 10 "$r"; done; done
		for r in 1 2 3; do for p in clone worktree overlay overlay-kernel; do run_series rich "$p" 100 "$r"; done; done
		;;
	rich-large)
		for p in overlay overlay-kernel clone worktree; do run_series rich "$p" 1000 1; done
		;;
	linux-overlay)
		for r in 1 2 3 4 5; do for p in overlay overlay-kernel; do run_series linux "$p" 10 "$r"; done; done
		for r in 1 2 3; do for p in overlay overlay-kernel; do run_series linux "$p" 100 "$r"; done; done
		for p in overlay overlay-kernel; do run_series linux "$p" 1000 1; done
		;;
	linux-full)
		for r in 1 2 3 4 5; do for p in clone worktree; do run_series linux "$p" 10 "$r"; done; done
		for p in clone worktree; do run_series linux "$p" 100 1; done
		log "linux N=1000 for clone and worktree: not run; the N=100 series stops at the disk rule far below it"
		;;
	linux-full-rest) # resumes linux-full after a script failure at the worktree side of repetition 2
		run_series linux worktree 10 2
		for r in 3 4 5; do for p in clone worktree; do run_series linux "$p" 10 "$r"; done; done
		for p in clone worktree; do run_series linux "$p" 100 1; done
		log "linux N=1000 for clone and worktree: not run; the N=100 series stops at the disk rule far below it"
		;;
	probe-mount-max) # past the 1,000 of the headline series, to see the limit itself
		run_series rich overlay 1010 1
		;;
	*) echo "unknown phase $name" >&2; exit 2 ;;
	esac
}

summary() {
	python3 - "$OUT" <<'PY2'
import statistics, sys
cols = "tree provider mech n done rep base_s create_s sync_s du df hm_idle hm_active mem0 mem1 st_med st_max destroy_s fail verified isolated load0 load1 pid1 stopped".split()
rows = [dict(zip(cols, l.rstrip("\n").split("\t"))) for l in open(sys.argv[1]) if l.strip()]
runs = {}
for r in rows:
    runs.setdefault((r["tree"], int(r["n"]), r["provider"]), []).append(r)
def med(xs, f="{:.2f}"):
    xs = [float(x) for x in xs]
    m = statistics.median(xs)
    return (f + " (" + f + "–" + f + ")").format(m, min(xs), max(xs)) if len(xs) > 1 else f.format(xs[0])
order = {"clone": 0, "worktree": 1, "overlay": 2, "overlay-kernel": 3}
print("| tree | N asked | provider | runs | created | base s | create ms/ws | destroy ms/ws | du MB | df MB | helper PSS MB, all idle | helper RSS MB, one after status | status s | fail | verified | isolated | load | stop |")
print("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
for (t, n, p), rs in sorted(runs.items(), key=lambda kv: (kv[0][0] != "rich", kv[0][1], order[kv[0][2]])):
    done = [int(r["done"]) for r in rs]
    per = [1000 * float(r["create_s"]) / max(int(r["done"]), 1) for r in rs]
    dest = [1000 * float(r["destroy_s"]) / max(int(r["done"]), 1) for r in rs]
    du = [float(r["du"]) / 1048576 for r in rs]
    df = [float(r["df"]) / 1048576 for r in rs]
    helpers = p == "overlay"
    pss = [int(r["hm_idle"].split(",")[2]) / 1024 for r in rs]
    act = [int(r["hm_active"].split(",")[3]) / 1024 for r in rs]
    note = "; ".join(sorted({r["stopped"] for r in rs if r["stopped"]}))
    load = f'{min(min(float(r["load0"]), float(r["load1"])) for r in rs):.1f}–{max(max(float(r["load0"]), float(r["load1"])) for r in rs):.1f}'
    base = med([r["base_s"] for r in rs], "{:.1f}") if p.startswith("overlay") else "–"
    print(f'| {t} | {n} | {p} | {len(rs)} | {min(done)}{"–"+str(max(done)) if max(done)!=min(done) else ""} | {base} | {med(per,"{:.0f}")} | {med(dest,"{:.0f}")} | {med(du,"{:.0f}")} | {med(df,"{:.0f}")} | {f"{statistics.median(pss):.0f}" if helpers else "–"} | {f"{statistics.median(act):.1f}" if helpers else "–"} | {med([r["st_med"] for r in rs])} | {sum(int(r["fail"]) for r in rs)} | {" ".join(sorted({r["verified"] for r in rs}))} | {" ".join(sorted({r["isolated"] for r in rs}))} | {load} | {note} |')
PY2
}

case ${1:-} in
setup) setup ;;
inner) shift; series "$@" ;;
scale)
	shift
	mkdir -p "$S"
	touch "$OUT"
	for ph in "$@"; do phase "$ph"; done
	;;
summary) summary ;;
*) sed -n 2,25p "$0"; exit 2 ;;
esac
