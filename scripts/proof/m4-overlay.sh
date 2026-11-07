#!/usr/bin/env bash
# Overlay provider proof. Drives the provider (through scripts/bench/overlayctl, until it is registered in
# `fleet`) against a real Rich checkout (a copy; the upstream clone is never modified), on real
# fuse-overlayfs mounts: four workspaces on one immutable base, Rich's own tests inside one, isolation,
# trunk unmovable from inside, a new base per trunk epoch with the old one byte-for-byte unchanged, sync,
# garbage collection, and a mount helper killed mid-life. Every claim is an assertion.
# Run: scripts/proof/m4-overlay.sh     Transcript: docs/proof/m4-overlay-transcript.txt
set -euo pipefail
echo 500 > /proc/self/oom_score_adj 2>/dev/null || true  # under memory pressure the kernel kills this proof, not a session
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
if [ -z "${FLEET_PROOF_INNER:-}" ]; then
	mkdir -p "$ROOT/docs/proof"
	FLEET_PROOF_INNER=1 "$0" "$@" 2>&1 | tee "$ROOT/docs/proof/m4-overlay-transcript.txt"
	exit "${PIPESTATUS[0]}"
fi

WORK=$ROOT/.work/m4-overlay/proof
RICH=$WORK/rich
OROOT=$WORK/overlay
BINS=$ROOT/.work/m4-overlay/bin
FLEET=$BINS/fleet
CTL=$BINS/overlayctl
export XDG_STATE_HOME=$WORK/state
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
export GIT_AUTHOR_NAME=admin GIT_AUTHOR_EMAIL=admin@example.invalid GIT_COMMITTER_NAME=admin GIT_COMMITTER_EMAIL=admin@example.invalid

step() { printf '\n== %s\n' "$*"; }
ok() { printf '   ok: %s\n' "$*"; }
fail() { printf '\n   FAIL: %s\n' "$*" >&2; exit 1; }
eq() { [ "$2" = "$3" ] || fail "$1: got '$2', want '$3'"; ok "$1 ($2)"; }
has() { case "$2" in *"$3"*) ok "$1" ;; *) fail "$1: '$3' not in: $2" ;; esac; }
expect_fail() {
	local file=$1 got
	shift
	set +e
	"$@" >"$file" 2>&1
	got=$?
	set -e
	[ "$got" != 0 ] || { cat "$file"; fail "succeeded, want failure: $*"; }
}
ctl() { "$CTL" --dir "$RICH/.fleet" --root "$OROOT" --mech fuse "$@"; }
trunk_main() { git --git-dir "$RICH/.fleet/trunk.git" rev-parse refs/heads/main; }
mounts() { awk -v r="$OROOT/" 'index($5,r)==1{print $5}' /proc/self/mountinfo; }
mount_count() { mounts | wc -l; }
mount_type() { awk -v m="$1" '$5==m{for(i=7;i<=NF;i++)if($i=="-"){print $(i+1);exit}}' /proc/self/mountinfo; }
helpers() { pgrep -u "$(id -u)" -f "^fuse-overlayfs .*upperdir=$OROOT/" | wc -l; }
wait_no_helpers() { # a helper exits just after its unmount
	local want=$1 i
	for i in $(seq 1 100); do [ "$(helpers)" = "$want" ] && break; sleep 0.1; done
	eq "fuse-overlayfs helpers still running" "$(helpers)" "$want"
}
# every path, type, mode, link target and file content of a tree
tree_hash() { (cd "$1" && { find . -printf '%y %m %p %l\n' | LC_ALL=C sort; find . -type f -print0 | LC_ALL=C sort -z | xargs -0 sha256sum; } | sha256sum | cut -d' ' -f1); }
lowerdir_of() { pgrep -u "$(id -u)" -af "^fuse-overlayfs .*$1\$" | tail -n1 | sed 's/.*lowerdir=\([^,]*\),.*/\1/'; }
w() { echo "$OROOT/mnt/$1"; }

step "environment"
command -v jq uv git python3 fuse-overlayfs fusermount3 >/dev/null || fail "needs jq, uv, git, python3, fuse-overlayfs and fusermount3"
echo "git $(git --version | cut -d' ' -f3), $(uv --version), $(fuse-overlayfs --version 2>&1 | sed -n 2p), $(nproc) cores, $(uname -sr)"
echo "filesystem of .work: $(df -T "$ROOT/.work" | awk 'NR==2{print $2}'), load: $(cut -d' ' -f1-3 /proc/loadavg)"
mkdir -p "$BINS"
(cd "$ROOT" && go build -o "$FLEET" ./cmd/fleet && go build -o "$CTL" ./scripts/bench/overlayctl)

step "fresh copy of Rich at $(git -C "$ROOT/.work/rich-upstream" rev-parse --short HEAD), fleet init"
if [ -e "$WORK" ]; then
	for m in $(mounts); do fusermount3 -uz "$m"; done
	chmod -R u+rwx "$WORK" 2>/dev/null || true
	rm -rf "$WORK"
fi
mkdir -p "$WORK"
cp -a "$ROOT/.work/rich-upstream" "$RICH"
FILES=$(git -C "$RICH" ls-files | wc -l)
echo "$FILES tracked files"
"$FLEET" init --repo "$RICH" | head -2
TRUNK0=$(trunk_main)
eq "trunk main is Rich HEAD" "$TRUNK0" "$(git -C "$RICH" rev-parse HEAD)"
eq "the mechanism on this host" "$(ctl mech)" "overlay/fuse-overlayfs"

step "create four overlay workspaces on one base"
for i in 1 2 3 4; do
	s=$(date +%s.%N)
	ctl create "w$i" "agent$i" >"$WORK/create$i.json"
	printf '   w%s created in %.3fs\n' "$i" "$(echo "$(date +%s.%N) - $s" | bc)"
done
BASE0=$OROOT/base/$TRUNK0
for i in 1 2 3 4; do
	d=$(w "w$i")
	jq -e ".path == \"$d\" and .branch == \"agent/agent$i\" and .base == \"$TRUNK0\"" "$WORK/create$i.json" >/dev/null || fail "record of w$i"
	eq "w$i is mounted, by the kernel's own table" "$(mount_type "$d")" "fuse.fuse-overlayfs"
	eq "w$i helper's lower layer is the base" "$(lowerdir_of "$d")" "$BASE0"
	eq "w$i HEAD is trunk's tip" "$(git -C "$d" rev-parse HEAD)" "$TRUNK0"
	eq "w$i branch" "$(git -C "$d" branch --show-current)" "agent/agent$i"
	eq "w$i remotes: trunk only, no origin" "$(git -C "$d" remote | tr '\n' ' ')" "trunk "
	has "w$i push URL is disabled" "$(git -C "$d" config remote.trunk.pushurl)" "DISABLED-by-fleet-landing-goes-through-land_submit"
	eq "w$i alternates point at trunk's objects, outside any overlay" "$(cat "$(git -C "$d" rev-parse --git-dir)/objects/info/alternates")" "$RICH/.fleet/trunk.git/objects"
	eq "w$i .git is a file in the upper layer" "$(cat "$OROOT/layer/w$i/upper/.git")" "gitdir: $OROOT/layer/w$i/git"
	eq "w$i tracked files" "$(git -C "$d" ls-files | wc -l)" "$FILES"
	eq "w$i stat data matches the index (nothing to re-hash)" "$(git -C "$d" diff-files --name-only | wc -l)" "0"
	eq "w$i git status is clean" "$(git -C "$d" status --porcelain)" ""
	own=$(jq -r .disk_bytes "$WORK/create$i.json")
	[ "$own" -lt 1048576 ] || fail "w$i layers are $own bytes: something was copied"
	ok "w$i own layers: $own bytes allocated ($(jq -r .shared_bytes "$WORK/create$i.json") of them the shared index; the checkout is $(du -sB1 "$BASE0" | cut -f1))"
done
eq "one base" "$(find "$OROOT/base" -mindepth 1 -maxdepth 1 -type d | wc -l)" "1"
eq "four mounts" "$(mount_count)" "4"
HASH0=$(tree_hash "$BASE0")
echo "   base $TRUNK0 hashes to $HASH0"

step "the base refuses writes; the merged view takes them"
expect_fail "$WORK/b1.txt" bash -c "echo no >>'$BASE0/README.md'"
has "appending to a base file is refused" "$(cat "$WORK/b1.txt")" "Permission denied"
expect_fail "$WORK/b2.txt" bash -c "echo no >'$BASE0/new-file'"
has "creating a file in the base is refused" "$(cat "$WORK/b2.txt")" "Permission denied"
eq "base mode on disk" "$(stat -c %a "$BASE0/README.md")" "444"
case $(stat -c %a "$(w w4)/README.md") in 6*) ok "the same file through the merged view is writable" ;; *) fail "merged mode $(stat -c %a "$(w w4)/README.md")" ;; esac
echo "   (same uid can chmod the base back: a speed bump for ordinary writes, as with the uv cache. An agent in a container sees only the merged view.)"

step "a slice of Rich's real test suite, inside w1, with a venv built in the workspace"
export UV_CACHE_DIR=$WORK/uv-cache
ctl exec w1 uv venv --quiet --python 3.12 .venv
ctl exec w1 uv pip install --quiet --python .venv/bin/python pytest attrs pygments markdown-it-py typing-extensions
ctl exec w1 .venv/bin/python -c "import rich, sys; print(rich.__file__, sys.version.split()[0])" | tee "$WORK/where.txt"
has "rich is imported from the workspace itself" "$(cat "$WORK/where.txt")" "$(w w1)/rich/__init__.py"
ctl exec w1 .venv/bin/python -m pytest tests/test_table.py tests/test_text.py tests/test_style.py tests/test_segment.py -q -p no:cacheprovider >"$WORK/pytest.txt" 2>&1 || { cat "$WORK/pytest.txt"; fail "pytest failed"; }
tail -1 "$WORK/pytest.txt"
has "pytest passed" "$(tail -1 "$WORK/pytest.txt")" " passed"
case "$(tail -1 "$WORK/pytest.txt")" in *failed* | *error*) fail "pytest reported failures" ;; esac
eq "git status in w1 still clean (.venv and caches excluded)" "$(git -C "$(w w1)" status --porcelain)" ""
[ ! -e "$(w w2)/.venv" ] || fail "w2 sees w1's venv"
ok "w2 has no venv: w1's $(du -sh "$OROOT/layer/w1/upper/.venv" | cut -f1) stayed in w1's upper layer"
eq "base unchanged after pytest and a venv in the merged view" "$(tree_hash "$BASE0")" "$HASH0"

step "commit in one workspace: the others and the base are unchanged"
d2=$(w w2)
d3=$(w w3)
printf '<!-- agent2 was here -->\n' | cat - "$d2/README.md" >"$d2/README.tmp"
mv "$d2/README.tmp" "$d2/README.md"
rm "$d2/CHANGELOG.md"
mkdir -p "$d2/newdir"
echo created >"$d2/newdir/file.txt"
git -C "$d2" add -A
git -C "$d2" commit -q -m "agent2: edit, delete, add"
[ "$(git -C "$d2" rev-parse HEAD)" != "$TRUNK0" ] || fail "commit did not move the workspace"
ok "w2 committed $(git -C "$d2" rev-parse --short HEAD): one edit, one delete, one new directory"
eq "trunk main after the commit" "$(trunk_main)" "$TRUNK0"
for i in 1 3 4; do
	d=$(w "w$i")
	[ -f "$d/CHANGELOG.md" ] || fail "w$i lost CHANGELOG.md"
	[ ! -e "$d/newdir" ] || fail "w$i sees newdir"
	[ "$(head -c 24 "$d/README.md")" != '<!-- agent2 was here -->' ] || fail "w$i sees agent2's edit"
	eq "w$i HEAD" "$(git -C "$d" rev-parse HEAD)" "$TRUNK0"
	eq "w$i status" "$(git -C "$d" status --porcelain)" ""
done
eq "base unchanged after w2's commit" "$(tree_hash "$BASE0")" "$HASH0"
eq "w2 status after its own commit" "$(git -C "$d2" status --porcelain)" ""
eq "w2's history reaches the base commit" "$(git -C "$d2" rev-parse HEAD~1)" "$TRUNK0"

step "three ways to move trunk from inside w2: each fails or has no effect"
git -C "$d2" update-ref refs/heads/main HEAD
eq "(1) git update-ref refs/heads/main in the workspace: trunk unchanged" "$(trunk_main)" "$TRUNK0"
eq "    ...it moved only the workspace's own main" "$(git -C "$d2" rev-parse refs/heads/main)" "$(git -C "$d2" rev-parse HEAD)"
git -C "$d2" push -q . HEAD:main
eq "    git push . HEAD:main: trunk unchanged" "$(trunk_main)" "$TRUNK0"
expect_fail "$WORK/push1.txt" git -C "$d2" push trunk HEAD:main
has "(2) git push trunk HEAD:main is refused with a reason" "$(cat "$WORK/push1.txt")" "DISABLED-by-fleet-landing-goes-through-land_submit"
eq "    trunk unchanged" "$(trunk_main)" "$TRUNK0"
expect_fail "$WORK/push2.txt" git -C "$d2" push --force trunk HEAD:refs/heads/main
eq "    forced: trunk unchanged" "$(trunk_main)" "$TRUNK0"
expect_fail "$WORK/push3.txt" git -C "$d2" push "$RICH/.fleet/trunk.git" HEAD:main
has "(3) git push <path to trunk.git> HEAD:main is refused by trunk's pre-receive hook" "$(cat "$WORK/push3.txt")" "takes no pushes"
eq "    trunk unchanged" "$(trunk_main)" "$TRUNK0"
expect_fail "$WORK/push4.txt" git -C "$d2" push --force "$RICH/.fleet/trunk.git" HEAD:refs/heads/main
eq "    forced: trunk unchanged" "$(trunk_main)" "$TRUNK0"

step "advance trunk by hand from a separate admin clone"
git clone -q "$RICH/.fleet/trunk.git" "$WORK/admin"
(
	cd "$WORK/admin"
	mkdir -p docs-admin && echo landed >docs-admin/landed.txt
	printf '# admin note\n' >>CONTRIBUTING.md
	git add -A && git commit -q -m "admin: a new file and an edit"
)
git --git-dir "$RICH/.fleet/trunk.git" fetch -q --no-tags "$WORK/admin" HEAD:refs/heads/main # what fleetd's landing does in effect
TRUNK1=$(trunk_main)
[ "$TRUNK1" != "$TRUNK0" ] || fail "trunk did not advance"
ok "trunk advanced $TRUNK0 -> $TRUNK1"

step "a fifth workspace gets a new base; the first four keep the old one, byte for byte"
ctl create w5 agent5 >"$WORK/create5.json"
BASE1=$OROOT/base/$TRUNK1
eq "w5 Base" "$(jq -r .base "$WORK/create5.json")" "$TRUNK1"
eq "w5 is on the new base" "$(ctl lower w5 | cut -d' ' -f2)" "$BASE1"
eq "w5's helper's lower layer" "$(lowerdir_of "$(w w5)")" "$BASE1"
for i in 1 2 3 4; do
	eq "w$i record stays on the old base" "$(ctl lower "w$i" | cut -d' ' -f2)" "$BASE0"
	eq "w$i helper's lower layer" "$(lowerdir_of "$(w "w$i")")" "$BASE0"
done
eq "two bases" "$(find "$OROOT/base" -mindepth 1 -maxdepth 1 -type d | wc -l)" "2"
eq "old base byte-for-byte unchanged" "$(tree_hash "$BASE0")" "$HASH0"
[ ! -e "$BASE0/docs-admin" ] || fail "old base has the landed file"
[ -f "$BASE1/docs-admin/landed.txt" ] || fail "new base lacks the landed file"
[ -f "$(w w5)/docs-admin/landed.txt" ] || fail "w5 lacks the landed file"
[ ! -e "$(w w4)/docs-admin" ] || fail "w4 sees the landed file before syncing"
eq "w5 status clean" "$(git -C "$(w w5)" status --porcelain)" ""
ok "new base built, old base and its four workspaces untouched"

step "sync old workspaces onto the new trunk: the branch moves, the mount does not"
ctl sync w4 >"$WORK/sync4.json"
jq -e ".status == \"fast-forward\" and .base == \"$TRUNK1\"" "$WORK/sync4.json" >/dev/null || { cat "$WORK/sync4.json"; fail "w4 sync"; }
ok "w4 (no own commits): fast-forward"
[ -f "$(w w4)/docs-admin/landed.txt" ] || fail "w4 lacks the landed file after sync"
eq "w4 HEAD" "$(git -C "$(w w4)" rev-parse HEAD)" "$TRUNK1"
eq "w4 status clean after sync" "$(git -C "$(w w4)" status --porcelain)" ""
eq "w4 still on the old base" "$(lowerdir_of "$(w w4)")" "$BASE0"
[ -f "$OROOT/layer/w4/upper/docs-admin/landed.txt" ] || fail "the synced file is not in w4's upper layer"
ok "the landed file sits in w4's upper layer"
ctl sync w2 >"$WORK/sync2.json"
jq -e ".status == \"rebased\" and .base == \"$TRUNK1\"" "$WORK/sync2.json" >/dev/null || { cat "$WORK/sync2.json"; fail "w2 sync"; }
eq "w2's own commit sits on trunk's tip" "$(git -C "$d2" rev-parse HEAD~1)" "$TRUNK1"
ok "w2 (own commit): rebased"
echo dirty >>"$d3/README.md"
if out=$(ctl sync w3 2>&1); then fail "sync with uncommitted changes succeeded: $out"; else has "w3 (uncommitted changes): sync refuses" "$out" "uncommitted changes"; fi
git -C "$d3" checkout -q -- README.md
ctl exec w4 true
eq "old base still byte-for-byte unchanged after sync" "$(tree_hash "$BASE0")" "$HASH0"
eq "trunk after all syncs" "$(trunk_main)" "$TRUNK1"

step "destroy the first four: the old base goes with the last of them, and nothing is left mounted"
for i in 1 2 3; do
	ctl destroy "w$i"
	[ -d "$BASE0" ] || fail "old base removed while workspaces use it (after destroying w$i)"
	[ ! -e "$(w "w$i")" ] || fail "w$i mount point left"
	[ ! -e "$OROOT/layer/w$i" ] || fail "w$i layers left"
	ok "destroyed w$i: old base stays, $(mount_count) mounts remain"
done
eq "old base unchanged until the end" "$(tree_hash "$BASE0")" "$HASH0"
ctl destroy w4
[ ! -e "$BASE0" ] || fail "old base was not collected"
[ ! -e "$OROOT/base/$TRUNK0.index" ] || fail "old index was not collected"
ok "destroying w4, the last user, collected the old base and its index"
[ -d "$BASE1" ] || fail "new base gone"
eq "only w5 is mounted" "$(mounts)" "$(w w5)"
wait_no_helpers 1
eq "w5 unaffected" "$(git -C "$(w w5)" status --porcelain)" ""
ctl destroy w1 # repeating is safe
ctl destroy never-existed
ok "destroying a gone or unknown name is not an error"

step "kill a mount helper mid-life: cleanup and destroy still work, and no committed work is lost"
d5=$(w w5)
echo kept >"$d5/edit.txt"
git -C "$d5" add -A
git -C "$d5" commit -q -m "agent5: work before the crash"
HEAD5=$(git -C "$d5" rev-parse HEAD)
echo uncommitted >"$d5/uncommitted.txt"
pid=$(pgrep -u "$(id -u)" -f "^fuse-overlayfs .*$d5\$")
kill -9 "$pid"
sleep 0.2
out=$(ls "$d5" 2>&1 || true)
has "the mount is dead: access fails" "$out" "not connected"
eq "the kernel still lists it (this is the stale mount)" "$(mounts)" "$d5"
ctl cleanup >"$WORK/cleanup.json"
cat "$WORK/cleanup.json"
jq -e '.stale_unmounted == ["w5"]' "$WORK/cleanup.json" >/dev/null || fail "cleanup did not report w5 as stale"
eq "after cleanup nothing is mounted" "$(mount_count)" "0"
ctl exec w5 true
ok "next use remounted w5 from its layers"
eq "committed work survived" "$(git -C "$d5" rev-parse HEAD)" "$HEAD5"
eq "uncommitted work in the upper layer survived" "$(cat "$d5/uncommitted.txt")" "uncommitted"
eq "still on its base" "$(lowerdir_of "$d5")" "$BASE1"

pid=$(pgrep -u "$(id -u)" -f "^fuse-overlayfs .*$d5\$")
kill -9 "$pid"
sleep 0.2
ctl destroy w5
eq "destroy with a dead helper leaves nothing mounted" "$(mount_count)" "0"
[ ! -e "$d5" ] || fail "w5 mount point left"
ok "destroy works with the helper already dead"

ctl create w6 agent6 >/dev/null
pid=$(pgrep -u "$(id -u)" -f "^fuse-overlayfs .*$(w w6)\$")
kill -9 "$pid"
rm "$RICH/.fleet/workspaces-overlay/w6.json"
ctl cleanup >"$WORK/cleanup2.json"
jq -e '.orphans_removed == ["w6"]' "$WORK/cleanup2.json" >/dev/null || { cat "$WORK/cleanup2.json"; fail "cleanup did not remove the orphan"; }
[ ! -e "$OROOT/layer/w6" ] && [ ! -e "$(w w6)" ] || fail "orphan left"
ok "a mount and layers with no record (a crash at the worst moment) are removed"

ctl create w7 agent7 >/dev/null
(cd "$(w w7)" && sleep 30) &
parked=$!
sleep 0.3
ctl destroy w7
kill "$parked" 2>/dev/null || true
wait "$parked" 2>/dev/null || true
eq "destroy of a mount a process is parked in leaves nothing mounted" "$(mount_count)" "0"

step "the end state"
wait_no_helpers 0
eq "list is empty" "$(ctl list | jq -c .)" "[]"
eq "no records" "$(find "$RICH/.fleet/workspaces-overlay" -type f | wc -l)" "0"
eq "no layers" "$(find "$OROOT/layer" -mindepth 1 | wc -l)" "0"
eq "no mount points" "$(find "$OROOT/mnt" -mindepth 1 | wc -l)" "0"
eq "the newest base stays for the next create" "$(find "$OROOT/base" -mindepth 1 -maxdepth 1 -type d)" "$BASE1"
git --git-dir "$RICH/.fleet/trunk.git" fsck --no-dangling 2>&1 | tail -3
ok "trunk.git passes fsck"
eq "trunk main at the end" "$(trunk_main)" "$TRUNK1"
eq "upstream clone untouched" "$(git -C "$ROOT/.work/rich-upstream" status --porcelain | wc -l)" "0"
chmod -R u+rwx "$WORK"
rm -rf "$WORK"
printf '\nM4 OVERLAY PROOF PASSED\n'
