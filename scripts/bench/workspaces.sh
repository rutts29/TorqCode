#!/usr/bin/env bash
# Workspace microbenchmark (milestone 4). LLM-free.
#
# CLAIM under test: creating N workspaces with the clone-with-alternates provider (`fleet workspace
# create`) costs time and disk proportional to the CHECKOUT (the files), not the history, and a plain
# `git worktree add` baseline behaves the same for files, so both hit the disk wall on a big tree.
#
# Series: tree x provider x N, where
#   tree      rich (real, 553 files, ~20 MB) | big (synthetic, >= 1 GB checked out; see gen_tree.py)
#   provider  clone    = fleet workspace create             (clone with alternates, no venv)
#             worktree = git worktree add -b               (baseline; host repo is a full bare clone)
#             venv     = fleet workspace create --with-venv (N <= 100 only)
# Measured per series: create wall time, `sync` time, destroy wall time (rm included), disk use as
# `du -sB1` of the series' root (allocated blocks, not apparent size) and as the delta of `df` used
# bytes on /. After the timed create, every workspace is verified: tracked-file count, files on disk,
# and a clean `git status`. A hard floor on free space on / stops a series (a stop is a result).
#
# Usage: scripts/bench/workspaces.sh            full run (about an hour; writes docs/proof/m4-workspace-bench.tsv)
#        QUICK=1 scripts/bench/workspaces.sh    smoke test: tiny N, 60 MB "big" tree, no docs written
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
B=$ROOT/.work/m4/bench
FLEET=${FLEET_BIN:-$ROOT/bin/fleet} # FLEET_BIN: use a prebuilt binary instead of building
export XDG_STATE_HOME=$B/state # the uv cache lands here
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
export GIT_AUTHOR_NAME=bench GIT_AUTHOR_EMAIL=bench@example.invalid GIT_COMMITTER_NAME=bench GIT_COMMITTER_EMAIL=bench@example.invalid

FLOOR=$((${FLOOR_GB:-12} * 1024 * 1024 * 1024)) # stop a series when free space on / would fall under this
if [ -n "${QUICK:-}" ]; then
	BIG_MB=60 REPS_BIG=2 N_SMALL=3 REPS_SMALL=2 N_MID=6 REPS_MID=1 N_LARGE=0 OUT=$B/quick.tsv
else
	BIG_MB=${BIG_MB:-1100} REPS_BIG=${REPS_BIG:-3} N_SMALL=10 REPS_SMALL=5 N_MID=100 REPS_MID=3 N_LARGE=1000 OUT=$ROOT/docs/proof/m4-workspace-bench.tsv
fi

now() { echo "$EPOCHREALTIME"; }
elapsed() { awk -v a="$1" -v b="$2" 'BEGIN{printf "%.3f", b-a}'; }
avail() { df --output=avail -B1 / | tail -n1 | tr -d ' '; }
used() { df --output=used -B1 / | tail -n1 | tr -d ' '; }
load1() { cut -d' ' -f1 /proc/loadavg; }
log() { printf '[%s] %s\n' "$(date +%H:%M:%S)" "$*" >&2; }

command -v git uv jq python3 >/dev/null || { echo "needs git, uv, jq, python3" >&2; exit 1; }
rm -rf "$B"
mkdir -p "$B"
[ -n "${FLEET_BIN:-}" ] || (cd "$ROOT" && go build -o bin/ ./cmd/...)

# ---- trees: each is a git repo with `fleet init` run, so it has .fleet/trunk.git
make_trees() {
	log "tree rich: copy of .work/rich-upstream"
	cp -a "$ROOT/.work/rich-upstream" "$B/rich"
	log "tree big: generating >= ${BIG_MB} MB synthetic source tree"
	mkdir -p "$B/big"
	python3 "$ROOT/scripts/bench/gen_tree.py" "$B/big/src" "$BIG_MB" 4 >&2
	# Rich's lockfile and pyproject ride along so `--with-venv` has the same dependencies to build.
	cp "$ROOT/.work/rich-upstream/pyproject.toml" "$ROOT/.work/rich-upstream/poetry.lock" "$B/big/src/"
	(cd "$B/big/src" && git init -q --initial-branch=main && git add -A && git commit -q -m synthetic)
	for t in rich big; do
		repo=$B/$t
		[ "$t" = big ] && repo=$B/big/src
		"$FLEET" init --repo "$repo" >/dev/null
		trunk=$repo/.fleet/trunk.git
		git --git-dir "$trunk" gc -q # a packed trunk, as long-lived trunks are
		EXP[$t]=$(git -C "$repo" ls-files | wc -l)
		BYTES[$t]=$(cd "$repo" && git ls-files -z | du -sB1 --files0-from=- --total | tail -1 | cut -f1)
		# the worktree baseline's host repo: an independent full bare clone (as a developer's own clone would be)
		git clone -q --bare --no-hardlinks "$trunk" "$B/$t.host.git"
		REPO[$t]=$repo
		log "tree $t: ${EXP[$t]} tracked files, checkout $((${BYTES[$t]} / 1048576)) MB allocated, trunk.git $(du -sm "$trunk" | cut -f1) MB packed"
	done
}
declare -A EXP BYTES REPO

# ---- one provider's create/destroy of one workspace
create_one() { # tree provider root i
	local t=$1 p=$2 root=$3 i=$4
	case $p in
	clone) (cd "${REPO[$t]}" && "$FLEET" workspace create "w$i" --root "$root" >/dev/null) ;;
	venv) (cd "${REPO[$t]}" && "$FLEET" workspace create "w$i" --root "$root" --with-venv >/dev/null) ;;
	worktree) git -C "$B/$t.host.git" worktree add -q -b "wt$i" "$root/w$i" main ;;
	esac
}
destroy_one() { # tree provider root i
	local t=$1 p=$2 root=$3 i=$4
	case $p in
	clone | venv) (cd "${REPO[$t]}" && "$FLEET" workspace destroy "w$i" >/dev/null) ;;
	worktree) git -C "$B/$t.host.git" worktree remove --force "$root/w$i" ;;
	esac
}

# series TREE PROVIDER N REP [report]: appends one TSV row
series() {
	local t=$1 p=$2 n=$3 rep=$4 report=${5:-yes}
	local root=$B/series-$t-$p
	rm -rf "$root"
	mkdir -p "$root"
	local est=$((${BYTES[$t]} * 11 / 10 + 4000000)) # bytes one more workspace may need, with margin
	local du0 df0 l0 l1 fail=0 done_n=0 stopped=""
	du0=$(du -sB1 "$root" | cut -f1)
	df0=$(used)
	l0=$(load1)
	local t0 t1 t2 t3 t4
	t0=$(now)
	local check_every=1
	[ "$est" -lt 200000000 ] && check_every=10
	for ((i = 1; i <= n; i++)); do
		if [ $(((i - 1) % check_every)) = 0 ] && [ "$(($(avail) - est * check_every))" -lt "$FLOOR" ]; then
			stopped="stopped at N=$((i - 1)): disk floor (free $(($(avail) / 1048576)) MB, floor $((FLOOR / 1048576)) MB)"
			break
		fi
		if create_one "$t" "$p" "$root" "$i" 2>"$B/err.txt"; then done_n=$((done_n + 1)); else
			fail=$((fail + 1))
			head -3 "$B/err.txt" >&2
		fi
	done
	t1=$(now)
	sync
	t2=$(now)
	l1=$(load1)
	local du1 df1
	du1=$(du -sB1 "$root" | cut -f1)
	df1=$(used)
	# verify the work happened: every workspace has the expected files and a clean status
	local bad=0 checked=0 d
	for d in "$root"/w*; do
		[ -d "$d" ] || continue
		checked=$((checked + 1))
		local tracked files dirty
		tracked=$(git -C "$d" ls-files | wc -l)
		files=$(find "$d" -type f -not -path "$d/.git" -not -path "$d/.git/*" -not -path "$d/.venv/*" | wc -l)
		dirty=$(git -C "$d" status --porcelain | wc -l)
		if [ "$tracked" != "${EXP[$t]}" ] || [ "$files" != "${EXP[$t]}" ] || [ "$dirty" != 0 ]; then
			bad=$((bad + 1))
			echo "VERIFY FAIL $d: tracked=$tracked files=$files dirty=$dirty want ${EXP[$t]}" >&2
		fi
	done
	t3=$(now)
	for d in "$root"/w*; do
		[ -d "$d" ] || continue
		destroy_one "$t" "$p" "$root" "${d##*/w}" || fail=$((fail + 1))
	done
	if [ "$p" = worktree ]; then # one batch for the branches the baseline made
		git -C "$B/$t.host.git" worktree prune
		git -C "$B/$t.host.git" for-each-ref --format='delete %(refname)' 'refs/heads/wt*' | git -C "$B/$t.host.git" update-ref --stdin
	fi
	sync
	t4=$(now)
	local left
	left=$(find "$root" -mindepth 1 | wc -l)
	if [ "$left" != 0 ]; then fail=$((fail + 1)); echo "LEFTOVER after destroy: $left entries in $root" >&2; fi
	rm -rf "$root"
	[ "$report" = yes ] || return 0
	printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' \
		"$t" "$p" "$n" "$done_n" "$rep" "$(elapsed "$t0" "$t1")" "$(elapsed "$t1" "$t2")" "$(elapsed "$t3" "$t4")" \
		"$((du1 - du0))" "$((df1 - df0))" "$fail" "$((checked - bad))/$checked" "$l0" "$l1" "$stopped" >>"$OUT"
	log "$t $p N=$n rep=$rep: created $done_n in $(elapsed "$t0" "$t1")s (+sync $(elapsed "$t1" "$t2")s), destroy $(elapsed "$t3" "$t4")s, du $(((du1 - du0) / 1048576)) MB, fail=$fail verified $((checked - bad))/$checked load $l0->$l1 ${stopped}"
}

summarize() { python3 - "$OUT" <<'PY'
import csv, statistics, sys
rows = list(csv.reader(open(sys.argv[1]), delimiter="\t"))
cols = ["tree", "provider", "n", "done", "rep", "create_s", "sync_s", "destroy_s", "du", "df", "fail", "verified", "load0", "load1", "stopped"]
runs = {}
for r in rows:
    d = dict(zip(cols, r))
    runs.setdefault((d["tree"], int(d["n"]), d["provider"]), []).append(d)
def med(xs):
    xs = [float(x) for x in xs]
    return f"{statistics.median(xs):.2f} ({min(xs):.2f}-{max(xs):.2f})" if len(xs) > 1 else f"{xs[0]:.2f}"
def mb(xs):
    xs = [float(x) / 1048576 for x in xs]
    return f"{statistics.median(xs):.0f} ({min(xs):.0f}-{max(xs):.0f})" if len(xs) > 1 else f"{xs[0]:.0f}"
print("| tree | N | provider | runs | created | create s median (range) | per workspace ms | destroy s | du MB (range) | du MB per ws | df MB | fail | verified | note |")
print("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
for (tree, n, prov), rs in sorted(runs.items(), key=lambda kv: (kv[0][0] != "rich", kv[0][1], kv[0][2])):
    done = [int(r["done"]) for r in rs]
    per = [1000 * float(r["create_s"]) / max(int(r["done"]), 1) for r in rs]
    dups = [float(r["du"]) / 1048576 / max(int(r["done"]), 1) for r in rs]
    fails = sum(int(r["fail"]) for r in rs)
    ver = " ".join(sorted({r["verified"] for r in rs}))
    note = "; ".join(sorted({r["stopped"] for r in rs if r["stopped"]}))
    print(f"| {tree} | {n} | {prov} | {len(rs)} | {min(done)}-{max(done)} | {med([r['create_s'] for r in rs])} | {statistics.median(per):.0f} | {med([r['destroy_s'] for r in rs])} | {mb([r['du'] for r in rs])} | {statistics.median(dups):.1f} | {mb([r['df'] for r in rs])} | {fails} | {ver} | {note} |")
PY
}

: >"$OUT"
{
	echo "== environment"
	echo "date $(date -Is); kernel $(uname -sr); $(nproc) cores; $(awk '/MemTotal/{printf "%.1f GB RAM", $2/1048576}' /proc/meminfo)"
	echo "/ is $(df -T / | awk 'NR==2{print $2}') on $(df / | awk 'NR==2{print $1}'), rotational=$(cat /sys/block/"$(lsblk -no pkname "$(df / | awk 'NR==2{print $1}')" 2>/dev/null | head -1)"/queue/rotational 2>/dev/null || echo ?), free $(($(avail) / 1048576)) MB, floor $((FLOOR / 1048576)) MB"
	echo "git $(git --version | cut -d' ' -f3), $(uv --version | cut -d' ' -f2), fleet $(git -C "$ROOT" rev-parse --short HEAD) (+worktree)"
	echo "load at start: $(cut -d' ' -f1-3 /proc/loadavg); top CPU users: $(ps -eo comm,pcpu --sort=-pcpu | sed -n '2,4p' | tr -s ' ' | tr '\n' ';')"
} >&2
make_trees

for t in rich big; do
	log "warm-up (not reported): $t"
	for p in clone worktree venv; do series "$t" "$p" 2 0 no; done
	for n in $N_SMALL $N_MID $N_LARGE; do
		[ "$n" = 0 ] && continue
		reps=1
		[ "$n" = "$N_SMALL" ] && reps=$REPS_SMALL
		[ "$n" = "$N_MID" ] && reps=$REPS_MID
		[ "$t" = big ] && [ "$n" = "$N_SMALL" ] && reps=$REPS_BIG # a 1 GB series is minutes long and writes ~10 GB
		[ "$t" = big ] && [ "$n" -gt "$N_SMALL" ] && reps=1
		if [ "$t" = big ] && [ "$n" = "$N_LARGE" ] && [ "$N_LARGE" -gt 0 ]; then
			log "big N=$N_LARGE: not run, the N=$N_MID series stops at the floor far below it (see its note)"
			continue
		fi
		for ((r = 1; r <= reps; r++)); do
			for p in clone worktree venv; do
				{ [ "$p" = venv ] && [ "$n" -gt "$N_MID" ]; } && continue # venv series: N <= 100 only
				series "$t" "$p" "$n" "$r"
			done
		done
	done
done
echo
summarize
[ -n "${KEEP:-}" ] || rm -rf "$B"
